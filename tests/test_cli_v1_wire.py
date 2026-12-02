"""Offline wire tests for CLI credential selection, routing, and failures."""
import json

import httpx
import pytest

from weio_cli import __version__, cli, config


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
