import sys
import wave
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not sys.platform.startswith("win"), reason="winsound is Windows-only")


def _write_short_silence_wav(path: Path, duration_sec: float = 0.05) -> Path:
    sample_rate = 8000
    frame_count = int(sample_rate * duration_sec)
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(b"\x00\x00" * frame_count)
    return path


def test_plays_valid_wav_files_in_sequence(tmp_path: Path):
    from alert_weather.notify.winsound_player import WinsoundAudioPlayer

    wav_1 = _write_short_silence_wav(tmp_path / "a.wav")
    wav_2 = _write_short_silence_wav(tmp_path / "b.wav")

    player = WinsoundAudioPlayer()
    assert player.play_audio_list([str(wav_1), str(wav_2)]) is True


def test_missing_file_returns_false(tmp_path: Path):
    from alert_weather.notify.winsound_player import WinsoundAudioPlayer

    player = WinsoundAudioPlayer()
    assert player.play_audio_list([str(tmp_path / "missing.wav")]) is False


def test_stop_audio_does_not_break_subsequent_playback(tmp_path: Path):
    from alert_weather.notify.winsound_player import WinsoundAudioPlayer

    wav = _write_short_silence_wav(tmp_path / "a.wav")
    player = WinsoundAudioPlayer()
    player.stop_audio()
    assert player.play_audio(str(wav)) is True
