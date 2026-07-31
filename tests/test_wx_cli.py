"""wx_cli の対話式メニュー(questionary)・サブコマンド分岐のテスト。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from alert_weather.apps import wx_cli
from alert_weather.ipc.client import IpcConnectionError
from alert_weather.ipc.protocol import IpcResponse


class _FakeSendCommand:
    """send_command の呼び出し履歴を記録し、固定レスポンスを返すフェイク。"""

    def __init__(self, response: Optional[IpcResponse] = None, *, raises: Optional[Exception] = None):
        self.response = response if response is not None else IpcResponse(ok=True, result={})
        self.raises = raises
        self.calls: List[Dict[str, Any]] = []

    def __call__(self, port, command, params=None, *, timeout_sec=5.0):
        self.calls.append({"port": port, "command": command, "params": params or {}, "timeout_sec": timeout_sec})
        if self.raises is not None:
            raise self.raises
        return self.response


class _FakeAnswer:
    """questionary.select/text/confirm(...) が返すオブジェクトの代替。.ask() のみ持つ。"""

    def __init__(self, value: Any):
        self._value = value

    def ask(self) -> Any:
        return self._value


@pytest.fixture(autouse=True)
def _stub_default_port(monkeypatch):
    # メニュー/argparse経路のどちらも _default_port() を経由しうるが、
    # config.yaml の実ファイル読込は本テストの関心事ではないため固定値に差し替える。
    monkeypatch.setattr(wx_cli, "_default_port", lambda: 58210)


def _stub_questionary_answers(monkeypatch, answers: List[Any]) -> None:
    """questionary.select/text/confirm の呼び出し順に answers を1つずつ返すようにする。

    Ctrl+C相当(キャンセル)を模したい場合は None を answers に入れる
    (実装側は .ask() が None を返すと _MenuCancelled を送出する)。
    """
    it = iter(answers)

    def _fake_prompt(*args, **kwargs):
        return _FakeAnswer(next(it))

    monkeypatch.setattr(wx_cli.questionary, "select", _fake_prompt)
    monkeypatch.setattr(wx_cli.questionary, "text", _fake_prompt)
    monkeypatch.setattr(wx_cli.questionary, "confirm", _fake_prompt)


def test_main_with_no_args_enters_menu_and_dispatches_status(monkeypatch):
    fake = _FakeSendCommand(IpcResponse(ok=True, result={}))
    monkeypatch.setattr(wx_cli, "send_command", fake)
    # status は非破壊コマンドなのでメニューに戻る。詳細表示は求めず(False)、2回目の選択で終了する。
    _stub_questionary_answers(monkeypatch, ["status", False, wx_cli._EXIT])

    exit_code = wx_cli.main([])

    assert exit_code == 0
    assert fake.calls == [{"port": 58210, "command": "status", "params": {}, "timeout_sec": 5.0}]


def test_menu_loops_after_non_destructive_command_until_exit_chosen(monkeypatch):
    fake = _FakeSendCommand(IpcResponse(ok=True, result={}))
    monkeypatch.setattr(wx_cli, "send_command", fake)
    # status を2回選んでからメニューを終了する(いずれも詳細表示は求めない)。
    _stub_questionary_answers(monkeypatch, ["status", False, "status", False, wx_cli._EXIT])

    exit_code = wx_cli.main([])

    assert exit_code == 0
    assert len(fake.calls) == 2
    assert all(call["command"] == "status" for call in fake.calls)


def test_menu_status_shows_detail_when_confirmed(monkeypatch, capsys):
    fake = _FakeSendCommand(
        IpcResponse(
            ok=True,
            result={
                "location": {"lat": 35.7, "lon": 139.8},
                "countdown_state": {"kind": "idle"},
                "thunder_active": False,
                "rain_monitor_ok": True,
                "event_log": [{"timestamp": "2026-07-14T03:00:00+00:00", "text": "テスト通知"}],
                "source_statuses": {
                    "nowcast": {"ok": True, "last_success": "2026-07-14T03:00:00+00:00", "last_attempt": "2026-07-14T03:00:00+00:00"}
                },
            },
        )
    )
    monkeypatch.setattr(wx_cli, "send_command", fake)
    _stub_questionary_answers(monkeypatch, ["status", True, wx_cli._EXIT])

    exit_code = wx_cli.main([])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "テスト通知" in out
    assert "データ源 稼働状況(詳細)" in out


def test_menu_exits_immediately_after_stop_without_returning_to_menu(monkeypatch):
    fake = _FakeSendCommand()
    monkeypatch.setattr(wx_cli, "send_command", fake)
    # stop実行後にメニューへ戻らないなら、後続の answers は消費されないはず。
    _stub_questionary_answers(monkeypatch, ["stop", True])

    exit_code = wx_cli.main([])

    assert exit_code == 0
    assert fake.calls == [{"port": 58210, "command": "stop", "params": {}, "timeout_sec": 5.0}]


def test_menu_returns_to_menu_after_stop_cancelled_by_confirmation(monkeypatch):
    fake = _FakeSendCommand()
    monkeypatch.setattr(wx_cli, "send_command", fake)
    # stopの確認プロンプトで「いいえ」を選んだ場合は何も送信されず、メニューに戻る。
    _stub_questionary_answers(monkeypatch, ["stop", False, wx_cli._EXIT])

    exit_code = wx_cli.main([])

    assert exit_code == 0
    assert fake.calls == []


def test_menu_exit_choice_sends_nothing(monkeypatch):
    fake = _FakeSendCommand()
    monkeypatch.setattr(wx_cli, "send_command", fake)
    _stub_questionary_answers(monkeypatch, [wx_cli._EXIT])

    exit_code = wx_cli.main([])

    assert exit_code == 0
    assert fake.calls == []


def test_menu_cancelled_at_top_level_sends_nothing(monkeypatch):
    fake = _FakeSendCommand()
    monkeypatch.setattr(wx_cli, "send_command", fake)
    _stub_questionary_answers(monkeypatch, [None])  # Ctrl+C相当

    exit_code = wx_cli.main([])

    assert exit_code == 0
    assert fake.calls == []


def test_menu_stop_requires_confirmation_and_aborts_on_no(monkeypatch):
    fake = _FakeSendCommand()
    monkeypatch.setattr(wx_cli, "send_command", fake)
    _stub_questionary_answers(monkeypatch, ["stop", False, wx_cli._EXIT])

    exit_code = wx_cli.main([])

    assert exit_code == 0
    assert fake.calls == []


def test_menu_stop_confirmed_sends_stop_command(monkeypatch):
    fake = _FakeSendCommand()
    monkeypatch.setattr(wx_cli, "send_command", fake)
    _stub_questionary_answers(monkeypatch, ["stop", True])

    exit_code = wx_cli.main([])

    assert exit_code == 0
    assert fake.calls == [{"port": 58210, "command": "stop", "params": {}, "timeout_sec": 5.0}]


def test_menu_restart_confirmed_sends_restart_with_extended_timeout(monkeypatch):
    fake = _FakeSendCommand()
    monkeypatch.setattr(wx_cli, "send_command", fake)
    _stub_questionary_answers(monkeypatch, ["restart", True])

    exit_code = wx_cli.main([])

    assert exit_code == 0
    assert len(fake.calls) == 1
    assert fake.calls[0]["command"] == "restart"
    assert fake.calls[0]["timeout_sec"] == wx_cli._HALFDAY_COMMAND_TIMEOUT_SEC


def test_menu_set_location_prompts_lat_lon(monkeypatch):
    fake = _FakeSendCommand()
    monkeypatch.setattr(wx_cli, "send_command", fake)
    _stub_questionary_answers(monkeypatch, ["set-location", "35.7", "139.8", wx_cli._EXIT])

    exit_code = wx_cli.main([])

    assert exit_code == 0
    assert fake.calls == [
        {"port": 58210, "command": "set_location", "params": {"lat": 35.7, "lon": 139.8}, "timeout_sec": 5.0}
    ]


def test_menu_simulate_countdown_prompts_stage_minutes(monkeypatch):
    fake = _FakeSendCommand()
    monkeypatch.setattr(wx_cli, "send_command", fake)
    _stub_questionary_answers(monkeypatch, ["simulate", "countdown", "30", wx_cli._EXIT])

    exit_code = wx_cli.main([])

    assert exit_code == 0
    assert fake.calls == [
        {
            "port": 58210,
            "command": "simulate",
            "params": {"target": "countdown", "stage_minutes": 30},
            "timeout_sec": wx_cli._HALFDAY_COMMAND_TIMEOUT_SEC,
        }
    ]


def test_only_stop_or_restart_menu_hides_other_commands(monkeypatch):
    fake = _FakeSendCommand()
    monkeypatch.setattr(wx_cli, "send_command", fake)
    _stub_questionary_answers(monkeypatch, ["restart", True])

    exit_code = wx_cli.main(["--menu", "stop-or-restart"])

    assert exit_code == 0
    assert fake.calls == [{"port": 58210, "command": "restart", "params": {}, "timeout_sec": wx_cli._HALFDAY_COMMAND_TIMEOUT_SEC}]


def test_restart_subcommand_dispatches_via_argparse(monkeypatch):
    fake = _FakeSendCommand()
    monkeypatch.setattr(wx_cli, "send_command", fake)

    exit_code = wx_cli.main(["restart"])

    assert exit_code == 0
    assert fake.calls == [{"port": 58210, "command": "restart", "params": {}, "timeout_sec": wx_cli._HALFDAY_COMMAND_TIMEOUT_SEC}]


def test_toggle_launches_app_when_not_running(monkeypatch):
    fake = _FakeSendCommand(raises=IpcConnectionError("no instance"))
    monkeypatch.setattr(wx_cli, "send_command", fake)
    launched = []
    monkeypatch.setattr(wx_cli, "_launch_app_detached", lambda: launched.append(True))

    exit_code = wx_cli.main(["toggle"])

    assert exit_code == 0
    assert launched == [True]


def test_stop_connection_error_does_not_launch_app(monkeypatch):
    fake = _FakeSendCommand(raises=IpcConnectionError("no instance"))
    monkeypatch.setattr(wx_cli, "send_command", fake)
    launched = []
    monkeypatch.setattr(wx_cli, "_launch_app_detached", lambda: launched.append(True))

    exit_code = wx_cli.main(["stop"])

    assert exit_code == 1
    assert launched == []
