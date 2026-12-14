"""E1: version and help through the installed console entry point."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.e2e.harness import CommandResult, Workspace, resolve_entry_point


def test_entry_point_ignores_other_installations_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("frame-compare", "frame-compare.exe"):
        launcher = tmp_path / name
        launcher.touch(mode=0o755)
    monkeypatch.setenv("PATH", str(tmp_path))

    assert resolve_entry_point().parent != tmp_path


@pytest.mark.e2e
def test_cli_version_command(
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
    record: Callable[..., None],
    pyproject_version: str,
) -> None:
    root = workspace()
    arguments = ["version"]
    result = run_cli(root.root, arguments)

    # Version command contract.
    summary = {"exit_code": result.exit_code, "stdout": result.stdout}
    expected = {"exit_code": 0, "stdout": f"frame-compare {pyproject_version}\n"}
    record("E1-version", root, [(arguments, result)], summary, expected)


@pytest.mark.e2e
def test_cli_no_args_shows_usage_and_commands(
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
    record: Callable[..., None],
) -> None:
    root = workspace()
    arguments: list[str] = []
    result = run_cli(root.root, arguments)
    command_names = sorted(
        re.findall(r"│\s+([a-z][a-z-]*)\s{2,}", result.stdout, flags=re.MULTILINE)
    )

    # Command surface contract.
    summary = {
        "exit_code": result.exit_code,
        "usage_present": "Usage:" in result.stdout,
        "commands": command_names,
    }
    expected = {
        "exit_code": 0,
        "usage_present": True,
        "commands": ["doctor", "history", "preset", "run", "version", "wizard"],
    }
    record("E1-help", root, [(arguments, result)], summary, expected)
