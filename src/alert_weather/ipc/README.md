# ipc — プロセス間通信

実行中の本体インスタンスを、CLI・デスクトップショートカット・GUIから操作するための
IPC。トランスポートは TCP `127.0.0.1:58210`(外部公開しない)、形式は JSON Lines
(1行1リクエスト → 1行1レスポンス)。alert_jma の 58200 と衝突しないよう分離している。

## モジュール

| ファイル | 役割 |
| --- | --- |
| `protocol.py` | `IpcRequest` / `IpcResponse` の定義と JSON Lines シリアライズ |
| `server.py` | `IpcServer`。ポートを bind して受信し、`handle_request` コールバックへ委譲する。**bind失敗でシングルインスタンスを検知** |
| `client.py` | `send_command`。実行中インスタンスへ1コマンド送信して応答を返す。接続失敗は `IpcConnectionError` |

## コマンド一覧

`apps/wx_app.py` の `handle_ipc_request` が処理する。

| コマンド | パラメータ | 動作 |
| --- | --- | --- |
| `status` | — | 監視状態の要約(カウントダウン・雷注意報・直近G2判定・鮮度・地点) |
| `show` / `hide` / `toggle` | — | GUI表示の制御 |
| `stop` | — | グレースフルシャットダウン |
| `restart` | — | グレースフルシャットダウン後、同じ起動オプション(`--nogui`/`--config`)で新規プロセスを起動する |
| `set_location` | `lat`, `lon` | 対象地点の変更(検証→永続化→即時反映)。内部的には `set_config` の薄いラッパー |
| `set_config` | `updates`(ドット区切りキー→値のオブジェクト) | 設定項目の変更(`SET_CONFIG_ALLOWED_KEYS` ホワイトリスト内のみ許可)。GUI設定タブが使用([../gui/README.md](../gui/README.md)) |
| `run_halfday_forecast` | `hours`(任意) | G2即時判定。同期実行で合成待ちが長いためクライアント側は延長タイムアウト |
| `test_voice` | — | テスト音声の再生 |
| `simulate` | `target`, target別パラメータ | 実データ取得を経由せず各通知を疑似発火(下表)。`simulation.enabled: false` なら拒否 |

### `simulate` の target

| target | パラメータ | 動作 |
| --- | --- | --- |
| `countdown` | `stage_minutes` | G1カウントダウン段階通知 |
| `rain_started` | — | G1降雨開始通知 |
| `onset_cancelled` | — | G1降雨予測解除通知 |
| `thunder` | `active`(bool) | 雷注意報の発表/解除通知(実監視状態は変更しない) |
| `halfday` | `risk_level`(low/conditional/high), `hours`(任意、既定9) | G2判定結果通知 |

いずれも通知冒頭に `simulation_prefix`(「これはシミュレーションです。」)が前置され、
実際の観測・判定と区別できる([../notify/README.md](../notify/README.md))。

### `set_config` の許可キー(`SET_CONFIG_ALLOWED_KEYS`)

`location.lat` / `location.lon` / `quiet_hours.enabled` / `quiet_hours.window_jst` /
`quiet_hours.suppress.{countdown_stage,rain_started,onset_cancelled,thunder_started,
thunder_cleared,halfday,system}` / `quiet_hours.strong_rain_override_enabled` /
`quiet_hours.strong_rain_override_mmh` / `halfday_forecast.run_times_jst` /
`audio.chime_info_path` / `audio.chime_urgent_path`。

`audio.chime_{info,urgent}_path` は空文字("")でバンドル既定WAVへ戻る。変更は
`WeatherAlertApp.set_config` が `PhraseBook.set_chime_path` を呼んで再起動なしで反映する
([../notify/README.md](../notify/README.md))。

上記以外のキー(`audio.module_dir` 等、実行時に変更すべきでない項目)を含めると
`ConfigError` を返す。実装は [../apps/README.md](../apps/README.md) の `WeatherAlertApp.set_config`、
永続化は [../core/README.md](../core/README.md) の `ConfigStore.set_config` を参照。

### `stop` / `restart` の内部実装

どちらもハンドラ内では `_shutdown_event` をセットするだけで、実際のteardown(`WeatherAlertApp.stop()`
によるスレッドjoin・IPCサーバ停止)は `wx_app.main()` の待機ループが担う(二重joinを避けるため)。
`restart` はこれに加えて `_restart_requested` フラグを立て、`main()` がteardown完了後に
`is_restart_requested()` を見て、同じ起動オプション(`--nogui`/`--config`)で新規プロセスを
`subprocess.Popen` 起動してから終了する([../apps/README.md](../apps/README.md) 参照)。

## シングルインスタンス保証

```mermaid
flowchart TD
    A["wx_app 起動"] --> B{"58210 を bind 可能?"}
    B -->|Yes| C["新規インスタンスとして起動"]
    B -->|"No (既に稼働中)"| D["既存へ toggle 送信して自プロセス終了"]
```

`wx_cli toggle` は接続失敗時に本体を新規起動するため、デスクトップショートカットの
「起動 or 表示切替」を1コマンドで兼ねる([../apps/README.md](../apps/README.md) 参照)。

## テスト

- [tests/test_ipc.py](../../../tests/test_ipc.py) — サーバ/クライアントのコマンド往復
