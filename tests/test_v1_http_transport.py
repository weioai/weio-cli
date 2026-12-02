"""Exercise real HTTP framing over a disposable Unix socket."""

import json
import socket
import socketserver
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import httpx
import pytest

from weio_cli import cli


pytestmark = pytest.mark.skipif(not hasattr(socketserver, "UnixStreamServer"), reason="Unix sockets are unavailable")

CONNECT = socket.socket.connect
BASE = "http://fixture.invalid/v1"
DELTA = b'data: {"choices":[{"delta":{"content":"fixture response"}}]}\n\n'
DONE = b"data: [DONE]\n\n"


@contextmanager
def http_gateway(monkeypatch, respond):
    requests = []

    class Gateway(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def serve(self):
            self.connection.settimeout(2.0)
            request_body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            request = (self.command, self.path, self.headers.get("Authorization"), request_body)
            requests.append(request)
            response = respond(*request)
            body = response.content
            self.send_response(response.status_code)
            self.send_header("Connection", "close")
            for name, value in response.headers.items():
                self.send_header(name, value)
            self.end_headers()
            if response.headers.get("Transfer-Encoding") == "chunked":
                # Deliver one valid chunk, then close before the zero-length chunk.
                self.wfile.write(f"{len(body):x}\r\n".encode("ascii") + body + b"\r\n")
            else:
                self.wfile.write(body)

        do_GET = do_POST = serve

        def log_message(self, *args):
            pass

    with TemporaryDirectory(prefix="weio-http-") as directory, monkeypatch.context() as local:
        address = str(Path(directory) / "gateway.sock")

        def connect_fixture(sock, target):
            assert sock.family == socket.AF_UNIX and target == address
            return CONNECT(sock, target)

        local.setattr(socket.socket, "connect", connect_fixture)
        with socketserver.UnixStreamServer(address, Gateway) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                with httpx.Client(transport=httpx.HTTPTransport(uds=address), trust_env=False) as client:
                    local.setattr(httpx, "get", client.get)
                    local.setattr(httpx, "stream", client.stream)
                    yield requests
            finally:
                server.shutdown()
                thread.join()


@pytest.mark.parametrize("status,extra_headers,body,exit_code,expected_output,expected_error", [
    (200, {}, DELTA + DONE, 0, "fixture response\n", ""),
    (200, {"Transfer-Encoding": "chunked"}, DELTA, 1,
     "fixture response", "Check the request outcome before retrying."),
    (307, {"Location": "https://redirect.example.test/v1/chat/completions"}, DELTA + DONE, 1,
     "", "Unexpected completion status (307)"),
], ids=["complete", "chunked-disconnect", "redirect"])
def test_cli_uses_http_transport_without_resending(
    monkeypatch, capsys, status, extra_headers, body, exit_code, expected_output, expected_error
):
    def respond(*_):
        return httpx.Response(status, headers={"Content-Type": "text/event-stream", **extra_headers}, content=body)

    with http_gateway(monkeypatch, respond) as requests:
        command = ["ask", "wire fixture", "--base", BASE, "--key", "unix-fixture-key",
                   "--model", "low", "--max-tokens", "8"]
        assert cli.main(command) == exit_code

    output = capsys.readouterr()
    assert output.out == expected_output
    if expected_error:
        assert expected_error in output.err
    else:
        assert output.err == ""
    assert "unix-fixture-key" not in output.out + output.err
    (method, path, authorization, request_body), = requests
    assert (method, path) == ("POST", "/v1/chat/completions")
    assert authorization == "Bearer unix-fixture-key"
    assert json.loads(request_body) == {
        "model": "low",
        "messages": [{"role": "user", "content": "wire fixture"}],
        "max_tokens": 8,
        "temperature": 0.7,
        "stream": True,
    }


@pytest.mark.parametrize("command,route,expected_output", [
    ("models", "/v1/models", "auto"),
    ("ping", "/v1/models", "reachable, key valid"),
    ("usage", "/v1/usage", "2 / 10 tokens  (20%)"),
    ("whoami", "/v1/usage", "account-fixture@example.test"),
])
@pytest.mark.parametrize("key,observed_status", [
    ("read-fixture", 200), ("unknown-fixture", 401), ("denied-fixture", 403),
])
def test_cli_read_endpoints_accept_only_the_allowed_bearer(
    monkeypatch, capsys, command, route, expected_output, key, observed_status
):
    responses = {
        "/v1/models": {"object": "list", "data": [{"id": "auto"}]},
        "/v1/usage": {"email": "account-fixture@example.test", "tier": "solo",
                      "daily_tokens_used": 2, "daily_token_limit": 10, "daily_tokens_remaining": 8},
    }
    sent_statuses = []

    def respond(_method, path, authorization, _body):
        status = {"Bearer read-fixture": 200, "Bearer denied-fixture": 403}.get(authorization, 401)
        sent_statuses.append(status)
        if status == 200:
            return httpx.Response(status, json=responses[path])
        return httpx.Response(status, json={"error": {"message": "private fixture refusal"}})

    with http_gateway(monkeypatch, respond) as requests:
        assert cli.main([command, "--base", BASE, "--key", key]) == (0 if observed_status == 200 else 1)
    assert requests == [("GET", route, f"Bearer {key}", b"")]
    assert sent_statuses == [observed_status]
    output = capsys.readouterr()
    assert (expected_output in output.out) is (observed_status == 200)
    assert key not in output.out + output.err
    assert "private fixture refusal" not in output.out + output.err
