"""Open-Meteo から毎時降水量・降水確率を取得する(DS4, G2のクロスチェック/フォールバック用)。

2026-07-11 実データ確認済みの重要な仕様変更点:
- `/v1/jma` エンドポイント、および `/v1/forecast?models=jma_seamless` は
  `precipitation_probability` が全期間 null で返る(JMAモデルは確率を提供しない)。
- **`models` パラメータを指定しない既定の `/v1/forecast`(複数モデルのブレンド)
  のみが実際に非nullの降水確率を返す**ことを確認した。
  当初はJMA単体モデルの利用を想定していたが、確率が必須(FR-2.2)のため、
  本実装では既定エンドポイントを採用する(降水量そのものはJMAモデルより
  平滑化されている可能性がある点に留意)。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

import requests

from alert_weather.core.timeutil import JST
from alert_weather.datasources.base import SourceUnavailableError

_URL = "https://api.open-meteo.com/v1/forecast"


@dataclass(frozen=True)
class HourlyForecastPoint:
    """毎時の降水予測1点。"""

    time_jst: datetime
    precipitation_mm: float
    precipitation_probability_percent: Optional[float]
    weather_code: int


class OpenMeteoSource:
    """Open-Meteo(既定モデルブレンド)から毎時降水予測を取得するデータソース。"""

    def __init__(self, *, user_agent: str, timeout_sec: float = 10.0, session: Optional[requests.Session] = None):
        self._timeout_sec = timeout_sec
        self._session = session or requests.Session()
        self._session.headers["User-Agent"] = user_agent

    def fetch_hourly(self, lat: float, lon: float) -> list[HourlyForecastPoint]:
        """対象地点の毎時降水量・降水確率・天気コードの時系列を取得する。"""
        params = {
            "latitude": lat,
            "longitude": lon,
            "hourly": "precipitation,precipitation_probability,weather_code",
            "timezone": "Asia/Tokyo",
        }
        try:
            response = self._session.get(_URL, params=params, timeout=self._timeout_sec)
            response.raise_for_status()
            document: dict[str, Any] = response.json()
        except requests.RequestException as error:
            raise SourceUnavailableError(f"open-meteo fetch failed: {error}") from error

        hourly = document["hourly"]
        return [
            HourlyForecastPoint(
                time_jst=datetime.fromisoformat(time_str).replace(tzinfo=JST),
                precipitation_mm=float(precipitation),
                precipitation_probability_percent=(float(pop) if pop is not None else None),
                weather_code=int(weather_code),
            )
            for time_str, precipitation, pop, weather_code in zip(
                hourly["time"], hourly["precipitation"], hourly["precipitation_probability"], hourly["weather_code"]
            )
        ]
