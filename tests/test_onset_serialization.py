from datetime import datetime, timezone

from alert_weather.analysis.onset import (
    CountdownState,
    IdleState,
    RainingState,
    state_from_dict,
    state_to_dict,
)


def test_idle_round_trip():
    assert state_from_dict(state_to_dict(IdleState())) == IdleState()


def test_none_or_empty_deserializes_to_idle():
    assert state_from_dict(None) == IdleState()
    assert state_from_dict({}) == IdleState()


def test_countdown_round_trip():
    state = CountdownState(
        onset_time=datetime(2026, 7, 11, 12, 0, tzinfo=timezone.utc),
        notified_stage_minutes=frozenset({60, 30}),
        consecutive_forecast_misses=1,
    )
    assert state_from_dict(state_to_dict(state)) == state


def test_raining_round_trip_with_and_without_clear_streak():
    state_a = RainingState(clear_streak_started_at=None)
    assert state_from_dict(state_to_dict(state_a)) == state_a

    state_b = RainingState(clear_streak_started_at=datetime(2026, 7, 11, 12, 0, tzinfo=timezone.utc))
    assert state_from_dict(state_to_dict(state_b)) == state_b
