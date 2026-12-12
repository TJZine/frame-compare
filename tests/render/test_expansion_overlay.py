from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from frame_compare.config.loader import get_default_config
from frame_compare.config.schema_enums import OverlayMode
from frame_compare.render.batch.expansion import expand_batch_render_requests
from frame_compare.render.types import PreparedRenderSource, ScreenshotBatchRequest
from frame_compare.utils.media_facts import ActivePictureFacts, PresentationState, SourceSignalFacts
from tests.render_test_support import selections


def _request() -> ScreenshotBatchRequest:
    return ScreenshotBatchRequest(
        clip_path=Path("source.mkv"),
        label="WrenHD",
        frames=selections([1855], [1842], ["Bright"]),
        size_bytes=int(17.42 * 1024**3),
        source_resolution=(3840, 2160),
        signal=SourceSignalFacts(is_hdr=False),
        active_picture=ActivePictureFacts(0, 0, 3840, 2160, "full_frame", True),
    )


@patch("frame_compare.render.batch.expansion.prepare_clip_for_render")
def test_overlay_config_contains_structured_facts_and_original_diagnostic_source(
    mock_prepare: MagicMock,
    tmp_path: Path,
) -> None:
    original = MagicMock(name="decoded_source")
    prepared_graph = MagicMock(name="prepared_graph")
    mock_prepare.return_value = PreparedRenderSource(
        diagnostic_source=original,
        prepared_clip=prepared_graph,
        source_dimensions=(3840, 2160),
        source_total_frames=143892,
        presentation_state=PresentationState.SDR,
        tonemap=None,
    )
    jobs = expand_batch_render_requests(
        [_request()],
        output_dir=tmp_path,
        config=get_default_config(),
        overlay_mode=OverlayMode.DIAGNOSTIC,
    )
    requests = [request for job in jobs for request in job.requests]
    facts = {job.label: job.clip_facts for job in jobs}
    request = requests[0]
    assert request.clip is prepared_graph
    assert request.diagnostic_source is original
    assert request.overlay is not None
    assert request.overlay.label == "WrenHD"
    assert request.overlay.comparison_frame == 1842
    assert request.overlay.source_frame == 1855
    assert request.overlay.source_total_frames == 143892
    assert request.overlay.file_size_bytes == int(17.42 * 1024**3)
    assert request.overlay.geometry is facts["WrenHD"].geometry


@patch("frame_compare.render.batch.expansion.prepare_clip_for_render")
def test_none_overlay_mode_does_not_create_overlay_config(
    mock_prepare: MagicMock, tmp_path: Path
) -> None:
    source = MagicMock()
    mock_prepare.return_value = PreparedRenderSource(
        diagnostic_source=source,
        prepared_clip=source,
        source_dimensions=(3840, 2160),
        source_total_frames=143892,
        presentation_state=PresentationState.SDR,
        tonemap=None,
    )
    jobs = expand_batch_render_requests(
        [_request()],
        output_dir=tmp_path,
        config=get_default_config(),
        overlay_mode=OverlayMode.NONE,
    )
    requests = [request for job in jobs for request in job.requests]
    assert requests[0].overlay is None
