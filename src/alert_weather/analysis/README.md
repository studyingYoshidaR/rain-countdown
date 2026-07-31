# analysis — 判定ロジック

気象データ([../datasources/README.md](../datasources/README.md))から G1/G2 の判定を行う。
両モジュールともネットワークI/O・共有状態を持たない純粋関数で構成し、
単体テストで全分岐を網羅する。

## モジュール

| ファイル | 目的 | 概要 |
| --- | --- | --- |
| `onset.py` | G1: 降雨カウントダウン | `IDLE` / `COUNTDOWN` / `RAINING` の状態機械。状態は不変(frozen)の直和型 |
| `halfday_forecast.py` | G2: 半日降雨リスク判定 | 対象時間帯の降水量・降水確率から3段階(リスク低/条件付き/リスク高)を判定 |

## G1 状態機械(onset.py)

状態ごとに保持する値が異なる直和型(`IdleState` / `CountdownState` / `RainingState`)で
表現し、非直交な組み合わせ(不正な状態)を作れないようにしている。

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> COUNTDOWN: 予測に閾値超えの時刻Tが出現
    COUNTDOWN --> COUNTDOWN: 残り時間が段階を通過→最も差し迫った段階のみ通知
    COUNTDOWN --> IDLE: 予測消滅(連続2回)→解除通知
    IDLE --> RAINING: 実況で閾値超え→降雨開始通知
    COUNTDOWN --> RAINING: 実況で閾値超え→降雨開始通知
    RAINING --> IDLE: 閾値未満が30分継続
```

**設計上の要点(コードレビュー #1 の修正を含む)**:

- 複数の通知段階が同時に到来した場合、全段階を通知済みにしつつ**最も差し迫った段階
  1件のみ**をイベント化する。全件を発報すると音声層の同優先度破棄により緊急な段階が
  無音で失われるため。
- `IDLE → COUNTDOWN` 遷移時にも即座に段階評価する。しないと近接した降雨開始予測を
  検出しても最初の周期で無言になり、リードタイムを無駄にする。

## G2 判定(halfday_forecast.py)

窓内(既定9時間)の毎時値を集計して判定する。閾値はすべて設定可能([../core/README.md](../core/README.md) の `config.py`)。

```text
リスク高 : 窓内合計降水量 ≥ high_total_mm(1.0)  または  max降水確率 ≥ high_pop_percent(50)
条件付き : max降水確率 ≥ cond_pop_percent(30)   または  窓内合計降水量 ≥ cond_total_mm(0.5)
リスク低 : 上記いずれにも該当しない
```

**#12 決定(2026-07-12)**: 「条件付き」の雨量条件は**窓内合計 ≥ 0.5mm**(`cond_total_mm`)。
微量降水(0.1〜0.4mm/h)の大半は降水確率が高く降水確率条件で先に分類されるため、
時間単位/窓合計の差はほとんど現れない。窓合計は小雨の累積も拾え、実装も単純。

### 降水が見込まれる時間帯の抽出(2026-07-13)

窓合計・確率最大値だけでなく、**何時〜何時に降雨が見込まれるか**を `HalfdayForecastResult.rain_periods`
(`RainPeriod(start, end)` のタプル)として返し、`reason_text`(通知文言)にも反映する。

- **判定基準**: CONDITIONAL 判定と同一(その時間の降水確率 ≥ `cond_pop_percent`、または
  その時間の降水量 > 0)。専用の閾値は設けず既存の設定値をそのまま使う。
- **データ源の優先順位**: 毎時データ(DS4 Open-Meteo)があれば連続する時間を1区間にまとめて使う。
  DS4 が取得失敗して空の場合のみ、府県予報(DS3、6時間区切り)の粗い区間で代用する
  (`_extract_rain_periods_forecast_blocks`)。DS3 はブロック単位のため時刻の精度は劣るが、
  情報を出さないよりは有用と判断。
- **文言の組み立て**(`_build_rain_period_text`):
  - 該当区間なし → 追加文なし(従来通りの合計・確率のみ)
  - 1〜2区間 → 各区間を「N時からM時」の形で列挙(例: 「14時から17時に降る見込みです」)
  - **3区間以上**(断続的な降水とみなす、`_INTERMITTENT_PERIOD_COUNT_THRESHOLD=3`)→
    個別列挙せず「〈窓開始〉時から〈窓終了〉時にかけて断続的に降る見込みです」とまとめる
    (通知が長くなりすぎるのを避けるため)。

## テスト

- [tests/test_onset.py](../../../tests/test_onset.py) — 状態機械の全遷移
- [tests/test_onset_serialization.py](../../../tests/test_onset_serialization.py) — 状態の永続化往復
- [tests/test_halfday_forecast.py](../../../tests/test_halfday_forecast.py) — 判定の閾値境界(#12の境界含む)
