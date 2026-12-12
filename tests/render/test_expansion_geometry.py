from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from frame_compare.cli.errors import ExitCode
from frame_compare.config.loader import get_default_config
from frame_compare.config.schema import ConfigSchema
from frame_compare.config.schema_enums import (
    OverlayMode,
    ScreenshotActiveRectDetection,
    ScreenshotAlignedScalePolicy,
    ScreenshotGeometryMode,
)
from frame_compare.config.schema_models import ScreenshotsConfig
from frame_compare.orchestration import RunDependencies, RunRequest, RunResult
from frame_compare.render.batch.expansion import expand_batch_render_requests
from frame_compare.render.errors import RenderError
from frame_compare.render.types import PreparedRenderSource, ScreenshotBatchRequest
from frame_compare.utils.media_facts import (
    ActivePictureFacts,
    PresentationState,
    SourceSignalFacts,
)
from tests.cli.cli_helpers import _invoke_run_with_minimal_workspace
from tests.render_test_support import selections


def _batch(
    label: str,
    width: int,
    height: int,
    *,
    active: ActivePictureFacts | None = None,
) -> ScreenshotBatchRequest:
    return ScreenshotBatchRequest(
        clip_path=Path(f"{label}.mkv"),
        label=label,
        frames=selections([10], [10], [None]),
        size_bytes=1,
        source_resolution=(width, height),
        signal=SourceSignalFacts(is_hdr=False),
        active_picture=active or ActivePictureFacts(0, 0, width, height, "full_frame", True),
    )


def _prepared(width: int, height: int) -> PreparedRenderSource:
    return PreparedRenderSource(
        diagnostic_source=MagicMock(name="source"),
        prepared_clip=MagicMock(name="prepared"),
        source_dimensions=(width, height),
        source_total_frames=100,
        presentation_state=PresentationState.SDR,
        tonemap=None,
    )


@pytest.mark.parametrize("target_size", [(None, None), (3840, None), (None, 2160)])
@patch("frame_compare.render.batch.expansion.prepare_clip_for_render")
def test_geometry_facts_preserve_native_active_picture_without_transform(
    mock_prepare: MagicMock,
    target_size: tuple[int | None, int | None],
) -> None:
    mock_prepare.return_value = _prepared(1920, 1080)
    supplied = ActivePictureFacts(0, 140, 1920, 800, "content_derived", False)
    jobs = expand_batch_render_requests(
        [_batch("ref", 1920, 1080, active=supplied)],
        output_dir=Path("out"),
        config=ConfigSchema(
            screenshots=ScreenshotsConfig(
                geometry_mode=ScreenshotGeometryMode.NATIVE,
                aligned_scale_policy=ScreenshotAlignedScalePolicy.EXPLICIT_SIZE,
                aligned_target_width=target_size[0],
                aligned_target_height=target_size[1],
            )
        ),
        overlay_mode=OverlayMode.DIAGNOSTIC,
    )
    requests = [request for job in jobs for request in job.requests]
    clip_facts = {job.label: job.clip_facts for job in jobs}
    facts = clip_facts["ref"].geometry
    assert facts.active_picture == supplied
    assert facts.is_noop
    assert facts.source_size == (1920, 1080)
    assert facts.cropped_size == (1920, 1080)
    assert facts.scaled_size == (1920, 1080)
    assert facts.final_canvas_size == (1920, 1080)
    assert requests[0].overlay is not None
    assert requests[0].overlay.geometry is facts


@patch("frame_compare.render.batch.expansion.prepare_clip_for_render")
def test_geometry_facts_capture_aligned_active_picture_and_canvas(mock_prepare: MagicMock) -> None:
    mock_prepare.side_effect = [_prepared(1920, 1080), _prepared(1440, 1080)]
    config = ConfigSchema(
        screenshots=ScreenshotsConfig(geometry_mode=ScreenshotGeometryMode.ALIGNED)
    )
    jobs = expand_batch_render_requests(
        [_batch("wide", 1920, 1080), _batch("narrow", 1440, 1080)],
        output_dir=Path("out"),
        config=config,
        overlay_mode=OverlayMode.STANDARD,
    )
    requests = [request for job in jobs for request in job.requests]
    facts = {job.label: job.clip_facts for job in jobs}
    assert all(request.geometry_plan is not None for request in requests)
    assert facts["wide"].geometry.final_canvas_size == (1920, 1080)
    assert facts["wide"].geometry.is_noop is True
    assert facts["narrow"].geometry.final_canvas_size == (1920, 1080)
    assert facts["narrow"].geometry.is_noop is False
    assert requests[0].overlay is not None
    assert requests[0].overlay.geometry.final_canvas_size == (1920, 1080)


@patch("frame_compare.render.batch.expansion.prepare_clip_for_render")
def test_supplied_active_picture_wins_over_config_detection(mock_prepare: MagicMock) -> None:
    mock_prepare.side_effect = [_prepared(1920, 1080), _prepared(1440, 1080)]
    supplied = ActivePictureFacts(160, 0, 1600, 1080, "explicit", False)
    config = ConfigSchema(
        screenshots=ScreenshotsConfig(
            active_rect_detection=ScreenshotActiveRectDetection.ASPECT_RATIO,
            geometry_mode=ScreenshotGeometryMode.ALIGNED,
        )
    )
    jobs = expand_batch_render_requests(
        [
            _batch("wide", 1920, 1080, active=supplied),
            _batch("narrow", 1440, 1080),
        ],
        output_dir=Path("out"),
        config=config,
        overlay_mode=OverlayMode.STANDARD,
    )
    requests = [request for job in jobs for request in job.requests]
    facts = {job.label: job.clip_facts for job in jobs}
    geometry = facts["wide"].geometry
    assert geometry.active_picture == supplied
    assert geometry.final_canvas_size == (1600, 1080)
    assert requests[0].geometry_plan is not None
    assert requests[0].geometry_plan.provenance == "explicit"


@patch("frame_compare.render.batch.expansion.prepare_clip_for_render")
def test_oversized_aligned_canvas_is_reported_as_a_render_error(
    mock_prepare: MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_prepare.side_effect = [_prepared(7680, 4320), _prepared(4320, 7680)]
    config = ConfigSchema(
        screenshots=ScreenshotsConfig(geometry_mode=ScreenshotGeometryMode.ALIGNED)
    )
    output_dir = tmp_path / "screenshots"
    with pytest.raises(RenderError, match="7680x7680.*largest_active") as caught:
        expand_batch_render_requests(
            [_batch("landscape", 7680, 4320), _batch("portrait", 4320, 7680)],
            output_dir=output_dir,
            config=config,
            overlay_mode=OverlayMode.NONE,
        )
    assert list(output_dir.glob("*.png")) == []

    def run(_request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        raise caught.value

    monkeypatch.setattr("frame_compare.cli.entry.runner.run", run)
    result = _invoke_run_with_minimal_workspace(
        ["--json"], tmp_path=tmp_path, monkeypatch=monkeypatch
    )
    assert result.exit_code == int(ExitCode.PROCESSING_ERROR)
    assert result.stderr == ""
    error = json.loads(result.stdout)["error"]
    assert error["code"] == "FC-4004"
    assert "smallest_active" in error["hint"]


def test_prepared_dimensions_cannot_silently_replace_active_picture_bounds() -> None:
    request = _batch("oversized", 1920, 1080)
    with (
        patch(
            "frame_compare.render.batch.expansion.prepare_clip_for_render",
            return_value=_prepared(1280, 720),
        ),
        pytest.raises(RenderError, match="outside prepared source dimensions"),
    ):
        expand_batch_render_requests(
            [request],
            output_dir=Path("out"),
            config=get_default_config(),
            overlay_mode=OverlayMode.NONE,
        )
