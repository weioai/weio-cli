"""Tests for unit-testable TUI input helpers."""
from __future__ import annotations

from functools import partial
from pathlib import Path
import sys
from types import SimpleNamespace

from prompt_toolkit.input.base import DummyInput
from prompt_toolkit.output.base import DummyOutput

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from weio_cli import tui  # noqa: E402
from weio_cli.client import WeioClient  # noqa: E402


class FakeBuffer:
    def __init__(self):
        self.text = ""
        self.submitted = False

    def insert_text(self, text):
        self.text += text

    def validate_and_handle(self):
        self.submitted = True


class FakeEvent:
    def __init__(self):
        self.current_buffer = FakeBuffer()


def test_alt_enter_handler_inserts_newline_without_submitting():
    event = FakeEvent()

    tui._insert_newline(event)

    assert event.current_buffer.text == "\n"
    assert event.current_buffer.submitted is False


def test_enter_handler_submits_without_mutating_text():
    event = FakeEvent()
    event.current_buffer.text = "line one\nline two"

    tui._submit_input(event)

    assert event.current_buffer.text == "line one\nline two"
    assert event.current_buffer.submitted is True


def test_interactive_coder_creates_prompt_session(monkeypatch, tmp_path):
    prompt_session = tui.PromptSession
    monkeypatch.setattr(tui.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(tui.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(tui, "PromptSession", partial(prompt_session, input=DummyInput(), output=DummyOutput()))
    client = WeioClient("prompt-fixture", "https://fixture.example.test/v1")

    agent = tui.AgentTUI(client, tmp_path, {})

    assert isinstance(agent._session, prompt_session)
    assert agent._session.multiline is True
