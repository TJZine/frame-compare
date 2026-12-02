"""Tests for metrics orchestration and cache integration."""

from __future__ import annotations

import json
from dataclasses import replace
from fractions import Fraction
from functools import partial
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest
from vapoursynth import VideoFormat, VideoNode

from frame_compare.analysis.cache_io import (
    CACHE_VERSION,
    load_cached_metrics_for_request,
)
from frame_compare.analysis.errors import MetricsCalculationError
from frame_compare.analysis.metric_identity import (
    metric_algorithm_id,
    stable_metric_algorithm_identity_json,
)
from frame_compare.analysis.metric_strategies import MetricComputationResult
from frame_compare.analysis.metrics import calculate_metrics, slice_frame_metrics
from frame_compare.analysis.timing import AnalysisTimingRecorder
from frame_compare.analysis.types import (
    FrameMetrics,
    MetricActiveRect,
    MetricCacheRequest,
    MetricFrameRange,
    MetricsMetadata,
)
from frame_compare.config.schema import AnalysisConfig
from frame_compare.vs.errors import PluginNotFoundError, SourceLoadError
from frame_compare.vs.types import SourceInfo
from tests.analysis._cache_io_test_helpers import cache_file, valid_cache_metadata_payload


class _SliceClip:
    def __init__(self, frames: list[int]) -> None:
        self.frames = frames
        self.num_frames = len(frames)

    def __getitem__(self, frame_slice: slice) -> _SliceClip:
        return _SliceClip(self.frames[frame_slice])


def test_slice_sparse_metrics_filters_map_by_source_overlap() -> None:
    metrics = FrameMetrics(
        luminance=[0.1, 0.2, 0.3, 0.4],
        motion=[0.1, 0.2, 0.3, 0.4],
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
        sampled_source_frames=(101, 110, 125, 138),
    )

    sliced = slice_frame_metrics(metrics, start_index=8, frame_count=20)

    assert sliced.metadata.metric_source_start == 108
    assert sliced.metadata.metric_source_end_exclusive == 128
    assert sliced.metadata.frame_count == 2
    assert sliced.sampled_source_frames == (110, 125)
    assert sliced.luminance == [0.2, 0.3]


@patch("frame_compare.analysis.metrics.load_cached_metrics_for_request")
@patch("frame_compare.analysis.metrics.compute_cache_key")
def test_calculate_metrics_uses_cache_on_hit(mock_key, mock_load, tmp_path):
    mock_key.return_value = "fp"
    video_paths = [tmp_path / "v1.mkv"]
    video_paths[0].write_bytes(b"")
    config = AnalysisConfig()
    metrics = FrameMetrics(
        luminance=[0.5],
        motion=[0.0],
        metadata=MetricsMetadata(
            frame_count=1,
            fps=Fraction(24, 1),
            config_fingerprint="fp",
            clips=[],
            analysis_source_path=str(video_paths[0]),
        ),
    )
    mock_load.return_value = MagicMock(success=True, metrics=metrics)

    result = calculate_metrics(
        MetricCacheRequest(analysis_source_path=None),
        video_paths=video_paths,
        config=config,
        cache_dir=tmp_path,
    )
    assert result.disposition == "hit"
    assert result.metrics == metrics
    mock_load.assert_called_once()


@patch("frame_compare.analysis.metrics.load_cached_metrics_for_request")
@patch("frame_compare.analysis.metrics.compute_cache_key")
def test_calculate_metrics_records_proven_cache_hit(mock_key, mock_load, tmp_path: Path) -> None:
    mock_key.return_value = "fp"
    video_path = tmp_path / "v1.mkv"
    video_path.write_bytes(b"")
    metrics = FrameMetrics(
        luminance=[0.5],
        motion=[0.0],
        metadata=MetricsMetadata(
            frame_count=1,
            fps=Fraction(24, 1),
            config_fingerprint="fp",
            clips=[],
            analysis_source_path=str(video_path),
        ),
    )
    mock_load.return_value = MagicMock(success=True, metrics=metrics)
    recorder = AnalysisTimingRecorder()

    result = calculate_metrics(
        MetricCacheRequest(analysis_source_path=None),
        timing_recorder=recorder,
        video_paths=[video_path],
        config=AnalysisConfig(),
        cache_dir=tmp_path,
    )

    assert result.disposition == "hit"
    assert result.metrics == metrics
    assert recorder.cache_state == "hit"
    assert recorder.as_dict()["cache_lookup"] >= 0.0


@patch("frame_compare.analysis.metrics.save_metrics_cache")
@patch("frame_compare.analysis.metrics.calculate_metric_strategy")
@patch("frame_compare.analysis.metrics.DefaultVSLoader")
@patch("frame_compare.analysis.metrics.load_cached_metrics_for_request")
@patch("frame_compare.analysis.metrics.compute_cache_key")
def test_calculate_metrics_recomputes_cache_with_mismatched_active_rect_provenance(
    mock_key,
    mock_load,
    mock_loader_cls,
    mock_strategy,
    mock_save,
    tmp_path: Path,
) -> None:
    mock_key.return_value = "fp"
    video_path = tmp_path / "v1.mkv"
    video_path.write_bytes(b"")
    rect = MetricActiveRect(x=10, y=20, width=300, height=200)
    mock_load.return_value = MagicMock(
        success=False,
        metrics=None,
        reason="mismatched_inputs",
    )
    mock_source = mock_loader_cls.return_value.load.return_value
    mock_source.clip.num_frames = 1
    mock_source.fps = Fraction(24, 1)
    mock_strategy.return_value = _quality_strategy_result(frame_count=1)
    config = AnalysisConfig()

    result = calculate_metrics(
        MetricCacheRequest(
            metric_active_rect=rect,
            active_rect_source="explicit",
            active_rect_detection_mode="provided",
            analysis_source_path=None,
        ),
        video_paths=[video_path],
        config=config,
        cache_dir=tmp_path,
    )

    mock_strategy.assert_called_once_with(
        mock_source,
        config,
        None,
        rect,
        metric_frame_range=MetricFrameRange(1, 0, 1),
        timing_recorder=None,
    )
    assert mock_load.call_args.args[2] == MetricCacheRequest(
        analysis_source_path=video_path,
        effective_fps=None,
        metric_active_rect=rect,
        active_rect_source="explicit",
        active_rect_detection_mode="provided",
        active_rect_algorithm_id="active_rect_resolution_v3",
    )
    mock_save.assert_called_once()
    assert result.metrics.metadata.metric_active_rect == rect
    assert result.metrics.metadata.active_rect_source == "explicit"
    assert result.metrics.metadata.active_rect_detection_mode == "provided"
    assert result.metrics.metadata.active_rect_algorithm_id == "active_rect_resolution_v3"


def test_calculate_metrics_empty_video_paths_raises_fc4002(tmp_path: Path) -> None:
    from frame_compare.analysis.errors import MetricsCalculationError
    from frame_compare.config.schema import AnalysisConfig

    with pytest.raises(MetricsCalculationError, match="No input video paths provided"):
        calculate_metrics(
            MetricCacheRequest(analysis_source_path=None),
            video_paths=[],
            config=AnalysisConfig(),
            cache_dir=tmp_path,
        )


@patch("frame_compare.analysis.metrics.save_metrics_cache")
@patch("frame_compare.analysis.metrics.calculate_metric_strategy")
@patch("frame_compare.analysis.metrics.DefaultVSLoader")
@patch("frame_compare.analysis.metrics.load_cached_metrics_for_request")
@patch("frame_compare.analysis.metrics.compute_cache_key")
def test_calculate_metrics_computes_on_cache_miss(
    mock_key, mock_load, mock_loader_cls, mock_strategy, mock_save, tmp_path
):
    mock_key.return_value = "fp"
    mock_load.return_value = MagicMock(success=False)

    mock_loader = mock_loader_cls.return_value
    mock_source = MagicMock()
    mock_loader.load.return_value = mock_source
    mock_clip = MagicMock()
    mock_clip.num_frames = 10
    mock_source.clip = mock_clip
    mock_source.fps = Fraction(24, 1)
    mock_strategy.return_value = MetricComputationResult(
        luminance=[0.1] * 10,
        motion=[0.0] + [0.1] * 9,
        performance_mode="quality",
        algorithm_id="algorithm-id",
        metric_backend="vapoursynth_planestats",
        algorithm_identity_json='{"backend":"vapoursynth_planestats"}',
    )

    video_paths = [tmp_path / "v1.mkv"]
    video_paths[0].write_bytes(b"")
    config = AnalysisConfig()

    result = calculate_metrics(
        MetricCacheRequest(analysis_source_path=None),
        video_paths=video_paths,
        config=config,
        cache_dir=tmp_path,
    )

    assert result.disposition == "computed"
    assert len(result.metrics.luminance) == 10
    assert len(result.metrics.motion) == 10
    mock_strategy.assert_called_once_with(
        mock_source,
        config,
        None,
        None,
        metric_frame_range=MetricFrameRange(10, 0, 10),
        timing_recorder=None,
    )
    mock_save.assert_called_once()


@patch("frame_compare.analysis.metrics.save_metrics_cache")
@patch("frame_compare.analysis.metrics.calculate_metric_strategy")
@patch("frame_compare.analysis.metrics.DefaultVSLoader")
@patch("frame_compare.analysis.metrics.compute_cache_key")
def test_calculate_metrics_recomputes_after_oversized_cache_entry(
    mock_key,
    mock_loader_cls,
    mock_strategy,
    mock_save,
    tmp_path: Path,
) -> None:
    mock_key.return_value = "fp"
    video_path = tmp_path / "v1.mkv"
    video_path.write_bytes(b"")
    config = AnalysisConfig()
    metadata = valid_cache_metadata_payload(config, frame_count=1)
    cache_file(tmp_path, "fp").write_text(
        json.dumps(
            {
                "version": CACHE_VERSION,
                "fingerprint": "fp",
                "luminance": [10**400],
                "motion": [0.0],
                "sampled_source_frames": None,
                "metadata": metadata,
            }
        ),
        encoding="utf-8",
    )
    source = mock_loader_cls.return_value.load.return_value
    source.clip.num_frames = 1
    source.fps = Fraction(24, 1)
    mock_strategy.return_value = _quality_strategy_result(frame_count=1)

    result = calculate_metrics(
        MetricCacheRequest(analysis_source_path=None),
        video_paths=[video_path],
        config=config,
        cache_dir=tmp_path,
    )

    assert result.disposition == "computed"
    mock_strategy.assert_called_once()
    mock_save.assert_called_once()


@pytest.mark.parametrize(
    ("field", "invalid_score"),
    [
        pytest.param("luminance", 1.1, id="luminance-above-one"),
        pytest.param("motion", -0.1, id="motion-below-zero"),
    ],
)
@patch("frame_compare.analysis.metrics.calculate_metric_strategy")
@patch("frame_compare.analysis.metrics.DefaultVSLoader")
def test_calculate_metrics_repairs_out_of_range_cached_score(
    mock_loader_cls, mock_strategy, tmp_path: Path, field: str, invalid_score: float
) -> None:
    video_path = tmp_path / "v1.mkv"
    video_path.touch()
    cache_dir = tmp_path / "cache"
    config = AnalysisConfig()
    request = MetricCacheRequest(analysis_source_path=video_path)
    source = mock_loader_cls.return_value.load.return_value
    source.clip.num_frames = 2
    source.fps = Fraction(24)
    mock_strategy.return_value = replace(
        _quality_strategy_result(frame_count=2),
        algorithm_id=metric_algorithm_id(config),
        algorithm_identity_json=stable_metric_algorithm_identity_json(config),
    )
    acquire = partial(
        calculate_metrics, request, video_paths=[video_path], config=config, cache_dir=cache_dir
    )

    fresh = acquire()
    assert fresh.disposition == "computed"
    warm = acquire()
    assert warm.disposition == "hit"
    assert warm.metrics == fresh.metrics

    fingerprint = fresh.metrics.metadata.config_fingerprint
    path = cache_file(cache_dir, fingerprint, video_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == 9
    payload[field][1] = invalid_score
    path.write_text(json.dumps(payload), encoding="utf-8")

    invalid = load_cached_metrics_for_request(cache_dir, fingerprint, request, config=config)
    assert invalid.reason == "corrupted"

    repaired = acquire()
    assert repaired.disposition == "computed"
    assert repaired.metrics == fresh.metrics

    warm = acquire()
    assert warm.disposition == "hit"
    assert warm.metrics == fresh.metrics
    assert mock_strategy.call_count == 2


@patch("frame_compare.analysis.metrics.save_metrics_cache")
@patch("frame_compare.analysis.metrics.calculate_metric_strategy")
@patch("frame_compare.analysis.metrics.DefaultVSLoader")
@patch("frame_compare.analysis.metrics.load_cached_metrics_for_request")
@patch("frame_compare.analysis.metrics.compute_cache_key")
def test_calculate_metrics_records_cache_miss_compute_and_write(
    mock_key,
    mock_load,
    mock_loader_cls,
    mock_strategy,
    mock_save,
    tmp_path: Path,
) -> None:
    mock_key.return_value = "fp"
    mock_load.return_value = MagicMock(success=False)
    source = mock_loader_cls.return_value.load.return_value
    source.clip.num_frames = 1
    source.fps = Fraction(24, 1)
    mock_strategy.return_value = _quality_strategy_result(frame_count=1)
    video_path = tmp_path / "v1.mkv"
    video_path.write_bytes(b"")
    recorder = AnalysisTimingRecorder()

    calculate_metrics(
        MetricCacheRequest(analysis_source_path=None),
        timing_recorder=recorder,
        video_paths=[video_path],
        config=AnalysisConfig(),
        cache_dir=tmp_path,
    )

    assert recorder.cache_state == "miss"
    assert recorder.cache_write_state == "written"
    assert set(recorder.as_dict()) >= {"cache_lookup", "source_load", "cache_write"}
    assert mock_strategy.call_args.kwargs["timing_recorder"] is recorder
    mock_save.assert_called_once()


def _quality_strategy_result(frame_count: int = 10) -> MetricComputationResult:
    return MetricComputationResult(
        luminance=[0.1] * frame_count,
        motion=[0.0] + [0.1] * max(0, frame_count - 1),
        performance_mode="quality",
        algorithm_id="algorithm-id",
        metric_backend="vapoursynth_planestats",
        algorithm_identity_json='{"backend":"vapoursynth_planestats"}',
    )


@patch("frame_compare.analysis.metrics.save_metrics_cache")
@patch("frame_compare.analysis.metrics.calculate_metric_strategy")
@patch("frame_compare.analysis.metrics.DefaultVSLoader")
@patch("frame_compare.analysis.metrics.load_cached_metrics_for_request")
def test_calculate_metrics_forwards_active_rect_with_windowed_source(
    mock_load,
    mock_loader_cls,
    mock_strategy,
    _mock_save,
    tmp_path: Path,
) -> None:
    mock_load.return_value = MagicMock(success=False)
    clip = _SliceClip([0, 1, 2, 3])
    mock_loader_cls.return_value.load.return_value = SourceInfo(
        clip=cast(Any, clip),
        width=1920,
        height=1080,
        num_frames=clip.num_frames,
        fps=Fraction(24, 1),
        format=cast(Any, object()),
        frame_props={},
        is_hdr=False,
        hdr_metadata=None,
    )
    mock_strategy.return_value = MetricComputationResult(
        luminance=[0.1, 0.2],
        motion=[0.0, 0.2],
        performance_mode="quality",
        algorithm_id="algorithm-id",
        metric_backend="vapoursynth_planestats",
        algorithm_identity_json='{"backend":"vapoursynth_planestats"}',
    )
    video_path = tmp_path / "v1.mkv"
    video_path.write_bytes(b"")
    rect = MetricActiveRect(x=10, y=20, width=300, height=200)

    calculate_metrics(
        MetricCacheRequest(
            metric_frame_range=MetricFrameRange(4, 1, 3),
            metric_active_rect=rect,
            analysis_source_path=None,
        ),
        video_paths=[video_path],
        config=AnalysisConfig(),
        cache_dir=tmp_path,
    )

    assert mock_strategy.call_args.args[0].clip.frames == [0, 1, 2, 3]
    assert mock_strategy.call_args.kwargs["metric_frame_range"] == MetricFrameRange(4, 1, 3)
    assert mock_strategy.call_args.args[3] == rect


@patch("frame_compare.analysis.metrics.save_metrics_cache")
@patch("frame_compare.analysis.metrics.calculate_metric_strategy")
@patch("frame_compare.analysis.metrics.DefaultVSLoader")
@patch("frame_compare.analysis.metrics.load_cached_metrics_for_request")
@patch("frame_compare.analysis.metrics.compute_cache_key")
def test_calculate_metrics_uses_effective_fps_in_metadata(
    mock_key, mock_load, mock_loader_cls, mock_strategy, mock_save, tmp_path
):
    mock_key.return_value = "fp"
    mock_load.return_value = MagicMock(success=False)
    mock_loader = mock_loader_cls.return_value
    mock_source = MagicMock()
    mock_loader.load.return_value = mock_source
    mock_clip = MagicMock()
    mock_clip.num_frames = 10
    mock_source.clip = mock_clip
    mock_source.fps = Fraction(30000, 1001)
    mock_strategy.return_value = _quality_strategy_result()

    video_paths = [tmp_path / "v1.mkv"]
    video_paths[0].write_bytes(b"")

    receipts: list[None] = []
    result = calculate_metrics(
        MetricCacheRequest(effective_fps=Fraction(24000, 1001), analysis_source_path=None),
        video_paths=video_paths,
        config=AnalysisConfig(),
        cache_dir=tmp_path,
        on_cache_written=lambda: receipts.append(None),
    )

    assert result.metrics.metadata.fps == Fraction(24000, 1001)
    mock_save.assert_called_once()
    assert receipts == [None]


@patch("frame_compare.analysis.metrics.save_metrics_cache")
@patch("frame_compare.analysis.metrics.calculate_metric_strategy")
@patch("frame_compare.analysis.metrics.DefaultVSLoader")
@patch("frame_compare.analysis.metrics.load_cached_metrics_for_request")
@patch("frame_compare.analysis.metrics.compute_cache_key")
def test_calculate_metrics_cache_save_is_best_effort(
    mock_key, mock_load, mock_loader_cls, mock_strategy, mock_save, tmp_path
):
    mock_key.return_value = "fp"
    mock_load.return_value = MagicMock(success=False)

    mock_loader = mock_loader_cls.return_value
    mock_source = MagicMock()
    mock_loader.load.return_value = mock_source
    mock_clip = MagicMock()
    mock_clip.num_frames = 10
    mock_source.clip = mock_clip
    mock_source.fps = Fraction(24, 1)

    mock_strategy.return_value = _quality_strategy_result()
    mock_save.side_effect = RuntimeError("disk full")

    video_paths = [tmp_path / "v1.mkv"]
    video_paths[0].write_bytes(b"")
    config = AnalysisConfig()
    recorder = AnalysisTimingRecorder()
    receipts: list[None] = []
    result = calculate_metrics(
        MetricCacheRequest(analysis_source_path=None),
        timing_recorder=recorder,
        video_paths=video_paths,
        config=config,
        cache_dir=tmp_path,
        on_cache_written=lambda: receipts.append(None),
    )

    assert isinstance(result.metrics, FrameMetrics)
    assert result.disposition == "computed"
    assert len(result.metrics.luminance) == 10
    assert len(result.metrics.motion) == 10
    assert recorder.cache_write_state == "failed"
    assert recorder.as_dict()["cache_write"] >= 0.0
    mock_save.assert_called_once()
    assert receipts == []


@patch("frame_compare.analysis.metrics.calculate_metric_strategy")
@patch("frame_compare.analysis.metrics.DefaultVSLoader")
@patch("frame_compare.analysis.metrics.load_cached_metrics_for_request")
def test_calculate_metrics_analyzes_reference_by_default(
    mock_load, mock_loader_cls, mock_strategy, tmp_path
):
    mock_load.return_value = MagicMock(success=False)
    mock_strategy.return_value = _quality_strategy_result()
    mock_loader = mock_loader_cls.return_value
    mock_source = MagicMock()
    mock_loader.load.return_value = mock_source
    mock_clip = MagicMock()
    mock_clip.num_frames = 10
    mock_source.clip = mock_clip
    mock_source.fps = Fraction(24, 1)

    video_paths = [tmp_path / "ref.mkv", tmp_path / "comp.mkv"]
    for p in video_paths:
        p.write_bytes(b"")

    calculate_metrics(
        MetricCacheRequest(analysis_source_path=None),
        video_paths=video_paths,
        config=AnalysisConfig(),
        cache_dir=tmp_path,
    )

    # loader.load should only be called once with reference path
    mock_loader.load.assert_called_once_with(video_paths[0])


@patch("frame_compare.analysis.metrics.calculate_metric_strategy")
@patch("frame_compare.analysis.metrics.DefaultVSLoader")
@patch("frame_compare.analysis.metrics.load_cached_metrics_for_request")
def test_calculate_metrics_analyzes_selected_analysis_source(
    mock_load, mock_loader_cls, mock_strategy, tmp_path
):
    mock_load.return_value = MagicMock(success=False)
    mock_strategy.return_value = _quality_strategy_result()
    mock_loader = mock_loader_cls.return_value
    mock_source = MagicMock()
    mock_loader.load.return_value = mock_source
    mock_clip = MagicMock()
    mock_clip.num_frames = 10
    mock_source.clip = mock_clip
    mock_source.fps = Fraction(24, 1)

    video_paths = [tmp_path / "ref.mkv", tmp_path / "analysis.mkv"]
    for p in video_paths:
        p.write_bytes(b"")

    result = calculate_metrics(
        MetricCacheRequest(analysis_source_path=video_paths[1]),
        video_paths=video_paths,
        config=AnalysisConfig(),
        cache_dir=tmp_path,
    )

    mock_loader.load.assert_called_once_with(video_paths[1])
    assert result.metrics.metadata.analysis_source_path == str(video_paths[1])


@patch("frame_compare.analysis.metrics.DefaultVSLoader")
@patch("frame_compare.analysis.metrics.load_cached_metrics_for_request")
def test_calculate_metrics_zero_frame_analysis_source_error_is_not_reference_worded(
    mock_load, mock_loader_cls, tmp_path
):
    mock_load.return_value = MagicMock(success=False)
    mock_loader = mock_loader_cls.return_value
    mock_source = MagicMock()
    mock_loader.load.return_value = mock_source
    mock_clip = MagicMock()
    mock_clip.num_frames = 0
    mock_source.clip = mock_clip
    mock_source.fps = Fraction(24, 1)

    video_paths = [tmp_path / "ref.mkv", tmp_path / "analysis.mkv"]
    for p in video_paths:
        p.write_bytes(b"")

    with pytest.raises(MetricsCalculationError, match="Analysis clip has 0 frames"):
        calculate_metrics(
            MetricCacheRequest(analysis_source_path=video_paths[1]),
            video_paths=video_paths,
            config=AnalysisConfig(),
            cache_dir=tmp_path,
        )


@patch("frame_compare.analysis.metrics.DefaultVSLoader")
@patch("frame_compare.analysis.metrics.load_cached_metrics_for_request")
def test_calculate_metrics_propagates_plugin_not_found(mock_load, mock_loader_cls, tmp_path):
    """Verify PluginNotFoundError bubbles up unwrapped."""
    mock_load.return_value = MagicMock(success=False)
    mock_loader = mock_loader_cls.return_value
    mock_loader.load.side_effect = PluginNotFoundError("lsmas")

    video_paths = [tmp_path / "ref.mkv"]
    video_paths[0].write_bytes(b"")

    with pytest.raises(PluginNotFoundError) as exc:
        calculate_metrics(
            MetricCacheRequest(analysis_source_path=None),
            video_paths=video_paths,
            config=AnalysisConfig(),
            cache_dir=tmp_path,
        )
    assert exc.value.code == "FC-2003"


@patch("frame_compare.analysis.metrics.DefaultVSLoader")
@patch("frame_compare.analysis.metrics.load_cached_metrics_for_request")
def test_calculate_metrics_propagates_source_load_error(mock_load, mock_loader_cls, tmp_path):
    """Verify SourceLoadError bubbles up unwrapped."""
    mock_load.return_value = MagicMock(success=False)
    mock_loader = mock_loader_cls.return_value
    path = tmp_path / "ref.mkv"
    path.write_bytes(b"")
    mock_loader.load.side_effect = SourceLoadError(path, "Corrupt")

    video_paths = [path]

    with pytest.raises(SourceLoadError) as exc:
        calculate_metrics(
            MetricCacheRequest(analysis_source_path=None),
            video_paths=video_paths,
            config=AnalysisConfig(),
            cache_dir=tmp_path,
        )
    assert exc.value.code == "FC-4015"


@pytest.mark.parametrize(
    "requested_range, luminance, motion, interior",
    [
        pytest.param(
            MetricFrameRange(6, 2, 5), [0.2, 0.3, 0.4], [0.12, 0.23, 0.34], True, id="interior"
        ),
        pytest.param(
            MetricFrameRange(6, 0, 3), [0.1, 0.2, 0.3], [0.0, 0.2, 0.3], False, id="start"
        ),
        pytest.param(MetricFrameRange(6, 3, 6), [0.3, 0.4, 0.5], [0.0, 0.4, 0.5], False, id="end"),
        pytest.param(MetricFrameRange(6, 3, 4), [0.3], [0.0], False, id="single_frame"),
    ],
)
@patch("frame_compare.analysis.metrics.save_metrics_cache")
@patch("frame_compare.analysis.metrics.calculate_metric_strategy")
@patch("frame_compare.analysis.metrics.DefaultVSLoader")
@patch("frame_compare.analysis.metrics.load_cached_metrics_for_request")
def test_calculate_metrics_range_cases(
    mock_load: MagicMock,
    mock_loader_cls: MagicMock,
    mock_strategy: MagicMock,
    mock_save: MagicMock,
    tmp_path: Path,
    requested_range: MetricFrameRange,
    luminance: list[float],
    motion: list[float],
    interior: bool,
) -> None:
    mock_load.return_value = MagicMock(success=False)
    clip = _SliceClip([0, 1, 2, 3, 4, 5])
    mock_loader_cls.return_value.load.return_value = SourceInfo(
        clip=cast(VideoNode, clip),
        width=1920,
        height=1080,
        num_frames=clip.num_frames,
        fps=Fraction(24, 1),
        format=cast(VideoFormat, object()),
        frame_props={},
        is_hdr=False,
        hdr_metadata=None,
    )
    mock_strategy.return_value = MetricComputationResult(
        luminance=luminance,
        motion=motion,
        performance_mode="quality",
        algorithm_id="algorithm-id",
        metric_backend="vapoursynth_planestats",
        algorithm_identity_json='{"backend":"vapoursynth_planestats"}',
    )
    video_path = tmp_path / "v1.mkv"
    video_path.write_bytes(b"")
    result = calculate_metrics(
        MetricCacheRequest(metric_frame_range=requested_range, analysis_source_path=None),
        video_paths=[video_path],
        config=AnalysisConfig(),
        cache_dir=tmp_path,
    )
    assert mock_strategy.call_args.args[0].clip.frames == [0, 1, 2, 3, 4, 5]
    assert mock_strategy.call_args.kwargs["metric_frame_range"] == requested_range
    assert result.metrics.luminance == luminance
    assert len(result.metrics.motion) == requested_range.frame_count
    assert result.metrics.metadata.frame_count == requested_range.frame_count
    if interior:
        assert result.metrics.motion == [0.12, 0.23, 0.34]
        assert result.metrics.metadata.source_frame_count == 6
        assert result.metrics.metadata.metric_source_start == 2
        assert result.metrics.metadata.metric_source_end_exclusive == 5
        mock_save.assert_called_once()
