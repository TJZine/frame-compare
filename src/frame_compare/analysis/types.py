from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


CacheLoadReason = Literal["not_found", "corrupted", "mismatched_inputs"]
ActiveRectSource = Literal[
    "explicit",
    "dimension-derived",
    "aspect-ratio-derived",
    "content-derived",
    "full-frame",
]
ActiveRectDetectionMode = Literal["provided", "dimension", "aspect_ratio", "auto"]
ActiveRectAlgorithmId = Literal["active_rect_resolution_v3"]
type SelectionCategory = Literal["user", "quantile_dark", "quantile_bright", "motion", "random"]


@dataclass(frozen=True, slots=True)
class ClipIdentity:
    """Unique identity of a video clip for caching purposes.

    Fields:
        path: Original input path
        size: File size in bytes
        mtime: Modification time
    """

    path: str
    size: int
    mtime: float


@dataclass(frozen=True, slots=True)
class MetricActiveRect:
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class MetricFrameRange:
    source_frame_count: int
    start: int
    end_exclusive: int

    def __post_init__(self) -> None:
        if self.source_frame_count < 0:
            raise ValueError("Metric source frame count must be non-negative")
        if self.start < 0 or self.end_exclusive < self.start:
            raise ValueError("Metric frame range boundaries are invalid")
        if self.end_exclusive > self.source_frame_count:
            raise ValueError("Metric frame range exceeds the source frame count")

    @property
    def frame_count(self) -> int:
        return self.end_exclusive - self.start


@dataclass(frozen=True, slots=True)
class MetricCacheRequest:
    analysis_source_path: Path | None
    metric_frame_range: MetricFrameRange | None = None
    effective_fps: Fraction | None = None
    metric_active_rect: MetricActiveRect | None = None
    active_rect_source: ActiveRectSource = "full-frame"
    active_rect_detection_mode: ActiveRectDetectionMode = "aspect_ratio"
    active_rect_algorithm_id: ActiveRectAlgorithmId = "active_rect_resolution_v3"


@dataclass(frozen=True, slots=True)
class MetricsMetadata:
    """Metadata about the analysis run stored with cache.

    Fields:
        frame_count: Number of stored metric samples
        fps: Effective framerate (configured override when present, otherwise source FPS)
        config_fingerprint: Hash of analysis configuration
        clips: List of clip identities involved (usually just one)
        source_frame_count: Original analysis source frame count
        metric_source_start: Inclusive eligible source-frame boundary
        metric_source_end_exclusive: Exclusive eligible source-frame boundary
        analysis_source_path: Path to the source used for analysis, if any
        performance_mode: Analysis performance mode that produced the arrays
        algorithm_id: Stable ID for the metric algorithm identity
        metric_backend: Metric backend family that produced the arrays
        algorithm_identity_json: Stable JSON identity payload for cache/debugging
        metric_active_rect: Active rectangle used for metric arrays; None means full frame
        active_rect_source: Provenance for the metric active rectangle
        active_rect_detection_mode: Active-rect detection mode used by preparation
        active_rect_algorithm_id: Resolver algorithm ID used by preparation
    """

    frame_count: int
    fps: Fraction
    config_fingerprint: str
    clips: Sequence[ClipIdentity]
    source_frame_count: int = -1
    metric_source_start: int = 0
    metric_source_end_exclusive: int = -1
    analysis_source_path: str = ""
    performance_mode: str = "quality"
    algorithm_id: str = ""
    metric_backend: str = ""
    algorithm_identity_json: str = "{}"
    metric_active_rect: MetricActiveRect | None = None
    active_rect_source: ActiveRectSource = "full-frame"
    active_rect_detection_mode: ActiveRectDetectionMode = "aspect_ratio"
    active_rect_algorithm_id: ActiveRectAlgorithmId = "active_rect_resolution_v3"

    def __post_init__(self) -> None:
        if self.source_frame_count == -1:
            object.__setattr__(self, "source_frame_count", self.frame_count)
        if self.metric_source_end_exclusive == -1:
            object.__setattr__(self, "metric_source_end_exclusive", self.frame_count)
        if self.frame_count < 0 or self.source_frame_count < 0:
            raise ValueError("Metric frame counts must be non-negative")
        if (
            self.metric_source_start < 0
            or self.metric_source_end_exclusive < self.metric_source_start
            or self.metric_source_end_exclusive > self.source_frame_count
        ):
            raise ValueError("Metric metadata frame range is inconsistent")


@dataclass(frozen=True, slots=True)
class FrameMetrics:
    """Calculated dense or explicitly mapped sparse frame metrics.

    Fields:
        luminance: Luminance values (0.0-1.0) for stored samples
        motion: Plane-difference values (0.0-1.0) for stored samples
        detail: Visual detail scores (0-255) for stored samples
        metadata: Source metadata
        sampled_source_frames: Absolute source frame for each sparse sample;
            ``None`` means the arrays densely cover the entire eligible range
        lookbehind_luminance: Luminance of the preceding source frame at each
            nonzero window or burst start, keyed by the absolute start frame
    """

    luminance: Sequence[float]
    motion: Sequence[float]
    detail: Sequence[int]
    metadata: MetricsMetadata
    sampled_source_frames: Sequence[int] | None = None
    lookbehind_luminance: Mapping[int, float] = field(default_factory=dict[int, float])

    def __post_init__(self) -> None:
        if (
            len(self.luminance) != self.metadata.frame_count
            or len(self.motion) != self.metadata.frame_count
            or len(self.detail) != self.metadata.frame_count
        ):
            raise ValueError("Metric arrays must match the stored metric frame count")
        if self.metadata.performance_mode not in {"quality", "performance"}:
            raise ValueError("Metric performance mode must be quality or performance")
        if self.sampled_source_frames is None:
            if self.metadata.performance_mode == "performance":
                raise ValueError("Performance metrics require an explicit source-frame map")
            if (
                self.metadata.metric_source_end_exclusive - self.metadata.metric_source_start
                != self.metadata.frame_count
            ):
                raise ValueError("Dense metrics must cover every frame in their metric range")
            return
        if self.metadata.performance_mode != "performance":
            raise ValueError("Only performance metrics may store a sparse source-frame map")
        sampled = tuple(self.sampled_source_frames)
        if len(sampled) != self.metadata.frame_count:
            raise ValueError("Sparse source-frame map must match the metric arrays")
        if tuple(sorted(set(sampled))) != sampled:
            raise ValueError("Sparse source-frame map must be sorted and unique")
        if any(
            frame < self.metadata.metric_source_start
            or frame >= self.metadata.metric_source_end_exclusive
            for frame in sampled
        ):
            raise ValueError("Sparse source-frame map must stay within the metric range")

    @property
    def eligible_frame_count(self) -> int:
        return self.metadata.metric_source_end_exclusive - self.metadata.metric_source_start

    def source_frames(self) -> range | Sequence[int]:
        if self.sampled_source_frames is not None:
            return self.sampled_source_frames
        return range(
            self.metadata.metric_source_start,
            self.metadata.metric_source_end_exclusive,
        )


@dataclass(frozen=True, slots=True)
class MetricsAcquisition:
    metrics: FrameMetrics
    disposition: Literal["hit", "computed"]


@dataclass(frozen=True, slots=True)
class SelectionBreakdown:
    """Disjoint category buckets in one frame coordinate system."""

    user: tuple[int, ...] = ()
    quantile_dark: tuple[int, ...] = ()
    quantile_bright: tuple[int, ...] = ()
    motion: tuple[int, ...] = ()
    random: tuple[int, ...] = ()

    def categories(self) -> tuple[tuple[SelectionCategory, tuple[int, ...]], ...]:
        return (
            ("user", self.user),
            ("quantile_dark", self.quantile_dark),
            ("quantile_bright", self.quantile_bright),
            ("motion", self.motion),
            ("random", self.random),
        )

    def __len__(self) -> int:
        return sum(len(frames) for _, frames in self.categories())

    @property
    def frames(self) -> tuple[int, ...]:
        return tuple(sorted(frame for _, frames in self.categories() for frame in frames))

    def offset(self, frames: int) -> SelectionBreakdown:
        return SelectionBreakdown(
            user=tuple(frame + frames for frame in self.user),
            quantile_dark=tuple(frame + frames for frame in self.quantile_dark),
            quantile_bright=tuple(frame + frames for frame in self.quantile_bright),
            motion=tuple(frame + frames for frame in self.motion),
            random=tuple(frame + frames for frame in self.random),
        )

    def within(self, source_range: range) -> SelectionBreakdown:
        return SelectionBreakdown(
            user=tuple(frame for frame in self.user if frame in source_range),
            quantile_dark=tuple(frame for frame in self.quantile_dark if frame in source_range),
            quantile_bright=tuple(frame for frame in self.quantile_bright if frame in source_range),
            motion=tuple(frame for frame in self.motion if frame in source_range),
            random=tuple(frame for frame in self.random if frame in source_range),
        )


@dataclass(frozen=True, slots=True)
class CacheLoadResult:
    success: bool
    metrics: FrameMetrics | None = None
    reason: CacheLoadReason | None = None
