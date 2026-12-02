"""Exercise real HTTP framing over a disposable Unix socket."""

import json
import socket
import socketserver
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import httpx
import pytest

from weio_cli import cli


CONNECT = socket.socket.connect
BASE = "http://fixture.invalid/v1"
DELTA = b'data: {"choices":[{"delta":{"content":"fixture response"}}]}\n\n'
DONE = b"data: [DONE]\n\n"


@pytest.mark.skipif(not hasattr(socketserver, "UnixStreamServer"), reason="Unix sockets are unavailable")
@pytest.mark.parametrize("status,chunked,body,exit_code,expected_output,expected_error", [
    (200, False, DELTA + DONE, 0, "fixture response\n", ""),
    (200, True, DELTA, 1, "fixture response", "Check the request outcome before retrying."),
    (307, False, DELTA + DONE, 1, "", "Unexpected completion status (307)"),
], ids=["complete", "chunked-disconnect", "redirect"])
def test_cli_uses_http_transport_without_resending(
    monkeypatch, capsys, status, chunked, body, exit_code, expected_output, expected_error
):
    requests = []

    class Gateway(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.connection.settimeout(2.0)
            request_body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((self.path, self.headers["Authorization"], json.loads(request_body)))
            self.send_response(status)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            if status == 307:
                self.send_header("Location", "https://redirect.example.test/v1/chat/completions")
            if chunked:
                self.send_header("Transfer-Encoding", "chunked")
            else:
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if chunked:
                # Deliver one valid chunk, then close before the zero-length chunk.
                self.wfile.write(f"{len(body):x}\r\n".encode("ascii") + body + b"\r\n")
            else:
                self.wfile.write(body)

        def log_message(self, *args):
            pass

    with TemporaryDirectory(prefix="weio-http-") as directory:
        address = str(Path(directory) / "gateway.sock")

        def connect_fixture(sock, target):
            assert sock.family == socket.AF_UNIX and target == address
            return CONNECT(sock, target)

        monkeypatch.setattr(socket.socket, "connect", connect_fixture)
        with socketserver.UnixStreamServer(address, Gateway) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                with httpx.Client(transport=httpx.HTTPTransport(uds=address), trust_env=False) as client:
                    monkeypatch.setattr(httpx, "stream", client.stream)
                    command = ["ask", "wire fixture", "--base", BASE, "--key", "unix-fixture-key",
                               "--model", "low", "--max-tokens", "8"]
                    assert cli.main(command) == exit_code
            finally:
                server.shutdown()
                thread.join()

    output = capsys.readouterr()
    assert output.out == expected_output
    if expected_error:
        assert expected_error in output.err
    else:
        assert output.err == ""
    assert "unix-fixture-key" not in output.out + output.err
    (path, authorization, payload), = requests
    assert path == "/v1/chat/completions"
    assert authorization == "Bearer unix-fixture-key"
    assert payload == {
        "model": "low",
        "messages": [{"role": "user", "content": "wire fixture"}],
        "max_tokens": 8,
        "temperature": 0.7,
        "stream": True,
    }
