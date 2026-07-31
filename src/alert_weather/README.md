# src/alert_weather — アプリケーション本体

降雨予測・通知システムのソースコード一式。プロジェクト全体の概要・実行方法は
[ルート README](../../README.md) を参照。

## レイヤ構成と依存方向

依存は上位レイヤ(apps)から下位レイヤ(core)への一方向とし、逆流させない。
`analysis` / `datasources` の判定・取得ロジックはネットワークI/Oや共有状態を
持たない純粋関数を基本とし、副作用(スレッド・IPC・音声再生・時刻)は
`apps` / `notify` / `ipc` 側に寄せている(テスト容易性のため)。

```mermaid
graph TD
    APPS["apps/<br/>wx_app(本体) / wx_cli(CLI)"]
    GUI["gui/<br/>CustomTkinter サイドバー型GUI"]
    IPC["ipc/<br/>プロトコル・サーバ・クライアント"]
    NOTIFY["notify/<br/>通知抽象・音声再生・文言解決"]
    ANALYSIS["analysis/<br/>G1状態機械・G2判定"]
    DATASOURCES["datasources/<br/>気象庁・Open-Meteo・タイル復号"]
    CORE["core/<br/>設定・状態永続化・時刻・抑止・スケジューラ"]

    APPS --> GUI & IPC & NOTIFY & ANALYSIS & DATASOURCES & CORE
    GUI --> ANALYSIS & DATASOURCES & CORE
    NOTIFY --> CORE
    ANALYSIS --> DATASOURCES
    DATASOURCES --> CORE
```

**例外**: `gui/*_tab.py` は `apps/wx_app.py` の `SimulationDisabledError`(例外型)と
`WeatherAlertApp`(型ヒントのみ、`TYPE_CHECKING`)を参照する。`apps` は `gui` を
実行時に遅延import(`--nogui` で tkinter/CustomTkinter 依存を避けるため)するので、
実行時の相互importにはならないが、シンボル参照としては双方向であることに留意する。
また `settings_tab.py` は `core/config.py` の `ConfigError` を、`map_tab.py` は
`datasources/jma_nowcast.py` の `NowcastFrames` / `build_overlay_tile_url_template` を
直接参照する(設定タブ・雨雲マップタブがそれぞれ該当機能を使うため)。`dashboard_tab.py` は
`apps/wx_app.py` のデータソース識別子定数(`SOURCE_NOWCAST` 等)を実行時に直接参照する
(稼働ステータス表示のため)。これらは値のみの定数importで、`wx_app` は `gui` を関数内で
遅延importするため実行時の循環importにはならない。

## サブパッケージ

| パッケージ | 役割 | README |
| --- | --- | --- |
| `core/` | 設定(読込・検証・ホットリロード・永続化)、状態永続化、時刻ユーティリティ、通知抑止判定、G2スケジューラ | [core/README.md](core/README.md) |
| `datasources/` | 気象庁ナウキャスト(DS1)・警報注意報(DS6)・府県予報(DS3)・Open-Meteo(DS4)の取得、タイル座標計算・パレット復号 | [datasources/README.md](datasources/README.md) |
| `analysis/` | G1(降雨カウントダウン)の状態機械、G2(半日降雨リスク)の判定ロジック | [analysis/README.md](analysis/README.md) |
| `notify/` | 通知の抽象、音声再生(優先度付き・フォールバック)、テキストマスタ参照による文言解決 | [notify/README.md](notify/README.md) |
| `ipc/` | IPC(JSON Lines, 127.0.0.1:58210)のプロトコル・サーバ・クライアント | [ipc/README.md](ipc/README.md) |
| `gui/` | CustomTkinter によるサイドバー型GUI(ダッシュボード/雨雲マップ/シミュレーション/設定) | [gui/README.md](gui/README.md) |
| `apps/` | 本体(`wx_app`)・CLI(`wx_cli`)のエントリポイント。上記を統合し常駐プロセスとして駆動 | [apps/README.md](apps/README.md) |

## スレッドモデル(apps/wx_app)

本体プロセスは以下のスレッドを持つ。GUIはメインスレッド限定、ワーカーからの
状態は `StatusBoard`(ロック付き)経由で共有し、GUIは1秒周期でポーリングする。

- `rain-monitor` — G1: ナウキャスト監視(5分周期)
- `warning-watcher` — 雷注意報監視(10分周期)
- `halfday-scheduler` — G2: 定時実行判定(1分粒度でチェック)
- IPCサーバの受信スレッド、音声再生スレッド(通知ごとに起動)

## コードスタイル

- コメントは英語、docstring は日本語。
- 状態を持つ型は直和(共通基底 + サブクラス / Enum)で表現し、非直交な組み合わせを避ける。
- 各データソースは取得失敗・鮮度異常を `SourceUnavailableError` に正規化して送出する。
