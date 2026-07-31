"""G2(半日降雨リスク判定)の定時実行タイミングを判定する。

実行済み管理(状態の永続化)はこのモジュールの責務としない。
呼び出し側が `already_ran_today` を注入することで、
本モジュールは日時計算のみに責務を限定する(状態と計算の分離)。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable, Optional, Sequence


def find_due_run_time(
    run_times_jst: Sequence[str],
    *,
    now_jst: datetime,
    catchup_minutes: int,
    already_ran_today: Callable[[str], bool],
) -> Optional[str]:
    """今実行すべき設定時刻("HH:MM")を返す。無ければ None。

    設定時刻を過ぎてから catchup_minutes 以内であれば、
    起動タイミングのずれによる未実行(追い付き実行)として扱う。
    """
    for run_time_jst in run_times_jst:
        scheduled_at = _today_at(run_time_jst, now_jst)
        elapsed = now_jst - scheduled_at
        is_due = timedelta(0) <= elapsed <= timedelta(minutes=catchup_minutes)
        if is_due and not already_ran_today(run_time_jst):
            return run_time_jst
    return None


def _today_at(hh_mm: str, now_jst: datetime) -> datetime:
    hour, minute = (int(part) for part in hh_mm.split(":"))
    return now_jst.replace(hour=hour, minute=minute, second=0, microsecond=0)
