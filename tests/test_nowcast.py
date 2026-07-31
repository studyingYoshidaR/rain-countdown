from alert_weather.datasources.jma_nowcast import build_overlay_tile_url_template


def test_overlay_tile_url_template_embeds_times_and_keeps_zxy_placeholders():
    template = build_overlay_tile_url_template("20260712010500", "20260712011000")
    # basetime/validtime are baked in; z/x/y stay as placeholders for tkintermapview.
    assert "20260712010500" in template
    assert "20260712011000" in template
    assert template.endswith("/surf/hrpns/{z}/{x}/{y}.png")


def test_overlay_tile_url_template_is_a_valid_https_url():
    template = build_overlay_tile_url_template("20260712010500", "20260712011000")
    assert template.startswith("https://www.jma.go.jp/bosai/jmatile/data/nowc/")
