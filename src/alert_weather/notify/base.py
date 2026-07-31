"""通知の抽象。v1では音声のみ実装するが、将来のチャネル追加に備え抽象化する。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import IntEnum
from typing import Sequence


class Priority(IntEnum):
    """通知の優先度。数値が大きいほど優先度が高い。"""

    HALFDAY = 1
    THUNDER = 2
    COUNTDOWN = 3
    RAIN_NOW = 4


@dataclass(frozen=True)
class Announcement:
    """1件の通知内容。"""

    text: str
    wav_parts: Sequence[str]
    priority: Priority


class Notifier(ABC):
    """通知チャネルの抽象。"""

    @abstractmethod
    def notify(self, announcement: Announcement) -> None:
        """通知を送出する。"""
