"""HDR tonemapping module."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from frame_compare.utils.cancellation import raise_if_cancelling
from frame_compare.vs import (
    env,
    tonemap_conversion,
    tonemap_fallback,
    tonemap_libplacebo,
    tonemap_runtime,
)
from frame_compare.vs.tonemap_presets import get_preset_settings
from frame_compare.vs.types import HDRMetadata, TonemapFallbackCause, TonemapResult, TonemapSettings

if TYPE_CHECKING:
    import vapoursynth as vs

_LIBPLACEBO_RUNTIME_STATE = tonemap_runtime.LibplaceboRuntimeState()
_NATIVE_STILL_RUNTIME_STATE = tonemap_runtime.LibplaceboRuntimeState()


def _libplacebo_runtime_usable() -> bool:
    """Return whether libplacebo is safe to call in this process."""
    return tonemap_runtime.libplacebo_runtime_usable(
        _LIBPLACEBO_RUNTIME_STATE,
        tonemap_runtime.probe_libplacebo_runtime,
    )


def apply_tonemap(
    clip: vs.VideoNode,
    settings: TonemapSettings,
    hdr_metadata: HDRMetadata | None = None,
    *,
    still_image: bool = False,
) -> TonemapResult:
    """Apply HDR to SDR tonemapping."""
    if not settings.enabled:
        return TonemapResult(clip, None)
    raise_if_cancelling()
    tonemap_conversion.validate_target_nits(settings)
    experimental_stills = tonemap_runtime.experimental_native_stills_enabled()

    import vapoursynth as vs

    core = vs.core

    plugins = env.detect_plugins(core)

    raise_if_cancelling()
    if not plugins.get("libplacebo", False):
        cause = TonemapFallbackCause.PLUGIN_UNAVAILABLE
    elif not _libplacebo_runtime_usable():
        cause = TonemapFallbackCause.RUNTIME_UNUSABLE
    else:
        raise_if_cancelling()
        verified_identity = None
        if experimental_stills and still_image and settings.dynamic_peak_detection:
            identity = tonemap_runtime.experimental_native_still_plugin(core)
            if identity is not None and tonemap_runtime.cached_libplacebo_runtime_probe(
                _NATIVE_STILL_RUNTIME_STATE,
                partial(tonemap_runtime.probe_libplacebo_runtime, plugin_identity=identity),
                plugin_identity=identity,
            ):
                verified_identity = identity
            raise_if_cancelling()
        result = tonemap_libplacebo.apply_libplacebo(
            clip,
            settings,
            core,
            hdr_metadata,
            still_image=still_image,
            verified_identity=verified_identity,
        )
        if isinstance(result, TonemapResult):
            return result
        cause = result
    raise_if_cancelling()
    return tonemap_fallback.fallback_tonemap(clip, settings, hdr_metadata, cause=cause)


__all__ = [
    "apply_tonemap",
    "get_preset_settings",
]
