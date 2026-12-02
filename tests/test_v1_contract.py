"""Exercise the actual Weio client at the /v1 wire boundary without spending."""
import json

import httpx
import pytest

import check_v1_readonly
from weio_cli import cli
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


@pytest.mark.parametrize("stream", [False, True], ids=["buffered", "buffered-fallback"])
def test_ask_rejects_empty_buffered_completion(mock_gateway, capsys, stream):
    requests = mock_gateway(lambda _: httpx.Response(200, json={
        "choices": [{"message": {"content": ""}, "finish_reason": "stop"}],
    }))
    command = ["ask", "Inspect the fixture", "--base", DEFAULT_BASE, "--key", "fixture-key", "--model", "mid"]
    if not stream:
        command.append("--no-stream")

    assert cli.main(command) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "Gateway returned no assistant text." in err
    request, = requests
    assert (request.method, request.url.path) == ("POST", "/v1/chat/completions")
    assert request.headers["authorization"] == "Bearer fixture-key"
    body = json.loads(request.content)
    assert body["model"] == "mid"
    assert body.get("stream", False) is stream


@pytest.mark.parametrize("native", [False, True], ids=["fence", "native"])
def test_coder_rejects_empty_completion_without_another_request(mock_gateway, tmp_path, capsys, native):
    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json={"tool_calling": native})
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": ""}, "finish_reason": "stop"}],
        })

    requests = mock_gateway(respond)
    project = tmp_path / "project"
    project.mkdir()
    command = ["code", "Inspect the fixture", "--dir", str(project), "--base", DEFAULT_BASE,
               "--key", "fixture-key", "--model", "mid"]

    result = cli.main(command)
    paths = [(request.method, request.url.path) for request in requests]
    assert (result, paths) == (1, [("GET", "/v1"), ("POST", "/v1/chat/completions")])
    out, err = capsys.readouterr()
    expected = ("Gateway returned an empty assistant response." if native
                else "Gateway returned no assistant text.")
    assert expected in out
    assert "fixture-key" not in out + err
    assert json.loads(requests[1].content)["model"] == "mid"
    assert not any(project.iterdir())


@pytest.mark.parametrize("native", [False, True])
def test_coder_rejects_invalid_json_encoding_without_a_traceback(mock_gateway, tmp_path, capsys, native):
    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json={"tool_calling": native})
        return httpx.Response(
            200, headers={"Content-Type": "application/json"},
            content=b'{"choices":[{"message":{"content":"private fixture response \xff"}}]}',
        )

    requests = mock_gateway(respond)
    command = ["code", "Inspect the fixture", "--dir", str(tmp_path), "--base", DEFAULT_BASE,
               "--key", "fixture-key"]
    assert cli.main(command) == 1
    output = capsys.readouterr()
    assert "Unexpected response shape." in output.out
    assert "private fixture response" not in output.out + output.err
    assert [(request.method, request.url.path) for request in requests] == [
        ("GET", "/v1"), ("POST", "/v1/chat/completions"),
    ]


@pytest.mark.parametrize("finish_reason,message_fields,error", [
    ("tool_calls", {}, "Gateway ended the tool turn without any tool calls."),
    ("function_call", {}, "Gateway returned an unsupported legacy function call."),
    ("stop", {"function_call": {"name": "private_fixture_function"}},
     "Gateway returned an unsupported legacy function call."),
], ids=["missing-tool-payload", "legacy-finish", "legacy-message"])
def test_coder_rejects_incomplete_native_tool_turn(
    mock_gateway, tmp_path, capsys, finish_reason, message_fields, error,
):
    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json={"tool_calling": True})
        return httpx.Response(200, json={"choices": [{
            "message": {"role": "assistant", "content": "partial fixture narration", **message_fields},
            "finish_reason": finish_reason,
        }]})

    requests = mock_gateway(respond)
    command = ["code", "Inspect the fixture", "--dir", str(tmp_path), "--base", DEFAULT_BASE,
               "--key", "fixture-key"]
    result = cli.main(command)
    paths = [(request.method, request.url.path) for request in requests]
    assert (result, paths) == (1, [("GET", "/v1"), ("POST", "/v1/chat/completions")])
    output = capsys.readouterr()
    assert error in output.out
    assert all(text not in output.out + output.err for text in (
        "partial fixture narration", "private_fixture_function", "fixture-key",
    ))


@pytest.mark.parametrize("status,size,reads,guidance", [
    (401, "40", 0, "Check your API key."),
    (429, None, 0, "rate limit or usage quota"),
    (429, "40", 1, "rate limit or usage quota"),
], ids=["unauthorized", "unframed-throttle", "truncated-throttle"])
def test_coder_stops_on_discovery_refusal_with_unreadable_body(
    mock_gateway, tmp_path, capsys, status, size, reads, guidance,
):
    attempts = []

    class RefusalBody(httpx.SyncByteStream):
        def __iter__(self):
            attempts.append(True)
            raise httpx.ReadError("private fixture response")

    def respond(request):
        if request.method == "GET":
            headers = {"Content-Type": "application/json", "Retry-After": "17"}
            if size is not None:
                headers["Content-Length"] = size
            return httpx.Response(status, headers=headers, stream=RefusalBody())
        return httpx.Response(200, json={"choices": []})

    requests = mock_gateway(respond)
    command = ["code", "Inspect the fixture", "--dir", str(tmp_path), "--base", DEFAULT_BASE,
               "--key", "fixture-key"]

    assert cli.main(command) == 1
    assert [(request.method, request.url.path) for request in requests] == [("GET", "/v1")]
    assert requests[0].headers["authorization"] == "Bearer fixture-key"
    assert len(attempts) == reads
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert f"({status})" in output and guidance in output
    if status == 429:
        assert "Gateway Retry-After: 17 seconds." in output
    assert all(value not in output for value in ("Traceback", "fixture-key", "private fixture response"))
    assert not any(tmp_path.iterdir())


def test_invalid_capability_encoding_caches_fence_fallback(mock_gateway):
    requests = mock_gateway(lambda _: httpx.Response(
        200, headers={"Content-Type": "application/json"},
        content=b'{"tool_calling":true,"extra":"\xff"}',
    ))
    client = WeioClient("fixture-key", DEFAULT_BASE)
    assert client.probe_tool_calling() is False
    assert client.probe_tool_calling() is False
    request, = requests
    assert (request.method, request.url.path) == ("GET", "/v1")


@pytest.mark.parametrize("line_ending", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("terminal", [
    "data: [DONE]\n\n",
    'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n',
])
def test_stream_accepts_completion_signals(mock_gateway, terminal, line_ending):
    stream = 'data: {"choices":[{"delta":{"content":"complete"}}]}\n\n' + terminal
    requests = mock_gateway(lambda _: httpx.Response(
        200, headers={"Content-Type": "text/event-stream"}, text=stream.replace("\n", line_ending),
    ))
    client = WeioClient("qa-scoped-fixture", DEFAULT_BASE)
    assert list(client.chat_stream([{"role": "user", "content": "stream fixture"}])) == ["complete"]
    request, = requests
    assert request.method == "POST" and request.url.path == "/v1/chat/completions"


@pytest.mark.parametrize("suffix", ["", "\n"])
@pytest.mark.parametrize("tail", [
    "data: [DONE]",
    'data: {"choices":[{"delta":{"content":"unframed"},"finish_reason":"stop"}]}',
    'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]',
])
def test_cli_rejects_eof_inside_final_stream_event(mock_gateway, capsys, tail, suffix):
    stream = 'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n' + tail + suffix
    requests = mock_gateway(lambda _: httpx.Response(
        200, headers={"Content-Type": "text/event-stream"}, text=stream,
    ))
    assert cli.main(["ask", "stream fixture", "--base", DEFAULT_BASE, "--key", "qa-scoped-fixture"]) == 1
    output = capsys.readouterr()
    assert output.out == "partial"
    assert "Gateway stream ended inside an event." in output.err
    assert "Check the request outcome before retrying." in output.err
    request, = requests
    assert (request.method, request.url.path) == ("POST", "/v1/chat/completions")


@pytest.mark.parametrize("finish_reason", [None, "unknown"])
def test_cli_returns_failure_for_stream_ended_before_completion(
    mock_gateway, monkeypatch, capsys, finish_reason
):
    monkeypatch.delenv("WEIO_BASE", raising=False)
    requests = mock_gateway(lambda _: httpx.Response(
        200, headers={"Content-Type": "text/event-stream"},
        text="data: " + json.dumps({"choices": [{
            "delta": {"content": "partial"}, "finish_reason": finish_reason,
        }]}) + "\n\n",
    ))
    assert cli.main(["ask", "stream fixture", "--key", "qa-scoped-fixture"]) == 1
    out, err = capsys.readouterr()
    assert out == "partial"
    assert "ended before completion" in err
    assert "check the request outcome before retrying" in err.lower()
    assert "qa-scoped-fixture" not in out + err
    request, = requests
    assert request.method == "POST" and request.url.path == "/v1/chat/completions"


def test_stream_error_after_terminal_choice_is_not_accepted(mock_gateway):
    stream = (
        'data: {"choices":[{"delta":{"content":"partial"},"finish_reason":"stop"}]}\n\n'
        'data: {"error":{"message":"private gateway fixture detail"}}\n\n'
    )
    requests = mock_gateway(lambda _: httpx.Response(
        200, headers={"Content-Type": "text/event-stream"}, text=stream,
    ))
    client = WeioClient("qa-scoped-fixture", DEFAULT_BASE)
    with pytest.raises(WeioError, match=r"^Malformed event-stream completion\.$"):
        list(client.chat_stream([{"role": "user", "content": "stream fixture"}]))
    assert len(requests) == 1


def test_stream_preserves_buffered_json_gateway_fallback(mock_gateway):
    requests = mock_gateway(lambda _: httpx.Response(
        200, json={"choices": [{"message": {"content": "buffered"}}],
                   "usage": {"total_tokens": 7}},
    ))
    client = WeioClient("qa-scoped-fixture", DEFAULT_BASE)
    assert list(client.chat_stream([{"role": "user", "content": "stream fixture"}])) == ["buffered"]
    assert client.last_usage == {"total_tokens": 7}
    assert client.session_tokens == 7
    request, = requests
    assert request.method == "POST" and request.url.path == "/v1/chat/completions"
    assert json.loads(request.content)["stream"] is True


def test_buffered_stream_fallback_rejects_native_tool_calls(mock_gateway, capsys):
    requests = mock_gateway(lambda _: httpx.Response(200, json={"choices": [{"message": {
        "content": "incomplete assistant narration",
        "tool_calls": [{"type": "function", "id": "fixture", "function": {
            "name": "fixture_tool", "arguments": "{}",
        }}],
    }}]}))
    command = ["ask", "stream fixture", "--base", DEFAULT_BASE, "--key", "qa-scoped-fixture"]
    assert cli.main(command) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "Native tool calls cannot be run in fence mode" in output.err
    request, = requests
    assert request.method == "POST" and request.url.path == "/v1/chat/completions"


@pytest.mark.parametrize("choice", [
    {"delta": {"tool_calls": [{"index": 0, "function": {"name": "fixture_tool"}}]}},
    {"delta": {"function_call": {"name": "fixture_tool"}}},
    {"delta": {}, "finish_reason": "tool_calls"},
    {"delta": {}, "finish_reason": "function_call"},
], ids=["tool-delta", "function-delta", "tool-finish", "function-finish"])
def test_text_stream_rejects_tool_turn_after_text(mock_gateway, capsys, choice):
    stream = (
        'data: {"choices":[{"delta":{"content":"partial fixture"}}]}\n\n'
        f'data: {json.dumps({"choices": [choice]})}\n\n'
        "data: [DONE]\n\n"
    )
    requests = mock_gateway(lambda _: httpx.Response(
        200, headers={"Content-Type": "text/event-stream"}, text=stream,
    ))
    command = ["ask", "stream fixture", "--base", DEFAULT_BASE, "--key", "qa-scoped-fixture"]
    assert cli.main(command) == 1
    output = capsys.readouterr()
    assert output.out == "partial fixture"
    assert "Native tool calls cannot be run in fence mode" in output.err
    assert "fixture_tool" not in output.err + output.out
    request, = requests
    assert request.method == "POST" and request.url.path == "/v1/chat/completions"


@pytest.mark.parametrize("choice", [
    {"message": {"content": "fixture response"}, "finish_reason": "tool_calls"},
    {"message": {"content": "fixture response"}, "finish_reason": "function_call"},
    {"message": {"content": "fixture response", "function_call": {"name": "fixture_tool"}}},
    {"message": {"tool_calls": [{"function": {"name": "fixture_tool"}}]}},
], ids=["tool-finish", "function-finish", "function-message", "tool-only-message"])
def test_buffered_text_rejects_tool_turn(mock_gateway, capsys, choice):
    requests = mock_gateway(lambda _: httpx.Response(200, json={"choices": [choice]}))
    command = ["ask", "buffered fixture", "--base", DEFAULT_BASE, "--key", "qa-scoped-fixture", "--no-stream"]
    assert cli.main(command) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "Native tool calls cannot be run in fence mode" in output.err
    assert "fixture_tool" not in output.err
    request, = requests
    assert request.method == "POST" and request.url.path == "/v1/chat/completions"


@pytest.mark.parametrize("usage", [{"total_tokens": True}, {"total_tokens": -1}, "invalid usage"])
def test_buffered_stream_fallback_keeps_usage_state_on_invalid_counters(mock_gateway, usage):
    requests = mock_gateway(lambda _: httpx.Response(200, json={
        "choices": [{"message": {"content": "buffered"}}], "usage": usage,
    }))
    client = WeioClient("qa-scoped-fixture", DEFAULT_BASE)
    client.last_usage = {"total_tokens": 3}
    client.session_tokens = 3
    stream = client.chat_stream([{"role": "user", "content": "stream fixture"}])
    with pytest.raises(WeioError, match=r"^Unexpected usage shape\.$"):
        next(stream)
    assert client.last_usage == {"total_tokens": 3}
    assert client.session_tokens == 3
    assert len(requests) == 1


@pytest.mark.parametrize("entries", [[], [{"id": "fixture"}, None]], ids=["empty", "mixed"])
@pytest.mark.parametrize("counters", [
    {"daily_tokens_used": 4, "daily_token_limit": 10, "daily_tokens_remaining": 6},
    {"daily_token_limit": (1 << 31) - 1},
], ids=["daily", "monthly"])
def test_readonly_probe_checks_bearer_requirement_and_hides_account_data(capsys, counters, entries):
    requests = []

    def respond(request):
        requests.append(request)
        if "authorization" not in request.headers:
            return httpx.Response(401, headers={"Set-Cookie": "session=synthetic; Path=/"})
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": entries})
        return httpx.Response(200, json={"tier": "solo", "email": "offline@example.test", **counters})

    with httpx.Client(transport=httpx.MockTransport(respond),
                      headers={"Authorization": "Bearer ignored-fixture"}, follow_redirects=True) as client:
        base = check_v1_readonly.qa_base("https://qa.example.test/v1")
        assert check_v1_readonly.probe(client, base, "qa-fixture") == 0
    assert [(r.method, str(r.url)) for r in requests] == [
        ("GET", "https://qa.example.test/v1/models"),
        ("GET", "https://qa.example.test/v1/usage"),
        ("GET", "https://qa.example.test/v1/models"),
        ("GET", "https://qa.example.test/v1/usage"),
    ]
    assert [r.headers.get("authorization") for r in requests] == [None, None, "Bearer qa-fixture", "Bearer qa-fixture"]
    assert all("cookie" not in r.headers and r.content == b"" for r in requests)
    assert capsys.readouterr().out.splitlines() == [
        "PASS anonymous GET /v1/models HTTP 401", "PASS anonymous GET /v1/usage HTTP 401",
        "PASS GET /v1/models", "PASS GET /v1/usage",
    ]


@pytest.mark.parametrize("route,invalid_payload", [
    ("models", {"object": "list", "data": [{"id": " \t"}, None]}),
    ("models", {"object": "list", "data": [{"id": "auto", "availability": None}]}),
    ("usage", {"email": None}),
    ("usage", {"tier": " \t"}),
    ("usage", {"org_name": {}}),
    ("usage", {"daily_tokens_remaining": None}),
    ("usage", {"daily_tokens_used": True}),
    ("usage", {"daily_token_limit": -1}),
    ("usage", {"daily_token_limit": 1 << 63}),
])
def test_readonly_probe_rejects_unusable_authenticated_payloads(capsys, route, invalid_payload):
    requests = []
    models = {"object": "list", "data": [{"id": "auto"}]}
    usage = {"tier": "solo", "email": "offline@example.test",
             "daily_tokens_used": 4, "daily_token_limit": 10, "daily_tokens_remaining": 6}

    def respond(request):
        requests.append(request)
        if "authorization" not in request.headers:
            return httpx.Response(401)
        path = request.url.path
        if path == f"/v1/{route}":
            payload = invalid_payload if route == "models" else {**usage, **invalid_payload}
            return httpx.Response(200, json=payload)
        return httpx.Response(200, json=models if path == "/v1/models" else usage)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert check_v1_readonly.probe(client, "https://qa.example.test/v1", "qa-fixture") == 1
    assert [request.url.path for request in requests[2:]] == (
        ["/v1/models"] if route == "models" else ["/v1/models", "/v1/usage"]
    )
    output = capsys.readouterr().out
    assert output.splitlines()[-1] == f"FAIL GET /v1/{route} response shape"
    assert "offline@example.test" not in output and "qa-fixture" not in output


@pytest.mark.parametrize("route", ["models", "usage"])
@pytest.mark.parametrize("status", [200, 302, 403, 503])
def test_readonly_probe_withholds_key_unless_both_anonymous_reads_are_denied(route, status, capsys):
    requests = []

    def respond(request):
        requests.append(request)
        code = status if request.url.path == f"/v1/{route}" else 401
        return httpx.Response(code, headers={"Location": "https://elsewhere.example.test/v1"},
                              json={"error": "private fixture detail"})

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as client:
        assert check_v1_readonly.probe(client, "https://qa.example.test/v1", "qa-fixture") == 1
    expected_paths = ["/v1/models"] if route == "models" else ["/v1/models", "/v1/usage"]
    assert [r.url.path for r in requests] == expected_paths
    assert all("authorization" not in r.headers for r in requests)
    output = capsys.readouterr().out
    assert output.splitlines()[-1] == f"FAIL anonymous GET /v1/{route} HTTP {status}, expected 401"
    assert "private fixture detail" not in output


@pytest.mark.parametrize("status", [201, 302, 401, 503])
def test_readonly_probe_stops_on_failure_and_hides_response(status, capsys):
    requests = []

    def respond(request):
        requests.append(request)
        if "authorization" not in request.headers:
            return httpx.Response(401)
        return httpx.Response(status, headers={"Location": "https://elsewhere.example.test/v1"},
                              json={"error": "private fixture detail"})

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as client:
        assert check_v1_readonly.probe(client, "https://qa.example.test/v1", "qa-fixture") == 1
    assert [request.url.path for request in requests] == ["/v1/models", "/v1/usage", "/v1/models"]
    output = capsys.readouterr().out
    assert output.splitlines()[-1] == f"FAIL GET /v1/models HTTP {status}"
    assert "private fixture detail" not in output


def test_opt_in_live_without_qa_key_skips(monkeypatch, capsys):
    monkeypatch.delenv("WEIO_QA_API_KEY", raising=False)
    assert check_v1_readonly.main(["--live-readonly"]) == 0
    assert "WEIO_QA_API_KEY is missing" in capsys.readouterr().out


@pytest.mark.parametrize("status,body,expected", [
    (200, b'{"tool_calling":true,"detail":"fixture body"}', 0),
    (200, b'{"tool_calling":false}', 1),
    (200, b'{"tool_calling":"true"}', 1),
    (200, b'{"tool_calling":true,"error":{}}', 1),
    (200, b'<html>fixture body</html>', 1),
    (302, b'{"tool_calling":true}', 1),
    (401, b'{"tool_calling":true}', 1),
])
def test_public_discovery_checks_only_the_fixed_anonymous_route(monkeypatch, capsys, status, body, expected):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(status, content=body, headers={"Location": "https://elsewhere.example.test/v1"})

    monkeypatch.setenv("WEIO_QA_API_KEY", "unused-fixture")
    monkeypatch.setenv("WEIO_QA_BASE_URL", "https://ignored.example.test/v1")
    client = httpx.Client(transport=httpx.MockTransport(respond), auth=("ignored", "ignored"),
                          headers={"Cookie": "session=ignored"}, follow_redirects=True)
    monkeypatch.setattr(httpx, "Client", lambda **_: client)
    assert check_v1_readonly.main(["--public-discovery"]) == expected
    request, = requests
    assert (request.method, str(request.url), request.content) == ("GET", "https://api.weio.ai/v1", b"")
    assert "authorization" not in request.headers and "cookie" not in request.headers
    out = capsys.readouterr().out
    assert out.startswith("PASS" if expected == 0 else "FAIL")
    assert "fixture body" not in out and "unused-fixture" not in out


@pytest.mark.parametrize("statuses,paths,expected", [
    ((401, 401), ("/v1/models", "/v1/usage"), 0),
    ((200,), ("/v1/models",), 1),
    ((401, 302), ("/v1/models", "/v1/usage"), 1),
])
def test_public_auth_check_reads_only_status_on_fixed_routes(monkeypatch, capsys, statuses, paths, expected):
    requests = []
    closed = []

    class BodyNotExpected(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("the anonymous check attempted to read a response body")

        def close(self):
            closed.append(True)

    def respond(request):
        requests.append(request)
        return httpx.Response(statuses[len(requests) - 1], stream=BodyNotExpected(),
                              headers={"Location": "https://elsewhere.example.test/v1"})

    monkeypatch.setenv("WEIO_QA_API_KEY", "unused-fixture")
    monkeypatch.setenv("WEIO_QA_BASE_URL", "https://ignored.example.test/v1")
    client = httpx.Client(transport=httpx.MockTransport(respond), auth=("ignored", "ignored"),
                          headers={"Cookie": "session=ignored"}, follow_redirects=True)
    monkeypatch.setattr(httpx, "Client", lambda **_: client)
    assert check_v1_readonly.main(["--public-auth-check"]) == expected
    assert [(r.method, str(r.url), r.content) for r in requests] == [
        ("GET", f"https://api.weio.ai{path}", b"") for path in paths
    ]
    assert all("authorization" not in r.headers and "cookie" not in r.headers for r in requests)
    assert len(closed) == len(paths)
    last_line = capsys.readouterr().out.splitlines()[-1]
    assert last_line.startswith("PASS" if expected == 0 else "FAIL")
    assert f"GET {paths[-1]} HTTP {statuses[-1]}" in last_line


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


@pytest.mark.parametrize("mode", ["chat", "chat_with_tools", "chat_stream"])
@pytest.mark.parametrize(
    "status,kind,expected",
    [
        (401, "invalid_api_key", "Check your API key"),
        (402, "payment_required", "payment or available credits"),
        (403, "insufficient_scope", "Check your key scope"),
        (429, "rate_limit_exceeded", "back off before retrying"),
        (429, "rate_limit_error", "back off before retrying"),
        (429, "insufficient_quota", "Run `weio usage`"),
        (429, "unrecognized_fixture_type", "Check your account usage and the request outcome"),
        (503, "service_unavailable", "Check the request outcome before retrying"),
    ],
)
def test_completion_http_errors_are_consistent_and_never_retried(mock_gateway, mode, status, kind, expected):
    requests = mock_gateway(lambda _: httpx.Response(status, json={
        "error": {"message": "private gateway detail", "type": kind},
    }))
    client = WeioClient("qa-scoped-fixture", DEFAULT_BASE)
    with pytest.raises(WeioError) as failure:
        result = getattr(client, mode)([{"role": "user", "content": "gateway error fixture"}])
        if mode == "chat_stream":
            list(result)
    message = str(failure.value)
    assert str(status) in message
    assert expected in message
    assert "Daily token limit" not in message
    assert "private gateway detail" not in message
    assert "qa-scoped-fixture" not in message
    request, = requests
    assert (request.method, request.url.path) == ("POST", "/v1/chat/completions")


@pytest.mark.parametrize("mode", ["chat", "chat_with_tools", "chat_stream"])
@pytest.mark.parametrize("status", [201, 202, 302, 307])
def test_completion_requires_http_200_even_if_body_looks_valid(mock_gateway, mode, status):
    requests = mock_gateway(lambda _: httpx.Response(
        status,
        headers={"Location": "https://elsewhere.example.test/v1/chat/completions"},
        json={"choices": [{"message": {"content": "not a completed response"}}],
              "usage": {"total_tokens": 7}},
    ))
    client = WeioClient("qa-scoped-fixture", DEFAULT_BASE)
    with pytest.raises(WeioError, match=rf"Unexpected completion status \({status}\)") as failure:
        result = getattr(client, mode)([{"role": "user", "content": "completion status fixture"}])
        if mode == "chat_stream":
            list(result)
    assert "Check the request outcome before retrying" in str(failure.value)
    assert client.last_usage == {} and client.session_tokens == 0
    request, = requests
    assert (request.method, str(request.url)) == ("POST", DEFAULT_BASE + "/chat/completions")


def test_cli_rejects_redirect_with_stream_events(mock_gateway, capsys):
    requests = mock_gateway(lambda _: httpx.Response(
        302, headers={"Content-Type": "text/event-stream", "Location": "https://elsewhere.example.test/"},
        text='data: {"choices":[{"delta":{"content":"not a completed response"}}]}\n\ndata: [DONE]\n\n',
    ))
    assert cli.main(["ask", "status fixture", "--base", DEFAULT_BASE, "--key", "qa-scoped-fixture"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "Unexpected completion status (302)" in output.err
    assert len(requests) == 1


def test_stream_http_failure_is_reported_without_consuming_error_body(mock_gateway):
    class UnreadableErrorBody(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("a failed streaming request should not need the error body")

    requests = mock_gateway(lambda _: httpx.Response(503, stream=UnreadableErrorBody()))
    client = WeioClient("qa-scoped-fixture", DEFAULT_BASE)
    with pytest.raises(WeioError, match="Check the request outcome before retrying"):
        list(client.chat_stream([{"role": "user", "content": "gateway error fixture"}]))
    assert len(requests) == 1


@pytest.mark.parametrize("mode", ["chat", "chat_with_tools", "chat_stream"])
@pytest.mark.parametrize(
    "failure_type,unknown_outcome",
    [
        (httpx.ConnectError, False),
        (httpx.ConnectTimeout, False),
        (httpx.PoolTimeout, False),
        (httpx.WriteTimeout, True),
        (httpx.ReadTimeout, True),
        (httpx.RemoteProtocolError, True),
    ],
)
def test_completion_transport_failure_reports_unknown_outcome(
    mock_gateway, mode, failure_type, unknown_outcome
):
    def respond(request):
        raise failure_type("private transport detail", request=request)

    requests = mock_gateway(respond)
    client = WeioClient("qa-scoped-fixture", DEFAULT_BASE)
    with pytest.raises(WeioError) as failure:
        result = getattr(client, mode)([{"role": "user", "content": "transport failure fixture"}])
        if mode == "chat_stream":
            list(result)
    message = str(failure.value)
    expected = "Gateway request timed out." if issubclass(failure_type, httpx.TimeoutException) else "Network error talking to the gateway."
    assert expected in message
    assert ("Check the request outcome before retrying." in message) is unknown_outcome
    assert "private transport detail" not in message
    request, = requests
    assert (request.method, request.url.path) == ("POST", "/v1/chat/completions")


def test_cli_reports_interrupted_stream_after_partial_output(mock_gateway, capsys):
    class InterruptedStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
            raise httpx.ReadError("private transport detail")

    requests = mock_gateway(lambda _: httpx.Response(
        200, headers={"Content-Type": "text/event-stream"}, stream=InterruptedStream(),
    ))
    assert cli.main(["ask", "stream fixture", "--base", DEFAULT_BASE, "--key", "qa-scoped-fixture"]) == 1
    output = capsys.readouterr()
    assert output.out == "partial"
    assert "Check the request outcome before retrying." in output.err
    assert "private transport detail" not in output.err
    assert "qa-scoped-fixture" not in output.err
    request, = requests
    assert (request.method, request.url.path) == ("POST", "/v1/chat/completions")


@pytest.mark.parametrize("headers", [
    {"Content-Type": "text/html", "Content-Length": "60"},
    {"Content-Type": "application/json"},
    {"Content-Type": "application/json", "Content-Length": "4097"},
    {"Content-Type": "application/json", "Content-Length": "60, 60"},
    {"Content-Type": "application/json", "Content-Length": "60", "Content-Encoding": "gzip"},
    {"Content-Type": "application/json", "Content-Length": "60", "Transfer-Encoding": "chunked"},
])
def test_streamed_429_skips_error_bodies_without_a_safe_length(mock_gateway, headers):
    class UnreadBody(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("unexpected read of a streaming refusal body")

    requests = mock_gateway(lambda _: httpx.Response(
        429, headers={"Retry-After": "17", **headers}, stream=UnreadBody(),
    ))
    client = WeioClient("rate-limit-fixture", DEFAULT_BASE)
    with pytest.raises(WeioError, match="rate limit or usage quota") as failure:
        list(client.chat_stream([{"role": "user", "content": "fixture"}]))
    assert "Gateway Retry-After: 17 seconds." in str(failure.value)
    assert len(requests) == 1


@pytest.mark.parametrize("response_kind", ["short", "overlength", "malformed", "read_timeout"])
def test_streamed_429_retains_status_when_error_body_is_unusable(mock_gateway, response_kind):
    payload = b'{"error":{"type":"insufficient_quota"}}'
    size = len(payload)
    contents = payload
    if response_kind == "short":
        contents = payload[:-1]
    elif response_kind == "overlength":
        contents = payload + b" "
    elif response_kind == "malformed":
        contents = b"unparseable fixture"
        size = len(contents)

    class RefusalBody(httpx.SyncByteStream):
        def __iter__(self):
            if response_kind == "read_timeout":
                raise httpx.ReadTimeout("private fixture detail")
            yield contents

    requests = mock_gateway(lambda _: httpx.Response(
        429, headers={"Content-Type": "application/json", "Content-Length": str(size), "Retry-After": "17"},
        stream=RefusalBody(),
    ))
    client = WeioClient("rate-limit-fixture", DEFAULT_BASE)
    with pytest.raises(WeioError, match="rate limit or usage quota") as failure:
        list(client.chat_stream([{"role": "user", "content": "fixture"}]))
    assert "Gateway Retry-After: 17 seconds." in str(failure.value)
    assert "private fixture detail" not in str(failure.value)
    assert len(requests) == 1


@pytest.mark.parametrize("path,call", [
    ("/v1", lambda client: client.probe_tool_calling()),
    ("/v1/models", lambda client: client.models()),
    ("/v1/usage", lambda client: client.usage()),
])
def test_r10_gateway_reads_surface_quota_guidance(mock_gateway, path, call):
    requests = mock_gateway(lambda _: httpx.Response(
        429, json={"error":{"type":"insufficient_quota","message":"private fixture detail"}},
    ))
    with pytest.raises(WeioError, match="Run `weio usage`") as failure:
        call(WeioClient("rate-limit-fixture", DEFAULT_BASE))
    assert "private fixture detail" not in str(failure.value)
    request, = requests
    assert (request.method, request.url.path) == ("GET", path)


def test_overlength_buffered_429_keeps_generic_guidance(mock_gateway):
    requests = mock_gateway(lambda _: httpx.Response(
        429, json={"error": {"type": "insufficient_quota", "message": "private fixture " * 400}},
    ))
    with pytest.raises(WeioError, match="rate limit or usage quota") as failure:
        WeioClient("rate-limit-fixture", DEFAULT_BASE).models()
    assert "private fixture" not in str(failure.value)
    assert len(requests) == 1
