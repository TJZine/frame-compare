"""E2: typed CLI errors through the real console entry point."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from typing import Any, Never

import pytest

from tests.e2e.harness import CommandResult, Workspace


def _reject_nonfinite_json(token: str) -> Never:
    raise ValueError(f"Nonstandard JSON constant: {token}")


ERROR_CASES = (
    pytest.param(
        "missing-input",
        {
            "config": None,
            "arguments": ["run", "--json", "--dry-run", "--skip-metadata", "--no-upload"],
        },
        4,
        "FC-3006",
        "DIRECTORY_NOT_FOUND",
        id="missing-input-directory",
    ),
    pytest.param(
        "invalid-config",
        {
            "config": {"analysis": {"random_frame_count": -1}},
            "arguments": ["run", "--json", "--dry-run", "--skip-metadata", "--no-upload"],
        },
        2,
        "FC-1003",
        "CONFIG_VALIDATION_ERROR",
        id="invalid-config-value",
    ),
    pytest.param(
        "mutual-cache-flags",
        {
            "config": None,
            "arguments": [
                "run",
                "--json",
                "--no-cache",
                "--from-cache-only",
                "--skip-metadata",
                "--no-upload",
            ],
        },
        2,
        "FC-1003",
        "CONFIG_VALIDATION_ERROR",
        id="mutually-exclusive-cache-flags",
    ),
    pytest.param(
        "dry-run-write-config",
        {
            "config": None,
            "arguments": [
                "run",
                "--json",
                "--dry-run",
                "--write-config",
                "--skip-metadata",
                "--no-upload",
            ],
        },
        2,
        "FC-1003",
        "CONFIG_VALIDATION_ERROR",
        id="dry-run-with-write-config",
    ),
    pytest.param(
        "missing-reference",
        {
            "config": {"sources": {"reference": "missing.mkv"}},
            "arguments": ["run", "--json", "--dry-run", "--skip-metadata", "--no-upload"],
        },
        4,
        "FC-3012",
        "SOURCE_SELECTION_ERROR",
        id="reference-selector-matches-no-file",
    ),
    pytest.param(
        "path-escape",
        {
            "config": None,
            "arguments": [
                "run",
                "--json",
                "--dry-run",
                "--skip-metadata",
                "--no-upload",
                "--config",
                "../outside.toml",
            ],
        },
        4,
        "FC-3009",
        "PATH_ESCAPES_ROOT",
        id="path-escapes-root",
    ),
)


@pytest.mark.e2e
@pytest.mark.parametrize(
    ("scenario_id", "case", "expected_exit_code", "expected_code", "expected_name"),
    ERROR_CASES,
)
def test_cli_errors_are_typed_and_json_only(
    scenario_id: str,
    case: dict[str, Any],
    expected_exit_code: int,
    expected_code: str,
    expected_name: str,
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
    record: Callable[..., None],
) -> None:
    root = workspace(case["config"])
    if scenario_id == "missing-input":
        shutil.rmtree(root.input_dir)
    else:
        (root.input_dir / "reference.mkv").touch()
        (root.input_dir / "comparison.mkv").touch()
    arguments = [*case["arguments"], "--root", str(root.root)]
    result = run_cli(root.root, arguments)
    payload = json.loads(result.stdout)
    error = payload["error"]

    # Output modes contract, including JSON stream placement.
    summary = {
        "exit_code": result.exit_code,
        "success": payload["success"],
        "error_code": error["code"],
        "error_name": error["name"],
        "stream": "stdout" if result.stdout else "stderr",
        "other_stream_empty": not bool(result.stderr if result.stdout else result.stdout),
    }
    expected = {
        "exit_code": expected_exit_code,
        "success": False,
        "error_code": expected_code,
        "error_name": expected_name,
        "stream": "stdout",
        "other_stream_empty": True,
    }
    record(f"E2-{scenario_id}", root, [(arguments, result)], summary, expected)


@pytest.mark.e2e
def test_cli_names_unknown_config_key_and_suggests_keys_from_its_section(
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
) -> None:
    root = workspace({"sources": {"overrides": {"clip.mkv": {"effective_fp": "24/1"}}}})
    result = run_cli(
        root.root,
        ["run", "--dry-run", "--root", str(root.root), "--skip-metadata", "--no-upload"],
    )

    assert result.exit_code == 2
    assert result.stdout == ""
    message = " ".join(result.stderr.split())
    assert str(root.config_path) in result.stderr
    assert "sources.overrides.clip.mkv.effective_fp: unknown key" in message
    assert (
        "Closest valid keys for sources.overrides.clip.mkv.effective_fp: "
        "sources.overrides.clip.mkv.effective_fps,"
    ) in message


@pytest.mark.e2e
@pytest.mark.parametrize("field_name", ["input_dir", "generated_dir"])
def test_cli_rejects_nul_paths_as_typed_config_errors(
    field_name: str,
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
) -> None:
    root = workspace()
    root.config_path.write_text(
        f'[paths]\n{field_name} = "\\u0000"\n',
        encoding="utf-8",
    )
    before = root.config_path.read_bytes()
    result = run_cli(
        root.root,
        [
            "run",
            "--json",
            "--dry-run",
            "--skip-metadata",
            "--no-upload",
            "--root",
            str(root.root),
        ],
    )

    payload = json.loads(result.stdout)
    assert result.exit_code == 2
    assert payload["error"]["code"] == "FC-1003"
    assert payload["error"]["name"] == "CONFIG_VALIDATION_ERROR"
    assert result.stderr == ""
    assert root.config_path.read_bytes() == before


@pytest.mark.e2e
@pytest.mark.parametrize("json_output", [True, False], ids=["json", "human"])
def test_cli_rejects_invalid_utf8_config_without_traceback(
    json_output: bool,
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
) -> None:
    root = workspace()
    root.config_path.write_bytes(b"[analysis]\nrandom_frame_count = 10\n\xff")
    before = root.config_path.read_bytes()
    output_options = ["--json"] if json_output else []
    result = run_cli(
        root.root,
        [
            "run",
            *output_options,
            "--dry-run",
            "--skip-metadata",
            "--no-upload",
            "--root",
            str(root.root),
        ],
    )

    assert result.exit_code == 2
    assert root.config_path.read_bytes() == before
    assert "Traceback" not in result.stderr
    if json_output:
        payload = json.loads(result.stdout)
        assert payload["error"]["code"] == "FC-1002"
        assert payload["error"]["name"] == "CONFIG_PARSE_ERROR"
        assert result.stderr == ""
    else:
        assert result.stdout == ""
        assert "[FC-1002]" in result.stderr
        assert "CONFIG_PARSE_ERROR" not in result.stderr


@pytest.mark.e2e
@pytest.mark.parametrize("field_name", ["ignore_lead_seconds", "ignore_trail_seconds"])
def test_cli_rejects_nonfinite_exclusions_as_typed_config_errors(
    field_name: str,
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
) -> None:
    root = workspace()
    root.config_path.write_text(
        f"[analysis]\n{field_name} = inf\n",
        encoding="utf-8",
    )
    before = root.config_path.read_bytes()
    result = run_cli(
        root.root,
        [
            "run",
            "--json",
            "--dry-run",
            "--skip-metadata",
            "--no-upload",
            "--root",
            str(root.root),
        ],
    )

    payload = json.loads(result.stdout, parse_constant=_reject_nonfinite_json)
    assert result.exit_code == 2
    assert payload["error"]["code"] == "FC-1003"
    assert payload["error"]["name"] == "CONFIG_VALIDATION_ERROR"
    assert result.stderr == ""
    assert root.config_path.read_bytes() == before


@pytest.mark.e2e
def test_cli_doctor_nonfinite_timeout_diagnostic_is_strict_json(
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
) -> None:
    root = workspace({"slowpics": {"timeout_seconds": float("inf")}})
    result = run_cli(root.root, ["doctor", "--json"])

    payload = json.loads(result.stdout, parse_constant=_reject_nonfinite_json)
    check = next(entry for entry in payload["doctor"]["checks"] if entry["id"] == "tmdb_api_key")
    assert check["status"] == "fail"
    details = check["details"]
    assert details["exception_type"] == "ConfigValidationError"
    assert any(
        error["loc"] == ["slowpics", "timeout_seconds"] and error["input"] == "inf"
        for error in details["validation_errors"]
    )
    assert result.stderr == ""


@pytest.mark.e2e
@pytest.mark.parametrize("json_mode", [False, True], ids=["human", "json"])
def test_cli_sanitizes_unexpected_startup_failure(
    json_mode: bool,
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = workspace()
    monkeypatch.setenv("SSL_CERT_FILE", str(root.root / "missing-ca-cert.pem"))
    arguments = ["run", "--skip-metadata", "--no-upload"]
    if json_mode:
        arguments.append("--json")
    result = run_cli(root.root, arguments)

    assert result.exit_code == 1, (result.stdout, result.stderr)
    assert result.stderr == "Unexpected error: please report this bug.\n"
    if json_mode:
        assert result.stdout == ""


@pytest.mark.e2e
@pytest.mark.parametrize("command", ["run", "doctor"])
def test_cli_toml_syntax_diagnostic_omits_duplicate_secret_key(
    command: str,
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
) -> None:
    root = workspace()
    sentinel = "secret-inline-key"
    root.config_path.write_text(
        f'[tmdb]\napi_key = {{"{sentinel}" = 1, "{sentinel}" = 2}}\n',
        encoding="utf-8",
    )
    arguments = [command, "--json"]
    if command == "run":
        arguments.append("--dry-run")
    result = run_cli(root.root, arguments)

    payload = json.loads(result.stdout)
    assert sentinel not in result.stdout
    assert result.stderr == ""
    if command == "run":
        assert result.exit_code == 2
        assert payload["error"]["code"] == "FC-1002"
        message = payload["error"]["message"]
    else:
        check = next(
            entry for entry in payload["doctor"]["checks"] if entry["id"] == "tmdb_api_key"
        )
        assert check["status"] == "fail"
        assert check["details"]["exception_type"] == "ConfigParseError"
        message = check["details"]["exception"]
    assert "invalid TOML syntax (at line 2, column " in message


@pytest.mark.e2e
def test_doctor_generic_check_failure_sanitizes_json_details(
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = workspace()
    sentinel = "SECRET_DOCTOR_EXCEPTION"
    result = _run_doctor_with_permission_failure(root, sentinel, run_cli, monkeypatch)
    if result is None:
        # Some hosts permit directory traversal, and Python 3.14+ suppresses
        # stat errors in Path.is_file(). Replace only the check in a fresh CLI.
        script = """
import sys

from frame_compare.cli.entry import console_main
from frame_compare.orchestration import doctor_checks

sentinel = sys.argv.pop()

def fail():
    raise PermissionError(sentinel)

doctor_checks._check_ffmpeg = fail
console_main()
"""
        completed = subprocess.run(
            [sys.executable, "-c", script, "doctor", "--json", sentinel],
            cwd=root.root,
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        result = CommandResult(completed.returncode, completed.stdout, completed.stderr)

    payload = json.loads(result.stdout, parse_constant=_reject_nonfinite_json)
    check = next(entry for entry in payload["doctor"]["checks"] if entry["id"] == "ffmpeg")
    assert check["status"] == "fail"
    assert check["message"] == "ffmpeg check failed"
    assert check["details"] == {"exception_type": "PermissionError"}
    assert sentinel not in result.stdout
    assert sentinel not in result.stderr
    assert result.stderr == ""


def _run_doctor_with_permission_failure(
    root: Workspace,
    sentinel: str,
    run_cli: Callable[..., CommandResult],
    monkeypatch: pytest.MonkeyPatch,
) -> CommandResult | None:
    if os.name != "posix":
        return None

    denied = root.root / sentinel
    denied.mkdir()
    executable = denied / "ffmpeg"
    executable.touch()
    denied.chmod(0)
    try:
        # This is the predicate used by the real executable resolver.
        try:
            executable.is_file()
        except PermissionError:
            monkeypatch.setenv("FRAME_COMPARE_FFMPEG_EXECUTABLE", str(executable))
            return run_cli(root.root, ["doctor", "--json"])
        return None
    finally:
        denied.chmod(0o700)
