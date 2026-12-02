"""Offline wire tests for CLI credential selection, routing, and failures."""
import json

import httpx
import pytest

from weio_cli import __version__, cli, config, settings


def usage_payload():
    return {
        "email": "qa-fixture@example.test",
        "tier": "solo",
        "org_name": None,
        "daily_tokens_used": 2,
        "daily_token_limit": 10,
        "daily_tokens_remaining": 8,
        "reset_at": None,
    }


@pytest.mark.parametrize(
    "layer,base,credential",
    [
        ("flag", "https://flag.example.test/v1", "flag-fixture"),
        ("environment", "https://env.example.test/v1", "env-fixture"),
        ("saved", "https://saved.example.test/v1", "saved-fixture"),
        ("default", config.DEFAULT_BASE, "env-fixture"),
    ],
)
def test_whoami_uses_configured_credentials_and_base(
    monkeypatch, mock_gateway, capsys, layer, base, credential
):
    monkeypatch.delenv("WEIO_BASE", raising=False)
    config.save(key="saved-fixture", source="api_key",
                base=None if layer == "default" else "https://saved.example.test/v1")
    command = ["whoami"]
    if layer in ("flag", "environment", "default"):
        monkeypatch.setenv("WEIO_API_KEY", "env-fixture")
    if layer in ("flag", "environment"):
        monkeypatch.setenv("WEIO_BASE", "https://env.example.test/v1")
    if layer == "flag":
        command.extend(["--key", "flag-fixture", "--base", "https://flag.example.test/v1"])

    requests = mock_gateway(lambda _: httpx.Response(200, json=usage_payload()))
    assert cli.main(command) == 0
    request, = requests
    assert (request.method, str(request.url)) == ("GET", base + "/usage")
    assert request.headers["authorization"] == f"Bearer {credential}"
    assert request.headers["user-agent"] == f"weio-cli/{__version__}"
    output = capsys.readouterr()
    assert "qa-fixture@example.test" in output.out
    assert credential not in output.out + output.err
    assert config.resolve_key_source("dummy" if layer == "flag" else None) == {
        "flag": "flag", "environment": "env", "default": "env", "saved": "api_key",
    }[layer]


def test_missing_credential_makes_no_request(mock_gateway, capsys):
    def unexpected(_):
        pytest.fail("a CLI with no credential attempted an HTTP request")

    requests = mock_gateway(unexpected)
    assert cli.main(["whoami"]) == 2
    assert "No API key" in capsys.readouterr().err
    assert requests == []


@pytest.mark.parametrize("base", [
    "https://qa.example.test:private-fixture/v1",
    "https://qa.example.test:65536/v1",
    "https:///v1",
    "ftp://qa.example.test/v1",
    "https://user:private-fixture@qa.example.test/v1",
    "https://qa.example.test/v1?token=private-fixture",
    "https://qa.example.test/v1#private-fixture",
])
def test_invalid_gateway_base_fails_before_any_request(mock_gateway, capsys, base):
    requests = mock_gateway(lambda _: pytest.fail("an invalid base reached the transport"))
    assert cli.main(["ping", "--base", base, "--key", "base-key-fixture"]) == 2
    output = capsys.readouterr()
    assert "Invalid gateway base" in output.err
    assert "private-fixture" not in output.out + output.err
    assert "base-key-fixture" not in output.out + output.err
    assert requests == []


@pytest.mark.parametrize("mode", [(), ("--loopback",), ("--no-browser",), ("--api-key", "candidate-fixture")])
def test_invalid_login_base_preserves_saved_credentials(mock_gateway, monkeypatch, capsys, mode):
    path = config.save(key="incumbent-fixture", source="api_key")
    before = path.read_bytes()

    def unexpected(*args, **kwargs):
        pytest.fail("an invalid gateway reached sign-in or transport")

    monkeypatch.setattr("weio_cli.device_login.device_login", unexpected)
    monkeypatch.setattr("weio_cli.browser_login.browser_login", unexpected)
    monkeypatch.setattr(cli, "_read_login_key", unexpected)
    requests = mock_gateway(unexpected)
    assert cli.main(["login", "--base", "https://qa.example.test:bad/v1", *mode]) == 2
    assert "Invalid gateway base" in capsys.readouterr().err
    assert path.read_bytes() == before
    assert requests == []


def test_custom_gateway_retains_prefix_and_port(mock_gateway, capsys):
    requests = mock_gateway(lambda _: httpx.Response(200, json=usage_payload()))
    base = "http://[::1]:8123/gateway/v1/"
    assert cli.main(["whoami", "--base", base, "--key", "base-key-fixture"]) == 0
    request, = requests
    assert (request.method, str(request.url)) == ("GET", base + "usage")
    assert "qa-fixture@example.test" in capsys.readouterr().out


@pytest.mark.parametrize(
    "reply,expected",
    [
        (httpx.Response(200, json={"object": "list", "data": []}), 0),
        (httpx.Response(200, text="<html>Gateway unavailable</html>"), 1),
        (httpx.Response(200, json={"success": True}), 1),
        (httpx.Response(200, json={"object": "list", "data": [], "error": {}}), 1),
        (httpx.Response(302, json={"object": "list", "data": []}), 1),
        (httpx.Response(401, json={"error": {}}), 1),
    ],
)
def test_ping_requires_the_model_registry_response(mock_gateway, capsys, reply, expected):
    requests = mock_gateway(lambda _: reply)
    base = "https://qa.example.test/v1"
    assert cli.main(["ping", "--base", base, "--key", "ping-key-fixture"]) == expected
    request, = requests
    assert (request.method, str(request.url)) == ("GET", base + "/models")
    assert request.headers["authorization"] == "Bearer ping-key-fixture"
    output = capsys.readouterr()
    assert ("reachable, key valid" in output.out.splitlines()[-1]) is (expected == 0)
    assert "ping-key-fixture" not in output.out + output.err


@pytest.mark.parametrize("command", ["models", "ping"])
@pytest.mark.parametrize("entries,expected", [
    ([], 0),
    ([{"id": "route-fixture"}, {"id": None}], 0),
    ([{"id": ""}, {"id": " \t"}], 1),
    ([{"description": "private invalid model detail"}, None], 1),
])
def test_model_registry_distinguishes_empty_from_unusable(mock_gateway, capsys, command, entries, expected):
    requests = mock_gateway(lambda _: httpx.Response(200, json={"object": "list", "data": entries}))
    base = "https://qa.example.test/v1"
    assert cli.main([command, "--base", base, "--key", "registry-key-fixture"]) == expected
    request, = requests
    assert (request.method, str(request.url)) == ("GET", base + "/models")
    output = capsys.readouterr()
    if command == "models":
        assert output.out == ("route-fixture\n" if entries and expected == 0 else "")
        assert ("Unexpected model registry response." in output.err) is (expected == 1)
    else:
        assert ("reachable, key valid" in output.out) is (expected == 0)
    assert "private invalid model detail" not in output.out + output.err
    assert "registry-key-fixture" not in output.out + output.err


@pytest.mark.parametrize("streamed", [False, True])
@pytest.mark.parametrize("model", ["auto", "low", "mid", "pro"])
def test_chat_sends_model_selection_and_scoped_bearer(mock_gateway, monkeypatch, capsys, model, streamed):
    monkeypatch.delenv("WEIO_BASE", raising=False)
    def respond(request):
        # Model the staged gateway's fallback for one requested tier.
        requested = json.loads(request.content)["model"]
        response_headers = {
            "X-Weio-Route": "standard-fallback",
            "X-Weio-Fallback-Reason": "frontier_unavailable",
            "X-Weio-Served-Model": "fixture-standard",
        } if requested == "pro" else {}
        if streamed:
            return httpx.Response(
                200, headers={**response_headers, "content-type": "text/event-stream"},
                text='data: {"choices":[{"delta":{"content":"mock output"}}]}\n\ndata: [DONE]\n\n',
            )
        return httpx.Response(
            200, headers=response_headers,
            json={"choices": [{"message": {"content": "mock output"}}], "usage": {"total_tokens": 2}},
        )

    requests = mock_gateway(respond)
    command = ["ask", "routing fixture", "--key", "chat-scoped-fixture", "--max-tokens", "8"]
    if model != "auto":
        command.extend(["--model", model])
    if not streamed:
        command.append("--no-stream")
    assert cli.main(command) == 0
    request, = requests
    assert (request.method, str(request.url)) == ("POST", config.DEFAULT_BASE + "/chat/completions")
    assert request.headers["authorization"] == "Bearer chat-scoped-fixture"
    assert request.headers["content-type"] == "application/json"
    assert request.headers["user-agent"] == f"weio-cli/{__version__}"
    assert set(request.headers).isdisjoint({
        "x-weio-compute-tier", "x-weio-route", "x-weio-fallback-reason", "x-weio-served-model",
    })
    payload = json.loads(request.content)
    assert payload["model"] == model
    assert payload["max_tokens"] == 8
    assert payload["messages"] == [{"role": "user", "content": "routing fixture"}]
    assert payload.get("stream", False) is streamed
    output = capsys.readouterr()
    assert output.out.strip() == "mock output"
    assert output.err == ""


@pytest.mark.parametrize(
    "key,expected_status", [
        ("chat-scoped-fixture", 200),
        ("documents-only-fixture", 403),
        ("unknown-fixture", 401),
    ],
)
def test_mock_gateway_uses_the_bearer_scope(mock_gateway, monkeypatch, capsys, key, expected_status):
    monkeypatch.delenv("WEIO_BASE", raising=False)
    scopes_by_bearer = {
        "Bearer chat-scoped-fixture": {"chat"},
        "Bearer documents-only-fixture": {"documents"},
    }
    statuses = []

    def respond(request):
        scopes = scopes_by_bearer.get(request.headers.get("authorization"))
        if scopes is None:
            status = 401
        elif "chat" not in scopes:
            status = 403
        else:
            status = 200
        statuses.append(status)
        if status == 200:
            return httpx.Response(200, json={"choices": [{"message": {"content": "mock reply"}}]})
        return httpx.Response(status, json={"error": {"message": "mock refusal detail"}})

    requests = mock_gateway(respond)
    result = cli.main(["ask", "scope fixture", "--key", key, "--no-stream"])
    assert statuses == [expected_status]
    request, = requests
    assert (request.method, request.url.path) == ("POST", "/v1/chat/completions")
    output = capsys.readouterr()
    assert key not in output.out + output.err
    if expected_status == 200:
        assert result == 0
        assert output.out.strip() == "mock reply"
    else:
        assert result == 1
        assert str(expected_status) in output.err
        assert "mock refusal detail" not in output.err


@pytest.mark.parametrize("status", [401, 403, 429, 503])
def test_chat_failure_is_sanitized_and_never_retried(mock_gateway, monkeypatch, capsys, status):
    monkeypatch.delenv("WEIO_BASE", raising=False)
    requests = mock_gateway(lambda _: httpx.Response(
        status, json={"error": {"message": "private upstream fixture detail"}}
    ))
    assert cli.main(["ask", "fixture", "--key", "documents-only-fixture", "--no-stream"]) == 1
    request, = requests
    assert (request.method, request.url.path) == ("POST", "/v1/chat/completions")
    assert request.headers["authorization"] == "Bearer documents-only-fixture"
    output = capsys.readouterr()
    assert str(status) in output.err
    assert "private upstream fixture detail" not in output.err
    assert "documents-only-fixture" not in output.out + output.err


@pytest.mark.parametrize("status", [401, 403, 503])
def test_login_usage_failure_preserves_the_previous_saved_identity(
    monkeypatch, mock_gateway, capsys, status
):
    monkeypatch.delenv("WEIO_BASE", raising=False)
    path = config.save(key="previous-fixture", base="https://saved.example.test/v1",
                       source="browser", account_email="previous@example.test", account_tier="solo")
    before = path.read_bytes()

    def respond(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": [{"id": "auto"}]})
        assert request.url.path == "/v1/usage"
        return httpx.Response(status, json={"error": {"message": "private identity fixture detail"}})

    requests = mock_gateway(respond)
    code = cli.main(["login", "--api-key", "new-candidate-fixture", "--base", "https://qa.example.test/v1"])
    assert code == 1
    assert [str(request.url) for request in requests] == [
        "https://qa.example.test/v1/models",
        "https://qa.example.test/v1/usage",
    ]
    assert all(request.headers["authorization"] == "Bearer new-candidate-fixture" for request in requests)
    assert path.read_bytes() == before
    output = capsys.readouterr()
    assert "Existing saved credentials were not changed." in output.err
    assert "new-candidate-fixture" not in output.out + output.err
    assert "private identity fixture detail" not in output.err
    assert "revoke the unused" not in output.err


@pytest.mark.parametrize("command", ["login", "whoami", "usage"])
@pytest.mark.parametrize("status,identity", [
    (200, {}),
    (200, {"tier": "solo"}),
    (200, {"email": " \t", "tier": "solo"}),
    (200, {"email": "new@example.test", "tier": False}),
    (200, {"email": "new@example.test", "tier": "solo", "org_name": []}),
    (302, {"email": "new@example.test", "tier": "solo"}),
])
def test_identity_check_rejects_invalid_account_response(mock_gateway, capsys, command, status, identity):
    base = "https://qa.example.test/v1"
    path = config.save(key="previous-fixture", base=base, source="api_key",
                       account_email="previous@example.test", account_tier="solo")
    before = path.read_bytes()

    def respond(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": []})
        assert request.url.path == "/v1/usage"
        return httpx.Response(status, json={
            "daily_tokens_used": 2, "daily_token_limit": 10, "daily_tokens_remaining": 8,
            **identity,
        })

    requests = mock_gateway(respond)
    args = [command, "--base", base]
    if command == "login":
        args.extend(["--api-key", "candidate-fixture"])
    assert cli.main(args) == 1
    expected_routes = ["/v1/models", "/v1/usage"] if command == "login" else ["/v1/usage"]
    assert [(request.method, request.url.path) for request in requests] == [
        ("GET", route) for route in expected_routes
    ]
    assert path.read_bytes() == before
    output = capsys.readouterr()
    assert output.err
    assert "Saved credentials" not in output.out
    assert "status" not in output.out
    assert "tokens" not in output.out


@pytest.mark.parametrize("document", [None, [], "fixture", 42, False])
def test_usage_ignores_a_non_object_config(mock_gateway, monkeypatch, capsys, document):
    monkeypatch.delenv("WEIO_BASE", raising=False)
    monkeypatch.setenv("WEIO_API_KEY", "environment-fixture-key")
    path = config._file()
    path.parent.mkdir()
    before = json.dumps(document).encode("utf-8")
    path.write_bytes(before)
    requests = mock_gateway(lambda _: httpx.Response(200, json=usage_payload()))

    assert cli.main(["usage"]) == 0
    output = capsys.readouterr()
    assert "2 / 10 tokens" in output.out and output.err == ""
    assert "environment-fixture-key" not in output.out
    request, = requests
    assert (request.method, str(request.url)) == ("GET", config.DEFAULT_BASE + "/usage")
    assert request.headers["authorization"] == "Bearer environment-fixture-key"
    assert path.read_bytes() == before


@pytest.mark.parametrize("field,value", [
    ("daily_tokens_used", "private fixture value"),
    ("daily_tokens_used", 1 << 63),
    ("daily_token_limit", False),
    ("daily_token_limit", float((1 << 31) - 1)),
    ("daily_tokens_remaining", -1),
    ("daily_tokens_remaining", None),
])
def test_usage_rejects_invalid_daily_counters(mock_gateway, capsys, field, value):
    usage = usage_payload()
    if value is None:
        del usage[field]
    else:
        usage[field] = value
    requests = mock_gateway(lambda _: httpx.Response(200, json=usage))
    assert cli.main(["usage", "--base", "https://qa.example.test/v1", "--key", "usage-fixture"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "Unexpected daily usage counters" in output.err
    assert "private fixture value" not in output.err
    request, = requests
    assert (request.method, request.url.path) == ("GET", "/v1/usage")


@pytest.mark.parametrize("limit,expected,bar_width", [
    (0, "100 / 0 tokens", 0),
    (10, "100 / 10 tokens  (1000%)", 20),
    ((1 << 31) - 1, "Monthly allowance: see Usage in Weio", 0),
])
def test_usage_renders_reported_limits_without_inventing_a_percentage(
    mock_gateway, capsys, limit, expected, bar_width
):
    usage = usage_payload()
    usage.update(daily_tokens_used=100, daily_token_limit=limit, daily_tokens_remaining=0)
    if limit == (1 << 31) - 1:
        del usage["daily_tokens_remaining"]
    requests = mock_gateway(lambda _: httpx.Response(200, json=usage))
    assert cli.main(["usage", "--base", "https://qa.example.test/v1", "--key", "usage-fixture"]) == 0
    output = capsys.readouterr()
    assert expected in output.out
    if limit == 0:
        assert "%" not in output.out
    assert output.out.count("█") + output.out.count("░") == bar_width
    assert output.err == ""
    assert len(requests) == 1


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("summary,status,exit_code,reported", [
    ("error: example from the log", 200, 0, "error: example from the log"),
    ("step-limit", 200, 0, "step-limit"),
    (None, 200, 1, "Reached the step limit"),
    (None, 503, 1, "Check the request outcome before retrying"),
])
def test_coder_exit_code_uses_local_run_outcome(
    mock_gateway, tmp_path, capsys, native, summary, status, exit_code, reported
):
    root = tmp_path / "project"
    root.mkdir()
    assert settings.set_value("max_steps", "1")[0]
    assert settings.set_value("model", "pro")[0]

    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json={"tool_calling": native})
        if status != 200:
            return httpx.Response(status, json={"error": {"message": "private fixture detail"}})
        if summary is None:
            message = {"content": "Another step is needed."}
        elif native:
            message = {"content": None, "tool_calls": [{
                "type": "function", "id": "finish-fixture", "function": {
                    "name": "finish", "arguments": json.dumps({"summary": summary}),
                },
            }]}
        else:
            action = json.dumps({"tool": "finish", "args": {"summary": summary}})
            message = {"content": f"```action\n{action}\n```"}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    requests = mock_gateway(respond)
    command = ["code", "Review this synthetic log", "--dir", str(root), "--model", "low",
               "--base", "https://qa.example.test/v1", "--key", "coder-key-fixture"]
    assert cli.main(command) == exit_code
    output = capsys.readouterr()
    assert reported in output.out + output.err
    assert "private fixture detail" not in output.out + output.err
    assert "coder-key-fixture" not in output.out + output.err
    assert list(root.iterdir()) == []
    assert [(request.method, request.url.path) for request in requests] == [
        ("GET", "/v1"), ("POST", "/v1/chat/completions"),
    ]
    assert all(request.headers["authorization"] == "Bearer coder-key-fixture" for request in requests)
    payload = json.loads(requests[1].content)
    assert payload["model"] == "low"
    assert ("tools" in payload) is native
