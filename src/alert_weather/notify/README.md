# notify — 通知・音声

通知の抽象、音声再生(優先度付き・プラットフォーム別フォールバック)、
テキストマスタ参照による文言解決を担う。v1 の通知チャネルは音声のみ。

## モジュール

| ファイル | 役割 |
| --- | --- |
| `base.py` | 通知の抽象 `Notifier`、通知単位 `Announcement`(テキスト+WAVパーツ列+優先度)、優先度 `Priority` |
| `voice.py` | `VoiceNotifier` / `AudioWorker`。優先度付きで音声を再生し、高優先度は再生中の低優先度を打ち切る。再生モジュールの動的import(フォールバック順つき) |
| `winsound_player.py` | VLC無しWindows向けの winsound 再生(FR-3.7)。`util_audio_player` と同じインターフェース。デバイス選択・音量調整は不可 |
| `phrases.py` | `PhraseBook`。`voice_master.yaml`(テキストマスタ)を唯一の情報源(FR-3.6)として文言を解決し、音声を都度合成+永続キャッシュ+プリウォームする |

## 再生手段のフォールバック(voice.py)

python-vlc は VLC 本体が無いと `ImportError` ではなく `OSError` を送出するため、
両方を捕捉して次の手段へ切り替える。

```mermaid
flowchart LR
    A["util_audio_player (VLC)"] -->|ImportError/OSError| B["winsound (Windowsのみ)"]
    B -->|不可| C["モック (ログ出力のみ)"]
```

## 音声合成方式(phrases.py)

「都度合成+永続キャッシュ+プリウォーム」(設計書 §6.3.2)。テキスト+話者のハッシュを
キーに `assets/voice/cache/` へキャッシュする。

- **プリウォーム**: `prewarm: true` の全文言(スロット組合せ含む)を起動時に事前生成。
  ネットワーク不通等で合成できない文言IDのリストを返す(重複なし)。
- **動的文**(G2理由文等): 通知時に合成→キャッシュ。合成失敗時は定型部のみで通知。
- **チャイム**: 緊急系(`chime_urgent`)/情報系(`chime_info`)の2種を文言ごとに前置連結。
  実WAVパスは `config.yaml` の `audio.chime_{info,urgent}_path`(空=バンドル既定
  `assets/voice/chime_{info,urgent}.wav`)で解決され、`apps/wx_app.py` の
  `_resolve_chime_paths` が `PhraseBook(chime_paths=...)` へ渡す。GUI設定タブから
  ファイル選択で差し替え可能(WAVのみ)で、`PhraseBook.set_chime_path` により
  再起動なしで反映される([../gui/README.md](../gui/README.md))。チャイムと合成音声は
  1本に連結せず逐次再生するため、選択WAVのサンプルレートを24kHzに揃える必要はない。

## 繰り返し再生

全通知は本文を2度再生する。`apps/wx_app.py` の `_notify` が唯一の choke point で、
`repeat_notice` 文言(「繰り返します。」)を解決し `PhraseBook.with_repeat` を呼ぶ。
構造は `[元のwav_parts] + [「繰り返します。」] + [本文の音声部分のみ]`。

- **チャイムは先頭の1回のみ**: 2回目は本文の音声だけを繰り返す(元の wav_parts から
  登録済み `chime_paths` に一致するパートを除外)。連結通知(シミュレーション前置・雷付加句・
  G2の理由文)は本文全体が繰り返し対象。
- **フォールバック**: 「繰り返します。」の合成に失敗した場合は繰り返しなしで1回だけ通知する
  (通知自体は欠落させない)。
- **text**: 末尾に「繰り返します。」を1回付す(本文全体は二重化しないためイベントログは読みやすい)。

## 優先度(voice.py)

```text
RAIN_NOW(4) > COUNTDOWN(3) > THUNDER(2) > HALFDAY(1)
```

`AudioWorker` は再生中により高い優先度が来たら打ち切って新規再生し、
同以下の優先度は破棄する(雨通知は最新状態のみ有効なため)。

## テキストマスタ

文言の定義は [config/voice_master.yaml](../../../config/voice_master.yaml)。
各エントリは `text`(スロット付きテンプレート)・`chime`・`prewarm`・`slots` を持つ。
文言の追加・変更はこのファイルの編集のみで完結する(コード変更不要)。

## シミュレーション通知

`apps/wx_app.py` の `simulate_*` メソッド(IPC `simulate` 経由)は、実データ取得を
経由せず各通知を疑似発火する。実際の通知と混同しないよう、`simulation_prefix`
文言(「これはシミュレーションです。」)を `PhraseBook.combine` で本文の前に連結する。
詳細は [../ipc/README.md](../ipc/README.md)。

## テスト

- [tests/test_phrases.py](../../../tests/test_phrases.py) — マスタ解決・キャッシュ・プリウォーム
- [tests/test_winsound_player.py](../../../tests/test_winsound_player.py) — winsound再生(Windows限定)
