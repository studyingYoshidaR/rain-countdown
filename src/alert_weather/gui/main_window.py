"""サイドバーナビゲーション構成のメインウィンドウ(CustomTkinter)。

各タブの実装は同ディレクトリの dashboard_tab.py / map_tab.py / simulation_tab.py /
settings_tab.py に分離する(1ファイルの肥大化を避けるため)。本ファイルは
ウィンドウ全体のライフサイクル(表示/非表示・ポーリング・タブの切替)のみを担う。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Dict

import customtkinter as ctk

from alert_weather.gui.dashboard_tab import DashboardTab
from alert_weather.gui.map_tab import MapTab
from alert_weather.gui.settings_tab import SettingsTab
from alert_weather.gui.simulation_tab import SimulationTab

if TYPE_CHECKING:
    from alert_weather.apps.wx_app import WeatherAlertApp

_NAV_ITEMS = ("ダッシュボード", "雨雲マップ", "シミュレーション", "設定")


class MainWindow(ctk.CTk):
    """左サイドバーで4画面(ダッシュボード/雨雲マップ/シミュレーション/設定)を切り替えるウィンドウ。"""

    def __init__(self, app: "WeatherAlertApp", *, update_interval_ms: int):
        super().__init__()
        self._app = app
        self._update_interval_ms = update_interval_ms

        self.title("alert_weather")
        # Height reduced from 600 to 500 (2026-07-13, user request) so the dashboard's
        # mini map ends up close to square instead of visibly tall; verified against
        # the mini map container's measured aspect ratio and that the event log box
        # no longer gets clipped below its requested height at this size.
        self.geometry("900x500")
        self.protocol("WM_DELETE_WINDOW", self._on_close_button)

        self._content_frames: Dict[str, ctk.CTkFrame] = {}
        self._nav_buttons: Dict[str, ctk.CTkButton] = {}
        self._active_nav = _NAV_ITEMS[0]

        self._build_layout()
        self._select_nav(_NAV_ITEMS[0])
        self._poll()

        self.bind("<Left>", self._on_left_key)
        self.bind("<Right>", self._on_right_key)
        self.bind("<Up>", self._on_up_key)
        self.bind("<Down>", self._on_down_key)

    def _build_layout(self) -> None:
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=1)

        self._build_sidebar()
        self._build_content_area()

    def _build_sidebar(self) -> None:
        sidebar = ctk.CTkFrame(self, width=180, corner_radius=0)
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)

        ctk.CTkLabel(sidebar, text="alert_weather", font=ctk.CTkFont(size=18, weight="bold")).pack(
            padx=16, pady=(20, 5)
        )

        btn_frame = ctk.CTkFrame(sidebar, fg_color="transparent")
        btn_frame.pack(fill="x", padx=16, pady=(0, 20))
        btn_frame.grid_columnconfigure(0, weight=1)
        btn_frame.grid_columnconfigure(1, weight=1)

        restart_btn = ctk.CTkButton(
            btn_frame, text="↻ 再起動", width=60, fg_color="#d97706", hover_color="#b45309", command=self._on_restart_button
        )
        restart_btn.grid(row=0, column=0, padx=(0, 4))

        stop_btn = ctk.CTkButton(
            btn_frame, text="× 終了", width=60, fg_color="#dc2626", hover_color="#b91c1c", command=self._on_stop_button
        )
        stop_btn.grid(row=0, column=1, padx=(4, 0))

        for name in _NAV_ITEMS:
            button = ctk.CTkButton(
                sidebar, text=name, anchor="w", command=lambda n=name: self._select_nav(n)
            )
            button.pack(fill="x", padx=12, pady=4)
            self._nav_buttons[name] = button

        # Remember the theme's default button color so we can restore it when a
        # button is deselected (passing fg_color=None to configure() raises).
        self._nav_default_fg_color = self._nav_buttons[_NAV_ITEMS[0]].cget("fg_color")
        self._nav_active_fg_color = ("gray75", "gray25")

    def _build_content_area(self) -> None:
        container = ctk.CTkFrame(self, corner_radius=0)
        container.grid(row=0, column=1, sticky="nsew")
        container.grid_rowconfigure(0, weight=1)
        container.grid_columnconfigure(0, weight=1)

        for name in _NAV_ITEMS:
            frame = ctk.CTkFrame(container, fg_color="transparent")
            frame.grid(row=0, column=0, sticky="nsew")
            self._content_frames[name] = frame

        self._dashboard_tab = DashboardTab(self._content_frames["ダッシュボード"], self._app)
        self._map_tab = MapTab(self._content_frames["雨雲マップ"], self._app)
        self._simulation_tab = SimulationTab(self._content_frames["シミュレーション"], self._app)
        self._settings_tab = SettingsTab(self._content_frames["設定"], self._app)

    def _select_nav(self, name: str) -> None:
        self._active_nav = name
        self._content_frames[name].tkraise()
        for nav_name, button in self._nav_buttons.items():
            # Highlight the active nav button; restore the theme default otherwise.
            is_active = nav_name == name
            button.configure(fg_color=self._nav_active_fg_color if is_active else self._nav_default_fg_color)

        if name == "雨雲マップ":
            self._map_tab.on_shown()

    def _on_left_key(self, _event) -> None:
        if self._active_nav == "雨雲マップ":
            self._map_tab.step_frame(-1)

    def _on_right_key(self, _event) -> None:
        if self._active_nav == "雨雲マップ":
            self._map_tab.step_frame(1)

    def _on_up_key(self, _event) -> None:
        if self._active_nav == "雨雲マップ":
            self._map_tab.zoom_in()

    def _on_down_key(self, _event) -> None:
        if self._active_nav == "雨雲マップ":
            self._map_tab.zoom_out()

    def _on_restart_button(self) -> None:
        def task() -> None:
            import subprocess
            try:
                subprocess.run(["git", "pull"], cwd=str(self._app._project_root), check=True)
            except Exception as e:
                print(f"git pull error: {e}")
            self._app.request_restart()

        import threading
        threading.Thread(target=task, daemon=True).start()

    def _on_stop_button(self) -> None:
        def task() -> None:
            import subprocess
            try:
                subprocess.run(["git", "pull"], cwd=str(self._app._project_root), check=True)
            except Exception as e:
                print(f"git pull error: {e}")
            self._app.request_stop()

        import threading
        threading.Thread(target=task, daemon=True).start()

    def _on_close_button(self) -> None:
        self._app.request_hide()

    def _poll(self) -> None:
        if self._app.wait_for_shutdown(timeout=0):
            # Leave the mainloop when shutdown is requested (e.g. IPC "stop").
            # The actual teardown (app.stop()) is owned by run_gui()'s caller.
            self.destroy()
            return

        if self._app.is_visible_requested():
            self.deiconify()
        else:
            self.withdraw()

        self._dashboard_tab.refresh()
        self.after(self._update_interval_ms, self._poll)


def run_gui(app: "WeatherAlertApp", *, show_on_start: bool, update_interval_ms: int) -> None:
    """GUIを起動し、メインループが終了するまでブロックする。"""
    if show_on_start:
        app.request_show()

    window = MainWindow(app, update_interval_ms=update_interval_ms)
    if not show_on_start:
        window.withdraw()
    window.mainloop()
