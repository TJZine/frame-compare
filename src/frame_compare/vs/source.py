"""Video source loading and metadata extraction."""

from __future__ import annotations

import logging
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from frame_compare.utils.cancellation import raise_if_cancelling
from frame_compare.utils.canvas import validate_canvas_size
from frame_compare.vs.env import ensure_vs_environment, require_plugin
from frame_compare.vs.errors import PluginNotFoundError, SourceLoadError
from frame_compare.vs.hdr_probe import hdr_metadata_from_stream
from frame_compare.vs.props import detect_hdr
from frame_compare.vs.source_admission import (
    LWLIBAV_PIXEL_LIMIT_OPTION,
    SourceAdmission,
    admit_source,
)
from frame_compare.vs.source_index_cache import ManagedSourceIndexCache, private_index_directory
from frame_compare.vs.types import SourceInfo

if TYPE_CHECKING:
    import vapoursynth as vs


log = logging.getLogger(__name__)


class _LWLibavSourcePlugin(Protocol):
    def LWLibavSource(
        self,
        path: str,
        **kwargs: int | str,
    ) -> vs.VideoNode: ...


class _VideoNodeWithFps(Protocol):
    fps: Fraction


def load_source(
    path: Path,
    core: vs.Core | None = None,
    *,
    index_cache: ManagedSourceIndexCache | None = None,
    required_index: Path | None = None,
    scan_frame_geometry: bool = False,
    abort_check: Callable[[], None] = raise_if_cancelling,
) -> SourceInfo:
    """Load video source with automatic format detection.

    A required index must reopen under the cache lease without any indexing fallback.

    Raises:
        PluginNotFoundError: If the L-SMASH Works plugin is unavailable (FC-2003).
        SourceLoadError: If the source cannot be loaded or inspected (FC-4015).
    """
    path = Path(path)
    if path.suffix.lower() == ".lwi":
        raise SourceLoadError(path, "an L-SMASH index cannot be used as source media")
    if core is None:
        raise_if_cancelling()
        core = ensure_vs_environment()

    try:
        abort_check()
        admission = admit_source(path, abort_check=abort_check)

        # Propagates PluginNotFoundError (FC-2003) if lsmas missing
        require_plugin(core, "lsmas")

        loader = _resolve_lwlibav_loader(core)

        clip = _load_lwlibav_source(
            loader,
            path=path,
            admission=admission,
            index_cache=index_cache,
            required_index=required_index,
            scan_frame_geometry=scan_frame_geometry,
            abort_check=abort_check,
        )
        abort_check()
        validate_canvas_size(clip.width, clip.height, label="Source video")
        frame = clip.get_frame(0)
        clip_fps = cast(_VideoNodeWithFps, clip).fps
        fps = Fraction(clip_fps.numerator, clip_fps.denominator)
        frame_props = dict(frame.props)
        abort_check()
        is_hdr, hdr_metadata = detect_hdr(
            frame_props, hdr_metadata_from_stream(admission.video_stream)
        )
    except (PluginNotFoundError, SourceLoadError):
        raise
    except Exception as e:
        raise SourceLoadError(path, str(e)) from e

    return SourceInfo(
        clip=clip,
        width=clip.width,
        height=clip.height,
        num_frames=clip.num_frames,
        fps=fps,
        format=clip.format,
        frame_props=frame_props,
        is_hdr=is_hdr,
        hdr_metadata=hdr_metadata,
    )


def _resolve_lwlibav_loader(core: vs.Core) -> _LWLibavSourcePlugin:
    if hasattr(core, "lsmas") and hasattr(core.lsmas, "LWLibavSource"):
        return cast(_LWLibavSourcePlugin, core.lsmas)
    raise PluginNotFoundError("lsmas")


def _load_lwlibav_source(
    loader: _LWLibavSourcePlugin,
    *,
    path: Path,
    admission: SourceAdmission,
    index_cache: ManagedSourceIndexCache | None,
    required_index: Path | None,
    scan_frame_geometry: bool,
    abort_check: Callable[[], None],
) -> vs.VideoNode:
    def open_source(source: Path, cache: int, index: Path) -> vs.VideoNode:
        # L-SMASH interprets a .lwi source argument as an index, overriding cachefile.
        if source.suffix.lower() == ".lwi":
            raise SourceLoadError(path, "an L-SMASH index cannot be used as source media")
        return loader.LWLibavSource(
            str(source), cache=cache, cachefile=str(index), ff_options=LWLIBAV_PIXEL_LIMIT_OPTION
        )

    if required_index is not None:
        if index_cache is None:
            raise SourceLoadError(path, "a required index needs its managed source index cache")
        clip = index_cache.try_open_validated(
            path,
            required_index,
            open_source,
            admission=admission,
            scan_frame_geometry=scan_frame_geometry,
            abort_check=abort_check,
        )
        if clip is None:
            raise SourceLoadError(path, "could not reopen the required managed source index")
        return clip

    if index_cache is not None:
        clip = index_cache.try_load(
            path,
            open_source,
            admission=admission,
            scan_frame_geometry=scan_frame_geometry,
            abort_check=abort_check,
        )
        if clip is not None:
            return clip
        if admission.geometry_probe_token is not None:
            log.warning(
                "Loading %s without the managed L-SMASH index cache; indexing in memory for this run",
                path,
            )
    abort_check()
    if scan_frame_geometry:
        admission.scan(path, abort_check=abort_check)
    with private_index_directory() as directory:
        return open_source(path, 0, directory / "disabled.lwi")
