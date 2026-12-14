"""Frame categories shared by screenshot overlays and report display."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from frame_compare.analysis.types import SelectionCategory
from frame_compare.orchestration.context import RunContext

SELECTION_LABELS: dict[SelectionCategory, str] = {
    "user": "User",
    "quantile_dark": "Dark",
    "quantile_bright": "Bright",
    "motion": "Motion",
    "random": "Random",
}


@dataclass(frozen=True, slots=True)
class SelectionRow:
    frame: int
    category: SelectionCategory | None

    @property
    def label(self) -> str | None:
        return SELECTION_LABELS[self.category] if self.category is not None else None


def selection_rows(ctx: RunContext, *, frames: Sequence[int]) -> list[SelectionRow]:
    categories: dict[int, SelectionCategory] = {
        frame: category
        for category, sources in ctx.selection.breakdown.categories()
        for frame in sources
    }
    start = ctx.reference.trim.trim_start_frames
    return [SelectionRow(frame, categories.get(start + frame)) for frame in frames]
