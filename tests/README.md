# tests — 単体・結合テスト

ネットワークI/Oを含まない純粋ロジックを中心に、pytest で検証する。
外部API(気象庁・Open-Meteo)への実データ疎通はテスト対象に含めない
(開発時に個別確認し、結果は各データソースのdocstring・ルート README に記録)。

## 実行

```bash
python -m pytest            # 全件
python -m pytest tests/test_onset.py -q   # 個別
```

## テストファイル

| ファイル | 対象 | 検証内容 |
| --- | --- | --- |
| `test_tile.py` | [datasources/tile.py](../src/alert_weather/datasources/tile.py) | タイル座標計算・タイル跨ぎ窓・パレット復号(実データ照合値)・複数ピクセルからの最大降水強度算出(`max_intensity_mmh_in_rgba_pixels`) |
| `test_nowcast.py` | [datasources/jma_nowcast.py](../src/alert_weather/datasources/jma_nowcast.py) | 雨雲マップ用オーバーレイタイルURLテンプレート生成(basetime/validtime埋め込み・z/x/yプレースホルダ) |
| `test_onset.py` | [analysis/onset.py](../src/alert_weather/analysis/onset.py) | G1状態機械の全遷移(同時段階・即時評価・抑止例外の前提含む)。複数tickにまたがる全段階シナリオ(60→30→10→5分→降雨開始→解除)も含む |
| `test_onset_serialization.py` | analysis/onset.py | 状態の永続化往復(state_to_dict/from_dict) |
| `test_halfday_forecast.py` | [analysis/halfday_forecast.py](../src/alert_weather/analysis/halfday_forecast.py) | G2判定の閾値境界(#12の `cond_total_mm` 境界を含む)、降水が見込まれる時間帯の抽出(連続時間のマージ・断続的降雨(3区間以上)のまとめ表現・DS3(6時間区切り)へのフォールバック・降水量のみでの検出) |
| `test_scheduler.py` | [core/scheduler.py](../src/alert_weather/core/scheduler.py) | G2定時実行・追い付き実行の判定 |
| `test_quiet.py` | [core/quiet.py](../src/alert_weather/core/quiet.py) | 通知抑止(種別ごとON/OFF・強雨例外) |
| `test_config.py` | [core/config.py](../src/alert_weather/core/config.py) | 設定パース・`set_config`(ネストキー・可変長リスト・コメント保持・不正値拒否)・ホットリロード |
| `test_timeutil.py` | [core/timeutil.py](../src/alert_weather/core/timeutil.py) | UTC/JST変換・鮮度判定・時刻帯内判定 |
| `test_phrases.py` | [notify/phrases.py](../src/alert_weather/notify/phrases.py) | 文言解決・キャッシュ・プリウォーム |
| `test_winsound_player.py` | [notify/winsound_player.py](../src/alert_weather/notify/winsound_player.py) | winsound再生(**Windows限定**、他OSでは skip) |
| `test_ipc.py` | [ipc/](../src/alert_weather/ipc/) | サーバ/クライアントのコマンド往復 |
| `test_wx_app.py` | [apps/wx_app.py](../src/alert_weather/apps/wx_app.py) | `simulate_*`(疑似通知)の文言解決・`simulation_prefix`前置・無効化時のエラー・IPC `simulate`/`set_config` ディスパッチ・イベントログ記録・データ源ステータス記録(`record_source_result`の成否/成功時刻保持・スナップショット分離・IPC `status` の `source_statuses`)・IPC `stop`/`restart` のシャットダウンフラグ/再起動フラグ制御・`_relaunch_if_restart_requested`(再起動要求時のみ同一起動オプションで新規プロセスをPopen起動、`stop`時は起動しない) |
| `test_wx_cli.py` | [apps/wx_cli.py](../src/alert_weather/apps/wx_cli.py) | 対話式メニュー(引数なし実行、questionary)の選択ディスパッチ・`questionary.select`/`text`/`confirm`をフェイクの`.ask()`で差し替えて検証・「終了」を選ぶまでメニューがループすること(非破壊コマンドを複数回実行できる)・`stop`/`restart`実行後はメニューに戻らずそのまま終了すること・確認プロンプトでキャンセルした場合はメニューに戻ること・`stop`/`restart`の確認プロンプトとキャンセル(`_MenuCancelled`)・「終了」選択時に何も送信しないこと・`set-location`/`simulate countdown`の追加入力収集・`--menu stop-or-restart`の2択メニュー・`restart`サブコマンドの延長タイムアウト・`toggle`の接続失敗時自動起動・`stop`は接続失敗時に自動起動しないこと・メニュー経由の`status`が詳細表示確認プロンプトを挟むこと、確認でYesを選ぶと`_format_status_detail`の内容(通知履歴全件・データ源詳細)が出力に含まれること |
| `test_gui.py` | [gui/](../src/alert_weather/gui/) | 全画面の構築・サイドバーのナビ切替、ダッシュボードの状態反映・イベントログ描画・カウントダウン整形・データ源ステータス表示・ミニマップON/OFFでのウィジェット生成/破棄・既定ズームが雨雲マップタブと一致・ズーム変更時の読込中インジケータ、雨雲マップのフレーム適用(オーバーレイ再設定・時間ラベルのJST表示、`NowcastFrames`注入でネットワーク回避)、ウィンドウレベルの左右矢印キーによるフレーム移動(クランプ・no-op・ウィンドウ自体へのバインド確認・雨雲マップタブ以外表示中はno-op含む)、ズーム変更時の読込中インジケータ表示(`set_zoom`ラップ)、オーバーレイ404耐性の`request_image`(404時に背景維持/200時に合成、`requests`/`Image.open`をモック)、フレーム切替時の可視タイル再取得(`_requeue_visible_tiles`。全可視タイルの再登録・pending数の設定・初期描画前はFalse)、世代ガード(`_generation_still_current` / `reset_max_intensity_tracker`。世代不一致検出・古い世代の記録破棄)、タイル単位の最大降水強度記録・可視タイルのみの集計(`_record_tile_max_intensity` / `get_max_intensity_mmh_in_view`)、可視タイルの取得カバレッジと状態区別表示(`get_tile_coverage_in_view`。取得中/なし/一部未取得/取得失敗)、読込中パーセンテージ表示の進捗計算、シミュレーション発火、設定タブの読込・保存・コメント保持・入力検証(**ディスプレイ必須**、無い環境では skip) |

## 方針

- `test_config.py`/`test_gui.py`/`test_wx_app.py` は追跡対象のテンプレート
  `config/config.example.yaml` をコピーして使う(端末固有の `config.yaml` は
  gitignore され値が端末ごとに異なるため、安定した基準として example を参照する)。
  テンプレートと設定スキーマの乖離はこれらのテストで検知される。
- プラットフォーム依存テスト(`test_winsound_player.py`)は `pytest.mark.skipif` で
  非対象OSをスキップする。
- `test_gui.py` はディスプレイの有無を起動時に判定し、無ければ全件 skip する
  (`pytest.mark.skipif` をモジュールレベルで適用)。Windows上のTcl/Tk初期化は
  複数のTkインスタンスを連続生成する際に稀に一時的な `TclError` を送出することが
  判明しており(単体実行では再現しない環境依存の初期化競合)、`_display_available()`と
  `_build_main_window()`の両方に短いリトライ(最大3回、0.3秒間隔)を入れて吸収している。
- 現在の総数は182件(`python -m pytest` の出力で確認)。
