"""実行中インスタンスへのIPCサーバ(127.0.0.1限定)。シングルインスタンス保証を兼ねる。

ポートbindの成否で既存インスタンスの有無を判定できるため(FR-5.5)、
専用のロックファイル等は用いない。
"""

from __future__ import annotations

import logging
import socketserver
import threading
from typing import Callable, Optional

from alert_weather.ipc.protocol import IpcRequest, IpcResponse

logger = logging.getLogger(__name__)

RequestHandlerFn = Callable[[IpcRequest], IpcResponse]


class IpcServer:
    """localhost限定のJSON Lines IPCサーバ。"""

    def __init__(self, *, port: int, handle_request: RequestHandlerFn):
        self._port = port
        self._handle_request = handle_request
        self._server: Optional[socketserver.ThreadingTCPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        """サーバを起動する。ポート使用中の場合は OSError を送出する。"""
        handle_request = self._handle_request

        class _Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                line = self.rfile.readline().decode("utf-8")
                if not line.strip():
                    return
                try:
                    request = IpcRequest.from_line(line)
                    response = handle_request(request)
                except Exception as error:
                    logger.exception("IPCリクエスト処理中にエラーが発生しました")
                    response = IpcResponse(ok=False, error=str(error))
                self.wfile.write(response.to_line().encode("utf-8"))

        server = socketserver.ThreadingTCPServer(("127.0.0.1", self._port), _Handler)
        server.daemon_threads = True
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """サーバを停止する。"""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
