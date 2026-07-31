"""シミュレーションタブ: 実データ取得を経由しない各通知の疑似発火(FR-5.9)。"""

from __future__ import annotations

import threading
from tkinter import messagebox
from typing import TYPE_CHECKING

import customtkinter as ctk

from alert_weather.analysis.halfday_forecast import RiskLevel
from alert_weather.apps.wx_app import SimulationDisabledError

if TYPE_CHECKING:
    from alert_weather.apps.wx_app import WeatherAlertApp

_COUNTDOWN_STAGE_CHOICES = ("60", "30", "10", "5")
_RISK_LEVEL_CHOICES = {"リスク低": RiskLevel.LOW, "条件付き": RiskLevel.CONDITIONAL, "リスク高": RiskLevel.HIGH}


class SimulationTab:
    """`WeatherAlertApp.simulate_*` を直接呼ぶシミュレーション操作パネル。"""

    def __init__(self, parent: ctk.CTkFrame, app: "WeatherAlertApp"):
        self._app = app
        self._parent = parent
        self._build_widgets(parent)

    def _build_widgets(self, parent: ctk.CTkFrame) -> None:
        ctk.CTkLabel(
            parent,
            text="実データ取得を経由せず、各通知を疑似発火します。"
            "通知冒頭に「これはシミュレーションです。」が前置されます。",
            justify="left",
            wraplength=560,
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=8, pady=(8, 12))

        self._build_countdown_section(parent, row=1)
        self._build_rain_section(parent, row=2)
        self._build_thunder_section(parent, row=3)
        self._build_halfday_section(parent, row=4)

    def _build_countdown_section(self, parent: ctk.CTkFrame, *, row: int) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row, column=0, columnspan=2, sticky="ew", padx=8, pady=4)

        ctk.CTkLabel(frame, text="G1 カウントダウン段階", font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=8, pady=(6, 2)
        )
        self._countdown_stage_choice = ctk.StringVar(value=_COUNTDOWN_STAGE_CHOICES[0])
        ctk.CTkOptionMenu(frame, variable=self._countdown_stage_choice, values=list(_COUNTDOWN_STAGE_CHOICES)).grid(
            row=1, column=0, sticky="w", padx=8, pady=(0, 8)
        )
        ctk.CTkButton(frame, text="発火", command=self._on_simulate_countdown_clicked).grid(
            row=1, column=1, sticky="w", padx=8, pady=(0, 8)
        )

    def _build_rain_section(self, parent: ctk.CTkFrame, *, row: int) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row, column=0, columnspan=2, sticky="ew", padx=8, pady=4)

        ctk.CTkLabel(frame, text="G1 降雨開始 / 予測解除", font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=8, pady=(6, 2)
        )
        ctk.CTkButton(frame, text="降雨開始を発火", command=self._on_simulate_rain_started_clicked).grid(
            row=1, column=0, sticky="w", padx=8, pady=(0, 8)
        )
        ctk.CTkButton(frame, text="予測解除を発火", command=self._on_simulate_onset_cancelled_clicked).grid(
            row=1, column=1, sticky="w", padx=8, pady=(0, 8)
        )

    def _build_thunder_section(self, parent: ctk.CTkFrame, *, row: int) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row, column=0, columnspan=2, sticky="ew", padx=8, pady=4)

        ctk.CTkLabel(frame, text="雷注意報", font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=8, pady=(6, 2)
        )
        ctk.CTkButton(frame, text="発表を発火", command=lambda: self._on_simulate_thunder_clicked(True)).grid(
            row=1, column=0, sticky="w", padx=8, pady=(0, 8)
        )
        ctk.CTkButton(frame, text="解除を発火", command=lambda: self._on_simulate_thunder_clicked(False)).grid(
            row=1, column=1, sticky="w", padx=8, pady=(0, 8)
        )

    def _build_halfday_section(self, parent: ctk.CTkFrame, *, row: int) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row, column=0, columnspan=2, sticky="ew", padx=8, pady=4)

        ctk.CTkLabel(frame, text="G2 半日降雨リスク判定", font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=8, pady=(6, 2)
        )
        self._risk_level_choice = ctk.StringVar(value=next(iter(_RISK_LEVEL_CHOICES)))
        ctk.CTkOptionMenu(frame, variable=self._risk_level_choice, values=list(_RISK_LEVEL_CHOICES)).grid(
            row=1, column=0, sticky="w", padx=8, pady=(0, 8)
        )
        ctk.CTkButton(frame, text="発火", command=self._on_simulate_halfday_clicked).grid(
            row=1, column=1, sticky="w", padx=8, pady=(0, 8)
        )

    def _on_simulate_countdown_clicked(self) -> None:
        stage_minutes = int(self._countdown_stage_choice.get())
        self._run_simulation(lambda: self._app.simulate_countdown_stage(stage_minutes))

    def _on_simulate_rain_started_clicked(self) -> None:
        self._run_simulation(self._app.simulate_rain_started)

    def _on_simulate_onset_cancelled_clicked(self) -> None:
        self._run_simulation(self._app.simulate_onset_cancelled)

    def _on_simulate_thunder_clicked(self, active: bool) -> None:
        self._run_simulation(lambda: self._app.simulate_thunder(active))

    def _on_simulate_halfday_clicked(self) -> None:
        risk_level = _RISK_LEVEL_CHOICES[self._risk_level_choice.get()]
        self._run_simulation(lambda: self._app.simulate_halfday(risk_level, hours=9))

    def _run_simulation(self, action) -> None:
        """simulate_* をバックグラウンドスレッドで実行し、無効化時はメインスレッドで通知する。"""

        def target() -> None:
            try:
                action()
            except SimulationDisabledError as error:
                # tkinter widgets are not thread-safe; hop back to the main
                # thread via after() before showing the dialog.
                self._parent.after(0, lambda: messagebox.showerror("シミュレーション無効", str(error)))

        threading.Thread(target=target, daemon=True).start()
