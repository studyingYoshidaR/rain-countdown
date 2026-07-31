"""チャイム音声(chime_info.wav / chime_urgent.wav)を生成するスクリプト。

外部音源に依存せず、正弦波から手続き的に生成する(暫定音)。
より聞き取りやすい音源に差し替える場合は、同名ファイルを assets/voice/ に
配置すればよい(voice_master.yaml 側の変更は不要)。
"""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path
from typing import Sequence, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = PROJECT_ROOT / "assets" / "voice"

SAMPLE_RATE = 24000  # VOICEVOX合成音声(24kHz)と一致させ、WAV連結再生時のフォーマット不一致を防ぐ
FADE_SECONDS = 0.01
VOLUME = 0.5


def _write_beep(path: Path, tones: Sequence[Tuple[float, float]]) -> None:
    """tones: (周波数[Hz], 長さ[秒]) のリスト。周波数0は無音(間)を表す。"""
    frames = bytearray()
    for frequency_hz, duration_sec in tones:
        sample_count = int(SAMPLE_RATE * duration_sec)
        fade_samples = max(1, int(SAMPLE_RATE * FADE_SECONDS))
        for i in range(sample_count):
            fade = min(1.0, i / fade_samples, (sample_count - i) / fade_samples)
            value = VOLUME * fade * math.sin(2 * math.pi * frequency_hz * i / SAMPLE_RATE)
            frames += struct.pack("<h", int(value * 32767))

    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(SAMPLE_RATE)
        wav_file.writeframes(bytes(frames))


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    _write_beep(OUTPUT_DIR / "chime_info.wav", [(880.0, 0.15)])
    _write_beep(OUTPUT_DIR / "chime_urgent.wav", [(1046.5, 0.12), (0.0, 0.04), (1318.5, 0.12)])
    print(f"生成しました: {OUTPUT_DIR / 'chime_info.wav'}")
    print(f"生成しました: {OUTPUT_DIR / 'chime_urgent.wav'}")


if __name__ == "__main__":
    main()
