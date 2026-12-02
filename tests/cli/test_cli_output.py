from __future__ import annotations

import io
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Literal

import pytest
from _pytest.monkeypatch import MonkeyPatch
from rich.console import Console
from rich.text import Text

from frame_compare.cli.output import print_at_a_glance, print_result_summary
from frame_compare.config.loader import get_default_config
from frame_compare.config.overrides import CLIConfigOverrides, apply_cli_overrides
from frame_compare.config.schema import AnalysisPerformanceMode, ConfigSchema
from frame_compare.config.schema_enums import (
    OverlayMode,
    ScreenshotActiveRectDetection,
    ScreenshotGeometryMode,
    Visibility,
)
from frame_compare.orchestration import RunResult
from frame_compare.orchestration.run_inputs import AcquiredRunConfig
from frame_compare.utils.post_upload_actions import PostUploadActionResult
from frame_compare.utils.run_warnings import RunWarning


def _console() -> Console:
    return Console(record=True, no_color=True, width=200)


def test_unapplied_alignment_warning_preserves_adversarial_label_and_semantics() -> None:
    from frame_compare.cli.output import _format_warning_panel_text, _warning_presentations
    from frame_compare.services.alignment import format_rejected_alignment_warning
    from frame_compare.services.types import AlignmentResult
    from frame_compare.utils.terminal_theme import GLYPHS_UNICODE

    result = AlignmentResult(
        "ref.mkv",
        "cmp.mkv",
        None,
        None,
        0.0,
        None,
        "computed",
        applied=False,
        diagnostic="video_check_inconclusive",
    )
    neutral_label = "Encode B"
    adversarial_label = "Encode skipped frames: because ordinary label"
    rows = [
        _warning_presentations(
            [
                format_rejected_alignment_warning(
                    result, comparison_label=label, comparison_path=Path("cmp.mkv")
                )
            ],
            (),
        )[0]
        for label in (neutral_label, adversarial_label)
    ]
    neutral, adversarial = rows
    assert (adversarial.source, adversarial.severity, adversarial.detail) == (
        neutral.source,
        neutral.severity,
        neutral.detail,
    )
    assert neutral.source == "alignment"
    assert neutral.severity == "warning"
    assert neutral.message == (
        "Encode B: alignment not applied (video check was inconclusive); "
        "frames use the reference's frame numbers."
    )
    assert neutral.detail is None
    assert adversarial.message == neutral.message.replace(neutral_label, adversarial_label)
    assert adversarial_label in adversarial.message
    assert adversarial_label not in adversarial.source
    assert adversarial.detail is None
    rendered = []
    for row in rows:
        console = Console(record=True, force_terminal=True, width=240, height=25)
        console.print(_format_warning_panel_text([row], glyphs=GLYPHS_UNICODE))
        rendered.append(console.export_text(styles=True))
    assert rendered[1] == rendered[0].replace(neutral_label, adversarial_label)


def _console_at_width(width: int) -> Console:
    return Console(record=True, no_color=True, width=width)


def _render(console: Console) -> str:
    return console.export_text(styles=False)


def _rendered_row_value(output: str, row_label: str) -> str:
    lines = output.splitlines()
    for index, line in enumerate(lines):
        content = line.partition("│")[2].partition("│")[0]
        row_prefix = f"   {row_label}"
        if not content.startswith(row_prefix):
            continue
        value_start = len(row_prefix)
        if value_start == len(content) or not content[value_start].isspace():
            continue
        if not content[value_start:].strip():
            continue
        rendered_lines = [line]
        for continuation in lines[index + 1 :]:
            continuation_content = continuation.partition("│")[2].partition("│")[0]
            if not continuation_content.strip():
                break
            if not continuation_content.startswith("   "):
                break
            if len(continuation_content) > 3 and not continuation_content[3].isspace():
                break
            rendered_lines.append(continuation)
        return "\n".join(rendered_lines)
    raise AssertionError(f"Missing row label: {row_label}")


def _config() -> ConfigSchema:
    return get_default_config()


def _workspace_path(*parts: str) -> Path:
    return Path(os.path.sep, "workspace", *parts)


def _missing_executable(_name: str) -> str:
    raise FileNotFoundError(_name)


@pytest.mark.parametrize(
    ("no_cache", "from_cache_only", "cache_label"),
    [
        (False, False, "read and write"),
        (True, False, "refresh current entry"),
        (False, True, "cache only"),
    ],
    ids=["default", "refresh", "cache-only"],
)
def test_at_a_glance_prints_default_rows_without_vsview_text(
    monkeypatch: MonkeyPatch,
    no_cache: bool,
    from_cache_only: bool,
    cache_label: str,
) -> None:
    def _resolve(command: str) -> str:
        if command not in {"ffmpeg", "ffprobe"}:
            raise FileNotFoundError(command)
        return f"/usr/bin/{command}"

    config = _config()
    console = _console()

    monkeypatch.setattr("frame_compare.utils.subproc.resolve_executable", _resolve)

    print_at_a_glance(
        console,
        inputs=AcquiredRunConfig(
            _workspace_path(),
            _workspace_path("config", "config.toml"),
            apply_cli_overrides(config, CLIConfigOverrides(no_upload=True)),
        ),
        no_cache=no_cache,
        from_cache_only=from_cache_only,
        skip_analysis=False,
        skip_metadata=False,
        no_upload_flag=True,
    )

    output = _render(console)
    assert "Run plan" in output
    assert str(_workspace_path()) in output
    assert str(Path("config") / "config.toml") in _rendered_row_value(output, "config")
    assert "comparison_videos" in _rendered_row_value(output, "input")
    assert "generated" in _rendered_row_value(output, "output")
    with pytest.raises(AssertionError, match="run folders"):
        _rendered_row_value(output, "run folders")
    with pytest.raises(AssertionError, match="screenshots"):
        _rendered_row_value(output, "screenshots")
    assert "Frames" in output
    assert "10 random" in output
    assert "seed" in output
    assert "quality profile" in _rendered_row_value(output, "analysis")
    assert cache_label in _rendered_row_value(output, "cache")
    assert "FFmpeg audio" in _rendered_row_value(output, "tools")
    assert "do not reuse" in _rendered_row_value(output, "offsets")
    assert "HTML report" in output
    assert "BT.2390 reference" in _rendered_row_value(output, "tone map")
    assert any(
        line.partition("│")[2].split() == ["Rendering", "VapourSynth"]
        for line in output.splitlines()
    )
    assert "disabled by --no-upload" in output
    for label in ("after upload", "webhook", "cleanup"):
        with pytest.raises(AssertionError, match=f"Missing row label: {label}"):
            _rendered_row_value(output, label)
    assert "opens when done" in output
    assert "VSView" not in output


def test_run_plan_omits_details_for_features_disabled_in_config() -> None:
    config = _config()
    config.audio_alignment.enable = False
    config.slowpics.auto_upload = False
    config.slowpics.open_in_browser = True
    config.slowpics.webhook_url = "https://example.test/unused"
    config.slowpics.delete_after_upload = True
    console = _console()

    print_at_a_glance(
        console,
        inputs=AcquiredRunConfig(_workspace_path(), _workspace_path("config.toml"), config),
        no_cache=False,
        from_cache_only=False,
        skip_analysis=False,
        skip_metadata=False,
        no_upload_flag=False,
    )

    output = _render(console)
    for heading in ("Alignment", "Publishing"):
        row = next(line for line in output.splitlines() if line.startswith(f"│ {heading} "))
        assert row.split() == ["│", heading, "disabled"]
    for label in ("tools", "offsets", "after upload", "webhook", "cleanup"):
        with pytest.raises(AssertionError, match=f"Missing row label: {label}"):
            _rendered_row_value(output, label)


@pytest.mark.skipif(os.name == "nt", reason="Windows does not expose POSIX execute bits")
def test_at_a_glance_reports_non_executable_ffmpeg_override_as_unavailable(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    binary = tmp_path / "ffmpeg"
    binary.write_bytes(b"")
    binary.chmod(0o644)
    # Keep this test focused on the invalid FFmpeg override. The executable
    # environment-variable mapping is covered in tests/utils/test_subproc.py.
    monkeypatch.setenv("FRAME_COMPARE_FFPROBE_EXECUTABLE", sys.executable)
    monkeypatch.setenv("FRAME_COMPARE_FFMPEG_EXECUTABLE", str(binary.resolve()))
    console = _console()

    print_at_a_glance(
        console,
        inputs=AcquiredRunConfig(
            _workspace_path(),
            _workspace_path("config", "config.toml"),
            apply_cli_overrides(_config(), CLIConfigOverrides(no_upload=False)),
        ),
        no_cache=False,
        from_cache_only=False,
        skip_analysis=False,
        skip_metadata=False,
        no_upload_flag=False,
    )

    assert "(unavailable)" in _rendered_row_value(_render(console), "tools")


def test_at_a_glance_prints_previous_offsets_effective_mode(
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setattr("frame_compare.utils.subproc.resolve_executable", _missing_executable)
    cases: tuple[tuple[Literal["disabled", "prompt", "always"], str], ...] = (
        ("disabled", "do not reuse previous offsets"),
        ("prompt", "ask before reusing previous offsets"),
        ("always", "reuse previous offsets when valid"),
    )

    for mode, expected in cases:
        config = _config()
        config.audio_alignment.previous_offsets = mode
        console = _console()

        print_at_a_glance(
            console,
            inputs=AcquiredRunConfig(
                _workspace_path(),
                _workspace_path("config", "config.toml"),
                apply_cli_overrides(config, CLIConfigOverrides(no_upload=False)),
            ),
            no_cache=False,
            from_cache_only=False,
            skip_analysis=False,
            skip_metadata=False,
            no_upload_flag=False,
        )

        output = _render(console)
        previous_offsets_row = _rendered_row_value(output, "offsets")
        assert expected in previous_offsets_row


def test_at_a_glance_marks_analysis_mode_skipped_for_this_run(
    monkeypatch: MonkeyPatch,
) -> None:
    config = _config()
    config.analysis.performance_mode = AnalysisPerformanceMode.PERFORMANCE
    console = _console()
    monkeypatch.setattr("frame_compare.utils.subproc.resolve_executable", _missing_executable)

    print_at_a_glance(
        console,
        inputs=AcquiredRunConfig(
            _workspace_path(),
            _workspace_path("config", "config.toml"),
            apply_cli_overrides(config, CLIConfigOverrides(no_upload=False)),
        ),
        no_cache=False,
        from_cache_only=False,
        skip_analysis=True,
        skip_metadata=False,
        no_upload_flag=False,
    )

    analysis_mode_row = _rendered_row_value(_render(console), "analysis")
    assert "performance profile" in analysis_mode_row
    assert "skipped for this run" in analysis_mode_row


def test_at_a_glance_preserves_literal_brackets_in_dynamic_paths(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "[root]"
    workspace.mkdir()
    relative_config = Path("config") / "[file].toml"
    config = _config()
    config.paths.input_dir = "[bold]input[end]"
    config.paths.generated_dir = "[cyan]generated[end]"
    console = _console()

    monkeypatch.setattr("frame_compare.utils.subproc.resolve_executable", _missing_executable)

    print_at_a_glance(
        console,
        inputs=AcquiredRunConfig(
            workspace,
            workspace / relative_config,
            apply_cli_overrides(config, CLIConfigOverrides(no_upload=False)),
        ),
        no_cache=False,
        from_cache_only=False,
        skip_analysis=False,
        skip_metadata=False,
        no_upload_flag=False,
    )

    output = _render(console)
    assert "root" in output
    assert str(workspace) in "".join(output.replace("│", "").split())
    assert str(relative_config) in output
    assert "[bold]input[end]" in output
    assert "[cyan]generated[end]" in output


def test_at_a_glance_prints_vsview_availability_when_probe_succeeds(
    monkeypatch: MonkeyPatch,
) -> None:
    from frame_compare.vsview.adapter import VSViewAvailability, VSViewAvailabilityStatus

    config = _config()
    config.audio_alignment.use_vsview = True
    console = _console()

    monkeypatch.setattr("frame_compare.utils.subproc.resolve_executable", _missing_executable)
    monkeypatch.setattr(
        "frame_compare.vsview.adapter.check_vsview_availability",
        lambda: VSViewAvailability(
            status=VSViewAvailabilityStatus.AVAILABLE,
            message="VSView is available for interactive alignment",
        ),
    )

    print_at_a_glance(
        console,
        inputs=AcquiredRunConfig(
            _workspace_path(),
            _workspace_path("config", "config.toml"),
            apply_cli_overrides(config, CLIConfigOverrides(no_upload=False)),
        ),
        no_cache=False,
        from_cache_only=False,
        skip_analysis=False,
        skip_metadata=False,
        no_upload_flag=False,
    )

    output = _render(console)
    assert "audio, then VSView review" in output
    assert "VSView" in output
    tools_row = _rendered_row_value(output, "tools")
    assert "VSView" in tools_row
    vsview_part = tools_row.split("VSView", 1)[1]
    assert "(unavailable)" not in vsview_part
    assert "probe failed" not in vsview_part
    assert "✓ VSView" in tools_row
    assert "! FFmpeg audio (unavailable)" in tools_row


def test_at_a_glance_prints_vsview_probe_failure(monkeypatch: MonkeyPatch) -> None:
    from frame_compare.vsview.adapter import VSViewAvailability, VSViewAvailabilityStatus

    config = _config()
    config.audio_alignment.force_interactive = True
    console = _console()

    monkeypatch.setattr("frame_compare.utils.subproc.resolve_executable", _missing_executable)
    monkeypatch.setattr(
        "frame_compare.vsview.adapter.check_vsview_availability",
        lambda: VSViewAvailability(
            status=VSViewAvailabilityStatus.PROBE_FAILED,
            message="VSView availability probe failed",
            error_details={
                "exception_type": "RuntimeError",
                "exception": "display unavailable",
            },
        ),
    )

    print_at_a_glance(
        console,
        inputs=AcquiredRunConfig(
            _workspace_path(),
            _workspace_path("config", "config.toml"),
            apply_cli_overrides(config, CLIConfigOverrides(no_upload=False)),
        ),
        no_cache=False,
        from_cache_only=False,
        skip_analysis=False,
        skip_metadata=False,
        no_upload_flag=False,
    )

    output = _render(console)
    assert "audio, VSView required" in output
    assert "VSView" in output
    tools_row = _rendered_row_value(output, "tools")
    assert "probe failed (RuntimeError)" in tools_row
    assert "! VSView" in tools_row
    assert "display unavailable" not in output


def test_run_plan_preserves_all_material_settings(monkeypatch: MonkeyPatch) -> None:
    from frame_compare.vsview.adapter import VSViewAvailability, VSViewAvailabilityStatus

    config = _config()
    config.analysis.user_frames = [12, 48]
    config.analysis.random_frame_count = 3
    config.analysis.dark_frame_count = 2
    config.analysis.bright_frame_count = 1
    config.analysis.motion_frame_count = 4
    config.analysis.random_seed = 99
    config.analysis.performance_mode = AnalysisPerformanceMode.PERFORMANCE
    config.analysis.ignore_lead_seconds = 0.3
    config.analysis.ignore_trail_seconds = 4.0
    config.sources.analysis_source = "fastest"
    config.screenshots.overlay_mode = OverlayMode.DIAGNOSTIC
    config.screenshots.geometry_mode = ScreenshotGeometryMode.ALIGNED
    config.screenshots.active_rect_detection = ScreenshotActiveRectDetection.AUTO
    config.audio_alignment.previous_offsets = "prompt"
    config.audio_alignment.use_vsview = True
    config.report.auto_open = False
    config.slowpics.auto_upload = True
    config.slowpics.confirm_upload_after_report = True
    config.slowpics.visibility = Visibility.UNLISTED
    config.slowpics.copy_url_to_clipboard = False
    config.slowpics.open_in_browser = True
    config.slowpics.create_url_shortcut = False
    config.slowpics.webhook_url = "https://example.test/hook-secret"
    config.slowpics.delete_after_upload = True
    console = _console()

    monkeypatch.setattr("frame_compare.utils.subproc.resolve_executable", _missing_executable)
    monkeypatch.setattr(
        "frame_compare.vsview.adapter.check_vsview_availability",
        lambda: VSViewAvailability(
            status=VSViewAvailabilityStatus.AVAILABLE,
            message="available",
        ),
    )

    print_at_a_glance(
        console,
        inputs=AcquiredRunConfig(
            _workspace_path(),
            _workspace_path("config", "config.toml"),
            apply_cli_overrides(config, CLIConfigOverrides(no_upload=False)),
        ),
        no_cache=False,
        from_cache_only=False,
        skip_analysis=False,
        skip_metadata=False,
        no_upload_flag=False,
    )

    output = _render(console)
    assert "99" in _rendered_row_value(output, "seed")
    assert "performance profile" in _rendered_row_value(output, "analysis")
    assert "diagnostic" in _rendered_row_value(output, "overlay")
    assert "aligned geometry" in _rendered_row_value(output, "geometry")
    assert "active area automatic" in _rendered_row_value(output, "geometry")
    assert "2 user · 3 random · 2 dark · 1 bright · 4 motion" in _rendered_row_value(output, "mix")
    assert "fastest source" in _rendered_row_value(output, "analysis")
    assert "first 0.3 s · last 4.0 s" in _rendered_row_value(output, "skip")
    assert "ask before reusing previous offsets" in _rendered_row_value(output, "offsets")
    assert "HTML report" in output
    assert "opens when done" not in output
    assert "unlisted" in output
    assert "open browser" in _rendered_row_value(output, "after upload")
    assert "copy URL" not in _rendered_row_value(output, "after upload")
    assert "configured" in _rendered_row_value(output, "webhook")
    assert "delete uploaded screenshots when report-safe" in _rendered_row_value(output, "cleanup")
    assert "https://example.test/hook-secret" not in output


def test_run_plan_preserves_output_hierarchy(monkeypatch: MonkeyPatch) -> None:
    console = _console()
    monkeypatch.setattr("frame_compare.utils.subproc.resolve_executable", _missing_executable)

    print_at_a_glance(
        console,
        inputs=AcquiredRunConfig(
            _workspace_path(),
            _workspace_path("config", "config.toml"),
            apply_cli_overrides(_config(), CLIConfigOverrides(no_upload=False)),
        ),
        no_cache=False,
        from_cache_only=False,
        skip_analysis=False,
        skip_metadata=False,
        no_upload_flag=False,
    )

    output = _render(console)
    assert "Run plan" in output
    headings = ("Workspace", "Frames", "Rendering", "Alignment", "Review", "Publishing")
    heading_lines = {
        heading: next(
            index
            for index, line in enumerate(output.splitlines())
            if line.partition("│")[2].partition("│")[0].strip().startswith(heading)
        )
        for heading in headings
    }
    assert tuple(heading_lines.values()) == tuple(sorted(heading_lines.values()))


@pytest.mark.parametrize("width", [60, 80])
def test_run_plan_no_color_uses_native_wrapping_without_truncation(
    monkeypatch: MonkeyPatch,
    width: int,
) -> None:
    root = _workspace_path("workspace-root").resolve()
    input_dir = root.parent / "external-media" / "very-long-source-directory"
    generated_dir = root.parent / "external-output" / "very-long-generated-directory"
    config = _config()
    config.paths.input_dir = str(input_dir)
    config.paths.generated_dir = str(generated_dir)
    config.screenshots.overlay_mode = OverlayMode.DIAGNOSTIC
    console = _console_at_width(width)

    monkeypatch.setattr("frame_compare.utils.subproc.resolve_executable", _missing_executable)

    print_at_a_glance(
        console,
        inputs=AcquiredRunConfig(
            root,
            root / "config" / "config.toml",
            apply_cli_overrides(config, CLIConfigOverrides(no_upload=False)),
        ),
        no_cache=False,
        from_cache_only=False,
        skip_analysis=False,
        skip_metadata=False,
        no_upload_flag=False,
    )

    output = _render(console)
    compact_output = "".join(output.replace("│", "").split())
    assert "Run plan" in output
    assert "diagnostic" in output
    assert str(input_dir) in compact_output
    assert str(generated_dir) in compact_output
    assert "..." not in output
    assert "…" not in output
    assert "[OK]" not in output


def test_run_plan_wraps_complete_key_labels_at_very_narrow_width(
    monkeypatch: MonkeyPatch,
) -> None:
    config = _config()
    config.slowpics.auto_upload = True
    console = _console_at_width(24)
    monkeypatch.setattr("frame_compare.utils.subproc.resolve_executable", _missing_executable)

    print_at_a_glance(
        console,
        inputs=AcquiredRunConfig(
            _workspace_path(),
            _workspace_path("config", "config.toml"),
            config,
        ),
        no_cache=False,
        from_cache_only=False,
        skip_analysis=False,
        skip_metadata=False,
        no_upload_flag=False,
    )

    compact_output = "".join(_render(console).replace("│", "").split())
    assert "afterupload" in compact_output


def test_result_summary_uses_result_hierarchy_and_relative_paths() -> None:
    console = _console()
    root = _workspace_path()

    print_result_summary(
        console,
        result=RunResult(
            success=True,
            screenshot_dir=root / "generated" / "run-1" / "screenshots",
            report_path=root / "generated" / "run-1" / "report.html",
            slowpics_url="https://slow.pics/c/example",
            clips_processed=2,
            frame_count=12,
            duration_seconds=62.0,
            metrics_cache_status="hit",
            post_upload_actions=(
                PostUploadActionResult(
                    kind="shortcut",
                    success=True,
                    path=root / "generated" / "run-1" / "Example.url",
                ),
            ),
        ),
        quiet=False,
        root=root,
    )

    output = _render(console)
    assert "Comparison complete" in output
    assert "12 frames" in output
    assert "2 sources" in output
    assert "analysis cached" in output
    assert output.index("report.html") < output.index("screenshots")
    assert "files" not in output
    assert "slow.pics" in output
    assert "shortcut" in output
    relative_report = Path("generated") / "run-1" / "report.html"
    absolute_report = (root / relative_report).resolve()
    assert str(relative_report) in output
    assert str(absolute_report) not in output


def test_result_summary_counts_screenshot_files_on_disk(tmp_path: Path) -> None:
    screenshots = tmp_path / "screenshots"
    screenshots.mkdir()
    for name in ("0-0.png", "0-1.png", "0-2.png"):
        (screenshots / name).write_bytes(b"\x89PNG\r\n\x1a\n")
    (screenshots / "notes.txt").write_text("not an image")

    console = _console()
    print_result_summary(
        console,
        result=RunResult(
            success=True,
            screenshot_dir=screenshots,
            frame_count=12,
            clips_processed=2,
        ),
        quiet=False,
        root=tmp_path,
    )

    assert "screenshots  3 files" in _render(console)

    missing_console = _console()
    print_result_summary(
        missing_console,
        result=RunResult(
            success=True,
            screenshot_dir=screenshots / "absent",
            frame_count=12,
            clips_processed=2,
        ),
        quiet=False,
        root=tmp_path,
    )

    missing_path = str(Path("screenshots") / "absent")
    assert any(
        line.split() == ["│", "screenshots", missing_path]
        for line in _render(missing_console).splitlines()
    )


def test_result_summary_resolves_relative_artifact_link_against_root(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from frame_compare.utils.progress_protocol import AlignmentSummary, AlignmentSummaryEntry

    root = tmp_path / "workspace"
    monkeypatch.chdir(tmp_path)
    console = _console()

    print_result_summary(
        console,
        result=RunResult(
            success=True,
            report_path=Path("generated") / "report.html",
            alignment_summary=AlignmentSummary(
                (AlignmentSummaryEntry("Encode [red]", 2, "confirmed in VSView", 0),)
            ),
            alignment_diagnostics_dir=Path("generated") / "alignment [cyan]",
        ),
        quiet=False,
        root=root,
    )

    expected = (root / "generated" / "report.html").as_uri()
    assert f'href="{expected}"' in console.export_html(clear=False)

    assert f'href="{(root / "generated" / "alignment [cyan]").as_uri()}"' in console.export_html(
        clear=False
    )
    output = _render(console)
    assert "Encode [red] +2f (audio +0f) · confirmed in VSView" in output
    assert "alignment [cyan]" in output
    assert output.index("report") < output.index("alignment") < output.index("diagnostics")


def test_verbose_run_plan_path_presentation_adds_absolute_detail(
    monkeypatch: MonkeyPatch,
) -> None:
    root = _workspace_path()
    config = _config()
    monkeypatch.setattr("frame_compare.utils.subproc.resolve_executable", _missing_executable)

    console = _console()
    print_at_a_glance(
        console,
        inputs=AcquiredRunConfig(
            root,
            root / "config" / "config.toml",
            apply_cli_overrides(config, CLIConfigOverrides(no_upload=False)),
        ),
        no_cache=False,
        from_cache_only=False,
        skip_analysis=False,
        skip_metadata=False,
        no_upload_flag=False,
        verbose=True,
    )

    output = _render(console)
    relative_config = Path("config") / "config.toml"
    absolute_config = (root / relative_config).resolve()
    assert str(relative_config) in output
    assert f"(absolute: {absolute_config})" in output


@pytest.mark.parametrize("external", [True, False], ids=["external", "contained-verbose"])
def test_result_summary_report_path_presentation(external: bool) -> None:
    root = _workspace_path()
    console = _console()
    report = (
        (root.parent / "outside" if external else root / "generated") / "report.html"
    ).resolve()
    print_result_summary(
        console,
        result=RunResult(success=True, report_path=report),
        quiet=False,
        root=root,
        verbose=not external,
    )
    output = _render(console)
    if external:
        assert str(report) in output
    else:
        assert str(Path("generated") / "report.html") in output
        assert f"(absolute: {report})" in output


@pytest.mark.parametrize("verbose", [False, True])
def test_result_summary_lists_all_distinct_warnings_without_a_category_for_one_source(
    verbose: bool,
) -> None:
    console = _console()
    warnings = [RunWarning("sources", "warning", f"warning item {index}") for index in range(10)]
    print_result_summary(
        console,
        result=RunResult(success=True, warnings=[*warnings, warnings[0]]),
        quiet=False,
        verbose=verbose,
    )

    output = _render(console)
    assert "Comparison complete · 10 warnings" in output
    _, section = output.split("Warnings", 1)
    assert "│ sources" not in section
    assert "hidden by source" not in section
    for index in range(10):
        assert section.count(f"warning item {index}") == 1


def test_result_summary_quiet_mode_prints_only_screenshot_path_when_available() -> None:
    console = _console()

    print_result_summary(
        console,
        result=RunResult(success=True, screenshot_dir=_workspace_path("screenshots")),
        quiet=True,
    )

    output = _render(console)
    assert output.strip() == f"Screenshots: {_workspace_path('screenshots')}"

    empty_console = _console()
    print_result_summary(empty_console, result=RunResult(success=True), quiet=True)
    assert _render(empty_console) == ""


def test_result_summary_prints_artifact_rows_and_untruncated_warnings() -> None:
    console = _console()

    print_result_summary(
        console,
        result=RunResult(
            success=True,
            screenshot_dir=_workspace_path("screenshots"),
            slowpics_url="https://slow.pics/c/example",
            report_path=_workspace_path("report.html"),
            warnings=[
                RunWarning("sources", "skipped", "metadata skipped"),
                RunWarning("slow.pics", "warning", "upload reused"),
            ],
        ),
        quiet=False,
    )

    output = _render(console)
    assert "Comparison complete · 2 warnings" in output
    assert "screenshots" in output
    assert str(_workspace_path("screenshots")) in output
    assert "slow.pics" in output
    assert "https://slow.pics/c/example" in output
    assert "report" in output
    assert str(_workspace_path("report.html")) in output
    assert "Warnings" in output
    assert "metadata skipped" in output
    assert "upload reused" in output
    assert "more)" not in output


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("declined", ()),
        ("report_unavailable", ("upload skipped", "the report could not be confirmed")),
    ],
)
def test_result_summary_prints_slowpics_as_skipped(
    status: Literal["declined", "report_unavailable"], expected: tuple[str, ...]
) -> None:
    console = _console()
    print_result_summary(
        console,
        result=RunResult(
            success=True,
            slowpics_upload_confirmation_status=status,
            report_path=_workspace_path("report.html") if status == "declined" else None,
        ),
        quiet=False,
    )
    output = _render(console)
    for fragment in expected:
        assert fragment in output
    assert ("slow.pics" in output) == (status != "declined")
    assert "not uploaded (declined)" not in output
    assert "[SKIP]" not in output


def test_result_summary_shows_followup_failure_on_row_not_in_panel() -> None:
    console = _console()

    print_result_summary(
        console,
        result=RunResult(
            success=True,
            warnings=[
                RunWarning(
                    "alignment",
                    "warning",
                    "align: encode_b low confidence; left unapplied and untrimmed",
                ),
                RunWarning(
                    "slow.pics",
                    "skipped",
                    "slow.pics upload skipped",
                    "because report confirmation was unavailable",
                ),
                RunWarning(
                    "alignment",
                    "warning",
                    "align: encode_c low confidence; left unapplied and untrimmed",
                ),
            ],
        ),
        quiet=False,
        post_upload_actions=(
            PostUploadActionResult(
                kind="clipboard",
                success=False,
                warning=RunWarning(
                    "slow.pics", "warning", "slow.pics clipboard: failed to copy URL"
                ),
            ),
        ),
    )

    output = _render(console)
    assert "Comparison complete · 4 warnings" in output
    assert "URL not copied" in output
    assert "action: clipboard" not in output
    assert output.count("failed to copy URL") == 1
    assert "alignment" in output
    assert "slow.pics" in output
    assert output.count("alignment") == 1
    assert "! align: encode_b low confidence; left unapplied and untrimmed" in output
    assert "! align: encode_c low confidence; left unapplied and untrimmed" in output
    assert "– slow.pics upload skipped" in output
    assert output.count("because report confirmation was unavailable") == 1
    assert "[WARN]" not in output
    assert "[SKIP]" not in output
    assert output.index("encode_c") < output.index("slow.pics upload skipped")


def test_result_summary_uploaded_with_all_followups_succeeding() -> None:
    console = _console()

    print_result_summary(
        console,
        result=RunResult(
            success=True,
            slowpics_url="https://slow.pics/c/example",
            report_path=_workspace_path("report.html"),
        ),
        quiet=False,
        post_upload_actions=(
            PostUploadActionResult(kind="clipboard", success=True),
            PostUploadActionResult(kind="browser", success=True),
            PostUploadActionResult(
                kind="shortcut",
                success=True,
                path=_workspace_path("Example.url"),
            ),
            PostUploadActionResult(kind="webhook", success=True),
        ),
    )

    output = _render(console)
    assert "Comparison complete" in output
    assert "warnings" not in output
    assert "Warnings" not in output
    assert "URL copied" in output
    assert "opened in browser" in output
    assert "shortcut" in output
    assert "delivered" in output


def test_result_summary_uploaded_with_each_followup_failing() -> None:
    console = _console()

    print_result_summary(
        console,
        result=RunResult(
            success=True,
            slowpics_url="https://slow.pics/c/example",
        ),
        quiet=False,
        post_upload_actions=(
            PostUploadActionResult(
                kind="clipboard",
                success=False,
                warning=RunWarning(
                    "slow.pics", "warning", "slow.pics clipboard: failed to copy URL"
                ),
            ),
            PostUploadActionResult(
                kind="browser",
                success=False,
                warning=RunWarning(
                    "slow.pics",
                    "warning",
                    "slow.pics browser: failed to open URL:",
                    "no browser accepted the request",
                ),
            ),
            PostUploadActionResult(
                kind="shortcut",
                success=False,
                warning=RunWarning(
                    "slow.pics",
                    "warning",
                    "slow.pics shortcut:",
                    "failed to write URL shortcut Example.url: boom",
                ),
            ),
            PostUploadActionResult(
                kind="webhook",
                success=False,
                warning=RunWarning("slow.pics", "warning", "slow.pics webhook: delivery failed"),
            ),
        ),
    )

    output = _render(console)
    assert "Comparison complete · 4 warnings" in output
    assert "URL not copied" in output
    assert "browser didn't open" in output
    assert "no browser accepted the request" in output
    assert "not created" in output
    assert "failed to write URL shortcut Example.url: boom" in output
    completion, warnings = output.split("Warnings", 1)
    assert "delivery failed" in completion
    assert "no browser accepted the request" not in completion
    assert "failed to write URL shortcut Example.url: boom" not in completion
    assert "slow.pics browser:" in warnings
    assert "slow.pics webhook: delivery failed" in warnings
    assert output.count("failed to copy URL") == 1


def test_result_summary_shortcut_and_webhook_warnings_are_deduplicated_in_warning_section() -> None:
    console = _console()
    shortcut_warning = RunWarning(
        "slow.pics",
        "warning",
        "slow.pics shortcut:",
        "failed to write URL shortcut Example.url: boom",
    )
    webhook_warning = RunWarning("slow.pics", "warning", "slow.pics webhook: delivery failed")

    print_result_summary(
        console,
        result=RunResult(
            success=True,
            slowpics_url="https://slow.pics/c/example",
            warnings=[
                replace(shortcut_warning),
                replace(webhook_warning),
                replace(shortcut_warning),
            ],
        ),
        quiet=False,
        post_upload_actions=(
            PostUploadActionResult(
                kind="shortcut",
                success=False,
                warning=shortcut_warning,
            ),
            PostUploadActionResult(
                kind="webhook",
                success=False,
                warning=webhook_warning,
            ),
        ),
    )

    output = _render(console)
    assert "Comparison complete · 2 warnings" in output
    assert "not created" in output
    assert "delivery failed" in output
    _, warnings = output.split("Warnings", 1)
    assert output.count("failed to write URL shortcut Example.url: boom") == 1
    assert warnings.count("slow.pics webhook: delivery failed") == 1
    assert warnings.count("slow.pics shortcut:") == 1
    assert "│ slow.pics\n" not in warnings


def test_result_summary_ascii_fallback_uses_ascii_glyphs() -> None:
    stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    console = Console(file=stream, force_terminal=True, no_color=True, width=200)

    print_result_summary(console, result=RunResult(success=True), quiet=False)

    stream.seek(0)
    output = Text.from_ansi(stream.read()).plain
    stream.close()
    assert "+ Comparison complete" in output
    assert "✓" not in output


def test_result_summary_uses_singular_warning_title() -> None:
    console = _console()

    print_result_summary(
        console,
        result=RunResult(
            success=True, warnings=[RunWarning("sources", "skipped", "metadata skipped")]
        ),
        quiet=False,
    )

    output = _render(console)
    assert "Comparison complete · 1 warning" in output
    assert "Comparison complete · 1 warnings" not in output
    assert "Warnings" in output


def test_result_summary_upload_failure_shows_warning_title() -> None:
    console = _console()

    print_result_summary(
        console,
        result=RunResult(
            success=True,
            warnings=[RunWarning("sources", "warning", "publish: connection reset")],
        ),
        quiet=False,
    )

    output = _render(console)
    assert "Comparison complete · 1 warning" in output
    assert "Comparison complete · 1 warnings" not in output
    assert "Comparison failed" not in output
    assert "Warnings" in output
    assert "publish: connection reset" in output
    assert "https://" not in output


def test_result_summary_automatic_upload_without_confirmation() -> None:
    console = _console()

    print_result_summary(
        console,
        result=RunResult(
            success=True,
            slowpics_url="https://slow.pics/c/example",
        ),
        quiet=False,
    )

    output = _render(console)
    assert "Comparison complete" in output
    assert "https://slow.pics/c/example" in output
    assert "not uploaded" not in output
    assert "Warnings" not in output


def test_result_summary_preserves_literal_brackets_in_dynamic_values() -> None:
    console = _console()

    print_result_summary(
        console,
        result=RunResult(
            success=True,
            screenshot_dir=_workspace_path("screenshots", "[episode]"),
            slowpics_url="https://slow.pics/c/[example]",
            report_path=_workspace_path("reports", "[episode].html"),
            warnings=[RunWarning("sources", "skipped", "metadata [skipped]")],
        ),
        quiet=False,
    )

    output = _render(console)
    assert str(_workspace_path("screenshots", "[episode]")) in output
    assert "https://slow.pics/c/[example]" in output
    assert str(_workspace_path("reports", "[episode].html")) in output
    assert "metadata [skipped]" in output


def test_result_summary_omits_warnings_panel_when_no_warnings_exist() -> None:
    console = _console()

    print_result_summary(
        console,
        result=RunResult(
            success=True,
            screenshot_dir=_workspace_path("screenshots"),
            slowpics_url="https://slow.pics/c/example",
            report_path=_workspace_path("report.html"),
        ),
        quiet=False,
    )

    output = _render(console)
    assert "screenshots" in output
    assert "slow.pics" in output
    assert "report" in output
    assert "Warnings" not in output


def test_result_summary_reports_skipped_analysis_cache_status() -> None:
    console = _console()

    print_result_summary(
        console,
        result=RunResult(
            success=True,
            frame_count=1,
            clips_processed=2,
            duration_seconds=0.5,
            cache_hit=False,
            metrics_cache_status="skipped",
        ),
        quiet=False,
    )

    output = _render(console)
    assert "1 frame" in output
    assert "2 sources" in output
    assert "analysis skipped" not in output
    assert "cache skipped" not in output
    assert "miss" not in output


def test_result_summary_quiet_mode_preserves_literal_brackets() -> None:
    console = _console()

    print_result_summary(
        console,
        result=RunResult(success=True, screenshot_dir=_workspace_path("screenshots", "[episode]")),
        quiet=True,
    )

    output = _render(console).strip()
    assert output.startswith("Screenshots:")
    assert str(_workspace_path("screenshots", "[episode]")) in output


def _timed_result() -> RunResult:
    return RunResult(
        success=True,
        duration_seconds=95.5,
        phase_timings={
            "preflight": 1.5,
            "load_sources": 2.5,
            "analyze": 10.0,
            "align": 60.0,
            "render": 20.0,
            "publish": 5.0,
            "confirm_slowpics_upload": 3.0,
        },
        vsview_review_seconds=42.5,
    )


@pytest.mark.parametrize(
    ("result", "present", "absent"),
    [
        pytest.param(
            _timed_result(),
            (
                "1m 35s total",
                "setup 4.0 s",
                "analyze 10.0 s",
                "align 17.5 s",
                "render 20.0 s",
                "upload 5.0 s",
                "VSView review 42.5 s",
                "prompts 3.0 s",
            ),
            (),
            id="phases-user",
        ),
        pytest.param(
            RunResult(success=True, duration_seconds=5.0, phase_timings={"render": 5.0}),
            ("5.0 s total", "render 5.0 s", "phases"),
            ("setup", "analyze", "align", "upload", "VSView review", "prompts", "you"),
            id="partial-zero",
        ),
        pytest.param(
            RunResult(success=True, duration_seconds=2.0),
            ("2.0 s total",),
            ("phases", "you"),
            id="all-zero",
        ),
        pytest.param(
            RunResult(
                success=True,
                duration_seconds=30.0,
                phase_timings={"align": 10.0},
                vsview_review_seconds=25.0,
            ),
            ("VSView review 25.0 s",),
            ("align",),
            id="review-past-align",
        ),
    ],
)
def test_result_summary_time_rows(
    result: RunResult, present: tuple[str, ...], absent: tuple[str, ...]
) -> None:
    console = _console()
    print_result_summary(console, result=result, quiet=False)
    output = _render(console)
    for fragment in present:
        assert fragment in output
    for fragment in absent:
        assert fragment not in output


def test_warning_deduplication_includes_source() -> None:
    action_warning = RunWarning("slow.pics", "warning", "same emitted text")
    other_warning = RunWarning("history", "warning", "same emitted text")
    console = _console_at_width(240)
    print_result_summary(
        console,
        result=RunResult(success=True, warnings=[other_warning, replace(action_warning)]),
        post_upload_actions=(
            PostUploadActionResult(kind="webhook", success=False, warning=action_warning),
        ),
        quiet=False,
    )
    output = _render(console)
    assert output.count("same emitted text") == 2
    assert "history" in output and "slow.pics" in output


@pytest.mark.skipif(os.name != "nt", reason="Windows path separators")
def test_interruption_keeps_bracketed_windows_screenshot_path_at_narrow_width(
    tmp_path: Path,
) -> None:
    from frame_compare.cli.output import print_interruption
    from frame_compare.orchestration.types import InterruptedRun
    from frame_compare.utils.types import WorkspacePaths

    run_dir = tmp_path / "library" / "[BD]" / "Episode 01"
    workspace = WorkspacePaths(
        root=tmp_path,
        input_dir=tmp_path / "inputs",
        generated_root=run_dir.parent,
        run_dir=run_dir,
        screenshots_dir=run_dir / "screenshots",
        generated_dir=run_dir / "generated",
        config_dir=tmp_path / "config",
        config_file=tmp_path / "config/config.toml",
    )
    console = _console_at_width(20)
    print_interruption(
        console,
        InterruptedRun(phase="Render", workspace=workspace, planned_screenshots=1),
        root=tmp_path,
    )

    assert str(run_dir.relative_to(tmp_path)) in " ".join(_render(console).split())


def test_interruption_receipt_names_both_written_caches() -> None:
    from frame_compare.cli.output import print_interruption
    from frame_compare.orchestration.types import InterruptedRun

    console = _console_at_width(240)
    print_interruption(
        console,
        InterruptedRun(phase="Render", analysis_cache_written=True, alignment_cache_written=True),
        root=Path.cwd(),
    )
    assert "next run  reuses cached analysis and alignment" in _render(console)
