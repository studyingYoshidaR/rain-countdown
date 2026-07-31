"""G2(半日降雨リスク判定)の判定ロジック。

当初は DS2(降水短時間予報rasrf)を主データとして想定していたが、
rasrfのタイルURL構造が実装時点で未検証であるため、
本実装では検証済みの DS3(府県予報 降水確率)と DS4(Open-Meteo 毎時降水量・確率)
の2ソースのみで判定する。DS2は将来追加する拡張ポイントとして
`RainSourceInputs` にフィールドを追加する形で組み込める。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Optional, Sequence

from alert_weather.datasources.jma_forecast import PrecipitationProbabilityPoint
from alert_weather.datasources.open_meteo import HourlyForecastPoint

_FORECAST_BLOCK_DURATION = timedelta(hours=6)


class RiskLevel(Enum):
    """半日降雨リスクの3段階判定。"""

    LOW = "low"
    CONDITIONAL = "conditional"
    HIGH = "high"


@dataclass(frozen=True)
class RainPeriod:
    """降水が見込まれる連続時間帯(半開区間 [start, end))。"""

    start: datetime
    end: datetime


@dataclass(frozen=True)
class HalfdayForecastResult:
    """G2判定の結果。"""

    risk_level: RiskLevel
    window_start: datetime
    window_end: datetime
    total_precipitation_mm: Optional[float]
    max_hourly_precipitation_mm: Optional[float]
    max_probability_percent: Optional[float]
    reason_text: str
    rain_periods: tuple[RainPeriod, ...] = ()
    hourly_points: tuple[HourlyForecastPoint, ...] = ()


def _overlaps_window(period_start: datetime, period_end: datetime, window_start: datetime, window_end: datetime) -> bool:
    return period_start < window_end and period_end > window_start


def _max_probability_in_window(
    probability_points: Sequence[PrecipitationProbabilityPoint], window_start: datetime, window_end: datetime
) -> Optional[float]:
    values = [
        point.probability_percent
        for point in probability_points
        if _overlaps_window(point.period_start, point.period_start + _FORECAST_BLOCK_DURATION, window_start, window_end)
    ]
    return max(values, default=None)


def _hourly_points_in_window(
    hourly_points: Sequence[HourlyForecastPoint], window_start: datetime, window_end: datetime
) -> list[HourlyForecastPoint]:
    return [point for point in hourly_points if window_start <= point.time_jst < window_end]


def _extract_rain_periods_hourly(
    window_hourly_points: Sequence[HourlyForecastPoint], *, cond_pop_percent: float
) -> tuple[RainPeriod, ...]:
    """毎時データ(DS4)から、降水が見込まれる連続時間帯を抽出する。

    「その時間に降水が見込まれる」の基準は G2 の CONDITIONAL 閾値と同一とする
    (降水確率 >= cond_pop_percent、または当該時間の降水量 > 0)。連続する時間は
    1つの RainPeriod にまとめる(例: 12,13,14時が該当なら 12時〜15時の1区間)。
    """
    flagged_hours = sorted(
        point.time_jst
        for point in window_hourly_points
        if (point.precipitation_probability_percent is not None and point.precipitation_probability_percent >= cond_pop_percent)
        or point.precipitation_mm > 0
    )
    return _merge_consecutive_hours(flagged_hours)


def _merge_consecutive_hours(flagged_hours: Sequence[datetime]) -> tuple[RainPeriod, ...]:
    if not flagged_hours:
        return ()
    periods: list[RainPeriod] = []
    period_start = flagged_hours[0]
    period_end = flagged_hours[0] + timedelta(hours=1)
    for hour in flagged_hours[1:]:
        if hour == period_end:
            period_end = hour + timedelta(hours=1)
        else:
            periods.append(RainPeriod(start=period_start, end=period_end))
            period_start = hour
            period_end = hour + timedelta(hours=1)
    periods.append(RainPeriod(start=period_start, end=period_end))
    return tuple(periods)


def _extract_rain_periods_forecast_blocks(
    probability_points: Sequence[PrecipitationProbabilityPoint],
    window_start: datetime,
    window_end: datetime,
    *,
    cond_pop_percent: float,
) -> tuple[RainPeriod, ...]:
    """府県予報(DS3, 6時間区間)から、降水が見込まれる粗い時間帯を抽出する(DS4障害時の代用)。"""
    periods = []
    for point in probability_points:
        block_start = point.period_start
        block_end = block_start + _FORECAST_BLOCK_DURATION
        if point.probability_percent >= cond_pop_percent and _overlaps_window(
            block_start, block_end, window_start, window_end
        ):
            periods.append(
                RainPeriod(start=max(block_start, window_start), end=min(block_end, window_end))
            )
    periods.sort(key=lambda p: p.start)
    return tuple(periods)


def evaluate_halfday_forecast(
    *,
    window_start: datetime,
    window_end: datetime,
    probability_points: Sequence[PrecipitationProbabilityPoint],
    hourly_points: Sequence[HourlyForecastPoint],
    high_total_mm: float,
    high_pop_percent: float,
    cond_total_mm: float,
    cond_pop_percent: float,
) -> HalfdayForecastResult:
    """対象時間帯の降水リスクを判定する。"""
    window_hourly_points = _hourly_points_in_window(hourly_points, window_start, window_end)
    has_hourly_data = len(window_hourly_points) > 0
    total_precipitation_mm = sum(point.precipitation_mm for point in window_hourly_points) if has_hourly_data else None
    max_hourly_precipitation_mm = max((point.precipitation_mm for point in window_hourly_points), default=0.0) if has_hourly_data else None

    hourly_max_pop = _max_hourly_probability(window_hourly_points)
    forecast_max_pop = _max_probability_in_window(probability_points, window_start, window_end)
    max_probability_percent = _max_optional(hourly_max_pop, forecast_max_pop)

    risk_level = _decide_risk_level(
        total_precipitation_mm=total_precipitation_mm,
        max_probability_percent=max_probability_percent,
        high_total_mm=high_total_mm,
        high_pop_percent=high_pop_percent,
        cond_total_mm=cond_total_mm,
        cond_pop_percent=cond_pop_percent,
    )

    # Prefer hourly (DS4) data for period extraction; fall back to the coarser
    # 6-hour forecast blocks (DS3) only when no hourly data is available at all
    # (DS4 fetch failure), since hourly gives much finer time-of-day granularity.
    if window_hourly_points:
        rain_periods = _extract_rain_periods_hourly(window_hourly_points, cond_pop_percent=cond_pop_percent)
    else:
        rain_periods = _extract_rain_periods_forecast_blocks(
            probability_points, window_start, window_end, cond_pop_percent=cond_pop_percent
        )

    reason_text = _build_reason_text(
        window_start=window_start,
        window_end=window_end,
        total_precipitation_mm=total_precipitation_mm,
        max_probability_percent=max_probability_percent,
        max_hourly_precipitation_mm=max_hourly_precipitation_mm,
        rain_periods=rain_periods,
    )

    return HalfdayForecastResult(
        risk_level=risk_level,
        window_start=window_start,
        window_end=window_end,
        total_precipitation_mm=total_precipitation_mm,
        max_hourly_precipitation_mm=max_hourly_precipitation_mm,
        max_probability_percent=max_probability_percent,
        reason_text=reason_text,
        rain_periods=rain_periods,
        hourly_points=tuple(window_hourly_points),
    )


def _max_hourly_probability(points: Sequence[HourlyForecastPoint]) -> Optional[float]:
    values = [p.precipitation_probability_percent for p in points if p.precipitation_probability_percent is not None]
    return max(values, default=None)


def _max_optional(a: Optional[float], b: Optional[float]) -> Optional[float]:
    values = [v for v in (a, b) if v is not None]
    return max(values, default=None)


def _decide_risk_level(
    *,
    total_precipitation_mm: Optional[float],
    max_probability_percent: Optional[float],
    high_total_mm: float,
    high_pop_percent: float,
    cond_total_mm: float,
    cond_pop_percent: float,
) -> RiskLevel:
    pop = max_probability_percent if max_probability_percent is not None else 0.0
    total_mm = total_precipitation_mm if total_precipitation_mm is not None else 0.0

    risk = RiskLevel.LOW
    if total_mm >= high_total_mm or pop >= high_pop_percent:
        risk = RiskLevel.HIGH
    elif pop >= cond_pop_percent or total_mm >= cond_total_mm:
        risk = RiskLevel.CONDITIONAL

    if total_precipitation_mm is not None and total_precipitation_mm < 0.2:
        risk = RiskLevel.LOW

    return risk


_INTERMITTENT_PERIOD_COUNT_THRESHOLD = 3


def _format_hour(dt: datetime, base_dt: datetime) -> str:
    if dt.date() > base_dt.date():
        return f"翌{dt.hour}時"
    return f"{dt.hour}時"


def _build_reason_text(
    *,
    window_start: datetime,
    window_end: datetime,
    total_precipitation_mm: Optional[float],
    max_probability_percent: Optional[float],
    max_hourly_precipitation_mm: Optional[float] = None,
    rain_periods: Sequence[RainPeriod] = (),
) -> str:
    pop_text = f"{max_probability_percent:.0f}パーセント" if max_probability_percent is not None else "不明"
    
    if total_precipitation_mm is None:
        precip_text = "予測雨量は不明です"
    elif total_precipitation_mm < 0.2:
        precip_text = "まとまった雨量は予測されていません"
    else:
        max_hourly_text = f"、1時間最大{max_hourly_precipitation_mm:.1f}ミリ" if max_hourly_precipitation_mm is not None else ""
        precip_text = f"予測雨量合計{total_precipitation_mm:.1f}ミリ{max_hourly_text}です"

    # Use plain int hours ("5時"), not zero-padded "%H" ("05時"), so the speech
    # synthesizer does not read the leading zero aloud.
    summary = (
        f"{_format_hour(window_start, window_start)}から{_format_hour(window_end, window_start)}にかけて、"
        f"降水確率最大{pop_text}、{precip_text}"
    )
    period_text = _build_rain_period_text(window_start, window_end, rain_periods)
    if period_text is None:
        return summary
    return f"{summary}。{period_text}"


def _build_rain_period_text(
    window_start: datetime, window_end: datetime, rain_periods: Sequence[RainPeriod]
) -> Optional[str]:
    """降水が見込まれる時間帯を伝える追加文を返す(該当なしなら None)。

    3区間以上に分かれている場合は個別列挙せず「断続的に」とまとめる
    (通知が長くなりすぎるのを避けるため)。
    """
    if not rain_periods:
        return None
    if len(rain_periods) >= _INTERMITTENT_PERIOD_COUNT_THRESHOLD:
        return f"{_format_hour(window_start, window_start)}から{_format_hour(window_end, window_start)}にかけて断続的に降る見込みです"
    period_texts = [f"{_format_hour(period.start, window_start)}から{_format_hour(period.end, window_start)}" for period in rain_periods]
    return "、".join(period_texts) + "に降る見込みです"
