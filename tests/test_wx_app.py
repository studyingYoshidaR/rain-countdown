import os
import shutil
from pathlib import Path

import pytest

from alert_weather.analysis.halfday_forecast import RiskLevel
from alert_weather.apps.wx_app import SimulationDisabledError, WeatherAlertApp
from alert_weather.core.config import ConfigError, ConfigStore
from alert_weather.core.state import StateStore
from alert_weather.ipc.protocol import IpcRequest
from alert_weather.notify.base import Announcement, Notifier
from alert_weather.notify.phrases import PhraseBook

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROJECT_CONFIG_PATH = PROJECT_ROOT / "config" / "config.example.yaml"
VOICE_MASTER_PATH = PROJECT_ROOT / "config" / "voice_master.yaml"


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
    # Use a copy of the real project config so the tests stay in sync with it.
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
    notifier = FakeNotifier()
    weather_app = WeatherAlertApp(
        config_store=config_store,
        state_store=state_store,
        phrase_book=phrase_book,
        notifier=notifier,
        nowcast_source=None,
        warning_source=None,
        forecast_source=None,
        open_meteo_source=None,
    )
    return weather_app, notifier


def _disable_simulation(config_path: Path) -> None:
    text = config_path.read_text(encoding="utf-8").replace("simulation:\n  enabled: true", "simulation:\n  enabled: false")
    config_path.write_text(text, encoding="utf-8")
    # Force a distinct mtime so ConfigStore.reload_if_changed() detects the edit
    # even on filesystems with coarse (e.g. 1-second) timestamp resolution.
    stat = config_path.stat()
    os.utime(config_path, (stat.st_atime, stat.st_mtime + 10))


def test_simulate_countdown_stage_prefixes_simulation_notice(app):
    weather_app, notifier = app
    weather_app.simulate_countdown_stage(60)
    assert len(notifier.announcements) == 1
    text = notifier.announcements[0].text
    assert text.startswith("これはシミュレーションです。")
    assert "60分" in text


def test_simulate_rain_started(app):
    weather_app, notifier = app
    weather_app.simulate_rain_started()
    assert "雨が降り始めました" in notifier.announcements[0].text


def test_notifications_are_read_twice_with_repeat_notice(app):
    # Each notification appends "繰り返します。" and replays the spoken body once more.
    weather_app, notifier = app
    weather_app.simulate_rain_started()
    ann = notifier.announcements[-1]
    assert ann.text.endswith("繰り返します。")
    # chime_paths is empty in this fixture, so the whole body is the spoken part:
    # the tail must replay the same body parts that came first.
    assert list(ann.wav_parts[-2:]) == list(ann.wav_parts[:2])


def test_repeat_does_not_replay_the_chime(app, tmp_path):
    # With an urgent chime configured, the rain-start chime must sound only once
    # even though the spoken body is read twice.
    weather_app, notifier = app
    custom_chime = (tmp_path / "custom_urgent.wav").as_posix()
    weather_app.set_config({"audio.chime_urgent_path": custom_chime})

    weather_app.simulate_rain_started()
    wav_parts = [Path(part).as_posix() for part in notifier.announcements[-1].wav_parts]
    assert wav_parts.count(custom_chime) == 1


def test_set_config_chime_path_reflects_into_notifications(app, tmp_path):
    # Changing the urgent chime via set_config must take effect without a restart:
    # the next urgent notification (rain start) prepends the newly chosen WAV.
    weather_app, notifier = app
    custom_chime = (tmp_path / "custom_urgent.wav").as_posix()
    weather_app.set_config({"audio.chime_urgent_path": custom_chime})

    weather_app.simulate_rain_started()
    wav_parts = [Path(part).as_posix() for part in notifier.announcements[-1].wav_parts]
    assert custom_chime in wav_parts


def test_set_config_rejects_absolute_chime_key_typo(app):
    # Guard: only the whitelisted chime keys are accepted.
    weather_app, _ = app
    with pytest.raises(ConfigError):
        weather_app.set_config({"audio.chime_unknown_path": "x.wav"})


def test_simulate_onset_cancelled(app):
    weather_app, notifier = app
    weather_app.simulate_onset_cancelled()
    assert "解除" in notifier.announcements[0].text


def test_simulate_thunder_active_and_cleared(app):
    weather_app, notifier = app
    weather_app.simulate_thunder(True)
    weather_app.simulate_thunder(False)
    assert "発表されました" in notifier.announcements[0].text
    assert "解除されました" in notifier.announcements[1].text


def test_simulate_halfday_resolves_risk_phrase(app):
    weather_app, notifier = app
    weather_app.simulate_halfday(RiskLevel.HIGH, hours=6)
    assert "リスクが高い" in notifier.announcements[0].text


def test_simulate_raises_when_disabled(app, config_path):
    weather_app, notifier = app
    _disable_simulation(config_path)
    weather_app.config_store.reload_if_changed()
    with pytest.raises(SimulationDisabledError):
        weather_app.simulate_rain_started()
    assert notifier.announcements == []


def test_ipc_simulate_countdown_dispatches_and_notifies(app):
    weather_app, notifier = app
    response = weather_app.handle_ipc_request(
        IpcRequest(command="simulate", params={"target": "countdown", "stage_minutes": 30})
    )
    assert response.ok is True
    assert "30分" in notifier.announcements[0].text


def test_ipc_simulate_halfday_dispatches_and_notifies(app):
    weather_app, notifier = app
    response = weather_app.handle_ipc_request(
        IpcRequest(command="simulate", params={"target": "halfday", "risk_level": "conditional", "hours": 6})
    )
    assert response.ok is True
    assert "にわか雨" in notifier.announcements[0].text


def test_ipc_simulate_unknown_target_returns_error(app):
    weather_app, _ = app
    response = weather_app.handle_ipc_request(IpcRequest(command="simulate", params={"target": "bogus"}))
    assert response.ok is False
    assert "unknown simulate target" in response.error


def test_ipc_simulate_returns_error_when_disabled(app, config_path):
    weather_app, notifier = app
    _disable_simulation(config_path)
    weather_app.config_store.reload_if_changed()
    response = weather_app.handle_ipc_request(IpcRequest(command="simulate", params={"target": "rain_started"}))
    assert response.ok is False
    assert notifier.announcements == []


def test_set_config_updates_allowed_key(app):
    weather_app, _ = app
    new_config = weather_app.set_config({"quiet_hours.suppress.halfday": True})
    assert new_config.quiet_hours.suppress.halfday is True


def test_set_config_rejects_key_outside_whitelist(app):
    weather_app, _ = app
    with pytest.raises(ConfigError):
        weather_app.set_config({"audio.module_dir": "somewhere-else"})


def test_ipc_set_config_dispatches(app):
    weather_app, _ = app
    response = weather_app.handle_ipc_request(
        IpcRequest(command="set_config", params={"updates": {"quiet_hours.suppress.halfday": True}})
    )
    assert response.ok is True
    assert weather_app.config_store.current.quiet_hours.suppress.halfday is True


def test_ipc_set_config_rejects_non_object_updates(app):
    weather_app, _ = app
    response = weather_app.handle_ipc_request(IpcRequest(command="set_config", params={"updates": "not-a-dict"}))
    assert response.ok is False


def test_ipc_set_config_rejects_key_outside_whitelist(app):
    weather_app, _ = app
    response = weather_app.handle_ipc_request(
        IpcRequest(command="set_config", params={"updates": {"ipc.port": 12345}})
    )
    assert response.ok is False


def test_notify_appends_to_event_log(app):
    weather_app, _ = app
    weather_app.simulate_rain_started()
    event_log = weather_app.status_board.get().event_log
    assert len(event_log) == 1
    assert "雨が降り始めました" in event_log[0].text


def test_event_log_caps_at_max_entries(app):
    weather_app, _ = app
    for _ in range(60):
        weather_app.simulate_rain_started()
    event_log = weather_app.status_board.get().event_log
    from alert_weather.apps.wx_app import EVENT_LOG_MAX_ENTRIES

    assert len(event_log) == EVENT_LOG_MAX_ENTRIES


def test_ipc_status_includes_event_log(app):
    weather_app, _ = app
    weather_app.simulate_rain_started()
    response = weather_app.handle_ipc_request(IpcRequest(command="status", params={}))
    assert response.ok is True
    assert len(response.result["event_log"]) == 1
    assert "雨が降り始めました" in response.result["event_log"][0]["text"]


def test_source_statuses_default_to_unknown(app):
    weather_app, _ = app
    from alert_weather.apps.wx_app import SOURCE_IDS

    statuses = weather_app.status_board.get().source_statuses
    assert set(statuses) == set(SOURCE_IDS)
    # Before any fetch, every source is "unknown" (ok is None).
    for status in statuses.values():
        assert status.ok is None
        assert status.last_success is None
        assert status.last_attempt is None


def test_record_source_result_tracks_success_and_failure():
    from datetime import datetime, timezone

    from alert_weather.apps.wx_app import SOURCE_NOWCAST, StatusBoard

    board = StatusBoard()
    t1 = datetime(2026, 7, 12, 1, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 7, 12, 1, 5, tzinfo=timezone.utc)

    board.record_source_result(SOURCE_NOWCAST, ok=True, at=t1)
    status = board.get().source_statuses[SOURCE_NOWCAST]
    assert status.ok is True
    assert status.last_success == t1
    assert status.last_attempt == t1

    # A later failure updates ok/last_attempt but preserves the prior success time.
    board.record_source_result(SOURCE_NOWCAST, ok=False, at=t2)
    status = board.get().source_statuses[SOURCE_NOWCAST]
    assert status.ok is False
    assert status.last_success == t1
    assert status.last_attempt == t2


def test_get_returns_isolated_source_statuses_copy():
    from datetime import datetime, timezone

    from alert_weather.apps.wx_app import SOURCE_THUNDER, StatusBoard

    board = StatusBoard()
    snapshot = board.get()
    # Mutating the returned dict must not affect the board's internal state.
    snapshot.source_statuses["injected"] = object()
    board.record_source_result(SOURCE_THUNDER, ok=True, at=datetime.now(timezone.utc))
    assert "injected" not in board.get().source_statuses


def test_ipc_status_includes_source_statuses(app):
    weather_app, _ = app
    from alert_weather.apps.wx_app import SOURCE_IDS

    response = weather_app.handle_ipc_request(IpcRequest(command="status", params={}))
    assert response.ok is True
    assert set(response.result["source_statuses"]) == set(SOURCE_IDS)
    for entry in response.result["source_statuses"].values():
        assert set(entry) == {"ok", "last_success", "last_attempt"}


def test_ipc_stop_raises_shutdown_flag_without_restart(app):
    weather_app, _ = app
    assert weather_app.is_restart_requested() is False
    response = weather_app.handle_ipc_request(IpcRequest(command="stop", params={}))
    assert response.ok is True
    assert weather_app.wait_for_shutdown(timeout=0) is True
    assert weather_app.is_restart_requested() is False


def test_ipc_restart_raises_shutdown_flag_and_restart_flag(app):
    weather_app, _ = app
    response = weather_app.handle_ipc_request(IpcRequest(command="restart", params={}))
    assert response.ok is True
    assert weather_app.wait_for_shutdown(timeout=0) is True
    assert weather_app.is_restart_requested() is True


def test_relaunch_if_restart_requested_launches_new_process_when_requested(app, monkeypatch):
    import argparse

    from alert_weather.apps.wx_app import _relaunch_if_restart_requested

    weather_app, _ = app
    weather_app.handle_ipc_request(IpcRequest(command="restart", params={}))

    popen_calls = []
    monkeypatch.setattr(
        "alert_weather.apps.wx_app.subprocess.Popen",
        lambda argv, **kwargs: popen_calls.append((argv, kwargs)),
    )

    args = argparse.Namespace(nogui=True, config=None)
    _relaunch_if_restart_requested(weather_app, args)

    assert len(popen_calls) == 1
    argv, _ = popen_calls[0]
    assert argv[1:] == ["-m", "alert_weather.apps.wx_app", "--nogui"]


def test_relaunch_if_restart_requested_does_nothing_when_not_requested(app, monkeypatch):
    import argparse

    from alert_weather.apps.wx_app import _relaunch_if_restart_requested

    weather_app, _ = app
    weather_app.handle_ipc_request(IpcRequest(command="stop", params={}))

    popen_calls = []
    monkeypatch.setattr(
        "alert_weather.apps.wx_app.subprocess.Popen",
        lambda argv, **kwargs: popen_calls.append((argv, kwargs)),
    )

    args = argparse.Namespace(nogui=True, config=None)
    _relaunch_if_restart_requested(weather_app, args)

    assert popen_calls == []
