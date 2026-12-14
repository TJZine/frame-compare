"""Failure and cancellation coverage at the metric strategy boundary."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import suppress
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

import pytest

from frame_compare.analysis import metric_strategies
from frame_compare.analysis.errors import MetricsCalculationError
from frame_compare.analysis.metric_identity import stable_metric_algorithm_identity_json
from frame_compare.analysis.metric_strategies import (
    calculate_metric_strategy,
    calculate_quality_planestats_metrics,
)
from frame_compare.analysis.types import MetricActiveRect, MetricFrameRange
from frame_compare.config.schema import AnalysisConfig
from frame_compare.config.schema_enums import AnalysisPerformanceMode
from frame_compare.utils.cancellation import _RunInterrupt, cancellation_checkpoint
from frame_compare.utils.progress_protocol import ProgressPhaseStatus, ProgressReporter
from frame_compare.vs.types import SourceInfo


@pytest.fixture
def planestats_clip(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Provide a graph boundary for injecting property, graph and read failures."""
    clip = MagicMock(num_frames=72, width=16, height=16)
    clip.format = SimpleNamespace(bits_per_sample=10)
    clip.__getitem__.return_value = clip
    monkeypatch.setattr(metric_strategies, "luma_plane", lambda clip: clip)
    monkeypatch.setattr(metric_strategies, "detail_score", lambda _frame, _bits: 128)
    monkeypatch.setitem(
        sys.modules, "vapoursynth", SimpleNamespace(core=SimpleNamespace(std=MagicMock()))
    )
    return clip


def test_invalid_active_rect_raises_metrics_calculation_error() -> None:
    source = cast(SourceInfo, SimpleNamespace(clip=SimpleNamespace(width=4, height=4)))
    with pytest.raises(MetricsCalculationError, match="active_rect is outside"):
        calculate_metric_strategy(
            source,
            AnalysisConfig(),
            reporter=None,
            metric_active_rect=MetricActiveRect(x=3, y=0, width=2, height=4),
        )


def test_quality_planestats_reports_missing_frame_properties(planestats_clip: MagicMock) -> None:
    planestats_clip.std.PlaneStats.return_value.get_frame.return_value = SimpleNamespace(
        props={"PlaneStatsAverage": 0.5}
    )

    with pytest.raises(MetricsCalculationError, match="frame access.*PlaneStatsDiff"):
        calculate_quality_planestats_metrics(planestats_clip)


def test_quality_planestats_wraps_graph_failure_and_completes_progress(
    planestats_clip: MagicMock,
) -> None:
    planestats_clip.std.PlaneStats.side_effect = RuntimeError("invalid graph")
    reporter = MagicMock(spec=ProgressReporter)

    with pytest.raises(MetricsCalculationError, match="graph construction.*invalid graph"):
        calculate_quality_planestats_metrics(planestats_clip, reporter)

    reporter.complete_phase.assert_called_once_with(ProgressPhaseStatus.FAILED)


def test_performance_metric_identity_is_distinct_and_stable() -> None:
    quality = stable_metric_algorithm_identity_json(
        AnalysisConfig(performance_mode=AnalysisPerformanceMode.QUALITY)
    )
    config = AnalysisConfig(performance_mode=AnalysisPerformanceMode.PERFORMANCE)
    performance = stable_metric_algorithm_identity_json(config)

    assert performance == stable_metric_algorithm_identity_json(config)
    assert performance != quality
    parsed_performance = json.loads(performance)
    assert parsed_performance["performance_mode"] == "performance"
    assert "sampled_burst_pairs_with_per_burst_source_lookbehind" in performance
    for metric in ("luminance", "motion"):
        assert parsed_performance[metric]["spatial"] == "active_rect_aware_full_resolution_luma"
    assert parsed_performance["detail"] == json.loads(quality)["detail"]


@pytest.mark.parametrize(
    ("mode", "decoded", "sampled", "lookbehind_luminance"),
    [
        (AnalysisPerformanceMode.QUALITY, [1, 2, 3, 4, 5, 6, 7, 8, 9], None, {2: 0.01}),
        (AnalysisPerformanceMode.PERFORMANCE, [2, 3, 6, 7], (3, 7), {3: 0.02, 7: 0.06}),
    ],
)
def test_detail_maps_to_the_cropped_samples_without_extra_frame_reads(
    planestats_clip: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    mode: AnalysisPerformanceMode,
    decoded: list[int],
    sampled: tuple[int, ...] | None,
    lookbehind_luminance: dict[int, float],
) -> None:
    observed: list[int] = []

    def slice_source(window: slice) -> MagicMock:
        clip = MagicMock(width=16, height=16, num_frames=window.stop - window.start)
        luma = MagicMock(num_frames=clip.num_frames, format=planestats_clip.format)
        clip.std.CropAbs.return_value = luma

        def read(n: int) -> SimpleNamespace:
            frame = SimpleNamespace(
                source_frame=window.start + n,
                props={"PlaneStatsAverage": (window.start + n) / 100, "PlaneStatsDiff": 0.2},
            )
            observed.append(frame.source_frame)
            return frame

        luma.std.PlaneStats.return_value.get_frame.side_effect = read
        return clip

    def scorer(frame: SimpleNamespace, bits: int) -> int:
        assert bits == 10
        return frame.source_frame

    monkeypatch.setattr(metric_strategies, "detail_score", scorer)
    planestats_clip.__getitem__.side_effect = slice_source
    source = cast(SourceInfo, SimpleNamespace(clip=planestats_clip))

    result = calculate_metric_strategy(
        source,
        AnalysisConfig(performance_mode=mode),
        reporter=None,
        metric_active_rect=MetricActiveRect(2, 4, 12, 8),
        metric_frame_range=MetricFrameRange(72, 2, 10),
    )

    assert observed == decoded
    assert result.sampled_source_frames == sampled
    assert result.lookbehind_luminance == lookbehind_luminance
    assert result.detail == list(range(2, 10) if sampled is None else sampled)
    assert result.luminance == [frame / 100 for frame in result.detail]
    assert result.motion == [0.2] * len(result.detail)


def test_candidate_strategy_is_not_a_public_analysis_mode() -> None:
    with pytest.raises(ValueError, match="quality-planestats-candidate"):
        AnalysisConfig(
            performance_mode=cast(AnalysisPerformanceMode, "quality-planestats-candidate")
        )


@pytest.mark.parametrize("strategy", ["quality_direct", "performance_dispatch"])
def test_metric_strategies_reject_empty_clip(strategy: str) -> None:
    clip = MagicMock(num_frames=0, width=16, height=16)
    with pytest.raises(MetricsCalculationError, match="Analysis clip has 0 frames"):
        if strategy == "quality_direct":
            calculate_quality_planestats_metrics(clip)
        else:
            calculate_metric_strategy(
                cast(SourceInfo, SimpleNamespace(clip=clip)),
                AnalysisConfig(performance_mode=AnalysisPerformanceMode.PERFORMANCE),
                reporter=None,
            )


@pytest.mark.parametrize("mode", list(AnalysisPerformanceMode))
def test_metric_loop_stops_before_next_frame_after_task_cancel(
    planestats_clip: MagicMock, mode: AnalysisPerformanceMode
) -> None:
    requested: list[int] = []

    def get_frame(n: int) -> SimpleNamespace:
        requested.append(n)
        if len(requested) == 3:
            task = asyncio.current_task()
            assert task is not None
            task.cancel()
        return SimpleNamespace(props={"PlaneStatsAverage": 0.2, "PlaneStatsDiff": 0.0})

    planestats_clip.std.PlaneStats.return_value.get_frame.side_effect = get_frame
    source = cast(SourceInfo, SimpleNamespace(clip=planestats_clip))
    reporter = MagicMock(spec=ProgressReporter)

    async def analyze() -> None:
        with suppress(_RunInterrupt):
            calculate_metric_strategy(source, AnalysisConfig(performance_mode=mode), reporter)
        assert requested == [0, 1, 2]
        await cancellation_checkpoint()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(analyze())
    reporter.complete_phase.assert_called_once_with(ProgressPhaseStatus.INTERRUPTED)
