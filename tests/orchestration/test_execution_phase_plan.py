"""Behavior of the fixed selection and output steps."""

from __future__ import annotations

from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from rich.console import Console
from rich.text import Text
from structlog.testing import capture_logs

from frame_compare.analysis.types import (
    SelectionBreakdown,
)
from frame_compare.config.loader import get_default_config
from frame_compare.orchestration import execution
from frame_compare.orchestration.context import RunContext
from frame_compare.orchestration.coordinator import RunDependencies
from frame_compare.orchestration.execution import RunSteps
from frame_compare.orchestration.execution_types import (
    AlignPhaseOutput,
    AnalyzePhaseOutput,
    ConfirmSlowpicsUploadPhaseOutput,
    ExecutionState,
    FramePlanPhaseOutput,
    MetadataPhaseOutput,
    PostReportCleanupPhaseOutput,
    PublishPhaseOutput,
    RenderPhaseOutput,
    ReportPhaseOutput,
    RunArtifacts,
)
from frame_compare.orchestration.run_result_lifecycle import record_run_result
from frame_compare.services.errors import AudioAlignmentCleanupError
from frame_compare.services.run_result_record import RUN_RESULT_FILENAME, read_run_result
from frame_compare.utils.progress import (
    LogProgressReporter,
    NullProgressReporter,
    PlainProgressReporter,
    RichProgressReporter,
)
from frame_compare.utils.progress_protocol import ProgressPhaseStatus
from frame_compare.utils.run_warnings import RunWarning
from tests.run_request_support import make_run_request

from .execute_run_helpers import (
    clip_state,
    execution_context,
)
from .phase_task_helpers import (
    _context,
    _frame_metrics,
    _render_artifacts,
    _workspace,
    prep_for_context,
)


async def test_frame_plan_step_applies_selection_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _workspace(
        tmp_path,
        input_subdir="comparison_videos",
        run_subdir=None,
        screenshots_subdir="screenshots",
    )
    reference = clip_state(tmp_path / "ref.mkv", label="Reference")
    ctx = execution_context(
        config=get_default_config(),
        workspace=workspace,
        reference=reference,
        comparisons=[],
    )
    state = ExecutionState(artifacts=RunArtifacts())
    breakdown = SelectionBreakdown(user=(0,), random=(66,))
    monkeypatch.setattr(
        execution,
        "select_initial_frame_plan",
        lambda *a, **kw: FramePlanPhaseOutput(
            selection=breakdown,
        ),
    )

    ctx.config.audio_alignment.enable = False
    await _run_selection(ctx, state, skip_analysis=True)
    assert ctx.selected_frames == [0, 66]
    assert ctx.selection.breakdown == breakdown


async def test_analyze_retry_replaces_superseded_frame_plan_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _workspace(
        tmp_path,
        input_subdir="comparison_videos",
        run_subdir=None,
        screenshots_subdir="screenshots",
    )
    reference = clip_state(tmp_path / "ref.mkv", label="Reference")
    ctx = execution_context(
        config=get_default_config(),
        workspace=workspace,
        reference=reference,
        comparisons=[],
    )
    state = ExecutionState(
        artifacts=RunArtifacts(warnings=[RunWarning("sources", "warning", "preflight warning")])
    )
    stale_warning = RunWarning(
        "frame selection",
        "warning",
        "frame selection: dropped user frame(s) outside trims/windowing: 4",
    )

    monkeypatch.setattr(
        execution,
        "select_initial_frame_plan",
        lambda *a, **kw: FramePlanPhaseOutput(
            SelectionBreakdown(random=(20,)), warnings=[stale_warning]
        ),
    )
    monkeypatch.setattr(
        execution,
        "run_analyze_phase",
        lambda *a, **kw: AnalyzePhaseOutput(
            selection=SelectionBreakdown(user=(4,), random=(20,)),
            metrics_cache_hit=False,
            analysis_metrics=_frame_metrics(
                luminance=[0.5],
                motion=[0.0],
                frame_count=1,
                fps=Fraction(24, 1),
                config_fingerprint="test",
                clips=[],
            ),
            warnings=[RunWarning("analysis", "warning", "accepted override warning")],
            supersedes_frame_plan_warnings=True,
        ),
    )

    ctx.config.analysis.dark_frame_count = 1
    ctx.config.audio_alignment.enable = False
    await _run_selection(ctx, state)
    assert state.artifacts.metrics_cache_hit is False
    assert state.artifacts.metrics_cache_status == "miss"
    assert ctx.selection.analysis_metrics is not None
    assert ctx.selected_frames == [4, 20]
    assert [warning.text for warning in state.warnings] == [
        "preflight warning",
        "accepted override warning",
    ]


async def test_align_step_extends_warnings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = _workspace(
        tmp_path,
        input_subdir="comparison_videos",
        run_subdir=None,
        screenshots_subdir="screenshots",
    )
    reference = clip_state(tmp_path / "ref.mkv", label="Reference")
    comparison = clip_state(tmp_path / "encode_b.mkv", label="Encode B")
    ctx = execution_context(
        config=get_default_config(),
        workspace=workspace,
        reference=reference,
        comparisons=[comparison],
    )
    state = ExecutionState(
        artifacts=RunArtifacts(warnings=[RunWarning("sources", "warning", "pre-existing warning")])
    )

    monkeypatch.setattr(
        execution,
        "run_align_phase",
        lambda *a, **kw: AlignPhaseOutput(
            reference=reference,
            comparisons=[comparison],
            selection=SelectionBreakdown(user=(0, 2, 50)),
            warnings=[
                RunWarning(
                    "alignment",
                    "warning",
                    "align: encode_b low confidence; left unapplied and untrimmed",
                )
            ],
        ),
    )

    ctx.config.audio_alignment.enable = True
    monkeypatch.setattr(
        execution,
        "select_initial_frame_plan",
        lambda *a, **kw: FramePlanPhaseOutput(SelectionBreakdown(user=(0,))),
    )
    await _run_selection(ctx, state, skip_analysis=True)
    assert ctx.reference is reference
    assert ctx.comparisons == [comparison]
    assert ctx.selected_frames == [0, 2, 50]
    assert [warning.text for warning in state.warnings] == [
        "pre-existing warning",
        "align: encode_b low confidence; left unapplied and untrimmed",
    ]


def _reject_request(_request: httpx.Request) -> httpx.Response:
    raise AssertionError("unexpected network request")


async def _run_selection(
    ctx: RunContext, state: ExecutionState, *, skip_analysis: bool = False
) -> None:
    await execution.run_selection_steps(
        ctx,
        RunSteps(
            reporter=ctx.reporter or NullProgressReporter(),
            state=state,
            monotonic_timer=lambda: 0.0,
        ),
        request=make_run_request(
            root=ctx.workspace.root, config=ctx.config, skip_analysis=skip_analysis
        ),
        prep=prep_for_context(ctx),
        state=state,
        deps=RunDependencies(),
    )


async def _run_output(ctx: RunContext, state: ExecutionState, *, deps: RunDependencies) -> None:
    await execution.run_output_steps(
        ctx,
        RunSteps(
            reporter=ctx.reporter or NullProgressReporter(),
            state=state,
            monotonic_timer=lambda: 0.0,
        ),
        request=make_run_request(root=ctx.workspace.root, config=ctx.config, skip_metadata=True),
        prep=prep_for_context(ctx),
        state=state,
        deps=deps,
    )


async def test_steps_preserve_align_boundary_and_progress_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _context(
        tmp_path,
        comparisons=[
            clip_state(tmp_path / "c1.mkv", label="Encode 1"),
            clip_state(tmp_path / "c2.mkv", label="Encode 2"),
        ],
    )
    ctx.config.analysis.dark_frame_count = 1
    ctx.config.slowpics.auto_upload = True
    ctx.config.slowpics.confirm_upload_after_report = False
    ctx.config.report.enable = True
    state = ExecutionState()
    request = make_run_request(root=tmp_path, config=ctx.config)
    prep = prep_for_context(ctx)
    starts = Mock(wraps=execution.start_phase_progress)
    monkeypatch.setattr(execution, "start_phase_progress", starts)
    monkeypatch.setattr(
        execution,
        "select_initial_frame_plan",
        lambda *a, **kw: FramePlanPhaseOutput(SelectionBreakdown(user=(0,))),
    )
    monkeypatch.setattr(
        execution,
        "run_analyze_phase",
        lambda *a, **kw: AnalyzePhaseOutput(
            selection=SelectionBreakdown(user=(1,)),
            metrics_cache_hit=False,
            analysis_metrics=_frame_metrics(
                luminance=[0.5], motion=[0.0], frame_count=1, fps=Fraction(24)
            ),
        ),
    )
    monkeypatch.setattr(
        execution,
        "run_align_phase",
        lambda *a, **kw: AlignPhaseOutput(
            ctx.reference, ctx.comparisons, SelectionBreakdown(user=(1,))
        ),
    )
    monkeypatch.setattr(
        execution,
        "run_render_phase",
        lambda *a, **kw: RenderPhaseOutput(
            _render_artifacts(screenshots_by_label={}, screenshot_dir=None)
        ),
    )
    monkeypatch.setattr(execution, "run_metadata_phase", lambda *a, **kw: MetadataPhaseOutput(None))
    monkeypatch.setattr(execution, "run_publish_phase", lambda *a, **kw: PublishPhaseOutput(None))
    monkeypatch.setattr(execution, "run_report_phase", lambda *a, **kw: ReportPhaseOutput(None))
    monkeypatch.setattr(
        execution, "run_post_report_cleanup_phase", lambda *a, **kw: PostReportCleanupPhaseOutput()
    )
    steps = RunSteps(
        reporter=ctx.reporter or NullProgressReporter(), state=state, monotonic_timer=lambda: 0.0
    )

    assert execution.progress_step_names(request, ctx.config) == [
        "Analyze",
        "Align",
        "Render",
        "Publish",
        "Report",
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(_reject_request)) as client:
        deps = RunDependencies(http_client=client)
        await execution.run_selection_steps(
            ctx, steps, request=request, prep=prep, state=state, deps=deps
        )
        assert [call.kwargs["name"] for call in starts.call_args_list] == [
            "frame_plan",
            "analyze",
            "align",
        ]
        assert starts.call_args.kwargs["total"] == 3
        starts.reset_mock()
        await execution.run_output_steps(
            ctx, steps, request=request, prep=prep, state=state, deps=deps
        )
    assert [call.kwargs["name"] for call in starts.call_args_list] == [
        "render",
        "metadata",
        "publish",
        "report",
        "post_report_cleanup",
    ]


@pytest.mark.parametrize("transport", ["tty", "pipe", "json"])
@pytest.mark.parametrize("configured", [True, False])
async def test_steps_distinguish_disabled_from_runtime_skips(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    transport: str,
    configured: bool,
) -> None:
    ctx = _context(tmp_path)
    config = ctx.config
    config.audio_alignment.enable = not configured
    config.report.enable = not configured
    config.slowpics.auto_upload = not configured
    config.slowpics.confirm_upload_after_report = not configured
    config.analysis.dark_frame_count = 0
    config.analysis.bright_frame_count = 0
    config.analysis.motion_frame_count = 0
    state = ExecutionState()
    request = make_run_request(
        config=config, root=tmp_path, skip_analysis=configured, skip_metadata=configured
    )
    reporter: RichProgressReporter | PlainProgressReporter | LogProgressReporter
    if transport == "tty":
        console = Console(stderr=True, force_terminal=True, no_color=True, width=120)
        monkeypatch.setattr("frame_compare.utils.progress.human_console", lambda **_: console)
        reporter = RichProgressReporter()
    elif transport == "pipe":
        reporter = PlainProgressReporter()
    else:
        reporter = LogProgressReporter()
    monkeypatch.setattr(
        execution,
        "select_initial_frame_plan",
        lambda *a, **kw: FramePlanPhaseOutput(SelectionBreakdown(user=(0,))),
    )
    monkeypatch.setattr(
        execution,
        "run_align_phase",
        lambda *a, **kw: AlignPhaseOutput(
            ctx.reference, ctx.comparisons, SelectionBreakdown(user=(0,))
        ),
    )
    monkeypatch.setattr(
        execution,
        "run_render_phase",
        lambda *a, **kw: RenderPhaseOutput(
            _render_artifacts(screenshots_by_label={}, screenshot_dir=None)
        ),
    )
    monkeypatch.setattr(execution, "run_metadata_phase", lambda *a, **kw: MetadataPhaseOutput(None))
    monkeypatch.setattr(execution, "run_report_phase", lambda *a, **kw: ReportPhaseOutput(None))
    monkeypatch.setattr(
        execution,
        "run_confirm_slowpics_upload_phase",
        lambda *a, **kw: ConfirmSlowpicsUploadPhaseOutput("declined"),
    )
    monkeypatch.setattr(
        execution, "run_post_report_cleanup_phase", lambda *a, **kw: PostReportCleanupPhaseOutput()
    )
    steps = RunSteps(reporter=reporter, state=state, monotonic_timer=lambda: 0.0)
    prep = prep_for_context(ctx)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_reject_request)) as client:
        deps = RunDependencies(http_client=client)
        with capture_logs() as logs:
            await execution.run_selection_steps(
                ctx, steps, request=request, prep=prep, state=state, deps=deps
            )
            await execution.run_output_steps(
                ctx, steps, request=request, prep=prep, state=state, deps=deps
            )

    expected = (
        {"analyze", "align", "metadata", "publish", "report"}
        if configured
        else {"analyze", "publish"}
    )
    output = capsys.readouterr().err
    if transport == "json":
        assert output == ""
        assert {
            event["phase"]
            for event in logs
            if event.get("event") == "phase_completed" and event.get("status") == "skipped"
        } == expected
        return
    plain = Text.from_ansi(output).plain.lower()
    if configured:
        # Configuration-disabled steps never start on a human reporter.
        assert [name for name in sorted(expected) if name in plain] == []
    elif transport == "tty":
        lines = [" ".join(line.split()) for line in plain.splitlines()]
        assert any(line.endswith("– analyze not required") for line in lines)
        assert any(line.endswith("– publish declined") for line in lines)
    else:
        skip_lines = [line for line in output.splitlines() if line.startswith("[SKIP]")]
        assert skip_lines == ["[SKIP] ANALYZE  Not required", "[SKIP] PUBLISH  Declined"]


async def test_analyze_step_skips_when_request_disables_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _context(tmp_path)
    ctx.config.analysis.dark_frame_count = 1
    ctx.config.audio_alignment.enable = False
    reporter = Mock(spec=NullProgressReporter)
    ctx.reporter = reporter
    state = ExecutionState()
    analyze = Mock(side_effect=AssertionError("disabled analysis ran"))
    monkeypatch.setattr(
        execution,
        "select_initial_frame_plan",
        lambda *a, **kw: FramePlanPhaseOutput(SelectionBreakdown(user=(0,))),
    )
    monkeypatch.setattr(execution, "run_analyze_phase", analyze)

    await _run_selection(ctx, state, skip_analysis=True)

    analyze.assert_not_called()
    # Human progress leaves a configuration-disabled step out entirely.
    assert all("ANALYZE" not in call.args[0] for call in reporter.start_phase.call_args_list)
    assert ProgressPhaseStatus.SKIPPED not in {
        call.args[0] for call in reporter.complete_phase.call_args_list
    }
    assert "analyze" not in state.phase_timings
    request = make_run_request(root=tmp_path, config=ctx.config, skip_analysis=True)
    assert "Analyze" not in execution.progress_step_names(request, ctx.config)


@pytest.mark.parametrize("force_interactive", [False, True])
async def test_align_warns_on_ordinary_error_unless_prepared_config_forces_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, force_interactive: bool
) -> None:
    ctx = _context(tmp_path)
    ctx.config.audio_alignment.force_interactive = force_interactive
    state = ExecutionState()
    prep = prep_for_context(ctx)
    # Step policy must use the prepared config, regardless of the effective config.
    ctx.config = ctx.config.model_copy(deep=True)
    ctx.config.audio_alignment.force_interactive = not force_interactive
    reporter = Mock(spec=NullProgressReporter)
    render = Mock(
        return_value=RenderPhaseOutput(
            _render_artifacts(screenshots_by_label={}, screenshot_dir=None)
        )
    )
    monkeypatch.setattr(execution, "run_render_phase", render)
    ctx.config.report.enable = False
    ctx.config.slowpics.auto_upload = False
    error = RuntimeError("align failed")
    monkeypatch.setattr(
        execution,
        "select_initial_frame_plan",
        lambda *a, **kw: FramePlanPhaseOutput(SelectionBreakdown(user=(0,))),
    )
    monkeypatch.setattr(execution, "run_align_phase", Mock(side_effect=error))

    async def run() -> None:
        await execution.run_selection_steps(
            ctx,
            RunSteps(reporter=reporter, state=state, monotonic_timer=lambda: 0.0),
            request=make_run_request(root=tmp_path, config=ctx.config, skip_analysis=True),
            prep=prep,
            state=state,
            deps=RunDependencies(),
        )
        await _run_output(ctx, state, deps=RunDependencies())

    if force_interactive:
        with pytest.raises(RuntimeError) as caught:
            await run()
        assert caught.value is error
        assert state.warnings == []
        render.assert_not_called()
        status = ProgressPhaseStatus.FAILED
    else:
        await run()
        assert state.warnings == [RunWarning("alignment", "warning", "align: align failed")]
        status = ProgressPhaseStatus.WARNED
        render.assert_called_once()
    reporter.complete_phase.assert_called_with(status, summary=None, duration_text=None)


async def test_align_cleanup_error_is_fatal_and_still_records_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _context(tmp_path)
    state = ExecutionState()
    error = AudioAlignmentCleanupError("could not release alignment resources")
    monkeypatch.setattr(
        execution,
        "select_initial_frame_plan",
        lambda *a, **kw: FramePlanPhaseOutput(SelectionBreakdown(user=(0,))),
    )
    monkeypatch.setattr(execution, "run_align_phase", Mock(side_effect=error))

    with pytest.raises(AudioAlignmentCleanupError) as caught:
        await _run_selection(ctx, state, skip_analysis=True)
    assert caught.value is error
    assert state.warnings == [RunWarning("alignment", "warning", f"align: {error}")]


async def test_align_step_records_review_split_duration_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _context(tmp_path)
    state = ExecutionState()
    reporter = Mock(spec=NullProgressReporter)
    clock = iter([0.0, 0.0, 100.0, 160.0])
    output = AlignPhaseOutput(
        reference=ctx.reference,
        comparisons=ctx.comparisons,
        selection=SelectionBreakdown(user=(1,)),
        success_summary="1 pair confirmed in VSView",
        review_seconds=42.5,
    )
    monkeypatch.setattr(
        execution,
        "select_initial_frame_plan",
        lambda *a, **kw: FramePlanPhaseOutput(SelectionBreakdown(user=(0,))),
    )
    monkeypatch.setattr(execution, "run_align_phase", lambda *a, **kw: output)
    await execution.run_selection_steps(
        ctx,
        RunSteps(reporter=reporter, state=state, monotonic_timer=lambda: next(clock)),
        request=make_run_request(root=tmp_path, config=ctx.config, skip_analysis=True),
        prep=prep_for_context(ctx),
        state=state,
        deps=RunDependencies(),
    )

    assert state.phase_timings["align"] == pytest.approx(60.0)
    reporter.complete_phase.assert_called_with(
        ProgressPhaseStatus.COMPLETED,
        summary="1 pair confirmed in VSView",
        duration_text="17.5 s + 42.5 s review",
    )
    assert state.vsview_review_seconds == pytest.approx(42.5)
    state.workspace = ctx.workspace
    run_dir = ctx.workspace.run_dir
    assert run_dir is not None
    run_dir.mkdir()
    started = datetime(2026, 12, 11, tzinfo=UTC)
    assert record_run_result(
        state, started_at=started, completed_at=lambda: started, duration_seconds=60.0
    )
    assert read_run_result(run_dir / RUN_RESULT_FILENAME).phase_timings["align"] == 60.0
    assert "vsview_review_seconds" not in (run_dir / RUN_RESULT_FILENAME).read_text(
        encoding="utf-8"
    )
