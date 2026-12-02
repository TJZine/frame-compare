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
    """Check generic libplacebo runtime safety."""
    return tonemap_runtime.libplacebo_runtime_usable(
        _LIBPLACEBO_RUNTIME_STATE,
        tonemap_runtime.probe_libplacebo_runtime,
    )


def _libplacebo_runtime_admission(
    core: vs.Core, *, experimental_stills: bool, quality_still: bool = False
) -> tuple[bool, tonemap_runtime.LibplaceboPluginIdentity | None]:
    """Return backend admission and the verified identity for independent stills."""
    identity = (
        tonemap_runtime.experimental_native_still_plugin(core) if experimental_stills else None
    )
    if identity is None:
        return _libplacebo_runtime_usable(), None

    override = tonemap_runtime.libplacebo_runtime_override()
    if override is not None and (not override or not quality_still):
        return override, None

    verified = tonemap_runtime.cached_libplacebo_runtime_probe(
        _NATIVE_STILL_RUNTIME_STATE,
        partial(tonemap_runtime.probe_libplacebo_runtime, plugin_identity=identity),
        plugin_identity=identity,
    )
    return override is True or verified, identity if verified else None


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
    else:
        usable, verified_identity = _libplacebo_runtime_admission(
            core,
            experimental_stills=experimental_stills,
            quality_still=still_image and settings.dynamic_peak_detection,
        )
        raise_if_cancelling()
        if usable:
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
        else:
            cause = TonemapFallbackCause.RUNTIME_UNUSABLE
    raise_if_cancelling()
    return tonemap_fallback.fallback_tonemap(clip, settings, hdr_metadata, cause=cause)


__all__ = [
    "apply_tonemap",
    "get_preset_settings",
]
