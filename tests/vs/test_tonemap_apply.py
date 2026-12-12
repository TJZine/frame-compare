from typing import cast
from unittest.mock import MagicMock, patch

import pytest
import vapoursynth as vs

from frame_compare.config.schema import ToneCurve
from frame_compare.vs.errors import LibplaceboUnavailableError, TonemapError
from frame_compare.vs.tonemap import apply_tonemap
from frame_compare.vs.types import HDRMetadata, TonemapResult, TonemapSettings


@patch("frame_compare.vs.env.detect_plugins")
@patch("frame_compare.vs.tonemap._libplacebo_runtime_usable", return_value=True)
@patch("frame_compare.vs.tonemap_libplacebo.apply_libplacebo")
def test_apply_tonemap_uses_libplacebo_when_available(
    mock_libplacebo, mock_runtime_usable, mock_detect
):
    mock_detect.return_value = {"libplacebo": True}
    mock_clip = MagicMock()
    with patch("vapoursynth.core", MagicMock()) as mock_core:
        settings = TonemapSettings(enabled=True)

        mock_libplacebo.return_value = TonemapResult(mock_clip, None)
        apply_tonemap(mock_clip, settings)

        mock_runtime_usable.assert_called_once_with()
        mock_libplacebo.assert_called_once_with(
            mock_clip, settings, mock_core, None, still_image=False, verified_identity=None
        )


@patch("frame_compare.vs.env.detect_plugins")
@patch("frame_compare.vs.tonemap._libplacebo_runtime_usable", return_value=True)
def test_apply_tonemap_unsupported_tone_curve_raises_error(mock_runtime_usable, mock_detect):
    mock_detect.return_value = {"libplacebo": True}
    mock_clip = MagicMock()
    settings = TonemapSettings(enabled=True, tone_curve=cast(ToneCurve, "invalid"))

    with pytest.raises(TonemapError) as exc:
        apply_tonemap(mock_clip, settings)

    mock_runtime_usable.assert_called_once_with()
    assert exc.value.context.code == "FC-4003"
    assert exc.value.context.hint is not None
    assert "bt2390, spline, reinhard" in exc.value.context.hint


@patch("frame_compare.vs.tonemap_libplacebo.apply_libplacebo", return_value=MagicMock())
@patch("frame_compare.vs.env.detect_plugins")
@patch("frame_compare.vs.tonemap._libplacebo_runtime_usable", return_value=True)
def test_apply_tonemap_rejects_non_positive_target_nits_before_processing(
    mock_runtime_usable, mock_detect, mock_libplacebo
):
    mock_detect.return_value = {"libplacebo": True}
    mock_clip = MagicMock()
    settings = TonemapSettings(enabled=True, tone_curve=ToneCurve.BT2390, target_nits=0)

    with (
        patch("vapoursynth.core", MagicMock()),
        pytest.raises(TonemapError, match="target_nits must be > 0"),
    ):
        apply_tonemap(mock_clip, settings)

    mock_runtime_usable.assert_not_called()
    mock_libplacebo.assert_not_called()


@patch("frame_compare.vs.tonemap_conversion.detect_hdr")
@patch("frame_compare.vs.env.detect_plugins")
@patch("frame_compare.vs.tonemap._libplacebo_runtime_usable", return_value=True)
def test_apply_tonemap_detects_metadata_when_unsupplied(
    mock_runtime_usable, mock_detect, mock_detect_hdr
):
    mock_detect.return_value = {"libplacebo": True}

    mock_clip = MagicMock()
    mock_clip.format.id = vs.RGBS

    mock_metadata = MagicMock()
    mock_metadata.max_cll = 1234
    mock_detect_hdr.return_value = (True, mock_metadata)

    settings = TonemapSettings(enabled=True, tone_curve=ToneCurve.BT2390)

    with patch("vapoursynth.core", MagicMock()) as mock_core:
        apply_tonemap(mock_clip, settings, hdr_metadata=None)

        mock_runtime_usable.assert_called_once_with()
        mock_detect_hdr.assert_called_once()

        mock_core.placebo.Tonemap.assert_called_once()
        _, kwargs = mock_core.placebo.Tonemap.call_args
        assert kwargs["src_max"] == 1234


@patch("frame_compare.vs.env.detect_plugins")
@patch("frame_compare.vs.tonemap._libplacebo_runtime_usable", return_value=True)
def test_apply_tonemap_typeerror_is_fatal_without_retry_or_fallback(
    mock_runtime_usable, mock_detect
):
    mock_detect.return_value = {"libplacebo": True}
    mock_clip = MagicMock()
    mock_clip.format.bits_per_sample = 16
    mock_clip.format.color_family = vs.RGB
    mock_clip.std.SetFrameProps = MagicMock(return_value=mock_clip)
    mock_clip.resize.Point = MagicMock(return_value=mock_clip)

    settings = TonemapSettings(enabled=True, tone_curve=ToneCurve.BT2390, target_nits=203)
    with patch("vapoursynth.core", MagicMock()) as mock_core:
        mock_core.placebo.Tonemap.side_effect = TypeError("libplacebo signature mismatch")

        with pytest.raises(TonemapError, match="Invalid libplacebo Tonemap arguments"):
            apply_tonemap(mock_clip, settings)

        mock_runtime_usable.assert_called_once_with()
        mock_core.placebo.Tonemap.assert_called_once()


@patch("frame_compare.vs.env.detect_plugins")
@patch("frame_compare.vs.tonemap._libplacebo_runtime_usable", return_value=True)
def test_apply_tonemap_passes_src_csp_hint_for_hdr10(mock_runtime_usable, mock_detect):
    mock_detect.return_value = {"libplacebo": True}

    mock_clip = MagicMock()
    mock_clip.format.bits_per_sample = 16
    mock_clip.format.color_family = vs.RGB
    mock_clip.std.SetFrameProps = MagicMock(return_value=mock_clip)
    mock_clip.resize.Point = MagicMock(return_value=mock_clip)

    hdr_metadata = HDRMetadata(
        mastering_display=None,
        max_cll=1000,
        max_fall=400,
        color_primaries=9,
        transfer=16,
        matrix=9,
    )

    settings = TonemapSettings(enabled=True, tone_curve=ToneCurve.BT2390, target_nits=203)

    with patch("vapoursynth.core", MagicMock()) as mock_core:
        apply_tonemap(mock_clip, settings, hdr_metadata=hdr_metadata)

        mock_runtime_usable.assert_called_once_with()
        _, kwargs = mock_core.placebo.Tonemap.call_args
        assert kwargs["src_csp"] == 1
        assert kwargs["dst_csp"] == 0
        assert kwargs["dst_prim"] == 3


@pytest.mark.parametrize(
    ("plugin_present", "reason"),
    [(False, "libplacebo.*missing"), (True, "libplacebo runtime.*unavailable")],
)
def test_apply_tonemap_requires_working_libplacebo(plugin_present: bool, reason: str) -> None:
    with (
        patch("frame_compare.vs.env.detect_plugins", return_value={"libplacebo": plugin_present}),
        patch(
            "frame_compare.vs.tonemap._libplacebo_runtime_usable", return_value=False
        ) as check_runtime,
        patch("frame_compare.vs.tonemap_libplacebo.apply_libplacebo") as mapper,
        pytest.raises(LibplaceboUnavailableError, match=reason) as error,
    ):
        apply_tonemap(MagicMock(), TonemapSettings())

    assert error.value.context.code == "FC-4003"
    assert "frame-compare doctor" in (error.value.context.hint or "")
    assert check_runtime.call_count == int(plugin_present)
    mapper.assert_not_called()
