from datetime import datetime, timedelta, timezone

from alert_weather.analysis.onset import (
    CountdownState,
    IdleState,
    RainEventKind,
    RainingState,
    advance_countdown_state,
)
from alert_weather.datasources.base import RainPoint, RainPointKind

STAGES = (60, 30, 10, 5)
THRESHOLD = 1.0


def _forecast(now: datetime, minutes_until_onset: int, intensity_mmh: float = 2.0) -> list[RainPoint]:
    onset_time = now + timedelta(minutes=minutes_until_onset)
    return [RainPoint(valid_time=onset_time, intensity_mmh=intensity_mmh, kind=RainPointKind.FORECAST)]


def _advance(state, *, now, forecast_points, observed_mmh=0.0):
    return advance_countdown_state(
        state,
        forecast_points=forecast_points,
        observed_intensity_mmh=observed_mmh,
        now=now,
        rain_threshold_mmh=THRESHOLD,
        stages_min=STAGES,
    )


def test_idle_stays_idle_without_forecasted_rain():
    now = datetime(2026, 7, 11, tzinfo=timezone.utc)
    state, events = _advance(IdleState(), now=now, forecast_points=[])
    assert isinstance(state, IdleState)
    assert events == []


def test_idle_transitions_to_countdown_without_events_when_onset_is_far():
    now = datetime(2026, 7, 11, tzinfo=timezone.utc)
    forecast = _forecast(now, minutes_until_onset=90)
    state, events = _advance(IdleState(), now=now, forecast_points=forecast)
    assert isinstance(state, CountdownState)
    assert state.onset_time == forecast[0].valid_time
    assert state.notified_stage_minutes == frozenset()
    assert events == []


def test_idle_transition_evaluates_stages_immediately():
    # A 45-minute onset must announce the 60-minute stage on the very tick
    # that enters COUNTDOWN, not one polling cycle later.
    now = datetime(2026, 7, 11, tzinfo=timezone.utc)
    forecast = _forecast(now, minutes_until_onset=45)
    state, events = _advance(IdleState(), now=now, forecast_points=forecast)
    assert isinstance(state, CountdownState)
    assert state.notified_stage_minutes == frozenset({60})
    assert [e.stage_minutes for e in events] == [60]


def test_idle_transition_with_imminent_onset_announces_most_imminent_stage():
    # Sudden 8-minute onset: mark 60/30/10 as handled but announce only "10".
    now = datetime(2026, 7, 11, tzinfo=timezone.utc)
    forecast = _forecast(now, minutes_until_onset=8)
    state, events = _advance(IdleState(), now=now, forecast_points=forecast)
    assert isinstance(state, CountdownState)
    assert state.notified_stage_minutes == frozenset({60, 30, 10})
    assert [e.stage_minutes for e in events] == [10]


def test_countdown_notifies_stage_when_remaining_time_crosses_it():
    now = datetime(2026, 7, 11, tzinfo=timezone.utc)
    onset_time = now + timedelta(minutes=29)
    state = CountdownState(onset_time=onset_time, notified_stage_minutes=frozenset({60}), consecutive_forecast_misses=0)
    forecast = [RainPoint(valid_time=onset_time, intensity_mmh=2.0, kind=RainPointKind.FORECAST)]

    next_state, events = _advance(state, now=now, forecast_points=forecast)

    assert isinstance(next_state, CountdownState)
    assert next_state.notified_stage_minutes == frozenset({60, 30})
    assert [e.kind for e in events] == [RainEventKind.COUNTDOWN_STAGE]
    assert events[0].stage_minutes == 30


def test_countdown_forward_jump_announces_only_most_imminent_stage():
    # When a forecast update jumps the onset forward, skipped stages are marked
    # as handled but only the most imminent one is announced (announcing the
    # least imminent first would mask the urgent one in the audio layer).
    now = datetime(2026, 7, 11, tzinfo=timezone.utc)
    onset_time = now + timedelta(minutes=8)
    state = CountdownState(onset_time=onset_time, notified_stage_minutes=frozenset(), consecutive_forecast_misses=0)
    forecast = [RainPoint(valid_time=onset_time, intensity_mmh=2.0, kind=RainPointKind.FORECAST)]

    next_state, events = _advance(state, now=now, forecast_points=forecast)

    assert next_state.notified_stage_minutes == frozenset({60, 30, 10})
    assert [e.stage_minutes for e in events] == [10]


def test_countdown_does_not_renotify_same_stage():
    now = datetime(2026, 7, 11, tzinfo=timezone.utc)
    onset_time = now + timedelta(minutes=29)
    state = CountdownState(onset_time=onset_time, notified_stage_minutes=frozenset({60, 30}), consecutive_forecast_misses=0)
    forecast = [RainPoint(valid_time=onset_time, intensity_mmh=2.0, kind=RainPointKind.FORECAST)]

    _, events = _advance(state, now=now, forecast_points=forecast)

    assert events == []


def test_countdown_single_miss_does_not_cancel():
    now = datetime(2026, 7, 11, tzinfo=timezone.utc)
    onset_time = now + timedelta(minutes=20)
    state = CountdownState(onset_time=onset_time, notified_stage_minutes=frozenset({60, 30}), consecutive_forecast_misses=0)

    next_state, events = _advance(state, now=now, forecast_points=[])

    assert isinstance(next_state, CountdownState)
    assert next_state.consecutive_forecast_misses == 1
    assert next_state.onset_time == onset_time  # the onset estimate is kept
    assert events == []


def test_countdown_two_consecutive_misses_cancels():
    now = datetime(2026, 7, 11, tzinfo=timezone.utc)
    onset_time = now + timedelta(minutes=20)
    state = CountdownState(onset_time=onset_time, notified_stage_minutes=frozenset({60, 30}), consecutive_forecast_misses=1)

    next_state, events = _advance(state, now=now, forecast_points=[])

    assert isinstance(next_state, IdleState)
    assert [e.kind for e in events] == [RainEventKind.ONSET_CANCELLED]


def test_observed_rain_preempts_to_raining_from_idle():
    now = datetime(2026, 7, 11, tzinfo=timezone.utc)
    state, events = _advance(IdleState(), now=now, forecast_points=[], observed_mmh=2.0)
    assert isinstance(state, RainingState)
    assert [e.kind for e in events] == [RainEventKind.RAIN_STARTED]


def test_observed_rain_preempts_to_raining_from_countdown():
    now = datetime(2026, 7, 11, tzinfo=timezone.utc)
    countdown = CountdownState(
        onset_time=now + timedelta(minutes=10), notified_stage_minutes=frozenset(), consecutive_forecast_misses=0
    )
    state, events = _advance(countdown, now=now, forecast_points=[], observed_mmh=5.0)
    assert isinstance(state, RainingState)
    assert [e.kind for e in events] == [RainEventKind.RAIN_STARTED]


def test_raining_does_not_renotify_while_still_raining():
    now = datetime(2026, 7, 11, tzinfo=timezone.utc)
    state, events = _advance(RainingState(clear_streak_started_at=None), now=now, forecast_points=[], observed_mmh=5.0)
    assert isinstance(state, RainingState)
    assert events == []


def test_raining_clears_after_configured_duration_below_threshold():
    t0 = datetime(2026, 7, 11, tzinfo=timezone.utc)
    state = RainingState(clear_streak_started_at=None)

    state, _ = _advance(state, now=t0, forecast_points=[], observed_mmh=0.0)
    assert isinstance(state, RainingState)
    assert state.clear_streak_started_at == t0

    state, _ = _advance(state, now=t0 + timedelta(minutes=29), forecast_points=[], observed_mmh=0.0)
    assert isinstance(state, RainingState)

    state, _ = _advance(state, now=t0 + timedelta(minutes=30), forecast_points=[], observed_mmh=0.0)
    assert isinstance(state, IdleState)


def test_raining_clear_streak_resets_if_rain_resumes():
    t0 = datetime(2026, 7, 11, tzinfo=timezone.utc)
    state = RainingState(clear_streak_started_at=t0)

    state, events = _advance(state, now=t0 + timedelta(minutes=20), forecast_points=[], observed_mmh=5.0)

    assert isinstance(state, RainingState)
    assert state.clear_streak_started_at is None
    assert events == []


def test_full_scenario_countdown_stages_then_rain_starts_then_clears():
    """60->30->10->5分の全段階が順に通知され、実況降雨で RAINING に遷移し、
    降雨が止んだ後に既定の解除継続時間で IDLE に戻る一連のシナリオ。
    各段階は poll interval が stage間隔より粗くても取りこぼされないことを確認する。
    """
    t0 = datetime(2026, 7, 11, tzinfo=timezone.utc)
    onset_time = t0 + timedelta(minutes=65)
    state: object = IdleState()
    all_events = []

    def tick(now, *, observed_mmh=0.0):
        nonlocal state
        forecast = [RainPoint(valid_time=onset_time, intensity_mmh=2.0, kind=RainPointKind.FORECAST)]
        state, events = _advance(state, now=now, forecast_points=forecast, observed_mmh=observed_mmh)
        all_events.extend(events)

    tick(t0)  # onset 65 min out: no stage due yet
    assert isinstance(state, CountdownState)
    assert state.notified_stage_minutes == frozenset()

    tick(t0 + timedelta(minutes=10))  # 55 min remaining -> 60-stage due
    tick(t0 + timedelta(minutes=40))  # 25 min remaining -> 30-stage due
    tick(t0 + timedelta(minutes=57))  # 8 min remaining -> 10-stage due
    tick(t0 + timedelta(minutes=61))  # 4 min remaining -> 5-stage due

    assert [e.stage_minutes for e in all_events] == [60, 30, 10, 5]
    assert isinstance(state, CountdownState)
    assert state.notified_stage_minutes == frozenset({60, 30, 10, 5})

    rain_start_time = t0 + timedelta(minutes=65)
    tick(rain_start_time, observed_mmh=3.0)
    assert isinstance(state, RainingState)
    assert all_events[-1].kind == RainEventKind.RAIN_STARTED

    # The clear streak starts counting from the first tick observed_mmh drops
    # below the threshold, not from rain_start_time.
    clear_streak_start = rain_start_time + timedelta(minutes=5)
    tick(clear_streak_start, observed_mmh=0.0)
    assert isinstance(state, RainingState)
    assert state.clear_streak_started_at == clear_streak_start

    tick(clear_streak_start + timedelta(minutes=29), observed_mmh=0.0)
    assert isinstance(state, RainingState)  # still within the clear-duration window

    tick(clear_streak_start + timedelta(minutes=30), observed_mmh=0.0)
    assert isinstance(state, IdleState)
