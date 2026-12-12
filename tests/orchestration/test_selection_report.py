"""Tests for the final frame-selection summary."""

from __future__ import annotations

import pytest

from frame_compare.analysis.types import SelectionBreakdown
from frame_compare.orchestration.selection_report import (
    FinalSelectionReport,
    SelectionCategoryReport,
    build_final_selection_report,
    emit_final_selection_report,
)


def test_build_final_selection_report_derives_count_and_ranges() -> None:
    breakdown = SelectionBreakdown(
        user=(5, 2, 3, 4),
        quantile_dark=(21, 20),
        quantile_bright=(40,),
        motion=(72, 70, 71),
        random=(90, 92),
    )
    assert build_final_selection_report(breakdown=breakdown) == FinalSelectionReport(
        final_count=12,
        categories=(
            SelectionCategoryReport("User", 4, "2-5"),
            SelectionCategoryReport("Dark", 2, "20-21"),
            SelectionCategoryReport("Bright", 1, "40"),
            SelectionCategoryReport("Motion", 3, "70-72"),
            SelectionCategoryReport("Random", 2, "90, 92"),
        ),
    )


def test_emit_final_selection_report_verbose_human_summary(
    capsys: pytest.CaptureFixture[str],
) -> None:
    emit_final_selection_report(
        breakdown=SelectionBreakdown(user=(10, 11), random=(30,)),
        verbose=True,
        json_output=False,
        quiet=False,
        no_color=True,
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    for text in (
        "Final selection",
        "3 aligned frames",
        "User",
        "2 source frames",
        "10-11",
        "Random",
        "1 source frame",
        "30",
    ):
        assert text in captured.err
    for text in ("Dark", "Bright", "Motion", "\x1b["):
        assert text not in captured.err


@pytest.mark.parametrize(
    ("verbose", "json_output", "quiet"),
    [
        (False, False, False),
        (True, False, True),
        (True, True, False),
    ],
    ids=["normal", "quiet", "json"],
)
def test_emit_final_selection_report_is_absent_outside_verbose_human_mode(
    verbose: bool,
    json_output: bool,
    quiet: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    emit_final_selection_report(
        breakdown=SelectionBreakdown(user=(10,)),
        verbose=verbose,
        json_output=json_output,
        quiet=quiet,
        no_color=True,
    )

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
