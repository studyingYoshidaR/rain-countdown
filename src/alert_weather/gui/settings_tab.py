"""設定タブ: 地点・通知抑止時間帯・G2定時実行時刻・チャイム音声の編集(FR-4.3、SET_CONFIG_ALLOWED_KEYS)。"""

from __future__ import annotations

import wave
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import TYPE_CHECKING, Optional

import customtkinter as ctk

from alert_weather.core.config import ConfigError

if TYPE_CHECKING:
    from alert_weather.apps.wx_app import WeatherAlertApp

_SUPPRESS_FIELDS = (
    ("countdown_stage", "カウントダウン段階"),
    ("rain_started", "降雨開始"),
    ("onset_cancelled", "予測解除"),
    ("thunder_started", "雷注意報発表"),
    ("thunder_cleared", "雷注意報解除"),
    ("halfday", "G2判定"),
    ("system", "システム通知"),
)

# (chime識別子, 表示名, config.yaml のドット区切りキー)。
_CHIME_FIELDS = (
    ("info", "情報系 (chime_info)", "audio.chime_info_path"),
    ("urgent", "緊急系 (chime_urgent)", "audio.chime_urgent_path"),
)

_DEFAULT_CHIME_LABEL = "既定 (バンドル同梱)"


class SettingsTab:
    """`ConfigStore` の主要項目を編集し `WeatherAlertApp.set_config` で保存するタブ。"""

    def __init__(self, parent: ctk.CTkFrame, app: "WeatherAlertApp"):
        self._app = app
        self._parent = parent
        self._suppress_vars: dict[str, ctk.BooleanVar] = {}
        # chime識別子 -> 選択中パス(None は既定WAVを使用)。保存時に config へ反映する。
        self._chime_paths: dict[str, Optional[str]] = {}
        # 読込時点の値。変更のないキーを再書込みしない(null→"" の無駄な差分を避ける)ための基準。
        self._chime_original: dict[str, Optional[str]] = {}
        self._chime_value_labels: dict[str, ctk.CTkLabel] = {}
        self._build_widgets(parent)
        self._load_from_config()

    def _build_widgets(self, parent: ctk.CTkFrame) -> None:
        self._build_location_section(parent, row=0)
        self._build_quiet_hours_section(parent, row=1)
        self._build_halfday_schedule_section(parent, row=2)
        self._build_chime_section(parent, row=3)

        ctk.CTkButton(parent, text="保存して反映", command=self._on_save_clicked).grid(
            row=4, column=0, columnspan=2, sticky="w", padx=8, pady=12
        )
        self._status_label = ctk.CTkLabel(parent, text="", text_color="gray")
        self._status_label.grid(row=5, column=0, columnspan=2, sticky="w", padx=8)

    def _build_location_section(self, parent: ctk.CTkFrame, *, row: int) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row, column=0, columnspan=2, sticky="ew", padx=8, pady=4)

        ctk.CTkLabel(frame, text="対象地点", font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, columnspan=4, sticky="w", padx=8, pady=(6, 2)
        )
        ctk.CTkLabel(frame, text="緯度").grid(row=1, column=0, sticky="w", padx=8)
        self._lat_entry = ctk.CTkEntry(frame, width=100)
        self._lat_entry.grid(row=1, column=1, sticky="w", padx=(0, 16), pady=(0, 8))
        ctk.CTkLabel(frame, text="経度").grid(row=1, column=2, sticky="w")
        self._lon_entry = ctk.CTkEntry(frame, width=100)
        self._lon_entry.grid(row=1, column=3, sticky="w", padx=8, pady=(0, 8))

    def _build_quiet_hours_section(self, parent: ctk.CTkFrame, *, row: int) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row, column=0, columnspan=2, sticky="ew", padx=8, pady=4)

        ctk.CTkLabel(frame, text="通知抑止時間帯(quiet_hours)", font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, columnspan=4, sticky="w", padx=8, pady=(6, 2)
        )

        self._quiet_enabled_var = ctk.BooleanVar()
        ctk.CTkCheckBox(frame, text="有効", variable=self._quiet_enabled_var).grid(
            row=1, column=0, sticky="w", padx=8, pady=(0, 4)
        )

        ctk.CTkLabel(frame, text="開始").grid(row=1, column=1, sticky="w")
        self._quiet_start_entry = ctk.CTkEntry(frame, width=80, placeholder_text="HH:MM")
        self._quiet_start_entry.grid(row=1, column=2, sticky="w", padx=(0, 16))
        ctk.CTkLabel(frame, text="終了").grid(row=1, column=3, sticky="w")
        self._quiet_end_entry = ctk.CTkEntry(frame, width=80, placeholder_text="HH:MM")
        self._quiet_end_entry.grid(row=1, column=4, sticky="w", padx=8)

        ctk.CTkLabel(frame, text="抑止時間帯中に抑止する通知種別").grid(
            row=2, column=0, columnspan=5, sticky="w", padx=8, pady=(8, 2)
        )
        for i, (field_name, label_text) in enumerate(_SUPPRESS_FIELDS):
            var = ctk.BooleanVar()
            self._suppress_vars[field_name] = var
            ctk.CTkCheckBox(frame, text=label_text, variable=var).grid(
                row=3 + i // 3, column=i % 3, sticky="w", padx=8, pady=2
            )

    def _build_halfday_schedule_section(self, parent: ctk.CTkFrame, *, row: int) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row, column=0, columnspan=2, sticky="ew", padx=8, pady=4)

        ctk.CTkLabel(frame, text="G2 定時実行時刻(halfday_forecast.run_times_jst)", font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=8, pady=(6, 2)
        )
        ctk.CTkLabel(
            frame, text="カンマ区切りで指定(例: 05:30, 16:30)。要素数は自由に変更可能。", text_color="gray"
        ).grid(row=1, column=0, columnspan=2, sticky="w", padx=8)
        self._run_times_entry = ctk.CTkEntry(frame, width=300)
        self._run_times_entry.grid(row=2, column=0, columnspan=2, sticky="w", padx=8, pady=(2, 8))

    def _build_chime_section(self, parent: ctk.CTkFrame, *, row: int) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row, column=0, columnspan=2, sticky="ew", padx=8, pady=4)

        ctk.CTkLabel(frame, text="チャイム音声(audio.chime_*_path)", font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, columnspan=4, sticky="w", padx=8, pady=(6, 2)
        )
        ctk.CTkLabel(
            frame, text="WAVファイルのみ。空欄(既定)はバンドル同梱音を使用。", text_color="gray"
        ).grid(row=1, column=0, columnspan=4, sticky="w", padx=8)

        for i, (chime, display_name, _config_key) in enumerate(_CHIME_FIELDS):
            base_row = 2 + i
            ctk.CTkLabel(frame, text=display_name).grid(row=base_row, column=0, sticky="w", padx=8, pady=4)
            value_label = ctk.CTkLabel(frame, text=_DEFAULT_CHIME_LABEL, text_color="gray", anchor="w")
            value_label.grid(row=base_row, column=1, sticky="w", padx=8, pady=4)
            self._chime_value_labels[chime] = value_label
            ctk.CTkButton(
                frame, text="選択…", width=70, command=lambda c=chime: self._on_choose_chime(c)
            ).grid(row=base_row, column=2, sticky="w", padx=4, pady=4)
            ctk.CTkButton(
                frame, text="既定に戻す", width=90, command=lambda c=chime: self._on_reset_chime(c)
            ).grid(row=base_row, column=3, sticky="w", padx=4, pady=4)

    def _on_choose_chime(self, chime: str) -> None:
        chosen = filedialog.askopenfilename(
            title="チャイムWAVを選択", filetypes=[("WAV ファイル", "*.wav")]
        )
        if not chosen:
            return
        try:
            with wave.open(chosen, "rb"):
                pass
        except (wave.Error, OSError) as error:
            messagebox.showerror("ファイルエラー", f"有効なWAVファイルではありません: {error}")
            return
        # Store POSIX-style path so YAML double-quoting never has to escape backslashes.
        self._set_chime_path(chime, Path(chosen).as_posix())

    def _on_reset_chime(self, chime: str) -> None:
        self._set_chime_path(chime, None)

    def _set_chime_path(self, chime: str, path: Optional[str]) -> None:
        self._chime_paths[chime] = path
        self._chime_value_labels[chime].configure(text=path if path else _DEFAULT_CHIME_LABEL)

    def _load_from_config(self) -> None:
        config = self._app.config_store.current

        self._lat_entry.insert(0, f"{config.location.lat}")
        self._lon_entry.insert(0, f"{config.location.lon}")

        if config.quiet_hours.enabled:
            self._quiet_enabled_var.set(True)
        self._quiet_start_entry.insert(0, config.quiet_hours.window_jst[0])
        self._quiet_end_entry.insert(0, config.quiet_hours.window_jst[1])

        suppress = config.quiet_hours.suppress
        for field_name, var in self._suppress_vars.items():
            var.set(bool(getattr(suppress, field_name)))

        self._run_times_entry.insert(0, ", ".join(config.halfday_forecast.run_times_jst))

        self._set_chime_path("info", config.audio.chime_info_path)
        self._set_chime_path("urgent", config.audio.chime_urgent_path)
        self._chime_original = dict(self._chime_paths)

    def _on_save_clicked(self) -> None:
        try:
            updates = self._collect_updates()
        except ValueError as error:
            messagebox.showerror("入力エラー", str(error))
            return

        try:
            self._app.set_config(updates)
        except ConfigError as error:
            messagebox.showerror("保存エラー", str(error))
            return

        self._status_label.configure(text="保存しました。")

    def _collect_updates(self) -> dict:
        try:
            lat = float(self._lat_entry.get())
            lon = float(self._lon_entry.get())
        except ValueError as error:
            raise ValueError(f"緯度・経度は数値で入力してください: {error}") from error

        run_times = [token.strip() for token in self._run_times_entry.get().split(",") if token.strip()]
        if not run_times:
            raise ValueError("G2定時実行時刻を1つ以上指定してください。")

        updates: dict = {
            "location.lat": lat,
            "location.lon": lon,
            "quiet_hours.enabled": bool(self._quiet_enabled_var.get()),
            "quiet_hours.window_jst": [self._quiet_start_entry.get().strip(), self._quiet_end_entry.get().strip()],
            "halfday_forecast.run_times_jst": run_times,
        }
        for field_name, var in self._suppress_vars.items():
            updates[f"quiet_hours.suppress.{field_name}"] = bool(var.get())

        # Only write a chime key that actually changed. Empty string clears the
        # override (falls back to the bundled WAV); unchanged keys are left as-is
        # to avoid churning the config file (e.g. null -> "").
        for chime, _display_name, config_key in _CHIME_FIELDS:
            selected = self._chime_paths.get(chime)
            if selected != self._chime_original.get(chime):
                updates[config_key] = selected or ""
        return updates
