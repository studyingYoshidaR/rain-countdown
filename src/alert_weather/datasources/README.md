# datasources — 気象データソース

外部の気象データを取得し、共通の型へ正規化するレイヤ。取得失敗・鮮度異常は
すべて `SourceUnavailableError` に正規化して送出する(呼び出し側の分岐を単純化するため)。

## モジュール

| ファイル | データソース | 役割 |
| --- | --- | --- |
| `base.py` | — | 共通型 `RainPoint`(降水強度時系列の1点)・`RainForecastSource`(抽象)・例外 `SourceUnavailableError` |
| `tile.py` | — | Webメルカトルのタイル座標計算、3×3ピクセル窓(タイル跨ぎ対応)、RGBA→降水強度[mm/h]のパレット復号(1ピクセル/複数ピクセルの最大値)。**ネットワークI/Oを含まない純粋関数**。`max_intensity_mmh_in_rgba_pixels` はGUI雨雲マップの「表示中の最大降水量」表示に使う([../gui/README.md](../gui/README.md)) |
| `jma_nowcast.py` | DS1 | 気象庁 高解像度降水ナウキャスト。予測(N2, 5分刻み60分先)と実況(N1)の降水強度をタイルPNGから復号。加えて雨雲マップ用に最新basetime/validtime一覧の取得(`fetch_forecast_frames`)とオーバーレイタイルURLテンプレート生成(`build_overlay_tile_url_template`)を提供する |
| `jma_warning.py` | DS6 | 気象庁 警報・注意報JSON(r8)。対象市町村の雷注意報(コード`14`)発表状況を判定。エンドポイントは `/bosai/warning/data/r8/{office}.json`(旧 `/warning/{office}.json` は2026-05-28で更新停止) |
| `jma_forecast.py` | DS3 | 気象庁 府県天気予報JSON。一次細分区域の6時間区切り降水確率を取得 |
| `open_meteo.py` | DS4 | Open-Meteo。毎時の降水量・降水確率・天気コードを取得(G2のクロスチェック/フォールバック) |

## 取得の流れ(ナウキャスト DS1)

```mermaid
flowchart LR
    A["targetTimes.json"] --> B["最新basetime + validtime列"]
    B --> C["鮮度チェック<br/>(15分超で SourceUnavailableError)"]
    C --> D["lonlat_to_tile_pixel<br/>+ 3×3窓 (tile.py)"]
    D --> E["タイルPNG取得<br/>(窓が跨ぐタイルのみ)"]
    E --> F["decode_rgba_pixel_intensity_mmh<br/>→ 窓内最大値"]
    F --> G["RainPoint 列"]
```

## 実データで確認済みの仕様(2026-07-11)

各モジュールのdocstring冒頭に、実データ確認で判明した仕様(設計時想定からの
変更点を含む)を記載している。要点:

- **ナウキャスト**: 無降水域は404ではなく完全透過(alpha=0)のRGBAで返る。パレット8色は
  `tile.RAIN_INTENSITY_PALETTE_MMH` と実測で一致。
- **Open-Meteo**: `/v1/jma`・`models=jma_seamless` は降水確率が常にnull。確率が必要なため
  既定の `/v1/forecast`(モデルブレンド)を採用。
- **府県予報**: 東京地方(千代田区)のエリアコードは `130010`。
- **警報・注意報(r8)**: 雷注意報コードは `14`(2026-07-24 千代田区の発表中実データで照合済み)。
  旧エンドポイント `/bosai/warning/data/warning/{office}.json` は2026-05-28を最後にLast-Modifiedが
  凍結したため、現行の `/bosai/warning/data/r8/{office}.json` へ移行。新フォーマットは
  **バルティンの配列**で、市町村は `warning.class20Items[].areaCode`、種別は `kinds[].code`/`status`。
  雷は雷・突風等の別バルティンに入るため**配列全体を走査**し、同一コードは `reportDatetime` が
  最新の報告を採用する(古い「継続」より新しい「解除」を優先)。`status` が「発表」「継続」で発表中と判定。
  **鮮度チェック**: ドキュメント全体(全バルティン)中の最新 `reportDatetime` が30日超古い場合は
  `SourceUnavailableError`(エンドポイントの静かな更新停止を早期検知するため。今回の障害の
  再発防止策。閾値30日は未検証の初期値で実運用での調整を要する)。

これらは [tile.py](tile.py) のパレット値検証を含め、ルート README「実装時の検証事項」にも記載。

## 未実装

- **DS2(降水短時間予報 rasrf)**: タイルURL構造が未検証のため未実装(設計書 §12-1)。
- **DS5(Yr.no / MET Norway)**: DS4障害時の第2フォールバック。未実装(設計書 §4.5)。
