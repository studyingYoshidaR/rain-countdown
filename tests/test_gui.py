import shutil
import time
import tkinter as tk
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from alert_weather.apps.wx_app import WeatherAlertApp
from alert_weather.core.config import ConfigStore
from alert_weather.core.state import StateStore
from alert_weather.notify.base import Announcement, Notifier
from alert_weather.notify.phrases import PhraseBook

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROJECT_CONFIG_PATH = PROJECT_ROOT / "config" / "config.example.yaml"
VOICE_MASTER_PATH = PROJECT_ROOT / "config" / "voice_master.yaml"


def _display_available(*, retries: int = 3, retry_delay_sec: float = 0.3) -> bool:
    # A transient TclError here (Windows Tcl/Tk init race, see _build_main_window)
    # must not be mistaken for "no display" and skip the whole module.
    for attempt in range(retries):
        try:
            root = tk.Tk()
            root.destroy()
            return True
        except tk.TclError:
            if attempt == retries - 1:
                return False
            time.sleep(retry_delay_sec)
    return False


pytestmark = pytest.mark.skipif(not _display_available(), reason="no display available for tkinter/customtkinter")


class FakeAudioGenerator:
    def generate_speech(self, text, speaker, output_dir, filename):
        path = Path(output_dir) / filename
        path.write_bytes(b"fake-wav-bytes")
        return str(path)


class FakeNotifier(Notifier):
    def __init__(self):
        self.announcements: list[Announcement] = []

    def notify(self, announcement: Announcement) -> None:
        self.announcements.append(announcement)


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    path = tmp_path / "config.yaml"
    shutil.copy(PROJECT_CONFIG_PATH, path)
    return path


@pytest.fixture
def app(tmp_path, config_path):
    config_store = ConfigStore(config_path)
    state_store = StateStore(tmp_path / "state.json")
    phrase_book = PhraseBook(
        master_path=VOICE_MASTER_PATH,
        cache_dir=tmp_path / "cache",
        chime_paths={},
        audio_generator=FakeAudioGenerator(),
        speaker=1,
    )
    weather_app = WeatherAlertApp(
        config_store=config_store,
        state_store=state_store,
        phrase_book=phrase_book,
        notifier=FakeNotifier(),
        nowcast_source=None,
        warning_source=None,
        forecast_source=None,
        open_meteo_source=None,
    )
    return weather_app


def _build_main_window(app, *, retries: int = 3, retry_delay_sec: float = 0.3):
    """MainWindow(CTk)を構築する。

    Windows上のTcl/Tk初期化は稀に一時的な TclError で失敗することがある
    (単体実行では再現せず、テストスイート内で複数のTkインスタンスを連続生成した
    際にのみ発生する環境依存の不安定性と判明している)。実装側の不具合ではなく
    Tclライブラリ初期化のタイミング競合のため、短いリトライで吸収する。
    """
    from alert_weather.gui.main_window import MainWindow

    for attempt in range(retries):
        try:
            return MainWindow(app, update_interval_ms=500)
        except tk.TclError:
            if attempt == retries - 1:
                raise
            time.sleep(retry_delay_sec)


@pytest.fixture
def window(app):
    win = _build_main_window(app)
    win.update()
    yield win
    win.destroy()


def test_main_window_builds_all_tabs(window):
    assert window._dashboard_tab is not None
    assert window._map_tab is not None
    assert window._simulation_tab is not None
    assert window._settings_tab is not None


def test_sidebar_nav_switches_active_content(window):
    window._select_nav("設定")
    assert window._active_nav == "設定"
    window._select_nav("シミュレーション")
    assert window._active_nav == "シミュレーション"


def test_map_tab_builds_without_fetching_frames(window):
    # Constructing the map tab must not trigger a live nowcast fetch; frames stay
    # None until the tab is actually shown (on_shown), keeping startup offline-safe.
    assert window._map_tab._frames is None


def test_dashboard_refresh_reflects_countdown_state(window, app):
    from alert_weather.analysis.onset import RainingState

    # simulate_* only fires the notification; it does not mutate the state
    # machine, so update StatusBoard directly to exercise the dashboard render.
    app.status_board.update(countdown_state=RainingState(clear_streak_started_at=None))
    window._dashboard_tab.refresh()
    assert "降雨中" in window._dashboard_tab._countdown_state_label.cget("text")


def test_dashboard_countdown_shows_remaining_time(window, app):
    from datetime import timedelta

    from alert_weather.analysis.onset import CountdownState
    from alert_weather.core.timeutil import utc_now

    onset = utc_now() + timedelta(minutes=35, seconds=12)
    app.status_board.update(
        countdown_state=CountdownState(
            onset_time=onset, notified_stage_minutes=frozenset(), consecutive_forecast_misses=0
        )
    )
    window._dashboard_tab.refresh()

    assert window._dashboard_tab._countdown_state_label.cget("text") == "COUNTDOWN"
    # Large readout should be roughly 00:35:xx (mm:ss under an hour uses MM:SS form).
    time_text = window._dashboard_tab._countdown_time_label.cget("text")
    assert time_text.startswith("35:") or time_text.startswith("34:")


def test_dashboard_status_panel_reflects_source_statuses(window, app):
    from datetime import datetime, timezone

    from alert_weather.apps.wx_app import SOURCE_FORECAST, SOURCE_NOWCAST

    now = datetime(2026, 7, 12, 1, 0, tzinfo=timezone.utc)
    app.status_board.record_source_result(SOURCE_NOWCAST, ok=True, at=now)
    app.status_board.record_source_result(SOURCE_FORECAST, ok=False, at=now)
    window._dashboard_tab.refresh()

    nowcast_text = window._dashboard_tab._source_status_labels[SOURCE_NOWCAST].cget("text")
    forecast_text = window._dashboard_tab._source_status_labels[SOURCE_FORECAST].cget("text")
    assert "正常" in nowcast_text
    assert "失敗" in forecast_text


def test_dashboard_mini_map_defaults_off(window):
    # The map widget must not exist until the user turns the switch on (ラズパイ軽量化).
    assert window._dashboard_tab._mini_map_widget is None
    assert window._dashboard_tab._mini_map_switch.get() is False


def test_dashboard_mini_map_toggle_creates_and_destroys_widget(window, app, monkeypatch):
    from alert_weather.datasources.jma_nowcast import NowcastFrames

    dashboard = window._dashboard_tab

    # Avoid a live network fetch for the overlay when the map turns on.
    monkeypatch.setattr(
        app,
        "fetch_nowcast_frames",
        lambda: NowcastFrames(basetime="20260712010500", validtimes=("20260712011000",)),
    )

    dashboard._mini_map_switch.select()
    dashboard._on_mini_map_toggled()
    window.update()
    assert dashboard._mini_map_widget is not None

    dashboard._mini_map_switch.deselect()
    dashboard._on_mini_map_toggled()
    window.update()
    assert dashboard._mini_map_widget is None


def test_dashboard_mini_map_default_zoom_matches_map_tab(window, app, monkeypatch):
    """ミニマップの既定ズームが雨雲マップタブと同じ(10)であること。

    ミニマップの既定値がズーム9だったとき、対象地点周辺は気象庁オーバーレイの
    404がほぼ全域に及ぶため、実際には近くに降水があっても「最大降水: なし」と
    表示され続けるという不具合(実質的には空のビューを見せていた)があった。
    """
    from alert_weather.datasources.jma_nowcast import NowcastFrames
    from alert_weather.gui.dashboard_tab import _MINI_MAP_ZOOM
    from alert_weather.gui.map_tab import _DEFAULT_ZOOM

    assert _MINI_MAP_ZOOM == _DEFAULT_ZOOM

    dashboard = window._dashboard_tab
    monkeypatch.setattr(
        app,
        "fetch_nowcast_frames",
        lambda: NowcastFrames(basetime="20260712010500", validtimes=("20260712011000",)),
    )
    dashboard._mini_map_switch.select()
    dashboard._on_mini_map_toggled()
    window.update()
    assert dashboard._mini_map_widget.zoom == _DEFAULT_ZOOM


def test_dashboard_mini_map_zoom_change_shows_loading_indicator(window, app, monkeypatch):
    from alert_weather.datasources.jma_nowcast import NowcastFrames

    dashboard = window._dashboard_tab
    monkeypatch.setattr(
        app,
        "fetch_nowcast_frames",
        lambda: NowcastFrames(basetime="20260712010500", validtimes=("20260712011000",)),
    )
    dashboard._mini_map_switch.select()
    dashboard._on_mini_map_toggled()
    window.update()
    dashboard._hide_mini_map_loading_bar()  # clear indicator state left by the initial load

    dashboard._mini_map_widget.tile_image_cache.clear()
    dashboard._mini_map_widget.set_zoom(9)
    window.update_idletasks()

    assert dashboard._mini_map_loading_bar.place_info() != {}
    assert dashboard._mini_map_max_intensity_label.cget("text") == "最大降水: 取得中..."


def test_dashboard_event_log_shows_simulated_notification(window, app):
    app.simulate_rain_started()
    window._dashboard_tab.refresh()
    log_text = window._dashboard_tab._event_log_box.get("1.0", "end")
    assert "雨が降り始めました" in log_text


def test_simulation_tab_countdown_button_calls_simulate(window, app):
    import time

    window._simulation_tab._countdown_stage_choice.set("30")
    window._simulation_tab._on_simulate_countdown_clicked()
    for _ in range(20):  # simulate runs on a background thread; poll briefly
        window.update()
        event_log = app.status_board.get().event_log
        if event_log:
            break
        time.sleep(0.05)

    assert any("30分" in entry.text for entry in event_log)


def test_settings_tab_loads_current_config_values(window, app):
    config = app.config_store.current
    assert window._settings_tab._lat_entry.get() == f"{config.location.lat}"
    assert window._settings_tab._lon_entry.get() == f"{config.location.lon}"


def test_settings_tab_save_persists_and_reloads(window, app, config_path):
    settings_tab = window._settings_tab
    settings_tab._suppress_vars["halfday"].set(True)
    settings_tab._on_save_clicked()

    reloaded = ConfigStore(config_path).current
    assert reloaded.quiet_hours.suppress.halfday is True


def test_settings_tab_save_preserves_comments(window, app, config_path):
    original_comments = [line for line in config_path.read_text(encoding="utf-8").splitlines() if "#" in line]
    assert original_comments

    window._settings_tab._on_save_clicked()

    after_text = config_path.read_text(encoding="utf-8")
    for comment_line in original_comments:
        assert comment_line in after_text


def test_settings_tab_chime_selection_included_only_when_changed(window):
    settings_tab = window._settings_tab
    # Default (unchanged) save must not touch the chime keys.
    assert "audio.chime_urgent_path" not in settings_tab._collect_updates()

    # Selecting a WAV includes the key with the chosen path.
    settings_tab._set_chime_path("urgent", "C:/sounds/my_urgent.wav")
    assert settings_tab._collect_updates()["audio.chime_urgent_path"] == "C:/sounds/my_urgent.wav"

    # Resetting back to the (default) original is a no-op: nothing is written.
    settings_tab._on_reset_chime("urgent")
    assert "audio.chime_urgent_path" not in settings_tab._collect_updates()


def test_settings_tab_reset_clears_existing_override(window):
    settings_tab = window._settings_tab
    # Simulate a config that already had an override: resetting must write "" to clear it.
    settings_tab._chime_original["info"] = "assets/voice/old.wav"
    settings_tab._set_chime_path("info", "assets/voice/old.wav")
    assert "audio.chime_info_path" not in settings_tab._collect_updates()

    settings_tab._on_reset_chime("info")
    assert settings_tab._collect_updates()["audio.chime_info_path"] == ""


def test_settings_tab_rejects_invalid_latitude(window, app):
    settings_tab = window._settings_tab
    settings_tab._lat_entry.delete(0, "end")
    settings_tab._lat_entry.insert(0, "not-a-number")
    with pytest.raises(ValueError):
        settings_tab._collect_updates()


def test_map_tab_apply_frame_updates_label_and_overlay(window):
    from alert_weather.datasources.jma_nowcast import NowcastFrames

    map_tab = window._map_tab
    frames = NowcastFrames(
        basetime="20260712010500",
        validtimes=("20260712011000", "20260712011500", "20260712012000"),
    )
    # Feed frames directly (bypassing the live network fetch) and apply frame #2.
    map_tab._on_frames_loaded(frames)
    map_tab._apply_frame(2)
    window.update_idletasks()

    # +10分 (frame index 2) on top, and the JST wall-clock time of that validtime
    # (20260712012000 UTC = 10:20 JST) in parentheses below.
    assert map_tab._time_label.cget("text") == "+10分\n(10:20)"
    assert map_tab._map_widget.overlay_tile_server is not None
    assert "20260712012000" in map_tab._map_widget.overlay_tile_server
    assert "{z}/{x}/{y}" in map_tab._map_widget.overlay_tile_server


def test_map_tab_right_left_arrow_keys_step_frame(window):
    from alert_weather.datasources.jma_nowcast import NowcastFrames

    map_tab = window._map_tab
    # Set directly (not via _select_nav) to avoid triggering on_shown()'s
    # background frame fetch, which needs a real nowcast_source the `app`
    # fixture doesn't provide.
    window._active_nav = "雨雲マップ"
    # 12 validtimes so the slider's number_of_steps (fixed at 11 in _build_widgets)
    # matches `to`, giving exact integer positions (as in real usage).
    base = datetime(2026, 7, 12, 1, 10, 0, tzinfo=timezone.utc)
    validtimes = tuple((base + timedelta(minutes=5 * i)).strftime("%Y%m%d%H%M%S") for i in range(12))
    frames = NowcastFrames(basetime="20260712010500", validtimes=validtimes)
    map_tab._on_frames_loaded(frames)
    window.update_idletasks()
    assert int(round(map_tab._time_slider.get())) == 0

    window._on_right_key(None)
    window.update_idletasks()
    assert int(round(map_tab._time_slider.get())) == 1

    window._on_right_key(None)
    window.update_idletasks()
    assert int(round(map_tab._time_slider.get())) == 2

    window._on_left_key(None)
    window.update_idletasks()
    assert int(round(map_tab._time_slider.get())) == 1


def test_map_tab_right_key_clamps_at_last_frame(window):
    from alert_weather.datasources.jma_nowcast import NowcastFrames

    map_tab = window._map_tab
    window._active_nav = "雨雲マップ"
    frames = NowcastFrames(
        basetime="20260712010500", validtimes=("20260712011000", "20260712011500")
    )
    map_tab._on_frames_loaded(frames)
    window.update_idletasks()

    window._on_right_key(None)
    window.update_idletasks()
    assert int(round(map_tab._time_slider.get())) == 1

    # Already at the last frame (2 validtimes -> max index 1); must stay clamped.
    window._on_right_key(None)
    window.update_idletasks()
    assert int(round(map_tab._time_slider.get())) == 1


def test_map_tab_left_key_clamps_at_zero(window):
    from alert_weather.datasources.jma_nowcast import NowcastFrames

    map_tab = window._map_tab
    window._active_nav = "雨雲マップ"
    frames = NowcastFrames(
        basetime="20260712010500", validtimes=("20260712011000", "20260712011500")
    )
    map_tab._on_frames_loaded(frames)
    window.update_idletasks()

    window._on_left_key(None)
    window.update_idletasks()
    assert map_tab._time_slider.get() == 0


def test_map_tab_arrow_keys_noop_before_frames_loaded(window):
    map_tab = window._map_tab
    window._active_nav = "雨雲マップ"
    assert map_tab._frames is None
    # Must not raise even though no frames have been loaded yet.
    window._on_right_key(None)
    window._on_left_key(None)


def test_map_tab_arrow_keys_are_window_global(window):
    """雨雲マップタブが表示中であれば、地図canvasにフォーカスが無くても
    ウィンドウレベルの左右矢印キーでフレームが移動できること。

    タブフレーム/canvasへの個別バインドだった版では、地図をクリックした瞬間に
    フォーカスが tkintermapview の内部canvasへ移り、以降キー操作が効かなくなる
    不具合があった(実機で「マップタブ左右キー操作に対応していない」と報告)。
    window-global バインド(MainWindow._on_left_key/_on_right_key)への変更で、
    どこにフォーカスがあっても雨雲マップ表示中なら操作できるようにしている。
    """
    from alert_weather.datasources.jma_nowcast import NowcastFrames

    map_tab = window._map_tab
    window._select_nav("雨雲マップ")
    base = datetime(2026, 7, 12, 1, 10, 0, tzinfo=timezone.utc)
    validtimes = tuple((base + timedelta(minutes=5 * i)).strftime("%Y%m%d%H%M%S") for i in range(12))
    map_tab._on_frames_loaded(NowcastFrames(basetime="20260712010500", validtimes=validtimes))
    window.update_idletasks()

    # Bindings live on the window itself, not the tab frame or map canvas.
    window_bindings = window.bind()
    assert "<Key-Right>" in window_bindings
    assert "<Key-Left>" in window_bindings

    window._on_right_key(None)
    window.update_idletasks()
    assert int(round(map_tab._time_slider.get())) == 1


def test_map_tab_arrow_keys_noop_when_other_tab_active(window):
    """雨雲マップ以外のタブ表示中は、ウィンドウレベルの矢印キーがフレームを
    動かさないこと(他タブでの矢印キー操作と衝突しないため)。"""
    from alert_weather.datasources.jma_nowcast import NowcastFrames

    map_tab = window._map_tab
    window._active_nav = "雨雲マップ"
    base = datetime(2026, 7, 12, 1, 10, 0, tzinfo=timezone.utc)
    validtimes = tuple((base + timedelta(minutes=5 * i)).strftime("%Y%m%d%H%M%S") for i in range(12))
    map_tab._on_frames_loaded(NowcastFrames(basetime="20260712010500", validtimes=validtimes))
    window.update_idletasks()

    window._active_nav = "ダッシュボード"
    window._on_right_key(None)
    window.update_idletasks()
    assert int(round(map_tab._time_slider.get())) == 0


class _FakeCanvasTile:
    def __init__(self, x, y):
        self.tile_name_position = (x, y)


def test_requeue_visible_tiles_reenqueues_all_visible_tiles():
    """可視タイルを現在ズームで再取得キューへ積み直すこと(同一ズームでのフレーム切替で
    オーバーレイが更新されない不具合の対策)。"""
    from alert_weather.gui.map_tab import _requeue_visible_tiles

    class FakeMapWidget:
        def __init__(self):
            self.zoom = 10.0
            self.canvas_tile_array = [
                [_FakeCanvasTile(908, 400), _FakeCanvasTile(908, 401)],
                [_FakeCanvasTile(909, 400), _FakeCanvasTile(909, 401)],
            ]
            self.image_load_queue_tasks = []

    widget = FakeMapWidget()
    assert _requeue_visible_tiles(widget) is True
    # Every visible tile is enqueued at the current (rounded) zoom.
    enqueued_coords = {(task[0][0], task[0][1], task[0][2]) for task in widget.image_load_queue_tasks}
    assert enqueued_coords == {
        (10, 908, 400),
        (10, 908, 401),
        (10, 909, 400),
        (10, 909, 401),
    }
    # Pending-tile counters are set so the GUI can drive a loading indicator.
    assert widget._am_tiles_pending == 4
    assert widget._am_tiles_total == 4


def test_requeue_visible_tiles_returns_false_before_map_drawn():
    """canvas_tile_array 未構築(初期描画前)では何も積まず False を返すこと。"""
    from alert_weather.gui.map_tab import _requeue_visible_tiles

    class FakeMapWidget:
        zoom = 10.0
        canvas_tile_array = []
        image_load_queue_tasks: list = []

    widget = FakeMapWidget()
    assert _requeue_visible_tiles(widget) is False
    assert widget.image_load_queue_tasks == []


class _FakeMapWidgetWithGeneration:
    def __init__(self, generation="gen_A"):
        self.overlay_tile_server = generation
        self.canvas_tile_array = []


def test_record_tile_max_intensity_tracks_strongest_pixel():
    """タイル単位の最大降水強度が正しく記録され、404/失敗タイルは0として扱われること。"""
    from PIL import Image

    from alert_weather.gui.map_tab import _record_tile_max_intensity, reset_max_intensity_tracker

    widget = _FakeMapWidgetWithGeneration()
    reset_max_intensity_tracker(widget)
    strong_tile = Image.new("RGBA", (2, 2), (0x00, 0x41, 0xFF, 255))  # 15.0 mm/h
    _record_tile_max_intensity(widget, widget.overlay_tile_server, 908, 400, strong_tile)
    _record_tile_max_intensity(widget, widget.overlay_tile_server, 908, 401, None)  # overlay 404: 0.0

    assert widget._am_tile_max_intensity[(908, 400)] == 15.0
    assert widget._am_tile_max_intensity[(908, 401)] == 0.0


def test_record_tile_max_intensity_discards_stale_generation():
    """フレーム/オーバーレイが切り替わった後に完了した古い世代の記録は破棄されること
    (ズーム変更でtkintermapviewのpre_cacheスレッドが古いvalidtimeのタイルを後から
    書き戻すレース対策)。_apply_frame は overlay_tile_server 変更の都度
    reset_max_intensity_tracker を呼ぶので、そのシーケンスを再現する。"""
    from PIL import Image

    from alert_weather.gui.map_tab import _record_tile_max_intensity, reset_max_intensity_tracker

    widget = _FakeMapWidgetWithGeneration("gen_A")
    reset_max_intensity_tracker(widget)  # tracker generation = "gen_A"

    # Frame changes: overlay_tile_server flips and the tracker is reset for gen_B,
    # while a request that started under gen_A is still in flight.
    widget.overlay_tile_server = "gen_B"
    reset_max_intensity_tracker(widget)  # tracker generation = "gen_B"

    strong_tile = Image.new("RGBA", (2, 2), (0x00, 0x41, 0xFF, 255))
    _record_tile_max_intensity(widget, "gen_A", 908, 400, strong_tile)  # stale write attempt

    assert (908, 400) not in widget._am_tile_max_intensity


def test_get_max_intensity_mmh_in_view_uses_only_visible_tiles():
    """可視タイル(canvas_tile_array)のみを対象に最大値を求め、視野外の記録は無視すること。"""
    from alert_weather.gui.map_tab import get_max_intensity_mmh_in_view, reset_max_intensity_tracker

    widget = _FakeMapWidgetWithGeneration()
    widget.canvas_tile_array = [[_FakeCanvasTile(908, 400)]]
    reset_max_intensity_tracker(widget)
    widget._am_tile_max_intensity[(908, 400)] = 7.5
    widget._am_tile_max_intensity[(999, 999)] = 90.0  # not currently visible

    assert get_max_intensity_mmh_in_view(widget) == 7.5


def test_get_max_intensity_mmh_in_view_returns_zero_when_no_data():
    from alert_weather.gui.map_tab import get_max_intensity_mmh_in_view

    class FakeMapWidget:
        canvas_tile_array = []

    assert get_max_intensity_mmh_in_view(FakeMapWidget()) == 0.0


class _FakeResponse:
    def __init__(self, status_code, raw=None):
        self.status_code = status_code
        self.raw = raw


def _solid_tile(color):
    from PIL import Image

    return Image.new("RGBA", (256, 256), color)


def test_generation_still_current_detects_change():
    """フレーム/オーバーレイ切替の途中で完了したリクエストの世代不一致を検出できること。"""
    from alert_weather.gui.map_tab import _generation_still_current

    widget = _FakeMapWidgetWithGeneration("gen_A")
    assert _generation_still_current(widget, "gen_A") is True

    widget.overlay_tile_server = "gen_B"
    assert _generation_still_current(widget, "gen_A") is False
    assert _generation_still_current(widget, "gen_B") is True


def test_reset_max_intensity_tracker_clears_previous_generation_entries():
    from alert_weather.gui.map_tab import reset_max_intensity_tracker

    widget = _FakeMapWidgetWithGeneration("gen_A")
    reset_max_intensity_tracker(widget)
    widget._am_tile_max_intensity[(1, 2)] = 50.0

    widget.overlay_tile_server = "gen_B"
    reset_max_intensity_tracker(widget)

    assert widget._am_tile_max_intensity == {}
    assert widget._am_tile_max_intensity_generation == "gen_B"


def test_overlay_tolerant_request_image_keeps_background_on_overlay_404(window, monkeypatch):
    """オーバーレイタイルが404の座標でも背景タイルを空にせず返す(縮尺変更でマップが消えない)。

    tkintermapview 標準の request_image はオーバーレイ404で背景ごと空タイル化する。
    _install_overlay_tolerant_request_image のパッチ版はオーバーレイをスキップして背景を残す。
    """
    import tkintermapview
    from PIL import Image

    from alert_weather.gui import map_tab as map_tab_module

    map_widget = window._map_tab._map_widget
    map_widget.overlay_tile_server = "https://example.invalid/overlay/{z}/{x}/{y}.png"

    background = _solid_tile((10, 20, 30, 255))

    # Background fetch returns a valid PNG; overlay fetch returns HTTP 404.
    def fake_get(url, stream=True, headers=None, timeout=None):
        return _FakeResponse(404 if "overlay" in url else 200)

    def fake_open(raw):
        return background

    monkeypatch.setattr(map_tab_module.requests, "get", fake_get)
    monkeypatch.setattr(map_tab_module.Image, "open", fake_open)

    result = tkintermapview.TkinterMapView.request_image(map_widget, 9, 455, 201)

    # A real PhotoImage (background) is returned, not the grey empty tile.
    assert result is not map_widget.empty_tile_image
    assert result is map_widget.tile_image_cache["9455201"]


def test_overlay_tolerant_request_image_composites_when_overlay_present(window, monkeypatch):
    """オーバーレイが200で取得できる座標では背景+オーバーレイの合成結果を返す。"""
    import tkintermapview

    from alert_weather.gui import map_tab as map_tab_module

    map_widget = window._map_tab._map_widget
    map_widget.overlay_tile_server = "https://example.invalid/overlay/{z}/{x}/{y}.png"

    def fake_get(url, stream=True, headers=None, timeout=None):
        return _FakeResponse(200)

    def fake_open(raw):
        return _solid_tile((100, 100, 100, 255))

    monkeypatch.setattr(map_tab_module.requests, "get", fake_get)
    monkeypatch.setattr(map_tab_module.Image, "open", fake_open)

    result = tkintermapview.TkinterMapView.request_image(map_widget, 10, 910, 403)

    assert result is not map_widget.empty_tile_image
    assert result is map_widget.tile_image_cache["10910403"]


def test_map_tab_loading_percent_updates_and_hides_on_completion(window):
    """読込中は0-100%のパーセント表示が進み、完了すると読込バー/ラベルが隠れること。

    place_info() の有無で表示/非表示を判定する(winfo_ismapped() はウィンドウの
    表示状態・タブの選択状態に依存し、window フィクスチャでは安定して確認できない
    ため使わない)。
    """
    map_tab = window._map_tab
    map_tab._map_widget._am_tiles_pending = 10
    map_tab._map_widget._am_tiles_total = 10

    map_tab._show_loading_bar()
    map_tab._poll_tile_loading()
    window.update_idletasks()
    assert map_tab._loading_percent_label.cget("text") == "0%"
    assert map_tab._loading_bar.place_info() != {}

    map_tab._map_widget._am_tiles_pending = 4  # 6 of 10 done
    map_tab._poll_tile_loading()
    window.update_idletasks()
    assert map_tab._loading_percent_label.cget("text") == "60%"

    map_tab._map_widget._am_tiles_pending = 0  # done
    map_tab._poll_tile_loading()
    window.update_idletasks()
    assert map_tab._loading_bar.place_info() == {}
    assert map_tab._loading_percent_label.place_info() == {}


def test_map_tab_zoom_change_shows_loading_indicator(window):
    """ユーザーがズームを変えたとき(_apply_frame を経由しない経路)も読込中
    インジケータが表示されること。

    修正前は _apply_frame からのみ読込中表示を出しており、マウスホイール等の
    ズーム操作では何の表示も無いまま数秒〜十数秒間タイルが空白
    (not_loaded_tile_image)になり、「縮尺を変えると雨雲が消える」ように見えた。
    """
    from alert_weather.datasources.jma_nowcast import NowcastFrames

    map_tab = window._map_tab
    map_tab._on_frames_loaded(
        NowcastFrames(basetime="20260712010500", validtimes=("20260712011000", "20260712011500"))
    )
    window.update_idletasks()
    map_tab._hide_loading_bar()  # clear indicator state left by frame loading above

    # Force at least one tile to be a cache-miss so draw_zoom() enqueues something.
    map_tab._map_widget.tile_image_cache.clear()
    map_tab._map_widget.set_zoom(11)
    window.update_idletasks()

    assert map_tab._loading_bar.place_info() != {}
    assert map_tab._max_intensity_label.cget("text") == "最大降水: 取得中..."


def test_get_tile_coverage_in_view_reports_covered_and_total():
    from alert_weather.gui.map_tab import get_tile_coverage_in_view, reset_max_intensity_tracker

    widget = _FakeMapWidgetWithGeneration()
    widget.canvas_tile_array = [[_FakeCanvasTile(1, 1), _FakeCanvasTile(1, 2)]]
    reset_max_intensity_tracker(widget)
    widget._am_tile_max_intensity[(1, 1)] = 0.0  # fetched (404 counts as fetched)
    # (1, 2) was never recorded -> simulates a connection error for that tile.

    covered, total = get_tile_coverage_in_view(widget)
    assert covered == 1
    assert total == 2


def test_get_tile_coverage_in_view_returns_zero_zero_when_no_visible_tiles():
    from alert_weather.gui.map_tab import get_tile_coverage_in_view

    widget = _FakeMapWidgetWithGeneration()
    widget.canvas_tile_array = []
    assert get_tile_coverage_in_view(widget) == (0, 0)


def test_refresh_max_intensity_label_distinguishes_states(window):
    """取得中・なし・一部未取得・取得失敗・正常値の各状態でラベル文言が異なること。"""
    from alert_weather.gui.map_tab import reset_max_intensity_tracker

    map_tab = window._map_tab
    widget = map_tab._map_widget
    widget.canvas_tile_array = [[_FakeCanvasTile(1, 1), _FakeCanvasTile(1, 2)]]
    reset_max_intensity_tracker(widget)

    # All visible tiles unreachable (connection errors) -> distinct from "no rain".
    map_tab._refresh_max_intensity_label()
    assert map_tab._max_intensity_label.cget("text") == "最大降水: 取得失敗"

    # Fetched successfully, zero precipitation everywhere.
    widget._am_tile_max_intensity[(1, 1)] = 0.0
    widget._am_tile_max_intensity[(1, 2)] = 0.0
    map_tab._refresh_max_intensity_label()
    assert map_tab._max_intensity_label.cget("text") == "最大降水: なし"

    # One tile still missing, but the fetched ones show rain.
    del widget._am_tile_max_intensity[(1, 2)]
    widget._am_tile_max_intensity[(1, 1)] = 12.5
    map_tab._refresh_max_intensity_label()
    assert map_tab._max_intensity_label.cget("text") == "最大降水: 12.5 mm/h(一部未取得)"

    # Fully covered with rain.
    widget._am_tile_max_intensity[(1, 2)] = 3.0
    map_tab._refresh_max_intensity_label()
    assert map_tab._max_intensity_label.cget("text") == "最大降水: 12.5 mm/h"
