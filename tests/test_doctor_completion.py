"""Offline diagnostics and shell completion checks."""

import argparse
import os
import platform
import shutil
import ssl
import subprocess

import httpx
import pytest

from weio_cli import __version__, cli, completion, config, settings, updater


@pytest.mark.parametrize("status,credential", [(200, False), (401, True), (307, True), (503, True)])
def test_doctor_reads_gateway_without_auth_or_body(monkeypatch, capsys, tmp_path, status, credential):
    base = "https://gateway.example.test/v1"
    monkeypatch.setenv("WEIO_CONFIG_DIR", str(tmp_path / "doctor path"))
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy-user:proxy-fixture@proxy.example.test")
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "ca-fixture.pem"))
    if credential:
        monkeypatch.setenv("WEIO_API_KEY", "doctor-fixture-key")
    monkeypatch.setattr(updater, "update_notice", lambda: pytest.fail("doctor requested an update"))
    monkeypatch.setattr(settings, "load", lambda: pytest.fail("doctor read coding settings"))
    netrc_path = tmp_path / "netrc-fixture"
    netrc_path.write_text("machine gateway.example.test login qa-fixture password qa-fixture\n", encoding="utf-8")
    if os.name == "posix":
        netrc_path.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc_path))
    original_client = httpx.Client
    requests = []

    class UnreadBody(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("doctor read the response body")

    def respond(request):
        requests.append(request)
        return httpx.Response(status, headers={"Location": "https://redirect.example.test/v1"},
                              stream=UnreadBody())

    def client(**options):
        assert type(options.pop("auth")) is httpx.Auth
        assert options == {"timeout": 5.0, "follow_redirects": False, "trust_env": True}
        return original_client(transport=httpx.MockTransport(respond), **options)

    monkeypatch.setattr(httpx, "Client", client)
    assert cli.main(["doctor", "--base", base]) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert f"Weio CLI: {__version__}" in output.out
    assert f"Python: {platform.python_version()}" in output.out
    assert f"Config directory: {tmp_path / 'doctor path'}" in output.out
    assert f"API key: {'PRESENT' if credential else 'ABSENT'}" in output.out
    assert "Proxy environment: PRESENT" in output.out and "TLS trust overrides: PRESENT" in output.out
    assert "local check only. Run `weio ping` to verify." in output.out
    assert f"API: REACHABLE (HTTP {status}, unauthenticated probe)" in output.out
    assert all(value not in output.out for value in ("doctor-fixture-key", "proxy-fixture", "ca-fixture.pem"))
    request, = requests
    assert (request.method, str(request.url), request.content) == ("GET", base, b"")
    assert "authorization" not in request.headers and "cookie" not in request.headers
    assert not (tmp_path / "doctor path").exists()


@pytest.mark.parametrize("failure,message", [
    (httpx.ReadTimeout("private fixture"), "request timed out"),
    (httpx.ProxyError("private fixture"), "proxy connection failed"),
    (ssl.SSLCertVerificationError("private fixture"), "TLS verification or handshake failed"),
    (OSError("private fixture"), "connection or configuration error"),
])
def test_doctor_connection_errors_hide_private_details(monkeypatch, capsys, failure, message):
    def fail(**_):
        raise failure

    monkeypatch.setattr(httpx, "Client", fail)
    assert cli.main(["doctor", "--base", "https://gateway.example.test/v1"]) == 1
    output = capsys.readouterr()
    assert f"API: UNREACHABLE ({message})" in output.out
    assert "private fixture" not in output.out + output.err


def test_doctor_rejects_invalid_base_and_redacts_matching_path(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("WEIO_CONFIG_DIR", str(tmp_path / "doctor-fixture-key"))
    monkeypatch.setenv("WEIO_API_KEY", "doctor-fixture-key")
    monkeypatch.setattr(httpx, "Client", lambda **_: pytest.fail("invalid base reached the network"))
    assert cli.main(["doctor", "--base", "https://invalid-fixture@example.test/v1"]) == 1
    output = capsys.readouterr()
    assert "API key: PRESENT" in output.out and "Config directory:" in output.out
    assert "[redacted]" in output.out and "Invalid gateway base" in output.out
    assert "invalid-fixture" not in output.out and "doctor-fixture-key" not in output.out


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_completion_scripts_include_current_commands(monkeypatch, capsys, shell):
    monkeypatch.setattr(updater, "update_notice", lambda: pytest.fail("completion requested an update"))
    assert cli.main(["completion", shell]) == 0
    out, err = capsys.readouterr()
    assert err == ""
    flag = "-l 'local'" if shell == "fish" else "--local"
    assert all(word in out for word in ("doctor", "completion", "agent", "list", "run", flag))
    assert "loopback" not in out


@pytest.mark.parametrize("shell,probe", [
    ("bash", 'source "$1"; COMP_WORDS=(weio --key agent agent run --lo); COMP_CWORD=5; '
             '_weio_complete; printf "%s\\n" "${COMPREPLY[@]}"'),
    ("zsh", 'compdef() { :; }; compadd() { shift; printf "%s\\n" "$@"; }; source "$1"; '
            'words=(weio --key agent agent run --lo); CURRENT=6; _weio_complete'),
    ("fish", 'source "$argv[1]"; complete -C "weio --key agent agent run --lo"'),
])
def test_native_shell_completion_selects_nested_options(capsys, tmp_path, shell, probe):
    if os.name != "posix":
        pytest.skip("native shell execution fixtures use POSIX paths")
    executable = shutil.which(shell)
    if executable is None:
        pytest.skip(f"{shell} is unavailable")
    assert cli.main(["completion", shell]) == 0
    script = tmp_path / "_weio"
    script.write_text(capsys.readouterr().out, encoding="utf-8")
    shell_flags = {"bash": ["--noprofile", "--norc"], "zsh": ["-f"], "fish": ["--no-config"]}
    argv = [executable, *shell_flags[shell], "-c", probe]
    if shell != "fish":
        argv.append("weio-completion-test")
    result = subprocess.run([*argv, script], capture_output=True, text=True, timeout=5, check=True)
    assert "--local" in result.stdout.split() and "--person" not in result.stdout.split()
    assert result.stderr == ""


def test_doctor_redacts_nonwinning_credentials(monkeypatch, capsys, tmp_path):
    env_key = "environment-fixture"
    saved_key = "saved-fixture"
    monkeypatch.setenv("WEIO_CONFIG_DIR", str(tmp_path / env_key / saved_key))
    monkeypatch.setenv("WEIO_API_KEY", env_key)
    config.save(key=saved_key)
    assert cli.main(["doctor", "--key", "flag-fixture", "--base", "bad-base"]) == 1
    out = capsys.readouterr().out
    assert "Config directory: [redacted]" in out
    assert env_key not in out and saved_key not in out and "flag-fixture" not in out


def test_doctor_help_labels_only_relevant_options():
    command = next(action.choices["doctor"] for action in cli.build_parser()._actions
                   if isinstance(action, argparse._SubParsersAction))
    help_text = command.format_help()
    assert "--key" in help_text and "--base" in help_text
    assert "probe sends no API key" in " ".join(help_text.split())
    for flag in ("--yolo", "--dangerously-skip-permissions", "--theme", "--model", "--max-tokens"):
        assert flag not in help_text


def test_completion_python_api_rejects_unsupported_shell():
    with pytest.raises(ValueError, match="unsupported completion shell"):
        completion.render_completion(cli.build_parser(), "other")


def test_bash_completion_handles_custom_ifs_and_command_word(tmp_path):
    bash = shutil.which("bash")
    if os.name != "posix" or bash is None:
        pytest.skip("Bash completion fixture requires Bash on POSIX")
    script = tmp_path / "completion.bash"
    script.write_text(completion.render_completion(cli.build_parser(), "bash"), encoding="utf-8")
    probe = r'''source "$1"
IFS=$'
'
COMP_WORDS=(weio doc)
COMP_CWORD=1
_weio_complete
[[ "${COMPREPLY[*]}" == doctor ]] || exit 1
COMP_CWORD=0
_weio_complete
[[ ${#COMPREPLY[@]} == 0 ]]
'''
    subprocess.run([bash, "--noprofile", "--norc", "-c", probe, "weio-bash-test", script],
                   check=True, timeout=5, capture_output=True)


def test_zsh_completion_supports_autoload_and_word_bounds(tmp_path):
    zsh = shutil.which("zsh")
    if os.name != "posix" or zsh is None:
        pytest.skip("Zsh completion fixture requires Zsh on POSIX")
    script = tmp_path / "_weio"
    script.write_text(completion.render_completion(cli.build_parser(), "zsh"), encoding="utf-8")
    probe = r'''compadd() { shift; printf '%s\n' "$@" }
fpath=("$1" $fpath)
autoload -Uz _weio
words=(weio agent run --lo)
CURRENT=4
_weio
_weio
CURRENT=1
_weio
'''
    result = subprocess.run([zsh, "-f", "-c", probe, "weio-zsh-test", tmp_path],
                            check=True, text=True, timeout=5, capture_output=True)
    assert result.stdout.split().count("--local") == 2
    assert result.stderr == ""


def test_fish_completion_quotes_literal_choices(tmp_path):
    fish = shutil.which("fish")
    if os.name != "posix" or fish is None:
        pytest.skip("Fish completion fixture requires Fish on POSIX")
    parser = argparse.ArgumentParser()
    parser.add_argument("--value")
    choices = ["quo'te", "back\\slash", "two words"]
    parser.add_argument("choice", choices=choices)
    script = tmp_path / "completion.fish"
    script.write_text(completion.render_completion(parser, "fish"), encoding="utf-8")
    probe = 'source "$argv[1]"; complete -C "weio "'
    result = subprocess.run([fish, "--no-config", "-c", probe, script],
                            check=True, text=True, timeout=5, capture_output=True)
    assert set(choices).issubset(result.stdout.splitlines())
    assert result.stderr == ""
