"""Thin client for the Weio OpenAI-compatible gateway."""
from __future__ import annotations

import errno
import json
import socket
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode
from typing import Iterator, Optional

try:
    import httpx
except ImportError:  # pragma: no cover
    raise SystemExit("weio-ai requires httpx. Install with: pip install httpx")

from . import __version__


class WeioError(RuntimeError):
    pass


class WeioRequestRefused(WeioError):
    """A gateway or service explicitly refused authentication or rate-limited the request."""


class WeioAuthError(WeioRequestRefused):
    """Explicit authentication/authorization refusal."""


class WeioRateLimitError(WeioRequestRefused):
    """The service rate limit or usage quota refused the request."""


_API_KEY_REFUSED = (
    "Authentication failed (401). Check your API key. The key may be missing, invalid, or revoked. "
    "Run `weio login` or supply a valid key."
)


_CHAT_HTTP_ERRORS = {
    402: "The gateway requires payment or available credits (402). Check your account.",
    403: "Access refused (403). Check your key scope and account access.",
    404: "Model or completion route unavailable (404). Check the model ID with `weio models` and verify the gateway URL.",
    503: "Gateway unavailable (503). Check the request outcome before retrying.",
}


def parse_retry_after(value: str) -> int | datetime | None:
    value = value.strip()
    if len(value) <= 10 and value.isascii() and value.isdecimal():
        return int(value)
    try:
        retry_at = parsedate_to_datetime(value)
        if retry_at.tzinfo is None:
            return retry_at.replace(tzinfo=timezone.utc)
        return retry_at.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _retry_after_hint(value: str, service: str) -> str:
    retry_after = parse_retry_after(value)
    if isinstance(retry_after, int):
        return f" {service} Retry-After: {retry_after} seconds."
    if retry_after is not None:
        return f" {service} Retry-After: {retry_after:%Y-%m-%d %H:%M:%S} UTC."
    return ""


_MAX_RATE_LIMIT_BODY = 4096


def _read_fixed_length_error(response: httpx.Response) -> bytes | None:
    size = response.headers.get("Content-Length", "").strip()
    encoding = response.headers.get("Content-Encoding", "").strip().lower()
    if (encoding not in ("", "identity") or "Transfer-Encoding" in response.headers
            or len(size) > 4 or not size.isascii() or not size.isdecimal()):
        return None
    expected = int(size)
    if expected == 0 or expected > _MAX_RATE_LIMIT_BODY:
        return None

    body = bytearray()
    try:
        for chunk in response.iter_raw():
            if len(body) + len(chunk) > expected:
                return None
            body.extend(chunk)
            if len(body) == expected:
                return bytes(body)
    except (httpx.HTTPError, httpx.StreamError):
        return None
    return None


def _gateway_limit_type(response: httpx.Response, *, read_stream: bool) -> str | None:
    media_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        return None
    try:
        body = response.content
    except httpx.ResponseNotRead:
        body = _read_fixed_length_error(response) if read_stream else None
    if body is None or len(body) > _MAX_RATE_LIMIT_BODY:
        return None
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return None
    error = payload.get("error") if isinstance(payload, dict) else None
    kind = error.get("type") if isinstance(error, dict) else None
    return kind if isinstance(kind, str) else None


def check_request_refusal(response: httpx.Response, *, service: str = "Gateway",
                          auth_message: str = _API_KEY_REFUSED, read_stream: bool = False) -> None:
    if response.status_code == 401:
        raise WeioAuthError(auth_message)
    if response.status_code == 429:
        if service != "Gateway":
            message = f"{service} rate limit reached (429). Wait before trying again."
        else:
            kind = _gateway_limit_type(response, read_stream=read_stream)
            if kind in ("rate_limit_error", "rate_limit_exceeded"):
                message = ("Gateway request rate limit reached (429). "
                           "Confirm the request was refused before dispatch and back off before retrying.")
            elif kind == "insufficient_quota":
                message = "Gateway usage quota reached (429). Run `weio usage` to review limits before retrying."
            else:
                message = ("Gateway rate limit or usage quota reached (429). "
                           "Check your account usage and the request outcome before retrying.")
        raise WeioRateLimitError(message + _retry_after_hint(response.headers.get("Retry-After", ""), service))


def _check_chat_status(response: httpx.Response, *, read_stream: bool = False) -> None:
    check_request_refusal(response, read_stream=read_stream)
    status = response.status_code
    if status >= 400:
        message = _CHAT_HTTP_ERRORS.get(status)
        if message is None:
            message = f"Gateway error {status}."
            if 500 <= status < 600:
                message = f"Gateway error ({status}). Check the request outcome before retrying."
        raise WeioError(message)
    if status != 200:
        raise WeioError(f"Unexpected completion status ({status}). Check the request outcome before retrying.")


def _reject_tool_call_in_text_completion(finish_reason: Optional[str], message: dict) -> None:
    if (finish_reason in ("tool_calls", "function_call")
            or message.get("tool_calls") or message.get("function_call")):
        raise WeioError("Native tool calls cannot be run in fence mode.")


def _chat_transport_error(cause: httpx.HTTPError) -> WeioError:
    message = "Network error talking to the gateway."
    if isinstance(cause, httpx.TimeoutException):
        message = "Gateway request timed out."
    elif isinstance(cause, httpx.ConnectError):
        transport = cause.__cause__
        for error in (transport, getattr(transport, "__cause__", None)):
            if isinstance(error, socket.gaierror):
                return WeioError("Could not resolve the gateway hostname.")
            if isinstance(error, OSError) and error.errno in (errno.ENETDOWN, errno.ENETUNREACH):
                return WeioError("The local network is unavailable.")
    if not isinstance(cause, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        # Once transmission may have started, the gateway may already be processing it.
        message += " Check the request outcome before retrying."
    return WeioError(message)


def validate_gateway_base(base: str) -> str:
    message = "Invalid gateway base. Use an absolute HTTP(S) URL without credentials, a query, or a fragment."
    if not isinstance(base, str):
        raise WeioError(message)
    try:
        url = httpx.URL(base)
    except (httpx.InvalidURL, ValueError):
        raise WeioError(message) from None
    if (url.scheme not in ("http", "https") or not url.raw_host or url.userinfo
            or (url.port is not None and not 0 < url.port <= 65535) or "?" in base or "#" in base):
        raise WeioError(message)
    return base.rstrip("/")


class WeioClient:
    def __init__(self, api_key: str, base: str, *, model: str = "auto", timeout: float = 180.0):
        if not api_key:
            raise WeioError("No API key. Run `weio login` or pass --key / set WEIO_API_KEY.")
        if not isinstance(api_key, str) or any(not 33 <= ord(char) <= 126 for char in api_key):
            raise WeioError("Invalid API key format. Use a single API key without spaces or control characters.")
        self.api_key = api_key
        self.base = validate_gateway_base(base)
        self.model = model
        self.timeout = timeout
        # CLI-V2: per-session token tally so the agent can print an honest cost line.
        self.last_usage: dict = {}
        self.session_tokens: int = 0
        # 1.0: native tool-calling capability probe result, cached after the first
        # check (None = not probed yet). Defaults to False on any error so an older
        # gateway (no `tool_calling` field, or unreachable) always gets the safe,
        # already-published fence-based agent path.
        self._tool_calling_supported: Optional[bool] = None

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "User-Agent": f"weio-cli/{__version__}",
        }

    def _record_usage(self, data: dict) -> None:
        """Validate optional gateway usage without leaking malformed response values."""
        usage = data.get("usage")
        if usage is None:
            usage = {}
        if not isinstance(usage, dict):
            raise WeioError("Unexpected usage shape.")
        total = usage.get("total_tokens", 0)
        maximum = (1 << 63) - 1
        if (type(total) is not int or not 0 <= total <= maximum
                or type(self.session_tokens) is not int
                or not 0 <= self.session_tokens <= maximum
                or total > maximum - self.session_tokens):
            raise WeioError("Unexpected usage shape.")
        # Commit both fields only after every validation succeeds.
        self.last_usage = usage
        self.session_tokens += total

    def _public_url(self, path: str) -> str:
        """Build a tenant-portal public API URL from the configured API base."""
        base = self.base.rstrip("/")
        if base.endswith("/v1"):
            base = base[:-3]
        base = base.rstrip("/")
        if base in ("https://api.weio.ai", "https://weio.ai", "https://www.weio.ai"):
            base = "https://app.weio.ai"
        return f"{base}/api/public/{path.lstrip('/')}"

    def _parse_buffered_chat_text(self, response: httpx.Response) -> str:
        try:
            data = response.json()
            if not isinstance(data, dict) or "error" in data:
                raise WeioError("Gateway returned an error response.")
            self._record_usage(data)
            choice = data["choices"][0]
            message = choice["message"]
            _reject_tool_call_in_text_completion(choice.get("finish_reason"), message)
            content = message["content"]
            if not isinstance(content, str) or not content:
                raise WeioError("Gateway returned no assistant text.")
            return content
        except (AttributeError, KeyError, IndexError, TypeError, ValueError) as e:
            raise WeioError("Unexpected response shape.") from e

    def chat(self, messages: list[dict], *, max_tokens: int = 2048,
             temperature: float = 0.7, model: Optional[str] = None) -> str:
        """Non-streaming completion. Returns the assistant text."""
        payload = {
            "model": model or self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        try:
            r = httpx.post(f"{self.base}/chat/completions", headers=self._headers(),
                           json=payload, timeout=self.timeout)
        except httpx.HTTPError as e:
            raise _chat_transport_error(e) from e
        _check_chat_status(r)
        return self._parse_buffered_chat_text(r)

    def probe_tool_calling(self) -> bool:
        """One-time capability probe of the gateway's discovery endpoint (GET the API
        base, which is also the `/v1` info route). Cached on this client instance --
        callers can call this every step for free after the first. Any failure (older
        gateway with no `tool_calling` field, network error, non-200) resolves to
        False for older gateways. Authentication and rate-limit refusals stop the task."""
        if self._tool_calling_supported is not None:
            return self._tool_calling_supported
        try:
            with httpx.stream("GET", self.base, headers=self._headers(), timeout=10.0) as response:
                check_request_refusal(response, read_stream=True)
                doc = json.loads(response.read()) if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            doc = None
        self._tool_calling_supported = isinstance(doc, dict) and doc.get("tool_calling") is True
        return self._tool_calling_supported

    def chat_with_tools(self, messages: list[dict], *, tools: Optional[list] = None,
                        tool_choice=None, max_tokens: int = 2048, temperature: float = 0.7,
                        model: Optional[str] = None) -> dict:
        """Native tool-calling completion (non-streaming). Returns
        {"content": str|None, "tool_calls": list|None, "finish_reason": str} --
        the OpenAI-shape message fields the agent needs to keep driving its loop."""
        payload = {
            "model": model or self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if tools:
            payload["tools"] = tools
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
        try:
            r = httpx.post(f"{self.base}/chat/completions", headers=self._headers(),
                           json=payload, timeout=self.timeout)
        except httpx.HTTPError as e:
            raise _chat_transport_error(e) from e
        _check_chat_status(r)
        try:
            data = r.json()
            if not isinstance(data, dict) or "error" in data:
                raise WeioError("Gateway returned an error response.")
            self._record_usage(data)
            choice = data["choices"][0]
            message = choice["message"]
            finish_reason = choice.get("finish_reason") or "stop"
            if not isinstance(message, dict):
                raise WeioError("Unexpected response shape.")
            content, calls = message.get("content"), message.get("tool_calls")
            if finish_reason == "function_call" or message.get("function_call"):
                raise WeioError("Gateway returned an unsupported legacy function call.")
            if finish_reason == "tool_calls" and calls is None:
                raise WeioError("Gateway ended the tool turn without any tool calls.")
            if content is not None and not isinstance(content, str):
                raise WeioError("Unexpected response shape.")
            if calls is not None:
                if not isinstance(calls, list) or not calls:
                    raise WeioError("Unexpected tool-call shape.")
                seen = set()
                for call in calls:
                    if not isinstance(call, dict) or call.get("type") != "function":
                        raise WeioError("Unexpected tool-call shape.")
                    ident, fn = call.get("id"), call.get("function")
                    if not isinstance(ident, str) or not ident or ident in seen or not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or not fn["name"] or not isinstance(fn.get("arguments"), str):
                        raise WeioError("Unexpected tool-call shape.")
                    seen.add(ident)
            if not content and not calls:
                raise WeioError("Gateway returned an empty assistant response.")
        except (KeyError, IndexError, TypeError, AttributeError, ValueError) as e:
            raise WeioError("Unexpected response shape.") from e
        return {
            "content": message.get("content"),
            "tool_calls": message.get("tool_calls"),
            "finish_reason": finish_reason,
        }

    @staticmethod
    def _sse_events(lines):
        """Yield only events terminated by a blank line."""
        data = []
        for line in lines:
            if line == "":
                if data:
                    yield "\n".join(data)
                    data = []
            elif line.startswith("data:"):
                value = line[5:]
                data.append(value[1:] if value.startswith(" ") else value)
        if data:
            raise WeioError("Gateway stream ended inside an event. Check the request outcome before retrying.")

    def chat_stream(self, messages: list[dict], *, max_tokens: int = 2048,
                    temperature: float = 0.7, model: Optional[str] = None) -> Iterator[str]:
        """Yield text deltas; a stream must signal completion before EOF."""
        payload = {
            "model": model or self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
        }
        try:
            with httpx.stream("POST", f"{self.base}/chat/completions",
                              headers=self._headers(), json=payload, timeout=self.timeout) as r:
                _check_chat_status(r, read_stream=True)

                ctype = r.headers.get("content-type", "").lower()
                # Some gateways return a buffered completion for stream=true.
                if "text/event-stream" not in ctype:
                    r.read()
                    yield self._parse_buffered_chat_text(r)
                    return

                saw_delta = False
                completed = False
                for event in self._sse_events(r.iter_lines()):
                    if event == "[DONE]":
                        completed = True
                        break
                    try:
                        doc = json.loads(event)
                        if not isinstance(doc, dict) or "error" in doc or not isinstance(doc.get("choices"), list):
                            raise ValueError("invalid event")
                        if not doc["choices"]:
                            continue
                        choice = doc["choices"][0]
                        chunk = choice.get("delta", {})
                        finish_reason = choice.get("finish_reason")
                        _reject_tool_call_in_text_completion(finish_reason, chunk)
                        delta = chunk.get("content")
                        # Some compatible gateways end after the final choice frame.
                        completed = finish_reason in ("stop", "length", "content_filter")
                        if delta is not None and not isinstance(delta, str):
                            raise ValueError("invalid delta")
                        if delta:
                            saw_delta = True
                            yield delta
                    except (KeyError, IndexError, TypeError, AttributeError, ValueError, json.JSONDecodeError) as e:
                        raise WeioError("Malformed event-stream completion.") from e
                if not completed:
                    raise WeioError(
                        "Gateway stream ended before completion. Check the request outcome before retrying."
                    )
                if not saw_delta:
                    raise WeioError("Gateway stream returned no assistant text.")
        except httpx.HTTPError as e:
            raise _chat_transport_error(e) from e

    def models(self) -> list[dict]:
        """Fetch model descriptions from the authenticated server registry."""
        try:
            r = httpx.get(f"{self.base}/models", headers=self._headers(), timeout=15.0)
        except httpx.HTTPError as e:
            raise WeioError("Network error talking to the gateway.") from e
        check_request_refusal(r)
        if r.status_code != 200:
            raise WeioError(f"Gateway error {r.status_code}.")
        try:
            doc = r.json()
            if not isinstance(doc, dict) or "error" in doc or doc.get("object") != "list":
                raise ValueError("invalid registry")
            entries = doc.get("data")
            if not isinstance(entries, list):
                raise ValueError("invalid registry")
            models = []
            for item in entries:
                if not isinstance(item, dict):
                    continue
                model_id = item.get("id")
                description = item.get("description", "")
                availability = item.get("availability", "")
                if (isinstance(model_id, str) and model_id.strip()
                        and isinstance(description, str) and isinstance(availability, str)):
                    models.append({"id": model_id, "description": description, "availability": availability})
            if entries and not models:
                raise ValueError("registry has no usable entries")
            return models
        except (ValueError, TypeError) as e:
            raise WeioError("Unexpected model registry response.") from e

    def usage(self) -> dict:
        """Fetch account usage + limits."""
        try:
            r = httpx.get(f"{self.base}/usage", headers=self._headers(), timeout=15.0)
        except httpx.HTTPError as e:
            raise WeioError("Network error talking to the gateway.") from e
        check_request_refusal(r)
        if r.status_code == 403:
            raise WeioAuthError(f"Authentication refused ({r.status_code}). Check your API key.")
        if r.status_code != 200:
            raise WeioError(f"Gateway error {r.status_code}.")
        try:
            payload = r.json()
            if not isinstance(payload, dict) or 'error' in payload or payload.get('success') is False:
                raise WeioError("Unexpected account response shape.")
            return payload
        except (json.JSONDecodeError, ValueError, TypeError) as e:
            raise WeioError("Unexpected response shape.") from e

    def whoami(self) -> dict:
        """Read the authenticated usage response after validating account identity."""
        identity = self.usage()
        email, tier = identity.get("email"), identity.get("tier")
        org_name = identity.get("org_name")
        if (not isinstance(email, str) or not email.strip()
                or not isinstance(tier, str) or not tier.strip()
                or (org_name is not None and not isinstance(org_name, str))):
            raise WeioError("Unexpected account identity response.")
        return identity

    def ledger_entries(self, *, state: str | None = None, kind: str | None = None,
                       person: str | None = None, department: str | None = None,
                       limit: int = 15) -> dict:
        """Fetch unified org work ledger entries."""
        params = {
            "state": state or "",
            "kind": kind or "",
            "person": person or "",
            "department": department or "",
            "limit": str(limit),
        }
        url = self._public_url("ledger") + "?" + urlencode(params)
        try:
            r = httpx.get(url, headers=self._headers(), timeout=20.0)
        except httpx.HTTPError as e:
            raise WeioError("Network error talking to the gateway.") from e
        check_request_refusal(r)
        if r.status_code >= 400:
            raise WeioError(f"Gateway error {r.status_code}.")
        try:
            payload = r.json()
        except json.JSONDecodeError as e:
            raise WeioError("Unexpected response shape.") from e
        if not payload.get("success", True):
            raise WeioError("Ledger request failed.")
        return payload.get("data") or {}

    def ledger_rollup(self) -> dict:
        """Fetch unified org work ledger rollup totals."""
        try:
            r = httpx.get(self._public_url("ledger/rollup"), headers=self._headers(), timeout=20.0)
        except httpx.HTTPError as e:
            raise WeioError("Network error talking to the gateway.") from e
        check_request_refusal(r)
        if r.status_code >= 400:
            raise WeioError(f"Gateway error {r.status_code}.")
        try:
            payload = r.json()
        except json.JSONDecodeError as e:
            raise WeioError("Unexpected response shape.") from e
        if not payload.get("success", True):
            raise WeioError("Ledger request failed.")
        return payload.get("data") or {}

    def ping(self) -> bool:
        """Check that the gateway returns a model registry for the key."""
        try:
            self.models()
        except WeioError:
            return False
        return True

    def list_agents(self) -> list[dict]:
        """List the account's saved/deployed agents."""
        try:
            r = httpx.get(f"{self.base}/agents", headers=self._headers(), timeout=20.0)
        except httpx.HTTPError as e:
            raise WeioError("Network error talking to the gateway.") from e
        check_request_refusal(r)
        if r.status_code >= 400:
            raise WeioError(f"Gateway error {r.status_code}.")
        try:
            return r.json().get("data", [])
        except json.JSONDecodeError as e:
            raise WeioError("Unexpected response shape.") from e

    def get_agent(self, name_or_id: str) -> dict | None:
        """Resolve an agent by name (case-insensitive) or id."""
        for a in self.list_agents():
            if a.get("id") == name_or_id or (a.get("name", "").lower() == str(name_or_id).lower()):
                return a
        return None

    def run_agent(self, name_or_id: str, input_text: str = "") -> dict:
        """Run a hosted agent server-side; returns the completed run record."""
        try:
            r = httpx.post(f"{self.base}/agents/{name_or_id}/run", headers=self._headers(),
                           json={"input": input_text}, timeout=self.timeout)
        except httpx.HTTPError as e:
            raise WeioError("Network error talking to the gateway.") from e
        check_request_refusal(r)
        if r.status_code == 404:
            raise WeioError(f"Agent '{name_or_id}' was not found, or hosted agent runs are unavailable (404).")
        if r.status_code >= 400:
            raise WeioError(f"Gateway error {r.status_code}.")
        try:
            return r.json()
        except json.JSONDecodeError as e:
            raise WeioError("Unexpected response shape.") from e
