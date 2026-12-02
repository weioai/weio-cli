"""Check rendered help for the root command and every registered subcommand."""

import argparse
import json
from pathlib import Path

import pytest

from weio_cli import cli


SNAPSHOTS = json.loads(Path(__file__).with_name("cli_help.json").read_text(encoding="utf-8"))


def command_paths(parser, path="weio"):
    yield path
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                yield from command_paths(child, f"{path} {name}")


def test_help_snapshots_cover_the_parser_tree():
    assert set(command_paths(cli.build_parser())) == SNAPSHOTS.keys()


@pytest.mark.parametrize("command,expected", SNAPSHOTS.items(), ids=SNAPSHOTS.keys())
def test_help_snapshot(monkeypatch, capsys, command, expected):
    monkeypatch.setenv("COLUMNS", "88")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    with pytest.raises(SystemExit) as stop:
        cli.main([*command.split()[1:], "--help"])
    assert stop.value.code == 0
    output = capsys.readouterr()
    assert output.err == ""
    # Python 3.9 labels this section differently in argparse.
    actual = output.out.replace("\noptional arguments:\n", "\noptions:\n")
    assert actual == expected
