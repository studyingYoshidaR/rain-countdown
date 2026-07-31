# apps — エントリポイント

本体(`wx_app`)とCLIクライアント(`wx_cli`)。他の全サブパッケージ
([../README.md](../README.md))を統合し、常駐プロセスとして駆動する最上位レイヤ。

公開コマンド(`pyproject.toml` の `[project.scripts]`)は `wx-cli` のみ。`wx_app` は
`python -m alert_weather.apps.wx_app` として内部的に起動される(デスクトップショートカット・
自動起動設定・`wx_cli` 自身の `toggle`/`restart` 処理から呼ばれる。詳細は下記)。

## モジュール

| ファイル | 役割 |
| --- | --- |
| `wx_app.py` | 本体。`WeatherAlertApp` が G1/G2/雷監視/IPC/通知を統合し、各監視をスレッドで動かす。`build_app`(実データソース・実音声モジュールで組立)と `main`(引数解析・起動)を持つ |
| `wx_cli.py` | 唯一の公開CLIエントリ(`wx-cli`)。引数ありは `argparse` サブコマンド、引数なしは対話式メニューとして動作する。デスクトップショートカットからも呼ばれる |

## wx_app の構成

`WeatherAlertApp` が保持する主なコンポーネントとスレッド:

- **スレッド**: `rain-monitor`(G1) / `warning-watcher`(雷) / `halfday-scheduler`(G2) /
  IPCサーバ受信 / 音声再生(通知ごと)
- **共有状態**: `StatusBoard`(ロック付き)。ワーカーが更新し、GUI/IPC `status` が読む。
  未知フィールド名を弾く(typoを黙って握り潰さない)。`event_log`(直近
  `EVENT_LOG_MAX_ENTRIES`=50件の通知履歴、`EventLogEntry(timestamp, text)`)も保持し、
  GUIダッシュボードのイベントログ表示に使う
- **データ源ステータス**: `StatusSnapshot.source_statuses`(`{source_id: SourceStatus}`)。
  各監視tickが `StatusBoard.record_source_result(source_id, ok, at)` で DS1(`nowcast`)/
  DS6(`thunder`)/DS3(`forecast`)/DS4(`open_meteo`)の直近取得成否・成功時刻・試行時刻を
  記録する(`SourceStatus.ok` は None=未取得)。GUIダッシュボードの稼働ステータス表示と
  IPC `status` の `source_statuses` に使う
- **通知経路**: 各監視 → 通知イベント → `quiet_hours` 抑止判定 → `PhraseBook` で文言解決
  → `VoiceNotifier` で優先度付き再生。`_notify()` を通過した全通知(実通知・
  シミュレーション問わず)は `StatusBoard.append_event_log()` にも記録される。
  `_notify()` は全通知に対し `PhraseBook.with_repeat` で「繰り返します。」を挟んで
  本文を2度読む(チャイムは先頭1回のみ。[../notify/README.md](../notify/README.md))
- **設定変更**: `set_config(updates)` はドット区切りキーで `SET_CONFIG_ALLOWED_KEYS`
  ホワイトリスト内の項目のみ変更を許可し(ホワイトリスト外は `ConfigError`)、
  実体は `ConfigStore.set_config` に委譲する。GUI設定タブ・IPC `set_config` の両方が
  この公開メソッドを経由する。`audio.chime_{info,urgent}_path` が変わった場合は
  `_resolve_chime_paths` で再解決し `PhraseBook.set_chime_path` を呼んで再起動なしで反映する
- **雨雲マップ**: `fetch_nowcast_frames()` は DS1 の最新basetime/validtime一覧を返す
  (`nowcast_source.fetch_forecast_frames` への委譲)。GUIの雨雲マップタブが表示時に
  オンデマンドで呼ぶ([../gui/README.md](../gui/README.md))

起動時の主な処理:

0. `core.config.ensure_config_exists` が既定パスの `config.yaml` を確認し、無ければ追跡対象の
   `config/config.example.yaml` から自動生成する(`config.yaml` は端末固有設定のため
   gitignore。`wx_app`・`wx_cli` の両起動経路で呼ぶ。ルート [README.md](../../../README.md) の「設定」参照)
1. `build_app` で設定読込・音声モジュール動的ロード・`stages_min` と文言マスタの整合検証
   (欠落があれば `ConfigError` で起動失敗)
2. IPCサーバ起動(bind失敗なら既存インスタンスへ `toggle` 送信して終了)
3. 音声キャッシュのプリウォーム(バックグラウンド)
4. `--nogui` なら待機ループ、そうでなければGUI起動

終了時、IPC `restart` 経由のシャットダウンだった場合は `_relaunch_if_restart_requested`
(`WeatherAlertApp.stop()` の直後、`main()` の戻り値を返す前)が起動時と同じオプション
(`--nogui`/`--config`)を引き継いで新規プロセスを `subprocess.Popen` 起動する。
`stop` 経由の場合は何もせずそのまま終了する。

## 起動オプション(wx_app)

| オプション | 用途 |
| --- | --- |
| (なし) | GUI付きで常駐(起動時は非表示) |
| `--nogui` | GUIを生成せずコア機能のみ。tkinter/ディスプレイの無い環境向け |
| `--config PATH` | 設定ファイルのパス指定 |
| `--prewarm-only` | 音声キャッシュのプリウォームのみ実行して終了 |

## wx_cli — 唯一の公開CLIエントリ

基本エントリは**引数なし実行**。矢印キーで操作を選ぶ対話式メニューが起動する。
引数ありのサブコマンド形式は、スクリプト・デスクトップショートカットからの
自動実行向けの経路として提供している。

### 引数なし(対話式メニュー、基本形)

```text
$ wx-cli
? alert_weather CLIメニュー: 操作を選択してください (Use arrow keys)
 » status（状態を確認する）
   toggle（GUI表示を切り替える。未起動なら起動する）
   show（GUIを表示する）
   hide（GUIを非表示にする）
   test-voice（テスト音声を再生する）
   run-halfday-forecast（半日降雨リスク判定を即時実行する）
   set-location（対象地点を変更する）
   simulate（通知を疑似発火する）
   restart（本体を再起動する）
   stop（本体を停止する）
   終了
```

UIは [questionary](https://github.com/tmbo/questionary)(`>=2.0`、`raspi-core/system_services/watchdog`
の `cli.py`/`menu.py` と同一ライブラリ・同じ設計)を使い、以下を共通ヘルパーで統一する:

- `_ask_select` — 矢印キー選択。`.ask()` が `None`(Ctrl+C等)を返すと `_MenuCancelled` を送出
- `_ask_text` — テキスト入力。`validate` コールバックでその場検証(数値以外は再入力を促す)
- `_ask_confirm` — Yes/No確認。`stop`/`restart` 選択時に「本当に停止/再起動しますか？」を挟む(誤操作防止)

`set-location`/`run-halfday-forecast`/`simulate` は選択後、必要な追加入力(緯度経度・
時間数・シミュレーション対象等)を同じ方式で対話的に集める。どの段階でもCtrl+Cで
キャンセルでき、`_MenuCancelled` を捕捉して「(キャンセルしました)」を表示し正常終了する。

**「終了」を選ぶまで操作選択を繰り返す**(1回操作するとプログラムごと終了してしまう
以前の挙動を修正)。ただし `stop`/`restart` は本体プロセス自体を終了させるコマンドで
実行後にメニューを続ける意味がないため、実行し次第そのまま `wx-cli` も終了する
(確認プロンプトで「いいえ」を選んだ場合や入力をキャンセルした場合は何も送信されず、
メニューに戻る)。

`wx-cli --menu stop-or-restart` という非公開の内部フラグを渡すと、対話式メニューを
「再起動する/停止する」の2択のみに絞った表示にできる。デスクトップショートカット
「降雨アラート終了」の実体は、Windowsは `mshta` によるHTAポップアップ、Piは
`zenity` によるラジオリストダイアログで選択させ、選択結果に応じて `wx-cli stop`/`restart`
を直接呼ぶため、この `--menu` フラグ自体は現状どちらの実装からも呼ばれていない
(コンソールベースの代替UIが必要になった場合の予備経路)。

**`status` の整形表示**: IPC `status` が返す生JSONをそのまま出すのではなく、
`_format_status_summary`(対象地点・G1状態・雷注意報・降雨監視・G2直近判定・データ源の
稼働状況・直近5件の通知履歴)を日本語ラベル付きで整形して表示する。時刻はすべて
`to_jst` でJSTに変換する([../core/timeutil.py](../core/timeutil.py))。メニュー経由
(引数なし実行)では表示後に「詳細を表示しますか？」と確認し、Yesなら
`_format_status_detail`(通知履歴の全件・データ源の全時刻・G1状態機械の内部値・G2判定の
理由文)を追加表示する。`wx-cli status`(argparseサブコマンド)は非対話実行のため
確認プロンプトを出さず、主要項目のみ表示する。

### 引数あり(argparseサブコマンド、自動化・ショートカット向け)

`status` / `show` / `hide` / `toggle` / `stop` / `restart` / `set-location LAT LON` /
`run-halfday-forecast [--hours N]` / `test-voice` /
`simulate {countdown STAGE|rain-started|onset-cancelled|thunder --active/--cleared|halfday LEVEL [--hours N]}`。

`toggle` のみ、接続失敗時に本体を新規起動する(ショートカットの起動兼用)。
`restart` は本体側の完全なteardownを待つため、`run_halfday_forecast`/`simulate` と同じ
延長タイムアウト(180秒)を使う。
`simulate` は実データ取得を経由せず各通知を疑似発火する開発・動作確認用コマンドで、
`config.yaml` の `simulation.enabled: false` で無効化できる([../ipc/README.md](../ipc/README.md) 参照)。
コマンドとIPCの対応は [../ipc/README.md](../ipc/README.md) を参照。

IPCコマンド `set_config`(`SET_CONFIG_ALLOWED_KEYS` ホワイトリスト内の項目を更新)は
GUI設定タブ([../gui/README.md](../gui/README.md))が直接呼ぶために実装したもので、
`wx_cli` の専用サブコマンドは現状未提供(必要な場合は `IpcRequest(command="set_config",
params={"updates": {...}})` を直接送ることになる)。

## 実行例

ルート README「実行」節を参照。公開エントリポイントは `pyproject.toml` の
`[project.scripts]`(`wx-cli` のみ)。`wx_app` は
`python -m alert_weather.apps.wx_app` としてモジュール実行する。
