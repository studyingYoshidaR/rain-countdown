"""気象庁 府県天気予報JSONから降水確率を取得する(DS3)。

2026-07-11 実データ確認済み(東京都 130000.json):
- ドキュメントは2要素の配列(短期予報, 週間予報)。短期予報は先頭要素。
- 短期予報の `timeSeries` に3系列(天気, 降水確率, 気温)が含まれ、
  降水確率系列は `pops` を持つ要素として識別できる。
- 降水確率は6時間区切り(timeDefinesが各区間の開始時刻)。
  例: "2026-07-11T12:00:00+09:00" は 12:00-18:00 の降水確率を表す。
- 一次細分区域(東京地方)のコードは "130010"。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

import requests

from alert_weather.datasources.base import SourceUnavailableError

_BASE_URL = "https://www.jma.go.jp/bosai/forecast/data/forecast"
_SHORT_TERM_REPORT_INDEX = 0


@dataclass(frozen=True)
class PrecipitationProbabilityPoint:
    """6時間区間の降水確率。period_start からの6時間分を表す。"""

    period_start: datetime
    probability_percent: float


class JmaForecastSource:
    """気象庁 府県天気予報JSONから降水確率時系列を取得するデータソース。"""

    def __init__(self, *, user_agent: str, timeout_sec: float = 10.0, session: Optional[requests.Session] = None):
        self._timeout_sec = timeout_sec
        self._session = session or requests.Session()
        self._session.headers["User-Agent"] = user_agent

    def fetch_precipitation_probabilities(
        self, prefecture_code: str, subarea_code: str
    ) -> list[PrecipitationProbabilityPoint]:
        """対象一次細分区域の6時間区切り降水確率時系列を取得する。"""
        try:
            reports = self._get_json(f"{_BASE_URL}/{prefecture_code}.json")
        except requests.RequestException as error:
            raise SourceUnavailableError(f"forecast fetch failed: {error}") from error

        pop_series = _find_pop_series(reports[_SHORT_TERM_REPORT_INDEX]["timeSeries"])
        area = _find_area(pop_series["areas"], subarea_code)
        if area is None:
            raise SourceUnavailableError(f"subarea code not found in forecast document: {subarea_code}")

        return [
            PrecipitationProbabilityPoint(period_start=datetime.fromisoformat(period_start), probability_percent=float(pop))
            for period_start, pop in zip(pop_series["timeDefines"], area["pops"])
            if pop != ""
        ]

    def _get_json(self, url: str) -> list[dict[str, Any]]:
        response = self._session.get(url, timeout=self._timeout_sec)
        response.raise_for_status()
        return response.json()


def _find_pop_series(time_series: list[dict[str, Any]]) -> dict[str, Any]:
    for series in time_series:
        if series["areas"] and "pops" in series["areas"][0]:
            return series
    raise SourceUnavailableError("precipitation probability series not found in forecast document")


def _find_area(areas: list[dict[str, Any]], area_code: str) -> Optional[dict[str, Any]]:
    for area in areas:
        if area["area"]["code"] == area_code:
            return area
    return None
