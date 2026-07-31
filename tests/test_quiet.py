from datetime import datetime

from alert_weather.core.config import QuietHoursConfig, QuietSuppressionConfig
from alert_weather.core.quiet import is_quiet_now, should_suppress
from alert_weather.core.timeutil import JST

NIGHT = datetime(2026, 7, 11, 2, 0, tzinfo=JST)
DAY = datetime(2026, 7, 11, 12, 0, tzinfo=JST)


def _quiet_config(*, enabled: bool = True, override_enabled: bool = True, override_mmh: float = 10.0) -> QuietHoursConfig:
    return QuietHoursConfig(
        enabled=enabled,
        window_jst=("23:00", "06:00"),
        suppress=QuietSuppressionConfig(
            countdown_stage=True,
            rain_started=False,
            onset_cancelled=True,
            thunder_started=False,
            thunder_cleared=True,
            halfday=False,
            system=True,
        ),
        strong_rain_override_enabled=override_enabled,
        strong_rain_override_mmh=override_mmh,
    )


def test_is_quiet_now_inside_window():
    assert is_quiet_now(_quiet_config(), NIGHT) is True


def test_is_quiet_now_outside_window():
    assert is_quiet_now(_quiet_config(), DAY) is False


def test_is_quiet_now_disabled():
    assert is_quiet_now(_quiet_config(enabled=False), NIGHT) is False


def test_suppresses_suppressed_type_at_night():
    assert should_suppress(_quiet_config(), type_suppressed=True, now_jst=NIGHT) is True


def test_does_not_suppress_during_daytime():
    assert should_suppress(_quiet_config(), type_suppressed=True, now_jst=DAY) is False


def test_does_not_suppress_unsuppressed_type_at_night():
    assert should_suppress(_quiet_config(), type_suppressed=False, now_jst=NIGHT) is False


def test_strong_rain_override_bypasses_suppression():
    assert (
        should_suppress(_quiet_config(), type_suppressed=True, now_jst=NIGHT, forecast_intensity_mmh=10.0) is False
    )


def test_strong_rain_below_threshold_stays_suppressed():
    assert (
        should_suppress(_quiet_config(), type_suppressed=True, now_jst=NIGHT, forecast_intensity_mmh=9.9) is True
    )


def test_disabled_override_keeps_suppression_even_for_strong_rain():
    quiet = _quiet_config(override_enabled=False)
    assert should_suppress(quiet, type_suppressed=True, now_jst=NIGHT, forecast_intensity_mmh=50.0) is True
