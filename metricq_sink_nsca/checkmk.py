"""Output of check results as Checkmk *local checks*.

Instead of pushing results to an NSCA daemon, the sink can maintain a file in
the Checkmk local check format (see
https://docs.checkmk.com/latest/en/localchecks.html).  A small agent script on
the host (``metricq_check_mk_agent``, deployed by the ``zih.metricq.metricq_nsca``
Ansible role) concatenates all such files and prints them in a ``<<<local>>>``
section when Checkmk polls the host.  The first line ``# max_age=<seconds>``
tells the script when to consider a file stale.

Each file always contains the *current* state of every service of this sink,
because a Checkmk agent output is a snapshot, not a stream of events.
"""

import asyncio
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .logging import get_logger
from .report_queue import Report

logger = get_logger(__name__)


@dataclass
class CheckmkConfig:
    #: Directory into which the local check file of this sink is written.
    directory: str = "/var/lib/metricq-checkmk"
    #: Seconds after which the agent script reports the services of a file as
    #: UNKNOWN if the sink did not refresh it (e.g. because it died).
    max_age: int = 900


_SERVICE_FORBIDDEN = re.compile(r'["\r\n]')


def format_local_check_line(report: Report) -> str:
    """Format a report as a single Checkmk local check line.

    ``<state> "<service name>" - <text>``; line breaks in the text are encoded
    as the literal ``\\n`` which Checkmk renders as a line break.
    """
    service = _SERVICE_FORBIDDEN.sub(" ", report.service).strip()
    text = report.message.replace("\r", "").replace("\n", "\\n")
    return f'{report.state.value} "{service}" - {text}'


class CheckmkWriter:
    """Keeps the local check file of one sink up to date."""

    def __init__(self, name: str, config: CheckmkConfig):
        # the token is used as file name, make sure it cannot escape the directory
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", name).lstrip(".") or "metricq"
        self._path = Path(config.directory) / f"{safe}.local"
        self._max_age = config.max_age
        self._services: dict[str, Report] = dict()
        self._write_lock = asyncio.Lock()

    @property
    def path(self) -> Path:
        return self._path

    async def update(self, reports: list[Report]) -> None:
        for report in reports:
            self._services[report.service] = report
        await self.write()

    async def remove(self, service: str) -> None:
        if self._services.pop(service, None) is not None:
            await self.write()

    def render(self) -> str:
        lines = [f"# max_age={self._max_age}"]
        lines.extend(
            format_local_check_line(report)
            for _, report in sorted(self._services.items())
        )
        return "\n".join(lines) + "\n"

    async def write(self) -> None:
        """Write the current state without blocking the event loop.

        The content is rendered on the event loop, only the file IO happens in
        a worker thread.  The lock keeps writes in order, so an older snapshot
        can never replace a newer one.
        """
        async with self._write_lock:
            content = self.render()
            await asyncio.to_thread(self._write_file, content)
        logger.debug("Wrote {} service(s) to {}", len(self._services), self._path)

    def _write_file(self, content: str) -> None:
        """Atomically replace the file, so the agent never sees a partial one."""
        directory = self._path.parent
        directory.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".local")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
            # the agent script runs as a different user
            os.chmod(tmp, 0o644)
            os.replace(tmp, self._path)
        except BaseException:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise


__all__ = ["CheckmkConfig", "CheckmkWriter", "format_local_check_line"]
