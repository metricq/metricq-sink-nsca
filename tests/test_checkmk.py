import pytest

from metricq_sink_nsca.checkmk import (
    CheckmkConfig,
    CheckmkWriter,
    format_local_check_line,
)
from metricq_sink_nsca.report_queue import Report
from metricq_sink_nsca.state import State

pytestmark = pytest.mark.asyncio


async def test_format_line_escapes_newlines_and_quotes():
    report = Report(service='my "svc"', state=State.CRITICAL, message="a\nb\nc")
    assert format_local_check_line(report) == '2 "my  svc" - a\\nb\\nc'


async def test_writer_keeps_latest_state_per_service(tmp_path):
    writer = CheckmkWriter("sink-x", CheckmkConfig(str(tmp_path), max_age=600))
    await writer.update(
        [Report("b", State.OK, "fine"), Report("a", State.WARNING, "hm")]
    )
    await writer.update([Report("b", State.CRITICAL, "bad")])

    content = (tmp_path / "sink-x.local").read_text()
    assert content == '# max_age=600\n1 "a" - hm\n2 "b" - bad\n'

    await writer.remove("a")
    assert (tmp_path / "sink-x.local").read_text() == '# max_age=600\n2 "b" - bad\n'


async def test_writer_file_is_world_readable_and_leaves_no_temp_files(tmp_path):
    writer = CheckmkWriter("sink-x", CheckmkConfig(str(tmp_path)))
    await writer.update([Report("a", State.OK, "fine")])
    assert (tmp_path / "sink-x.local").stat().st_mode & 0o777 == 0o644
    assert [p.name for p in tmp_path.iterdir()] == ["sink-x.local"]


async def test_writer_token_cannot_escape_directory(tmp_path):
    writer = CheckmkWriter("../../evil", CheckmkConfig(str(tmp_path)))
    assert writer.path.parent == tmp_path


async def test_concurrent_updates_end_with_latest_state(tmp_path):
    import asyncio

    writer = CheckmkWriter("sink-x", CheckmkConfig(str(tmp_path)))
    await asyncio.gather(
        *(writer.update([Report("a", State.OK, f"v{i}")]) for i in range(20))
    )
    assert (tmp_path / "sink-x.local").read_text().endswith('0 "a" - v19\n')
