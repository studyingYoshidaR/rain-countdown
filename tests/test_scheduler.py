from datetime import datetime, timedelta, timezone

from alert_weather.core.scheduler import find_due_run_time

JST = timezone(timedelta(hours=9))
RUN_TIMES = ("05:30", "16:30")


def test_not_due_before_scheduled_time():
    now = datetime(2026, 7, 11, 5, 0, tzinfo=JST)
    result = find_due_run_time(RUN_TIMES, now_jst=now, catchup_minutes=60, already_ran_today=lambda _: False)
    assert result is None


def test_due_exactly_at_scheduled_time():
    now = datetime(2026, 7, 11, 5, 30, tzinfo=JST)
    result = find_due_run_time(RUN_TIMES, now_jst=now, catchup_minutes=60, already_ran_today=lambda _: False)
    assert result == "05:30"


def test_due_within_catchup_window():
    now = datetime(2026, 7, 11, 6, 0, tzinfo=JST)
    result = find_due_run_time(RUN_TIMES, now_jst=now, catchup_minutes=60, already_ran_today=lambda _: False)
    assert result == "05:30"


def test_not_due_after_catchup_window_expires():
    now = datetime(2026, 7, 11, 6, 31, tzinfo=JST)
    result = find_due_run_time(RUN_TIMES, now_jst=now, catchup_minutes=60, already_ran_today=lambda _: False)
    assert result is None


def test_not_due_if_already_ran_today():
    now = datetime(2026, 7, 11, 5, 30, tzinfo=JST)
    result = find_due_run_time(RUN_TIMES, now_jst=now, catchup_minutes=60, already_ran_today=lambda _: True)
    assert result is None


def test_second_run_time_due_independently_of_first():
    now = datetime(2026, 7, 11, 16, 30, tzinfo=JST)
    ran = {"05:30"}
    result = find_due_run_time(RUN_TIMES, now_jst=now, catchup_minutes=60, already_ran_today=lambda t: t in ran)
    assert result == "16:30"
