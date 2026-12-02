import io
import json
import sys

import pytest

from check_published_release import EXPECTED, main


@pytest.fixture
def metadata():
    return {
        "info": {"name": "weio-ai", "version": "1.0.6"},
        "urls": [
            {"filename": name, "digests": {"sha256": digest}, "yanked": False}
            for name, digest in reversed(tuple(EXPECTED.items()))
        ],
    }


def test_exact_public_pair(monkeypatch, capsys, metadata):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(metadata)))
    assert main() == 0
    output = capsys.readouterr()
    assert output.out.splitlines() == [f"{digest}  {name}" for name, digest in EXPECTED.items()]
    assert output.err == ""


@pytest.mark.parametrize(("change", "error"), [
    (lambda item: item["urls"].pop(), "missing a qualified file"),
    (lambda item: item["urls"][0].update(digests={"sha256": "0" * 64}), "digest differs"),
    (lambda item: item["urls"][0].update(yanked=True), "is yanked"),
    (lambda item: item["urls"].append(item["urls"][0]), "unexpected or duplicate"),
    (lambda item: item["urls"][0].update(filename="other.tar.gz"), "unexpected or duplicate"),
    (lambda item: item["info"].update(version="1.0.5"), "expected weio-ai version 1.0.6"),
    (lambda item: item["urls"][0].pop("digests"), "invalid package-index release metadata"),
])
def test_refuses_unverified_release(monkeypatch, capsys, metadata, change, error):
    change(metadata)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(metadata)))
    assert main() == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert error in output.err


def test_refuses_non_json(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("<fixture error page>"))
    assert main() == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "invalid package-index JSON" in output.err
