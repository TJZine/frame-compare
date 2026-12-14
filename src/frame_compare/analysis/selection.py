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
from frame_compare.config.schema_enums import FrameFilter

PREFERRED_GAP_SECONDS = Fraction(1, 2)
_MIN_FRAME_DETAIL = {
    FrameFilter.BASIC: 1,
    FrameFilter.BALANCED: 18,
    FrameFilter.STRICT: 40,
}
# Keep the luminance quantile as the boundary. Within it, a 50-point
# contrast advantage can compensate for six 8-bit levels of brightness.
_MAX_LUMINANCE_DETAIL_BONUS = 0.12
_MOTION_SPIKE_PENALTY = 0.2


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

    user_frames = sorted({frame for frame in config.user_frames if 0 <= frame < total_frames})
    selected_set = set(user_frames)
    prefer_detail = config.frame_filter in (FrameFilter.BALANCED, FrameFilter.STRICT)
    frames = metrics.source_frames()
    start = metrics.metadata.metric_source_start
    eligible: Sequence[int] = range(len(frames))
    if config.frame_filter != FrameFilter.OFF:
        minimum = _MIN_FRAME_DETAIL[config.frame_filter]
        eligible = [i for i, detail in enumerate(metrics.detail) if detail >= minimum]

    def select_luminance(count: int, quantile: float, *, bright: bool) -> list[int]:
        if not count:
            return []
        # Stable sorts preserve source order on ties. Determine quantile membership
        # by brightness alone, then prefer detail within the eligible pool.
        ranked = sorted(eligible, key=metrics.luminance.__getitem__, reverse=bright)
        boundary = int(len(ranked) * quantile)
        size = max(1, len(ranked) - boundary if bright else boundary)
        pool = [i for i in ranked[:size] if frames[i] - start not in selected_set]
        if prefer_detail:
            direction = -1 if bright else 1
            pool.sort(
                key=lambda i: (
                    direction * metrics.luminance[i]
                    - _MAX_LUMINANCE_DETAIL_BONUS * metrics.detail[i] / 255,
                    i,
                )
            )
        if len(pool) < count:
            pool.extend(ranked[size:])
        candidates = [frames[i] - start for i in pool]
        return _select_stratified(candidates, count, selected_set, total_frames, preferred_gap)

    dark = select_luminance(config.dark_frame_count, config.dark_quantile, bright=False)
    selected_set.update(dark)
    bright = select_luminance(config.bright_frame_count, config.bright_quantile, bright=True)
    selected_set.update(bright)

    motion_frames: list[int] = []
    if config.motion_frame_count and eligible:
        scores = _sustained_motion_scores(metrics, frames) if prefer_detail else metrics.motion
        ranked = sorted(eligible, key=scores.__getitem__, reverse=True)
        motion_frames = _select_stratified(
            [frames[i] - start for i in ranked],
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


def _sustained_motion_scores(
    metrics: FrameMetrics, source_frames: Sequence[int]
) -> list[tuple[float, float]]:
    # Each burst already decodes the predecessor for PlaneStatsDiff. At a
    # boundary, use its mean instead of crossing a gap in the sampled timeline.
    corrected = list(metrics.motion)
    for i, frame in enumerate(source_frames):
        if i and frame - source_frames[i - 1] == 1:
            prior = metrics.luminance[i - 1]
        else:
            prior = metrics.lookbehind_luminance.get(frame)
        if prior is not None:
            brightness_change = abs(metrics.luminance[i] - prior)
            corrected[i] = max(0.0, corrected[i] - brightness_change)

    # Corroboration across adjacent transitions favors sustained activity over
    # isolated scene cuts. A gap in sampled frames supplies no corroboration.
    scores: list[tuple[float, float]] = []
    for i, current in enumerate(corrected):
        previous = (
            corrected[i - 1] if i > 0 and source_frames[i] - source_frames[i - 1] == 1 else 0.0
        )
        following = (
            corrected[i + 1]
            if i + 1 < len(corrected) and source_frames[i + 1] - source_frames[i] == 1
            else 0.0
        )
        corroborated = min(current, max(previous, following))
        # A cut surrounded by steady action should rank below that action.
        # Retain the corrected change as a tie-break for isolated samples and
        # animation with repeated frames between successive changes.
        sustained = max(0.0, corroborated - _MOTION_SPIKE_PENALTY * (current - corroborated))
        scores.append((sustained, current))
    return scores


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
