from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

import pytest

from frame_compare.analysis.detail import detail_score
from frame_compare.analysis.metric_strategies import calculate_metric_strategy
from frame_compare.analysis.metrics import calculate_metrics
from frame_compare.analysis.timing import AnalysisTimingRecorder
from frame_compare.analysis.types import MetricActiveRect, MetricCacheRequest, MetricFrameRange
from frame_compare.config.schema import AnalysisConfig, AnalysisPerformanceMode
from frame_compare.vs.loader import VSLoader
from frame_compare.vs.types import SourceInfo

vs = pytest.importorskip("vapoursynth")
if isinstance(vs, MagicMock):
    pytest.skip("vapoursynth is mocked", allow_module_level=True)


def _source(clip: object) -> SourceInfo:
    # This strategy only reads clip; the real VS node is the integration boundary.
    return cast(SourceInfo, SimpleNamespace(clip=clip))


@pytest.mark.parametrize(
    ("format", "color", "width", "height", "expected"),
    [
        pytest.param(vs.RGB24, [255, 255, 255], 17, 15, 1.0, id="rgb24-white-odd"),
        pytest.param(vs.RGB24, [255, 0, 0], 17, 15, 0.2126, id="rgb24-red-odd"),
        pytest.param(vs.RGBS, [1.0, 0.0, 0.0], 17, 15, 0.2126, id="rgbs-red-odd"),
        pytest.param(vs.GRAY8, 255, 16, 16, 1.0, id="gray8-white"),
        pytest.param(vs.GRAY16, 65535, 16, 16, 1.0, id="gray16-white"),
        pytest.param(
            vs.GRAY16,
            32768,
            16,
            16,
            32768 / 65535,
            id="gray16-midpoint-native-precision",
        ),
        pytest.param(vs.YUV420P8, [255, 128, 128], 16, 16, 1.0, id="yuv420p8-luma-control"),
    ],
)
@pytest.mark.vs_required
def test_quality_strategy_uses_native_precision_bt709_luma(
    format: int,
    color: int | list[float],
    width: int,
    height: int,
    expected: float,
) -> None:
    clip = vs.core.std.BlankClip(
        width=width,
        height=height,
        length=1,
        format=format,
        color=color,
    )

    result = calculate_metric_strategy(_source(clip), AnalysisConfig(), reporter=None)

    assert result.luminance == pytest.approx([expected], abs=0.001)
    assert result.motion == pytest.approx([0.0])


@pytest.mark.vs_required
def test_performance_strategy_black_clip_has_zero_luminance_and_motion() -> None:
    clip = vs.core.std.BlankClip(width=16, height=16, length=3, format=vs.GRAY8, color=0)

    result = calculate_metric_strategy(
        _source(clip),
        AnalysisConfig(performance_mode=AnalysisPerformanceMode.PERFORMANCE),
        reporter=None,
    )

    assert result.luminance == pytest.approx([0.0])
    assert result.motion == pytest.approx([0.0])
    assert result.sampled_source_frames == (1,)


@pytest.mark.vs_required
def test_performance_strategy_one_frame_clip_uses_real_planestats() -> None:
    clip = vs.core.std.BlankClip(width=16, height=16, length=1, format=vs.GRAY8, color=64)

    result = calculate_metric_strategy(
        _source(clip),
        AnalysisConfig(performance_mode=AnalysisPerformanceMode.PERFORMANCE),
        reporter=None,
    )

    assert result.luminance == pytest.approx([64 / 255])
    assert result.motion == pytest.approx([0.0])
    assert result.sampled_source_frames == (0,)


@pytest.mark.vs_required
def test_performance_strategy_white_clip_has_full_luminance_and_zero_motion() -> None:
    clip = vs.core.std.BlankClip(width=16, height=16, length=3, format=vs.GRAY8, color=255)

    result = calculate_metric_strategy(
        _source(clip),
        AnalysisConfig(performance_mode=AnalysisPerformanceMode.PERFORMANCE),
        reporter=None,
    )

    assert result.luminance == pytest.approx([1.0])
    assert result.motion == pytest.approx([0.0])
    assert result.sampled_source_frames == (1,)


@pytest.mark.vs_required
def test_performance_strategy_black_to_white_motion_is_at_current_frame() -> None:
    black = vs.core.std.BlankClip(width=16, height=16, length=1, format=vs.GRAY8, color=0)
    white = vs.core.std.BlankClip(width=16, height=16, length=3, format=vs.GRAY8, color=255)
    clip = black + white

    result = calculate_metric_strategy(
        _source(clip),
        AnalysisConfig(performance_mode=AnalysisPerformanceMode.PERFORMANCE),
        reporter=None,
    )

    assert result.luminance == pytest.approx([1.0])
    assert result.motion[0] > 0.0
    assert result.sampled_source_frames == (1,)


@pytest.mark.vs_required
def test_performance_strategy_repeated_runs_are_identical() -> None:
    clip = vs.core.std.BlankClip(width=16, height=16, length=4, format=vs.GRAY8, color=64)
    config = AnalysisConfig(performance_mode=AnalysisPerformanceMode.PERFORMANCE)

    first = calculate_metric_strategy(_source(clip), config, reporter=None)
    second = calculate_metric_strategy(_source(clip), config, reporter=None)

    assert first.luminance == pytest.approx([64 / 255])
    assert first.motion == pytest.approx([0.0])
    assert first.sampled_source_frames == (1,)
    assert second.luminance == first.luminance
    assert second.motion == first.motion
    assert second.sampled_source_frames == first.sampled_source_frames


@pytest.mark.parametrize(
    ("mode", "window", "sampled_frames"),
    [
        pytest.param(AnalysisPerformanceMode.QUALITY, (4, 68), None, id="dense"),
        pytest.param(
            AnalysisPerformanceMode.PERFORMANCE,
            (4, 68),
            (7, 8, 15, 16, 23, 24, 31, 32, 39, 40, 47, 48, 55, 56, 63, 64),
            id="eight-sparse-bursts",
        ),
        pytest.param(AnalysisPerformanceMode.QUALITY, (0, 3), None, id="first-three-frames"),
        pytest.param(AnalysisPerformanceMode.QUALITY, (69, 72), None, id="last-three-frames"),
        pytest.param(AnalysisPerformanceMode.QUALITY, (4, 5), None, id="one-interior-frame"),
    ],
)
@pytest.mark.vs_required
def test_windowed_metrics_measure_active_picture_and_previous_source_frame(
    tmp_path: Path,
    mode: AnalysisPerformanceMode,
    window: tuple[int, int],
    sampled_frames: tuple[int, ...] | None,
) -> None:
    levels = [(13 * frame + 17) % 229 for frame in range(72)]
    black = vs.core.std.BlankClip(width=1, height=12, length=1, format=vs.GRAY8, color=0)
    frames = []
    # Swap the one-pixel stripes each frame so downscaling changes the measured motion.
    for n, level in enumerate(levels):
        bright = black.std.BlankClip(color=level)
        columns = [bright, black] if n % 2 else [black, bright]
        frames.append(vs.core.std.StackHorizontal(columns * 8))
    interior = vs.core.std.Splice(frames)
    clip = interior.std.AddBorders(left=5, right=7, top=3, bottom=9, color=[255])
    source_path = tmp_path / "generated.mkv"
    source_path.touch()
    loader = MagicMock(spec=VSLoader)
    loader.load.return_value = SimpleNamespace(clip=clip, fps=Fraction(24))
    request = MetricCacheRequest(
        analysis_source_path=None,
        metric_frame_range=MetricFrameRange(72, *window),
        metric_active_rect=MetricActiveRect(x=5, y=3, width=16, height=12),
        active_rect_source="explicit",
        active_rect_detection_mode="provided",
    )
    recorder = AnalysisTimingRecorder()

    result = calculate_metrics(
        request,
        video_paths=[source_path],
        config=AnalysisConfig(performance_mode=mode),
        cache_dir=tmp_path / "cache",
        vs_loader=loader,
        timing_recorder=recorder,
    )

    metrics = result.metrics
    measured_frames = sampled_frames if sampled_frames is not None else tuple(range(*window))
    assert metrics.sampled_source_frames == sampled_frames
    assert metrics.luminance == pytest.approx([levels[n] / (2 * 255) for n in measured_frames])
    assert metrics.motion == pytest.approx(
        [(levels[n] + levels[n - 1]) / (2 * 255) if n else 0.0 for n in measured_frames]
    )
    assert metrics.detail == [detail_score(interior.get_frame(n), 8) for n in measured_frames]
    assert metrics.metadata.source_frame_count == 72
    assert metrics.metadata.metric_source_start == window[0]
    assert metrics.metadata.metric_source_end_exclusive == window[1]
    assert metrics.metadata.frame_count == len(measured_frames)
    assert metrics.metadata.metric_active_rect == request.metric_active_rect
    assert metrics.metadata.performance_mode == mode.value
    assert set(recorder.as_dict()) >= {
        "metric_graph_build",
        f"{mode.value}_frame_render",
        f"{mode.value}_graph_build",
        f"{mode.value}_metric_read",
    }
