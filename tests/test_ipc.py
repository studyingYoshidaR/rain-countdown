import socket

import pytest

from alert_weather.ipc.client import IpcConnectionError, is_instance_running, send_command
from alert_weather.ipc.protocol import IpcRequest, IpcResponse
from alert_weather.ipc.server import IpcServer


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def running_server():
    port = _free_port()

    def handle_request(request: IpcRequest) -> IpcResponse:
        if request.command == "status":
            return IpcResponse(ok=True, result={"state": "idle"})
        if request.command == "echo":
            return IpcResponse(ok=True, result=request.params)
        if request.command == "boom":
            raise ValueError("boom")
        return IpcResponse(ok=False, error=f"unknown command: {request.command}")

    server = IpcServer(port=port, handle_request=handle_request)
    server.start()
    try:
        yield port
    finally:
        server.stop()


def test_status_command_round_trip(running_server):
    response = send_command(running_server, "status")
    assert response.ok is True
    assert response.result == {"state": "idle"}


def test_echo_command_returns_params(running_server):
    response = send_command(running_server, "echo", {"lat": 35.7, "lon": 139.9})
    assert response.ok is True
    assert response.result == {"lat": 35.7, "lon": 139.9}


def test_unknown_command_returns_error(running_server):
    response = send_command(running_server, "does_not_exist")
    assert response.ok is False
    assert "does_not_exist" in response.error


def test_handler_exception_is_converted_to_error_response(running_server):
    response = send_command(running_server, "boom")
    assert response.ok is False
    assert "boom" in response.error


def test_is_instance_running_true_when_server_up(running_server):
    assert is_instance_running(running_server) is True


def test_is_instance_running_false_when_nothing_listening():
    unused_port = _free_port()
    assert is_instance_running(unused_port) is False


def test_second_server_on_same_port_raises_oserror(running_server):
    with pytest.raises(OSError):
        IpcServer(port=running_server, handle_request=lambda r: IpcResponse(ok=True)).start()


def test_send_command_raises_connection_error_when_nothing_listening():
    unused_port = _free_port()
    with pytest.raises(IpcConnectionError):
        send_command(unused_port, "status", timeout_sec=1.0)
