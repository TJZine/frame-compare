"""Native VSView alignment-review policy and result application."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import structlog

from frame_compare.services.alignment_keys import alignment_key
from frame_compare.services.errors import AudioAlignmentCleanupError, AudioAlignmentError
from frame_compare.services.types import AlignmentConfig, AlignmentReviewSummary
from frame_compare.utils.alignment_math import aligned_frame_ranges
from frame_compare.utils.cancellation import raise_if_cancelling
from frame_compare.utils.progress_protocol import ProgressReporter
from frame_compare.utils.subproc_errors import SubprocessCleanupError
from frame_compare.utils.terminal import stream_is_tty
from frame_compare.utils.terminal_sections import take_run_block_separator
from frame_compare.utils.types import AlignmentClipRequest
from frame_compare.vs.loader import DefaultVSLoader
from frame_compare.vsview.adapter import (
    VSViewAvailabilityStatus,
    VSViewConfig,
    VSViewSessionRequest,
    check_vsview_availability,
    launch_alignment_verification_session,
)
from frame_compare.vsview.alignment_review_contract import (
    AlignmentReviewContractError,
    AlignmentReviewExpectedComparison,
    AlignmentReviewResult,
    ConfirmedAlignmentReviewDecision,
    read_alignment_review_result,
)
from frame_compare.vsview.errors import VSViewError
from frame_compare.vsview.output import (
    print_vsview_failure_details,
    print_vsview_review_result,
    print_vsview_unavailable,
)

if TYPE_CHECKING:
    from frame_compare.vs.loader import VSLoader

log = structlog.get_logger()


@dataclass(frozen=True)
class _TTYStatus:
    stdin: bool
    stdout: bool
    stderr: bool


@dataclass(frozen=True)
class _LaunchDecision:
    enabled: bool
    no_tty: bool


@dataclass(frozen=True)
class AlignmentVSViewOutcome:
    """Typed result of the optional native review without changing its wire contract."""

    confirmed_offsets: dict[str, int] | None
    review_outcome: Literal[
        "not_requested",
        "confirmed",
        "keep_current",
        "rejected_result",
        "no_result",
    ]
    confirmed_frame_pairs: tuple[tuple[str, int, int], ...] = ()
    review_seconds: float = 0.0
    comparisons_kept: int = 0

    @property
    def summary(self) -> AlignmentReviewSummary:
        reviewed = self.review_outcome in ("confirmed", "keep_current")
        confirmed = len(self.confirmed_offsets or {})
        return AlignmentReviewSummary(
            review_ran=reviewed,
            pairs_confirmed=confirmed,
            comparisons_kept=self.comparisons_kept,
            review_seconds=self.review_seconds,
            review_unresolved=self.review_outcome in ("no_result", "rejected_result"),
        )


def _current_tty_status() -> _TTYStatus:
    return _TTYStatus(
        stdin=stream_is_tty(sys.stdin),
        stdout=stream_is_tty(sys.stdout),
        stderr=stream_is_tty(sys.stderr),
    )


def _launch_requested(config: AlignmentConfig) -> bool:
    return bool(config.use_vsview or config.force_interactive)


def _ensure_forced_availability(
    *,
    status: VSViewAvailabilityStatus,
    is_available: bool,
    probe_failure_reason: str,
) -> None:
    if is_available:
        return
    hint = "Run 'frame-compare doctor' to check VSView, or drop --force-interactive-alignment."
    if status == VSViewAvailabilityStatus.PROBE_FAILED:
        raise AudioAlignmentError(
            f"Interactive alignment requested but VSView {probe_failure_reason}.",
            hint=hint,
        )
    raise AudioAlignmentError(
        "Interactive alignment requested but VSView and the Frame Compare panel "
        "are not available in this Python environment.",
        hint=hint,
    )


def _log_optional_unavailable(
    *,
    status: VSViewAvailabilityStatus,
    hint: str | None,
    error_details: dict[str, str] | None,
    config: AlignmentConfig,
    tty_status: _TTYStatus,
) -> None:
    if tty_status.stderr:
        reason = {
            VSViewAvailabilityStatus.MISSING_RUNTIME: (
                "VSView and PySide6 are not installed in the Frame Compare environment."
            ),
            VSViewAvailabilityStatus.MISSING_PLUGIN: (
                "The Frame Compare alignment panel is not installed for VSView."
            ),
            VSViewAvailabilityStatus.PROBE_FAILED: "VSView availability check failed.",
        }.get(status, "VSView is unavailable.")
        print_vsview_unavailable(reason=reason, no_color=config.no_color)
        log_method = log.debug
    else:
        log_method = log.warning
    if status == VSViewAvailabilityStatus.PROBE_FAILED:
        log_method(
            "vsview_availability_probe_failed",
            exception_type=(error_details or {}).get("exception_type"),
            hint=hint,
            use_vsview=config.use_vsview,
            force_interactive=config.force_interactive,
        )
    elif config.use_vsview and not config.force_interactive:
        log_method(
            "vsview_unavailable",
            status=status.value,
            hint=hint,
            use_vsview=config.use_vsview,
            force_interactive=config.force_interactive,
        )


def _log_no_tty(script_path: Path, tty_status: _TTYStatus) -> None:
    log.warning(
        "vsview_no_tty",
        hint="Cannot launch VSView without an interactive terminal (TTY)",
        script_path=str(script_path),
        stdin_tty=tty_status.stdin,
        stdout_tty=tty_status.stdout,
        stderr_tty=tty_status.stderr,
    )


def _present_optional_launch_failed(
    exc: VSViewError,
    config: AlignmentConfig,
    *,
    verbose: bool,
    tty_status: _TTYStatus,
) -> None:
    if tty_status.stderr:
        print_vsview_unavailable(reason=exc.public_reason, no_color=config.no_color)
        if verbose and exc.command:
            print_vsview_failure_details(
                command=exc.command,
                reason=exc.public_reason,
                returncode=exc.returncode,
                startup_stderr=exc.startup_stderr,
                no_color=config.no_color,
            )
        log.debug(
            "vsview_optional_launch_failed",
            reason=exc.context.message,
            code=exc.code,
            force_interactive=config.force_interactive,
            use_vsview=config.use_vsview,
        )
        return
    log.warning(
        "vsview_optional_launch_failed",
        reason=exc.context.message,
        code=exc.code,
        force_interactive=config.force_interactive,
        use_vsview=config.use_vsview,
    )


def _suspend_progress_for_interaction(progress: ProgressReporter | None) -> bool:
    if progress is None:
        return False
    progress.suspend()
    return True


def _resolve_launch_decision(
    *,
    config: AlignmentConfig,
    is_available: bool,
    tty_status: _TTYStatus,
) -> _LaunchDecision:
    requested = _launch_requested(config)
    enabled = bool(requested and is_available and tty_status.stdin)
    return _LaunchDecision(
        enabled=enabled,
        no_tty=bool(requested and is_available and not tty_status.stdin),
    )


def _expected_comparisons(
    reference: AlignmentClipRequest,
    comparisons: list[AlignmentClipRequest],
) -> tuple[AlignmentReviewExpectedComparison, ...]:
    return tuple(
        AlignmentReviewExpectedComparison(
            comparison_key=alignment_key(reference.path, comparison.path),
            reference_source_frame_count=reference.source_frame_count,
            comparison_source_frame_count=comparison.source_frame_count,
        )
        for comparison in comparisons
    )


def _confirmed_offsets(result: AlignmentReviewResult) -> dict[str, int]:
    return {
        decision.comparison_key: (
            decision.reference_source_frame - decision.comparison_source_frame
        )
        for decision in result.decisions
        if isinstance(decision, ConfirmedAlignmentReviewDecision)
    }


def _confirmed_frame_pairs(
    result: AlignmentReviewResult,
) -> tuple[tuple[str, int, int], ...]:
    return tuple(
        (
            decision.comparison_key,
            decision.reference_source_frame,
            decision.comparison_source_frame,
        )
        for decision in result.decisions
        if isinstance(decision, ConfirmedAlignmentReviewDecision)
    )


def _handle_invalid_result(
    exc: AlignmentReviewContractError,
    *,
    config: AlignmentConfig,
    tty_status: _TTYStatus,
) -> None:
    reason = str(exc)
    if config.force_interactive:
        raise AudioAlignmentError(
            f"Interactive alignment did not return a valid VSView review result: {reason}.",
            hint=(
                "Confirm matching frames or keep the current alignment before closing VSView, "
                "or drop --force-interactive-alignment."
            ),
        ) from exc
    if tty_status.stderr:
        print_vsview_review_result(
            accepted=False,
            message=reason,
            no_color=config.no_color,
        )
        log.debug("vsview_review_result_rejected", reason=reason)
    else:
        log.warning("vsview_review_result_rejected", reason=reason)


def maybe_launch_alignment_vsview(
    *,
    reference: AlignmentClipRequest,
    comparisons: list[AlignmentClipRequest],
    audio_review_by_key: dict[str, str],
    current_offsets: Mapping[str, int | None],
    cache_dir: Path,
    config: AlignmentConfig,
    progress: ProgressReporter | None,
    frame_props_by_stem: dict[str, dict[str, str | int | float]] | None = None,
    vs_loader: VSLoader | None = None,
    verbose: bool = False,
) -> AlignmentVSViewOutcome:
    """Launch one native review and apply only a complete, trusted result."""
    raise_if_cancelling()
    if not _launch_requested(config):
        return AlignmentVSViewOutcome(None, "not_requested")

    availability = check_vsview_availability()
    if config.force_interactive:
        _ensure_forced_availability(
            status=availability.status,
            is_available=availability.is_available,
            probe_failure_reason=availability.public_probe_failure_reason(),
        )

    tty_status = _current_tty_status()
    if not availability.is_available:
        _log_optional_unavailable(
            status=availability.status,
            hint=availability.hint,
            error_details=availability.public_probe_failure_details(),
            config=config,
            tty_status=tty_status,
        )

    launch_decision = _resolve_launch_decision(
        config=config,
        is_available=availability.is_available,
        tty_status=tty_status,
    )
    if progress:
        progress.set_description("Align · VSView review")
    if config.force_interactive and launch_decision.no_tty:
        raise AudioAlignmentError(
            "Interactive alignment requested but no interactive terminal (TTY) is available.",
            hint="Run from an interactive terminal, or drop --force-interactive-alignment.",
        )

    reference_path = reference.path
    comparison_paths = [comparison.path for comparison in comparisons]
    source_indexes = (
        {
            path: index
            for path in (reference_path, *comparison_paths)
            if (index := vs_loader.validated_index(path)) is not None
        }
        if isinstance(vs_loader, DefaultVSLoader)
        else None
    )
    source_index_generated_root = (
        vs_loader.source_index_generated_root if isinstance(vs_loader, DefaultVSLoader) else None
    )
    progress_suspended = _suspend_progress_for_interaction(progress)
    review_seconds = 0.0
    try:
        session, wait_seconds = launch_alignment_verification_session(
            request=VSViewSessionRequest(
                reference=reference_path,
                comparisons=comparison_paths,
                audio_review_by_key=audio_review_by_key,
                cache_dir=cache_dir,
                source_indexes=source_indexes,
                source_index_generated_root=source_index_generated_root,
                scan_frame_geometry=(
                    vs_loader.scan_frame_geometry
                    if isinstance(vs_loader, DefaultVSLoader)
                    else False
                ),
                memory_limit_mb=config.memory_limit_mb,
                preview_tonemap=config.preview_tonemap,
                base_frames={clip.path: clip.base_frames for clip in (reference, *comparisons)},
                frame_props_by_stem=frame_props_by_stem,
                presentation_names_by_stem={
                    reference_path.stem: reference.presentation_name or reference_path.stem,
                    **{
                        comparison.path.stem: (comparison.presentation_name or comparison.path.stem)
                        for comparison in comparisons
                    },
                },
                short_names_by_stem={
                    stem: short_name
                    for stem, short_name in (
                        [(reference_path.stem, reference.short_name)]
                        + [
                            (comparison.path.stem, comparison.short_name)
                            for comparison in comparisons
                        ]
                    )
                    if short_name is not None
                },
            ),
            config=VSViewConfig(
                enabled=launch_decision.enabled,
                no_color=config.no_color,
                verbose=verbose,
            ),
        )
        if launch_decision.enabled:
            # The child printed its own waiting block and trailing separator.
            take_run_block_separator()
        review_seconds = max(0.0, wait_seconds)
        if launch_decision.no_tty:
            _log_no_tty(session.script_path, tty_status)
        if not launch_decision.enabled:
            return AlignmentVSViewOutcome(None, "no_result", review_seconds=review_seconds)
        try:
            result = read_alignment_review_result(
                session,
                _expected_comparisons(reference, comparisons),
            )
            confirmed_offsets = _confirmed_offsets(result)
            if (
                aligned_frame_ranges(
                    reference.base_frames,
                    [comparison.base_frames for comparison in comparisons],
                    [
                        confirmed_offsets.get(key, current_offsets.get(key))
                        for key in (decision.comparison_key for decision in result.decisions)
                    ],
                )
                is None
            ):
                raise AlignmentReviewContractError(
                    "no overlapping frames for the returned offsets within the source trims"
                )
        except AlignmentReviewContractError as exc:
            _handle_invalid_result(exc, config=config, tty_status=tty_status)
            return AlignmentVSViewOutcome(None, "rejected_result", review_seconds=review_seconds)

        raise_if_cancelling()
        kept_count = len(result.decisions) - len(confirmed_offsets)
        return AlignmentVSViewOutcome(
            confirmed_offsets,
            "confirmed" if confirmed_offsets else "keep_current",
            _confirmed_frame_pairs(result),
            review_seconds=review_seconds,
            comparisons_kept=kept_count,
        )
    except SubprocessCleanupError as exc:
        raise AudioAlignmentCleanupError(
            "VSView process cleanup failed",
            category="cleanup_failed",
            stage="vsview",
            hint="Close any remaining VSView processes before retrying",
        ) from exc
    except VSViewError as exc:
        if config.force_interactive:
            raise
        _present_optional_launch_failed(
            exc,
            config,
            verbose=verbose,
            tty_status=tty_status,
        )
    finally:
        if progress_suspended and progress is not None:
            error = sys.exception()
            try:
                progress.resume()
            except BaseException as resume_error:
                # Restoring the display must not hide a failed process cleanup.
                if error is None or (
                    not isinstance(error, AudioAlignmentCleanupError)
                    and not isinstance(resume_error, Exception)
                ):
                    raise
    return AlignmentVSViewOutcome(None, "no_result", review_seconds=review_seconds)
