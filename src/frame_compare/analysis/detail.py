"""A compact spatial contrast measure for automatic screenshot selection."""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, cast

from frame_compare.vs.props import props_indicate_limited_range

if TYPE_CHECKING:
    import numpy as np
    import vapoursynth as vs
    from numpy.typing import NDArray


@lru_cache(maxsize=8)
def _sample_grid(height: int, width: int) -> tuple[NDArray[np.intp], NDArray[np.intp]]:
    """Stagger neighboring samples to avoid repeatedly hitting the same stripe."""
    import numpy as np

    rows, columns = min(height, 18), min(width, 32)
    y, x = np.indices((rows, columns), dtype=np.intp)
    # Alternate between quarter and three-quarter positions within each cell.
    offset = 1 + 2 * ((x + y) % 2)
    return (4 * y + offset) * height // (4 * rows), (4 * x + offset) * width // (4 * columns)


def detail_score(frame: object, bits: int) -> int:
    """Reserve zero for black/white, then score local luma variation from 1 to 255.

    Sample the active PlaneStats frame directly. Only the small grid is converted
    to float, so the extra work stays bounded even on high-bit-depth UHD sources.
    """
    import numpy as np

    picture = cast("vs.VideoFrame", frame)
    plane = np.asarray(picture[0])
    grid = plane[_sample_grid(*plane.shape)].astype(np.float32)
    if plane.dtype.kind == "f":
        grid *= 255
    elif bits != 8:
        grid *= 255 / ((1 << bits) - 1)

    # Allow codec noise and small isolated marks such as hardcoded subtitles.
    # Untagged YUV can use studio black/white even after extracting the Y plane.
    limited = props_indicate_limited_range(picture.props) is not False
    allowance = grid.size // 40
    if (
        np.count_nonzero(grid > (20 if limited else 4)) <= allowance
        or np.count_nonzero(grid < (230 if limited else 251)) <= allowance
    ):
        return 0

    # Cap each edge's contribution so a handful of sharp outlines cannot
    # outweigh detail spread throughout the picture. Count both orientations.
    horizontal = np.abs(grid[:, 1:] - grid[:, :-1])
    vertical = np.abs(grid[1:] - grid[:-1])
    contrast = np.minimum(horizontal, 32).sum() + np.minimum(vertical, 32).sum()
    edges = horizontal.size + vertical.size
    return max(1, min(255, round(float(contrast) * 8 / max(1, edges))))
