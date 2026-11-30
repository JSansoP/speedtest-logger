from datetime import datetime

import pytest

from collector import scheduler


@pytest.mark.parametrize(
    ("minutes", "now", "expected"),
    [
        (60, datetime(2026, 11, 30, 13, 40), datetime(2026, 11, 30, 14, 36)),
        (60, datetime(2026, 11, 30, 13, 10), datetime(2026, 11, 30, 13, 36)),
        (30, datetime(2026, 11, 30, 13, 10), datetime(2026, 11, 30, 13, 36)),
        (30, datetime(2026, 11, 30, 13, 40), datetime(2026, 11, 30, 14, 6)),
        (180, datetime(2026, 11, 30, 13, 40), datetime(2026, 11, 30, 15, 36)),
    ],
)
def test_speedtest_runs_are_anchored_at_minute_36(minutes, now, expected):
    trigger = scheduler.speedtest_trigger(minutes)
    tz = trigger.start_date.tzinfo
    next_run = trigger.get_next_fire_time(None, now.replace(tzinfo=tz))
    assert next_run.replace(tzinfo=None) == expected
