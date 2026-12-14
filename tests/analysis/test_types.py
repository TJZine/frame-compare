from fractions import Fraction

import pytest

from frame_compare.analysis.types import (
    FrameMetrics,
    MetricsMetadata,
)


def test_performance_metrics_require_a_sorted_explicit_source_map() -> None:
    metadata = MetricsMetadata(
        frame_count=2,
        fps=Fraction(24),
        config_fingerprint="fp",
        clips=[],
        source_frame_count=20,
        metric_source_start=5,
        metric_source_end_exclusive=15,
        performance_mode="performance",
    )

    with pytest.raises(ValueError, match="require an explicit"):
        FrameMetrics(luminance=[0.1, 0.2], motion=[0.0, 0.1], detail=[1, 2], metadata=metadata)
    with pytest.raises(ValueError, match="sorted and unique"):
        FrameMetrics(
            luminance=[0.1, 0.2],
            motion=[0.0, 0.1],
            detail=[1, 2],
            metadata=metadata,
            sampled_source_frames=(10, 9),
        )
