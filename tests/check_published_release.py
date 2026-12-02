"""Verify that PyPI lists the exact qualified weio-ai 1.0.6 release pair."""

import json
import sys


EXPECTED = {
    "weio_ai-1.0.6-py3-none-any.whl": "55c6d67aca874abd2d32a99cc01d2c6af287477267b7ff08ccee7dc24d3749b4",
    "weio_ai-1.0.6.tar.gz": "72c441236c90bb0ee45303998713dace79f6bf744b395a659d1c40b61aa3faef",
}


def verify_metadata(payload):
    info = payload["info"]
    if info["name"] != "weio-ai" or info["version"] != "1.0.6":
        raise ValueError("expected weio-ai version 1.0.6")
    seen = set()
    for artifact in payload["urls"]:
        filename = artifact["filename"]
        if filename not in EXPECTED or filename in seen:
            raise ValueError("unexpected or duplicate release filename")
        if artifact["digests"]["sha256"] != EXPECTED[filename]:
            raise ValueError("published file digest differs from its qualified pin")
        if artifact["yanked"] is not False:
            raise ValueError("published file is yanked or has no valid yank state")
        seen.add(filename)
    if seen != EXPECTED.keys():
        raise ValueError("release is missing a qualified file")


def main():
    try:
        payload = json.load(sys.stdin)
    except (UnicodeError, json.JSONDecodeError):
        print("FAIL invalid package-index JSON", file=sys.stderr)
        return 1
    try:
        verify_metadata(payload)
    except (AttributeError, KeyError, TypeError):
        print("FAIL invalid package-index release metadata", file=sys.stderr)
        return 1
    except ValueError as error:
        print(f"FAIL {error}", file=sys.stderr)
        return 1
    for name, digest in EXPECTED.items():
        print(f"{digest}  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
