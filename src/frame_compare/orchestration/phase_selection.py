"""Selection and analysis phase work plus shared frame-selection translations."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import frame_compare.analysis.cache_io as cache_io
from frame_compare.analysis.errors import (
    MetricsCalculationError,
    SelectionError,
    SelectionFailureKind,
)
from frame_compare.analysis.metrics import calculate_metrics
from frame_compare.analysis.selection import select_frames, select_random_frames
from frame_compare.analysis.types import (
    FrameMetrics,
    SelectionBreakdown,
)
from frame_compare.analysis.window import SelectionWindow
from frame_compare.config.schema_enums import FrameFilter
from frame_compare.orchestration.analysis_policy import needs_analysis
from frame_compare.orchestration.context import (
    ClipState,
    RunContext,
)
from frame_compare.orchestration.execution_types import AnalyzePhaseOutput, FramePlanPhaseOutput
from frame_compare.orchestration.full_window_retry import (
    raise_if_full_window_retry_runtime_failed,
    recover_from_exclusion_selection_failure,
)
from frame_compare.orchestration.selection_domain import metric_request_for_domain
from frame_compare.services.errors import AudioAlignmentError
from frame_compare.utils.run_warnings import RunWarning
from frame_compare.utils.types import WorkspacePaths

if TYPE_CHECKING:
    from frame_compare.config.schema import AnalysisConfig
    from frame_compare.vs.loader import VSLoader


def select_initial_frame_plan(
    ctx: RunContext,
    *,
    vs_loader: VSLoader | None = None,
) -> FramePlanPhaseOutput:
    """Select the initial plan, with one consent-gated exclusion recovery attempt."""
    try:
        return _select_initial_frame_plan_once(ctx)
    except SelectionError as error:
        recovery_warnings = recover_from_exclusion_selection_failure(
            ctx,
            error,
            vs_loader=vs_loader,
        )
    try:
        output = _select_initial_frame_plan_once(ctx)
    except SelectionError as error:
        recover_from_exclusion_selection_failure(ctx, error, vs_loader=vs_loader)
        raise AssertionError("full-window retry failure must raise") from error
    return FramePlanPhaseOutput(
        selection=output.selection,
        warnings=[*output.warnings, *recovery_warnings],
    )


def _select_initial_frame_plan_once(ctx: RunContext) -> FramePlanPhaseOutput:
    window_start, frame_count = _selection_window_for_context(ctx)
    source_offset = ctx.reference.trim.trim_start_frames + window_start
    user_frames = tuple(
        sorted(
            {
                frame
                for frame in ctx.config.analysis.user_frames
                if source_offset <= frame < source_offset + frame_count
            }
        )
    )
    excluded_random_indices = {frame - source_offset for frame in user_frames}
    random_count = ctx.config.analysis.random_frame_count
    available_random_count = frame_count - len(excluded_random_indices)
    if random_count > available_random_count:
        raise SelectionError(
            "insufficient random candidates after user frames",
            requested=random_count,
            found=available_random_count,
            kind=SelectionFailureKind.INSUFFICIENT_RANDOM_CANDIDATES,
        )
    random_frames = select_random_frames(
        frame_count,
        random_count,
        ctx.config.analysis.random_seed,
        excluded_random_indices,
        selection_fps=ctx.reference.effective_fps,
    )
    selection = SelectionBreakdown(
        user=user_frames,
        random=tuple(frame + source_offset for frame in random_frames),
    )
    requested_initial_count = len(ctx.config.analysis.user_frames) + (
        ctx.config.analysis.random_frame_count
    )
    if requested_initial_count > 0 and not selection and not needs_analysis(ctx.config.analysis):
        raise SelectionError(
            "no selectable user or random frames remain after trims/windowing",
            requested=requested_initial_count,
            found=0,
            kind=SelectionFailureKind.NO_INITIAL_FRAMES,
        )
    return FramePlanPhaseOutput(
        selection=selection,
        warnings=_dropped_user_frame_warnings(ctx, selection.user),
    )


def shared_source_frame_range(reference: ClipState, comparisons: Sequence[ClipState]) -> range:
    length = min(clip.effective_num_frames() for clip in (reference, *comparisons))
    start = reference.trim.trim_start_frames
    return range(start, start + length)


def user_frames_outside_shared_range(ctx: RunContext) -> tuple[int, ...]:
    shared = shared_source_frame_range(ctx.reference, ctx.comparisons)
    return tuple(
        sorted({frame for frame in ctx.config.analysis.user_frames if frame not in shared})
    )


def shared_range_drop_warning(frames: tuple[int, ...]) -> RunWarning:
    count = len(frames)
    wording = "frame falls" if count == 1 else "frames fall"
    skipped = "was skipped" if count == 1 else "were skipped"
    return RunWarning(
        "frame selection",
        "warning",
        f"{count} requested {wording} outside the shared range and {skipped}: "
        + ", ".join(map(str, frames)),
        dropped_user_frames=frames,
    )


def _dropped_user_frame_warnings(ctx: RunContext, retained: tuple[int, ...]) -> list[RunWarning]:
    requested = ctx.config.analysis.user_frames
    outside_shared_range = user_frames_outside_shared_range(ctx)
    excluded = sorted(set(requested).difference(retained, outside_shared_range))
    warnings: list[RunWarning] = []
    if outside_shared_range:
        warnings.append(shared_range_drop_warning(outside_shared_range))
    if excluded:
        warnings.append(
            RunWarning(
                "frame selection",
                "warning",
                "frame selection: dropped user frame(s) outside trims/windowing: "
                + ", ".join(map(str, excluded)),
            )
        )
    return warnings


def _selection_window_for_context(ctx: RunContext) -> tuple[int, int]:
    window = ctx.selection_domain.selection_window
    if window.frame_count > 0:
        return window.start_frame, window.frame_count
    return 0, ctx.reference.effective_num_frames()


def run_analyze_phase(
    ctx: RunContext,
    *,
    input_videos: list[Path],
    workspace: WorkspacePaths,
    require_cache_only: bool = False,
    force_recompute: bool = False,
    vs_loader: VSLoader | None = None,
) -> AnalyzePhaseOutput:
    """Analyze and select, with one consent-gated exclusion recovery attempt."""
    try:
        return _run_analyze_phase_once(
            ctx,
            input_videos=input_videos,
            workspace=workspace,
            require_cache_only=require_cache_only,
            force_recompute=force_recompute,
            vs_loader=vs_loader,
        )
    except SelectionError as error:
        recovery_warnings = recover_from_exclusion_selection_failure(
            ctx,
            error,
            vs_loader=vs_loader,
        )
    except Exception as error:
        raise_if_full_window_retry_runtime_failed(ctx, error)
        raise
    try:
        output = _run_analyze_phase_once(
            ctx,
            input_videos=input_videos,
            workspace=workspace,
            require_cache_only=require_cache_only,
            force_recompute=force_recompute,
            vs_loader=vs_loader,
        )
    except SelectionError as error:
        recover_from_exclusion_selection_failure(ctx, error, vs_loader=vs_loader)
        raise AssertionError("full-window retry failure must raise") from error
    except Exception as error:
        raise_if_full_window_retry_runtime_failed(ctx, error)
        raise
    return AnalyzePhaseOutput(
        selection=output.selection,
        metrics_cache_hit=output.metrics_cache_hit,
        analysis_metrics=output.analysis_metrics,
        warnings=[
            *output.warnings,
            *_dropped_user_frame_warnings(ctx, output.selection.user),
            *recovery_warnings,
        ],
        supersedes_frame_plan_warnings=True,
        success_summary=_selected_frames_summary(len(output.selection)),
    )


def _run_analyze_phase_once(
    ctx: RunContext,
    *,
    input_videos: list[Path],
    workspace: WorkspacePaths,
    require_cache_only: bool = False,
    force_recompute: bool = False,
    vs_loader: VSLoader | None = None,
) -> AnalyzePhaseOutput:
    if ctx.selection_domain.analysis_clip is None:
        raise MetricsCalculationError("Analysis source was not resolved for metric analysis.")

    selection_domain = ctx.selection_domain.token
    metric_request = metric_request_for_domain(ctx.selection_domain, ctx.config)
    if require_cache_only:
        metrics = cache_io.acquire_required_metrics(
            metric_request,
            video_paths=input_videos,
            config=ctx.config.analysis,
            cache_dir=workspace.cache_dir,
            selection_domain=selection_domain,
        )
        metrics_cache_hit = True
    else:
        can_reuse_cache = (
            not force_recompute and ctx.selection_domain.full_window_retry_override is None
        )
        acquisition = calculate_metrics(
            metric_request,
            video_paths=input_videos,
            config=ctx.config.analysis,
            memory_limit_mb=ctx.config.runtime.memory_limit_mb,
            cache_dir=workspace.cache_dir,
            reporter=ctx.reporter,
            vs_loader=vs_loader,
            selection_domain=selection_domain,
            force_recompute=force_recompute,
            on_cache_written=(
                (lambda: ctx.reusable_cache_writes.add("analysis")) if can_reuse_cache else None
            ),
        )
        metrics = acquisition.metrics
        metrics_cache_hit = acquisition.disposition == "hit"
    selection_config = ctx.config.analysis
    if (
        ctx.selection_domain.full_window_retry_override is not None
        and ctx.config.audio_alignment.enable
        and ctx.comparisons
    ):
        # Preserve the original ranking when Align can only retain the retry's picks.
        selection_config = selection_config.model_copy(update={"frame_filter": FrameFilter.OFF})
    selection = _select_frames_for_selection_domain(
        metrics=metrics,
        reference=ctx.reference,
        analysis_clip=ctx.selection_domain.analysis_clip,
        selection_window=ctx.selection_domain.selection_window,
        config=selection_config,
    )
    return AnalyzePhaseOutput(
        selection=selection,
        metrics_cache_hit=metrics_cache_hit,
        analysis_metrics=metrics,
        success_summary=_selected_frames_summary(len(selection)),
    )


def _selected_frames_summary(count: int) -> str:
    """Return the durable Analyze summary for a selected frame count."""
    if count == 1:
        return "1 frame selected"
    return f"{count} frames selected"


def _select_frames_for_selection_domain(
    *,
    metrics: FrameMetrics,
    reference: ClipState,
    analysis_clip: ClipState,
    selection_window: SelectionWindow,
    config: AnalysisConfig,
) -> SelectionBreakdown:
    window_start, frame_count = (
        (selection_window.start_frame, selection_window.frame_count)
        if selection_window.frame_count > 0
        else (0, reference.effective_num_frames())
    )
    if frame_count <= 0:
        raise SelectionError(
            "reference source trims leave no selectable frames",
            0,
            0,
            kind=SelectionFailureKind.EMPTY_REFERENCE_DOMAIN,
        )
    expected_metric_start = analysis_clip.trim.trim_start_frames + window_start
    if (
        metrics.metadata.metric_source_start != expected_metric_start
        or metrics.metadata.metric_source_end_exclusive != expected_metric_start + frame_count
        or len(metrics.luminance) != metrics.metadata.frame_count
        or len(metrics.motion) != metrics.metadata.frame_count
        or len(metrics.detail) != metrics.metadata.frame_count
    ):
        raise MetricsCalculationError(
            "Analysis metrics do not match the requested selection window"
        )
    source_offset = reference.trim.trim_start_frames + window_start
    selection = select_frames(
        metrics=metrics,
        config=config.model_copy(
            update={
                "user_frames": [
                    frame - source_offset
                    for frame in config.user_frames
                    if source_offset <= frame < source_offset + frame_count
                ]
            }
        ),
        selection_fps=reference.effective_fps,
    )
    return selection.offset(source_offset)


def map_aligned_to_source_frame(*, clip: ClipState, aligned_frame: int) -> int:
    source_frame = clip.trim.trim_start_frames + aligned_frame
    trim_start = clip.trim.trim_start_frames
    trim_end = (
        clip.trim.trim_end_frame_inclusive
        if clip.trim.trim_end_frame_inclusive is not None
        else clip.probe.num_frames - 1
    )
    if source_frame < trim_start:
        raise AudioAlignmentError(
            f"Aligned frame {aligned_frame} is before trimmed domain for {clip.path.name}."
        )
    if source_frame > trim_end:
        raise AudioAlignmentError(
            f"Aligned frame {aligned_frame} exceeds trimmed domain for {clip.path.name}."
        )
    return source_frame
