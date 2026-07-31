import shutil
from pathlib import Path

import pytest

from alert_weather.core.config import ConfigError, ConfigStore, ensure_config_exists

# config.yaml is per-device (gitignored); the tracked template is the stable
# source of truth for tests.
PROJECT_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "config.example.yaml"


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    # Copy the tracked template so the tests stay in sync with it.
    path = tmp_path / "config.yaml"
    shutil.copy(PROJECT_CONFIG_PATH, path)
    return path


def test_parses_quiet_hours_section(config_path: Path):
    config = ConfigStore(config_path).current
    quiet = config.quiet_hours
    assert quiet.enabled is True
    assert quiet.window_jst == ("23:00", "06:00")
    assert quiet.suppress.countdown_stage is True
    assert quiet.suppress.rain_started is False
    assert quiet.suppress.halfday is False
    assert quiet.strong_rain_override_enabled is True
    assert quiet.strong_rain_override_mmh == 10.0


def test_parses_audio_speaker(config_path: Path):
    config = ConfigStore(config_path).current
    assert config.audio.speaker == 2


def test_ensure_config_exists_generates_from_template(tmp_path: Path):
    template = tmp_path / "config.example.yaml"
    shutil.copy(PROJECT_CONFIG_PATH, template)
    target = tmp_path / "config.yaml"
    assert not target.exists()

    ensure_config_exists(target)

    assert target.exists()
    assert target.read_text(encoding="utf-8") == template.read_text(encoding="utf-8")


def test_ensure_config_exists_keeps_existing_file(tmp_path: Path):
    shutil.copy(PROJECT_CONFIG_PATH, tmp_path / "config.example.yaml")
    target = tmp_path / "config.yaml"
    target.write_text("sentinel: 1\n", encoding="utf-8")

    ensure_config_exists(target)

    # Existing per-device config must not be overwritten by the template.
    assert target.read_text(encoding="utf-8") == "sentinel: 1\n"


def test_ensure_config_exists_noop_without_template(tmp_path: Path):
    target = tmp_path / "config.yaml"
    ensure_config_exists(target)
    assert not target.exists()  # no template -> nothing created (ConfigStore will error later)


def test_chime_paths_default_to_none(config_path: Path):
    # Empty (unset) chime overrides parse to None so wx_app falls back to the bundled WAVs.
    audio = ConfigStore(config_path).current.audio
    assert audio.chime_info_path is None
    assert audio.chime_urgent_path is None


def test_set_config_updates_chime_path_and_persists(config_path: Path):
    store = ConfigStore(config_path)
    new_config = store.set_config({"audio.chime_urgent_path": "assets/voice/custom.wav"})
    assert new_config.audio.chime_urgent_path == "assets/voice/custom.wav"

    reloaded = ConfigStore(config_path).current
    assert reloaded.audio.chime_urgent_path == "assets/voice/custom.wav"


def test_set_config_empty_chime_path_clears_to_none(config_path: Path):
    store = ConfigStore(config_path)
    store.set_config({"audio.chime_info_path": "assets/voice/custom.wav"})
    cleared = store.set_config({"audio.chime_info_path": ""})
    assert cleared.audio.chime_info_path is None


def test_parses_halfday_thresholds(config_path: Path):
    halfday = ConfigStore(config_path).current.halfday_forecast
    assert halfday.high_total_mm == 1.0
    assert halfday.high_pop_percent == 50.0
    assert halfday.cond_total_mm == 0.5
    assert halfday.cond_pop_percent == 30.0


def test_parses_simulation_enabled(config_path: Path):
    assert ConfigStore(config_path).current.simulation.enabled is True


def test_set_location_updates_values_and_persists(config_path: Path):
    store = ConfigStore(config_path)
    new_config = store.set_location(35.0001, 139.0002)
    assert new_config.location.lat == 35.0001
    assert new_config.location.lon == 139.0002

    reloaded = ConfigStore(config_path).current
    assert reloaded.location.lat == 35.0001
    assert reloaded.location.lon == 139.0002


def test_set_location_preserves_comments(config_path: Path):
    original_comment_lines = [
        line for line in config_path.read_text(encoding="utf-8").splitlines() if "#" in line
    ]
    assert original_comment_lines, "test precondition: the config file must contain comments"

    ConfigStore(config_path).set_location(35.0001, 139.0002)

    text_after = config_path.read_text(encoding="utf-8")
    for comment_line in original_comment_lines:
        assert comment_line in text_after


def test_set_location_rejects_out_of_range(config_path: Path):
    store = ConfigStore(config_path)
    with pytest.raises(ConfigError):
        store.set_location(91.0, 139.0)


def test_set_config_updates_nested_bool_and_persists(config_path: Path):
    store = ConfigStore(config_path)
    new_config = store.set_config({"quiet_hours.suppress.halfday": True})
    assert new_config.quiet_hours.suppress.halfday is True

    reloaded = ConfigStore(config_path).current
    assert reloaded.quiet_hours.suppress.halfday is True


def test_set_config_updates_variable_length_list(config_path: Path):
    store = ConfigStore(config_path)
    new_config = store.set_config({"halfday_forecast.run_times_jst": ["06:00", "12:00", "18:00"]})
    assert new_config.halfday_forecast.run_times_jst == ("06:00", "12:00", "18:00")

    reloaded = ConfigStore(config_path).current
    assert reloaded.halfday_forecast.run_times_jst == ("06:00", "12:00", "18:00")


def test_set_config_updates_two_element_window(config_path: Path):
    store = ConfigStore(config_path)
    new_config = store.set_config({"quiet_hours.window_jst": ["22:00", "05:30"]})
    assert new_config.quiet_hours.window_jst == ("22:00", "05:30")


def test_set_config_updating_list_preserves_comment_after_the_list(config_path: Path):
    # Regression test: ruamel.yaml attaches a comment that follows a sequence
    # (e.g. the "# 抑止時間帯中に..." comment right after quiet_hours.window_jst)
    # to the CommentedSeq's own comment-attachment metadata (ca.items), keyed
    # by the last element's index. Replacing the sequence with a plain new
    # list silently discards that metadata and drops the comment. Updating
    # window_jst must not lose the comment that immediately follows it.
    original_text = config_path.read_text(encoding="utf-8")
    following_comment_line = next(
        line
        for line in original_text.splitlines()
        if "抑止時間帯中に音声を抑止する通知種別" in line
    )

    ConfigStore(config_path).set_config({"quiet_hours.window_jst": ["22:00", "05:30"]})

    text_after = config_path.read_text(encoding="utf-8")
    assert following_comment_line in text_after


def test_set_config_preserves_comments(config_path: Path):
    # Compare comment lines other than the one being edited (its own comment
    # stays, but the line as a whole naturally changes when the value changes).
    original_comment_lines = [
        line
        for line in config_path.read_text(encoding="utf-8").splitlines()
        if "#" in line and "halfday:" not in line
    ]
    assert original_comment_lines, "test precondition: the config file must contain comments"

    ConfigStore(config_path).set_config({"quiet_hours.suppress.halfday": True})

    text_after = config_path.read_text(encoding="utf-8")
    for comment_line in original_comment_lines:
        assert comment_line in text_after


def test_set_config_rejects_invalid_value_without_writing_file(config_path: Path):
    store = ConfigStore(config_path)
    original_text = config_path.read_text(encoding="utf-8")

    # high_total_mm must be float-convertible; "abc" fails in _parse's float() call
    # before anything is written back to disk.
    with pytest.raises(ConfigError):
        store.set_config({"halfday_forecast.high_total_mm": "abc"})

    assert config_path.read_text(encoding="utf-8") == original_text


def test_set_config_rejects_unknown_key(config_path: Path):
    store = ConfigStore(config_path)
    with pytest.raises(ConfigError):
        store.set_config({"quiet_hours.suppress.nonexistent_field": True})


def test_set_config_multiple_updates_in_one_call(config_path: Path):
    store = ConfigStore(config_path)
    new_config = store.set_config(
        {
            "quiet_hours.suppress.halfday": True,
            "quiet_hours.suppress.rain_started": True,
        }
    )
    assert new_config.quiet_hours.suppress.halfday is True
    assert new_config.quiet_hours.suppress.rain_started is True


def test_reload_if_changed_detects_file_edit(config_path: Path):
    store = ConfigStore(config_path)
    assert store.reload_if_changed() is False

    text = config_path.read_text(encoding="utf-8").replace("volume: 90", "volume: 50")
    config_path.write_text(text, encoding="utf-8")
    # Force a different mtime even on filesystems with coarse timestamps.
    import os

    stat = config_path.stat()
    os.utime(config_path, (stat.st_atime, stat.st_mtime + 10))

    assert store.reload_if_changed() is True
    assert store.current.audio.volume == 50
