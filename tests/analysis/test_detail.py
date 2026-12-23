"""Content checks on native-range luma planes without a decoder dependency."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pytest
from numpy.typing import NDArray

from frame_compare.analysis.detail import detail_score


@dataclass
class _GrayFrame:
    plane: NDArray[Any]
    props: dict[str, int]

    def __getitem__(self, index: int) -> memoryview:
        assert index == 0
        return memoryview(self.plane)


@pytest.mark.parametrize(
    ("value", "bits", "props"),
    [
        (16, 8, {"_Range": 0}),
        (235, 8, {}),
        (64, 10, {"_ColorRange": 1}),
        (940, 10, {"_Range": 0}),
        (0, 16, {"_Range": 1}),
        (65535, 16, {"_Range": 1}),
        (1.0, 32, {"_Range": 1}),
    ],
)
def test_blank_fields_tolerate_isolated_marks(
    value: int | float, bits: int, props: dict[str, int]
) -> None:
    dtype = np.float32 if bits == 32 else np.uint8 if bits == 8 else np.uint16
    plane = np.full((72, 128), value, dtype=dtype)
    plane[60:64, 48:80] = 0 if value else 255
    assert detail_score(_GrayFrame(plane, props), bits) == 0


@pytest.mark.parametrize("bits", [8, 10, 16])
def test_limited_range_near_white_is_blank_at_every_integer_depth(bits: int) -> None:
    dtype = np.uint8 if bits == 8 else np.uint16
    codes = np.array([230, 235], dtype=dtype) << (bits - 8)
    # One-pixel stripes on the 32 by 18 sampling grid exercise both codes.
    plane = np.tile(codes, (18, 16))

    assert detail_score(_GrayFrame(plane, {"_Range": 0}), bits) == 0


def test_full_range_and_low_detail_are_distinct_from_blank() -> None:
    flat = np.full((72, 128), 16, dtype=np.uint8)
    assert detail_score(_GrayFrame(flat, {"_Range": 1}), 8) > 0
    flat[:] = 128
    flat[::3] += 1
    assert 0 < detail_score(_GrayFrame(flat, {}), 8) < 18
    assert detail_score(_GrayFrame(flat[:1, :1], {}), 8) == 1


@pytest.mark.parametrize("background", [16, 202])
def test_shadow_and_highlight_detail_survive_in_both_directions(background: int) -> None:
    plane = np.full((72, 144), background, dtype=np.uint8)
    # Non-contiguous rows model a cropped picture with a larger decoder stride.
    plane = plane[:, :128]
    plane[:, :48] += np.tile(np.repeat([0, 32], 4), 6).astype(np.uint8)
    for view in (plane, plane.T):
        assert detail_score(_GrayFrame(view, {"_Range": 0}), 8) >= 40
        assert detail_score(_GrayFrame(view.astype(np.float32) / 255, {}), 32) >= 40
