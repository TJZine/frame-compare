"""Standalone exit policy must not escape into reusable application invocations."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from .cli_helpers import _write_minimal_config


@pytest.mark.parametrize("closed_stderr", [False, True], ids=["open-stderr", "closed-stderr"])
def test_interrupted_run_preserves_standalone_exit(tmp_path: Path, closed_stderr: bool) -> None:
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
    if closed_stderr:
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        with os.fdopen(write_fd, "wb") as stderr:
            result = subprocess.run(command, stdout=subprocess.PIPE, stderr=stderr, timeout=15)
    else:
        result = subprocess.run(command, capture_output=True, timeout=15)
        assert result.stderr.strip() == b"! Interrupted"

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
    sys.stderr = io.TextIOWrapper(
        io.BufferedRWPair(io.FileIO(os.devnull, "rb"), io.FileIO(write_fd, "wb"))
    )
    sys.stderr.write("pending diagnostic")
    raise KeyboardInterrupt

entry.runner.run = interrupt
sys.argv[1:1] = ['run', '--no-color']
entry.console_main()
"""
    result = subprocess.run(
        [sys.executable, "-c", script, "--root", str(tmp_path), "--config", str(config)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 130, result.stdout + result.stderr


@pytest.mark.parametrize(
    "broken", [False, True], ids=["capture-without-closed", "broken-without-fd"]
)
def test_interrupted_run_preserves_exit_with_minimal_stderr(tmp_path: Path, broken: bool) -> None:
    config = _write_minimal_config(tmp_path)
    script = """
import sys
from frame_compare.cli import entry

class CaptureStderr:
    def write(self, text):
        return sys.__stderr__.write(text)

    def flush(self):
        sys.__stderr__.flush()

class BrokenStderr:
    closed = False

    def write(self, text):
        raise BrokenPipeError

    def flush(self):
        raise BrokenPipeError

broken = sys.argv.pop(1) == 'True'

def interrupt(*args, **kwargs):
    sys.stderr = BrokenStderr() if broken else CaptureStderr()
    raise KeyboardInterrupt

entry.runner.run = interrupt
sys.argv[1:1] = ['run', '--no-color']
entry.console_main()
"""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(broken),
            "--root",
            str(tmp_path),
            "--config",
            str(config),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 130, result.stdout + result.stderr
    assert result.stderr.strip() == ("" if broken else "! Interrupted")


@pytest.mark.parametrize("has_stdout", [True, False], ids=["reusable-app", "no-stdout"])
def test_broken_interruption_summary_preserves_stdout_and_exit(
    tmp_path: Path, has_stdout: bool
) -> None:
    config = _write_minimal_config(tmp_path)
    script = """
import io
import sys
from frame_compare.cli import entry

class BrokenStderr(io.StringIO):
    def write(self, text):
        raise BrokenPipeError

has_stdout = sys.argv.pop(1) == 'True'

def interrupt(*args, **kwargs):
    sys.stderr = BrokenStderr()
    if not has_stdout:
        sys.stdout = None
    raise KeyboardInterrupt

entry.runner.run = interrupt
sys.argv[1:1] = ['run', '--no-color']
if has_stdout:
    code = entry.app(standalone_mode=False)
    print('stdout after app returns', flush=True)
    raise SystemExit(code)
entry.console_main()
"""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(has_stdout),
            "--root",
            str(tmp_path),
            "--config",
            str(config),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 130, result.stdout + result.stderr
    if has_stdout:
        assert result.stdout.endswith("stdout after app returns\n"), result.stdout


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
