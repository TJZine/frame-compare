"""Audio-alignment phase execution and aligned-frame normalization."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from frame_compare.analysis.errors import (
    MetricsCalculationError,
    SelectionError,
    SelectionFailureKind,
)
from frame_compare.analysis.metrics import slice_frame_metrics
from frame_compare.analysis.selection import select_frames, select_random_frames
from frame_compare.analysis.types import SelectionBreakdown
from frame_compare.orchestration.context import ClipAlignmentState, ClipState, RunContext
from frame_compare.orchestration.execution_types import AlignPhaseOutput
from frame_compare.orchestration.full_window_retry import (
    raise_if_full_window_retry_failed,
    raise_if_full_window_retry_runtime_failed,
)
from frame_compare.orchestration.phase_selection import (
    shared_range_drop_warning,
    shared_source_frame_range,
)
from frame_compare.orchestration.presentation import join_source_names
from frame_compare.render.prepare import resolve_tonemap_settings
from frame_compare.services.alignment import (
    align_clips_from_request,
    format_rejected_alignment_warning,
)
from frame_compare.services.errors import AlignmentApplicationError, AudioAlignmentError
from frame_compare.services.release_identity import (
    ShortNameSource,
    common_content_identity,
    format_compact_identity,
    format_content_identity,
    format_release_descriptor,
    short_source_names,
)
from frame_compare.services.types import (
    AlignmentConfig,
    ComparisonResolution,
)
from frame_compare.utils.alignment_math import aligned_frame_ranges
from frame_compare.utils.progress_protocol import AlignmentSummary, AlignmentSummaryEntry
from frame_compare.utils.run_warnings import RunWarning
from frame_compare.utils.terminal_theme import format_duration
from frame_compare.utils.types import (
    AlignmentCacheSettings,
    AlignmentClipIdentity,
    AlignmentClipRequest,
    AlignmentRequest,
    AlignmentSelectedReferenceRelationship,
)

log = structlog.get_logger()

if TYPE_CHECKING:
    from frame_compare.vs.loader import VSLoader


async def run_align_phase(
    ctx: RunContext,
    *,
    vs_loader: VSLoader | None = None,
    verbose: bool = False,
    quiet: bool = False,
    json_output: bool = False,
    on_diagnostics_written: Callable[[Path], None] | None = None,
) -> AlignPhaseOutput:
    if not ctx.comparisons:
        return AlignPhaseOutput(
            reference=ctx.reference,
            comparisons=list(ctx.comparisons),
            selection=ctx.selection.breakdown,
        )
    alignment_config = AlignmentConfig(
        enable=ctx.config.audio_alignment.enable,
        memory_limit_mb=ctx.config.runtime.memory_limit_mb,
        use_vsview=ctx.config.audio_alignment.use_vsview,
        force_interactive=ctx.config.audio_alignment.force_interactive,
        cache_results=ctx.config.audio_alignment.cache_results,
        no_color=ctx.no_color,
        preview_tonemap=(
            resolve_tonemap_settings(ctx.config) if ctx.config.color.enable_tonemap else None
        ),
    )
    alignment_request = _alignment_request_from_context(ctx)
    log.debug(
        "alignment_request_prepared",
        comparisons=len(alignment_request.comparisons),
        generated_dir=str(alignment_request.generated_dir),
        previous_offsets=alignment_request.previous_offsets,
        shared_alignment_cache_dir=str(alignment_request.shared_alignment_cache_dir),
    )
    outcome = await align_clips_from_request(
        alignment_request,
        alignment_config,
        progress=ctx.reporter,
        frame_props_by_stem={
            ctx.reference.path.stem: dict(ctx.reference.probe.preserved_frame_props),
            **{comp.path.stem: dict(comp.probe.preserved_frame_props) for comp in ctx.comparisons},
        },
        vs_loader=vs_loader,
        verbose=verbose,
        quiet=quiet,
        json_output=json_output,
        on_reusable_cache_written=lambda: ctx.reusable_cache_writes.add("alignment"),
        on_diagnostics_written=on_diagnostics_written,
    )

    results = outcome.results
    review_summary = outcome.review

    updated_comparisons: list[ClipState] = []
    warnings: list[RunWarning] = []
    for comparison, comparison_request, result in zip(
        ctx.comparisons, alignment_request.comparisons, results, strict=True
    ):
        alignment = None
        if result.applied:
            frame_offset = result.frame_offset
            assert frame_offset is not None
            alignment = ClipAlignmentState(
                reference_stem=Path(result.reference_clip).stem,
                comparison_stem=Path(result.comparison_clip).stem,
                relative_offset_frames=frame_offset,
                source=result.source,
                stability=result.stability,
            )
        else:
            warnings.append(
                format_rejected_alignment_warning(
                    result,
                    comparison_label=comparison_request.short_name or comparison_request.label,
                    comparison_path=comparison.path,
                )
            )
        updated_comparisons.append(
            replace(
                comparison,
                alignment=alignment,
                audio_attempt=result.audio_attempt,
            )
        )
    offsets = [result.frame_offset for result in results]
    has_accepted_offset = any(offset is not None for offset in offsets)
    try:
        ranges = aligned_frame_ranges(
            alignment_request.reference.base_frames,
            [clip.base_frames for clip in alignment_request.comparisons],
            offsets,
        )
        if ranges is None:
            raise AudioAlignmentError("No overlapping frames after alignment normalization.")
        ref_trim, comp_trims = ranges
        reference = _with_aligned_range(ctx.reference, ref_trim)
        comparisons = [
            _with_aligned_range(comp, comp_trim)
            for comp, comp_trim in zip(updated_comparisons, comp_trims, strict=True)
        ]
        selection = _select_in_aligned_range(ctx, shared_source_frame_range(reference, comparisons))
    except SelectionError as error:
        raise_if_full_window_retry_failed(ctx, error)
        if has_accepted_offset:
            raise _alignment_application_error(error) from error
        raise
    except (AudioAlignmentError, MetricsCalculationError) as error:
        raise_if_full_window_retry_runtime_failed(ctx, error)
        if has_accepted_offset:
            raise _alignment_application_error(error) from error
        raise

    dropped = tuple(frame for frame in ctx.selection.breakdown.user if frame not in selection.user)
    if dropped:
        warnings.append(shared_range_drop_warning(dropped))
    return AlignPhaseOutput(
        reference=reference,
        comparisons=comparisons,
        selection=selection,
        warnings=warnings,
        alignment_summary=_align_success_summary(
            request=alignment_request,
            resolutions=outcome.resolutions,
            review_ran=review_summary.review_ran,
            extra_footage=_extra_footage_note(
                request=alignment_request,
                originals=[ctx.reference, *ctx.comparisons],
                aligned=[reference, *comparisons],
            ),
        ),
        review_seconds=review_summary.review_seconds,
        review_unresolved=review_summary.review_unresolved,
        has_unapplied_offsets=any(not result.applied for result in results),
    )


def _align_success_summary(
    *,
    request: AlignmentRequest,
    resolutions: Sequence[ComparisonResolution],
    review_ran: bool,
    extra_footage: str | None = None,
) -> AlignmentSummary:
    """Build final human facts from the authority owner's ordered resolutions."""
    entries: list[AlignmentSummaryEntry] = []
    origins = {
        "computed_this_run": "audio",
        "shared_computed_offsets": "reused from last run",
        "shared_previous_offsets": "previously confirmed",
        "interactive_confirmed_this_run": "confirmed in VSView" if review_ran else "manual offset",
    }
    for comparison, resolution in zip(request.comparisons, resolutions, strict=False):
        origin = origins[resolution.origin]
        if review_ran and resolution.origin != "interactive_confirmed_this_run":
            origin = "kept"
        attempt = resolution.result.audio_attempt
        candidate = attempt.decision.candidate if attempt is not None else None
        entries.append(
            AlignmentSummaryEntry(
                name=_request_short_name(comparison),
                offset=resolution.accepted_offset,
                origin=origin,
                audio_candidate=candidate.frame_offset if candidate is not None else None,
            )
        )
    return AlignmentSummary(tuple(entries), extra_footage=extra_footage)


def _extra_footage_note(
    *,
    request: AlignmentRequest,
    originals: Sequence[ClipState],
    aligned: Sequence[ClipState],
) -> str | None:
    if len({clip.probe.num_frames for clip in originals}) <= 1:
        return None
    sources_by_extent: dict[tuple[str | None, str | None], list[str]] = {}
    for source, original, final in zip(
        [request.reference, *request.comparisons], originals, aligned, strict=True
    ):
        start = final.trim.trim_start_frames - original.trim.trim_start_frames
        original_end = original.trim.trim_start_frames + original.effective_num_frames()
        final_end = final.trim.trim_start_frames + final.effective_num_frames()
        end = original_end - final_end
        extent = (
            format_duration(float(start / original.effective_fps)) if start > 0 else None,
            format_duration(float(end / original.effective_fps)) if end > 0 else None,
        )
        sources_by_extent.setdefault(extent, []).append(_request_short_name(source))

    shared_sources = sources_by_extent.pop((None, None), [])
    comparator = f" than {shared_sources[0]}" if len(shared_sources) == 1 else ""
    parts: list[str] = []
    for (start, end), names in sources_by_extent.items():
        extents: list[str] = []
        if start is not None:
            extents.append(f"{start} more at the start")
        if end is not None:
            extents.append(f"{end} more at the end")
        verb = "has" if len(names) == 1 else "have"
        parts.append(f"{join_source_names(names)} {verb} {' and '.join(extents)}{comparator}")
    return "; ".join(parts) + "; frames come from the shared range." if parts else None


def _request_short_name(comparison: AlignmentClipRequest) -> str:
    """Return the comparison's short name with label/path fallbacks."""
    return comparison.short_name or comparison.label or comparison.path.name


def _alignment_request_from_context(ctx: RunContext) -> AlignmentRequest:
    settings = AlignmentCacheSettings(
        max_offset_seconds=ctx.config.audio_alignment.max_offset_seconds,
        channel_strategy=ctx.config.audio_alignment.channel_strategy,
    )
    clips = [ctx.reference, *ctx.comparisons]
    identities = [clip.release_identity for clip in clips]
    common_content = (
        common_content_identity([identity for identity in identities if identity is not None])
        if all(identity is not None for identity in identities)
        else None
    )
    short_names = short_source_names(
        [
            ShortNameSource(
                identity=clip.release_identity,
                label=clip.label,
                label_is_explicit=clip.label_is_explicit,
                stem=clip.path.stem,
            )
            for clip in clips
        ],
    )
    short_names = [short or clip.path.name for short, clip in zip(short_names, clips, strict=True)]
    presentation_names = [
        _alignment_presentation_name(clip, common_content is not None, short_names[index])
        for index, clip in enumerate(clips)
    ]
    counts = {name: presentation_names.count(name) for name in presentation_names}
    presentation_names = [
        clip.path.name if not name or counts[name] > 1 else name
        for clip, name in zip(clips, presentation_names, strict=True)
    ]
    return AlignmentRequest(
        reference=_alignment_clip_request(
            ctx.reference,
            selected_audio_stream=ctx.config.audio_alignment.reference_stream,
            presentation_name=presentation_names[0],
            short_name=short_names[0],
        ),
        selected_reference_relationship=_selected_reference_relationship(ctx),
        comparisons=[
            _alignment_clip_request(
                comparison,
                selected_audio_stream=ctx.config.audio_alignment.comparison_streams.get(
                    comparison.path.stem
                ),
                presentation_name=presentation_names[index],
                short_name=short_names[index],
            )
            for index, comparison in enumerate(ctx.comparisons, start=1)
        ],
        previous_offsets=ctx.config.audio_alignment.previous_offsets,
        generated_dir=ctx.workspace.generated_dir,
        workspace_root=ctx.workspace.root,
        shared_alignment_cache_dir=ctx.workspace.shared_alignment_cache_dir,
        settings=settings,
        presentation_content=(
            None if common_content is None else format_content_identity(common_content)
        ),
        alignment_diagnostics_dir=ctx.workspace.alignment_diagnostics_dir,
        alignment_diagnostics_root=ctx.workspace.generated_root,
    )


def _alignment_presentation_name(clip: ClipState, has_common_content: bool, short_name: str) -> str:
    if clip.label_is_explicit and clip.label.strip():
        return clip.label.strip()
    if clip.release_identity is None:
        return clip.path.name
    formatter = format_release_descriptor if has_common_content else format_compact_identity
    return (
        formatter(clip.release_identity, separator=" · ", short_name=short_name) or clip.path.name
    )


def _selected_reference_relationship(ctx: RunContext) -> AlignmentSelectedReferenceRelationship:
    configured_reference = ctx.config.sources.reference
    if configured_reference is None or configured_reference == "auto":
        return "auto"
    return "configured"


def _alignment_clip_request(
    clip: ClipState,
    *,
    selected_audio_stream: int | None,
    presentation_name: str | None = None,
    short_name: str | None = None,
) -> AlignmentClipRequest:
    fingerprint = clip.probe.fingerprint
    return AlignmentClipRequest(
        path=clip.path,
        label=clip.label,
        identity=AlignmentClipIdentity(
            path=fingerprint.path,
            size_bytes=fingerprint.size_bytes,
            mtime_ns=fingerprint.mtime_ns,
        ),
        trim_start_frames=clip.trim.trim_start_frames,
        trim_end_frame_inclusive=clip.trim.trim_end_frame_inclusive,
        effective_fps_num=clip.effective_fps.numerator,
        effective_fps_den=clip.effective_fps.denominator,
        source_fps_num=clip.source_fps.numerator,
        source_fps_den=clip.source_fps.denominator,
        source_frame_count=clip.probe.num_frames,
        selected_audio_stream=selected_audio_stream,
        active_rect_x=None if clip.active_rect is None else clip.active_rect.x,
        active_rect_y=None if clip.active_rect is None else clip.active_rect.y,
        active_rect_width=None if clip.active_rect is None else clip.active_rect.width,
        active_rect_height=None if clip.active_rect is None else clip.active_rect.height,
        preserved_frame_props=dict(clip.probe.preserved_frame_props),
        presentation_name=presentation_name,
        short_name=short_name,
    )


def _alignment_application_error(
    error: SelectionError | AudioAlignmentError | MetricsCalculationError,
) -> AlignmentApplicationError:
    if isinstance(error, SelectionError):
        reason = f"{error.reason} (requested {error.requested}, found {error.found})"
    elif isinstance(error, AudioAlignmentError):
        reason = error.reason
    else:
        reason = error.context.message
    return AlignmentApplicationError(
        reason,
        category="invalid_aligned_selection",
        stage="apply",
        hint="Choose frames in the shared aligned range or adjust the requested frame count.",
    )


def _with_aligned_range(clip: ClipState, frames: range) -> ClipState:
    return clip.with_trim(
        trim_start_frames=frames.start,
        trim_end_frame_inclusive=frames.stop - 1,
    )


def _select_in_aligned_range(ctx: RunContext, shared: range) -> SelectionBreakdown:
    window = ctx.selection_domain.selection_window
    window_start = ctx.reference.trim.trim_start_frames
    if window.frame_count:
        window_start += window.start_frame
        window_stop = window_start + window.frame_count
        shared = range(max(shared.start, window_start), min(shared.stop, window_stop))
    if not shared:
        raise AudioAlignmentError("No overlapping frames remain after alignment.")

    initial = ctx.selection.breakdown
    retained = initial.within(shared)
    generated_count = len(initial) - len(initial.user)
    retained_count = len(retained) - len(retained.user)
    if not retained and generated_count == 0:
        raise AudioAlignmentError("No selected frames remain after alignment.")
    if retained_count == generated_count:
        return retained

    capacity = len(shared) - len(retained.user)
    if generated_count > capacity:
        raise SelectionError(
            "insufficient generated candidates after alignment",
            requested=generated_count,
            found=capacity,
            kind=SelectionFailureKind.INSUFFICIENT_ALIGNED_CANDIDATES,
        )
    if ctx.selection_domain.full_window_retry_override is not None:
        raise SelectionError(
            "insufficient generated frames after full-window retry alignment",
            requested=generated_count,
            found=retained_count,
            kind=SelectionFailureKind.INSUFFICIENT_ALIGNED_CANDIDATES,
        )

    config = ctx.config.analysis
    local_users = [frame - shared.start for frame in retained.user]
    metrics = ctx.selection.analysis_metrics
    if metrics is not None:
        return select_frames(
            metrics=slice_frame_metrics(
                metrics=metrics,
                start_index=shared.start - window_start,
                frame_count=len(shared),
            ),
            config=config.model_copy(
                update={
                    "user_frames": local_users,
                    "dark_frame_count": len(initial.quantile_dark),
                    "bright_frame_count": len(initial.quantile_bright),
                    "motion_frame_count": len(initial.motion),
                    "random_frame_count": len(initial.random),
                }
            ),
            selection_fps=ctx.reference.effective_fps,
        ).offset(shared.start)

    # The provisional selection contains only explicitly requested User and Random frames.
    return SelectionBreakdown(
        user=retained.user,
        random=tuple(
            frame + shared.start
            for frame in select_random_frames(
                len(shared),
                len(initial.random),
                config.random_seed,
                set(local_users),
                selection_fps=ctx.reference.effective_fps,
            )
        ),
    )
