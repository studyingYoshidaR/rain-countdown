"""Webメルカトルタイル座標の計算と、気象庁降水タイルのパレット復号。

ネットワークI/Oを含まない純粋関数のみで構成する(単体テスト容易性のため)。
タイルPNGの取得自体は各データソースモジュール(jma_nowcast.py等)の責務とする。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Sequence

TILE_SIZE_PX = 256

# JMA precipitation tile legend colors -> representative intensity [mm/h].
# Provisional values: not yet cross-checked against AMeDAS
# observations on real tiles.
RAIN_INTENSITY_PALETTE_MMH: tuple[tuple[tuple[int, int, int], float], ...] = (
    ((0xF2, 0xF2, 0xFF), 0.5),
    ((0xA0, 0xD2, 0xFF), 3.0),
    ((0x21, 0x8C, 0xFF), 7.5),
    ((0x00, 0x41, 0xFF), 15.0),
    ((0xFA, 0xF5, 0x00), 25.0),
    ((0xFF, 0x99, 0x00), 40.0),
    ((0xFF, 0x28, 0x00), 65.0),
    ((0xB4, 0x00, 0x68), 90.0),
)


@dataclass(frozen=True)
class TilePixel:
    """あるズームレベルにおける、タイル座標とタイル内ピクセル座標。"""

    zoom: int
    tile_x: int
    tile_y: int
    pixel_x: int
    pixel_y: int


def lonlat_to_tile_pixel(lat: float, lon: float, zoom: int) -> TilePixel:
    """緯度経度をWebメルカトルのタイル座標・タイル内ピクセル座標に変換する。"""
    lat_rad = math.radians(lat)
    scale = 2**zoom
    x_float = (lon + 180.0) / 360.0 * scale
    y_float = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * scale

    tile_x = math.floor(x_float)
    tile_y = math.floor(y_float)
    pixel_x = math.floor((x_float - tile_x) * TILE_SIZE_PX)
    pixel_y = math.floor((y_float - tile_y) * TILE_SIZE_PX)
    return TilePixel(zoom=zoom, tile_x=tile_x, tile_y=tile_y, pixel_x=pixel_x, pixel_y=pixel_y)


def surrounding_tile_pixels(center: TilePixel, window: int) -> list[TilePixel]:
    """center を中心とする window x window (奇数) 範囲のタイル内ピクセル座標一覧を返す。

    window が偶数の場合は ValueError を送出する。範囲がタイル境界を跨ぐ場合は
    隣接タイルの座標として正しく折り返す(タイル跨ぎ対応)。
    """
    if window < 1 or window % 2 == 0:
        raise ValueError(f"window must be a positive odd number: {window}")

    half = window // 2
    scale = 2**center.zoom
    pixels: list[TilePixel] = []
    for dy in range(-half, half + 1):
        for dx in range(-half, half + 1):
            absolute_x = center.tile_x * TILE_SIZE_PX + center.pixel_x + dx
            absolute_y = center.tile_y * TILE_SIZE_PX + center.pixel_y + dy
            tile_x = (absolute_x // TILE_SIZE_PX) % scale
            tile_y = absolute_y // TILE_SIZE_PX
            pixel_x = absolute_x % TILE_SIZE_PX
            pixel_y = absolute_y % TILE_SIZE_PX
            pixels.append(
                TilePixel(zoom=center.zoom, tile_x=tile_x, tile_y=tile_y, pixel_x=pixel_x, pixel_y=pixel_y)
            )
    return pixels


def rgb_to_rain_intensity_mmh(
    rgb: tuple[int, int, int],
    palette: Sequence[tuple[tuple[int, int, int], float]] = RAIN_INTENSITY_PALETTE_MMH,
) -> Optional[float]:
    """パレット色を降水強度[mm/h]に変換する。一致する色が無ければ None (未知の色)を返す。"""
    for palette_rgb, intensity_mmh in palette:
        if rgb == palette_rgb:
            return intensity_mmh
    return None


def decode_rgba_pixel_intensity_mmh(
    rgba: tuple[int, int, int, int],
    palette: Sequence[tuple[tuple[int, int, int], float]] = RAIN_INTENSITY_PALETTE_MMH,
) -> float:
    """気象庁降水タイル(RGBA)の1ピクセルを降水強度[mm/h]に変換する。

    実データ確認済み(2026-07-11): 無降水域は完全透過(alpha=0)で返り、
    降水域はalpha=255かつ8色のパレット色のいずれかで返る。
    alpha=0、または未知の色(アンチエイリアス等)は降水なし(0.0)として扱う。
    """
    red, green, blue, alpha = rgba
    if alpha == 0:
        return 0.0
    intensity_mmh = rgb_to_rain_intensity_mmh((red, green, blue), palette)
    return intensity_mmh if intensity_mmh is not None else 0.0


def max_intensity_mmh_in_rgba_pixels(
    pixels: Sequence[tuple[int, int, int, int]],
    palette: Sequence[tuple[tuple[int, int, int], float]] = RAIN_INTENSITY_PALETTE_MMH,
) -> float:
    """気象庁降水タイル(RGBA)のピクセル列から最大降水強度[mm/h]を求める。

    GUI雨雲マップの「表示中の最大降水量」表示に使う。取得済みタイル画像から
    追加のネットワーク通信無しで計算できる。
    """
    return max((decode_rgba_pixel_intensity_mmh(p, palette) for p in pixels), default=0.0)
