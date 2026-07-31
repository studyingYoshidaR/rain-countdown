from alert_weather.datasources.tile import (
    RAIN_INTENSITY_PALETTE_MMH,
    TilePixel,
    decode_rgba_pixel_intensity_mmh,
    lonlat_to_tile_pixel,
    max_intensity_mmh_in_rgba_pixels,
    rgb_to_rain_intensity_mmh,
    surrounding_tile_pixels,
)


def test_lonlat_to_tile_pixel_matches_known_value():
    # Verified against real computation and live tiles on 2026-07-11 (near Tokyo Station)
    result = lonlat_to_tile_pixel(35.6812, 139.7671, zoom=10)
    assert result == TilePixel(zoom=10, tile_x=909, tile_y=403, pixel_x=143, pixel_y=58)


def test_surrounding_tile_pixels_returns_window_squared_count():
    center = TilePixel(zoom=10, tile_x=909, tile_y=403, pixel_x=143, pixel_y=100)
    pixels = surrounding_tile_pixels(center, window=3)
    assert len(pixels) == 9


def test_surrounding_tile_pixels_rejects_even_window():
    center = TilePixel(zoom=10, tile_x=0, tile_y=0, pixel_x=0, pixel_y=0)
    try:
        surrounding_tile_pixels(center, window=2)
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_surrounding_tile_pixels_crosses_tile_boundary():
    # A window around pixel_y=0 must wrap into the adjacent tile above (tile_y-1)
    center = TilePixel(zoom=10, tile_x=5, tile_y=5, pixel_x=0, pixel_y=0)
    pixels = surrounding_tile_pixels(center, window=3)
    tile_coords = {(p.tile_x, p.tile_y) for p in pixels}
    assert (5, 4) in tile_coords  # tile above
    assert (4, 5) in tile_coords  # tile to the left


def test_rgb_to_rain_intensity_mmh_matches_all_verified_palette_colors():
    # All 8 palette colors confirmed on real tiles (zoom=6, various JP areas) on 2026-07-11
    for rgb, expected_mmh in RAIN_INTENSITY_PALETTE_MMH:
        assert rgb_to_rain_intensity_mmh(rgb) == expected_mmh


def test_rgb_to_rain_intensity_mmh_returns_none_for_unknown_color():
    assert rgb_to_rain_intensity_mmh((1, 2, 3)) is None


def test_decode_rgba_pixel_intensity_mmh_transparent_is_no_rain():
    assert decode_rgba_pixel_intensity_mmh((0, 0, 0, 0)) == 0.0


def test_decode_rgba_pixel_intensity_mmh_opaque_known_color():
    assert decode_rgba_pixel_intensity_mmh((160, 210, 255, 255)) == 3.0


def test_max_intensity_mmh_in_rgba_pixels_picks_the_strongest_pixel():
    pixels = [
        (0xF2, 0xF2, 0xFF, 255),  # 0.5 mm/h
        (0x00, 0x41, 0xFF, 255),  # 15.0 mm/h
        (0, 0, 0, 0),  # transparent, no rain
        (0xA0, 0xD2, 0xFF, 255),  # 3.0 mm/h
    ]
    assert max_intensity_mmh_in_rgba_pixels(pixels) == 15.0


def test_max_intensity_mmh_in_rgba_pixels_all_transparent_is_zero():
    pixels = [(0, 0, 0, 0), (0, 0, 0, 0)]
    assert max_intensity_mmh_in_rgba_pixels(pixels) == 0.0


def test_max_intensity_mmh_in_rgba_pixels_empty_is_zero():
    assert max_intensity_mmh_in_rgba_pixels([]) == 0.0
