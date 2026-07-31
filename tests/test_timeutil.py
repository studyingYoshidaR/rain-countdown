from datetime import datetime, timedelta, timezone

from alert_weather.core.timeutil import (
    format_jma_timestamp,
    is_stale,
    is_time_of_day_within,
    parse_jma_timestamp,
    to_jst,
)


def test_parse_and_format_jma_timestamp_round_trip():
    ts = "20260711032000"
    parsed = parse_jma_timestamp(ts)
    assert parsed == datetime(2026, 7, 11, 3, 20, 0, tzinfo=timezone.utc)
    assert format_jma_timestamp(parsed) == ts


def test_to_jst_adds_nine_hours():
    utc_time = datetime(2026, 7, 11, 3, 20, tzinfo=timezone.utc)
    jst_time = to_jst(utc_time)
    assert jst_time.hour == 12
    assert jst_time.utcoffset() == timedelta(hours=9)


def test_is_stale_true_when_older_than_max_age():
    basetime = datetime(2026, 7, 11, 3, 0, tzinfo=timezone.utc)
    reference = basetime + timedelta(minutes=16)
    assert is_stale(basetime, max_age=timedelta(minutes=15), reference=reference) is True


def test_is_stale_false_when_within_max_age():
    basetime = datetime(2026, 7, 11, 3, 0, tzinfo=timezone.utc)
    reference = basetime + timedelta(minutes=10)
    assert is_stale(basetime, max_age=timedelta(minutes=15), reference=reference) is False


def test_is_time_of_day_within_same_day_range():
    assert is_time_of_day_within(datetime(2026, 7, 11, 10, 0), "06:00", "23:00") is True
    assert is_time_of_day_within(datetime(2026, 7, 11, 5, 0), "06:00", "23:00") is False
    assert is_time_of_day_within(datetime(2026, 7, 11, 23, 0), "06:00", "23:00") is False


def test_is_time_of_day_within_overnight_range():
    assert is_time_of_day_within(datetime(2026, 7, 11, 23, 30), "23:00", "06:00") is True
    assert is_time_of_day_within(datetime(2026, 7, 11, 2, 0), "23:00", "06:00") is True
    assert is_time_of_day_within(datetime(2026, 7, 11, 12, 0), "23:00", "06:00") is False
