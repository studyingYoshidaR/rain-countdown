"""夜間などの通知抑止時間帯(FR-1.6)の判定ロジック。

ネットワークI/O・共有状態を持たない純粋関数のみで構成する。
どの通知種別を抑止するかは QuietHoursConfig(設定ファイル)が決め、
本モジュールは「今この通知を抑止すべきか」の判定だけを担う。
"""

from __future__ import annotations

from datetime import datetime

from alert_weather.core.config import QuietHoursConfig
from alert_weather.core.timeutil import is_time_of_day_within


def is_quiet_now(quiet: QuietHoursConfig, now_jst: datetime) -> bool:
    """現在(JST)が抑止時間帯内かを判定する。抑止機能が無効なら常に False。"""
    if not quiet.enabled:
        return False
    window_start, window_end = quiet.window_jst
    return is_time_of_day_within(now_jst, window_start, window_end)


def should_suppress(
    quiet: QuietHoursConfig,
    *,
    type_suppressed: bool,
    now_jst: datetime,
    forecast_intensity_mmh: float = 0.0,
) -> bool:
    """この通知を抑止すべきかを判定する。

    type_suppressed には QuietSuppressionConfig の該当種別フラグを渡す。
    forecast_intensity_mmh が強雨閾値以上の場合は、抑止対象種別でも
    通知する(緊急退避支援を優先する強雨例外。FR-1.6)。
    """
    if not type_suppressed:
        return False
    if not is_quiet_now(quiet, now_jst):
        return False
    if quiet.strong_rain_override_enabled and forecast_intensity_mmh >= quiet.strong_rain_override_mmh:
        return False
    return True
