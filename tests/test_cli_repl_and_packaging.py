"""Unit tests for Phase 9: interactive omnipost> REPL shell and packaging assets."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from scripts import cli

ROOT = Path(__file__).resolve().parent.parent


def test_interactive_repl_runs_multiple_commands_and_exits(capsys):
    dispatched: list[list[str]] = []

    def fake_dispatch(tokens: list[str]) -> int:
        dispatched.append(tokens)
        return 0

    with patch("builtins.input", side_effect=["status", "4", "help", "exit"]), patch(
        "scripts.cli._dispatch", side_effect=fake_dispatch
    ):
        rc = cli.main([])

    assert rc == 0
    assert dispatched == [["status"], ["browser", "open"]]
    out = capsys.readouterr().out
    assert "Setup & Health:" in out
    assert "Goodbye." in out


def test_packaging_installers_and_zip_wrappers_exist():
    for fname in ("install.ps1", "install.sh", "omnipost.bat", "omnipost.sh", "pyproject.toml"):
        p = ROOT / fname
        assert p.exists(), f"Missing {fname}"
        assert p.read_text(encoding="utf-8").strip()

    assert "scripts\\cli.py" in (ROOT / "omnipost.bat").read_text(encoding="utf-8")
    assert "scripts/cli.py" in (ROOT / "omnipost.sh").read_text(encoding="utf-8")
