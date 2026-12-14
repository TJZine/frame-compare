"""Common frame range for accepted source-frame offsets."""

from collections.abc import Sequence


def aligned_frame_ranges(
    reference: range,
    comparisons: Sequence[range],
    offsets: Sequence[int | None],
) -> tuple[range, list[range]] | None:
    """Return source frame ranges after aligning, or None if no shared frame survives.

    An offset is reference minus comparison in original source frames. A clip
    without an accepted offset stays anchored to the start of its base range.
    """
    relative = [
        offset - reference.start + comparison.start if offset is not None else 0
        for comparison, offset in zip(comparisons, offsets, strict=True)
    ]
    if all(offset is None for offset in offsets):
        return reference, list(comparisons)

    baseline = max(0, *relative)
    reference_start = reference.start + baseline
    comparison_starts = [
        comparison.start + baseline - offset
        for comparison, offset in zip(comparisons, relative, strict=True)
    ]
    shared = min(
        reference.stop - reference_start,
        *(
            frames.stop - start
            for frames, start in zip(comparisons, comparison_starts, strict=True)
        ),
    )
    if shared <= 0:
        return None
    return range(reference_start, reference_start + shared), [
        range(start, start + shared) for start in comparison_starts
    ]
