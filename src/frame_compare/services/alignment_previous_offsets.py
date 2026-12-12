"""Previous-offset reuse policy for audio alignment."""

from __future__ import annotations

from collections.abc import Sequence

from frame_compare.services.alignment_keys import alignment_key
from frame_compare.services.alignment_resolution import resolution_from_reuse
from frame_compare.services.alignment_reuse_cache import (
    comparison_cache_key,
    load_reusable_offset_entries,
)
from frame_compare.services.alignment_reuse_prompt import (
    PreviousOffsetPromptInput,
    PreviousOffsetPromptRow,
    previous_offset_prompt_input_from_rows,
    prompt_for_previous_offset_reuse,
)
from frame_compare.services.errors import AudioAlignmentError
from frame_compare.services.types import (
    AlignmentConfig,
    AlignmentResult,
    ComparisonResolution,
    ReusableAlignmentEntry,
)
from frame_compare.utils.alignment_math import aligned_frame_ranges
from frame_compare.utils.cancellation import raise_if_cancelling
from frame_compare.utils.progress_protocol import ProgressReporter
from frame_compare.utils.types import AlignmentClipRequest, AlignmentRequest

__all__ = [
    "apply_shared_reuse",
    "can_reuse_written_offsets_without_confirmation",
    "prompt_for_previous_alignment_offset_reuse",
    "validate_previous_offsets_policy",
]


def _alignment_key_from_request(
    request: AlignmentRequest,
    comparison: AlignmentClipRequest,
) -> str:
    return alignment_key(request.reference.path, comparison.path)


def validate_previous_offsets_policy(request: AlignmentRequest, config: AlignmentConfig) -> None:
    if request.previous_offsets == "disabled":
        return
    if not config.cache_results:
        raise AudioAlignmentError(
            "audio_alignment.previous_offsets requires audio_alignment.cache_results = true."
        )
    if config.force_interactive:
        raise AudioAlignmentError(
            "audio_alignment.force_interactive is incompatible with previous offset reuse."
        )


def _shared_reuse_prompt_input(
    *,
    request: AlignmentRequest,
    unresolved_comparisons: list[AlignmentClipRequest],
    reusable_entries: dict[str, ReusableAlignmentEntry],
) -> PreviousOffsetPromptInput:
    rows: list[PreviousOffsetPromptRow] = []
    for comparison in unresolved_comparisons:
        entry = reusable_entries[comparison_cache_key(comparison)]
        result = entry.result
        assert result.frame_offset is not None
        assert result.time_offset_seconds is not None
        rows.append(
            PreviousOffsetPromptRow(
                label=comparison.label,
                filename=comparison.path.name,
                stem=comparison.path.stem,
                path=str(comparison.path),
                frame_offset=result.frame_offset,
                time_offset_seconds=result.time_offset_seconds,
                accepted_at=entry.accepted_at,
                source="computed" if entry.origin == "computed" else "confirmed",
                short_name=comparison.short_name,
            )
        )
    return previous_offset_prompt_input_from_rows(
        request=request,
        rows=rows,
    )


def can_reuse_written_offsets_without_confirmation(
    request: AlignmentRequest, resolutions: Sequence[ComparisonResolution]
) -> bool:
    """Whether a written source set can supply the next run without confirming offsets."""
    return request.previous_offsets == "always" or all(
        resolution.origin != "interactive_confirmed_this_run"
        or (resolution.computed_fallback is not None and resolution.computed_fallback.applied)
        for resolution in resolutions
    )


def apply_shared_reuse(
    *,
    request: AlignmentRequest,
    cache_results: bool,
    progress: ProgressReporter | None,
    no_color: bool,
    verbose: bool = False,
) -> tuple[dict[str, ComparisonResolution], bool]:
    """Apply shared cache hits and return whether confirmed reuse completed alignment."""
    if not cache_results or not request.comparisons:
        return {}, False

    reusable_entries = load_reusable_offset_entries(request)
    if reusable_entries is None:
        return {}, False

    confirmed_comparisons = [
        comparison
        for comparison in request.comparisons
        if reusable_entries[comparison_cache_key(comparison)].origin == "interactive_confirmed"
    ]
    reuse_confirmed = bool(confirmed_comparisons) and request.previous_offsets == "always"
    if confirmed_comparisons and request.previous_offsets == "prompt":
        reuse_confirmed = prompt_for_previous_alignment_offset_reuse(
            prompt_input=_shared_reuse_prompt_input(
                request=request,
                unresolved_comparisons=confirmed_comparisons,
                reusable_entries=reusable_entries,
            ),
            progress=progress,
            no_color=no_color,
            verbose=verbose,
        )
    choices: list[tuple[AlignmentClipRequest, AlignmentResult, bool]] = []
    for comparison in request.comparisons:
        comparison_key = comparison_cache_key(comparison)
        entry = reusable_entries[comparison_key]
        used_confirmation = entry.origin == "interactive_confirmed" and reuse_confirmed
        result = (
            entry.result
            if entry.origin == "computed" or used_confirmation
            else entry.computed_result
        )
        if result is not None:
            choices.append((comparison, result, used_confirmation))

    # Declining confirmation can form a different set from the primary offsets
    # validated by the cache reader. Pending comparisons will be aligned afresh.
    if (
        confirmed_comparisons
        and not reuse_confirmed
        and aligned_frame_ranges(
            request.reference.base_frames,
            [clip.base_frames for clip, _, _ in choices],
            [result.frame_offset for _, result, _ in choices],
        )
        is None
    ):
        return {}, False

    resolutions: dict[str, ComparisonResolution] = {}
    for comparison, result, used_confirmation in choices:
        raise_if_cancelling()
        resolutions[_alignment_key_from_request(request, comparison)] = resolution_from_reuse(
            result,
            comparison_cache_key=comparison_cache_key(comparison),
            computed=not used_confirmation,
        )
    return resolutions, reuse_confirmed


def prompt_for_previous_alignment_offset_reuse(
    *,
    prompt_input: PreviousOffsetPromptInput,
    progress: ProgressReporter | None,
    no_color: bool,
    verbose: bool = False,
) -> bool:
    """Prompt for shared previous-offset reuse without owning reuse precedence."""
    return prompt_for_previous_offset_reuse(
        prompt_input=prompt_input,
        progress=progress,
        no_color=no_color,
        verbose=verbose,
    )
