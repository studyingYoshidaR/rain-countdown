"""UTC/JST変換および気象庁データの鮮度判定を行うユーティリティ。"""

from datetime import datetime, timedelta, timezone
from typing import Optional

JST = timezone(timedelta(hours=9))

_JMA_TIMESTAMP_FORMAT = "%Y%m%d%H%M%S"


def parse_jma_timestamp(timestamp: str) -> datetime:
    """気象庁配信データの `YYYYMMDDhhmmss` 形式（UTC）を datetime に変換する。"""
    return datetime.strptime(timestamp, _JMA_TIMESTAMP_FORMAT).replace(tzinfo=timezone.utc)


def format_jma_timestamp(moment: datetime) -> str:
    """datetime を気象庁配信データの `YYYYMMDDhhmmss` 形式（UTC）に変換する。"""
    return moment.astimezone(timezone.utc).strftime(_JMA_TIMESTAMP_FORMAT)


def to_jst(moment: datetime) -> datetime:
    """datetime を JST に変換する。"""
    return moment.astimezone(JST)


def utc_now() -> datetime:
    """現在時刻を tz-aware な UTC の datetime で返す。"""
    return datetime.now(timezone.utc)


def is_stale(basetime: datetime, *, max_age: timedelta, reference: Optional[datetime] = None) -> bool:
    """basetime が reference（既定は現在時刻）から max_age 以上経過しているかを判定する。"""
    reference_time = reference if reference is not None else utc_now()
    return (reference_time - basetime) > max_age


def is_time_of_day_within(now: datetime, start_hhmm: str, end_hhmm: str) -> bool:
    """now の時刻部分が [start_hhmm, end_hhmm) の範囲内かを判定する。

    now は呼び出し側が意図するタイムゾーンに変換済みであること(例: to_jst(now))。
    start > end の場合は日をまたぐ範囲(例: "23:00"〜"06:00")として扱う。
    """
    start_minutes = _hhmm_to_minutes(start_hhmm)
    end_minutes = _hhmm_to_minutes(end_hhmm)
    now_minutes = now.hour * 60 + now.minute

    if start_minutes <= end_minutes:
        return start_minutes <= now_minutes < end_minutes
    return now_minutes >= start_minutes or now_minutes < end_minutes


def _hhmm_to_minutes(hhmm: str) -> int:
    hour, minute = (int(part) for part in hhmm.split(":"))
    return hour * 60 + minute
