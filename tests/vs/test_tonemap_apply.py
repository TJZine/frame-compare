from typing import cast
from unittest.mock import MagicMock, patch

import pytest
import vapoursynth as vs

from frame_compare.config.schema import ToneCurve
from frame_compare.vs.errors import TonemapError
from frame_compare.vs.tonemap import apply_tonemap
from frame_compare.vs.types import HDRMetadata, TonemapFallbackCause, TonemapResult, TonemapSettings


@patch("frame_compare.vs.env.detect_plugins")
@patch("frame_compare.vs.tonemap._libplacebo_runtime_usable", return_value=True)
@patch("frame_compare.vs.tonemap_libplacebo.apply_libplacebo")
@patch("frame_compare.vs.tonemap_fallback.fallback_tonemap")
def test_apply_tonemap_uses_libplacebo_when_available(
    mock_fallback, mock_libplacebo, mock_runtime_usable, mock_detect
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
        mock_fallback.assert_not_called()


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


@patch("frame_compare.vs.env.detect_plugins")
@patch("frame_compare.vs.tonemap_libplacebo.apply_libplacebo")
@patch("frame_compare.vs.tonemap_fallback.fallback_tonemap")
def test_apply_tonemap_uses_fallback_when_libplacebo_missing(
    mock_fallback, mock_libplacebo, mock_detect
):
    mock_detect.return_value = {"libplacebo": False}
    mock_clip = MagicMock()

    settings = TonemapSettings(enabled=True)

    apply_tonemap(mock_clip, settings)

    mock_fallback.assert_called_once_with(
        mock_clip, settings, None, cause=TonemapFallbackCause.PLUGIN_UNAVAILABLE
    )
    mock_libplacebo.assert_not_called()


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
def test_apply_tonemap_detects_metadata_when_missing_libplacebo(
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
@patch("frame_compare.vs.tonemap_fallback.fallback_tonemap")
def test_apply_tonemap_typeerror_is_fatal_without_retry_or_fallback(
    mock_fallback, mock_runtime_usable, mock_detect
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
        mock_fallback.assert_not_called()


@patch("frame_compare.vs.env.detect_plugins")
def test_apply_tonemap_rejects_non_positive_target_nits_for_fallback_path(mock_detect):
    mock_detect.return_value = {"libplacebo": False}
    mock_clip = MagicMock()
    settings = TonemapSettings(enabled=True, tone_curve=ToneCurve.REINHARD, target_nits=-5)

    with pytest.raises(TonemapError, match="target_nits must be > 0"):
        apply_tonemap(mock_clip, settings)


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


@pytest.mark.parametrize("case", ["metadata_missing", "runtime_failure", "runtime_unusable"])
def test_apply_tonemap_fallback_cases(case: str) -> None:
    clip = MagicMock()
    fallback_result = MagicMock()
    with patch(
        "frame_compare.vs.env.detect_plugins",
        return_value={"libplacebo": case != "metadata_missing"},
    ):
        if case == "metadata_missing":
            clip.format.id = vs.RGBS
            clip.std.Expr.return_value = fallback_result
            metadata = MagicMock(max_cll=5678)
            with patch(
                "frame_compare.vs.tonemap_conversion.detect_hdr", return_value=(True, metadata)
            ) as detect_hdr:
                result = apply_tonemap(
                    clip,
                    TonemapSettings(enabled=True, tone_curve=ToneCurve.REINHARD),
                    hdr_metadata=None,
                )
            detect_hdr.assert_called_once()
            clip.std.Expr.assert_called_once()
        else:
            settings = TonemapSettings(enabled=True)
            with (
                patch(
                    "frame_compare.vs.tonemap._libplacebo_runtime_usable",
                    return_value=case == "runtime_failure",
                ) as runtime_usable,
                patch(
                    "frame_compare.vs.tonemap_libplacebo.apply_libplacebo",
                    return_value=TonemapFallbackCause.RUNTIME_CALL_FAILED,
                ) as libplacebo,
                patch(
                    "frame_compare.vs.tonemap_fallback.fallback_tonemap",
                    return_value=fallback_result,
                ) as fallback,
            ):
                result = apply_tonemap(clip, settings)
            runtime_usable.assert_called_once_with()
            if case == "runtime_failure":
                libplacebo.assert_called_once()
                fallback.assert_called_once()
            else:
                libplacebo.assert_not_called()
                fallback.assert_called_once_with(
                    clip, settings, None, cause=TonemapFallbackCause.RUNTIME_UNUSABLE
                )
    if case == "metadata_missing":
        assert result.clip is fallback_result
        assert result.applied is not None
        assert result.applied.transform.source_peak.nits == 5678
    else:
        assert result is fallback_result


@pytest.mark.parametrize("cause", list(TonemapFallbackCause))
def test_dispatch_retains_actual_fallback_cause_and_resolved_peak(
    cause: TonemapFallbackCause,
) -> None:
    from frame_compare.vs.types import FallbackTonemap

    clip = MagicMock()
    clip.format.id = vs.RGBS
    clip.std.Expr.return_value = clip
    clip.get_frame.return_value.props = {"_Matrix": 0, "_Transfer": 16, "_Primaries": 9}
    metadata = HDRMetadata(None, 609, None, 9, 16, 0)
    with (
        patch(
            "frame_compare.vs.env.detect_plugins",
            return_value={"libplacebo": cause != TonemapFallbackCause.PLUGIN_UNAVAILABLE},
        ),
        patch(
            "frame_compare.vs.tonemap._libplacebo_runtime_usable",
            return_value=cause != TonemapFallbackCause.RUNTIME_UNUSABLE,
        ),
        patch(
            "frame_compare.vs.tonemap_libplacebo.apply_libplacebo",
            return_value=TonemapFallbackCause.RUNTIME_CALL_FAILED,
        ),
    ):
        result = apply_tonemap(clip, TonemapSettings(target_nits=203), metadata)
    assert result.clip is clip
    assert result.applied is not None
    assert isinstance(result.applied.transform, FallbackTonemap)
    assert result.applied.transform.cause == cause
    assert result.applied.transform.source_peak.nits == 609
    assert result.applied.transform.source_peak.origin == "max_cll"
