"""IPCコマンドの薄いCLIラッパー。デスクトップショートカットからも呼ばれる(FR-5.3/5.4)。"""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import questionary

from alert_weather.core.config import ConfigStore, ensure_config_exists
from alert_weather.core.timeutil import to_jst
from alert_weather.ipc.client import IpcConnectionError, send_command

PROJECT_ROOT = Path(__file__).resolve().parents[3]

_DEFAULT_COMMAND_TIMEOUT_SEC = 5.0
# run_halfday_forecast is executed synchronously on the server and may wait for
# VOICEVOX synthesis of the (always fresh) reason text, which takes tens of
# seconds on a cache miss. Give it a generous timeout of its own.
_HALFDAY_COMMAND_TIMEOUT_SEC = 180.0


def _default_port() -> int:
    config_path = PROJECT_ROOT / "config" / "config.yaml"
    # Generate config.yaml from the tracked template on a fresh clone so the CLI
    # can read the port even if the app hasn't been started yet (config.yaml is
    # gitignored; see core.config.ensure_config_exists).
    ensure_config_exists(config_path)
    config_store = ConfigStore(config_path)
    return config_store.current.ipc.port


def _launch_app_detached() -> None:
    """本体(wx_app)をバックグラウンドで新規起動する。"""
    subprocess.Popen(
        [sys.executable, "-m", "alert_weather.apps.wx_app"],
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _parse_args(argv: Optional[List[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="wx_cli", description="alert_weather 実行中インスタンスへのCLIクライアント")
    parser.add_argument("--port", type=int, default=None, help="IPCポート(既定: config.yamlの値)")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("status", help="現在の監視状態を表示する")
    subparsers.add_parser("show", help="GUIを表示する")
    subparsers.add_parser("hide", help="GUIを非表示にする")
    subparsers.add_parser("toggle", help="GUI表示を切り替える(未起動なら本体を起動する)")
    subparsers.add_parser("stop", help="本体を停止する")
    subparsers.add_parser("restart", help="本体を再起動する(停止後、同じ起動オプションで新規プロセスを起動する)")
    subparsers.add_parser("test-voice", help="テスト音声を再生する")

    set_location_parser = subparsers.add_parser("set-location", help="対象地点を変更する")
    set_location_parser.add_argument("lat", type=float)
    set_location_parser.add_argument("lon", type=float)

    run_halfday_parser = subparsers.add_parser("run-halfday-forecast", help="半日降雨リスク判定を即時実行する")
    run_halfday_parser.add_argument("--hours", type=int, default=None)

    simulate_parser = subparsers.add_parser(
        "simulate", help="実データを待たず各通知を疑似発火する(通知冒頭にシミュレーションである旨が前置される)"
    )
    simulate_subparsers = simulate_parser.add_subparsers(dest="simulate_target", required=True)

    simulate_countdown_parser = simulate_subparsers.add_parser("countdown", help="G1カウントダウン段階通知")
    simulate_countdown_parser.add_argument("stage_minutes", type=int, help="段階(分)。voice_masterのcountdown_{N}に対応")

    simulate_subparsers.add_parser("rain-started", help="G1降雨開始通知")
    simulate_subparsers.add_parser("onset-cancelled", help="G1降雨予測解除通知")

    simulate_thunder_parser = simulate_subparsers.add_parser("thunder", help="雷注意報の発表/解除通知")
    simulate_thunder_group = simulate_thunder_parser.add_mutually_exclusive_group(required=True)
    simulate_thunder_group.add_argument("--active", action="store_true", help="発表")
    simulate_thunder_group.add_argument("--cleared", action="store_true", help="解除")

    simulate_halfday_parser = simulate_subparsers.add_parser("halfday", help="G2判定結果通知")
    simulate_halfday_parser.add_argument("risk_level", choices=["low", "conditional", "high"])
    simulate_halfday_parser.add_argument("--hours", type=int, default=9)

    return parser.parse_args(argv)


def _build_simulate_params(args: argparse.Namespace) -> Dict[str, Any]:
    if args.simulate_target == "countdown":
        return {"target": "countdown", "stage_minutes": args.stage_minutes}
    if args.simulate_target == "rain-started":
        return {"target": "rain_started"}
    if args.simulate_target == "onset-cancelled":
        return {"target": "onset_cancelled"}
    if args.simulate_target == "thunder":
        return {"target": "thunder", "active": args.active}
    if args.simulate_target == "halfday":
        return {"target": "halfday", "risk_level": args.risk_level, "hours": args.hours}
    raise ValueError(f"unknown simulate target: {args.simulate_target}")


def _build_ipc_command(args: argparse.Namespace) -> tuple[str, Dict[str, Any]]:
    if args.command == "set-location":
        return "set_location", {"lat": args.lat, "lon": args.lon}
    if args.command == "run-halfday-forecast":
        return "run_halfday_forecast", ({"hours": args.hours} if args.hours is not None else {})
    if args.command == "test-voice":
        return "test_voice", {}
    if args.command == "simulate":
        return "simulate", _build_simulate_params(args)
    return args.command, {}


def _reconfigure_stdout_to_utf8() -> None:
    """Windowsコンソール(cp932)での日本語文字化けを避けるため、標準出力をUTF-8にする。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    except (AttributeError, OSError):
        pass  # non-reconfigurable stream (e.g. under pytest capture); keep as-is


def _timeout_for(ipc_command: str) -> float:
    # simulate/simulate-halfday and run_halfday_forecast both resolve phrases that
    # may require a fresh VOICEVOX synthesis (tens of seconds on a cache miss).
    # restart additionally waits for the previous process's full teardown
    # (thread joins, GUI shutdown) before the new process starts listening.
    if ipc_command in ("run_halfday_forecast", "simulate", "restart"):
        return _HALFDAY_COMMAND_TIMEOUT_SEC
    return _DEFAULT_COMMAND_TIMEOUT_SEC


_COUNTDOWN_KIND_LABELS = {
    "idle": "予測なし",
    "countdown": "カウントダウン中",
    "raining": "降雨中",
}

_SOURCE_LABELS = {
    "nowcast": "降水ナウキャスト(DS1)",
    "thunder": "雷注意報(DS6)",
    "forecast": "府県予報(DS3)",
    "open_meteo": "Open-Meteo(DS4)",
}

_RISK_LEVEL_LABELS = {
    "low": "リスク低",
    "conditional": "条件付き",
    "high": "リスク高",
}


def _format_iso_as_jst(iso_text: Optional[str]) -> str:
    if iso_text is None:
        return "-"
    return to_jst(datetime.fromisoformat(iso_text)).strftime("%Y-%m-%d %H:%M:%S")


def _format_countdown_state(countdown_state: Dict[str, Any]) -> str:
    kind = countdown_state.get("kind", "?")
    label = _COUNTDOWN_KIND_LABELS.get(kind, kind)
    if kind == "countdown":
        onset_at = _format_iso_as_jst(countdown_state.get("onset_time"))
        return f"{label}(降雨開始予測: {onset_at})"
    return label


def _format_status_summary(result: Dict[str, Any]) -> str:
    """statusの主要項目のみを人間可読な形式に整形する。"""
    lines = ["--- 状態 ---"]

    location = result.get("location", {})
    lines.append(f"対象地点: 緯度 {location.get('lat')}, 経度 {location.get('lon')}")

    countdown_state = result.get("countdown_state")
    if countdown_state is not None:
        lines.append(f"G1(降雨カウントダウン): {_format_countdown_state(countdown_state)}")

    thunder_active = result.get("thunder_active")
    thunder_label = {True: "発表中", False: "発表なし", None: "未取得"}[thunder_active]
    lines.append(f"雷注意報: {thunder_label}")

    lines.append(f"降雨監視: {'正常' if result.get('rain_monitor_ok') else '異常(取得失敗が継続中)'}")

    last_halfday_result = result.get("last_halfday_result")
    if last_halfday_result is not None:
        risk_label = _RISK_LEVEL_LABELS.get(last_halfday_result["risk_level"], last_halfday_result["risk_level"])
        window_start = _format_iso_as_jst(last_halfday_result.get("window_start"))
        window_end = _format_iso_as_jst(last_halfday_result.get("window_end"))
        lines.append(f"G2直近判定: {risk_label}（対象: {window_start} 〜 {window_end}）")
    else:
        lines.append("G2直近判定: 未実行")

    lines.append("--- データ源 稼働状況 ---")
    source_statuses = result.get("source_statuses", {})
    for source_id, status in source_statuses.items():
        label = _SOURCE_LABELS.get(source_id, source_id)
        ok = status.get("ok")
        ok_label = {True: "OK", False: "失敗", None: "未取得"}[ok]
        last_success = _format_iso_as_jst(status.get("last_success"))
        lines.append(f"  {label}: {ok_label}（最終成功: {last_success}）")

    event_log = result.get("event_log", [])
    lines.append(f"--- 直近の通知(最新{min(len(event_log), 5)}件、全{len(event_log)}件中) ---")
    for entry in event_log[-5:][::-1]:
        lines.append(f"  [{_format_iso_as_jst(entry['timestamp'])}] {entry['text']}")
    if not event_log:
        lines.append("  (通知履歴なし)")

    return "\n".join(lines)


def _format_status_detail(result: Dict[str, Any]) -> str:
    """statusの全項目(イベントログ全件・データ源の全時刻)を整形する。"""
    lines = ["--- 直近の通知(全件) ---"]
    event_log = result.get("event_log", [])
    for entry in event_log[::-1]:
        lines.append(f"  [{_format_iso_as_jst(entry['timestamp'])}] {entry['text']}")
    if not event_log:
        lines.append("  (通知履歴なし)")

    lines.append("--- データ源 稼働状況(詳細) ---")
    source_statuses = result.get("source_statuses", {})
    for source_id, status in source_statuses.items():
        label = _SOURCE_LABELS.get(source_id, source_id)
        ok = status.get("ok")
        ok_label = {True: "OK", False: "失敗", None: "未取得"}[ok]
        last_success = _format_iso_as_jst(status.get("last_success"))
        last_attempt = _format_iso_as_jst(status.get("last_attempt"))
        lines.append(f"  {label}: {ok_label}（最終成功: {last_success}, 最終試行: {last_attempt}）")

    countdown_state = result.get("countdown_state")
    if countdown_state and countdown_state.get("kind") == "countdown":
        lines.append("--- G1状態機械(詳細) ---")
        lines.append(f"  通知済み段階(分): {countdown_state.get('notified_stage_minutes')}")
        lines.append(f"  予測連続外れ回数: {countdown_state.get('consecutive_forecast_misses')}")

    last_halfday_result = result.get("last_halfday_result")
    if last_halfday_result is not None:
        lines.append("--- G2判定 理由 ---")
        lines.append(f"  {last_halfday_result.get('reason_text')}")

    return "\n".join(lines)


def _print_status_result(result: Dict[str, Any], *, ask_show_detail: Optional[Callable[[], bool]] = None) -> None:
    """statusの結果を整形表示する。ask_show_detail が渡された場合、主要項目表示後に
    呼び出して詳細表示の要否を対話的に確認する(メニュー経由のみ。argparse経由はNone)。
    """
    print(_format_status_summary(result))
    if ask_show_detail is not None and ask_show_detail():
        print()
        print(_format_status_detail(result))


def _send_command_line(
    command: str,
    params: Dict[str, Any],
    *,
    port: Optional[int] = None,
    ask_show_status_detail: Optional[Callable[[], bool]] = None,
) -> int:
    """1コマンドをIPC送信し、結果を表示して終了コードを返す(メニュー・argparse両経路の共通処理)。"""
    resolved_port = port if port is not None else _default_port()

    if command in ("stop", "restart"):
        print("最新のコードを取得しています (git pull)...")
        try:
            subprocess.run(["git", "pull"], cwd=str(PROJECT_ROOT), check=True)
        except subprocess.CalledProcessError as e:
            print(f"git pull に失敗しました: {e}")
        except FileNotFoundError:
            print("git コマンドが見つかりません。")

    try:
        response = send_command(resolved_port, command, params, timeout_sec=_timeout_for(command))
    except IpcConnectionError:
        if command == "toggle":
            print("実行中インスタンスが見つかりません。起動します。")
            _launch_app_detached()
            return 0
        print(f"実行中インスタンス(port={resolved_port})へ接続できません。起動していますか？")
        return 1

    if response.ok:
        if command == "status":
            _print_status_result(response.result, ask_show_detail=ask_show_status_detail)
        else:
            print(response.result if response.result else "OK")
        return 0

    print(f"エラー: {response.error}")
    return 1


# (サブコマンド名, メニュー表示ラベル) のテーブル。
# 対話式メニュー(引数なし実行)は wx-cli の全既存サブコマンドを網羅する。
# raspi-core/system_services/watchdog の questionary メニュー(cli.py/menu.py)に
# UIデザインを揃えている(矢印キー選択・入力値バリデーション・キャンセル処理)。
_MENU_ITEMS: List[tuple] = [
    ("status", "status（状態を確認する）"),
    ("toggle", "toggle（GUI表示を切り替える。未起動なら起動する）"),
    ("show", "show（GUIを表示する）"),
    ("hide", "hide（GUIを非表示にする）"),
    ("test-voice", "test-voice（テスト音声を再生する）"),
    ("run-halfday-forecast", "run-halfday-forecast（半日降雨リスク判定を即時実行する）"),
    ("set-location", "set-location（対象地点を変更する）"),
    ("simulate", "simulate（通知を疑似発火する）"),
    ("restart", "restart（本体を再起動する）"),
    ("stop", "stop（本体を停止する）"),
]

_DESTRUCTIVE_MENU_COMMANDS = frozenset({"stop", "restart"})

_EXIT = "__exit__"


class _MenuCancelled(Exception):
    """Ctrl+C等でquestionaryプロンプトが中断されたことを示す内部例外。"""


def _ask_select(message: str, choices: List[questionary.Choice]) -> Any:
    answer = questionary.select(message, choices=choices).ask()
    if answer is None:
        raise _MenuCancelled()
    return answer


def _ask_text(message: str, default: str = "", validate: Optional[Callable[[str], Any]] = None) -> str:
    answer = questionary.text(message, default=default, validate=validate).ask()
    if answer is None:
        raise _MenuCancelled()
    return answer


def _ask_confirm(message: str, default: bool = False) -> bool:
    answer = questionary.confirm(message, default=default).ask()
    if answer is None:
        raise _MenuCancelled()
    return answer


def _validate_float(text: str) -> Any:
    try:
        float(text)
    except ValueError:
        return "数値を入力してください。"
    return True


def _validate_int(text: str) -> Any:
    try:
        int(text)
    except ValueError:
        return "整数を入力してください。"
    return True


def _validate_optional_int(text: str) -> Any:
    if text == "":
        return True
    return _validate_int(text)


def _prompt_menu_simulate_params() -> Dict[str, Any]:
    target = _ask_select(
        "疑似発火する通知を選んでください",
        [
            questionary.Choice(title="countdown（G1カウントダウン段階通知）", value="countdown"),
            questionary.Choice(title="rain-started（G1降雨開始通知）", value="rain-started"),
            questionary.Choice(title="onset-cancelled（G1降雨予測解除通知）", value="onset-cancelled"),
            questionary.Choice(title="thunder（雷注意報の発表/解除通知）", value="thunder"),
            questionary.Choice(title="halfday（G2判定結果通知）", value="halfday"),
        ],
    )

    if target == "countdown":
        stage_minutes = int(_ask_text("段階（分、例: 60/30/10/5）を入力してください", validate=_validate_int))
        return {"target": "countdown", "stage_minutes": stage_minutes}
    if target == "rain-started":
        return {"target": "rain_started"}
    if target == "onset-cancelled":
        return {"target": "onset_cancelled"}
    if target == "thunder":
        active = _ask_select(
            "発表/解除を選んでください",
            [
                questionary.Choice(title="発表", value=True),
                questionary.Choice(title="解除", value=False),
            ],
        )
        return {"target": "thunder", "active": active}
    if target == "halfday":
        risk_level = _ask_select(
            "リスクレベルを選んでください",
            [
                questionary.Choice(title="low（リスク低）", value="low"),
                questionary.Choice(title="conditional（条件付き）", value="conditional"),
                questionary.Choice(title="high（リスク高）", value="high"),
            ],
        )
        hours_raw = _ask_text("対象時間数を入力してください（既定9）", default="9", validate=_validate_int)
        return {"target": "halfday", "risk_level": risk_level, "hours": int(hours_raw)}
    raise ValueError(f"unknown simulate target: {target}")


def _prompt_menu_params(command: str) -> Dict[str, Any]:
    """メニュー選択されたコマンドに追加入力が要る場合、対話的に集める。Ctrl+C等は_MenuCancelledを送出する。"""
    if command == "set-location":
        lat = float(_ask_text("緯度（lat）を入力してください", validate=_validate_float))
        lon = float(_ask_text("経度（lon）を入力してください", validate=_validate_float))
        return {"lat": lat, "lon": lon}
    if command == "run-halfday-forecast":
        hours_raw = _ask_text("対象時間数を入力してください（空で既定値）", validate=_validate_optional_int)
        return {"hours": int(hours_raw)} if hours_raw else {}
    if command == "simulate":
        return _prompt_menu_simulate_params()
    return {}


def _dispatch_menu_command(command: str, *, port: Optional[int]) -> tuple[int, bool]:
    """メニューで選択された1コマンドを実行する(確認・追加入力・IPC送信)。

    戻り値は (終了コード, IPCコマンドを実際に送信したか)。確認プロンプトでの
    キャンセルや_MenuCancelled(Ctrl+C等)では何も送信せず (0, False) を返す。
    """
    try:
        if command in _DESTRUCTIVE_MENU_COMMANDS:
            action_label = "再起動" if command == "restart" else "停止"
            if not _ask_confirm(f"本当に{action_label}しますか？"):
                print("キャンセルしました。")
                return 0, False

        params = _prompt_menu_params(command)
    except _MenuCancelled:
        print("(キャンセルしました)")
        return 0, False

    ipc_command = {
        "set-location": "set_location",
        "run-halfday-forecast": "run_halfday_forecast",
        "test-voice": "test_voice",
    }.get(command, command)

    def _ask_show_status_detail() -> bool:
        try:
            return _ask_confirm("詳細（通知履歴全件・データ源の全時刻等）を表示しますか？")
        except _MenuCancelled:
            return False

    ask_show_status_detail = _ask_show_status_detail if command == "status" else None
    return _send_command_line(ipc_command, params, port=port, ask_show_status_detail=ask_show_status_detail), True


def _run_interactive_menu(*, port: Optional[int] = None, only_stop_or_restart: bool = False) -> int:
    """引数なし実行時の対話式メニュー。全既存サブコマンドを矢印キーで選択・実行する。

    「終了」を選ぶまで操作選択を繰り返す(1回の操作でプログラムが終了しないようにする)。
    ただし stop/restart は本体プロセス自体を終了させるコマンドのため、実行後は
    メニューを続けても無意味であり、実行し次第ループを抜けて終了する。

    only_stop_or_restart=True の場合は「終了/再起動」の2択のみを表示する
    (デスクトップショートカット「降雨アラート終了」から呼ばれる専用モード。
    こちらは元々1回選んだら終了する想定のため、ループさせない)。
    """
    if only_stop_or_restart:
        items = [item for item in _MENU_ITEMS if item[0] in _DESTRUCTIVE_MENU_COMMANDS]
        choices = [questionary.Choice(title=label, value=command) for command, label in items] + [
            questionary.Choice(title="終了", value=_EXIT)
        ]
        try:
            command = _ask_select("alert_weather CLIメニュー: 操作を選択してください", choices)
        except _MenuCancelled:
            print("(キャンセルしました)")
            return 0
        if command == _EXIT:
            return 0
        exit_code, _ = _dispatch_menu_command(command, port=port)
        return exit_code

    choices = [questionary.Choice(title=label, value=command) for command, label in _MENU_ITEMS] + [
        questionary.Choice(title="終了", value=_EXIT)
    ]

    while True:
        try:
            command = _ask_select("alert_weather CLIメニュー: 操作を選択してください", choices)
        except _MenuCancelled:
            print("(キャンセルしました)")
            return 0

        if command == _EXIT:
            return 0

        exit_code, dispatched = _dispatch_menu_command(command, port=port)
        if dispatched and command in _DESTRUCTIVE_MENU_COMMANDS:
            return exit_code


def main(argv: Optional[List[str]] = None) -> int:
    _reconfigure_stdout_to_utf8()
    # 引数なし実行(sys.argv[1:] が空、またはテストで argv=[] を明示指定)は
    # どちらも対話式メニューへ入る。
    effective_argv = list(sys.argv[1:] if argv is None else argv)

    if not effective_argv:
        return _run_interactive_menu()
    if effective_argv == ["--menu", "stop-or-restart"]:
        return _run_interactive_menu(only_stop_or_restart=True)

    args = _parse_args(effective_argv)
    port = args.port
    ipc_command, params = _build_ipc_command(args)
    return _send_command_line(ipc_command, params, port=port)


if __name__ == "__main__":
    sys.exit(main())
