"""Frame selection algorithms."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from fractions import Fraction
from math import ceil

from frame_compare.analysis.errors import SelectionError, SelectionFailureKind
from frame_compare.analysis.types import (
    FrameMetrics,
    SelectionBreakdown,
)
from frame_compare.config.schema import AnalysisConfig

PREFERRED_GAP_SECONDS = Fraction(1, 2)


def preferred_frame_gap(fps: Fraction) -> int:
    """Return the preferred frame separation for an effective selection FPS.

    The half-second target is rounded up exactly to a whole frame and clamped
    to one frame so automatic selections always remain unique.
    """
    return max(1, ceil(fps * PREFERRED_GAP_SECONDS))


def select_random_frames(
    total_frames: int,
    count: int,
    seed: int,
    exclude: set[int] | None = None,
    *,
    selection_fps: Fraction,
) -> list[int]:
    """Select deterministic random frames using the reference-domain FPS."""
    return _select_random(
        total_frames,
        count,
        seed,
        exclude or set(),
        preferred_frame_gap(selection_fps),
    )


def select_frames(
    metrics: FrameMetrics,
    config: AnalysisConfig,
    *,
    selection_fps: Fraction | None = None,
) -> SelectionBreakdown:
    """Select frames from explicit and automatic requests.

    ``selection_fps`` identifies the frame domain that will be rendered. When
    omitted, the metric metadata FPS is used for direct analysis-domain calls.
    """

    total_frames = metrics.eligible_frame_count
    if total_frames == 0:
        raise SelectionError(
            reason="empty_metrics",
            requested=config.requested_frame_count,
            found=0,
            kind=SelectionFailureKind.EMPTY_METRICS,
        )

    seed = config.random_seed
    effective_selection_fps = metrics.metadata.fps if selection_fps is None else selection_fps
    preferred_gap = preferred_frame_gap(effective_selection_fps)

    selected_set: set[int] = set()
    user_frames = sorted({frame for frame in config.user_frames if 0 <= frame < total_frames})
    selected_set.update(user_frames)

    metric_source_frames = [
        source_frame - metrics.metadata.metric_source_start
        for source_frame in metrics.source_frames()
    ]
    luminance_by_frame = (
        list(zip(metric_source_frames, metrics.luminance, strict=True))
        if config.dark_frame_count or config.bright_frame_count
        else []
    )
    motion_by_frame = (
        list(zip(metric_source_frames, metrics.motion, strict=True))
        if config.motion_frame_count
        else []
    )

    dark = _select_dark_frames(
        luminance_by_frame,
        config.dark_frame_count,
        selected_set,
        total_frames=total_frames,
        preferred_gap=preferred_gap,
        dark_quantile=config.dark_quantile,
    )
    selected_set.update(dark)

    bright = _select_bright_frames(
        luminance_by_frame,
        config.bright_frame_count,
        selected_set,
        total_frames=total_frames,
        preferred_gap=preferred_gap,
        bright_quantile=config.bright_quantile,
    )
    selected_set.update(bright)

    motion_frames = _select_by_motion(
        motion_by_frame,
        config.motion_frame_count,
        selected_set,
        total_frames,
        preferred_gap,
    )
    selected_set.update(motion_frames)

    random_frames = select_random_frames(
        total_frames,
        config.random_frame_count,
        seed,
        selected_set,
        selection_fps=effective_selection_fps,
    )
    selected_set.update(random_frames)

    requested_count = config.generated_frame_count + len(user_frames)
    if len(selected_set) < requested_count:
        raise SelectionError(
            reason="insufficient_candidates",
            requested=requested_count,
            found=len(selected_set),
            kind=SelectionFailureKind.INSUFFICIENT_METRIC_CANDIDATES,
        )

    return SelectionBreakdown(
        user=tuple(user_frames),
        quantile_dark=tuple(dark),
        quantile_bright=tuple(bright),
        motion=tuple(motion_frames),
        random=tuple(random_frames),
    )


def _select_dark_frames(
    luminance: Sequence[tuple[int, float]],
    count: int,
    exclude: set[int],
    *,
    total_frames: int,
    preferred_gap: int,
    dark_quantile: float,
) -> list[int]:
    if count <= 0:
        return []
    indexed = sorted(luminance, key=lambda item: (item[1], item[0]))
    n = len(indexed)
    if n == 0:
        return []
    dark_cut = max(1, int(n * dark_quantile))
    dark_pool = [idx for idx, _ in indexed[:dark_cut] if idx not in exclude]
    if len(dark_pool) < count:
        dark_pool = [idx for idx, _ in indexed if idx not in exclude]
    return _select_stratified(dark_pool, count, exclude, total_frames, preferred_gap)


def _select_bright_frames(
    luminance: Sequence[tuple[int, float]],
    count: int,
    exclude: set[int],
    *,
    total_frames: int,
    preferred_gap: int,
    bright_quantile: float,
) -> list[int]:
    if count <= 0:
        return []
    indexed = sorted(luminance, key=lambda item: (-item[1], item[0]))
    n = len(indexed)
    if n == 0:
        return []
    bright_count = max(1, n - int(n * bright_quantile))
    bright_pool = [idx for idx, _ in indexed[:bright_count] if idx not in exclude]
    if len(bright_pool) < count:
        bright_pool = [idx for idx, _ in indexed if idx not in exclude]
    return _select_stratified(bright_pool, count, exclude, total_frames, preferred_gap)


def _select_stratified(
    ranked_candidates: Sequence[int],
    count: int,
    exclude: set[int],
    total_frames: int,
    preferred_gap: int,
) -> list[int]:
    """Select ranked candidates across strata with progressive gap relaxation."""
    if count <= 0:
        return []

    selected: list[int] = []

    def distance_to_occupied(frame: int) -> int:
        return min(abs(frame - other) for other in (*exclude, *selected))

    def available(frame: int, *, required_gap: int) -> bool:
        if frame in exclude or frame in selected:
            return False
        if not exclude and not selected:
            return True
        return distance_to_occupied(frame) >= required_gap

    strata: list[list[int]] = [[] for _ in range(count)]
    for frame in ranked_candidates:
        stratum = min(frame * count // total_frames, count - 1)
        strata[stratum].append(frame)

    for candidates in strata:
        candidate = next(
            (frame for frame in candidates if available(frame, required_gap=preferred_gap)),
            None,
        )
        if candidate is not None:
            selected.append(candidate)

    # A candidate can become eligible only when the gap reaches its nearest
    # occupied-frame distance; skip the unchanged integer gaps between those
    # thresholds while retaining the original descending-pass order.
    required_gap = preferred_gap
    while required_gap > 0:
        for frame in ranked_candidates:
            if len(selected) >= count:
                return sorted(selected)
            if available(frame, required_gap=required_gap):
                selected.append(frame)

        if len(selected) >= count:
            return sorted(selected)
        required_gap = max(
            (
                min(required_gap - 1, distance_to_occupied(frame))
                for frame in ranked_candidates
                if frame not in exclude and frame not in selected
            ),
            default=0,
        )

    return sorted(selected)


def _select_by_motion(
    motion: Sequence[tuple[int, float]],
    count: int,
    exclude: set[int],
    total_frames: int,
    preferred_gap: int,
) -> list[int]:
    """Select temporally stratified frames ranked by descending motion."""
    candidates = [idx for idx, _ in sorted(motion, key=lambda item: (-item[1], item[0]))]
    return _select_stratified(candidates, count, exclude, total_frames, preferred_gap)


def _select_random(
    total_frames: int, count: int, seed: int, exclude: set[int], preferred_gap: int
) -> list[int]:
    """Select temporally stratified frames via a stable seeded ordering."""
    if count <= 0:
        return []
    candidates = sorted(range(total_frames), key=lambda idx: _stable_seeded_order(seed, idx))
    return _select_stratified(candidates, count, exclude, total_frames, preferred_gap)


def _stable_seeded_order(seed: int, frame_index: int) -> bytes:
    """Return a stable seed-derived ordering key for a frame index."""
    payload = f"{seed}:{frame_index}".encode("ascii")
    return hashlib.blake2b(payload, digest_size=16).digest()
