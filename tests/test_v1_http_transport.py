"""Exercise real HTTP framing over a disposable Unix socket."""

import errno
import json
import os
import socket
import socketserver
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace

import httpx
import pytest

from weio_cli import cli, config, device_login
from v1_contract_fixture import FIXTURE_BEARER, read_response


pytestmark = pytest.mark.skipif(
    os.name != "posix" or not hasattr(socketserver, "UnixStreamServer"),
    reason="IP-free HTTP framing fixtures use POSIX Unix sockets",
)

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
                    original_client = httpx.Client

                    def device_client(**options):
                        return original_client(transport=httpx.HTTPTransport(uds=address), **options)

                    local.setattr(httpx, "Client", device_client)
                    local.setattr(httpx, "get", client.get)
                    local.setattr(httpx, "post", client.post)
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


@pytest.mark.parametrize("status,headers,message", [
    (401, {}, "Authentication failed (401). Check your API key."),
    (403, {}, "Access refused (403). Check your key scope"),
    (404, {}, "Check the model ID with `weio models`"),
    (429, {"Retry-After": "017"}, "Gateway Retry-After: 17 seconds."),
    (429, {"Retry-After": "Wed, 02 Dec 2026 10:30:00 GMT"}, "Gateway Retry-After: 2026-12-02 10:30:00 UTC."),
    (429, {"Retry-After": "private fixture value"}, "rate limit or usage quota"),
    (500, {}, "Gateway error (500). Check the request outcome before retrying."),
    (503, {}, "Gateway unavailable (503). Check the request outcome before retrying."),
])
def test_ask_http_failure_messages_over_local_http(monkeypatch, capsys, status, headers, message):
    def respond(*_):
        return httpx.Response(status, headers=headers, json={"error": {"message": "private fixture body"}})

    with http_gateway(monkeypatch, respond) as requests:
        assert cli.main(["ask", "fixture", "--base", BASE, "--key", "request-fixture", "--no-stream"]) == 1
    output = capsys.readouterr()
    assert output.out == "" and message in output.err
    assert all(text not in output.err for text in ("private fixture", "request-fixture", "Traceback"))
    (method, path, authorization, _), = requests
    assert (method, path, authorization) == ("POST", "/v1/chat/completions", "Bearer request-fixture")


@pytest.mark.parametrize("key", [None, "fixture key", "fixture\nnested", "fixture-\u2603"])
def test_ask_refuses_missing_or_malformed_credentials_locally(monkeypatch, capsys, key):
    command = ["ask", "fixture", "--base", BASE, "--no-stream"]
    if key is not None:
        command.extend(["--key", key])
    with http_gateway(monkeypatch, lambda *_: httpx.Response(401)) as requests:
        assert cli.main(command) == 2
    output = capsys.readouterr()
    expected = "No API key." if key is None else "Invalid API key format."
    assert output.out == "" and expected in output.err
    assert "Traceback" not in output.err and "fixture" not in output.err
    assert requests == []


@pytest.mark.parametrize("body", [b"not JSON", b'{"choices":[{"message":'])
def test_ask_rejects_malformed_json_over_local_http(monkeypatch, capsys, body):
    def respond(*_):
        return httpx.Response(200, headers={"Content-Type": "application/json"}, content=body)

    with http_gateway(monkeypatch, respond) as requests:
        assert cli.main(["ask", "fixture", "--base", BASE, "--key", "request-fixture", "--no-stream"]) == 1
    output = capsys.readouterr()
    assert output.out == "" and "Unexpected response shape." in output.err
    assert "Traceback" not in output.err and body.decode() not in output.err
    assert len(requests) == 1


@pytest.mark.parametrize("underlying,message", [
    (OSError(errno.ENETDOWN, "private fixture detail"), "The local network is unavailable."),
    (socket.gaierror(socket.EAI_NONAME, "private fixture detail"), "Could not resolve the gateway hostname."),
    (None, "Gateway request timed out."),
])
def test_ask_reports_connection_failures_without_private_details(mock_gateway, capsys, underlying, message):
    def respond(request):
        if underlying is not None:
            raise httpx.ConnectError("private fixture detail", request=request) from underlying
        raise httpx.ReadTimeout("private fixture detail", request=request)

    requests = mock_gateway(respond)
    assert cli.main(["ask", "fixture", "--base", BASE, "--key", "request-fixture", "--no-stream"]) == 1
    output = capsys.readouterr()
    assert output.out == "" and message in output.err
    assert ("Check the request outcome before retrying." in output.err) is (underlying is None)
    assert "private fixture detail" not in output.err
    assert len(requests) == 1


def test_interactive_ctrl_c_reports_interruption(monkeypatch, capsys):
    def interrupt(_prompt):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupt)
    with http_gateway(monkeypatch, lambda *_: pytest.fail("interrupted chat reached HTTP")) as requests:
        assert cli.main(["chat", "--base", BASE, "--key", "request-fixture"]) == 130
    assert requests == []
    assert capsys.readouterr().err == "Interrupted.\n"


@pytest.mark.parametrize("recover", [False, True], ids=["exit-after-failure", "recover"])
@pytest.mark.parametrize("status", [200, 401], ids=["incomplete-stream", "auth-refusal"])
def test_interactive_chat_keeps_only_completed_turns(monkeypatch, capsys, recover, status):
    first = {"role": "user", "content": "first fixture question"}
    failed = {"role": "user", "content": "failed fixture question"}
    followup = {"role": "user", "content": "fresh fixture question"}
    first_answer = {"role": "assistant", "content": "fixture response"}
    interrupted = DELTA.replace(b"fixture response", b"partial fixture")
    complete = httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=DELTA + DONE)
    failure = (
        httpx.Response(status, headers={"Content-Type": "text/event-stream"}, content=interrupted)
        if status == 200 else httpx.Response(status, json={"error": {"message": "private fixture refusal"}})
    )
    prompts = iter([first["content"], failed["content"], *([followup["content"]] if recover else []), "", "exit"])
    responses = iter([complete, failure, *([complete] if recover else [])])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(prompts))

    with http_gateway(monkeypatch, lambda *_: next(responses)) as requests:
        command = ["chat", "--base", BASE, "--key", "interactive-fixture-key", "--model", "mid", "--max-tokens", "8"]
        assert cli.main(command) == (0 if recover else 1)

    messages = [[first], [first, first_answer, failed]]
    if recover:
        messages.append([first, first_answer, followup])
    assert len(requests) == len(messages)
    for (method, path, authorization, body), history in zip(requests, messages):
        assert (method, path, authorization) == ("POST", "/v1/chat/completions", "Bearer interactive-fixture-key")
        assert json.loads(body) == {
            "model": "mid", "messages": history, "max_tokens": 8, "temperature": 0.7, "stream": True,
        }
    output = capsys.readouterr()
    assert ("partial fixture" in output.out) == (status == 200)
    expected_error = "Check the request outcome before retrying." if status == 200 else "Authentication failed (401)."
    assert output.err.count(expected_error) == 1
    assert "private fixture refusal" not in output.err + output.out
    assert "interactive-fixture-key" not in output.err + output.out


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


@pytest.mark.parametrize("protected_root,discovery_status", [(False, 200), (True, 401)])
def test_anonymous_v1_contract_and_cli_401(monkeypatch, capsys, protected_root, discovery_status):
    def respond(method, path, authorization, body):
        assert method == "GET" and not body
        status, payload = read_response(path, authorization, protected_root=protected_root)
        return httpx.Response(status, json=payload)

    with http_gateway(monkeypatch, respond) as requests:
        assert httpx.get(BASE).status_code == discovery_status
        assert httpx.get(BASE + "/models").status_code == 401
        assert cli.main(["models", "--base", BASE]) == 1
        assert "No API key. Run `weio login`" in capsys.readouterr().err
        assert len(requests) == 2

        refused = "refused-fixture"
        assert cli.main(["models", "--base", BASE, "--key", refused]) == 1
        output = capsys.readouterr()
        assert output.out == ""
        assert "Authentication failed (401). Check your API key." in output.err
        assert "Fixture gateway refused the bearer" not in output.err + output.out
        assert refused not in output.err + output.out

        assert cli.main(["models", "--base", BASE, "--key", FIXTURE_BEARER]) == 0
        assert capsys.readouterr().out == "auto\n"

    assert requests == [
        ("GET", "/v1", None, b""),
        ("GET", "/v1/models", None, b""),
        ("GET", "/v1/models", f"Bearer {refused}", b""),
        ("GET", "/v1/models", f"Bearer {FIXTURE_BEARER}", b""),
    ]


@pytest.mark.parametrize("models_status,usage_status,approval_delay", [
    (200, 200, 0), (401, 200, 0), (200, 403, 0), (200, 503, 0),
    (None, None, 1), (None, None, 2),
], ids=["verified", "models-401", "usage-403", "usage-503", "at-deadline", "after-deadline"])
def test_device_login_verifies_issued_key_before_saving(
    monkeypatch, capsys, models_status, usage_status, approval_delay
):
    origin = "http://127.0.0.1:8913"
    key = "weio_sk_" + "B" * 43
    device_code = "weio_dc_" + "A" * 43
    start = "/api/public/cli/device/start"
    poll = "/api/public/cli/device/poll"
    now = [0.0]
    pending = True
    path = config.save(key="previous-fixture", source="api_key", account_email="previous@example.test")
    before = path.read_bytes()

    def sleep(delay):
        now[0] += delay

    monkeypatch.setenv("WEIO_DEVICE_TEST_LOOPBACK", "1")
    monkeypatch.setattr(device_login, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=sleep))
    monkeypatch.setattr(device_login.webbrowser, "open", lambda *_: pytest.fail("browser launch requested"))

    def respond(_method, route, authorization, _body):
        nonlocal pending
        assert path.read_bytes() == before
        if route == start:
            return httpx.Response(200, json={"success": True, "data": {
                "device_code": device_code, "user_code": "ABCD-2345", "verification_uri": origin + "/cli/device",
                "expires_in": 11, "interval": 5, "key_type": "cli_agent", "scopes": device_login.SCOPES,
            }})
        if route == poll:
            if pending:
                pending = False
                return httpx.Response(202, json={"error": "authorization_pending", "data": {}})
            now[0] += approval_delay
            return httpx.Response(200, json={"success": True, "data": {
                "status": "approved", "key": key, "key_type": "cli_agent", "scopes": device_login.SCOPES,
            }})
        assert authorization == f"Bearer {key}"
        if route == "/v1/models":
            return httpx.Response(models_status, json={"object": "list", "data": [{"id": "auto"}]})
        assert route == "/v1/usage"
        return httpx.Response(usage_status, json={"email": "approved@example.test", "tier": "solo"})

    success = models_status == usage_status == 200
    with http_gateway(monkeypatch, respond) as requests:
        assert cli.main(["login", "--device", "--no-browser", "--base", origin + "/v1"]) == (0 if success else 1)

    expected = [("POST", start), ("POST", poll), ("POST", poll)]
    if models_status is not None:
        expected.append(("GET", "/v1/models"))
    if models_status == 200:
        expected.append(("GET", "/v1/usage"))
    assert [(method, route) for method, route, _, _ in requests] == expected
    assert all(authorization is None for _, _, authorization, _ in requests[:3])
    assert all(json.loads(body) == {"device_code": device_code} for _, _, _, body in requests[1:3])
    output = capsys.readouterr()
    assert key not in output.out + output.err and device_code not in output.out + output.err
    if success:
        saved = json.loads(path.read_bytes())
        assert saved["api_key"] == key and saved["key_source"] == "device"
        assert saved["account_email"] == "approved@example.test"
        assert (path.stat().st_mode & 0o777) == 0o600
        assert "revoke the unused" not in output.err
    else:
        assert path.read_bytes() == before
        assert "revoke the unused “Weio CLI (device code)” key" in output.err
        if models_status is None:
            assert "approval arrived at or after the sign-in deadline" in output.err


@pytest.mark.parametrize("kind,guidance", [
    ("rate_limit_error", "back off before retrying"),
    ("insufficient_quota", "Run `weio usage`"),
])
def test_streamed_429_uses_small_json_error_over_local_http(monkeypatch, capsys, kind, guidance):
    def respond(*_):
        return httpx.Response(429, headers={"Retry-After": "18"}, json={
            "error": {"type": kind, "message": "private error detail"},
        })

    with http_gateway(monkeypatch, respond) as requests:
        assert cli.main(["ask", "fixture", "--base", BASE, "--key", "request-fixture"]) == 1

    output = capsys.readouterr()
    assert output.out == ""
    assert guidance in output.err
    assert "Gateway Retry-After: 18 seconds." in output.err
    assert "private error detail" not in output.err
    assert "request-fixture" not in output.err and "Traceback" not in output.err
    (method, path, _, _), = requests
    assert (method, path) == ("POST", "/v1/chat/completions")
