"""Verify package README and CLI claims against the supported paths."""
from __future__ import annotations

import io
import json
import re
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "src"))

from weio_cli import agent, cli, tui  # noqa: E402

BARE_KEYS_URL_RE = re.compile(r"https://app\.weio\.ai/keys(?![/\w-])")


def test_r6_readme_uses_workspace_keys_and_excludes_bare_404_keys_url():
    readme = (ROOT_DIR / "README.md").read_text(encoding="utf-8")
    assert "https://app.weio.ai/workspace/keys" in readme
    assert BARE_KEYS_URL_RE.search(readme) is None


def test_r6_cli_source_uses_workspace_keys_and_excludes_bare_404_keys_url():
    cli_src = (ROOT_DIR / "src" / "weio_cli" / "cli.py").read_text(encoding="utf-8")
    assert "https://app.weio.ai/workspace/keys" in cli_src
    assert BARE_KEYS_URL_RE.search(cli_src) is None


def test_readme_uses_account_onboarding_without_stale_launch_claims():
    readme = (ROOT_DIR / "README.md").read_text(encoding="utf-8")
    normalized = " ".join(readme.lower().split())
    assert ("closed " + "beta") not in normalized
    assert ("purchases are " + "paused") not in normalized
    assert "https://app.weio.ai/login" in readme
    assert "https://weio.ai/docs" in readme
    assert ("closed " + "beta") not in (ROOT_DIR / "src/weio_cli/cli.py").read_text(encoding="utf-8").lower()
    assert "weio login                 # get a short code" in readme
    assert "sign in with google" in normalized
    assert "eligible plans" in normalized
    assert "https://app.weio.ai/cli/device" in readme
    for forbidden in (
        "is live now",
        "Active open consumer tiers",
        "UNSIGNED",
        "standalone prebuilt binaries and platform packages are distributed",
        "weio login --loopback",
        "https://app.weio.ai/cli/auth",
        "https://weio.ai/download",
        "most capable model",
        "like " + "Claude Code / Codex",
        "with a human founder",
        "weio.ai/pricing",
    ):
        assert forbidden not in readme, f"forbidden claim string found: {forbidden}"


def test_r6_readme_limits_platform_claim_to_linux_python_and_discloses_ai():
    readme = (ROOT_DIR / "README.md").read_text(encoding="utf-8")
    normalized = " ".join(readme.split())
    assert "The verified install and API-key workflow covers Linux with Python 3.9+." in normalized
    assert "The wheel and source distribution are Python packages." in normalized
    assert "Standalone installers are not available yet." in normalized
    assert "[Weio Coder docs](https://weio.ai/docs#weio-coder)" in readme
    assert "Weio is an AI native company operated by human and AI staff." in normalized
    assert "Human staff oversee AI agent operations." in normalized


def test_readme_distinguishes_edit_approval_and_shell_permissions():
    readme = " ".join((ROOT_DIR / "README.md").read_text(encoding="utf-8").split())
    assert "default `suggest` approval, file edits are shown as a diff and require confirmation" in readme
    assert "default to `auto-edit` and apply file edits without prompting" in readme
    assert "Add `--auto` or `--yolo` to also run shell commands without prompting" in readme
    for name in ("find", "delete_file", "move_file"):
        assert name in readme
    assert "Shell commands can access any path those permissions allow." in readme
    assert "Model selection defaults to `auto` (server routing)" in readme
    assert "Run `weio models` to list model IDs available to your signed-in account" in readme


def test_r6_login_no_browser_prompt_displays_workspace_keys(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("WEIO_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("WEIO_BASE", "https://example.test/v1")
    monkeypatch.setenv("WEIO_NO_UPDATE_CHECK", "1")
    monkeypatch.delenv("WEIO_API_KEY", raising=False)

    class FakeResp:
        def __init__(self, payload, status_code=200):
            self._payload = payload
            self.status_code = status_code
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

    def fake_get(url, headers=None, timeout=None):
        if url.endswith("/models"):
            return FakeResp({"object": "list", "data": []}, 200)
        if url.endswith("/usage"):
            return FakeResp({"email": "beta" + chr(64) + "example.test", "tier": "lite", "org_name": None}, 200)
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr("httpx.get", fake_get)
    synth_key = "weio_" + "sk_r6_beta_fixture"
    terminal = io.StringIO()
    monkeypatch.setattr(terminal, "isatty", lambda: True)
    monkeypatch.setattr(cli.sys, "stdin", terminal)
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: synth_key)

    rc = cli.main(["login", "--no-browser"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "https://app.weio.ai/workspace/keys" in out
    assert BARE_KEYS_URL_RE.search(out) is None


def test_r6_login_parser_includes_device_flag_and_mentions_workspace_keys():
    parser = cli.build_parser()
    subparsers_actions = [a for a in parser._actions if hasattr(a, "choices") and a.choices]
    login_parser = subparsers_actions[0].choices["login"]
    help_text = login_parser.format_help()
    assert "--device" in help_text
    assert "--loopback" not in help_text
    assert "--loopback" not in parser.format_help()
    assert parser.parse_args(["login", "--loopback"]).loopback
    assert "/cli/auth" not in help_text
    assert "Workspace Keys" in help_text
    assert "Teams" not in help_text
    assert "https://app.weio.ai/cli/device" in help_text
    assert "--no-browser" in help_text
    assert "--api-key" in help_text
    assert "https://app.weio.ai/workspace/keys" in help_text
    assert (ROOT_DIR / "src" / "weio_cli" / "device_login.py").exists()



def test_agent_help_and_prompt_describe_hosted_and_org_availability():
    parser = cli.build_parser()
    commands = next(a.choices for a in parser._actions if "agent" in (a.choices or {}))
    agent_parser = commands["agent"]
    run_parser = next(a.choices["run"] for a in agent_parser._actions if "run" in (a.choices or {}))
    for help_text in (agent_parser.format_help(), run_parser.format_help()):
        assert "Hosted agent runs are not available yet (404 coming_soon)." in " ".join(help_text.split())
    assert "when org access is enabled" in " ".join(parser.format_help().split())
    prompt = agent.system_prompt(Path("."))
    assert "Hosted /v1/agents runs are not available yet (404 coming_soon)." in prompt
    assert "GET /v1/agents" not in prompt
    assert "POST /v1/agents" not in prompt
    assert "like " + "Claude Code" not in (agent.__doc__ or "") + (tui.__doc__ or "")
    assert tui._agent_model("") == "auto"
