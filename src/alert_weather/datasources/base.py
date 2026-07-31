"""降水データソース共通の型と例外。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class RainPointKind(Enum):
    """降水強度時系列の各点が実況か予測かを表す。"""

    OBSERVED = "observed"
    FORECAST = "forecast"


@dataclass(frozen=True)
class RainPoint:
    """ある時刻における降水強度。"""

    valid_time: datetime  # UTC, tz-aware
    intensity_mmh: float
    kind: RainPointKind


class SourceUnavailableError(Exception):
    """データ取得の失敗、または鮮度異常(basetimeが古すぎる等)を表す。"""


class RainForecastSource(ABC):
    """対象地点の降水強度時系列を取得するデータソースの抽象。"""

    @abstractmethod
    def fetch(self, lat: float, lon: float) -> list[RainPoint]:
        """対象地点の降水強度時系列を取得する。

        取得失敗または鮮度異常の場合は SourceUnavailableError を送出する。
        """
