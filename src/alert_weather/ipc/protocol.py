"""IPC(JSON Lines, 127.0.0.1限定)のリクエスト・レスポンス定義。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class IpcRequest:
    """1件のIPCリクエスト。"""

    command: str
    params: Dict[str, Any] = field(default_factory=dict)

    def to_line(self) -> str:
        return json.dumps({"command": self.command, "params": self.params}, ensure_ascii=False) + "\n"

    @staticmethod
    def from_line(line: str) -> IpcRequest:
        data = json.loads(line)
        return IpcRequest(command=data["command"], params=data.get("params", {}))


@dataclass(frozen=True)
class IpcResponse:
    """1件のIPCレスポンス。"""

    ok: bool
    result: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_line(self) -> str:
        payload: Dict[str, Any] = {"ok": self.ok, "result": self.result}
        if self.error is not None:
            payload["error"] = self.error
        return json.dumps(payload, ensure_ascii=False) + "\n"

    @staticmethod
    def from_line(line: str) -> IpcResponse:
        data = json.loads(line)
        return IpcResponse(ok=data["ok"], result=data.get("result", {}), error=data.get("error"))
