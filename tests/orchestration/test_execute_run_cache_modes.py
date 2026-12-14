"""Cache-mode tests for execute_run."""

from __future__ import annotations

import asyncio
import json
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import frame_compare.analysis.cache_io as cache_io
import frame_compare.analysis.metrics as metrics_owner
import frame_compare.services.alignment_reuse_cache as alignment_reuse_cache
from frame_compare.analysis.errors import AnalysisCacheMissError, MetricsCalculationError
from frame_compare.analysis.metric_identity import (
    metric_algorithm_id,
    metric_backend,
    stable_metric_algorithm_identity_json,
)
from frame_compare.analysis.metric_strategies import MetricComputationResult
from frame_compare.analysis.sampling import plan_performance_bursts
from frame_compare.analysis.types import (
    CacheLoadResult,
    ClipIdentity,
    MetricCacheRequest,
    MetricFrameRange,
    MetricsAcquisition,
)
from frame_compare.config.loader import load_config
from frame_compare.config.overrides import CLIConfigOverrides
from frame_compare.config.schema import AnalysisConfig
from frame_compare.config.schema_enums import AnalysisPerformanceMode
from frame_compare.orchestration import phase_alignment, phase_selection
from frame_compare.orchestration.coordinator import RunDependencies, execute_run
from frame_compare.orchestration.execution_types import PublishPhaseOutput
from frame_compare.orchestration.types import (
    FullWindowRetryConfirmationDecision,
    FullWindowRetryConfirmationRequest,
)
from frame_compare.services.types import AlignmentOperationOutcome, AlignmentResult
from frame_compare.utils.cache_errors import CacheCorruptionError
from tests.e2e.harness import read_report_data
from tests.run_request_support import make_run_request

from .execute_run_helpers import (
    FakeVSLoader,
    FakeVSNode,
    analysis_selection_domain_for_cache_inputs,
    create_video_files,
    install_fake_frame_render,
    metric_cache_fingerprint,
    write_metrics_cache,
    write_probe_cache_for_inputs,
)
from .phase_task_helpers import _frame_metrics
from .preparation_test_support import create_config


def _cache_config(*, analysis: str, audio_alignment: str, screenshots: str, report: str) -> str:
    return f"""[paths]
input_dir = "comparison_videos"
generated_dir = "generated"

[analysis]
{analysis}

[audio_alignment]
{audio_alignment}

[screenshots]
{screenshots}

[report]
{report}
"""


@pytest.mark.parametrize("performance", [False, True], ids=["quality", "performance"])
def test_execute_run_no_cache_deletes_only_current_scoped_metrics_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    performance: bool,
) -> None:
    install_fake_frame_render(monkeypatch)
    create_config(
        tmp_path,
        content=_cache_config(
            analysis="random_frame_count = 0\ndark_frame_count = 1",
            audio_alignment="enable = false",
            screenshots='active_rect_detection = "aspect_ratio"',
            report="enable = false",
        ),
    )
    input_dir = tmp_path / "comparison_videos"
    create_video_files(input_dir, "source.mkv")
    config = load_config(tmp_path / "config" / "config.toml")

    if performance:
        config.analysis.performance_mode = AnalysisPerformanceMode.PERFORMANCE
        config_path = tmp_path / "config" / "config.toml"
        config_path.write_text(
            config_path.read_text().replace(
                "dark_frame_count = 1", 'dark_frame_count = 1\nperformance_mode = "performance"'
            )
        )
    analysis_cache_dir = tmp_path / "generated" / "cache" / "analysis"
    source_path = input_dir / "source.mkv"
    write_metrics_cache(analysis_cache_dir, source_path=source_path, config=config)
    selection_domain = analysis_selection_domain_for_cache_inputs([source_path], config)
    fingerprint = metric_cache_fingerprint(
        video_paths=[source_path], config=config, selection_domain=selection_domain
    )
    analysis_cache_path = cast(
        Path, cache_io.find_metrics_cache_file(analysis_cache_dir, fingerprint)
    )

    if performance:
        quality_config = config.model_copy(
            update={
                "analysis": config.analysis.model_copy(
                    update={"performance_mode": AnalysisPerformanceMode.QUALITY}
                )
            }
        )
        write_metrics_cache(analysis_cache_dir, source_path=source_path, config=quality_config)
        other_fingerprint = metric_cache_fingerprint(
            video_paths=[source_path], config=quality_config, selection_domain=selection_domain
        )
        other_cache_path = cast(
            Path, cache_io.find_metrics_cache_file(analysis_cache_dir, other_fingerprint)
        )
    else:
        other_cache_path = analysis_cache_dir / "other__other.compframes"
        other_cache_path.write_text("{}", encoding="utf-8")

    alignment_reuse_path = (
        tmp_path / "generated" / "cache" / "alignment" / alignment_reuse_cache.CACHE_FILE_NAME
    )
    alignment_reuse_path.parent.mkdir(parents=True, exist_ok=True)
    alignment_reuse_path.write_text(
        f'version = "{alignment_reuse_cache.CACHE_VERSION}"\nsource_sets = {{}}\n',
        encoding="utf-8",
    )

    request = make_run_request(
        root=tmp_path,
        no_cache=True,
        skip_analysis=False,
        skip_metadata=True,
        overrides=CLIConfigOverrides(no_upload=True),
    )

    def _fake_calculate_metrics(
        request: MetricCacheRequest, **_kwargs: object
    ) -> MetricsAcquisition:
        return MetricsAcquisition(
            metrics=_frame_metrics(
                luminance=[0.1] * 100,
                motion=[0.0] * 100,
                frame_count=100,
                fps=Fraction(24, 1),
                config_fingerprint="fingerprint",
                clips=[
                    ClipIdentity(
                        path=str(source_path),
                        size=source_path.stat().st_size,
                        mtime=source_path.stat().st_mtime,
                    )
                ],
            ),
            disposition="computed",
        )

    monkeypatch.setattr(phase_selection, "calculate_metrics", _fake_calculate_metrics)
    deps = RunDependencies(vs_loader=FakeVSLoader())

    asyncio.run(execute_run(request, deps=deps))

    assert not analysis_cache_path.exists()
    assert other_cache_path.exists()
    assert alignment_reuse_path.exists()


def test_execute_run_from_cache_only_fails_when_probe_cache_missing(
    tmp_path: Path,
) -> None:
    create_config(
        tmp_path,
        content=_cache_config(
            analysis="random_frame_count = 0\ndark_frame_count = 1",
            audio_alignment="enable = false",
            screenshots='active_rect_detection = "aspect_ratio"',
            report="enable = false",
        ),
    )
    input_dir = tmp_path / "comparison_videos"
    create_video_files(input_dir, "source.mkv")

    request = make_run_request(
        root=tmp_path,
        from_cache_only=True,
        skip_analysis=False,
        skip_metadata=True,
        overrides=CLIConfigOverrides(no_upload=True),
    )
    deps = RunDependencies(vs_loader=FakeVSLoader())

    with pytest.raises(MetricsCalculationError):
        asyncio.run(execute_run(request, deps=deps))


@pytest.mark.parametrize("second_read", ["valid", "missing", "corrupted"])
def test_execute_run_cache_only_requires_valid_metrics_after_prevalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    second_read: str,
) -> None:
    create_config(
        tmp_path,
        content=_cache_config(
            analysis="random_frame_count = 1\nrandom_seed = 42\ndark_frame_count = 1",
            audio_alignment="enable = false",
            screenshots='active_rect_detection = "aspect_ratio"',
            report="enable = false",
        )
        + "\n[slowpics]\nauto_upload = true\n",
    )
    input_dir = tmp_path / "comparison_videos"
    create_video_files(input_dir, "a_source.mkv", "b_comp.mkv")
    config = load_config(tmp_path / "config" / "config.toml")
    paths = [input_dir / "a_source.mkv", input_dir / "b_comp.mkv"]
    write_metrics_cache(
        tmp_path / "generated" / "cache" / "analysis",
        source_path=paths[0],
        video_paths=paths,
        config=config,
    )
    load_cached_metrics = cache_io.load_cached_metrics_for_request
    reads: list[CacheLoadResult] = []

    def _load_then_invalidate(
        cache_dir: Path, fingerprint: str, request: MetricCacheRequest, *, config: AnalysisConfig
    ) -> CacheLoadResult:
        result = load_cached_metrics(cache_dir, fingerprint, request, config=config)
        reads.append(result)
        if len(reads) == 1:
            assert result.success is True
            cache_path = cache_io.find_metrics_cache_file(cache_dir, fingerprint)
            assert cache_path is not None
            if second_read == "missing":
                cache_path.unlink()
            elif second_read == "corrupted":
                cache_path.write_text("invalid JSON", encoding="utf-8")
        return result

    compute_calls: list[str] = []

    def _unexpected_compute(**_kwargs: object) -> MetricsAcquisition:
        compute_calls.append("compute")
        raise AssertionError("cache-only analysis must not compute metrics")

    publish_calls: list[str] = []

    async def _publish(*_args: object, **_kwargs: object) -> PublishPhaseOutput:
        publish_calls.append("publish")
        return PublishPhaseOutput(slowpics_url="https://slow.pics/c/test")

    monkeypatch.setattr(cache_io, "load_cached_metrics_for_request", _load_then_invalidate)
    monkeypatch.setattr(phase_selection, "calculate_metrics", _unexpected_compute)
    monkeypatch.setattr("frame_compare.orchestration.execution.run_publish_phase", _publish)
    recorded = install_fake_frame_render(monkeypatch)
    request = make_run_request(root=tmp_path, from_cache_only=True, skip_metadata=True)
    deps = RunDependencies(vs_loader=FakeVSLoader())

    if second_read == "valid":
        result = asyncio.run(execute_run(request, deps=deps))
        assert result.success is True
        assert result.cache_hit is True
        assert result.frame_count == 2
        assert len(recorded) == 4
        assert publish_calls == ["publish"]
    else:
        expected_error = {
            "missing": MetricsCalculationError,
            "corrupted": CacheCorruptionError,
        }[second_read]
        with pytest.raises(expected_error):
            asyncio.run(execute_run(request, deps=deps))
        assert recorded == []
        assert publish_calls == []

    assert len(reads) == 2
    assert reads[1].success is (second_read == "valid")
    assert compute_calls == []


@pytest.mark.parametrize("alignment_enabled", [False, True])
def test_execute_run_optional_analysis_failure_retains_initial_frame_plan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    alignment_enabled: bool,
) -> None:
    create_config(
        tmp_path,
        content=_cache_config(
            analysis="user_frames = [9]\nrandom_frame_count = 1\nrandom_seed = 7\ndark_frame_count = 1",
            audio_alignment=f"enable = {str(alignment_enabled).lower()}",
            screenshots='active_rect_detection = "aspect_ratio"',
            report="enable = true\nauto_open = false",
        ),
    )
    create_video_files(tmp_path / "comparison_videos", "a_source.mkv", "b_comp.mkv")

    def _fail_metrics(_request: MetricCacheRequest, **_kwargs: object) -> MetricsAcquisition:
        raise MetricsCalculationError("analysis unavailable")

    async def _accept_zero(*_args: object, **_kwargs: object) -> AlignmentOperationOutcome:
        return AlignmentOperationOutcome(
            (
                AlignmentResult(
                    "a_source.mkv", "b_comp.mkv", 0, 0.0, 0.9, "cross_correlation", "computed"
                ),
            )
        )

    monkeypatch.setattr(phase_alignment, "align_clips_from_request", _accept_zero)
    monkeypatch.setattr(phase_selection, "calculate_metrics", _fail_metrics)
    recorded = install_fake_frame_render(monkeypatch)
    result = asyncio.run(
        execute_run(
            make_run_request(
                root=tmp_path,
                skip_metadata=True,
                overrides=CLIConfigOverrides(no_upload=True),
            ),
            deps=RunDependencies(vs_loader=FakeVSLoader()),
        )
    )

    assert result.success is True
    assert result.frame_count == 2
    assert result.report_path is not None
    frames = read_report_data(result.report_path)["frames"]
    assert [(frame["number"], frame["category"]) for frame in frames] == [
        (9, "user"),
        (53, "random"),
    ]
    assert sorted(
        (cast(FakeVSNode, cast(Any, r.clip)).source_path.name, r.frame_number) for r in recorded
    ) == [
        ("a_source.mkv", 9),
        ("a_source.mkv", 53),
        ("b_comp.mkv", 9),
        ("b_comp.mkv", 53),
    ]
    assert any(
        warning.source == "analysis" and "analysis unavailable" in warning.text
        for warning in result.warnings
    )


def test_execute_run_analysis_failure_without_initial_frames_is_fatal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config(
        tmp_path,
        content=_cache_config(
            analysis="random_frame_count = 0\ndark_frame_count = 1",
            audio_alignment="enable = false",
            screenshots='active_rect_detection = "aspect_ratio"',
            report="enable = false",
        ),
    )
    create_video_files(tmp_path / "comparison_videos", "a_source.mkv", "b_comp.mkv")
    error = MetricsCalculationError("analysis unavailable")

    def _fail_metrics(_request: MetricCacheRequest, **_kwargs: object) -> MetricsAcquisition:
        raise error

    monkeypatch.setattr(phase_selection, "calculate_metrics", _fail_metrics)
    recorded = install_fake_frame_render(monkeypatch)
    with pytest.raises(MetricsCalculationError) as caught:
        asyncio.run(
            execute_run(
                make_run_request(
                    root=tmp_path,
                    skip_metadata=True,
                    overrides=CLIConfigOverrides(no_upload=True),
                ),
                deps=RunDependencies(vs_loader=FakeVSLoader()),
            )
        )
    assert caught.value is error
    assert recorded == []


def test_execute_run_metric_selection_survives_dropped_user_frame(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    create_config(
        tmp_path,
        content=_cache_config(
            analysis="user_frames = [120]\nrandom_frame_count = 0\ndark_frame_count = 1",
            audio_alignment="enable = false",
            screenshots='active_rect_detection = "aspect_ratio"',
            report="enable = true\nauto_open = false",
        ),
    )
    input_dir = tmp_path / "comparison_videos"
    create_video_files(input_dir, "a_source.mkv", "b_comp.mkv")
    config = load_config(tmp_path / "config" / "config.toml")
    write_metrics_cache(
        tmp_path / "generated" / "cache" / "analysis",
        source_path=input_dir / "a_source.mkv",
        video_paths=[input_dir / "a_source.mkv", input_dir / "b_comp.mkv"],
        config=config,
    )
    recorded = install_fake_frame_render(monkeypatch)
    result = asyncio.run(
        execute_run(
            make_run_request(
                root=tmp_path,
                skip_metadata=True,
                overrides=CLIConfigOverrides(no_upload=True),
            ),
            deps=RunDependencies(vs_loader=FakeVSLoader()),
        )
    )

    assert result.success is True
    assert result.frame_count == 1
    assert result.report_path is not None
    frames = read_report_data(result.report_path)["frames"]
    assert [(frame["number"], frame["category"]) for frame in frames] == [(0, "quantile_dark")]
    assert sorted(
        (cast(FakeVSNode, cast(Any, r.clip)).source_path.name, r.frame_number) for r in recorded
    ) == [
        ("a_source.mkv", 0),
        ("b_comp.mkv", 0),
    ]
    warning = "1 requested frame falls outside the shared range and was skipped: 120"
    assert [item.text for item in result.warnings].count(warning) == 1
    assert capsys.readouterr().err.count(f"! {warning}") == 1


def test_execute_run_no_cache_recomputes_warm_full_window_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config(
        tmp_path,
        content=_cache_config(
            analysis=(
                'random_frame_count = 0\ndark_frame_count = 14\nperformance_mode = "performance"\n'
                "ignore_lead_seconds = 1.0\nignore_trail_seconds = 1.0\nmin_window_seconds = 0"
            ),
            audio_alignment="enable = false",
            screenshots='active_rect_detection = "aspect_ratio"',
            report="enable = false",
        ),
    )
    input_dir = tmp_path / "comparison_videos"
    create_video_files(input_dir, "source.mkv")
    config = load_config(tmp_path / "config" / "config.toml")
    full_config = config.model_copy(
        update={
            "analysis": config.analysis.model_copy(
                update={"ignore_lead_seconds": 0.0, "ignore_trail_seconds": 0.0}
            )
        }
    )
    source = input_dir / "source.mkv"
    cache_dir = tmp_path / "generated" / "cache" / "analysis"
    write_metrics_cache(cache_dir, source_path=source, config=full_config)

    computed_ranges: list[tuple[int, int]] = []
    requests: list[FullWindowRetryConfirmationRequest] = []

    def confirm(request: FullWindowRetryConfirmationRequest) -> FullWindowRetryConfirmationDecision:
        requests.append(request)
        return "confirmed"

    def compute_strategy(
        _source: object,
        analysis: AnalysisConfig,
        *_args: object,
        metric_frame_range: MetricFrameRange,
        **_kwargs: object,
    ) -> MetricComputationResult:
        start, end = metric_frame_range.start, metric_frame_range.end_exclusive
        computed_ranges.append((start, end))
        bursts = plan_performance_bursts(window_start=start, window_end_exclusive=end)
        frames = tuple(
            frame for burst in bursts for frame in range(burst.start, burst.end_exclusive)
        )
        return MetricComputationResult(
            luminance=[0.1] * len(frames),
            motion=[0.0] * len(frames),
            detail=[128] * len(frames),
            performance_mode=analysis.performance_mode.value,
            algorithm_id=metric_algorithm_id(analysis),
            metric_backend=metric_backend(analysis),
            algorithm_identity_json=stable_metric_algorithm_identity_json(analysis),
            sampled_source_frames=frames,
            lookbehind_luminance={burst.start: 0.1 for burst in bursts if burst.start},
        )

    # Keep actual metric cache admission, selection and writes. Supply the native
    # frame facts at the decoder/strategy boundary in the macOS component test.
    monkeypatch.setattr(
        metrics_owner,
        "_load_analysis_source",
        lambda *_: SimpleNamespace(
            clip=SimpleNamespace(num_frames=100),
            fps=Fraction(24),
        ),
    )
    monkeypatch.setattr(metrics_owner, "calculate_metric_strategy", compute_strategy)
    install_fake_frame_render(monkeypatch)
    result = asyncio.run(
        execute_run(
            make_run_request(
                root=tmp_path,
                no_cache=True,
                skip_metadata=True,
                overrides=CLIConfigOverrides(no_upload=True),
            ),
            deps=RunDependencies(
                vs_loader=FakeVSLoader(),
                confirm_full_window_retry=confirm,
            ),
        )
    )

    assert result.success is True
    assert result.frame_count == 14
    assert result.cache_hit is False
    assert computed_ranges == [(24, 76), (0, 100)]
    assert len(requests) == 1


def test_execute_run_from_cache_only_rejects_cache_for_other_performance_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_frame_render(monkeypatch)
    create_config(
        tmp_path,
        content=_cache_config(
            analysis='random_frame_count = 0\ndark_frame_count = 1\nperformance_mode = "performance"',
            audio_alignment="enable = false",
            screenshots='active_rect_detection = "aspect_ratio"',
            report="enable = false",
        ),
    )
    input_dir = tmp_path / "comparison_videos"
    create_video_files(input_dir, "source.mkv")
    config = load_config(tmp_path / "config" / "config.toml")
    quality_config = config.model_copy(
        update={
            "analysis": config.analysis.model_copy(
                update={"performance_mode": AnalysisPerformanceMode.QUALITY}
            )
        }
    )
    source_path = input_dir / "source.mkv"
    write_metrics_cache(
        tmp_path / "generated" / "cache" / "analysis",
        source_path=source_path,
        config=quality_config,
    )

    request = make_run_request(
        root=tmp_path,
        from_cache_only=True,
        skip_analysis=False,
        skip_metadata=True,
        overrides=CLIConfigOverrides(no_upload=True),
    )
    deps = RunDependencies(vs_loader=FakeVSLoader())

    with pytest.raises(MetricsCalculationError, match="No cached analysis for this selection"):
        asyncio.run(execute_run(request, deps=deps))


@pytest.mark.parametrize(
    ("source_config", "filenames", "analysis_filename"),
    [
        pytest.param(
            '[sources.overrides."source.mkv"]\neffective_fps = "24/1"\n',
            ("source.mkv",),
            "source.mkv",
            id="effective-fps",
        ),
        pytest.param(
            '[sources]\nreference = "reference.mkv"\nanalysis_source = "analysis.mkv"\n',
            ("reference.mkv", "analysis.mkv"),
            "analysis.mkv",
            id="analysis-source",
        ),
        pytest.param(
            '[sources.overrides."source.mkv"]\nactive_rect = { x = 10, y = 20, width = 300, height = 200 }\n',
            ("source.mkv",),
            "source.mkv",
            id="active-rect",
        ),
    ],
)
def test_execute_run_from_cache_only_uses_scoped_cache(
    tmp_path: Path,
    source_config: str,
    monkeypatch: pytest.MonkeyPatch,
    filenames: tuple[str, ...],
    analysis_filename: str,
) -> None:
    install_fake_frame_render(monkeypatch)
    config_content = (
        _cache_config(
            analysis="random_frame_count = 0\ndark_frame_count = 1",
            audio_alignment="enable = false",
            screenshots='active_rect_detection = "aspect_ratio"',
            report="enable = false",
        )
        + source_config
    )
    create_config(tmp_path, content=config_content)
    input_dir = tmp_path / "comparison_videos"
    create_video_files(input_dir, *filenames)
    config = load_config(tmp_path / "config" / "config.toml")
    paths = [input_dir / filename for filename in filenames]
    write_metrics_cache(
        tmp_path / "generated" / "cache" / "analysis",
        source_path=paths[0],
        config=config,
        video_paths=paths,
        analysis_source_path=input_dir / analysis_filename,
    )
    request = make_run_request(
        root=tmp_path,
        from_cache_only=True,
        skip_analysis=False,
        skip_metadata=True,
        overrides=CLIConfigOverrides(no_upload=True),
    )
    diagnostics_by_stage: dict[str, list[str]] = {}

    def _record_emit(
        *, stage: str, diagnostics: list[str] | tuple[str, ...] = (), **_kwargs: object
    ) -> None:
        diagnostics_by_stage[stage] = list(diagnostics)

    monkeypatch.setattr(
        "frame_compare.orchestration.coordinator.emit_consolidated_fps_report", _record_emit
    )
    result = asyncio.run(
        execute_run(
            request,
            deps=RunDependencies(vs_loader=FakeVSLoader()),
        )
    )

    assert result.success is True
    assert result.cache_hit is True

    if analysis_filename == "analysis.mkv":
        assert diagnostics_by_stage["after_load_sources"] == [
            "Analysis source: Comparison 1 | selected by configured policy"
        ]


def test_execute_run_from_cache_only_rejects_full_frame_cache_for_active_rect_source(
    tmp_path: Path,
) -> None:
    config_content = """\
[paths]
input_dir = "comparison_videos"
generated_dir = "generated"

[sources.overrides."source.mkv"]
active_rect = { x = 10, y = 20, width = 300, height = 200 }

[analysis]
random_frame_count = 0
dark_frame_count = 1

[audio_alignment]
enable = false

[screenshots]
active_rect_detection = "aspect_ratio"

[report]
enable = false
"""
    create_config(tmp_path, content=config_content)
    input_dir = tmp_path / "comparison_videos"
    create_video_files(input_dir, "source.mkv")
    config = load_config(tmp_path / "config" / "config.toml")
    source_path = input_dir / "source.mkv"
    selection_domain = analysis_selection_domain_for_cache_inputs([source_path], config)
    write_probe_cache_for_inputs(tmp_path / "generated" / "clip_probe.toml", [source_path], config)
    full_frame_fingerprint = cache_io.compute_cache_key(
        [source_path],
        config.analysis,
        selection_domain=selection_domain,
    )
    cache_dir = tmp_path / "generated" / "cache" / "analysis"
    cache_dir.mkdir(parents=True, exist_ok=True)
    full_frame_cache_path = cache_dir / cache_io.metrics_cache_filename(
        [source_path],
        full_frame_fingerprint,
    )
    full_frame_cache_path.write_text("{}", encoding="utf-8")

    request = make_run_request(
        root=tmp_path,
        from_cache_only=True,
        skip_analysis=False,
        skip_metadata=True,
        overrides=CLIConfigOverrides(no_upload=True),
    )
    deps = RunDependencies(vs_loader=FakeVSLoader())

    with pytest.raises(MetricsCalculationError, match="No cached analysis for this selection"):
        asyncio.run(execute_run(request, deps=deps))


@pytest.mark.parametrize("defect", ["sample", "wrong-mode"])
def test_execute_run_refuses_invalid_performance_cache_and_repairs_in_normal_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, defect: str
) -> None:
    create_config(
        tmp_path,
        content=_cache_config(
            analysis=(
                'random_frame_count = 0\ndark_frame_count = 1\nperformance_mode = "performance"\n'
                "ignore_lead_seconds = 2.0\nignore_trail_seconds = 2.0\nmin_window_seconds = 0"
            ),
            audio_alignment="enable = false",
            screenshots='active_rect_detection = "aspect_ratio"',
            report="enable = false",
        ),
    )
    input_dir = tmp_path / "comparison_videos"
    create_video_files(input_dir, "source.mkv")
    config = load_config(tmp_path / "config" / "config.toml")
    generated = tmp_path / "generated"
    cache_dir = generated / "cache" / "analysis"
    write_metrics_cache(cache_dir, source_path=input_dir / "source.mkv", config=config)
    (cache_path,) = cache_dir.glob("*.compframes")
    payload = json.loads(cache_path.read_text(encoding="utf-8"))
    assert payload["sampled_source_frames"] == [49]
    if defect == "sample":
        payload["sampled_source_frames"] = [50]
    else:
        quality = config.analysis.model_copy(
            update={"performance_mode": AnalysisPerformanceMode.QUALITY}
        )
        payload["metadata"].update(
            frame_count=4,
            performance_mode=quality.performance_mode.value,
            algorithm_id=metric_algorithm_id(quality),
            metric_backend=metric_backend(quality),
            algorithm_identity_json=stable_metric_algorithm_identity_json(quality),
        )
        payload["luminance"] = [0.1] * 4
        payload["motion"] = [0.2] * 4
        payload["detail"] = [128] * 4
        payload["lookbehind_luminance"] = {str(payload["metadata"]["metric_source_start"]): 0.1}
        payload["sampled_source_frames"] = None
    cache_path.write_text(json.dumps(payload), encoding="utf-8")
    rendered = install_fake_frame_render(monkeypatch)
    deps = RunDependencies(vs_loader=FakeVSLoader())

    expected_error = CacheCorruptionError if defect == "sample" else AnalysisCacheMissError
    with pytest.raises(expected_error) as exc:
        asyncio.run(
            execute_run(
                make_run_request(root=tmp_path, from_cache_only=True, skip_metadata=True),
                deps=deps,
            )
        )
    assert exc.value.context.code == ("FC-4006" if defect == "sample" else "FC-4002")
    assert not set(generated.iterdir()) - {generated / "cache", generated / "clip_probe.toml"}
    assert rendered == []

    monkeypatch.setattr(
        metrics_owner,
        "_load_analysis_source",
        lambda *_: SimpleNamespace(clip=SimpleNamespace(num_frames=100), fps=Fraction(24)),
    )
    monkeypatch.setattr(
        metrics_owner,
        "calculate_metric_strategy",
        lambda *args, **kwargs: MetricComputationResult(
            luminance=[0.1],
            motion=[0.2],
            detail=[128],
            performance_mode="performance",
            algorithm_id=metric_algorithm_id(config.analysis),
            metric_backend=metric_backend(config.analysis),
            algorithm_identity_json=stable_metric_algorithm_identity_json(config.analysis),
            sampled_source_frames=(49,),
            lookbehind_luminance={49: 0.1},
        ),
    )
    result = asyncio.run(
        execute_run(make_run_request(root=tmp_path, skip_metadata=True), deps=deps)
    )
    assert result.metrics_cache_status == "miss"
    assert [frame.frame_number for frame in rendered] == [49]
    repaired = json.loads(cache_path.read_text(encoding="utf-8"))
    assert repaired["sampled_source_frames"] == [49]
    assert repaired["metadata"] == {
        **payload["metadata"],
        "frame_count": 1,
        "performance_mode": "performance",
        "metric_backend": metric_backend(config.analysis),
        "algorithm_id": metric_algorithm_id(config.analysis),
        "algorithm_identity_json": stable_metric_algorithm_identity_json(config.analysis),
    }


def test_execute_run_from_cache_only_fails_when_metrics_cache_version_mismatch(
    tmp_path: Path,
) -> None:
    create_config(
        tmp_path,
        content=_cache_config(
            analysis="random_frame_count = 0\ndark_frame_count = 1",
            audio_alignment="enable = false",
            screenshots='active_rect_detection = "aspect_ratio"',
            report="enable = false",
        ),
    )
    input_dir = tmp_path / "comparison_videos"
    create_video_files(input_dir, "source.mkv")

    cache_dir = tmp_path / "generated" / "cache" / "analysis"
    config = load_config(tmp_path / "config" / "config.toml")
    source_path = input_dir / "source.mkv"
    write_metrics_cache(
        cache_dir,
        source_path=source_path,
        video_paths=[source_path],
        config=config,
    )
    (cache_path,) = cache_dir.glob("*.compframes")
    cache_payload = json.loads(cache_path.read_text(encoding="utf-8"))
    cache_payload["version"] = cache_io.CACHE_VERSION + 1
    cache_path.write_text(json.dumps(cache_payload), encoding="utf-8")

    request = make_run_request(
        root=tmp_path,
        from_cache_only=True,
        skip_analysis=False,
        skip_metadata=True,
        overrides=CLIConfigOverrides(no_upload=True),
    )
    deps = RunDependencies(vs_loader=FakeVSLoader())

    with pytest.raises(CacheCorruptionError) as exc:
        asyncio.run(execute_run(request, deps=deps))
    assert exc.value.context.code == "FC-4006"


def test_execute_run_from_cache_only_requires_probe_cache_before_alignment_when_alignment_enabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_frame_render(monkeypatch)
    config_content = _cache_config(
        analysis="random_frame_count = 0\ndark_frame_count = 1",
        audio_alignment="enable = true",
        screenshots='active_rect_detection = "aspect_ratio"',
        report="enable = false",
    )
    create_config(tmp_path, content=config_content)
    input_dir = tmp_path / "comparison_videos"
    create_video_files(input_dir, "a_source.mkv", "b_comp.mkv")

    request = make_run_request(
        root=tmp_path,
        from_cache_only=True,
        skip_analysis=False,
        skip_metadata=True,
        overrides=CLIConfigOverrides(no_upload=True),
    )
    deps = RunDependencies(vs_loader=FakeVSLoader())

    with pytest.raises(MetricsCalculationError, match="No cached analysis for this selection"):
        asyncio.run(execute_run(request, deps=deps))
