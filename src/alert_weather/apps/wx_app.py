"""降雨予測・通知システム 本体エントリポイント。

G1(降雨カウントダウン・雷注意報)・G2(半日降雨リスク判定)・IPC・(任意で)GUIを
単一プロセス内のスレッドとして動かす。
"""

from __future__ import annotations

import argparse
import logging
import random
import subprocess
import sys
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from alert_weather.analysis.halfday_forecast import HalfdayForecastResult, RiskLevel, evaluate_halfday_forecast
from alert_weather.analysis.onset import (
    CountdownMachineState,
    IdleState,
    RainEvent,
    RainEventKind,
    advance_countdown_state,
    state_from_dict,
    state_to_dict,
)
from alert_weather.core.config import AppConfig, ConfigError, ConfigStore, ensure_config_exists
from alert_weather.core.quiet import should_suppress
from alert_weather.core.scheduler import find_due_run_time
from alert_weather.core.state import StateStore
from alert_weather.core.timeutil import to_jst, utc_now
from alert_weather.datasources.base import SourceUnavailableError
from alert_weather.datasources.jma_forecast import JmaForecastSource
from alert_weather.datasources.jma_nowcast import JmaNowcastSource, NowcastFrames
from alert_weather.datasources.jma_warning import ThunderWarningSource
from alert_weather.datasources.open_meteo import OpenMeteoSource
from alert_weather.ipc.client import IpcConnectionError, send_command
from alert_weather.ipc.protocol import IpcRequest, IpcResponse
from alert_weather.ipc.server import IpcServer
from alert_weather.notify.base import Announcement, Priority
from alert_weather.notify.phrases import PhraseBook, PhraseResolutionError, load_audio_generator_module
from alert_weather.notify.voice import VoiceNotifier, load_audio_player_module

logger = logging.getLogger(__name__)


class SimulationDisabledError(Exception):
    """simulation.enabled が false のときに simulate_* が呼ばれたことを表す。"""

# Project root is 4 levels up from src/alert_weather/apps/wx_app.py.
PROJECT_ROOT = Path(__file__).resolve().parents[3]

RAIN_MONITOR_INTERVAL_SEC = 300
RAIN_MONITOR_JITTER_SEC = 30
HALFDAY_SCHEDULER_INTERVAL_SEC = 60
# Notify "monitoring lost" after 30 minutes of consecutive 5-minute poll failures (FR-4.2).
MONITORING_LOST_THRESHOLD = 6

HALFDAY_RISK_PHRASE_IDS = {
    RiskLevel.LOW: "halfday_low",
    RiskLevel.CONDITIONAL: "halfday_conditional",
    RiskLevel.HIGH: "halfday_high",
}

# Keys settable via IPC "set_config" / GUI 設定タブ. A whitelist prevents the
# generic config-editing endpoint from exposing keys that need dedicated
# validation or aren't meant to change at runtime (e.g. audio.module_dir).
SET_CONFIG_ALLOWED_KEYS = frozenset(
    {
        "location.lat",
        "location.lon",
        "quiet_hours.enabled",
        "quiet_hours.window_jst",
        "quiet_hours.suppress.countdown_stage",
        "quiet_hours.suppress.rain_started",
        "quiet_hours.suppress.onset_cancelled",
        "quiet_hours.suppress.thunder_started",
        "quiet_hours.suppress.thunder_cleared",
        "quiet_hours.suppress.halfday",
        "quiet_hours.suppress.system",
        "quiet_hours.strong_rain_override_enabled",
        "quiet_hours.strong_rain_override_mmh",
        "halfday_forecast.run_times_jst",
        "audio.chime_info_path",
        "audio.chime_urgent_path",
    }
)

# Chime identifier -> bundled default WAV filename under assets/voice/. Used as
# the fallback when audio.chime_{info,urgent}_path is unset in config.yaml.
_DEFAULT_CHIME_FILENAMES = {
    "info": "chime_info.wav",
    "urgent": "chime_urgent.wav",
}


def _countdown_stage_phrase_id(stage_minutes: int) -> str:
    """カウントダウン段階(分)に対応するテキストマスタの文言IDを返す。"""
    return f"countdown_{stage_minutes}"


EVENT_LOG_MAX_ENTRIES = 50


@dataclass(frozen=True)
class EventLogEntry:
    """ダッシュボードのイベントログ1行分(通知送出のたび記録)。"""

    timestamp: datetime
    text: str


# Identifiers for each external data source, used as keys in StatusSnapshot.source_statuses.
SOURCE_NOWCAST = "nowcast"  # DS1: 気象庁 高解像度降水ナウキャスト(G1)
SOURCE_THUNDER = "thunder"  # DS6: 気象庁 警報・注意報(雷)
SOURCE_FORECAST = "forecast"  # DS3: 気象庁 府県天気予報(降水確率, G2)
SOURCE_OPEN_METEO = "open_meteo"  # DS4: Open-Meteo(時系列降水量, G2)
SOURCE_IDS = (SOURCE_NOWCAST, SOURCE_THUNDER, SOURCE_FORECAST, SOURCE_OPEN_METEO)


@dataclass(frozen=True)
class SourceStatus:
    """各データソースの直近の取得状況(ダッシュボードのステータス表示用)。

    ok は最後の取得試行の成否。None は「まだ一度も取得していない」ことを表す。
    last_success は最後に成功した時刻、last_attempt は最後に試行した時刻(成否問わず)。
    """

    ok: Optional[bool] = None
    last_success: Optional[datetime] = None
    last_attempt: Optional[datetime] = None


def _initial_source_statuses() -> Dict[str, SourceStatus]:
    return {source_id: SourceStatus() for source_id in SOURCE_IDS}


@dataclass
class StatusSnapshot:
    """GUI/IPCの `status` コマンドが参照する現在状態のスナップショット。"""

    countdown_state: CountdownMachineState = field(default_factory=IdleState)
    thunder_active: Optional[bool] = None
    last_halfday_result: Optional[HalfdayForecastResult] = None
    rain_monitor_ok: bool = True
    event_log: Tuple[EventLogEntry, ...] = ()
    source_statuses: Dict[str, SourceStatus] = field(default_factory=_initial_source_statuses)


class StatusBoard:
    """スレッド間で共有する状態のスレッドセーフなホルダ。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._snapshot = StatusSnapshot()

    def get(self) -> StatusSnapshot:
        with self._lock:
            # Copy the mutable source_statuses dict so callers can't mutate shared state.
            return replace(self._snapshot, source_statuses=dict(self._snapshot.source_statuses))

    def update(self, **changes: Any) -> None:
        with self._lock:
            for key, value in changes.items():
                # Reject unknown field names so a typo fails loudly instead of
                # silently creating a new attribute nobody reads.
                if not hasattr(self._snapshot, key):
                    raise AttributeError(f"unknown status field: {key}")
                setattr(self._snapshot, key, value)

    def append_event_log(self, text: str, *, timestamp: datetime) -> None:
        """イベントログへ1行追記する(直近 EVENT_LOG_MAX_ENTRIES 件のみ保持)。"""
        with self._lock:
            entry = EventLogEntry(timestamp=timestamp, text=text)
            self._snapshot.event_log = (*self._snapshot.event_log, entry)[-EVENT_LOG_MAX_ENTRIES:]

    def record_source_result(self, source_id: str, *, ok: bool, at: datetime) -> None:
        """データソースの取得試行結果を記録する(成功時刻は成功時のみ更新)。"""
        with self._lock:
            previous = self._snapshot.source_statuses.get(source_id, SourceStatus())
            last_success = at if ok else previous.last_success
            updated = dict(self._snapshot.source_statuses)
            updated[source_id] = SourceStatus(ok=ok, last_success=last_success, last_attempt=at)
            self._snapshot.source_statuses = updated


class WeatherAlertApp:
    """G1/G2/IPCを統合し、常駐プロセスとして稼働させるアプリケーション本体。"""

    def __init__(
        self,
        *,
        config_store: ConfigStore,
        state_store: StateStore,
        phrase_book: PhraseBook,
        notifier: VoiceNotifier,
        nowcast_source: JmaNowcastSource,
        warning_source: ThunderWarningSource,
        forecast_source: JmaForecastSource,
        open_meteo_source: OpenMeteoSource,
        project_root: Path = PROJECT_ROOT,
    ):
        self._config_store = config_store
        self._state_store = state_store
        self._phrase_book = phrase_book
        self._project_root = project_root
        self._notifier = notifier
        self._nowcast_source = nowcast_source
        self._warning_source = warning_source
        self._forecast_source = forecast_source
        self._open_meteo_source = open_meteo_source

        self._shutdown_event = threading.Event()
        self._status_board = StatusBoard()
        self._threads: List[threading.Thread] = []
        self._ipc_server: Optional[IpcServer] = None
        self._visible_event = threading.Event()
        self._restart_requested = False

        self._rain_monitor_failure_count = 0
        self._monitoring_lost_notified = False

    @property
    def config_store(self) -> ConfigStore:
        return self._config_store

    @property
    def status_board(self) -> StatusBoard:
        return self._status_board

    def is_visible_requested(self) -> bool:
        return self._visible_event.is_set()

    def is_restart_requested(self) -> bool:
        """`stop` (単純終了) と `restart` (終了後に新プロセスを起動) を main() が区別するためのフラグ。"""
        return self._restart_requested

    def request_show(self) -> None:
        self._visible_event.set()

    def request_hide(self) -> None:
        self._visible_event.clear()

    def toggle_visibility(self) -> None:
        if self._visible_event.is_set():
            self._visible_event.clear()
        else:
            self._visible_event.set()

    def request_stop(self) -> None:
        self._shutdown_event.set()

    def request_restart(self) -> None:
        self._restart_requested = True
        self._shutdown_event.set()

    def prewarm_voice_cache(self) -> List[str]:
        """音声キャッシュのプリウォームを実行する。合成できなかった文言IDの一覧を返す。"""
        return self._phrase_book.prewarm()

    def test_voice(self) -> None:
        """テスト用の音声通知を1件送出する(GUI/CLIから直接呼べる公開版)。"""
        self._notify_phrase("voice_test", priority=Priority.RAIN_NOW)

    def set_config(self, updates: Dict[str, Any]) -> AppConfig:
        """設定項目をドット区切りパスで更新する(GUI設定タブ/IPC set_config から使う公開版)。

        SET_CONFIG_ALLOWED_KEYS に無いキーが含まれる場合は ConfigError を送出する。
        """
        unknown_keys = set(updates) - SET_CONFIG_ALLOWED_KEYS
        if unknown_keys:
            raise ConfigError(f"変更できない設定項目です: {sorted(unknown_keys)}")
        new_config = self._config_store.set_config(updates)
        # Reflect chime path changes into the already-constructed PhraseBook so
        # the next notification uses the new WAV without requiring a restart.
        if {"audio.chime_info_path", "audio.chime_urgent_path"} & set(updates):
            for chime, path in _resolve_chime_paths(new_config, self._project_root).items():
                self._phrase_book.set_chime_path(chime, path)
        return new_config

    def fetch_nowcast_frames(self) -> NowcastFrames:
        """雨雲マップ用に最新basetime/validtime一覧を取得する(GUI地図タブから使う公開版)。

        取得失敗・鮮度異常時は SourceUnavailableError を送出する(呼び出し側で処理)。
        """
        return self._nowcast_source.fetch_forecast_frames()

    # --- simulation (manual verification without waiting for real data) --------

    def simulate_countdown_stage(self, stage_minutes: int) -> None:
        """G1のカウントダウン段階通知を実データ・実状態機械を経由せず疑似発火する。"""
        self._check_simulation_enabled()
        self._notify_simulated(_countdown_stage_phrase_id(stage_minutes), priority=Priority.COUNTDOWN)

    def simulate_rain_started(self) -> None:
        """G1の降雨開始通知を疑似発火する。"""
        self._check_simulation_enabled()
        self._notify_simulated("rain_started", priority=Priority.RAIN_NOW)

    def simulate_onset_cancelled(self) -> None:
        """G1の降雨予測解除通知を疑似発火する。"""
        self._check_simulation_enabled()
        self._notify_simulated("onset_cancelled", priority=Priority.COUNTDOWN)

    def simulate_thunder(self, active: bool) -> None:
        """雷注意報の発表/解除通知を疑似発火する(実際の監視状態は変更しない)。"""
        self._check_simulation_enabled()
        phrase_id = "thunder_started" if active else "thunder_cleared"
        self._notify_simulated(phrase_id, priority=Priority.THUNDER)

    def simulate_halfday(self, risk_level: RiskLevel, *, hours: int) -> None:
        """G2判定結果を実データ取得を経由せず疑似発火する。"""
        self._check_simulation_enabled()
        phrase_id = HALFDAY_RISK_PHRASE_IDS[risk_level]
        self._notify_simulated(phrase_id, priority=Priority.HALFDAY, hours=hours)

    def _check_simulation_enabled(self) -> None:
        if not self._config_store.current.simulation.enabled:
            raise SimulationDisabledError("simulation.enabled が false のため実行できません")

    def _notify_simulated(self, phrase_id: str, *, priority: Priority, **slot_values: Any) -> None:
        """simulation_prefix を前置した上で文言を通知する(シミュレーションと明示するため)。"""
        prefix = self._resolve_phrase_safe("simulation_prefix", priority=priority)
        body = self._resolve_phrase_safe(phrase_id, priority=priority, **slot_values)
        if body is None:
            return
        announcement = body if prefix is None else self._phrase_book.combine(prefix, body, priority=priority)
        self._notify(announcement)

    # --- startup / shutdown -----------------------------------------------------

    def start(self, *, ipc_port: int) -> None:
        """IPCサーバと各監視スレッドを起動する。ポート使用中の場合は OSError を送出する。"""
        self._ipc_server = IpcServer(port=ipc_port, handle_request=self.handle_ipc_request)
        self._ipc_server.start()

        self._threads = [
            threading.Thread(target=self._run_rain_monitor_loop, daemon=True, name="rain-monitor"),
            threading.Thread(target=self._run_warning_watcher_loop, daemon=True, name="warning-watcher"),
            threading.Thread(target=self._run_halfday_scheduler_loop, daemon=True, name="halfday-scheduler"),
        ]
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        """全スレッドとIPCサーバを停止する。"""
        self._shutdown_event.set()
        for thread in self._threads:
            thread.join(timeout=5.0)
        if self._ipc_server is not None:
            self._ipc_server.stop()

    def wait_for_shutdown(self, timeout: Optional[float] = None) -> bool:
        return self._shutdown_event.wait(timeout=timeout)

    def _sleep_with_jitter(self, base_seconds: float, jitter_seconds: float) -> None:
        delay = base_seconds + random.uniform(0, jitter_seconds)
        self._shutdown_event.wait(timeout=delay)

    def _reload_config_if_changed(self) -> None:
        """設定ファイルの変更を検知して再読込する(FR-4.3のホットリロード)。"""
        try:
            if self._config_store.reload_if_changed():
                logger.info("設定ファイルの変更を検知し、再読込しました。")
        except Exception:
            # Keep running with the previous config; the file may be mid-edit.
            logger.exception("設定ファイルの再読込に失敗しました(直前の設定で継続します)。")

    def _is_suppressed_now(self, type_suppressed: bool, *, forecast_intensity_mmh: float = 0.0) -> bool:
        """この瞬間、指定種別の通知を抑止時間帯設定により抑止すべきかを返す。"""
        return should_suppress(
            self._config_store.current.quiet_hours,
            type_suppressed=type_suppressed,
            now_jst=to_jst(utc_now()),
            forecast_intensity_mmh=forecast_intensity_mmh,
        )

    # --- G1: rain countdown ------------------------------------------

    def _run_rain_monitor_loop(self) -> None:
        countdown_state = state_from_dict(self._state_store.get("countdown_state"))
        while not self._shutdown_event.is_set():
            self._reload_config_if_changed()
            try:
                countdown_state = self._rain_monitor_tick(countdown_state)
            except Exception:
                # A malformed upstream response must not kill the monitor thread
                # (NFR-1); log it and keep the previous state for the next tick.
                logger.exception("降雨監視の周期処理で想定外のエラーが発生しました。監視は継続します。")
            self._sleep_with_jitter(RAIN_MONITOR_INTERVAL_SEC, RAIN_MONITOR_JITTER_SEC)

    def _rain_monitor_tick(self, countdown_state: CountdownMachineState) -> CountdownMachineState:
        config = self._config_store.current
        lat, lon = config.location.lat, config.location.lon

        try:
            forecast_points = self._nowcast_source.fetch(lat, lon)
            observed_point = self._nowcast_source.fetch_latest_observed(lat, lon)
        except SourceUnavailableError as error:
            self._status_board.record_source_result(SOURCE_NOWCAST, ok=False, at=utc_now())
            self._handle_rain_monitor_failure(error)
            return countdown_state

        self._status_board.record_source_result(SOURCE_NOWCAST, ok=True, at=utc_now())
        self._handle_rain_monitor_recovery()

        next_state, events = advance_countdown_state(
            countdown_state,
            forecast_points=forecast_points,
            observed_intensity_mmh=observed_point.intensity_mmh,
            now=utc_now(),
            rain_threshold_mmh=config.countdown.rain_threshold_mmh,
            stages_min=config.countdown.stages_min,
        )

        max_forecast_intensity = max((p.intensity_mmh for p in forecast_points), default=0.0)
        for event in events:
            self._handle_rain_event(event, config=config, max_forecast_intensity=max_forecast_intensity)

        self._state_store.set("countdown_state", state_to_dict(next_state))
        self._status_board.update(countdown_state=next_state)
        return next_state

    def _handle_rain_event(self, event: RainEvent, *, config: AppConfig, max_forecast_intensity: float) -> None:
        suppress = config.quiet_hours.suppress

        if event.kind == RainEventKind.COUNTDOWN_STAGE:
            self._handle_countdown_stage_event(event, config=config, max_forecast_intensity=max_forecast_intensity)
        elif event.kind == RainEventKind.ONSET_CANCELLED:
            if config.countdown.notify_cancel and not self._is_suppressed_now(suppress.onset_cancelled):
                self._notify_phrase("onset_cancelled", priority=Priority.COUNTDOWN)
        elif event.kind == RainEventKind.RAIN_STARTED:
            if not self._is_suppressed_now(suppress.rain_started, forecast_intensity_mmh=max_forecast_intensity):
                self._notify_phrase("rain_started", priority=Priority.RAIN_NOW)

    def _handle_countdown_stage_event(
        self, event: RainEvent, *, config: AppConfig, max_forecast_intensity: float
    ) -> None:
        if self._is_suppressed_now(
            config.quiet_hours.suppress.countdown_stage, forecast_intensity_mmh=max_forecast_intensity
        ):
            return

        announcement = self._resolve_phrase_safe(
            _countdown_stage_phrase_id(event.stage_minutes), priority=Priority.COUNTDOWN
        )
        if announcement is None:
            return

        if self._status_board.get().thunder_active:
            suffix = self._resolve_phrase_safe("thunder_suffix", priority=Priority.COUNTDOWN)
            if suffix is not None:
                announcement = self._phrase_book.combine(announcement, suffix, priority=Priority.COUNTDOWN)

        self._notify(announcement)

    def _handle_rain_monitor_failure(self, error: Exception) -> None:
        logger.warning("降雨監視データの取得に失敗しました: %s", error)
        self._rain_monitor_failure_count += 1
        self._status_board.update(rain_monitor_ok=False)
        if self._rain_monitor_failure_count >= MONITORING_LOST_THRESHOLD and not self._monitoring_lost_notified:
            self._notify_system_phrase("monitoring_lost")
            self._monitoring_lost_notified = True

    def _handle_rain_monitor_recovery(self) -> None:
        self._status_board.update(rain_monitor_ok=True)
        if self._monitoring_lost_notified:
            self._notify_system_phrase("monitoring_resumed")
            self._monitoring_lost_notified = False
        self._rain_monitor_failure_count = 0

    def _notify_system_phrase(self, phrase_id: str) -> None:
        if self._is_suppressed_now(self._config_store.current.quiet_hours.suppress.system):
            return
        self._notify_phrase(phrase_id, priority=Priority.THUNDER)

    # --- thunder advisory watcher -----------------------------------------------------

    def _run_warning_watcher_loop(self) -> None:
        thunder_active = self._state_store.get("thunder_active")
        self._status_board.update(thunder_active=thunder_active)
        while not self._shutdown_event.is_set():
            self._reload_config_if_changed()
            try:
                thunder_active = self._warning_watcher_tick(thunder_active)
            except Exception:
                logger.exception("雷注意報監視の周期処理で想定外のエラーが発生しました。監視は継続します。")
            poll_minutes = self._config_store.current.thunder.poll_minutes
            self._sleep_with_jitter(poll_minutes * 60, 10)

    def _warning_watcher_tick(self, previous_active: Optional[bool]) -> Optional[bool]:
        config = self._config_store.current
        if not config.thunder.enabled:
            return previous_active

        try:
            current_active = self._warning_source.fetch_is_active(
                config.location.jma_forecast_area, config.location.jma_city_code
            )
        except SourceUnavailableError as error:
            self._status_board.record_source_result(SOURCE_THUNDER, ok=False, at=utc_now())
            logger.warning("雷注意報データの取得に失敗しました: %s", error)
            return previous_active

        self._status_board.record_source_result(SOURCE_THUNDER, ok=True, at=utc_now())

        suppress = config.quiet_hours.suppress
        if current_active and not previous_active:
            if not self._is_suppressed_now(suppress.thunder_started):
                self._notify_phrase("thunder_started", priority=Priority.THUNDER)
        elif not current_active and previous_active and config.thunder.notify_clear:
            if not self._is_suppressed_now(suppress.thunder_cleared):
                self._notify_phrase("thunder_cleared", priority=Priority.THUNDER)

        self._state_store.set("thunder_active", current_active)
        self._status_board.update(thunder_active=current_active)
        return current_active

    # --- G2: half-day rain risk forecast -------------------------------------------

    def _run_halfday_scheduler_loop(self) -> None:
        while not self._shutdown_event.is_set():
            self._reload_config_if_changed()
            try:
                self._halfday_scheduler_tick()
            except Exception:
                logger.exception("半日判定スケジューラの周期処理で想定外のエラーが発生しました。継続します。")
            self._sleep_with_jitter(HALFDAY_SCHEDULER_INTERVAL_SEC, 5)

    def _halfday_scheduler_tick(self) -> None:
        config = self._config_store.current
        now_jst = to_jst(utc_now())
        last_run_dates: Dict[str, str] = self._state_store.get("halfday_last_run", {})

        def already_ran_today(run_time: str) -> bool:
            return last_run_dates.get(run_time) == now_jst.date().isoformat()

        due_run_time = find_due_run_time(
            config.halfday_forecast.run_times_jst,
            now_jst=now_jst,
            catchup_minutes=config.halfday_forecast.catchup_minutes,
            already_ran_today=already_ran_today,
        )
        if due_run_time is None:
            return

        self.run_halfday_forecast_now(window_hours=config.halfday_forecast.run_window_hours)

        # Mark the slot as done even if data sources were unavailable; the user
        # has been informed by the "unavailable" announcement and a catch-up
        # retry storm would only repeat it.
        last_run_dates = dict(last_run_dates)
        last_run_dates[due_run_time] = now_jst.date().isoformat()
        self._state_store.set("halfday_last_run", last_run_dates)

    def run_halfday_forecast_now(self, *, window_hours: Optional[int] = None) -> Optional[HalfdayForecastResult]:
        """半日降雨リスク判定を即時実行し、結果を通知する。

        全データソースの取得に失敗した場合は判定せず「判定不能」を通知し
        None を返す(データ無しで「リスク低」と誤報しないため)。
        """
        config = self._config_store.current
        hours = window_hours if window_hours is not None else config.halfday_forecast.run_window_hours
        window_start = to_jst(utc_now())
        window_end = window_start + timedelta(hours=hours)

        try:
            probability_points = self._forecast_source.fetch_precipitation_probabilities(
                config.location.jma_forecast_area, config.location.jma_forecast_subarea
            )
            probability_failed = False
        except SourceUnavailableError as error:
            logger.warning("府県予報の取得に失敗しました: %s", error)
            probability_points = []
            probability_failed = True
        self._status_board.record_source_result(SOURCE_FORECAST, ok=not probability_failed, at=utc_now())

        try:
            hourly_points = self._open_meteo_source.fetch_hourly(config.location.lat, config.location.lon)
            hourly_failed = False
        except SourceUnavailableError as error:
            logger.warning("Open-Meteoの取得に失敗しました: %s", error)
            hourly_points = []
            hourly_failed = True
        self._status_board.record_source_result(SOURCE_OPEN_METEO, ok=not hourly_failed, at=utc_now())

        if probability_failed and hourly_failed:
            logger.error("全データソースの取得に失敗したため、半日降雨リスクを判定できません。")
            if not self._is_suppressed_now(config.quiet_hours.suppress.halfday):
                self._notify_phrase("halfday_unavailable", priority=Priority.HALFDAY)
            return None

        result = evaluate_halfday_forecast(
            window_start=window_start,
            window_end=window_end,
            probability_points=probability_points,
            hourly_points=hourly_points,
            high_total_mm=config.halfday_forecast.high_total_mm,
            high_pop_percent=config.halfday_forecast.high_pop_percent,
            cond_total_mm=config.halfday_forecast.cond_total_mm,
            cond_pop_percent=config.halfday_forecast.cond_pop_percent,
        )

        self._notify_halfday_result(result, hours=hours, degraded=probability_failed or hourly_failed)
        self._status_board.update(last_halfday_result=result)
        return result

    def _notify_halfday_result(self, result: HalfdayForecastResult, *, hours: int, degraded: bool) -> None:
        if self._is_suppressed_now(self._config_store.current.quiet_hours.suppress.halfday):
            return

        phrase_id = HALFDAY_RISK_PHRASE_IDS[result.risk_level]
        summary = self._resolve_phrase_safe(phrase_id, priority=Priority.HALFDAY, hours=hours)
        reason = self._resolve_freeform_safe(result.reason_text, chime="none", priority=Priority.HALFDAY)
        degraded_note = (
            self._resolve_phrase_safe("halfday_degraded", priority=Priority.HALFDAY) if degraded else None
        )

        parts = [part for part in (summary, reason, degraded_note) if part is not None]
        if not parts:
            return
        announcement = parts[0] if len(parts) == 1 else self._phrase_book.combine(*parts, priority=Priority.HALFDAY)
        self._notify(announcement)

    # --- shared notification helpers ---------------------------------------------------

    def _notify_phrase(self, phrase_id: str, *, priority: Priority, **slot_values: Any) -> None:
        announcement = self._resolve_phrase_safe(phrase_id, priority=priority, **slot_values)
        if announcement is not None:
            self._notify(announcement)

    def _resolve_phrase_safe(self, phrase_id: str, *, priority: Priority, **slot_values: Any) -> Optional[Announcement]:
        try:
            return self._phrase_book.resolve(phrase_id, priority=priority, **slot_values)
        except PhraseResolutionError as error:
            logger.error("通知文言の準備に失敗しました(%s): %s", phrase_id, error)
            return None

    def _resolve_freeform_safe(self, text: str, *, chime: str, priority: Priority) -> Optional[Announcement]:
        try:
            return self._phrase_book.resolve_freeform(text, chime=chime, priority=priority)
        except PhraseResolutionError as error:
            logger.error("通知文言の準備に失敗しました: %s", error)
            return None

    def _notify(self, announcement: Announcement) -> None:
        # Every notification is read twice with a "繰り返します。" bridge in between
        # (chime stays first-only; the repeat replays the spoken body only).
        # If the bridge cannot be synthesized, fall back to a single reading.
        repeat_notice = self._resolve_phrase_safe("repeat_notice", priority=announcement.priority)
        if repeat_notice is not None:
            announcement = self._phrase_book.with_repeat(announcement, repeat_notice)
        self._status_board.append_event_log(announcement.text, timestamp=utc_now())
        try:
            self._notifier.notify(announcement)
        except Exception:
            logger.exception("通知の送出に失敗しました: %s", announcement.text)

    # --- IPC --------------------------------------------------------------

    def handle_ipc_request(self, request: IpcRequest) -> IpcResponse:
        """IPCリクエストを処理する(IpcServerから呼ばれる)。"""
        command = request.command
        if command == "status":
            return self._ipc_status()
        if command == "show":
            self.request_show()
            return IpcResponse(ok=True)
        if command == "hide":
            self.request_hide()
            return IpcResponse(ok=True)
        if command == "toggle":
            self.toggle_visibility()
            return IpcResponse(ok=True)
        if command == "stop":
            # Only raise the shutdown flag here; the actual teardown (stop())
            # is owned by the main-thread wait loop to avoid double joins.
            self._shutdown_event.set()
            return IpcResponse(ok=True)
        if command == "restart":
            # Same pattern as stop: the main-thread wait loop reads
            # is_restart_requested() after teardown to decide whether to
            # relaunch a new process.
            self._restart_requested = True
            self._shutdown_event.set()
            return IpcResponse(ok=True)
        if command == "set_location":
            return self._ipc_set_location(request.params)
        if command == "set_config":
            return self._ipc_set_config(request.params)
        if command == "run_halfday_forecast":
            return self._ipc_run_halfday_forecast(request.params)
        if command == "test_voice":
            self.test_voice()
            return IpcResponse(ok=True)
        if command == "simulate":
            return self._ipc_simulate(request.params)
        return IpcResponse(ok=False, error=f"unknown command: {command}")

    def _ipc_status(self) -> IpcResponse:
        snapshot = self._status_board.get()
        config = self._config_store.current
        result: Dict[str, Any] = {
            "countdown_state": state_to_dict(snapshot.countdown_state),
            "thunder_active": snapshot.thunder_active,
            "rain_monitor_ok": snapshot.rain_monitor_ok,
            "location": {"lat": config.location.lat, "lon": config.location.lon},
        }
        if snapshot.last_halfday_result is not None:
            result["last_halfday_result"] = {
                "risk_level": snapshot.last_halfday_result.risk_level.value,
                "window_start": snapshot.last_halfday_result.window_start.isoformat(),
                "window_end": snapshot.last_halfday_result.window_end.isoformat(),
                "reason_text": snapshot.last_halfday_result.reason_text,
            }
        result["event_log"] = [
            {"timestamp": entry.timestamp.isoformat(), "text": entry.text} for entry in snapshot.event_log
        ]
        result["source_statuses"] = {
            source_id: {
                "ok": status.ok,
                "last_success": status.last_success.isoformat() if status.last_success else None,
                "last_attempt": status.last_attempt.isoformat() if status.last_attempt else None,
            }
            for source_id, status in snapshot.source_statuses.items()
        }
        return IpcResponse(ok=True, result=result)

    def _ipc_set_location(self, params: Dict[str, Any]) -> IpcResponse:
        try:
            lat = float(params["lat"])
            lon = float(params["lon"])
        except (KeyError, TypeError, ValueError) as error:
            return IpcResponse(ok=False, error=f"invalid params: {error}")

        try:
            new_config = self._config_store.set_location(lat, lon)
        except ConfigError as error:
            return IpcResponse(ok=False, error=str(error))

        return IpcResponse(ok=True, result={"lat": new_config.location.lat, "lon": new_config.location.lon})

    def _ipc_set_config(self, params: Dict[str, Any]) -> IpcResponse:
        updates = params.get("updates")
        if not isinstance(updates, dict):
            return IpcResponse(ok=False, error="invalid params: 'updates' must be an object")
        try:
            self.set_config(updates)
        except ConfigError as error:
            return IpcResponse(ok=False, error=str(error))
        return IpcResponse(ok=True, result={"updated_keys": sorted(updates)})

    def _ipc_simulate(self, params: Dict[str, Any]) -> IpcResponse:
        target = params.get("target")
        try:
            if target == "countdown":
                self.simulate_countdown_stage(int(params["stage_minutes"]))
            elif target == "rain_started":
                self.simulate_rain_started()
            elif target == "onset_cancelled":
                self.simulate_onset_cancelled()
            elif target == "thunder":
                self.simulate_thunder(bool(params["active"]))
            elif target == "halfday":
                self.simulate_halfday(RiskLevel(params["risk_level"]), hours=int(params.get("hours", 9)))
            else:
                return IpcResponse(ok=False, error=f"unknown simulate target: {target}")
        except SimulationDisabledError as error:
            return IpcResponse(ok=False, error=str(error))
        except (KeyError, TypeError, ValueError) as error:
            return IpcResponse(ok=False, error=f"invalid params: {error}")
        return IpcResponse(ok=True)

    def _ipc_run_halfday_forecast(self, params: Dict[str, Any]) -> IpcResponse:
        hours = params.get("hours")
        result = self.run_halfday_forecast_now(window_hours=int(hours) if hours is not None else None)
        if result is None:
            return IpcResponse(ok=False, error="気象データを取得できないため判定できませんでした")
        return IpcResponse(
            ok=True,
            result={"risk_level": result.risk_level.value, "reason_text": result.reason_text},
        )


def build_app(config_path: Path, project_root: Path = PROJECT_ROOT) -> WeatherAlertApp:
    """設定ファイルを読み込み、実データソース・実音声モジュールでアプリを構築する。"""
    config_store = ConfigStore(config_path)
    config = config_store.current

    state_store = StateStore(project_root / "state" / "state.json")

    audio_module_dir = _resolve_path(project_root, config.audio.module_dir)
    audio_player = load_audio_player_module(audio_module_dir)
    audio_generator = load_audio_generator_module(audio_module_dir)

    chime_paths = _resolve_chime_paths(config, project_root)
    phrase_book = PhraseBook(
        master_path=project_root / "config" / "voice_master.yaml",
        cache_dir=_resolve_path(project_root, config.audio.assets_dir) / "cache",
        chime_paths=chime_paths,
        audio_generator=audio_generator,
        speaker=config.audio.speaker,
    )
    _validate_countdown_stage_phrases(config.countdown.stages_min, phrase_book)

    notifier = VoiceNotifier(audio_player=audio_player, device_name=config.audio.device_name, volume=config.audio.volume)

    nowcast_source = JmaNowcastSource(
        user_agent=config.http.user_agent,
        timeout_sec=config.http.timeout_sec,
        pixel_window=config.countdown.pixel_window,
    )
    warning_source = ThunderWarningSource(user_agent=config.http.user_agent, timeout_sec=config.http.timeout_sec)
    forecast_source = JmaForecastSource(user_agent=config.http.user_agent, timeout_sec=config.http.timeout_sec)
    open_meteo_source = OpenMeteoSource(user_agent=config.http.user_agent, timeout_sec=config.http.timeout_sec)

    return WeatherAlertApp(
        config_store=config_store,
        state_store=state_store,
        phrase_book=phrase_book,
        notifier=notifier,
        nowcast_source=nowcast_source,
        warning_source=warning_source,
        forecast_source=forecast_source,
        open_meteo_source=open_meteo_source,
        project_root=project_root,
    )


def _resolve_chime_paths(config: AppConfig, project_root: Path) -> Dict[str, Path]:
    """チャイム識別子(info/urgent)→ 実WAVパスの対応を解決する。

    config の audio.chime_{info,urgent}_path が空なら assets/voice 下の
    バンドル既定WAVを、指定があれば(相対は project_root 基準で)そのパスを使う。
    """
    overrides = {
        "info": config.audio.chime_info_path,
        "urgent": config.audio.chime_urgent_path,
    }
    resolved: Dict[str, Path] = {}
    for chime, default_filename in _DEFAULT_CHIME_FILENAMES.items():
        override = overrides[chime]
        if override:
            resolved[chime] = _resolve_path(project_root, override)
        else:
            resolved[chime] = project_root / "assets" / "voice" / default_filename
    return resolved


def _validate_countdown_stage_phrases(stages_min: tuple, phrase_book: PhraseBook) -> None:
    """stages_min の全段階に対応する文言がテキストマスタに存在するかを検証する。

    無い段階があると通知が黙って欠落するため、起動時に ConfigError で失敗させる。
    """
    missing_stages = [stage for stage in stages_min if not phrase_book.has_phrase(_countdown_stage_phrase_id(stage))]
    if missing_stages:
        raise ConfigError(
            f"countdown.stages_min の段階 {missing_stages} に対応する文言"
            f"(countdown_{{N}}) が voice_master.yaml にありません"
        )


def _resolve_path(project_root: Path, maybe_relative: str) -> Path:
    path = Path(maybe_relative)
    return path if path.is_absolute() else project_root / path


def _prewarm_and_log(app: WeatherAlertApp) -> None:
    failed_phrases = app.prewarm_voice_cache()
    if failed_phrases:
        logger.warning("以下の文言のプリウォームに失敗しました(ネットワーク不通の可能性): %s", failed_phrases)
    else:
        logger.info("音声キャッシュのプリウォームが完了しました。")


def _relaunch_if_restart_requested(app: WeatherAlertApp, args: argparse.Namespace) -> None:
    """IPC `restart` 経由の終了なら、同じ起動オプションで新プロセスを起動する。"""
    if not app.is_restart_requested():
        return
    relaunch_argv = [sys.executable, "-m", "alert_weather.apps.wx_app"]
    if args.nogui:
        relaunch_argv.append("--nogui")
    if args.config is not None:
        relaunch_argv.extend(["--config", str(args.config)])
    logger.info("再起動要求を受け、新規プロセスを起動します。")
    subprocess.Popen(relaunch_argv, cwd=str(PROJECT_ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="wx_app", description="降雨予測・通知システム 本体")
    parser.add_argument("--nogui", action="store_true", help="GUIを起動せずコア機能のみで動作する")
    parser.add_argument("--config", type=Path, default=None, help="config.yaml のパス")
    parser.add_argument("--prewarm-only", action="store_true", help="音声キャッシュのプリウォームのみ実行して終了する")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    config_path = args.config or (PROJECT_ROOT / "config" / "config.yaml")
    ensure_config_exists(config_path)
    app = build_app(config_path)

    if args.prewarm_only:
        failed = app.prewarm_voice_cache()
        if failed:
            logger.warning("プリウォームに失敗した文言があります: %s", failed)
            return 1
        logger.info("音声キャッシュのプリウォームが完了しました。")
        return 0

    port = app.config_store.current.ipc.port

    try:
        app.start(ipc_port=port)
    except OSError:
        logger.info("既存インスタンスを検知しました。表示を切り替えます。")
        try:
            send_command(port, "toggle")
        except IpcConnectionError as error:
            logger.error("既存インスタンスへの接続に失敗しました: %s", error)
            return 1
        return 0

    # Prewarm in the background: VOICEVOX synthesis can take minutes and the
    # main thread must stay responsive to IPC "stop" requests meanwhile.
    threading.Thread(target=_prewarm_and_log, args=(app,), daemon=True).start()

    if args.nogui:
        try:
            while not app.wait_for_shutdown(timeout=1.0):
                pass
        except KeyboardInterrupt:
            logger.info("KeyboardInterruptを受信しました。終了します。")
        app.stop()
        _relaunch_if_restart_requested(app, args)
        return 0

    from alert_weather.gui.app import run_gui  # deferred so --nogui works without tkinter

    config = app.config_store.current
    run_gui(app, show_on_start=config.gui.show_on_start, update_interval_ms=config.gui.update_interval_ms)
    app.stop()
    _relaunch_if_restart_requested(app, args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
