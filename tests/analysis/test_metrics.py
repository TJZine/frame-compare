"""Tests for metrics orchestration and cache integration."""

from __future__ import annotations

import json
from fractions import Fraction
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from frame_compare.analysis.cache_io import load_cached_metrics_for_request
from frame_compare.analysis.errors import MetricsCalculationError
from frame_compare.analysis.metric_identity import (
    metric_algorithm_id,
    metric_backend,
    stable_metric_algorithm_identity_json,
)
from frame_compare.analysis.metric_strategies import MetricComputationResult
from frame_compare.analysis.metrics import calculate_metrics, slice_frame_metrics
from frame_compare.analysis.timing import AnalysisTimingRecorder
from frame_compare.analysis.types import (
    FrameMetrics,
    MetricActiveRect,
    MetricCacheRequest,
    MetricsMetadata,
)
from frame_compare.config.schema import AnalysisConfig
from frame_compare.vs.errors import PluginNotFoundError, SourceLoadError
from frame_compare.vs.loader import VSLoader
from tests.analysis._cache_io_test_helpers import cache_file


def test_slice_sparse_metrics_filters_map_by_source_overlap() -> None:
    metrics = FrameMetrics(
        luminance=[0.1, 0.2, 0.3, 0.4],
        motion=[0.1, 0.2, 0.3, 0.4],
        detail=[0, 17, 255, 1],
        metadata=MetricsMetadata(
            frame_count=4,
            fps=Fraction(24),
            config_fingerprint="fp",
            clips=[],
            source_frame_count=200,
            metric_source_start=100,
            metric_source_end_exclusive=140,
            performance_mode="performance",
        ),
        sampled_source_frames=(109, 110, 125, 138),
        lookbehind_luminance={109: 0.05, 125: 0.7, 138: 0.9},
    )

    sliced = slice_frame_metrics(metrics, start_index=10, frame_count=18)

    assert sliced.metadata.metric_source_start == 110
    assert sliced.metadata.metric_source_end_exclusive == 128
    assert sliced.metadata.frame_count == 2
    assert sliced.sampled_source_frames == (110, 125)
    assert sliced.luminance == [0.2, 0.3]
    assert sliced.detail == [17, 255]
    assert sliced.lookbehind_luminance == {110: 0.1, 125: 0.7}


def test_slice_dense_metrics_keeps_detail_in_source_order() -> None:
    metrics = FrameMetrics(
        luminance=[0.1, 0.2, 0.3, 0.4],
        motion=[0.1, 0.2, 0.3, 0.4],
        detail=[0, 17, 255, 1],
        metadata=MetricsMetadata(
            frame_count=4,
            fps=Fraction(24),
            config_fingerprint="fp",
            clips=[],
            source_frame_count=200,
            metric_source_start=100,
            metric_source_end_exclusive=104,
        ),
        lookbehind_luminance={100: 0.75},
    )

    sliced = slice_frame_metrics(metrics, start_index=1, frame_count=2)

    assert list(sliced.source_frames()) == [101, 102]
    assert sliced.detail == [17, 255]
    assert sliced.lookbehind_luminance == {101: 0.1}
    assert slice_frame_metrics(metrics, start_index=0, frame_count=2).lookbehind_luminance == {
        100: 0.75
    }


@pytest.fixture
def metric_loader(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Supply synthetic metrics while keeping cache key, read and write paths real."""
    loader = MagicMock(spec=VSLoader)
    loader.load.return_value = SimpleNamespace(
        clip=SimpleNamespace(num_frames=2), fps=Fraction(30000, 1001)
    )
    config = AnalysisConfig()
    strategy = MagicMock(
        return_value=MetricComputationResult(
            luminance=[0.1, 0.3],
            motion=[0.0, 0.2],
            detail=[0, 255],
            performance_mode=config.performance_mode.value,
            algorithm_id=metric_algorithm_id(config),
            metric_backend=metric_backend(config),
            algorithm_identity_json=stable_metric_algorithm_identity_json(config),
        )
    )
    monkeypatch.setattr("frame_compare.analysis.metrics.calculate_metric_strategy", strategy)
    return loader


@pytest.mark.parametrize(
    ("container", "field", "invalid_value", "reason"),
    [
        pytest.param("luminance", 1, 10**400, "corrupted", id="oversized-luminance"),
        pytest.param("luminance", 1, 1.1, "corrupted", id="luminance-above-one"),
        pytest.param("motion", 1, -0.1, "corrupted", id="motion-below-zero"),
        pytest.param("detail", 1, 256, "corrupted", id="detail-above-255"),
        pytest.param(
            "metadata",
            "active_rect_source",
            "content-derived",
            "mismatched_inputs",
            id="wrong-active-rect-provenance",
        ),
    ],
)
def test_calculate_metrics_rejects_and_repairs_one_bad_cache_field(
    metric_loader: MagicMock,
    tmp_path: Path,
    container: str,
    field: str | int,
    invalid_value: str | int | float,
    reason: str,
) -> None:
    source_path = tmp_path / "reference.mkv"
    source_path.touch()
    cache_dir = tmp_path / "cache"
    config = AnalysisConfig()
    request = MetricCacheRequest(
        analysis_source_path=source_path,
        metric_active_rect=MetricActiveRect(x=10, y=20, width=300, height=200),
        active_rect_source="explicit",
        active_rect_detection_mode="provided",
    )
    receipts: list[None] = []
    acquire = partial(
        calculate_metrics,
        request,
        video_paths=[source_path],
        config=config,
        cache_dir=cache_dir,
        vs_loader=metric_loader,
        on_cache_written=lambda: receipts.append(None),
    )

    cold_timing = AnalysisTimingRecorder()
    fresh = acquire(timing_recorder=cold_timing)
    assert fresh.disposition == "computed"
    assert cold_timing.cache_state == "miss"
    assert cold_timing.cache_write_state == "written"
    assert set(cold_timing.as_dict()) >= {"cache_lookup", "source_load", "cache_write"}
    assert fresh.metrics.metadata.metric_active_rect == request.metric_active_rect
    assert fresh.metrics.metadata.active_rect_source == request.active_rect_source
    assert fresh.metrics.metadata.active_rect_detection_mode == request.active_rect_detection_mode
    assert fresh.metrics.metadata.active_rect_algorithm_id == request.active_rect_algorithm_id
    assert receipts == [None]

    warm_timing = AnalysisTimingRecorder()
    warm = acquire(timing_recorder=warm_timing)
    assert warm.disposition == "hit"
    assert warm.metrics == fresh.metrics
    assert warm_timing.cache_state == "hit"
    assert warm_timing.cache_write_state == "not_attempted"
    assert set(warm_timing.as_dict()) == {"cache_lookup"}
    metric_loader.load.assert_called_once_with(source_path)
    assert receipts == [None]

    fingerprint = fresh.metrics.metadata.config_fingerprint
    path = cache_file(cache_dir, fingerprint, source_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload[container][field] = invalid_value
    path.write_text(json.dumps(payload), encoding="utf-8")

    invalid = load_cached_metrics_for_request(cache_dir, fingerprint, request, config=config)
    assert not invalid.success
    assert invalid.reason == reason

    repaired = acquire()
    assert repaired.disposition == "computed"
    assert repaired.metrics == fresh.metrics
    warm = acquire()
    assert warm.disposition == "hit"
    assert warm.metrics == fresh.metrics
    assert metric_loader.load.call_count == 2
    assert receipts == [None, None]


@pytest.mark.parametrize("explicit_source", [False, True], ids=["reference", "alternate"])
def test_calculate_metrics_records_analysis_source_and_effective_fps(
    metric_loader: MagicMock, tmp_path: Path, explicit_source: bool
) -> None:
    reference = tmp_path / "ref.mkv"
    alternate = tmp_path / "analysis.mkv"
    reference.touch()
    alternate.touch()

    result = calculate_metrics(
        MetricCacheRequest(
            effective_fps=Fraction(24000, 1001),
            analysis_source_path=alternate if explicit_source else None,
        ),
        video_paths=[reference, alternate],
        config=AnalysisConfig(),
        cache_dir=tmp_path / "cache",
        vs_loader=metric_loader,
    )

    expected_path = alternate if explicit_source else reference
    metric_loader.load.assert_called_once_with(expected_path)
    assert result.metrics.metadata.analysis_source_path == str(expected_path)
    assert result.metrics.metadata.fps == Fraction(24000, 1001)


def test_calculate_metrics_cache_save_is_best_effort(
    metric_loader: MagicMock, tmp_path: Path
) -> None:
    source_path = tmp_path / "reference.mkv"
    source_path.touch()
    cache_dir = tmp_path / "cache"
    cache_dir.write_text("ordinary file blocks cache directory creation", encoding="utf-8")
    recorder = AnalysisTimingRecorder()
    on_cache_written = MagicMock()

    result = calculate_metrics(
        MetricCacheRequest(analysis_source_path=None),
        video_paths=[source_path],
        config=AnalysisConfig(),
        cache_dir=cache_dir,
        vs_loader=metric_loader,
        timing_recorder=recorder,
        on_cache_written=on_cache_written,
    )

    assert result.disposition == "computed"
    assert result.metrics.luminance == [0.1, 0.3]
    assert result.metrics.motion == [0.0, 0.2]
    assert result.metrics.detail == [0, 255]
    assert recorder.cache_write_state == "failed"
    assert "cache_write" in recorder.as_dict()
    on_cache_written.assert_not_called()


def test_calculate_metrics_empty_video_paths_raises_fc4002(tmp_path: Path) -> None:
    with pytest.raises(MetricsCalculationError, match="No input video paths provided"):
        calculate_metrics(
            MetricCacheRequest(analysis_source_path=None),
            video_paths=[],
            config=AnalysisConfig(),
            cache_dir=tmp_path,
        )


def test_calculate_metrics_zero_frame_analysis_source_error_is_not_reference_worded(
    tmp_path: Path,
) -> None:
    reference = tmp_path / "ref.mkv"
    alternate = tmp_path / "analysis.mkv"
    reference.touch()
    alternate.touch()
    loader = MagicMock(spec=VSLoader)
    loader.load.return_value = SimpleNamespace(clip=SimpleNamespace(num_frames=0))

    with pytest.raises(MetricsCalculationError, match="Analysis clip has 0 frames"):
        calculate_metrics(
            MetricCacheRequest(analysis_source_path=alternate),
            video_paths=[reference, alternate],
            config=AnalysisConfig(),
            cache_dir=tmp_path / "cache",
            vs_loader=loader,
        )


@pytest.mark.parametrize(
    ("error", "code"),
    [
        pytest.param(PluginNotFoundError("lsmas"), "FC-2003", id="plugin"),
        pytest.param(SourceLoadError(Path("ref.mkv"), "Corrupt"), "FC-4015", id="source"),
    ],
)
def test_calculate_metrics_propagates_source_errors(
    tmp_path: Path, error: PluginNotFoundError | SourceLoadError, code: str
) -> None:
    source_path = tmp_path / "ref.mkv"
    source_path.touch()
    loader = MagicMock(spec=VSLoader)
    loader.load.side_effect = error

    with pytest.raises(type(error)) as caught:
        calculate_metrics(
            MetricCacheRequest(analysis_source_path=None),
            video_paths=[source_path],
            config=AnalysisConfig(),
            cache_dir=tmp_path / "cache",
            vs_loader=loader,
        )
    assert caught.value is error
    assert caught.value.code == code
