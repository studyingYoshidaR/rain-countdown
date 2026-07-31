# core — 基盤ユーティリティ

設定・状態永続化・時刻変換・通知抑止判定・G2スケジューリングを担う最下層。
上位パッケージ([../README.md](../README.md) 参照)から利用され、他のサブパッケージには依存しない。

## モジュール

| ファイル | 役割 |
| --- | --- |
| `config.py` | `config.yaml` の読込・検証・**ホットリロード**(mtime監視)・永続化。設定は不変(frozen dataclass)の `AppConfig` スナップショットとして公開する。`ConfigStore.set_config(updates)` はドット区切りキー(例: `"quiet_hours.suppress.halfday"`)で任意項目を更新し、ruamel.yaml の round-trip ロード/ダンプで**コメント・キー順を保持**する。`set_location` はその薄いラッパー |
| `state.py` | 通知済み状態・雷注意報状態などをJSONファイルへ永続化する汎用キーバリューストア。一時ファイル経由の atomic replace で書き込み中クラッシュに耐える |
| `timeutil.py` | UTC/JST変換、気象庁タイムスタンプ(`YYYYMMDDhhmmss`, UTC)のパース、basetime鮮度判定、時刻帯内判定(日跨ぎ対応) |
| `quiet.py` | 通知抑止時間帯(FR-1.6)の判定。種別ごとの抑止フラグと強雨例外を評価する純粋関数。判定ロジックをここに集約し、`apps` から呼ぶ |
| `scheduler.py` | G2定時実行のタイミング判定。実行済み管理(状態)は呼び出し側が `already_ran_today` として注入し、本モジュールは日時計算のみに責務を限定する |

## 設計上の注意

- `config.py` は設定の**唯一の正規化ポイント**。YAMLの生dict → 型付き `AppConfig` への
  変換をここで行い、以降のコードは dataclass 経由でのみ設定を参照する。
- `AppConfig` は frozen で、`ConfigStore.set_config` 等の更新は
  スナップショット全体の差し替えで行う(部分更新による不整合を避ける)。
- `set_config` は更新後の値を一度 `_parse()` に通して検証してから書き込む
  (不正値の場合はファイルへ書き戻す前に `ConfigError` を送出し、ファイルを破損させない)。
  どのキーを外部(GUI設定タブ・IPC `set_config`)から変更可能にするかは
  `apps/wx_app.py` の `SET_CONFIG_ALLOWED_KEYS` ホワイトリストで制御する
  ([../apps/README.md](../apps/README.md))。
- 文字列値(例: `"06:00"` のような時刻)は `ruamel.yaml.scalarstring.DoubleQuotedScalarString` で
  明示的にクォートしてダンプする。クォート無しで出力すると YAML 1.1 の60進数解釈により
  `"12:00"` が `720` と誤読される事故があったため([../../../tests/test_config.py](../../../tests/test_config.py) 参照)。
- リスト値(例: `quiet_hours.window_jst`)を更新する際は、既存の `CommentedSeq` を
  新しい `list` で単純に置き換えず、`_replace_sequence_contents()` で**中身だけを
  in-place で差し替える**。ruamel.yaml はシーケンス直後に続く次キーのコメント
  (例: `window_jst` の直後、`suppress:` 直前の説明コメント)を、シーケンス自身の
  `ca.items[末尾要素のインデックス]` に記録しているため、新しい `list` で置き換えると
  このメタデータごと消えてコメントが黙って失われる(2026-07-12 発見・修正、
  [../../../tests/test_config.py](../../../tests/test_config.py) の
  `test_set_config_updating_list_preserves_comment_after_the_list` で回帰防止)。
- `quiet.py` / `scheduler.py` は状態・I/Oを持たない純粋関数であり、単体テスト
  ([../../../tests/test_quiet.py](../../../tests/test_quiet.py) /
  [test_scheduler.py](../../../tests/test_scheduler.py))で網羅する。

## 関連

- 設定項目の一覧: ルート README「設定」節
