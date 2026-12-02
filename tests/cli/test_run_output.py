from __future__ import annotations

import json
import sys
from fractions import Fraction
from io import StringIO
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pytest import MonkeyPatch
from rich.console import Console

from frame_compare.cli.entry import app
from frame_compare.cli.errors import ExitCode
from frame_compare.orchestration import RunDependencies, RunRequest, RunResult
from frame_compare.orchestration.alignment_report import (
    AlignmentReportComparison,
    emit_frame_alignment_report,
)
from frame_compare.orchestration.fps_report import FpsReportClip, emit_consolidated_fps_report
from frame_compare.orchestration.progress import uses_rich_progress
from frame_compare.utils.post_upload_actions import PostUploadActionResult
from frame_compare.utils.progress import PlainProgressReporter
from frame_compare.utils.run_warnings import RunWarning
from frame_compare.utils.terminal_theme import human_console

from .cli_helpers import (
    _invoke_run_with_minimal_workspace,
    _normalize_cli_output,
    _write_minimal_config,
    isolated_cli_filesystem,
    runner,
)


def test_run_respects_no_color_env_var_presence_even_if_empty(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, object] = {}

    class FakeConsole:
        def __init__(self, *, stderr: bool, no_color: bool) -> None:
            captured["stderr"] = stderr
            captured["no_color"] = no_color

        def print(self, *_args: object, **_kwargs: object) -> None:
            return

    monkeypatch.setattr("frame_compare.cli.entry.human_console", FakeConsole)
    monkeypatch.setattr(
        "frame_compare.cli.entry.runner.run",
        lambda _request, dependencies=None: RunResult(
            success=True, screenshot_dir=Path("screenshots").resolve()
        ),
    )

    result = _invoke_run_with_minimal_workspace(
        ["--quiet"],
        color=False,
        terminal_width=200,
        env={"NO_COLOR": "", "TERM": "dumb"},
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
    )

    assert result.exit_code == 0
    assert captured == {"stderr": False, "no_color": True}


def test_run_human_output_routes_summaries_and_runtime_diagnostics(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    def _run(request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        emit_consolidated_fps_report(
            stage="after_load_sources",
            clips=[
                FpsReportClip(
                    path=Path("reference.mkv"),
                    label="Reference",
                    width=1920,
                    height=1080,
                    num_frames=240,
                    is_hdr=False,
                    source_fps=Fraction(24),
                    effective_fps=Fraction(24),
                    fps_divergent=False,
                    note=None,
                    raw_fps=Fraction(24),
                )
            ],
            json_output=request.json_output,
            quiet=request.quiet,
            rich_output=True,
        )
        emit_frame_alignment_report(
            stage="after_alignment",
            comparisons=[
                AlignmentReportComparison(
                    label="Comparison",
                    alignment_source=None,
                    relative_offset_frames=2,
                    reference_row_zero_source_frame=2,
                    comparison_row_zero_source_frame=0,
                    reference_trim_range=(2, 239),
                    comparison_trim_range=(0, 237),
                )
            ],
            selected_frames=[4, 8],
            alignment_warnings=[],
            json_output=request.json_output,
            quiet=request.quiet,
        )
        return RunResult(
            success=True,
            screenshot_dir=Path("screenshots").resolve(),
            warnings=[RunWarning("sources", "skipped", "metadata skipped")],
            frame_count=8,
            clips_processed=3,
        )

    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _run)

    result = _invoke_run_with_minimal_workspace([], tmp_path=tmp_path, monkeypatch=monkeypatch)

    assert result.exit_code == 0
    stdout = _normalize_cli_output(result.stdout)
    stderr = _normalize_cli_output(result.stderr)
    assert "Run plan" in stdout
    assert "Comparison complete" in stdout
    assert "8 of 10 frames · 3 sources" in stdout
    assert "Warnings" in stdout
    assert "metadata skipped" in stdout
    assert "Sources · 1" not in stdout
    assert "Frame alignment" not in stdout
    assert any(line == "╭─ Sources · 1" for line in stderr.splitlines())
    assert "Frame alignment" in stderr
    assert "Run plan" not in stderr
    assert "Result" not in stderr
    assert "240 frames (10.0 s)" in stderr
    combined = _normalize_cli_output(result.output)
    assert "╰─\n\n╭─ Sources · 1" in combined
    assert "╰─\n\n╭─ Frame alignment" in combined
    assert "╰─\n\n╭─ ! Comparison complete" in combined
    assert "╰─\n\n╭─ ! Warnings" in combined


def test_run_renders_multiline_warning_detail_literally(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    path = str(PureWindowsPath(r"C:\x\[BD]\shortcut.url"))
    warning = RunWarning(
        "slow.pics",
        "warning",
        "Could not write URL shortcut",
        f"Path escaped the workspace [red]outside[/red]\nHint: move {path} inside the workspace.",
    )
    monkeypatch.setattr(
        "frame_compare.cli.entry.runner.run",
        lambda *_args, **_kwargs: RunResult(success=True, warnings=[warning]),
    )

    result = _invoke_run_with_minimal_workspace(
        [], terminal_width=120, tmp_path=tmp_path, monkeypatch=monkeypatch
    )

    assert result.exit_code == 0
    assert "Comparison complete" in result.stdout
    assert "Could not write URL shortcut" in result.stdout
    stdout = _normalize_cli_output(result.stdout)
    assert "\n│   Path escaped the workspace [red]outside[/red]" in stdout
    assert f"\n│   Hint: move {path} inside the workspace." in stdout


@pytest.mark.parametrize("broken", [False, True], ids=["summary-written", "broken-pipe"])
def test_run_restores_interruption_console_hook(
    broken: bool, monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    stream = StringIO()
    write = Mock(wraps=stream.write, side_effect=BrokenPipeError if broken else None)
    monkeypatch.setattr(stream, "write", write)
    summary_console = Console(file=stream, no_color=True)
    original_handler = Mock()
    summary_console.on_broken_pipe = original_handler

    def console_factory(*, stderr: bool = False, no_color: bool = False) -> Console:
        return summary_console if stderr else human_console(no_color=no_color)

    def interrupt(_request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        raise KeyboardInterrupt

    monkeypatch.setattr("frame_compare.cli.entry.human_console", console_factory)
    monkeypatch.setattr("frame_compare.cli.entry.runner.run", interrupt)

    result = _invoke_run_with_minimal_workspace([], tmp_path=tmp_path, monkeypatch=monkeypatch)

    assert result.exit_code == int(ExitCode.INTERRUPTED)
    write.assert_called()
    assert stream.getvalue().strip() == ("" if broken else "! Interrupted")
    original_handler.assert_not_called()
    assert summary_console.on_broken_pipe is original_handler


def test_run_non_tty_routes_fps_diagnostics_through_logging(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    def _run(_request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        reporter = PlainProgressReporter()
        emit_consolidated_fps_report(
            stage="after_load_sources",
            clips=[
                FpsReportClip(
                    path=Path("reference.mkv"),
                    label="Reference",
                    width=1920,
                    height=1080,
                    num_frames=100,
                    is_hdr=False,
                    source_fps=Fraction(24, 1),
                    effective_fps=Fraction(24, 1),
                    fps_divergent=False,
                    note=None,
                    raw_fps=Fraction(24, 1),
                )
            ],
            json_output=_request.json_output,
            quiet=_request.quiet,
            rich_output=uses_rich_progress(reporter),
        )
        return RunResult(success=True, screenshot_dir=Path("screenshots").resolve())

    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _run)

    result = _invoke_run_with_minimal_workspace(
        [],
        env={"TERM": "dumb"},
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
    )

    assert result.exit_code == 0
    assert "fps_report" not in result.stdout
    assert "after_load_sources" not in result.stdout
    assert "fps_report" in result.stderr
    assert "after_load_sources" in result.stderr
    assert "Reference" in result.stderr
    assert "╭" not in result.stderr
    assert "Sources —" not in result.stderr


def test_run_quiet_suppresses_run_plan_but_keeps_minimal_summary(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        "frame_compare.cli.entry.runner.run",
        lambda _request, dependencies=None: RunResult(
            success=True, screenshot_dir=Path("screenshots").resolve()
        ),
    )

    result = _invoke_run_with_minimal_workspace(
        ["--quiet"], tmp_path=tmp_path, monkeypatch=monkeypatch
    )

    assert result.exit_code == 0
    output = _normalize_cli_output(result.stdout)
    assert "Run plan" not in output
    assert output.splitlines()[-1].startswith("Screenshots:")


def test_run_json_is_machine_only_and_omits_post_upload_actions(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    warning = RunWarning("slow.pics", "warning", "slow.pics webhook: delivery failed")

    def _run(_request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        return RunResult(
            success=True,
            screenshot_dir=Path("screenshots").resolve(),
            slowpics_url="https://slow.pics/c/example",
            post_upload_actions=(
                PostUploadActionResult(
                    kind="shortcut",
                    success=True,
                    path=Path("Example.url"),
                    message="slow.pics URL shortcut written",
                ),
                PostUploadActionResult(kind="webhook", success=False, warning=warning),
            ),
            warnings=[warning],
        )

    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _run)

    result = _invoke_run_with_minimal_workspace(
        ["--json"], tmp_path=tmp_path, monkeypatch=monkeypatch
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["success"] is True
    assert payload["slowpics_url"] == "https://slow.pics/c/example"
    assert "post_upload_actions" not in payload
    assert "warnings" not in payload
    assert "Run plan" not in result.stdout
    assert "Screenshots:" not in result.stdout
    assert "Warnings" not in result.stdout
    assert result.stderr == ""


@pytest.mark.parametrize("options", [[], ["--quiet"], ["--json"]], ids=["human", "quiet", "json"])
def test_unsuccessful_run_exits_with_processing_error(
    options: list[str], monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "frame_compare.cli.entry.runner.run",
        lambda *_args, **_kwargs: RunResult(
            success=False,
            errors=["comparison failed"],
            slowpics_url="https://slow.pics/c/example",
            report_path=Path("report.html"),
        ),
    )
    monkeypatch.setattr(
        "frame_compare.cli.entry.sys",
        SimpleNamespace(stdout=SimpleNamespace(isatty=lambda: True)),
    )
    desktop_action = Mock(return_value=True)
    for name in ("_copy_text_to_clipboard", "_open_url_in_browser", "_maybe_open_report"):
        monkeypatch.setattr(f"frame_compare.cli.entry.{name}", desktop_action)

    result = _invoke_run_with_minimal_workspace(options, tmp_path=tmp_path, monkeypatch=monkeypatch)

    desktop_action.assert_not_called()
    assert result.exit_code == int(ExitCode.PROCESSING_ERROR)
    if "--json" in options:
        payload = json.loads(result.stdout)
        assert payload["success"] is False
        assert payload["errors"] == ["comparison failed"]
        assert result.stderr == ""
    elif "--quiet" in options:
        assert result.stdout == ""
        assert result.stderr == ""
    else:
        assert "Comparison failed" in result.stdout
        assert "Comparison complete" not in result.stdout


def test_run_env_no_color_propagates_to_request(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, RunRequest] = {}

    def _run(request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        captured["request"] = request
        return RunResult(success=True)

    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _run)

    result = _invoke_run_with_minimal_workspace(
        [], env={"NO_COLOR": "1", "TERM": "dumb"}, tmp_path=tmp_path, monkeypatch=monkeypatch
    )

    assert result.exit_code == 0
    assert captured["request"].no_color is True


@pytest.mark.parametrize(
    ("configured_level", "configured_format", "args", "expected_level", "expected_format"),
    [
        ("ERROR", "json", [], "ERROR", "json"),
        ("ERROR", "json", ["--quiet"], "WARNING", "json"),
        ("ERROR", "json", ["--verbose"], "DEBUG", "json"),
        ("ERROR", "json", ["--quiet", "--verbose"], "WARNING", "json"),
        ("ERROR", "console", ["--json"], "ERROR", "json"),
        ("INFO", "console", [], "INFO", "console"),
        ("INFO", "console", ["--no-color"], "INFO", "console"),
    ],
)
@pytest.mark.parametrize("tty", ["none", "stdout", "stderr"])
def test_run_logging_config_and_cli_precedence(
    monkeypatch: MonkeyPatch,
    configured_level: str,
    configured_format: str,
    args: list[str],
    expected_level: str,
    expected_format: str,
    tmp_path: Path,
    tty: str,
) -> None:
    captured: dict[str, object] = {}

    def _configure_logging(
        *, level: str, log_format: str, rich_output: bool, no_color: bool
    ) -> None:
        captured["level"] = level
        captured["format"] = log_format
        captured["rich_output"] = rich_output
        captured["no_color"] = no_color

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr("frame_compare.cli.entry.configure_logging", _configure_logging)
    monkeypatch.setattr(
        "frame_compare.cli.run_command.stream_is_tty",
        lambda stream: tty != "none" and stream is getattr(sys, tty),
    )
    monkeypatch.setattr(
        "frame_compare.cli.entry.runner.run",
        lambda _request, dependencies=None: RunResult(success=True),
    )

    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_minimal_config(root)
        with config_path.open("a", encoding="utf-8") as config_file:
            config_file.write(
                f'\n[logging]\nlevel = "{configured_level}"\nformat = "{configured_format}"\n'
            )

        result = runner.invoke(
            app,
            [
                "run",
                "--root",
                str(root),
                "--config",
                str(config_path.relative_to(root)),
                *args,
            ],
            color=False,
            terminal_width=200,
            env={"TERM": "dumb"},
        )

    assert result.exit_code == 0
    assert captured == {
        "level": expected_level,
        "format": expected_format,
        "rich_output": tty != "none" and "--quiet" not in args and "--json" not in args,
        "no_color": "--no-color" in args,
    }
