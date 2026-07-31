"""気象庁 高解像度降水ナウキャスト(実況N1・予測N2)からの降水強度取得(DS1)。

2026-07-11 実データ確認済み:
- targetTimes_N2.json は1つのbasetimeに対しvalidtimeが5分刻みで12個(60分先まで)。
- targetTimes_N1.json はbasetime==validtimeの1個のみ(実況)。
- タイルPNGはRGBA。無降水域は完全透過(alpha=0)で返り、404にはならない。
- パレット8色は tile.RAIN_INTENSITY_PALETTE_MMH の定義と実測で一致。
- 雨雲マップ用のオーバーレイタイルはズーム8〜12で配信を確認済み(2026-07-12)。
  URLは surf/hrpns/{z}/{x}/{y}.png 形式で、basetime/validtime をパスに含む。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from io import BytesIO
from typing import Optional

import requests
from PIL import Image

from alert_weather.core.timeutil import is_stale, parse_jma_timestamp, utc_now
from alert_weather.datasources.base import (
    RainForecastSource,
    RainPoint,
    RainPointKind,
    SourceUnavailableError,
)
from alert_weather.datasources.tile import (
    TILE_SIZE_PX,
    TilePixel,
    decode_rgba_pixel_intensity_mmh,
    lonlat_to_tile_pixel,
    surrounding_tile_pixels,
)

_BASE_URL = "https://www.jma.go.jp/bosai/jmatile/data/nowc"
_DEFAULT_ZOOM = 10
_MAX_BASETIME_AGE = timedelta(minutes=15)


@dataclass(frozen=True)
class NowcastFrames:
    """雨雲マップが参照する、1つのbasetimeとその予測フレーム(validtime)一覧。"""

    basetime: str
    validtimes: tuple[str, ...]  # 昇順(先頭=実況相当の最古、末尾=60分先)


def build_overlay_tile_url_template(basetime: str, validtime: str) -> str:
    """指定 basetime/validtime の降水オーバーレイタイルURLテンプレートを返す。

    tkintermapview の overlay_tile_server 用に、ズーム・タイル座標を
    `{z}` / `{x}` / `{y}` プレースホルダとして残した文字列を返す
    (basetime/validtime は確定値として埋め込む)。
    """
    return f"{_BASE_URL}/{basetime}/none/{validtime}/surf/hrpns/{{z}}/{{x}}/{{y}}.png"


class JmaNowcastSource(RainForecastSource):
    """気象庁 高解像度降水ナウキャストから降水強度を取得するデータソース。"""

    def __init__(
        self,
        *,
        user_agent: str,
        timeout_sec: float = 10.0,
        pixel_window: int = 3,
        zoom: int = _DEFAULT_ZOOM,
        session: Optional[requests.Session] = None,
    ):
        self._timeout_sec = timeout_sec
        self._pixel_window = pixel_window
        self._zoom = zoom
        self._session = session or requests.Session()
        self._session.headers["User-Agent"] = user_agent

    def fetch(self, lat: float, lon: float) -> list[RainPoint]:
        """予測(N2, 5分刻み・60分先まで)の降水強度時系列を取得する。"""
        return self._fetch_series(lat, lon, target_times_file="targetTimes_N2.json", kind=RainPointKind.FORECAST)

    def fetch_forecast_frames(self) -> NowcastFrames:
        """雨雲マップ用に、最新basetimeとその予測フレーム(validtime)一覧を取得する。

        地点に依存しない(表示範囲のタイルは tkintermapview 側が取得するため)。
        取得失敗・鮮度異常時は SourceUnavailableError を送出する。
        """
        try:
            basetime, validtimes = self._latest_basetime_and_validtimes("targetTimes_N2.json")
            self._check_freshness(basetime)
            return NowcastFrames(basetime=basetime, validtimes=tuple(validtimes))
        except requests.RequestException as error:
            raise SourceUnavailableError(f"nowcast target times fetch failed: {error}") from error

    def fetch_latest_observed(self, lat: float, lon: float) -> RainPoint:
        """実況(N1)の最新時刻における降水強度を取得する。"""
        series = self._fetch_series(
            lat,
            lon,
            target_times_file="targetTimes_N1.json",
            kind=RainPointKind.OBSERVED,
            latest_only=True,
        )
        if not series:
            raise SourceUnavailableError("no observed data returned")
        return series[-1]

    def _fetch_series(
        self,
        lat: float,
        lon: float,
        *,
        target_times_file: str,
        kind: RainPointKind,
        latest_only: bool = False,
    ) -> list[RainPoint]:
        try:
            basetime, validtimes = self._latest_basetime_and_validtimes(target_times_file)
            self._check_freshness(basetime)

            target_validtimes = validtimes[-1:] if latest_only else validtimes
            center = lonlat_to_tile_pixel(lat, lon, self._zoom)
            window_pixels = surrounding_tile_pixels(center, self._pixel_window)

            return [
                RainPoint(
                    valid_time=parse_jma_timestamp(validtime),
                    intensity_mmh=self._max_intensity_at(basetime, validtime, window_pixels),
                    kind=kind,
                )
                for validtime in target_validtimes
            ]
        except requests.RequestException as error:
            raise SourceUnavailableError(f"nowcast fetch failed: {error}") from error

    def _latest_basetime_and_validtimes(self, target_times_file: str) -> tuple[str, list[str]]:
        entries = self._get_json(f"{_BASE_URL}/{target_times_file}")
        if not entries:
            raise SourceUnavailableError(f"empty target times: {target_times_file}")

        latest_basetime = max(entry["basetime"] for entry in entries)
        validtimes = sorted(entry["validtime"] for entry in entries if entry["basetime"] == latest_basetime)
        return latest_basetime, validtimes

    def _check_freshness(self, basetime: str) -> None:
        basetime_at = parse_jma_timestamp(basetime)
        if is_stale(basetime_at, max_age=_MAX_BASETIME_AGE, reference=utc_now()):
            raise SourceUnavailableError(f"basetime is stale: {basetime}")

    def _max_intensity_at(self, basetime: str, validtime: str, window_pixels: list[TilePixel]) -> float:
        unique_tile_coords = {(p.tile_x, p.tile_y) for p in window_pixels}
        tile_images = {
            coords: self._fetch_tile_image(basetime, validtime, *coords) for coords in unique_tile_coords
        }
        intensities = (
            decode_rgba_pixel_intensity_mmh(tile_images[(p.tile_x, p.tile_y)].getpixel((p.pixel_x, p.pixel_y)))
            for p in window_pixels
        )
        return max(intensities, default=0.0)

    def _fetch_tile_image(self, basetime: str, validtime: str, tile_x: int, tile_y: int) -> Image.Image:
        url = f"{_BASE_URL}/{basetime}/none/{validtime}/surf/hrpns/{self._zoom}/{tile_x}/{tile_y}.png"
        response = self._session.get(url, timeout=self._timeout_sec)
        response.raise_for_status()
        return Image.open(BytesIO(response.content)).convert("RGBA")

    def _get_json(self, url: str):
        response = self._session.get(url, timeout=self._timeout_sec)
        response.raise_for_status()
        return response.json()
