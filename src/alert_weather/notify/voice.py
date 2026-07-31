"""既存の音声再生モジュール(util_audio_player)へのアダプタ。

alert_jma(eq_main.py)と同じ動的インポート方式を踏襲する: モジュールが
見つからない/依存(python-vlc, VLC本体)が無い環境ではモックへフォールバックし、
システム全体が音声なしでも動作を継続できるようにする。
"""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path
from typing import Optional, Protocol

from alert_weather.notify.base import Announcement, Notifier, Priority

logger = logging.getLogger(__name__)


class AudioPlayerModule(Protocol):
    """util_audio_player が満たすべきインターフェース(型検査用)。"""

    def play_audio_list(self, file_list: list, device_name: Optional[str] = None, volume: int = 60) -> bool: ...

    def stop_audio(self) -> None: ...


class _MockAudioPlayer:
    """util_audio_player が利用できない環境向けのモック実装。"""

    def play_audio_list(self, file_list, device_name=None, volume=60) -> bool:
        logger.info("[mock audio] would play: %s (device=%s, volume=%s)", file_list, device_name, volume)
        return True

    def stop_audio(self) -> None:
        pass


def load_audio_player_module(module_dir: Path) -> AudioPlayerModule:
    """util_audio_player を動的にimportする。

    フォールバック順: util_audio_player(VLC) → winsound(Windowsのみ) → モック。
    VLC本体が無い環境では python-vlc が ImportError ではなく OSError を
    送出するため、両方を捕捉する。
    """
    module_dir_str = str(module_dir.resolve())
    if module_dir_str not in sys.path:
        sys.path.insert(0, module_dir_str)
    try:
        import util_audio_player  # type: ignore

        return util_audio_player
    except (ImportError, OSError) as error:
        logger.warning("util_audio_player を読み込めません(%s)。", error)

    if sys.platform.startswith("win"):
        try:
            from alert_weather.notify.winsound_player import WinsoundAudioPlayer

            logger.info("winsound による再生へフォールバックします(デバイス選択・音量調整は不可)。")
            return WinsoundAudioPlayer()
        except Exception as error:
            logger.warning("winsound フォールバックも利用できません(%s)。", error)

    logger.warning("利用可能な再生手段がありません。音声再生をモックします。")
    return _MockAudioPlayer()


class AudioWorker:
    """優先度付きの音声再生。高優先度の通知は再生中の低優先度を打ち切る。

    util_audio_player は「世代カウンタ」方式で割込みを実現しており、
    新しい play_audio_list() 呼び出しは既存の再生を自動的に打ち切る。
    そのため本クラスは「優先度が足りる通知だけを実際に再生依頼する」
    フィルタとしての役割に専念する。
    """

    def __init__(self, *, audio_player: AudioPlayerModule, device_name: Optional[str], volume: int):
        self._audio_player = audio_player
        self._device_name = device_name
        self._volume = volume
        self._lock = threading.Lock()
        self._current_priority: Optional[Priority] = None
        self._current_token: Optional[object] = None

    def announce(self, announcement: Announcement) -> bool:
        """再生を開始したら True、優先度不足で破棄したら False を返す。"""
        with self._lock:
            if self._current_priority is not None and announcement.priority <= self._current_priority:
                return False
            self._audio_player.stop_audio()
            token = object()
            self._current_priority = announcement.priority
            self._current_token = token

        threading.Thread(target=self._play, args=(announcement, token), daemon=True).start()
        return True

    def _play(self, announcement: Announcement, token: object) -> None:
        try:
            self._audio_player.play_audio_list(
                list(announcement.wav_parts), device_name=self._device_name, volume=self._volume
            )
        except Exception:
            logger.exception("音声再生に失敗しました: %s", announcement.text)
        finally:
            with self._lock:
                if self._current_token is token:
                    self._current_priority = None
                    self._current_token = None


class VoiceNotifier(Notifier):
    """AudioWorkerを介した音声通知の実装。"""

    def __init__(self, *, audio_player: AudioPlayerModule, device_name: Optional[str], volume: int):
        self._worker = AudioWorker(audio_player=audio_player, device_name=device_name, volume=volume)

    def notify(self, announcement: Announcement) -> None:
        self._worker.announce(announcement)
