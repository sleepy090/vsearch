from __future__ import annotations

import builtins

import pytest


def _patch_input(monkeypatch, values: list[str]):
    it = iter(values)

    def fake(prompt=""):
        return next(it, "q")

    monkeypatch.setattr(builtins, "input", fake)


def test_select_pipe_enter_picks_first(monkeypatch):
    from vsearch.selector import select

    _patch_input(monkeypatch, [""])
    item, action = select(
        ["a", "b"],
        line=lambda s: s,
        title="t",
        enter_help="выбрать",
    )
    assert item == "a"
    assert action == "enter"


def test_select_pipe_number(monkeypatch):
    from vsearch.selector import select

    _patch_input(monkeypatch, ["2"])
    item, action = select(["a", "b"], line=lambda s: s)
    assert item == "b"


def test_select_pipe_key_prefix(monkeypatch):
    from vsearch.selector import select

    _patch_input(monkeypatch, ["x2"])
    item, action = select(
        ["a", "b"], line=lambda s: s, keys={"x": "действие"}
    )
    assert item == "b"
    assert action == "x"


def test_select_pipe_back(monkeypatch):
    from vsearch.selector import select

    _patch_input(monkeypatch, ["q"])
    item, action = select(["a", "b"], line=lambda s: s)
    assert item is None
    assert action == "q"


def test_select_empty():
    from vsearch.selector import select

    item, action = select([], line=lambda s: s)
    assert item is None
    assert action == "q"


def test_fast_arrows(monkeypatch):
    import os
    import pty
    from vsearch import selector

    master, slave = pty.openpty()
    try:
        with os.fdopen(slave, "rb") as stream:
            monkeypatch.setattr(selector.sys, "stdin", stream)
            os.write(master, b"\x1b[B\x1b[A\r")
            assert selector.read_key() == "down"
            assert selector.read_key() == "up"
            assert selector.read_key() == "enter"
    finally:
        os.close(master)


def test_scrolled_selection(monkeypatch):
    from io import StringIO
    from vsearch import selector

    output = StringIO()
    monkeypatch.setenv("TERM", "xterm-256color")
    console = selector.Console(file=output, width=44, height=10, force_terminal=True, force_interactive=True)
    monkeypatch.setattr(selector, "console", console)
    monkeypatch.setattr(selector.sys.stdin, "isatty", lambda: True)
    keys = iter(["up", "enter"])
    monkeypatch.setattr(selector, "read_key", lambda: next(keys))
    result = selector.select(list(range(50)), line=lambda i: f"Фильм [{i}]", subline=str)
    assert result == (49, "enter")
    assert "Фильм [49]" in output.getvalue()
    assert "50 / 50" in output.getvalue()


@pytest.mark.parametrize("width,height", [(80, 24), (36, 16), (24, 12)])
def test_banner_fits(width, height):
    from io import StringIO
    from rich.console import Console
    from vsearch.display import banner

    output = StringIO()
    rows = banner(Console(file=output, width=width, height=height))
    lines = output.getvalue().splitlines()
    assert len(lines) == rows
    assert rows >= (3 if height >= 16 else 1)
    assert all(len(line) <= width for line in lines)
