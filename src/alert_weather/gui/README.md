# gui — サイドバー型ダッシュボード・マップ・設定GUI

CustomTkinter による左サイドバーナビゲーション構成のGUI。GUIは任意機能であり、
`--nogui` 起動時や tkinter/CustomTkinter が使えない環境([../apps/README.md](../apps/README.md) 参照)では
生成されず、コア機能(監視・判定・通知・IPC)はそのまま動作する。

左サイドバーで「ダッシュボード」「雨雲マップ」「シミュレーション」「設定」の4画面を切り替える。

## モジュール

| ファイル | 役割 |
| --- | --- |
| `main_window.py` | `MainWindow`(サイドバー+コンテンツ領域)と `run_gui`(起動・メインループ)。ナビ切替・ポーリング・ウィンドウのライフサイクルのみを担う |
| `dashboard_tab.py` | `DashboardTab`。3カラム集約表示(G1大カウントダウン・G2リスク色分け・雷・雨雲ミニマップ(ON/OFF)・データ源ステータス・イベントログ) |
| `map_tab.py` | `MapTab`。tkintermapview による雨雲マップ(気象庁ナウキャストのオーバーレイ + 時間スライダー) |
| `simulation_tab.py` | `SimulationTab`。実データ非経由の疑似通知発火(FR-5.9) |
| `settings_tab.py` | `SettingsTab`。地点・quiet_hours・G2定時実行時刻の編集(FR-4.3) |
| `app.py` | 後方互換のための薄いラッパー(`main_window` を re-export)。既存の `from alert_weather.gui.app import run_gui` を壊さないため |

タブ実装を分離しているのは、1ファイルの肥大化を避けるため([../README.md](../README.md) のコードスタイル方針)。
各タブは `WeatherAlertApp` インスタンスを直接受け取り、そのpublicメソッド(`simulate_*` / `set_config` /
`run_halfday_forecast_now` / `fetch_nowcast_frames` 等)を直接呼ぶ。GUIは `wx_app` と同一プロセス内で
動くため、IPC(127.0.0.1:58210)を経由しない(IPCは別プロセスの CLI・ショートカット向け)。

## 設計上の制約

- **tkinter/CustomTkinter操作はメインスレッド限定**。ワーカースレッド(RainMonitor等)からの状態は
  `StatusBoard`(ロック付き、[../apps/README.md](../apps/README.md))経由で共有され、
  GUIは一定周期(既定1秒、`MainWindow._poll`)でポーリングして描画するのみ。状態を直接書き換えない。
- ウィンドウの×ボタンは `withdraw()`(非表示化)のみで、プロセスは終了しない(FR-5.1)。
  表示復帰は IPC の `show`/`toggle`(CLI・ショートカット)から。
- 起動時は既定で非表示(`gui.show_on_start: false`)。通知は音声で届くため常時表示は不要。
- `simulate_*` / `set_config` 呼び出しはバックグラウンドスレッドから行い、エラーダイアログ表示は
  `widget.after(0, ...)` でメインスレッドへ戻してから行う(tkinterはスレッドセーフでないため)。
- **既定ウィンドウサイズ**: `MainWindow.__init__` で `900x550`(2026-07-13、ユーザー要望で
  600→550 に変更)。ダッシュボードの雨雲ミニマップは中央カラムの残り縦スペースをそのまま
  高さに使うため、ウィンドウの縦横比がミニマップの見た目の縦横比に直結する。高さ600(旧値)
  ではミニマップが縦に間延びして見えた(実測でミニマップ領域 幅423×高さ584、論理座標換算
  で幅211×高さ292)。550ではほぼ正方形(実測423×412)になる一方、右カラムのイベントログ
  ボックス(要求高さ360)がクリップされない最小値でもある(実測で確認: 520では372に対し
  312しか確保されずクリップ、550で372確保されクリップ解消)。左右カラムの他ウィジェット
  (G1大カウントダウン・稼働ステータス等)は固定サイズのため、この変更で圧迫されない。

## ダッシュボードタブ

参考イメージに合わせた3カラム集約レイアウト。

### 左カラム — G1 降雨ナウキャスト

- 現在の状態(待機中/COUNTDOWN/降雨中)と、降雨開始までの残り時間を大きな数字
  (`MM:SS`、1時間以上は `HH:MM:SS`)で表示。
- プログレスバー(降雨開始予測までの残り時間を60分基準で表示)。

### 中央カラム

- **G2 半日降雨リスク**: 直近判定のリスクレベル(低=緑/条件付き=黄/高=赤)と理由文。
- **雷注意報**: 発表中(赤)/なし(緑)/不明(灰)の色分け表示。
- **雨雲ミニマップ**: 対象地点周辺の雨雲を埋め込み表示する。**既定OFF**(ラズパイ負荷軽減)。
  「表示」スイッチをONにしたときのみ tkintermapview ウィジェットを生成してオーバーレイを
  取得し、OFFに戻すとウィジェットを破棄してタイル取得・描画ループを止める。オーバーレイ
  合成・タイル再取得(`_requeue_visible_tiles`)・読込中インジケータ・状態表示の区別は雨雲
  マップタブと共通の仕組みを使う(後述)。既定ズームは雨雲マップタブと同じ **10**
  (2026-07-13、9だった当初は対象地点周辺のオーバーレイがほぼ全404で、実際の降水有無に
  関わらず「最大降水: なし」に見えていた)。取得時刻(`取得時刻: HH:MM`、**JST**)と、
  表示中タイルの最大降水強度(`最大降水: N.N mm/h`)をヘッダー下に表示する。取得中はマップ
  下端に読み込みバー(進捗率%を併記)を重ね表示する(地図中央を隠さないよう `place()` で
  オーバーレイし、`grid()` の同一セルには置かない)。ミニマップの表示領域は中央カラムの
  残り縦スペース(可変)を使うため、`MainWindow` の既定ウィンドウサイズがそのまま正方形/
  縦長/横長の見え方を左右する(下記「既定ウィンドウサイズ」参照)。

### 右カラム — 稼働ステータス・イベントログ

- **稼働ステータス**: 降雨監視(G1)の稼働(`rain_monitor_ok`)と、各データソース
  (DS1 ナウキャスト/DS6 雷注意報/DS3 府県予報/DS4 Open-Meteo)の直近取得結果
  (正常+時刻/失敗(直近成功時刻)/未取得)を色分け表示する。データソース別の状態は
  `StatusBoard.record_source_result()` が各監視tickで記録する(`StatusSnapshot.source_statuses`、
  [../apps/README.md](../apps/README.md))。IPC `status` の結果にも `source_statuses` として含む。
- **イベントログ**: `WeatherAlertApp._notify()` が送出した全通知(実通知・シミュレーション
  問わず)を新しい順に表示。`StatusBoard.append_event_log()` が直近50件を保持する
  (`EVENT_LOG_MAX_ENTRIES`、[../apps/README.md](../apps/README.md))。
- 「今すぐ判定」「音声テスト」ボタン(既存機能を維持)。

## 雨雲マップタブ

tkintermapview による背景地図(OpenStreetMap)に、気象庁 高解像度降水ナウキャスト
(DS1)の降水オーバーレイを重ねて表示する。時間スライダーで実況〜60分先(5分刻み12フレーム)を
切り替えられる(**左右矢印キーでも1フレームずつ移動可能**)。対象地点にマーカーを表示する。

- **オンデマンド取得**: タブを初めて開いたとき(`on_shown`)にのみ `WeatherAlertApp.fetch_nowcast_frames()`
  をバックグラウンドスレッドで呼び、最新 basetime と validtime 一覧を取得する。G1監視(RainMonitor)の
  ポーリング周期とは独立(常に最新に近い basetime を使える)。タイル画像自体は tkintermapview が
  表示時に気象庁へ直接リクエストする。
- **時刻表示は JST**: `basetime`/`validtime` は気象庁配信データの仕様どおり UTC 文字列
  (`YYYYMMDDhhmmss`)。表示直前に `core/timeutil.py` の `parse_jma_timestamp` + `to_jst` で
  変換する(修正前は文字列を直接スライスしており UTC のまま表示していた不具合があった)。
  ヘッダーの基準時刻(`基準時刻 HH:MM`)、時間スライダー下のラベル(`+N分` の下段に
  `(HH:MM)` で実時刻を併記)、ダッシュボードのミニマップの取得時刻表示のいずれも同様。
- **キーボード操作**: 左右矢印キーでスライダーを1フレームずつ移動できる(先頭/末尾でクランプ)。
  上下矢印キーでズームイン/アウトもできる。バインドは `MainWindow.__init__` で
  ウィンドウ全体(`self.bind("<Left>"/"<Right>"/"<Up>"/"<Down>", ...)`)に対して行い、
  `MainWindow._on_left_key`/`_on_right_key`/`_on_up_key`/`_on_down_key` が
  `self._active_nav == "雨雲マップ"` の時だけ `MapTab.step_frame`/`zoom_in`/`zoom_out` を呼ぶ
  (2026-07-13)。タブのフレームや tkintermapview の内部 `canvas` に個別バインドしていた版
  では、地図をクリック/ドラッグした瞬間にキーボードフォーカスが canvas へ移り(実測で確認)、
  以降矢印キーが一切効かなくなる不具合があった(実機で「マップタブ左右キー操作に対応して
  いない」と報告)。ウィンドウ全体にバインドすることで、フォーカスがどこにあっても雨雲
  マップタブ表示中なら操作できる。
- **フレーム切替時の再取得(雨雲が更新されない/表示されない不具合の対策)**: tkintermapview の
  `overlay_tile_server` は URLテンプレートに `{z}/{x}/{y}` しか差し込めず、気象庁タイルに必要な
  basetime/validtime を動的に持てない。そこで validtime を変えるたびにテンプレート文字列全体を
  組み立て直して `set_overlay_tile_server()` で再設定する。加えて、tkintermapview の内部タイル
  キャッシュ(`tile_image_cache`)が座標のみをキーにするため、フレーム切替時に `tile_image_cache.clear()`
  する。ただし**キャッシュをクリアしても再取得は自動では起きない**: tkintermapview がタイルを
  再取得キューに積むのは `draw_zoom()`(ズーム変更時)と行/列挿入時のみで、キャンバス上の各
  `CanvasTile` は既に画像を保持しているため `draw_move()` だけでは同一ズームでのフレーム切替や
  初期表示でオーバーレイが更新されない(降水があっても雨雲が出ない)。そこで `_requeue_visible_tiles()`
  で可視タイルの座標を現在ズームで `image_load_queue_tasks` に直接積み直し、バックグラウンドローダに
  再取得させる(再描画は tkintermapview 内部の周期 `update_canvas_tile_images()` ループが行う)。
  地図の初期描画前(`canvas_tile_array` 未構築)は積めないので `after` で短く再試行する。
  **内部実装依存**のため、ライブラリ更新時はこの挙動の維持を要確認。URLテンプレート生成は
  [../datasources/jma_nowcast.py](../datasources/jma_nowcast.py) の `build_overlay_tile_url_template`。
- **世代ガード(ズーム/フレーム切替を繰り返すと雨雲が交互に表示/非表示になる不具合の対策)**:
  tkintermapview は `pre_cache`(周辺タイルの継続的な先読み用の内部スレッド)を持ち、これは
  取得中のズームを都度 `round(self.zoom)` で参照する。そのため、フレーム切替で
  `tile_image_cache.clear()` した直後でも、clear() 前に開始された **古い validtime のリクエストが
  後から完了してキャッシュへ書き戻る** レースが起きる(実測で確認: フレーム切替3秒後に前フレーム
  のタイルが2件キャッシュに復活)。これに加えてズーム変更(`set_zoom`)がマウスホイールの小数刻み
  ズームで `round(zoom)` を跨がない限り再取得自体が起きないことも重なり、体感上「縮尺を一段階
  変えるたびに雨雲が出たり消えたりする」不具合になっていた。対策として、`request_image` 呼び出し
  開始時点の `overlay_tile_server`(=世代)を記録し、取得完了時に現在の `overlay_tile_server` と
  再比較する(`_generation_still_current`)。不一致(取得中にフレーム/オーバーレイが変わった)なら
  `tile_image_cache` にも最大降水強度トラッカーにも書き込まない。
- **オーバーレイ404耐性(縮尺変更でマップが消える不具合の対策)**: 気象庁ナウキャストのオーバーレイ
  タイルは降水域が無い座標/ズームでは 404 を返す(実測: 対象地点周辺で zoom9・zoom12 は全 404、
  zoom10 は一部、zoom11 は約半数が 404)。tkintermapview 標準の `request_image` はオーバーレイ取得が
  404(`PIL.UnidentifiedImageError`)になると**背景タイルごと**空タイル(灰色)にするため、縮尺を変えて
  404タイルが視野に入ると地図全体が読み込まれなくなる。これを避けるため、`request_image` を「オーバー
  レイが取得できない座標では背景タイルのみ描画する」版へ差し替える(`_install_overlay_tolerant_request_image`
  によるクラスメソッドのモンキーパッチ、プロセス内で1度だけ適用)。ライブラリ本体は編集できない外部
  依存のためパッチ方式を採る。**内部実装依存**のため、ライブラリ更新時は挙動の維持を要確認。
- **User-Agent の制約**: tkintermapview のタイル取得は User-Agent が固定("TkinterMapView")で
  変更できない。気象庁ナウキャストはブラウザ相当のアクセスで取得でき、表示は数リクエストの
  オンデマンドのため負荷は限定的(NFR-3)。取得失敗時は「取得失敗」を表示する。
- **同時取得数の制限**: tkintermapview はマップウィジェット1つにつき25個のワーカースレッドを
  常時起動し、各タイルに背景+オーバーレイの2リクエストを送る。初期表示だけで最大50並列の
  HTTPリクエストが同一タイルホスト(OSM/JMA)へ飛ぶため、`request_image` 内に
  `threading.Semaphore(_TILE_FETCH_CONCURRENCY)` を導入し、同時実行数を絞っている。
  値は42タイル(1画面分)×2リクエストの実測に基づく: 並列数4/8/16/25 でそれぞれ 17.7秒/
  14.6秒/12.5秒/12.5秒(2026-07-13)で、16以上に上げても短縮効果がほぼ無い(タイルホスト側の
  レイテンシが支配的)一方、絞りすぎると「同時取得数を絞ることで表示を速くする」はずが
  逆に `not_loaded_tile_image`(白紙)が表示され続ける期間を長引かせ、「縮尺を変えるたびに
  雨雲が消える」ように見える一因になっていた(初期実装の cap=4 で発生、実測で確認)。
  そのため現在は 16(標準の25並列に近い値)に設定している。
- **読み込み中インジケータ(ズーム操作にも対応)**: フレーム適用(`_apply_frame`)のたびに
  可視タイル数を `map_widget._am_tiles_pending` / `_am_tiles_total` に記録し、`request_image`
  完了ごとに pending を1減らす。マップ下端に重ね表示する進捗バー(`mode="determinate"`、
  `place()`、`grid()` の同一セルには置かず地図中央を隠さない)と、進捗率(整数%表示)の
  ラベルを、`_am_tiles_pending` が0になるまで表示し続ける(200ms間隔でポーリング)。
  **`_apply_frame` 経由(フレーム切替)だけでなく、マウスホイール/+-ボタンによるズーム変更
  でも表示する**(2026-07-13)。`TkinterMapView.set_zoom` をインスタンス単位でラップし
  (`_wrap_map_widget_set_zoom`)、呼び出し直後に `image_load_queue_tasks` の件数を読んで
  読込中インジケータを起動する(`draw_zoom()` が同期的にこのキューへタスクを積むため、
  `set_zoom` が返った時点の件数がそのズームで新たに取得すべきタイル数と一致する)。修正前は
  ズーム操作時に何の表示も無いまま10秒以上白紙状態が続き、バグに見えていた。
- **表示中の最大降水量・状態の区別**: `request_image` がオーバーレイタイルを取得するたびに、
  そのタイル画像の全ピクセルを [../datasources/tile.py](../datasources/tile.py) の
  `max_intensity_mmh_in_rgba_pixels` でパレット復号し、タイル単位の最大値を
  `map_widget._am_tile_max_intensity` に記録する(追加のネットワーク通信は発生しない)。
  フレーム適用のたびに `reset_max_intensity_tracker()` でトラッカーを新しい世代用にリセットし、
  前フレームの記録が混入しないようにする(世代ガードと同じ仕組み、上記参照)。読み込み中は
  ヘッダーに `最大降水: 取得中...` を表示し、完了後は次のいずれかを表示する(2026-07-13、
  「雨雲がないのかロード失敗しているのか不明」というユーザー指摘への対応):
  - `最大降水: なし` — 可視タイル全件の取得を試行でき(404含む)、降水量が全て0
  - `最大降水: N.N mm/h` — 可視タイル全件を取得でき、最大値がN.N
  - `最大降水: N.N mm/h(一部未取得)` — 一部タイルが接続エラー等で取得できなかった
  - `最大降水: 取得失敗` — 可視タイルが1件も取得できなかった
  可視タイルのうち取得を試行できた件数は `get_tile_coverage_in_view()` が返す(接続エラー時は
  `request_image` が `_record_tile_max_intensity` を呼ばないため、トラッカーに記録が無い
  可視タイル=取得失敗、と判定できる)。

## シミュレーションタブ

`WeatherAlertApp.simulate_*` を直接呼ぶボタン群。CLIの `wx-cli simulate` と同じ機能を
GUIから操作できる。詳細は [../ipc/README.md](../ipc/README.md) の `simulate` ターゲット一覧、
および [../notify/README.md](../notify/README.md) の `simulation_prefix` 前置の説明を参照。

`simulation.enabled: false` の場合、発火時に `SimulationDisabledError` が送出され、
エラーダイアログで通知される(実際の通知は行われない)。

## 設定タブ

`WeatherAlertApp.set_config()`(`SET_CONFIG_ALLOWED_KEYS` ホワイトリスト、
[../apps/README.md](../apps/README.md))経由で以下を編集できる。

| 項目 | 対応する config.yaml キー |
| --- | --- |
| 対象地点(緯度・経度) | `location.lat` / `location.lon` |
| 通知抑止時間帯の有効/無効・開始/終了時刻 | `quiet_hours.enabled` / `quiet_hours.window_jst` |
| 通知種別ごとの抑止ON/OFF(7種) | `quiet_hours.suppress.*` |
| G2定時実行時刻(カンマ区切り、要素数可変) | `halfday_forecast.run_times_jst` |
| チャイム音声(情報系/緊急系、ファイル選択) | `audio.chime_info_path` / `audio.chime_urgent_path` |

「保存して反映」ボタンで `core/config.py` の `ConfigStore.set_config()` を呼び、
ruamel.yaml の round-trip ロード/ダンプで **コメント・キー順を保持したまま** `config.yaml` へ
永続化する([../core/README.md](../core/README.md))。保存後は即座に `ConfigStore.current` が
更新され、次のポーリングから各監視ループへ反映される(ファイル再読込を待たない)。

強雨例外(`quiet_hours.strong_rain_override_*`)・音声デバイス等、上記以外の設定項目は
今回のスコープ外であり、直接 `config.yaml` を編集する必要がある。

### チャイム音声

「チャイム音声」セクションで、情報系(`chime_info`)・緊急系(`chime_urgent`)の
チャイムWAVを「選択…」ボタン(ファイル選択ダイアログ)で個別に差し替えられる。

- **WAVのみ**: ダイアログのフィルタと保存前の `wave.open` 検証でWAV以外を拒否する
  (winsound フォールバックはWAVしか再生できないため。[../notify/README.md](../notify/README.md))。
- **「既定に戻す」**: 空欄(`""`)を保存し、バンドル同梱の `assets/voice/chime_{info,urgent}.wav` に戻す。
- **保存パス形式**: YAML二重引用符内でのバックスラッシュ escape を避けるため、選択パスは
  POSIX形式(`Path.as_posix()`)で永続化する。
- **即時反映**: 保存すると `WeatherAlertApp.set_config` が `PhraseBook.set_chime_path` を呼び、
  再起動なしで次の通知から新しいチャイムが使われる。

## 表示状態の遷移

```mermaid
stateDiagram-v2
    [*] --> hidden: 起動(show_on_start=false)
    hidden --> visible: IPC show/toggle
    visible --> hidden: ×ボタン(withdraw) / IPC hide/toggle
    visible --> [*]: IPC stop
    hidden --> [*]: IPC stop
```

## テスト

- [tests/test_gui.py](../../../tests/test_gui.py) — 全タブの構築、サイドバーのナビ切替、
  ダッシュボードの描画反映(カウントダウン整形・データ源ステータス表示・ミニマップON/OFFでの
  ウィジェット生成/破棄・既定ズームが雨雲マップタブと一致・ズーム変更時の読込中インジケータ)、
  雨雲マップのフレーム適用(オーバーレイ再設定・時間ラベルのJST表示)、ウィンドウレベルの
  左右矢印キーによるフレーム移動(先頭/末尾のクランプ・フレーム未読込時のno-op・ウィンドウ
  自体への`<Left>`/`<Right>`バインドの存在確認・雨雲マップタブ以外が表示中はno-op)、
  ズーム変更時の読込中インジケータ表示(`set_zoom` ラップ)、可視タイル
  再取得(`_requeue_visible_tiles`。座標の再登録・pending数の設定・初期描画前はFalse)、
  世代ガード(`_generation_still_current`。世代不一致の検出・`reset_max_intensity_tracker`による
  リセット・古い世代の記録破棄)、タイル単位の最大降水強度記録・可視タイルのみの集計
  (`_record_tile_max_intensity` / `get_max_intensity_mmh_in_view`)、可視タイルの取得カバレッジ
  (`get_tile_coverage_in_view`)と状態ラベルの区別(取得中/なし/一部未取得/取得失敗/正常値)、
  読込中パーセンテージ表示の進捗計算と完了時の非表示化、オーバーレイ404耐性の `request_image`、
  シミュレーション発火、設定タブの読込・保存・コメント保持・入力検証。
- [tests/test_tile.py](../../../tests/test_tile.py) — `max_intensity_mmh_in_rgba_pixels`
  (最強ピクセルの選択・全透過は0・空リストは0)。
  ディスプレイの無い環境では `pytest.mark.skipif` で自動スキップする。Windows上の
  Tcl/Tk初期化が複数ウィンドウの連続生成時に稀に一時的な `TclError` を送出するため、
  ウィンドウ構築処理には短いリトライを入れている([tests/README.md](../../../tests/README.md))。
- 雨雲マップのフレーム取得テストは `NowcastFrames` を直接注入してネットワークを避ける
  (URLテンプレート生成の純粋関数は [tests/test_nowcast.py](../../../tests/test_nowcast.py) で検証)。

## 既知の制限・将来拡張

- 雨雲マップのタイル取得 User-Agent は tkintermapview 固定("TkinterMapView")で変更できない。
- 雨雲マップの `request_image` 差し替え・タイル再取得・世代ガード・ズーム時読込中表示は
  tkintermapview の内部実装に依存する(`request_image` / `set_zoom` / `tile_image_cache` /
  `image_load_queue_tasks` / `canvas_tile_array` / `CanvasTile.tile_name_position` /
  `overlay_tile_server` / `pre_cache` スレッドの動作 / `canvas`)。ライブラリ更新時は挙動維持の
  確認が必要。
- タイル取得の同時実行数(`_TILE_FETCH_CONCURRENCY=16`)は対象地点周辺での実測に基づく経験的な値。
  タイルホスト側のレート制限次第で最適値は変わりうる。並列数を上げても頭打ちになる実測値
  (上記参照)から、これ以上上げても大きな改善は見込めない。
- ズーム変更時の読込中インジケータは `TkinterMapView.set_zoom` をインスタンス単位でモンキー
  パッチする(ライブラリのクラスメソッド自体は変更しない)。将来 tkintermapview がズーム完了を
  通知するコールバック/イベントを提供すれば、この方式は不要になる。
- 表示中の最大降水量はマップウィジェット単位(雨雲マップタブ・ダッシュボードのミニマップそれぞれ)
  の可視タイルのみを対象とし、視野外の降水は反映されない。
- 強雨例外・音声デバイス等、設定タブでカバーしていない `config.yaml` 項目の編集はできない。
