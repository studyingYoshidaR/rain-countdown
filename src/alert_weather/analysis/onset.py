"""G1(降雨カウントダウン通知)の状態機械。

IDLE / COUNTDOWN / RAINING の3状態。
状態ごとに保持する値が異なる(非直交な組み合わせを避けるため)、
状態は共通基底を持つ不変(frozen)データクラスの直和型として表現する。
本モジュールはネットワークI/Oを一切行わず、純粋関数のみで構成する。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Dict, FrozenSet, Optional, Sequence, Union

from alert_weather.datasources.base import RainPoint


@dataclass(frozen=True)
class IdleState:
    """降雨予測が無い状態。"""


@dataclass(frozen=True)
class CountdownState:
    """降雨開始が予測されており、カウントダウン中の状態。"""

    onset_time: datetime
    notified_stage_minutes: FrozenSet[int]
    consecutive_forecast_misses: int


@dataclass(frozen=True)
class RainingState:
    """実況で降雨開始を検知した状態。"""

    clear_streak_started_at: Optional[datetime]


CountdownMachineState = Union[IdleState, CountdownState, RainingState]


class RainEventKind(Enum):
    """G1状態機械が発生させる通知イベントの種別。"""

    COUNTDOWN_STAGE = "countdown_stage"
    ONSET_CANCELLED = "onset_cancelled"
    RAIN_STARTED = "rain_started"


@dataclass(frozen=True)
class RainEvent:
    """通知が必要な状態遷移を表す。"""

    kind: RainEventKind
    stage_minutes: Optional[int] = None
    onset_time: Optional[datetime] = None


def _first_onset_time(forecast_points: Sequence[RainPoint], threshold_mmh: float) -> Optional[datetime]:
    """予測時系列のうち、閾値以上となる最初の時刻を返す。無ければ None。"""
    exceeding_points = (point for point in forecast_points if point.intensity_mmh >= threshold_mmh)
    return min((point.valid_time for point in exceeding_points), default=None)


def _notify_due_stages(
    onset_time: datetime,
    notified_stage_minutes: FrozenSet[int],
    stages_min: Sequence[int],
    now: datetime,
) -> tuple[FrozenSet[int], list[RainEvent]]:
    """残り時間が段階を下回っており未通知の段階を検出し、通知イベントを生成する。

    複数の段階が同時に到来した場合(予測の急な前倒し等)は、全段階を通知済みに
    しつつ「最も差し迫った段階」1件だけをイベント化する。全件をイベント化すると
    緊急度の低い段階(例:60分前)から順に再生依頼され、音声層の同優先度破棄に
    よってより緊急な段階(例:10分前)が無音で失われるため。
    """
    remaining_minutes = (onset_time - now).total_seconds() / 60.0
    due_stages = [
        stage_minutes
        for stage_minutes in stages_min
        if remaining_minutes <= stage_minutes and stage_minutes not in notified_stage_minutes
    ]
    if not due_stages:
        return notified_stage_minutes, []

    newly_notified = frozenset(set(notified_stage_minutes) | set(due_stages))
    most_imminent_stage = min(due_stages)
    events = [RainEvent(kind=RainEventKind.COUNTDOWN_STAGE, stage_minutes=most_imminent_stage, onset_time=onset_time)]
    return newly_notified, events


def advance_countdown_state(
    state: CountdownMachineState,
    *,
    forecast_points: Sequence[RainPoint],
    observed_intensity_mmh: float,
    now: datetime,
    rain_threshold_mmh: float,
    stages_min: Sequence[int],
    forecast_miss_tolerance: int = 2,
    rain_clear_duration: timedelta = timedelta(minutes=30),
) -> tuple[CountdownMachineState, list[RainEvent]]:
    """現在の状態と最新の観測・予測データから、次の状態と発生した通知イベントを計算する。"""
    is_raining_now = observed_intensity_mmh >= rain_threshold_mmh

    if is_raining_now:
        if isinstance(state, RainingState):
            return RainingState(clear_streak_started_at=None), []
        return RainingState(clear_streak_started_at=None), [RainEvent(kind=RainEventKind.RAIN_STARTED)]

    if isinstance(state, RainingState):
        return _advance_raining_state(state, now=now, rain_clear_duration=rain_clear_duration)

    onset_time = _first_onset_time(forecast_points, rain_threshold_mmh)

    if isinstance(state, IdleState):
        return _advance_idle_state(onset_time, now=now, stages_min=stages_min)

    return _advance_countdown_state(
        state,
        onset_time=onset_time,
        now=now,
        stages_min=stages_min,
        forecast_miss_tolerance=forecast_miss_tolerance,
    )


def _advance_raining_state(
    state: RainingState, *, now: datetime, rain_clear_duration: timedelta
) -> tuple[CountdownMachineState, list[RainEvent]]:
    clear_streak_started_at = state.clear_streak_started_at or now
    if now - clear_streak_started_at >= rain_clear_duration:
        return IdleState(), []
    return RainingState(clear_streak_started_at=clear_streak_started_at), []


def _advance_idle_state(
    onset_time: Optional[datetime], *, now: datetime, stages_min: Sequence[int]
) -> tuple[CountdownMachineState, list[RainEvent]]:
    if onset_time is None:
        return IdleState(), []
    # Evaluate stages immediately on entering COUNTDOWN. Without this, a sudden
    # near-term onset (e.g. 8 minutes ahead) would stay silent until the next
    # polling cycle, wasting most of the remaining lead time.
    notified_stage_minutes, events = _notify_due_stages(onset_time, frozenset(), stages_min, now)
    next_state = CountdownState(
        onset_time=onset_time,
        notified_stage_minutes=notified_stage_minutes,
        consecutive_forecast_misses=0,
    )
    return next_state, events


def _advance_countdown_state(
    state: CountdownState,
    *,
    onset_time: Optional[datetime],
    now: datetime,
    stages_min: Sequence[int],
    forecast_miss_tolerance: int,
) -> tuple[CountdownMachineState, list[RainEvent]]:
    if onset_time is None:
        misses = state.consecutive_forecast_misses + 1
        if misses >= forecast_miss_tolerance:
            return IdleState(), [RainEvent(kind=RainEventKind.ONSET_CANCELLED)]
        return replace(state, consecutive_forecast_misses=misses), []

    notified_stage_minutes, events = _notify_due_stages(onset_time, state.notified_stage_minutes, stages_min, now)
    next_state = CountdownState(
        onset_time=onset_time,
        notified_stage_minutes=notified_stage_minutes,
        consecutive_forecast_misses=0,
    )
    return next_state, events


def state_to_dict(state: CountdownMachineState) -> Dict[str, Any]:
    """状態をJSON化可能な辞書に変換する(状態永続化用)。"""
    if isinstance(state, IdleState):
        return {"kind": "idle"}
    if isinstance(state, CountdownState):
        return {
            "kind": "countdown",
            "onset_time": state.onset_time.isoformat(),
            "notified_stage_minutes": sorted(state.notified_stage_minutes),
            "consecutive_forecast_misses": state.consecutive_forecast_misses,
        }
    if isinstance(state, RainingState):
        clear_streak_started_at = state.clear_streak_started_at
        return {
            "kind": "raining",
            "clear_streak_started_at": clear_streak_started_at.isoformat() if clear_streak_started_at else None,
        }
    raise TypeError(f"unknown state type: {type(state)!r}")


def state_from_dict(data: Optional[Dict[str, Any]]) -> CountdownMachineState:
    """`state_to_dict` の逆変換。data が None または空なら IdleState を返す。"""
    if not data:
        return IdleState()

    kind = data["kind"]
    if kind == "idle":
        return IdleState()
    if kind == "countdown":
        return CountdownState(
            onset_time=datetime.fromisoformat(data["onset_time"]),
            notified_stage_minutes=frozenset(data["notified_stage_minutes"]),
            consecutive_forecast_misses=data["consecutive_forecast_misses"],
        )
    if kind == "raining":
        clear_streak_started_at_raw = data["clear_streak_started_at"]
        return RainingState(
            clear_streak_started_at=(
                datetime.fromisoformat(clear_streak_started_at_raw) if clear_streak_started_at_raw else None
            )
        )
    raise ValueError(f"unknown state kind: {kind!r}")
