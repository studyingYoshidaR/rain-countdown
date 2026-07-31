"""VLCの無いWindows PC向けのフォールバック音声再生(FR-4.5)。

標準ライブラリの winsound を使い、util_audio_player と同じ
インターフェース(play_audio_list / stop_audio)を提供する。

制約(util_audio_player との差分):
- 出力デバイスの選択不可(Windowsの既定デバイスに出力される)
- 音量調整不可(システム音量に従う。volume引数は無視される)

本モジュールは Windows 以外では import できない(winsound が存在しないため)。
"""

from __future__ import annotations

import logging
import threading
import winsound
from typing import Optional, Sequence

logger = logging.getLogger(__name__)


class WinsoundAudioPlayer:
    """winsound による逐次WAV再生。世代カウンタ方式で stop_audio() の割込みに対応する。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._generation = 0

    def play_audio(self, filepath: str, device_name: Optional[str] = None, volume: int = 60) -> bool:
        """単一のWAVファイルを再生する。device_name / volume は利用できず無視される。"""
        return self.play_audio_list([filepath], device_name=device_name, volume=volume)

    def play_audio_list(
        self, file_list: Sequence[str], device_name: Optional[str] = None, volume: int = 60
    ) -> bool:
        """WAVファイル列を順に再生する。stop_audio() による中断で False を返す。"""
        with self._lock:
            self._generation += 1
            my_generation = self._generation

        for filepath in file_list:
            with self._lock:
                if my_generation != self._generation:
                    return False  # interrupted by stop_audio() or a newer playback
            try:
                # SND_NODEFAULT: raise instead of playing the system default
                # sound when the file cannot be played (e.g. missing file).
                winsound.PlaySound(str(filepath), winsound.SND_FILENAME | winsound.SND_NODEFAULT)
            except RuntimeError as error:
                logger.warning("winsound playback failed for %s: %s", filepath, error)
                return False
        return True

    def stop_audio(self) -> None:
        """現在の再生を停止し、再生列の残りをキャンセルする。"""
        with self._lock:
            self._generation += 1
        winsound.PlaySound(None, winsound.SND_PURGE)
