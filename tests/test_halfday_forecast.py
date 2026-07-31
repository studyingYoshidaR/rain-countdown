from datetime import datetime, timedelta, timezone

from alert_weather.analysis.halfday_forecast import RiskLevel, evaluate_halfday_forecast
from alert_weather.datasources.jma_forecast import PrecipitationProbabilityPoint
from alert_weather.datasources.open_meteo import HourlyForecastPoint

JST = timezone(timedelta(hours=9))

HIGH_TOTAL_MM = 1.0
HIGH_POP_PERCENT = 50.0
COND_TOTAL_MM = 0.5
COND_POP_PERCENT = 30.0


def _evaluate(window_start, window_end, probability_points, hourly_points):
    return evaluate_halfday_forecast(
        window_start=window_start,
        window_end=window_end,
        probability_points=probability_points,
        hourly_points=hourly_points,
        high_total_mm=HIGH_TOTAL_MM,
        high_pop_percent=HIGH_POP_PERCENT,
        cond_total_mm=COND_TOTAL_MM,
        cond_pop_percent=COND_POP_PERCENT,
    )


def _hourly_series(window_start, precip_by_hour, pop=10.0):
    """時間ごとの降水量列(mm)から HourlyForecastPoint 列を作る(降水確率は一律)。"""
    return [
        HourlyForecastPoint(
            time_jst=window_start + timedelta(hours=i),
            precipitation_mm=precip_mm,
            precipitation_probability_percent=pop,
            weather_code=61 if precip_mm > 0 else 1,
        )
        for i, precip_mm in enumerate(precip_by_hour)
    ]


def test_low_risk_when_no_rain_and_low_probability():
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    probs = [PrecipitationProbabilityPoint(period_start=window_start, probability_percent=10.0)]
    hourly = [
        HourlyForecastPoint(time_jst=window_start + timedelta(hours=i), precipitation_mm=0.0, precipitation_probability_percent=10.0, weather_code=1)
        for i in range(9)
    ]

    result = _evaluate(window_start, window_end, probs, hourly)

    assert result.risk_level == RiskLevel.LOW
    assert result.total_precipitation_mm == 0.0


def test_high_risk_when_probability_exceeds_threshold():
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    probs = [
        PrecipitationProbabilityPoint(period_start=window_start, probability_percent=10.0),
        PrecipitationProbabilityPoint(period_start=window_start + timedelta(hours=6), probability_percent=60.0),
    ]
    hourly = [
        HourlyForecastPoint(time_jst=window_start + timedelta(hours=i), precipitation_mm=0.2 if i == 6 else 0.0, precipitation_probability_percent=10.0, weather_code=1)
        for i in range(9)
    ]

    result = _evaluate(window_start, window_end, probs, hourly)

    assert result.risk_level == RiskLevel.HIGH
    assert result.max_probability_percent == 60.0


def test_high_risk_when_total_precipitation_exceeds_threshold():
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    probs = [PrecipitationProbabilityPoint(period_start=window_start, probability_percent=10.0)]
    hourly = [
        HourlyForecastPoint(time_jst=window_start + timedelta(hours=i), precipitation_mm=0.6, precipitation_probability_percent=10.0, weather_code=61)
        for i in range(2)
    ]

    result = _evaluate(window_start, window_end, probs, hourly)

    assert result.risk_level == RiskLevel.HIGH
    assert result.total_precipitation_mm == 1.2


def test_conditional_risk_when_probability_between_thresholds():
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    probs = [PrecipitationProbabilityPoint(period_start=window_start, probability_percent=40.0)]
    hourly = [
        HourlyForecastPoint(time_jst=window_start + timedelta(hours=i), precipitation_mm=0.2 if i == 0 else 0.0, precipitation_probability_percent=40.0, weather_code=2)
        for i in range(9)
    ]

    result = _evaluate(window_start, window_end, probs, hourly)

    assert result.risk_level == RiskLevel.CONDITIONAL


def test_trace_drizzle_below_cond_total_with_low_pop_stays_low():
    # A single trace hour (0.3mm) with low probability must not trip CONDITIONAL
    # under the window-total rule (this is the #12 decision: C plan, 0.5mm).
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    probs = [PrecipitationProbabilityPoint(period_start=window_start, probability_percent=10.0)]
    hourly = _hourly_series(window_start, [0.3] + [0.0] * 8, pop=10.0)

    result = _evaluate(window_start, window_end, probs, hourly)

    assert result.risk_level == RiskLevel.LOW
    assert result.total_precipitation_mm == 0.3


def test_accumulated_light_rain_reaching_cond_total_is_conditional():
    # Light rain that stays below 0.5mm each hour but sums to >= 0.5mm over the
    # window is CONDITIONAL (window-total rule catches the accumulation).
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    probs = [PrecipitationProbabilityPoint(period_start=window_start, probability_percent=10.0)]
    hourly = _hourly_series(window_start, [0.1] * 6 + [0.0] * 3, pop=10.0)

    result = _evaluate(window_start, window_end, probs, hourly)

    assert result.risk_level == RiskLevel.CONDITIONAL
    assert round(result.total_precipitation_mm, 1) == 0.6


def test_cond_total_boundary_is_inclusive():
    # Exactly cond_total_mm (0.5mm) counts as CONDITIONAL (>= boundary).
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    probs = [PrecipitationProbabilityPoint(period_start=window_start, probability_percent=10.0)]
    hourly = _hourly_series(window_start, [0.5] + [0.0] * 8, pop=10.0)

    result = _evaluate(window_start, window_end, probs, hourly)

    assert result.risk_level == RiskLevel.CONDITIONAL


def test_points_outside_window_are_excluded():
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    probs = [PrecipitationProbabilityPoint(period_start=window_start - timedelta(hours=12), probability_percent=90.0)]
    hourly = [
        HourlyForecastPoint(time_jst=window_start - timedelta(hours=1), precipitation_mm=50.0, precipitation_probability_percent=100.0, weather_code=63),
        HourlyForecastPoint(time_jst=window_start + timedelta(hours=1), precipitation_mm=0.0, precipitation_probability_percent=5.0, weather_code=1),
    ]

    result = _evaluate(window_start, window_end, probs, hourly)

    assert result.risk_level == RiskLevel.LOW
    assert result.total_precipitation_mm == 0.0


def test_reason_text_contains_hours_and_values():
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    hourly = [
        HourlyForecastPoint(time_jst=window_start, precipitation_mm=0.5, precipitation_probability_percent=40.0, weather_code=2)
    ]

    result = _evaluate(window_start, window_end, [], hourly)

    assert "12" in result.reason_text
    assert "21" in result.reason_text
    assert "予測雨量合計0.5ミリ" in result.reason_text
    assert "1時間最大0.5ミリ" in result.reason_text

def test_reason_text_uses_negligible_rain_phrase():
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    probs = [PrecipitationProbabilityPoint(period_start=window_start, probability_percent=60.0)]
    hourly = [
        HourlyForecastPoint(time_jst=window_start, precipitation_mm=0.1, precipitation_probability_percent=60.0, weather_code=2)
    ]

    result = _evaluate(window_start, window_end, probs, hourly)

    # With total_mm=0.1, it gets downgraded to LOW.
    assert result.risk_level == RiskLevel.LOW
    assert "まとまった雨量は予測されていません" in result.reason_text

def test_reason_text_uses_unknown_phrase_when_hourly_data_is_missing():
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    probs = [PrecipitationProbabilityPoint(period_start=window_start, probability_percent=60.0)]

    result = _evaluate(window_start, window_end, probs, [])

    # Without hourly data, it remains HIGH based on probability.
    assert result.risk_level == RiskLevel.HIGH
    assert "予測雨量は不明" in result.reason_text

def test_reason_text_formats_next_day_correctly():
    window_start = datetime(2026, 7, 11, 20, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    probs = [PrecipitationProbabilityPoint(period_start=window_start, probability_percent=60.0)]
    hourly = [
        HourlyForecastPoint(time_jst=window_start, precipitation_mm=0.1, precipitation_probability_percent=60.0, weather_code=2)
    ]
    
    result = _evaluate(window_start, window_end, probs, hourly)

    assert "20時から翌5時にかけて" in result.reason_text


def test_rain_period_single_block_merges_consecutive_hours():
    # Rain flagged (by probability) at hours 14,15,16 -> one period 14時〜17時.
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    hourly = [
        HourlyForecastPoint(
            time_jst=window_start + timedelta(hours=i),
            precipitation_mm=0.0,
            precipitation_probability_percent=60.0 if 2 <= i <= 4 else 5.0,
            weather_code=1,
        )
        for i in range(9)
    ]

    result = _evaluate(window_start, window_end, [], hourly)

    assert len(result.rain_periods) == 1
    period = result.rain_periods[0]
    assert period.start.hour == 14
    assert period.end.hour == 17
    assert "14時から17時" in result.reason_text
    assert "断続的" not in result.reason_text


def test_rain_period_no_rain_hours_yields_no_periods():
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    hourly = _hourly_series(window_start, [0.0] * 9, pop=5.0)

    result = _evaluate(window_start, window_end, [], hourly)

    assert result.rain_periods == ()
    assert "見込みです" not in result.reason_text


def test_rain_period_three_or_more_blocks_uses_intermittent_phrasing():
    # Alternating rain/no-rain hours -> 3+ separate blocks -> "断続的に" summary
    # instead of enumerating each block (per user example: "9時間先まで断続的に").
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    # hours 0,2,4,6,8 rain (5 isolated single-hour blocks); the rest dry.
    hourly = [
        HourlyForecastPoint(
            time_jst=window_start + timedelta(hours=i),
            precipitation_mm=0.0,
            precipitation_probability_percent=60.0 if i % 2 == 0 else 5.0,
            weather_code=1,
        )
        for i in range(9)
    ]

    result = _evaluate(window_start, window_end, [], hourly)

    assert len(result.rain_periods) == 5
    assert "断続的に" in result.reason_text
    assert f"{window_start.hour}時から{window_end.hour}時にかけて断続的に" in result.reason_text


def test_rain_period_two_blocks_lists_each_period():
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    # hours 0-1 rain, hours 5-6 rain, rest dry -> 2 blocks, both listed.
    hourly = [
        HourlyForecastPoint(
            time_jst=window_start + timedelta(hours=i),
            precipitation_mm=0.0,
            precipitation_probability_percent=60.0 if i in (0, 1, 5, 6) else 5.0,
            weather_code=1,
        )
        for i in range(9)
    ]

    result = _evaluate(window_start, window_end, [], hourly)

    assert len(result.rain_periods) == 2
    assert "12時から14時" in result.reason_text
    assert "17時から19時" in result.reason_text
    assert "断続的" not in result.reason_text


def test_rain_period_falls_back_to_forecast_blocks_when_no_hourly_data():
    # DS4 (hourly) unavailable; DS3 (6-hour blocks) provides coarse period info.
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    probs = [
        PrecipitationProbabilityPoint(period_start=window_start, probability_percent=60.0),
        PrecipitationProbabilityPoint(period_start=window_start + timedelta(hours=6), probability_percent=10.0),
    ]

    result = _evaluate(window_start, window_end, probs, [])

    assert len(result.rain_periods) == 1
    assert result.rain_periods[0].start == window_start
    assert result.rain_periods[0].end == window_start + timedelta(hours=6)
    assert "12時から18時" in result.reason_text


def test_rain_period_precipitation_amount_alone_triggers_period():
    # A hour with precipitation_mm > 0 but low probability still counts as rain
    # (matches the existing CONDITIONAL rule's "OR" semantics).
    window_start = datetime(2026, 7, 11, 12, tzinfo=JST)
    window_end = window_start + timedelta(hours=9)
    hourly = _hourly_series(window_start, [0.0, 0.2] + [0.0] * 7, pop=5.0)

    result = _evaluate(window_start, window_end, [], hourly)

    assert len(result.rain_periods) == 1
    assert result.rain_periods[0].start.hour == 13
