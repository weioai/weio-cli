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
        if route == "models":
            valid = data.get("object") == "list" and isinstance(data.get("data"), list)
        else:
            valid = isinstance(data.get("tier"), str) and bool(data["tier"]) and data.get("success") is not False
        if not valid:
            print(f"FAIL GET /v1/{route} response shape")
            return 1
        print(f"PASS GET /v1/{route}")
    return 0


def probe_public_discovery(client):
    try:
        request = httpx.Request("GET", PUBLIC_DISCOVERY)
        response = client.send(request, auth=None, follow_redirects=False)
    except httpx.HTTPError:
        print("FAIL public GET /v1 transport")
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
    mode.add_argument("--public-auth-check", action="store_true",
                      help="Check that public GET /v1/models and /v1/usage refuse anonymous requests.")
    mode.add_argument("--live-readonly", action="store_true",
                      help="Use WEIO_QA_API_KEY and WEIO_QA_BASE_URL for GET models and usage.")
    args = parser.parse_args(argv)
    if args.public_discovery or args.public_auth_check:
        with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as client:
            if args.public_discovery:
                return probe_public_discovery(client)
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
