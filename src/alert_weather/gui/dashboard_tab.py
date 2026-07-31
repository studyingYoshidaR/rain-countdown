"""ダッシュボードタブ: 監視状態のリッチ表示・データ源ステータス・イベントログ・ミニマップ。

ダッシュボード集約レイアウト(3カラム)を再現する。
- 左カラム: G1 降雨カウントダウン(大きな残時間表示 + 進捗バー + 状態)
- 中央カラム: G2 半日降雨リスク・雷注意報・雨雲ミニマップ(ON/OFF、初期OFF)
- 右カラム: データ源/機能のステータス一覧・イベントログ

ミニマップはラズパイ負荷を抑えるため既定でOFF(地図ウィジェット未生成)とし、ユーザーが
ONにしたときのみ tkintermapview を生成してオーバーレイを取得する。OFFに戻すとウィジェットを
破棄してタイル取得・描画を止める。
"""

from __future__ import annotations

import threading
import tkinter as tk
from datetime import timedelta
from typing import TYPE_CHECKING, Dict, Optional

import customtkinter as ctk

from alert_weather.analysis.halfday_forecast import RiskLevel
from alert_weather.analysis.onset import CountdownState, IdleState, RainingState
from alert_weather.apps.wx_app import (
    SOURCE_FORECAST,
    SOURCE_NOWCAST,
    SOURCE_OPEN_METEO,
    SOURCE_THUNDER,
)
from alert_weather.core.timeutil import parse_jma_timestamp, to_jst, utc_now

if TYPE_CHECKING:
    from alert_weather.apps.wx_app import WeatherAlertApp

_RISK_LEVEL_COLORS = {
    RiskLevel.LOW: "#2fa84f",
    RiskLevel.CONDITIONAL: "#d4a017",
    RiskLevel.HIGH: "#c0392b",
}
_RISK_LEVEL_LABELS = {
    RiskLevel.LOW: "低",
    RiskLevel.CONDITIONAL: "条件付き",
    RiskLevel.HIGH: "高",
}
_THUNDER_ACTIVE_COLOR = "#c0392b"
_THUNDER_CLEAR_COLOR = "#2fa84f"
_THUNDER_UNKNOWN_COLOR = "#7f8c8d"

_STATUS_OK_COLOR = "#2fa84f"
_STATUS_FAIL_COLOR = "#c0392b"
_STATUS_UNKNOWN_COLOR = "#7f8c8d"

# Human-readable labels for each tracked data source, shown in the status panel.
_SOURCE_LABELS = (
    (SOURCE_NOWCAST, "DS1 ナウキャスト"),
    (SOURCE_THUNDER, "DS6 雷注意報"),
    (SOURCE_FORECAST, "DS3 府県予報"),
    (SOURCE_OPEN_METEO, "DS4 Open-Meteo"),
)

# Match map_tab.py's default zoom. zoom 9 was tried first but JMA's overlay
# coverage is much sparser there around the reference point (near-total 404s,
# measured 2026-07-12), which made "最大降水: なし" appear even when rain was
# actually present nearby — misread as a bug rather than an empty-view artifact.
_MINI_MAP_ZOOM = 10


class DashboardTab:
    """`WeatherAlertApp` の監視状態を1秒周期ポーリングで表示するダッシュボード。"""

    def __init__(self, parent: ctk.CTkFrame, app: "WeatherAlertApp"):
        self._app = app
        self._parent = parent
        # Mini map widget is created lazily only when the user enables it (ラズパイ軽量化).
        self._mini_map_widget = None
        self._mini_map_loading = False
        self._last_g2_result = None
        self._build_widgets(parent)

    def _build_widgets(self, parent: ctk.CTkFrame) -> None:
        # Three columns: G1 (left) | G2/thunder/map (center) | status/log (right).
        parent.grid_columnconfigure(0, weight=1, uniform="col")
        parent.grid_columnconfigure(1, weight=1, uniform="col")
        parent.grid_columnconfigure(2, weight=1, uniform="col")
        parent.grid_rowconfigure(1, weight=1)

        self._location_label = ctk.CTkLabel(
            parent, text="地点: -", anchor="w", font=ctk.CTkFont(size=13, weight="bold")
        )
        self._location_label.grid(row=0, column=0, columnspan=3, sticky="w", padx=10, pady=(10, 4))

        self._build_left_column(parent)
        self._build_center_column(parent)
        self._build_right_column(parent)

    # --- left column: G1 countdown ------------------------------------------------

    def _build_left_column(self, parent: ctk.CTkFrame) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=1, column=0, sticky="nsew", padx=(10, 5), pady=(0, 10))
        frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(frame, text="G1 降雨ナウキャスト", font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=0, column=0, sticky="w", padx=12, pady=(12, 8)
        )
        ctk.CTkLabel(frame, text="現在の状態", anchor="w", text_color="gray").grid(
            row=1, column=0, sticky="w", padx=12
        )
        self._countdown_state_label = ctk.CTkLabel(
            frame, text="-", anchor="w", font=ctk.CTkFont(size=14, weight="bold")
        )
        self._countdown_state_label.grid(row=2, column=0, sticky="w", padx=12, pady=(0, 10))

        ctk.CTkLabel(frame, text="降雨開始まで", anchor="w", text_color="gray").grid(
            row=3, column=0, sticky="w", padx=12
        )
        # Large monospaced countdown, mirroring the mockup's 00:35:12 readout.
        self._countdown_time_label = ctk.CTkLabel(
            frame, text="--:--", font=ctk.CTkFont(size=48, weight="bold"), text_color="#3a9bdc"
        )
        self._countdown_time_label.grid(row=4, column=0, sticky="w", padx=12, pady=(0, 8))

        self._countdown_progress = ctk.CTkProgressBar(frame)
        self._countdown_progress.set(0.0)
        self._countdown_progress.grid(row=5, column=0, sticky="ew", padx=12, pady=(0, 14))

        self._forecast_container = ctk.CTkFrame(frame, fg_color="transparent")
        self._forecast_container.grid(row=6, column=0, sticky="nsew", padx=12, pady=(0, 14))
        frame.grid_rowconfigure(6, weight=1)
        
        ctk.CTkLabel(self._forecast_container, text="今後の降水予測 (mm/h)", font=ctk.CTkFont(size=14, weight="bold"), anchor="w").pack(fill="x", pady=(0, 5))
        
        self._forecast_frame = ctk.CTkFrame(self._forecast_container, height=130, fg_color=("gray85", "gray20"))
        self._forecast_frame.pack(fill="both", expand=True)

    # --- center column: G2 / thunder / mini map -----------------------------------

    def _build_center_column(self, parent: ctk.CTkFrame) -> None:
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        frame.grid(row=1, column=1, sticky="nsew", padx=5, pady=(0, 10))
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(2, weight=1)

        self._build_g2_panel(frame, row=0)
        self._build_thunder_panel(frame, row=1)
        self._build_mini_map_panel(frame, row=2)

    def _build_g2_panel(self, parent: ctk.CTkFrame, *, row: int) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(frame, text="G2 半日降雨リスク", font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=0, column=0, sticky="w", padx=12, pady=(10, 4)
        )
        self._halfday_risk_label = ctk.CTkLabel(
            frame, text="未実行", anchor="w", font=ctk.CTkFont(size=14, weight="bold")
        )
        self._halfday_risk_label.grid(row=1, column=0, sticky="w", padx=12)
        self._halfday_reason_label = ctk.CTkLabel(
            frame, text="", anchor="w", justify="left", wraplength=240, text_color="gray"
        )
        self._halfday_reason_label.grid(row=2, column=0, sticky="w", padx=12, pady=(2, 10))

    def _build_thunder_panel(self, parent: ctk.CTkFrame, *, row: int) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        frame.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(frame, text="雷注意報", font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=0, column=0, sticky="w", padx=12, pady=8
        )
        self._thunder_label = ctk.CTkLabel(
            frame, text="不明", anchor="e", font=ctk.CTkFont(size=14, weight="bold")
        )
        self._thunder_label.grid(row=0, column=1, sticky="e", padx=12, pady=8)

    def _build_mini_map_panel(self, parent: ctk.CTkFrame, *, row: int) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row, column=0, sticky="nsew")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(2, weight=1)

        header = ctk.CTkFrame(frame, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(header, text="雨雲マップ", font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=0, column=0, sticky="w"
        )
        # Default OFF: the map widget is not created until the user turns it on.
        self._mini_map_switch = ctk.CTkSwitch(
            header, text="表示", command=self._on_mini_map_toggled, onvalue=True, offvalue=False
        )
        self._mini_map_switch.grid(row=0, column=1, sticky="e")

        # Info row: observation time and max precipitation in view (blank while OFF).
        info_row = ctk.CTkFrame(frame, fg_color="transparent")
        info_row.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 4))
        self._mini_map_time_label = ctk.CTkLabel(info_row, text="", text_color="gray", anchor="w")
        self._mini_map_time_label.pack(side="left")
        self._mini_map_max_intensity_label = ctk.CTkLabel(info_row, text="", text_color="gray", anchor="e")
        self._mini_map_max_intensity_label.pack(side="right")

        # Placeholder shown while the map is OFF; replaced by the map widget when ON.
        self._mini_map_container = ctk.CTkFrame(frame, fg_color=("gray85", "gray20"))
        self._mini_map_container.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self._mini_map_container.grid_columnconfigure(0, weight=1)
        self._mini_map_container.grid_rowconfigure(0, weight=1)
        self._mini_map_placeholder = ctk.CTkLabel(
            self._mini_map_container,
            text="マップは非表示です\n(表示スイッチでON)",
            text_color="gray",
        )
        self._mini_map_placeholder.grid(row=0, column=0)

        # Loading indicator overlaid on the map's bottom edge via place() (not grid())
        # so it floats above the map instead of covering its center. determinate mode
        # + a percentage label (per user request) instead of an indefinite animation.
        self._mini_map_loading_bar = ctk.CTkProgressBar(
            self._mini_map_container, height=16, mode="determinate"
        )
        self._mini_map_loading_bar.set(0.0)
        self._mini_map_loading_percent_label = ctk.CTkLabel(
            self._mini_map_container, text="", font=ctk.CTkFont(size=10), text_color="white"
        )
        self._mini_map_tile_loading_poll_active = False

    # --- right column: status panel + event log -----------------------------------

    def _build_right_column(self, parent: ctk.CTkFrame) -> None:
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        frame.grid(row=1, column=2, sticky="nsew", padx=(5, 10), pady=(0, 10))
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(1, weight=1)

        self._build_status_panel(frame, row=0)
        self._build_event_log(frame, row=1)

    def _build_status_panel(self, parent: ctk.CTkFrame, *, row: int) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        frame.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(frame, text="稼働ステータス", font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=12, pady=(10, 6)
        )

        # G1 monitor row (derived from rain_monitor_ok / nowcast source status).
        self._monitor_status_labels: Dict[str, ctk.CTkLabel] = {}
        current_row = 1

        ctk.CTkLabel(frame, text="降雨監視 (G1)", anchor="w").grid(
            row=current_row, column=0, sticky="w", padx=12, pady=2
        )
        self._rain_monitor_status_label = ctk.CTkLabel(frame, text="不明", anchor="e")
        self._rain_monitor_status_label.grid(row=current_row, column=1, sticky="e", padx=12, pady=2)
        current_row += 1

        # Per data source rows.
        self._source_status_labels: Dict[str, ctk.CTkLabel] = {}
        for source_id, label in _SOURCE_LABELS:
            ctk.CTkLabel(frame, text=label, anchor="w").grid(
                row=current_row, column=0, sticky="w", padx=12, pady=2
            )
            status_label = ctk.CTkLabel(frame, text="未取得", anchor="e", text_color=_STATUS_UNKNOWN_COLOR)
            status_label.grid(row=current_row, column=1, sticky="e", padx=12, pady=2)
            self._source_status_labels[source_id] = status_label
            current_row += 1

        buttons = ctk.CTkFrame(frame, fg_color="transparent")
        buttons.grid(row=current_row, column=0, columnspan=2, sticky="w", padx=12, pady=(8, 10))
        ctk.CTkButton(buttons, text="今すぐ判定", command=self._on_run_halfday_clicked, width=100).grid(
            row=0, column=0, padx=(0, 8)
        )
        ctk.CTkButton(buttons, text="音声テスト", command=self._on_test_voice_clicked, width=100).grid(
            row=0, column=1
        )

    def _build_event_log(self, parent: ctk.CTkFrame, *, row: int) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row, column=0, sticky="nsew")
        frame.grid_rowconfigure(1, weight=1)
        frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(frame, text="イベントログ (履歴)", font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=0, column=0, sticky="w", padx=12, pady=(10, 4)
        )
        self._event_log_box = ctk.CTkTextbox(frame, height=180, state="disabled")
        self._event_log_box.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self._rendered_event_log_count = 0

    # --- mini map (lazy, toggleable) ----------------------------------------------

    def _on_mini_map_toggled(self) -> None:
        if self._mini_map_switch.get():
            self._enable_mini_map()
        else:
            self._disable_mini_map()

    def _enable_mini_map(self) -> None:
        # Import here so tkintermapview is only loaded when the map is actually used.
        import tkintermapview

        from alert_weather.gui.map_tab import _install_overlay_tolerant_request_image

        _install_overlay_tolerant_request_image()
        self._mini_map_placeholder.grid_remove()

        config = self._app.config_store.current
        self._mini_map_widget = tkintermapview.TkinterMapView(self._mini_map_container, corner_radius=0)
        self._mini_map_widget.grid(row=0, column=0, sticky="nsew")
        self._mini_map_widget.set_position(config.location.lat, config.location.lon)
        self._mini_map_widget.set_zoom(_MINI_MAP_ZOOM)
        self._mini_map_widget.set_marker(config.location.lat, config.location.lon, text="対象地点")
        # Show the loading indicator on user-driven zoom changes too, not just the
        # initial overlay fetch (see map_tab.py's _wrap_map_widget_set_zoom).
        self._wrap_mini_map_set_zoom()
        self._load_mini_map_overlay_async()

    def _wrap_mini_map_set_zoom(self) -> None:
        original_set_zoom = self._mini_map_widget.set_zoom

        def wrapped_set_zoom(*args, **kwargs):
            original_set_zoom(*args, **kwargs)
            self._on_mini_map_zoom_changed()

        self._mini_map_widget.set_zoom = wrapped_set_zoom

    def _on_mini_map_zoom_changed(self) -> None:
        if self._mini_map_widget is None:
            return
        pending = len(self._mini_map_widget.image_load_queue_tasks)
        if pending == 0:
            return
        self._mini_map_widget._am_tiles_pending = pending
        self._mini_map_widget._am_tiles_total = pending
        self._show_mini_map_loading_bar()
        self._start_mini_map_tile_loading_poll()

    def _disable_mini_map(self) -> None:
        if self._mini_map_widget is not None:
            # Destroying the widget stops its internal tile-fetch/redraw loops (ラズパイ軽量化).
            self._mini_map_widget.destroy()
            self._mini_map_widget = None
        self._mini_map_placeholder.grid()
        self._hide_mini_map_loading_bar()
        self._mini_map_time_label.configure(text="")
        self._mini_map_max_intensity_label.configure(text="")

    def _load_mini_map_overlay_async(self) -> None:
        if self._mini_map_loading:
            return
        self._mini_map_loading = True

        def worker() -> None:
            from alert_weather.datasources.base import SourceUnavailableError

            try:
                frames = self._app.fetch_nowcast_frames()
                self._schedule_on_main_thread(lambda: self._apply_mini_map_overlay(frames))
            except SourceUnavailableError:
                self._schedule_on_main_thread(self._clear_mini_map_loading)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_mini_map_overlay(self, frames) -> None:
        self._mini_map_loading = False
        # The user may have toggled the map off while the fetch was in flight.
        if self._mini_map_widget is None:
            return
        from alert_weather.datasources.jma_nowcast import build_overlay_tile_url_template
        from alert_weather.gui.map_tab import _requeue_visible_tiles, reset_max_intensity_tracker

        # Show the observed frame (index 0) on the mini map.
        validtime = frames.validtimes[0]
        template = build_overlay_tile_url_template(frames.basetime, validtime)
        self._mini_map_widget.tile_image_cache.clear()
        self._mini_map_widget.set_overlay_tile_server(template)
        # Reset the max-intensity tracker for the new generation (see map_tab.py).
        reset_max_intensity_tracker(self._mini_map_widget)
        # draw_move() alone would not re-fetch already-drawn tiles; re-enqueue the
        # visible tiles so the overlay is actually composited (see map_tab). If the
        # map is not drawn yet, retry shortly.
        if not _requeue_visible_tiles(self._mini_map_widget):
            try:
                self._parent.after(100, lambda: self._apply_mini_map_overlay(frames))
            except (RuntimeError, tk.TclError):
                pass
            return

        validtime_jst = to_jst(parse_jma_timestamp(validtime))
        self._mini_map_time_label.configure(text=f"取得時刻: {validtime_jst.strftime('%H:%M')}")
        self._show_mini_map_loading_bar()
        self._start_mini_map_tile_loading_poll()

    def _clear_mini_map_loading(self) -> None:
        self._mini_map_loading = False

    def _show_mini_map_loading_bar(self) -> None:
        self._mini_map_loading_bar.set(0.0)
        self._mini_map_loading_bar.place(relx=0.0, rely=1.0, relwidth=1.0, anchor="sw", y=-2)
        self._mini_map_loading_percent_label.configure(text="0%")
        self._mini_map_loading_percent_label.place(relx=0.5, rely=1.0, anchor="s", y=-2)
        # Distinguish "still loading" from "loaded, no rain in view" (see map_tab.py).
        self._mini_map_max_intensity_label.configure(text="最大降水: 取得中...")

    def _hide_mini_map_loading_bar(self) -> None:
        self._mini_map_loading_bar.place_forget()
        self._mini_map_loading_percent_label.place_forget()

    def _start_mini_map_tile_loading_poll(self) -> None:
        if self._mini_map_tile_loading_poll_active:
            return
        self._mini_map_tile_loading_poll_active = True
        self._poll_mini_map_tile_loading()

    def _poll_mini_map_tile_loading(self) -> None:
        if self._mini_map_widget is None:
            self._mini_map_tile_loading_poll_active = False
            return
        pending = getattr(self._mini_map_widget, "_am_tiles_pending", 0)
        total = getattr(self._mini_map_widget, "_am_tiles_total", 0)
        if pending > 0:
            done = max(0, total - pending)
            percent = int(done / total * 100) if total > 0 else 0
            self._mini_map_loading_bar.set(percent / 100)
            self._mini_map_loading_percent_label.configure(text=f"{percent}%")
            try:
                self._parent.after(200, self._poll_mini_map_tile_loading)
            except (RuntimeError, tk.TclError):
                self._mini_map_tile_loading_poll_active = False
            return

        self._mini_map_tile_loading_poll_active = False
        self._hide_mini_map_loading_bar()
        self._refresh_mini_map_max_intensity_label()

    def _refresh_mini_map_max_intensity_label(self) -> None:
        from alert_weather.gui.map_tab import get_max_intensity_mmh_in_view, get_tile_coverage_in_view

        covered, total = get_tile_coverage_in_view(self._mini_map_widget)
        max_mmh = get_max_intensity_mmh_in_view(self._mini_map_widget)
        if total > 0 and covered == 0:
            self._mini_map_max_intensity_label.configure(text="最大降水: 取得失敗")
        elif max_mmh <= 0.0:
            self._mini_map_max_intensity_label.configure(text="最大降水: なし")
        elif covered < total:
            self._mini_map_max_intensity_label.configure(text=f"最大降水: {max_mmh:.1f} mm/h(一部未取得)")
        else:
            self._mini_map_max_intensity_label.configure(text=f"最大降水: {max_mmh:.1f} mm/h")

    def _schedule_on_main_thread(self, callback) -> None:
        try:
            self._parent.after(0, callback)
        except (RuntimeError, tk.TclError):
            pass

    # --- actions ------------------------------------------------------------------

    def _on_run_halfday_clicked(self) -> None:
        threading.Thread(target=self._app.run_halfday_forecast_now, daemon=True).start()

    def _on_test_voice_clicked(self) -> None:
        threading.Thread(target=self._app.test_voice, daemon=True).start()

    # --- polling refresh ----------------------------------------------------------

    def refresh(self) -> None:
        """MainWindow のポーリングから1秒(既定)周期で呼ばれる描画更新。"""
        config = self._app.config_store.current
        self._location_label.configure(
            text=f"地点: {config.location.lat:.4f}, {config.location.lon:.4f}"
        )

        snapshot = self._app.status_board.get()
        self._refresh_g1(snapshot.countdown_state)
        self._refresh_g2(snapshot.last_halfday_result)
        self._refresh_thunder(snapshot.thunder_active)
        self._refresh_status_panel(snapshot)
        self._refresh_event_log(snapshot.event_log)

    def _refresh_g1(self, state) -> None:
        if isinstance(state, IdleState):
            self._countdown_state_label.configure(text="待機中(降雨予測なし)")
            self._countdown_time_label.configure(text="--:--")
            self._countdown_progress.set(0.0)
        elif isinstance(state, CountdownState):
            remaining = state.onset_time - utc_now()
            remaining_minutes = max(0.0, remaining.total_seconds() / 60.0)
            self._countdown_state_label.configure(text="COUNTDOWN")
            self._countdown_time_label.configure(text=self._format_remaining(remaining.total_seconds()))
            # Progress fills up as the onset approaches; 60 minutes out is treated as "just started".
            progress = 1.0 - min(remaining_minutes, 60.0) / 60.0
            self._countdown_progress.set(progress)
        elif isinstance(state, RainingState):
            self._countdown_state_label.configure(text="降雨中")
            self._countdown_time_label.configure(text="00:00")
            self._countdown_progress.set(1.0)
        else:
            self._countdown_state_label.configure(text="不明")
            self._countdown_time_label.configure(text="--:--")
            self._countdown_progress.set(0.0)

    @staticmethod
    def _format_remaining(total_seconds: float) -> str:
        """残り秒数を MM:SS(1時間以上は HH:MM:SS)で整形する。"""
        total_seconds = max(0, int(total_seconds))
        hours, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        if hours > 0:
            return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
        return f"{minutes:02d}:{seconds:02d}"

    def _refresh_g2(self, result) -> None:
        if result is self._last_g2_result:
            return
        self._last_g2_result = result
        
        if result is None:
            self._halfday_risk_label.configure(text="未実行", text_color="gray")
            self._halfday_reason_label.configure(text="")
            self._update_forecast_ui(None)
            return
        color = _RISK_LEVEL_COLORS[result.risk_level]
        label = _RISK_LEVEL_LABELS[result.risk_level]
        window_start_jst = to_jst(result.window_start)
        window_end_jst = to_jst(result.window_end)
        self._halfday_risk_label.configure(
            text=f"リスクレベル: {label}({window_start_jst.hour}時-{window_end_jst.hour}時)",
            text_color=color,
        )
        self._halfday_reason_label.configure(text=result.reason_text)
        self._update_forecast_ui(result)

    def _update_forecast_ui(self, result) -> None:
        if not hasattr(self, "_forecast_frame"):
            return
            
        for widget in self._forecast_frame.winfo_children():
            widget.destroy()

        if not result or not result.hourly_points:
            ctk.CTkLabel(self._forecast_frame, text="データがありません", text_color="gray").pack(pady=40)
            return

        max_mmh = max((p.precipitation_mm for p in result.hourly_points), default=0)
        if max_mmh < 5:
            max_mmh = 5
            
        now_jst = to_jst(utc_now())
        
        for p in result.hourly_points:
            col_frame = ctk.CTkFrame(self._forecast_frame, fg_color="transparent")
            col_frame.pack(side="left", padx=2, fill="y", expand=True)
            
            val_text = f"{p.precipitation_mm:.1f}" if p.precipitation_mm > 0 else "0.0"
            val_color = "gray" if p.precipitation_mm == 0 else ("black", "white")
            ctk.CTkLabel(col_frame, text=val_text, font=ctk.CTkFont(size=10, weight="bold" if p.precipitation_mm > 0 else "normal"), text_color=val_color).pack(pady=(0, 2))
            
            progress = ctk.CTkProgressBar(col_frame, orientation="vertical", width=8, height=80)
            progress.set(p.precipitation_mm / max_mmh)
            
            is_current = p.time_jst <= now_jst < p.time_jst + timedelta(hours=1)
            
            if is_current:
                progress.configure(progress_color="#d35400")
            elif p.precipitation_mm == 0:
                progress.configure(progress_color="gray50")
            
            progress.pack(expand=True, fill="y")
            
            time_text = f"{p.time_jst.hour}"
            time_color = "#d35400" if is_current else "gray"
            ctk.CTkLabel(col_frame, text=time_text, font=ctk.CTkFont(size=10, weight="bold" if is_current else "normal"), text_color=time_color).pack(pady=(2, 0))

    def _refresh_thunder(self, thunder_active) -> None:
        if thunder_active is None:
            self._thunder_label.configure(text="不明", text_color=_THUNDER_UNKNOWN_COLOR)
        elif thunder_active:
            self._thunder_label.configure(text="発表中", text_color=_THUNDER_ACTIVE_COLOR)
        else:
            self._thunder_label.configure(text="なし", text_color=_THUNDER_CLEAR_COLOR)

    def _refresh_status_panel(self, snapshot) -> None:
        # G1 monitor health comes from the dedicated rain_monitor_ok flag.
        if snapshot.rain_monitor_ok:
            self._rain_monitor_status_label.configure(text="正常", text_color=_STATUS_OK_COLOR)
        else:
            self._rain_monitor_status_label.configure(text="失敗中", text_color=_STATUS_FAIL_COLOR)

        for source_id, status_label in self._source_status_labels.items():
            status = snapshot.source_statuses.get(source_id)
            text, color = self._format_source_status(status)
            status_label.configure(text=text, text_color=color)

    @staticmethod
    def _format_source_status(status) -> tuple:
        if status is None or status.ok is None:
            return "未取得", _STATUS_UNKNOWN_COLOR
        if status.ok:
            when = to_jst(status.last_attempt).strftime("%H:%M") if status.last_attempt else ""
            return (f"正常 {when}".strip(), _STATUS_OK_COLOR)
        # On failure, show the last successful time (if any) so the user knows staleness.
        if status.last_success is not None:
            when = to_jst(status.last_success).strftime("%H:%M")
            return (f"失敗 (直近成功 {when})", _STATUS_FAIL_COLOR)
        return "失敗", _STATUS_FAIL_COLOR

    def _refresh_event_log(self, event_log) -> None:
        if len(event_log) == self._rendered_event_log_count:
            return  # avoid needless redraw/flicker when nothing changed

        self._event_log_box.configure(state="normal")
        self._event_log_box.delete("1.0", "end")
        for entry in reversed(event_log):
            local_time = to_jst(entry.timestamp)
            self._event_log_box.insert("end", f"{local_time.strftime('%H:%M:%S')}  {entry.text}\n")
        self._event_log_box.configure(state="disabled")
        self._rendered_event_log_count = len(event_log)
