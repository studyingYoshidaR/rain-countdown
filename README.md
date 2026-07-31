# rain-countdown

気象庁のオープンデータを用いた、単一地点の降雨予測・音声通知システム。Raspberry Pi 4B(常用)と
Windows PC(開発・検証、および Pi の無い環境でのスタンドアロン運用)の両方で動作する。

対象地点は `config/config.yaml` で設定する(既定値は東京駅・東京都千代田区)。
Python パッケージ名は `alert_weather`。

- ソースコード構成: [src/alert_weather/README.md](src/alert_weather/README.md)

## 機能概要

- **G1: 降雨カウントダウン通知** — 気象庁 高解像度降水ナウキャストを5分周期で監視し、
  降雨開始が予測される60/30/10/5分前に音声通知する。雷注意報の発表・解除も通知する。
- **G2: 半日降雨リスク判定(`halfday_forecast`)** — 05:30/16:30(設定可能)に、今後6〜12時間の
  降雨リスクを3段階(リスク低/条件付き/リスク高)で判定し、理由付きで音声通知する。
- 通知はBluetoothスピーカーへの音声出力のみ。GUI(CustomTkinter、左サイドバー4画面構成)・CLI・
  IPC経由で実行中インスタンスを操作できる(状態確認・地点変更・即時判定・音声テスト・表示切替)。
- **雨雲マップ** — GUIの「雨雲マップ」画面で、背景地図に気象庁ナウキャストの降水オーバーレイを
  重ねて表示する。時間スライダーで実況〜60分先(5分刻み)を切り替えられ、縮尺変更にも対応する。
  タイル取得中は読み込み中インジケータを表示し、表示中の最大降水強度[mm/h]を表示する。
- **ダッシュボード** — G1カウントダウン・G2リスク・雷注意報・各データ源の稼働ステータス・
  イベントログを3カラムに集約表示する。雨雲ミニマップを埋め込み、ラズパイ負荷軽減のため
  既定OFF・ユーザー操作でON/OFFできる。
- **シミュレーション機能** — 実データ取得を経由せず、G1/G2/雷注意報の各通知をCLI/GUI/IPC経由で
  疑似発火できる(動作確認・デバッグ用)。本番稼働中でも実行可能だが、通知冒頭に
  「これはシミュレーションです。」を前置し、実際の観測・判定と区別できる。
  `config.yaml` の `simulation.enabled: false` で無効化できる。

## システムアーキテクチャ

GUI を内蔵した常駐単一プロセス(`wx_app`)が全機能をスレッドとして動かす。CLI・
デスクトップショートカットは IPC(localhost TCP 58210)経由で実行中インスタンスに接続する。
alert_jma(地震警報システム)と同一 Pi 上で同居し、Bluetooth スピーカーを共用する。

```mermaid
graph TD
    subgraph clients["クライアント"]
        CLI["wx_cli / デスクトップショートカット"]
        GUI["内蔵GUI (CustomTkinter, 4画面)"]
    end

    subgraph app["wx_app (常駐単一プロセス)"]
        IPC["IpcServer :58210<br/>(シングルインスタンス保証)"]
        RM["RainMonitor<br/>G1: 5分周期"]
        WW["WarningWatcher<br/>雷注意報: 10分周期"]
        HS["HalfdayScheduler<br/>G2: 05:30/16:30"]
        SB["StatusBoard<br/>(スレッド間共有状態)"]
        AW["AudioWorker<br/>(優先度付き再生)"]
    end

    subgraph analysis["判定 (analysis/)"]
        ONSET["onset<br/>G1状態機械"]
        HALF["halfday_forecast<br/>G2判定"]
    end

    subgraph sources["データソース (datasources/)"]
        NOWC["JMA ナウキャスト (DS1)"]
        WARN["JMA 警報・注意報 (DS6)"]
        FCST["JMA 府県予報 (DS3)"]
        METEO["Open-Meteo (DS4)"]
    end

    CLI -->|IPCコマンド| IPC
    GUI -->|"直接呼出<br/>(simulate_* / set_config / run_halfday_forecast_now)"| WAA["WeatherAlertApp"]
    IPC --> WAA
    WAA --> RM & WW & HS & AW
    RM --> NOWC --> ONSET
    WW --> WARN
    HS --> FCST & METEO --> HALF
    RM & WW & HS --> SB
    ONSET & HALF -->|通知イベント| AW
    AW -->|イベントログ記録| SB
    GUI -.1秒周期ポーリング.-> SB
    AW -->|WAV連結再生| SPK["Bluetooth スピーカー"]
```

## 処理フロー

### G1: 降雨カウントダウン(RainMonitor、5分周期)

```mermaid
flowchart TD
    A["targetTimes_N2.json 取得<br/>最新basetime決定"] --> B["対象タイルPNG取得<br/>(validtime 5分刻み×12)"]
    B --> C["対象3×3ピクセルを<br/>降水強度[mm/h]へ復号"]
    C --> D["onset: 閾値超えの最初の<br/>validtime = 降雨開始予測T"]
    D --> E{"状態機械<br/>(IDLE/COUNTDOWN/RAINING)"}
    E -->|残り時間が段階を通過| F["最も差し迫った段階のみ通知<br/>(60/30/10/5分)"]
    E -->|実況で閾値超え| G["降雨開始を通知"]
    E -->|"予測消滅(連続2回)"| H["解除を通知"]
    F & G & H --> I{"quiet_hours 判定<br/>(種別ごとON/OFF・強雨例外)"}
    I -->|通知する| J["AudioWorker へ発話依頼"]
    I -->|抑止| K["破棄"]
```

### G2: 半日降雨リスク判定(HalfdayScheduler、定時・即時実行)

```mermaid
flowchart TD
    A["定時到達(05:30/16:30)<br/>または IPC run_halfday_forecast"] --> B["DS3 府県予報: 6時間区切り降水確率"]
    A --> C["DS4 Open-Meteo: 毎時降水量・確率"]
    B & C --> D{"両方失敗?"}
    D -->|Yes| E["判定不能を通知"]
    D -->|No| F["halfday_forecast: 判定"]
    F --> G["リスク高: 合計≥1mm または pop≥50%<br/>条件付き: pop≥30% または 合計≥0.5mm<br/>リスク低: 上記以外"]
    G --> H["3段階 + 理由文を通知<br/>(片方失敗時は簡易判定と付加)"]
```

## セットアップ

### 共通

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux:   source .venv/bin/activate
pip install -e ".[dev]"
```

音声合成・再生には既存モジュール(`reference/util_audio_player.py` /
`reference/util_audio_generator.py`)を使用する。実機(Pi、alert_jmaと同居)では
`config/config.yaml` の `audio.linux.module_dir` が指す `../util/audio/`
(alert_jmaと共有の実体)を参照する。Windows開発機では `reference/` を使用する。

VLC本体(python-vlcが利用する libvlc)がインストールされていない環境でも動作する。
再生手段は `util_audio_player`(VLC) → **winsound**(Windowsのみ。デバイス選択・
音量調整は不可) → モック(ログ出力のみ)の順で自動フォールバックするため、
**VLC の無い Windows PC でも音声通知が出力される**(FR-3.7)。音声合成(VOICEVOX
Web API)は VLC に依存しないため、いずれの環境でも利用できる。

### 設定

`config/config.yaml` に地点・閾値・実行時刻・音声デバイス等を記述する。
**`config.yaml` は端末固有の設定を保持するため git 追跡対象外(`.gitignore`)**であり、
初回起動時に無ければ追跡対象のテンプレート `config/config.example.yaml` から自動生成される
(手動なら `cp config/config.example.yaml config/config.yaml`)。デフォルト値やキー構成を
変更する場合は `config.example.yaml` を編集する(こちらが git 管理下)。この分離により、
各端末のローカル設定が `git pull` のたびに衝突しない。

対象地点はGUI設定タブ/CLI(`wx-cli set-location LAT LON`)から実行中に変更でき、
ファイルへ永続化される(既定値: 35.6812, 139.7671)。**実行中のファイル編集は
ホットリロードされる**(各監視ループが変更を検知して自動再読込。最大数分の遅延あり)。

夜間などの通知抑止時間帯は `quiet_hours` セクションで設定する。抑止時間帯中に
抑止する通知種別(カウントダウン段階・降雨開始・予測解除・雷注意報発表/解除・
G2判定・システム通知)は `suppress:` 配下で個別に ON/OFF でき、強雨時
(既定10mm/h以上)は抑止対象でも通知する例外も設定できる(FR-1.6)。

**GUI設定タブ**(または IPC `set_config`)から、地点・`quiet_hours` の各項目・
G2定時実行時刻(`halfday_forecast.run_times_jst`、要素数可変)・チャイム音声
(`audio.chime_{info,urgent}_path`、ファイル選択でWAVを差し替え)を実行中に編集できる。
保存すると `config.yaml` へ即時永続化され(コメント・キー順は ruamel.yaml の
round-trip 機能で保持される)、次のポーリングから各監視ループへ反映される。
変更可能な項目は `SET_CONFIG_ALLOWED_KEYS` ホワイトリストで制限しており、
音声デバイス等の対象外項目は直接ファイル編集が必要(詳細は
[src/alert_weather/gui/README.md](src/alert_weather/gui/README.md)、
[src/alert_weather/ipc/README.md](src/alert_weather/ipc/README.md))。

`config/voice_master.yaml` が全通知文言の唯一の情報源(FR-3.6)。文言の追加・変更は
このファイルの編集のみで完結する。

`simulation.enabled`(既定true)で、実データ取得を経由しない疑似通知(`wx-cli simulate`/
GUIシミュレーションタブ)の可否を切り替えられる。無効時はIPC `simulate` コマンドが
エラーを返す。

### 音声キャッシュの事前生成(任意)

```bash
python -m alert_weather.apps.wx_app --prewarm-only
```

初回のみVOICEVOX Web API(`api.tts.quest`)への合成要求が発生する
(文言数が多いため数分かかる場合がある)。通常起動時もバックグラウンドで
自動プリウォームするため、このコマンドは省略可能。

## 実行

```bash
# 本体(GUI付き、起動時は非表示。デスクトップショートカット/CLIから表示切替)
# GUIは左サイドバーで「ダッシュボード」「雨雲マップ」「シミュレーション」「設定」の4画面を切替。
python -m alert_weather.apps.wx_app

# コア機能のみ(GUI無し。ディスプレイの無い環境向け)
python -m alert_weather.apps.wx_app --nogui
```

### 実行中インスタンスの操作 — 基本形(対話式メニュー)

`wx-cli` の基本エントリは引数なし実行。矢印キーで操作を選ぶ対話式メニューが起動し、
状態確認・表示切替・地点変更・シミュレーション・停止/再起動まで、全操作をここから行える。

```bash
python -m alert_weather.apps.wx_cli
```

### 引数ありの個別コマンド(自動化・デスクトップショートカット向け)

スクリプトやショートカットから特定の操作だけを実行したい場合は、サブコマンドを直接指定する。

```bash
python -m alert_weather.apps.wx_cli toggle    # GUI表示切替(未起動なら起動)
python -m alert_weather.apps.wx_cli stop
```

全サブコマンドの一覧・引数・`simulate` の詳細は
[src/alert_weather/apps/README.md](src/alert_weather/apps/README.md) を参照。

### 自動起動・デスクトップショートカット

```bash
# Raspberry Pi (systemd --user サービス + デスクトップショートカット)
bash scripts/setup_autostart.sh

# Windows (スタートアップフォルダ登録 + デスクトップショートカット)
scripts\setup_autostart_win.bat
```

Raspberry Piでは `wx-app.service`(`systemd --user`)が `--nogui` でバックグラウンド起動する。
`WantedBy=default.target` + `loginctl enable-linger` により、デスクトップへのログインなしでも
起動する(旧: `graphical-session.target` 依存だったため、Wayfireベースのデスクトップ環境
(LXDE-pi-wayfire)では `graphical-session.target` が発火せず、再起動後にサービスが起動しない
不具合があった)。GUIが必要な場合は `wx-toggle` ショートカットまたは `wx-cli toggle`/`show` で
手動起動できる。

デスクトップショートカットは2種類作成される。

| ショートカット | 動作 |
| --- | --- |
| 降雨アラート切替(`wx-toggle`) | GUI表示on/offを切り替える(未起動なら起動する)。実体は `wx-cli toggle` |
| 降雨アラート終了(`wx-quit`) | 「終了する/再起動する/キャンセル」の選択ダイアログを出し、選択に応じて `wx-cli stop`/`restart` を実行する。Windowsは `mshta` のHTAダイアログ、Piは `zenity`(要インストール)のダイアログを使う |

### venvに入らずに `wx-cli` を実行できるようにする(Raspberry Pi、任意)

`wx_app`(本体)の自動起動(`setup_autostart.sh`)は `.venv/bin/python` のフルパスを
systemdサービスに直接埋め込むため、venv非有効化状態でも動作する。一方、
手動操作する `wx-cli`(状態確認・地点変更等)は、素の `wx-cli` コマンドを
使う場合はvenvの有効化(`source .venv/bin/activate`)が必要になる。

venvのconsole script(`wx-cli`)はshebangでvenv内のPythonを直接参照するため、
絶対パスで実行すればvenvの有効化は不要。`/usr/local/bin` にシンボリックリンクを
張ることで、どこからでもvenvを意識せず `wx-cli` を実行できる。

```bash
# venvを有効化した状態で実行ファイルの絶対パスを解決してリンクする
source .venv/bin/activate
sudo ln -s "$(command -v wx-cli)" /usr/local/bin/wx-cli
deactivate
```

以降は `wx-cli status` のようにvenv非有効化状態でそのまま実行できる。
venvを削除・移動・再作成した場合はリンク切れになるため、`sudo ln -sf` で張り直すこと。
`wx_app`(本体)は console script を公開しておらず、`python -m alert_weather.apps.wx_app`
としてモジュール実行する(systemdサービス・自動起動バッチ・`wx-cli toggle`/`restart` の
内部処理がこの形で起動する)。

## テスト

```bash
python -m pytest
```

ネットワークI/Oを含まない純粋ロジック(タイル座標計算・状態機械・判定ロジック・
スケジューラ・文言解決・IPC)を単体/結合テストでカバーしている。詳細は
[tests/README.md](tests/README.md) を参照。

## ディレクトリ構成

```text
config/            設定ファイル(config.yaml, voice_master.yaml)
assets/voice/      チャイムWAV・音声合成キャッシュ
reference/         音声合成・再生モジュールの開発用コピー
src/alert_weather/ アプリケーション本体 → src/alert_weather/README.md
scripts/           自動起動セットアップ・デスクトップショートカット・チャイム生成
systemd/           systemd unitテンプレート
tests/             単体・結合テスト → tests/README.md
```

## 実装時の検証事項(2026-07-11、実データで確認済み)

- 高解像度降水ナウキャスト: パレット8色すべて実データと一致。無降水域は**404ではなく
  完全透過(alpha=0)のRGBA画像**として返る(設計時点の想定から修正)。
- 府県天気予報JSON: 東京地方(千代田区)のエリアコードは `130010`。降水確率は6時間区切り。
- Open-Meteo: `/v1/jma` および `models=jma_seamless` は `precipitation_probability` が
  常にnullで返る。**確率が必要なため既定の `/v1/forecast`(複数モデルブレンド)を採用**
  (当初想定から変更)。
- 警報・注意報JSON(r8): 千代田区(`1310100`)の雷注意報コードは `14`
  (2026-07-24 発表中実データで照合済み)。**エンドポイントは `/bosai/warning/data/r8/{office}.json`**。
  旧 `/bosai/warning/data/warning/{office}.json` は2026-05-28でLast-Modifiedが凍結したため移行。
  新フォーマットはバルティン配列で、雷は別バルティンに入るため配列全体を走査して判定する。

## 既知の制限・未実装(今後の課題)

- **DS2(降水短時間予報 rasrf)は未実装**。G2判定はDS3(府県予報)+DS4(Open-Meteo)のみで行う。
- **DS5(Yr.no)は未実装**(DS4障害時の第2フォールバック)。
- GUI設定タブは地点・quiet_hours・G2定時実行時刻・チャイム音声のみ編集可能。強雨例外の閾値・
  音声デバイス等、`SET_CONFIG_ALLOWED_KEYS` に含まれない項目は直接ファイル編集が必要。
- 雨雲マップ(GUIの地図タブ・ダッシュボードのミニマップ)は縮尺変更に対応する(気象庁オーバーレイが
  404を返す座標でも背景地図を維持)。ただしタイル取得の User-Agent は tkintermapview 固定
  ("TkinterMapView")で変更できず、404耐性は同ライブラリ内部実装への依存(モンキーパッチ)で実現している
  ため、ライブラリ更新時は挙動確認が必要(実装詳細は src/alert_weather/gui/README.md)。
- alert_jmaとの音声再生調停(同時再生の優先制御)は未実装(v1の対象外)。
- Windows向けexe配布(PyInstaller)は未着手(ラズパイ初版完成後に判断)。
- 音声合成方式は「都度合成+永続キャッシュ+プリウォーム」だが、VOICEVOX Web APIの
  レート制限・応答速度は外部サービス依存であり、プリウォーム完了までに数分かかる場合がある。
