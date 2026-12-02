"""Exercise r10 authentication and rate-limit responses through CLI entry points."""

import httpx
import pytest

import check_v1_readonly
from weio_cli import cli, config, tui, updater


BASE = "https://gateway.example.test/v1"
KEY = "bearer-fixture"
PRIVATE = "private fixture response"
MODELS = {"object": "list", "data": [{"id": "auto"}]}
AGENTS = {"data": [{"name": "fixture", "id": "fixture"}]}
LEDGER = {"success": True, "data": {}}


def refusal(status, retry_after="17"):
    return httpx.Response(status, headers={"Retry-After": retry_after}, text=PRIVATE)


def check_message(capsys, status, *, auth_hint="Check your API key.", rate_service="Gateway"):
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert f"({status})" in output
    assert (auth_hint if status == 401 else f"{rate_service} Retry-After: 17 seconds.") in output
    assert KEY not in output and PRIVATE not in output and "Traceback" not in output
    return output


# The final path returns the refusal. Prefix paths return only the minimum valid
# reply required to prove the CLI got to that particular network boundary.
@pytest.mark.parametrize("status", [401, 429])
@pytest.mark.parametrize("argv,prefix,refused", [
    (["models"], [], ("GET", "/v1/models")),
    (["ping"], [], ("GET", "/v1/models")),
    (["usage"], [], ("GET", "/v1/usage")),
    (["whoami"], [], ("GET", "/v1/usage")),
    (["ask", "fixture", "--no-stream"], [], ("POST", "/v1/chat/completions")),
    (["ask", "fixture"], [], ("POST", "/v1/chat/completions")),
    (["chat"], [], ("POST", "/v1/chat/completions")),
    (["ledger"], [], ("GET", "/api/public/ledger/rollup")),
    (["ledger"], [("/api/public/ledger/rollup", LEDGER)], ("GET", "/api/public/ledger")),
    (["agent", "list"], [], ("GET", "/v1/agents")),
    (["agent", "run", "fixture"], [], ("POST", "/v1/agents/fixture/run")),
    (["agent", "run", "fixture", "--local"], [], ("GET", "/v1/agents")),
    (["agent", "run", "fixture", "--local"], [("/v1/agents", AGENTS)], ("GET", "/v1")),
    (["code", "fixture"], [], ("GET", "/v1")),
    (["fixture"], [], ("GET", "/v1")),
    (["code", "fixture"], [("/v1", {"tool_calling": False})], ("POST", "/v1/chat/completions")),
    (["code", "fixture"], [("/v1", {"tool_calling": True})], ("POST", "/v1/chat/completions")),
    (["tui"], [], ("GET", "/v1/models")),
    (["tui"], [("/v1/models", MODELS)], ("GET", "/v1")),
    (["tui"], [("/v1/models", MODELS), ("/v1", {"tool_calling": True})], ("POST", "/v1/chat/completions")),
])
def test_gateway_commands_report_refusal_without_replay(
    mock_gateway, monkeypatch, tmp_path, capsys, status, argv, prefix, refused,
):
    expected = [("GET", path) for path, _ in prefix] + [refused]
    responses = iter([httpx.Response(200, json=body) for _, body in prefix] + [refusal(status)])
    requests = mock_gateway(lambda _: next(responses))
    monkeypatch.chdir(tmp_path)
    inputs = iter(["fixture", "exit"])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))
    tui_inputs = iter(["fixture", "/exit"])
    monkeypatch.setattr(tui.AgentTUI, "_read", lambda _: next(tui_inputs))

    assert cli.main([*argv, "--base", BASE, "--key", KEY]) == 1
    check_message(capsys, status)
    assert [(request.method, request.url.path) for request in requests] == expected
    assert all(request.headers["authorization"] == "Bearer " + KEY for request in requests)


@pytest.mark.parametrize("status", [401, 429])
@pytest.mark.parametrize("command", ["chat", "tui"])
def test_interactive_ledger_failure_sets_exit_status(mock_gateway, monkeypatch, capsys, command, status):
    prefix = [httpx.Response(200, json=MODELS), httpx.Response(200, json={"tool_calling": True})] if command == "tui" else []
    responses = iter(prefix + [refusal(status)])
    requests = mock_gateway(lambda _: next(responses))
    inputs = iter(["/ledger", "exit"])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))
    tui_inputs = iter(["/ledger", "/exit"])
    monkeypatch.setattr(tui.AgentTUI, "_read", lambda _: next(tui_inputs))

    assert cli.main([command, "--base", BASE, "--key", KEY]) == 1
    check_message(capsys, status)
    assert [request.url.path for request in requests] == (
        ["/v1/models", "/v1"] if command == "tui" else []
    ) + ["/api/public/ledger/rollup"]


@pytest.mark.parametrize("status", [401, 429])
@pytest.mark.parametrize("endpoint", ["/v1/models", "/v1/usage"])
def test_login_refusal_keeps_saved_credentials(mock_gateway, capsys, status, endpoint):
    saved = config.save(key="saved-key-fixture", base=BASE, account_email="saved@example.test")
    original = saved.read_bytes()
    routes = [endpoint] if endpoint.endswith("/models") else ["/v1/models", endpoint]
    responses = iter([httpx.Response(200, json=MODELS)] * (len(routes) - 1) + [refusal(status)])
    requests = mock_gateway(lambda _: next(responses))

    assert cli.main(["login", "--api-key", KEY, "--base", BASE]) == 1
    assert "Existing saved credentials were not changed" in check_message(capsys, status)
    assert [request.url.path for request in requests] == routes
    assert saved.read_bytes() == original


@pytest.mark.parametrize("status", [401, 429])
def test_explicit_update_reports_index_refusal(mock_gateway, monkeypatch, capsys, status):
    monkeypatch.delenv("WEIO_NO_UPDATE_CHECK")
    monkeypatch.setattr(updater, "self_update", lambda: pytest.fail("pip ran after index refusal"))
    requests = mock_gateway(lambda _: refusal(status))

    assert cli.main(["update"]) == 1
    output = check_message(capsys, status, auth_hint="Check the configured update index", rate_service="Package index")
    assert "up to date" not in output
    request, = requests
    assert (request.method, str(request.url)) == ("GET", updater.INDEX_JSON)
    assert "authorization" not in request.headers


@pytest.mark.parametrize("status,exit_code", [(401, 0), (429, 1)])
def test_doctor_explains_unauthenticated_r10_response(monkeypatch, capsys, status, exit_code):
    requests = []

    def respond(request):
        requests.append(request)
        return refusal(status)

    client = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(httpx, "Client", lambda **_: client)
    assert cli.main(["doctor", "--base", BASE, "--key", KEY]) == exit_code
    output = capsys.readouterr().out
    assert f"HTTP {status}, unauthenticated probe" in output
    assert ("API key required." if status == 401 else "Gateway Retry-After: 17 seconds.") in output
    assert KEY not in output and PRIVATE not in output
    request, = requests
    assert (request.method, str(request.url)) == ("GET", BASE)
    assert "authorization" not in request.headers


@pytest.mark.parametrize("status,expected", [(200, 1), (302, 1), (401, 0), (429, 0), (503, 1)])
def test_r10_public_probe_checks_one_unauthenticated_status(monkeypatch, capsys, status, expected):
    requests = []
    closed = []

    class StatusOnlyBody(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("The discovery status check attempted to read a response body")

        def close(self):
            closed.append(True)

    def respond(request):
        requests.append(request)
        return httpx.Response(status, stream=StatusOnlyBody(),
                              headers={"Location": "https://elsewhere.example.test/v1"})

    client = httpx.Client(
        transport=httpx.MockTransport(respond), auth=("ignored", "ignored"),
        headers={"Cookie": "session=ignored"}, follow_redirects=True,
    )
    monkeypatch.setattr(httpx, "Client", lambda **_: client)
    assert check_v1_readonly.main(["--r10-discovery"]) == expected
    request, = requests
    assert (request.method, str(request.url), request.content) == ("GET", check_v1_readonly.PUBLIC_DISCOVERY, b"")
    assert "authorization" not in request.headers and "cookie" not in request.headers
    assert closed == [True]
    output = capsys.readouterr().out
    assert output.startswith("PASS" if expected == 0 else "FAIL")
    assert f"anonymous GET /v1 HTTP {status}" in output
