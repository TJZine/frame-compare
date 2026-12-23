"""A compact spatial contrast measure for automatic screenshot selection."""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, cast

from frame_compare.vs.props import props_indicate_limited_range

if TYPE_CHECKING:
    import numpy as np
    import vapoursynth as vs
    from numpy.typing import NDArray


# Update the bounded_grid_luma_contrast_v1 operation in metric_identity.py
# when changing these parameters.
_GRID_ROWS = 18
_GRID_COLUMNS = 32
_LIMITED_BLACK_LUMA_8BIT = 20
_FULL_BLACK_LUMA_8BIT = 4
_LIMITED_WHITE_LUMA_8BIT = 230
_FULL_WHITE_LUMA_8BIT = 251
_BLANK_OUTLIER_DIVISOR = 40  # Allow one outlier per 40 samples (2.5%).
_EDGE_CAP_LUMA_8BIT = 32
_DETAIL_POINTS_PER_LUMA_LEVEL = 8
_MAX_DETAIL_POINTS = 255
_MAX_LUMA_8BIT = 255


@lru_cache(maxsize=8)
def _sample_grid(height: int, width: int) -> tuple[NDArray[np.intp], NDArray[np.intp]]:
    """Stagger neighboring samples to avoid repeatedly hitting the same stripe."""
    import numpy as np

    rows, columns = min(height, _GRID_ROWS), min(width, _GRID_COLUMNS)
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
        grid *= _MAX_LUMA_8BIT
    else:
        grid *= 1 / 2 ** (bits - 8)

    # Allow codec noise and small isolated marks such as hardcoded subtitles.
    # Untagged YUV can use studio black/white even after extracting the Y plane.
    limited = props_indicate_limited_range(picture.props) is not False
    allowance = grid.size // _BLANK_OUTLIER_DIVISOR
    black = _LIMITED_BLACK_LUMA_8BIT if limited else _FULL_BLACK_LUMA_8BIT
    white = _LIMITED_WHITE_LUMA_8BIT if limited else _FULL_WHITE_LUMA_8BIT
    if np.count_nonzero(grid > black) <= allowance or np.count_nonzero(grid < white) <= allowance:
        return 0

    # Cap each edge's contribution so a handful of sharp outlines cannot
    # outweigh detail spread throughout the picture. Count both orientations.
    horizontal = np.abs(grid[:, 1:] - grid[:, :-1])
    vertical = np.abs(grid[1:] - grid[:-1])
    contrast = (
        np.minimum(horizontal, _EDGE_CAP_LUMA_8BIT).sum()
        + np.minimum(vertical, _EDGE_CAP_LUMA_8BIT).sum()
    )
    edges = horizontal.size + vertical.size
    points = round(float(contrast) * _DETAIL_POINTS_PER_LUMA_LEVEL / max(1, edges))
    return max(1, min(_MAX_DETAIL_POINTS, points))
