"""Exercise platform-dependent CLI behavior with local synthetic inputs."""

import io
import json
import os
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace

import pytest

from weio_cli import cli, config, settings, tui, updater


@pytest.mark.parametrize(("platform", "home"), [
    ("win32", PureWindowsPath("C:/Users/José Example")),
    ("darwin", PurePosixPath("/Users/José Example")),
])
def test_default_config_paths_share_platform_home(monkeypatch, platform, home):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.delenv("WEIO_CONFIG_DIR")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    assert config._file() == home / ".weio" / "config.json"
    assert settings._file() == home / ".weio" / "settings.json"


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_utf8_config_override_needs_no_home_or_locale(monkeypatch, tmp_path, platform):
    monkeypatch.setattr(sys, "platform", platform)
    directory = tmp_path / "custom config é"
    monkeypatch.setenv("WEIO_CONFIG_DIR", str(directory))

    def unavailable_home(cls):
        pytest.fail("config override must work without a home directory")

    monkeypatch.setattr(Path, "home", classmethod(unavailable_home))
    model = "modèle-東京"
    email = "josé@example.invalid"
    config._write_file({"api_key": "fixture-key", "account_email": email})
    settings.save({"model": model})
    assert config._file().parent == settings._file().parent == directory
    assert config.current_identity()["email"] == email
    assert settings.load()["model"] == model

    # Model UTF-8 JSON written by a config editor while Python's locale is CP1252.
    config._file().write_bytes(json.dumps({"account_email": email}, ensure_ascii=False).encode("utf-8"))
    settings._file().write_bytes(json.dumps({"model": model}, ensure_ascii=False).encode("utf-8"))
    original_read = type(tmp_path).read_text

    def legacy_read(path, encoding=None, errors=None):
        return original_read(path, encoding=encoding or "cp1252", errors=errors)

    monkeypatch.setattr(type(tmp_path), "read_text", legacy_read)
    assert config.current_identity()["email"] == email
    assert settings.load()["model"] == model


@pytest.mark.parametrize("platform", ["win32", "darwin"])
@pytest.mark.parametrize(("tty", "term", "no_color", "colored"), [
    (True, "xterm", None, True),
    (False, "xterm", None, False),
    (True, "dumb", None, False),
    (True, "xterm", "1", False),
])
def test_color_tracks_output_and_terminal_environment(monkeypatch, platform, tty, term, no_color, colored):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(isatty=lambda: tty))
    monkeypatch.setenv("TERM", term)
    monkeypatch.delenv("NO_COLOR", raising=False)
    if no_color is not None:
        monkeypatch.setenv("NO_COLOR", no_color)

    for format_text in (cli._c, tui._c):
        output = format_text("ready", "success")
        if colored:
            assert output.startswith("\x1b[")
            assert output.endswith("ready\x1b[0m")
        else:
            assert output == "ready"


@pytest.mark.parametrize(("platform", "encoding"), [("win32", "cp1252"), ("darwin", "ascii")])
def test_cli_output_under_legacy_encodings(monkeypatch, platform, encoding):
    monkeypatch.setattr(sys, "platform", platform)
    with io.TextIOWrapper(io.BytesIO(), encoding=encoding) as stdout, \
         io.TextIOWrapper(io.BytesIO(), encoding=encoding) as stderr:
        with monkeypatch.context() as local:
            local.setattr(sys, "stdout", stdout)
            local.setattr(sys, "stderr", stderr)
            with pytest.raises(SystemExit) as help_exit:
                cli.main(["--help"])
            with pytest.raises(SystemExit) as error_exit:
                cli.main(["completion", "東京"])
        assert help_exit.value.code == 0
        assert error_exit.value.code == 2
        assert stdout.encoding == stderr.encoding == encoding
        stdout.flush()
        stderr.flush()
        assert b"usage: weio" in stdout.buffer.getvalue()
        assert b"\\u6771\\u4eac" in stderr.buffer.getvalue()


def test_empty_config_override_uses_home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    monkeypatch.setenv("WEIO_CONFIG_DIR", "")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    assert config._file() == home / ".weio" / "config.json"
    assert settings._file() == home / ".weio" / "settings.json"


def test_update_cache_uses_explicit_config_dir_and_utf8(monkeypatch, tmp_path):
    directory = tmp_path / "café"
    monkeypatch.setenv("WEIO_CONFIG_DIR", str(directory))
    monkeypatch.delenv("WEIO_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: pytest.fail("override consulted home")))
    monkeypatch.setattr(updater, "fetch_latest", lambda: "9.1.0")
    assert updater.check_for_update("1.0.7") == "9.1.0"
    cache = directory / "update_check.json"
    assert json.loads(cache.read_text(encoding="utf-8"))["latest"] == "9.1.0"
    monkeypatch.setattr(updater, "fetch_latest", lambda: pytest.fail("cache was ignored"))
    assert updater.check_for_update("1.0.7") == "9.1.0"
    if os.name == "posix":
        assert directory.stat().st_mode & 0o077 == 0


def test_settings_creates_private_config_dir(monkeypatch, tmp_path):
    directory = tmp_path / "settings"
    monkeypatch.setenv("WEIO_CONFIG_DIR", str(directory))
    assert settings.save({"model": "auto"}) == directory / "settings.json"
    if os.name == "posix":
        assert directory.stat().st_mode & 0o077 == 0
