"""M5/M6: computed alignment either applies a verified delay or leaves frames alone."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest

from tests.e2e.harness import CommandResult, Workspace, decode_frame_number, render_summary


@pytest.mark.e2e
@pytest.mark.vs_required
@pytest.mark.parametrize(
    "comparison",
    ["delayed", "unrelated", "video-only"],
    ids=["M5-applied", "M6-refused", "mixed-audio"],
)
def test_media_audio_alignment(
    media_gate: None,
    media_files: dict[str, Path],
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
    record: Callable[..., None],
    comparison: str,
) -> None:
    root = workspace(
        {
            "analysis": {"random_frame_count": 0, "user_frames": [16, 40, 72]},
            "sources": {"reference": "reference.mkv"},
            "screenshots": {"overlay_mode": "none", "active_rect_detection": "provided"},
            "audio_alignment": {"max_offset_seconds": 1},
        }
    )
    shutil.copy2(media_files["numbered"], root.input_dir / "reference.mkv")
    shutil.copy2(
        media_files["delayed" if comparison == "video-only" else comparison],
        root.input_dir / "comparison.mkv",
    )
    if comparison == "video-only":
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(media_files["numbered"]),
                "-map",
                "0:v:0",
                "-c",
                "copy",
                str(root.input_dir / "video-only.mkv"),
            ],
            check=True,
            timeout=20,
        )
    arguments = ["run", "--json", "--skip-metadata", "--no-upload", "--root", str(root.root)]
    result = run_cli(root.root, arguments, timeout=90)
    rendered, run_dir, report = render_summary(result)
    summary: dict[str, Any] = {
        "exit_code": result.exit_code,
        "status": rendered["status"],
        "source_frame_deltas": [
            frame["images"][1]["source_frame"] - frame["images"][0]["source_frame"]
            for frame in report["frames"]
        ],
        "pattern_ids": [
            [decode_frame_number(run_dir / unquote(image["src"])) for image in frame["images"]]
            for frame in report["frames"]
        ],
    }
    if comparison != "delayed":
        events = []
        for line in result.stderr.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("event") == "audio_alignment_requires_review":
                events.append(event)
        assert len(events) == 1, result.stderr
        summary["reason"] = events[0]["reason"]
        summary["decision_state"] = events[0]["decision_state"]
    # Config-Only Audio Alignment Surface: only trusted audio/video applies trims.
    if comparison != "unrelated":
        expected = {
            "exit_code": 0,
            "status": "completed_with_warnings" if comparison == "video-only" else "completed",
            "source_frame_deltas": [4, 4, 4],
            "pattern_ids": [
                [frame] * (3 if comparison == "video-only" else 2) for frame in (16, 40, 72)
            ],
        }
        scenario = (
            "alignment-with-missing-audio" if comparison == "video-only" else "M5-alignment-applied"
        )
        if comparison == "video-only":
            expected.update(reason="no_comparison_audio_stream", decision_state="unavailable")
    else:
        expected = {
            "exit_code": 0,
            "status": "completed_with_warnings",
            "source_frame_deltas": [0, 0, 0],
            "pattern_ids": [[16, 16], [40, 40], [72, 72]],
            "reason": "no_single_offset",
            "decision_state": "provisional",
        }
        scenario = "M6-alignment-refused"
    record(scenario, root, [(arguments, result)], summary, expected, run_dir)


@pytest.mark.e2e
@pytest.mark.vs_required
def test_accepted_offset_without_selectable_frames_stops_before_render(
    media_gate: None,
    media_files: dict[str, Path],
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
) -> None:
    root = workspace(
        {
            "analysis": {"random_frame_count": 0, "user_frames": [0]},
            "sources": {"reference": "reference.mkv"},
            "screenshots": {"active_rect_detection": "provided"},
            "audio_alignment": {"max_offset_seconds": 1},
        }
    )
    shutil.copy2(media_files["delayed"], root.input_dir / "reference.mkv")
    shutil.copy2(media_files["numbered"], root.input_dir / "comparison.mkv")

    result = run_cli(root.root, ["run", "--json", "--root", str(root.root)], timeout=90)

    assert result.exit_code != 0
    assert (
        "No selected frames remain after alignment."
        in json.loads(result.stdout)["error"]["message"]
    )
    (diagnostic,) = root.generated_dir.glob("*/alignment_diagnostics/*.json")
    assert (
        json.loads(diagnostic.read_text(encoding="utf-8"))["final_resolution"]["frame_offset"] == 4
    )
    assert not list(root.generated_dir.glob("*/screenshots/*.png"))
