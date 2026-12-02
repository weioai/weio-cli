"""Read-only diagnostics for the CLI environment and gateway."""

import os
import platform
import ssl

import httpx

from . import __version__, config
from .client import WeioError, WeioRateLimitError, check_request_refusal, validate_gateway_base


def _connection_diagnosis(error: Exception) -> str:
    if isinstance(error, httpx.TimeoutException):
        return "request timed out"
    if isinstance(error, httpx.ProxyError):
        return "proxy connection failed"
    cause = error.__cause__
    if any(isinstance(item, ssl.SSLError) for item in (error, cause, getattr(cause, "__cause__", None))):
        return "TLS verification or handshake failed"
    return "connection or configuration error"


def diagnose(args) -> int:
    key_sources = (
        getattr(args, "key", None),
        os.environ.get("WEIO_API_KEY"),
        config._read_file().get("api_key"),
    )
    keys = [key for key in key_sources if isinstance(key, str) and key]
    directory = str(config._dir())
    if any(key in directory for key in keys):
        directory = "[redacted]"
    print(f"Weio CLI: {__version__}")
    print(f"Python: {platform.python_version()}")
    print("Config directory: " + "".join(char if char.isprintable() else ascii(char)[1:-1]
                                          for char in directory))
    print(f"API key: {'PRESENT' if keys else 'ABSENT'} (local check only. Run `weio ping` to verify.)")
    proxy = any(os.environ.get(name) for name in (
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    ))
    tls = any(os.environ.get(name) for name in ("SSL_CERT_FILE", "SSL_CERT_DIR"))
    print(f"Proxy environment: {'PRESENT' if proxy else 'ABSENT'}")
    print("Proxy hint: check HTTP_PROXY, HTTPS_PROXY, ALL_PROXY and NO_PROXY.")
    print(f"TLS trust overrides: {'PRESENT' if tls else 'ABSENT'}")
    print("TLS hint: check SSL_CERT_FILE or SSL_CERT_DIR on HTTPS failures.")

    try:
        base = validate_gateway_base(config.resolve_base(getattr(args, "base", None)))
    except WeioError as error:
        print(f"API: UNREACHABLE ({error})")
        return 1
    try:
        with httpx.Client(timeout=5.0, follow_redirects=False, trust_env=True, auth=httpx.Auth()) as client:
            with client.stream("GET", base) as response:
                print(f"API: REACHABLE (HTTP {response.status_code}, unauthenticated probe)")
                if response.status_code == 401:
                    print("API key required. Run `weio login` to add a key or `weio ping` to check your configured key.")
                elif response.status_code == 429:
                    check_request_refusal(response)
    except WeioRateLimitError as error:
        print(error)
        return 1
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, ImportError) as error:
        print(f"API: UNREACHABLE ({_connection_diagnosis(error)})")
        return 1
    return 0
