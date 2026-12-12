"""Standalone exit policy must not escape into reusable application invocations."""

from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from frame_compare.cli import entry
from frame_compare.cli.errors import ExitCode

from .cli_helpers import _write_minimal_config


def test_interrupted_run_preserves_standalone_exit_with_closed_pipe(tmp_path: Path) -> None:
    config = _write_minimal_config(tmp_path)
    script = """
import sys
from frame_compare.cli import entry

def interrupt(*args, **kwargs):
    raise KeyboardInterrupt

entry.runner.run = interrupt
sys.argv[1:1] = ['run', '--no-color']
entry.console_main()
"""
    command = [sys.executable, "-c", script, "--root", str(tmp_path), "--config", str(config)]
    read_fd, write_fd = os.pipe()
    os.close(read_fd)
    with os.fdopen(write_fd, "wb") as stderr:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=stderr, timeout=15)

    assert result.returncode == 130, result.stdout


def test_interrupted_run_preserves_exit_with_descriptorless_stderr(tmp_path: Path) -> None:
    config = _write_minimal_config(tmp_path)
    script = """
import io
import os
import sys
from frame_compare.cli import entry

def interrupt(*args, **kwargs):
    read_fd, write_fd = os.pipe()
    os.close(read_fd)
    sys.stderr = sys.__stderr__ = io.TextIOWrapper(
        io.BufferedRWPair(io.FileIO(os.devnull, "rb"), io.FileIO(write_fd, "wb"))
    )
    sys.stderr.write("pending diagnostic")
    raise KeyboardInterrupt

entry.runner.run = interrupt
sys.argv[1:1] = ['run', '--no-color']
try:
    entry.console_main()
finally:
    assert sys.stderr is None
    assert sys.__stderr__ is None
"""
    result = subprocess.run(
        [sys.executable, "-c", script, "--root", str(tmp_path), "--config", str(config)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 130, result.stdout + result.stderr


def test_interrupted_stderr_keeps_healthy_minimal_stream(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class CaptureStderr:
        flushed = False

        def write(self, text: str) -> int:
            return captured.write(text)

        def flush(self) -> None:
            captured.flush()
            self.flushed = True

    captured = io.StringIO()
    stderr = CaptureStderr()

    def interrupt(*args: object, **kwargs: object) -> None:
        monkeypatch.setattr(sys, "stderr", stderr)
        raise KeyboardInterrupt

    config = _write_minimal_config(tmp_path)
    monkeypatch.setattr(entry.runner, "run", interrupt)
    monkeypatch.setattr(
        sys,
        "argv",
        ["frame-compare", "run", "--no-color", "--root", str(tmp_path), "--config", str(config)],
    )

    original_sigint = signal.getsignal(signal.SIGINT)
    try:
        with pytest.raises(SystemExit) as error:
            entry.console_main()
    finally:
        if original_sigint is not None and signal.getsignal(signal.SIGINT) != original_sigint:
            signal.signal(signal.SIGINT, original_sigint)

    assert error.value.code == 130
    summary = captured.getvalue()
    assert summary.strip() == "! Interrupted"
    assert sys.stderr is stderr
    assert stderr.flushed
    sys.stderr.write("stderr after interruption\n")
    sys.stderr.flush()
    assert captured.getvalue() == summary + "stderr after interruption\n"


@pytest.mark.parametrize("has_stdout", [True, False], ids=["reusable-app", "no-stdout"])
def test_broken_interruption_summary_preserves_stdout_and_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    has_stdout: bool,
) -> None:
    class BrokenStderr(io.StringIO):
        def write(self, text: str) -> int:
            raise BrokenPipeError

    def interrupt(*args: object, **kwargs: object) -> None:
        monkeypatch.setattr(sys, "stderr", BrokenStderr())
        if not has_stdout:
            monkeypatch.setattr(sys, "stdout", None)
        raise KeyboardInterrupt

    config = _write_minimal_config(tmp_path)
    monkeypatch.setattr(entry.runner, "run", interrupt)

    code = entry.app(
        ["run", "--no-color", "--root", str(tmp_path), "--config", str(config)],
        standalone_mode=False,
    )

    assert code == ExitCode.INTERRUPTED
    if has_stdout:
        print("stdout after app returns", flush=True)
        assert capsys.readouterr().out.endswith("stdout after app returns\n")
    else:
        assert sys.stdout is None


@pytest.mark.parametrize(
    ("target", "code", "custom_handler"),
    [
        ("console_main", 130, False),
        ("console_main", 0, False),
        ("console_main", 2, False),
        ("app", 130, False),
        ("console_main", 130, True),
    ],
)
def test_shutdown_signal_preserves_exit_and_caller_ownership(
    target: str,
    code: int,
    custom_handler: bool,
) -> None:
    script = """
import atexit, json, signal, sys
from frame_compare.cli import entry
target, code, custom = sys.argv[1], int(sys.argv[2]), sys.argv[3] == 'True'
delivered = []
def owner(signum, frame):
    delivered.append('custom')
if custom:
    signal.signal(signal.SIGINT, owner)
def interrupted_app():
    raise SystemExit(code)
entry.app = interrupted_app
def shutdown():
    try:
        signal.raise_signal(signal.SIGINT)
    except KeyboardInterrupt:
        delivered.append('keyboard_interrupt')
    print(json.dumps({'delivered': delivered}), flush=True)
atexit.register(shutdown)
getattr(entry, target)()
"""
    result = subprocess.run(
        [sys.executable, "-c", script, target, str(code), str(custom_handler)],
        cwd=Path(__file__).parents[2],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == code, result.stdout + result.stderr
    assert result.stderr == ""
    expected = (
        ["custom"]
        if custom_handler
        else (
            []
            if sys.platform == "win32" and target == "console_main" and code == 130
            else ["keyboard_interrupt"]
        )
    )
    assert json.loads(result.stdout) == {"delivered": expected}
