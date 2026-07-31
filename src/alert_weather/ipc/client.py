"""実行中インスタンスへIPCコマンドを送信するクライアント。CLI・ショートカットから使う。"""

from __future__ import annotations

import socket
from typing import Any, Dict, Optional

from alert_weather.ipc.protocol import IpcRequest, IpcResponse

_DEFAULT_TIMEOUT_SEC = 5.0


class IpcConnectionError(Exception):
    """実行中インスタンスへ接続できなかったことを表す。"""


def send_command(
    port: int,
    command: str,
    params: Optional[Dict[str, Any]] = None,
    *,
    timeout_sec: float = _DEFAULT_TIMEOUT_SEC,
) -> IpcResponse:
    """実行中インスタンスへ1コマンドを送信し、応答を返す。"""
    request = IpcRequest(command=command, params=params or {})
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout_sec) as sock:
            sock.sendall(request.to_line().encode("utf-8"))
            sock.shutdown(socket.SHUT_WR)
            response_bytes = _read_all(sock)
    except OSError as error:
        raise IpcConnectionError(f"failed to connect to instance on port {port}: {error}") from error

    return IpcResponse.from_line(response_bytes.decode("utf-8"))


def is_instance_running(port: int) -> bool:
    """実行中インスタンスが応答するかを確認する。"""
    try:
        send_command(port, "status", timeout_sec=2.0)
        return True
    except IpcConnectionError:
        return False


def _read_all(sock: socket.socket) -> bytes:
    chunks = []
    while True:
        chunk = sock.recv(4096)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)
