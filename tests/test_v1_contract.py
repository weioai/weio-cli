"""Exercise the actual Weio client at the /v1 wire boundary without spending."""
import json

import httpx
import pytest

import check_v1_readonly
from weio_cli.client import WeioClient, WeioError
from weio_cli.config import DEFAULT_BASE


def test_v1_completion_models_and_usage_contract(mock_gateway):
    usage = {
        "email": "offline@example.test",
        "tier": "solo",
        "org_name": None,
        "daily_tokens_used": 10,
        "daily_token_limit": 100,
        "daily_tokens_remaining": 90,
        "reset_at": "2026-12-02T00:00:00Z",
    }

    def respond(request):
        if request.method == "POST" and request.url.path == "/v1/chat/completions":
            return httpx.Response(200, json={
                "object": "chat.completion",
                "choices": [{"message": {"role": "assistant", "content": "offline answer"}}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5},
            })
        if request.method == "GET" and request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": [
                {"id": "auto", "description": "Server routing", "availability": "available"}
            ]})
        if request.method == "GET" and request.url.path == "/v1/usage":
            return httpx.Response(200, json=usage)
        pytest.fail("unexpected method or route")

    requests = mock_gateway(respond)
    client = WeioClient("qa-scoped-fixture", DEFAULT_BASE)
    message = [{"role": "user", "content": "offline prompt"}]
    assert client.chat(message, max_tokens=8) == "offline answer"
    assert client.last_usage == {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}
    assert client.session_tokens == 5
    assert client.models() == [
        {"id": "auto", "description": "Server routing", "availability": "available"}
    ]
    assert client.usage() == usage

    assert [(request.method, str(request.url)) for request in requests] == [
        ("POST", DEFAULT_BASE + "/chat/completions"),
        ("GET", DEFAULT_BASE + "/models"),
        ("GET", DEFAULT_BASE + "/usage"),
    ]
    assert all(r.headers["authorization"] == "Bearer qa-scoped-fixture" for r in requests)
    assert json.loads(requests[0].content) == {
        "model": "auto", "messages": message, "max_tokens": 8, "temperature": 0.7,
    }
    assert requests[1].content == requests[2].content == b""


@pytest.mark.parametrize(
    "method,reply,message",
    [
        ("models", {"object": "list", "data": None}, "Unexpected model registry response"),
        ("usage", {"success": False}, "Unexpected account response shape"),
        ("chat", {"choices": None}, "Unexpected response shape"),
    ],
)
def test_malformed_contract_reply_fails_without_replay(mock_gateway, method, reply, message):
    requests = mock_gateway(lambda _: httpx.Response(200, json=reply))
    client = WeioClient("qa-scoped-fixture", DEFAULT_BASE)
    args = ([{"role": "user", "content": "offline prompt"}],) if method == "chat" else ()
    with pytest.raises(WeioError, match=message):
        getattr(client, method)(*args)
    assert len(requests) == 1


def test_readonly_probe_uses_only_two_gets_and_hides_account_data(capsys):
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": [{"id": "fixture"}]})
        return httpx.Response(200, json={"tier": "solo", "email": "offline@example.test"})

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=False) as client:
        base = check_v1_readonly.qa_base("https://qa.example.test/v1")
        assert check_v1_readonly.probe(client, base, "qa-fixture") == 0
    assert [(r.method, str(r.url)) for r in requests] == [
        ("GET", "https://qa.example.test/v1/models"),
        ("GET", "https://qa.example.test/v1/usage"),
    ]
    assert all(r.headers["authorization"] == "Bearer qa-fixture" and r.content == b"" for r in requests)
    assert capsys.readouterr().out.splitlines() == ["PASS GET /v1/models", "PASS GET /v1/usage"]


@pytest.mark.parametrize("status", [302, 401, 503])
def test_readonly_probe_stops_on_failure_and_hides_response(status, capsys):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(status, headers={"Location": "https://elsewhere.example.test/v1"},
                              json={"error": "private fixture detail"})

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=False) as client:
        assert check_v1_readonly.probe(client, "https://qa.example.test/v1", "qa-fixture") == 1
    assert len(requests) == 1
    assert capsys.readouterr().out == f"FAIL GET /v1/models HTTP {status}\n"


def test_opt_in_live_without_qa_key_skips(monkeypatch, capsys):
    monkeypatch.delenv("WEIO_QA_API_KEY", raising=False)
    assert check_v1_readonly.main(["--live-readonly"]) == 0
    assert "WEIO_QA_API_KEY is missing" in capsys.readouterr().out


@pytest.mark.parametrize("base", [
    "https://api.weio.ai/v1", "https://API.WEIO.AI./v1", "http://qa.example.test/v1",
    "https://qa.example.test/v1/usage", "https://qa.example.test/v1?value=1",
    "https://qa.example.test:notaport/v1", "",
])
def test_probe_validates_qa_base_before_network(monkeypatch, capsys, base):
    monkeypatch.setenv("WEIO_QA_API_KEY", "qa-fixture")
    monkeypatch.setenv("WEIO_QA_BASE_URL", base)
    assert check_v1_readonly.main(["--live-readonly"]) == 2
    assert "isolated HTTPS QA gateway" in capsys.readouterr().out
