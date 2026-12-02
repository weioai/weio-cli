"""Optional read-only checks of public v1 routes or an isolated QA gateway."""

import argparse
import os
from urllib.parse import urlsplit

import httpx

PUBLIC_DISCOVERY = "https://api.weio.ai/v1"
PRODUCTION_HOSTS = {"weio.ai", "www.weio.ai", "app.weio.ai", "api.weio.ai"}
PROTECTED_READS = ("models", "usage")


def qa_base(value):
    """Accept explicitly configured HTTPS QA origins with the exact /v1 prefix."""
    try:
        url = urlsplit(value)
        host = url.hostname
        port = url.port
        if (url.scheme == "https" and host and host.rstrip(".") not in PRODUCTION_HOSTS
                and (port is None or port > 0) and url.username is None and url.password is None
                and url.path in ("/v1", "/v1/") and not url.query and not url.fragment
                and not any(char in value for char in ("\\", "%", "?", "#"))
                and all(33 <= ord(char) <= 126 for char in value)):
            return value.rstrip("/")
    except ValueError:
        pass
    raise ValueError("Set WEIO_QA_BASE_URL to an isolated HTTPS QA gateway ending in /v1.")


def probe_anonymous_reads(client, base):
    # Explicit requests omit client headers and cookies, including cookies set by QA.
    for route in PROTECTED_READS:
        try:
            request = httpx.Request("GET", f"{base}/{route}")
            response = client.send(request, auth=None, follow_redirects=False, stream=True)
            response.close()
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            print(f"FAIL anonymous GET /v1/{route} transport")
            return 1
        if response.status_code != 401:
            print(f"FAIL anonymous GET /v1/{route} HTTP {response.status_code}, expected 401")
            return 1
        print(f"PASS anonymous GET /v1/{route} HTTP 401")
    return 0


def nonempty_text(value):
    return isinstance(value, str) and bool(value.strip())


def valid_model_registry(data):
    entries = data.get("data")
    if data.get("object") != "list" or not isinstance(entries, list):
        return False
    return not entries or any(
        isinstance(item, dict) and nonempty_text(item.get("id"))
        and isinstance(item.get("description", ""), str) and isinstance(item.get("availability", ""), str)
        for item in entries
    )


def valid_account_usage(data):
    org_name = data.get("org_name")
    if (data.get("success") is False
            or not nonempty_text(data.get("email")) or not nonempty_text(data.get("tier"))
            or (org_name is not None and not isinstance(org_name, str))):
        return False
    limit = data.get("daily_token_limit")
    if type(limit) is int and limit == (1 << 31) - 1:
        return True  # Monthly plans use a sentinel in the legacy daily counters.
    values = (data.get("daily_tokens_used"), limit, data.get("daily_tokens_remaining"))
    return all(type(value) is int and 0 <= value < (1 << 63) for value in values)


def probe(client, base, key):
    if probe_anonymous_reads(client, base):
        return 1
    for route in PROTECTED_READS:
        try:
            request = httpx.Request("GET", f"{base}/{route}", headers={"Authorization": f"Bearer {key}"})
            response = client.send(request, auth=None, follow_redirects=False)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            print(f"FAIL GET /v1/{route} transport")
            return 1
        if response.status_code != 200:
            print(f"FAIL GET /v1/{route} HTTP {response.status_code}")
            return 1
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or "error" in data:
            print(f"FAIL GET /v1/{route} response shape")
            return 1
        validator = valid_model_registry if route == "models" else valid_account_usage
        if not validator(data):
            print(f"FAIL GET /v1/{route} response shape")
            return 1
        print(f"PASS GET /v1/{route}")
    return 0


def probe_public_discovery(client, *, expect_protected=False):
    try:
        request = httpx.Request("GET", PUBLIC_DISCOVERY)
        response = client.send(request, auth=None, follow_redirects=False, stream=expect_protected)
        if expect_protected:
            response.close()
    except httpx.HTTPError:
        print("FAIL public GET /v1 transport")
        return 1
    if expect_protected:
        if response.status_code in (401, 429):
            print(f"PASS anonymous GET /v1 HTTP {response.status_code}")
            return 0
        print(f"FAIL anonymous GET /v1 HTTP {response.status_code}, expected 401 or 429")
        return 1
    if response.status_code != 200:
        print(f"FAIL public GET /v1 HTTP {response.status_code}")
        return 1
    try:
        document = response.json()
    except ValueError:
        document = None
    if not isinstance(document, dict) or "error" in document or document.get("tool_calling") is not True:
        print("FAIL public GET /v1 missing advertised tool-calling capability")
        return 1
    print("PASS public GET /v1 HTTP 200 tool_calling=true")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--public-discovery", action="store_true",
                      help="Check the public GET /v1 capability without credentials.")
    mode.add_argument("--r10-discovery", action="store_true",
                      help="Check that r10 GET /v1 returns 401 or 429 without a bearer.")
    mode.add_argument("--public-auth-check", action="store_true",
                      help="Check that public GET /v1/models and /v1/usage refuse anonymous requests.")
    mode.add_argument("--live-readonly", action="store_true",
                      help="Use WEIO_QA_API_KEY and WEIO_QA_BASE_URL for GET models and usage.")
    args = parser.parse_args(argv)
    if args.public_discovery or args.r10_discovery or args.public_auth_check:
        with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as client:
            if args.public_discovery or args.r10_discovery:
                return probe_public_discovery(client, expect_protected=args.r10_discovery)
            return probe_anonymous_reads(client, PUBLIC_DISCOVERY)
    if not args.live_readonly:
        print("SKIP live check. See --help for the read-only probes.")
        return 0
    key = os.environ.get("WEIO_QA_API_KEY", "").strip()
    if not key:
        print("SKIP live check. WEIO_QA_API_KEY is missing.")
        return 0
    if not all(33 <= ord(char) <= 126 for char in key):
        print("FAIL invalid QA credential format")
        return 2
    try:
        base = qa_base(os.environ.get("WEIO_QA_BASE_URL", ""))
    except ValueError as exc:
        print(str(exc))
        return 2
    with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as client:
        return probe(client, base, key)


if __name__ == "__main__":
    raise SystemExit(main())
