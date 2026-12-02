"""Verify that PyPI lists the exact qualified weio-ai 1.0.6 release pair."""

import json
import sys


EXPECTED = {
    "weio_ai-1.0.6-py3-none-any.whl": "72ea57f12492ae9442beb87a28dc0be6ea739612726ba3367c6c22ae9280ce44",
    "weio_ai-1.0.6.tar.gz": "27385a83ec1a15e66b383dec436299d4d2f11f65689736e8ea0748a98b0880bc",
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
