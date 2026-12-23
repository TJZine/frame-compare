"""M3: cache reuse, bypass, corruption refusal and repair, and persisted history."""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.e2e.harness import ArtifactStep, CommandResult, Workspace, render_summary, run_command


@pytest.mark.e2e
@pytest.mark.vs_required
def test_media_cache_lifecycle(
    media_gate: None,
    media_files: dict[str, Path],
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
    record: Callable[..., None],
) -> None:
    root = workspace(
        {
            "analysis": {
                "random_frame_count": 0,
                "dark_frame_count": 1,
                "bright_frame_count": 1,
                "min_window_seconds": 0,
            },
            "audio_alignment": {"enable": False},
            "sources": {"reference": "reference.mkv"},
            "screenshots": {"overlay_mode": "none", "active_rect_detection": "provided"},
        }
    )
    for name in ("reference.mkv", "comparison.mkv"):
        shutil.copy2(media_files["sdr"], root.input_dir / name)
    base_arguments = ["run", "--json", "--skip-metadata", "--no-upload", "--root", str(root.root)]
    steps: list[ArtifactStep] = []
    # Cache Mode Semantics and History Command Contract.
    expected_history: list[list[str | bool]] = []
    expected = {
        "runs": [
            {"exit_code": 0, "metrics_cache_status": "miss", "frames": [1, 10]},
            {"exit_code": 0, "metrics_cache_status": "hit", "frames": [1, 10]},
            {"exit_code": 0, "metrics_cache_status": "hit", "frames": [0, 11]},
            {"exit_code": 0, "metrics_cache_status": "miss", "frames": [1, 10]},
            {"exit_code": 0, "metrics_cache_status": "miss", "frames": [1, 10]},
            {"exit_code": 0, "metrics_cache_status": "hit", "frames": [1, 10]},
        ],
        "corrupted": {
            "exit_code": 5,
            "error_code": "FC-4006",
            "error_name": "CACHE_CORRUPTION",
            "no_new_run_folder": True,
        },
        "history": expected_history,
    }
    runs = []
    run_names: list[str] = []
    run_dir = None

    def record_render(result: CommandResult) -> Path:
        rendered, rendered_dir, report = render_summary(result)
        run_names.append(rendered_dir.name)
        runs.append(
            {
                "exit_code": result.exit_code,
                "metrics_cache_status": rendered["metrics_cache_status"],
                "frames": [frame["number"] for frame in report["frames"]],
            }
        )
        return rendered_dir

    original = root.config_path.read_text(encoding="utf-8")
    for flags in ([], [], ["--from-cache-only"], ["--no-cache"]):
        # Changing only selection policy must reuse the same raw measurements.
        if flags == ["--from-cache-only"]:
            root.config_path.write_text(
                original.replace("[analysis]", '[analysis]\nframe_filter = "off"'), encoding="utf-8"
            )
        elif flags == ["--no-cache"]:
            root.config_path.write_text(original, encoding="utf-8")
        arguments = [*base_arguments, *flags]
        result = run_cli(root.root, arguments, timeout=60)
        steps.append((arguments, result))
        if result.exit_code != 0:
            runs.append(
                {
                    "exit_code": result.exit_code,
                    "metrics_cache_status": None,
                    "frames": [],
                }
            )
            record(
                "M3-cache",
                root,
                steps,
                {
                    "runs": runs,
                    "corrupted": {
                        "exit_code": None,
                        "error_code": None,
                        "error_name": None,
                        "no_new_run_folder": None,
                    },
                    "history": [],
                },
                expected,
                run_dir,
            )
            return
        run_dir = record_render(result)
    cache_files = list((root.generated_dir / "cache" / "analysis").glob("*.compframes"))
    assert len(cache_files) == 1
    # Preserve the version while truncating the JSON payload.
    cache_file = cache_files[0]
    content = cache_file.read_bytes()
    cache_file.write_bytes(content[: len(content) // 2])
    before = sorted(
        path.name for path in root.generated_dir.iterdir() if path.is_dir() and path.name != "cache"
    )
    arguments = [*base_arguments, "--from-cache-only"]
    corrupted = run_cli(root.root, arguments, timeout=60)
    steps.append((arguments, corrupted))
    error = json.loads(corrupted.stdout)["error"]
    after = sorted(
        path.name for path in root.generated_dir.iterdir() if path.is_dir() and path.name != "cache"
    )
    repaired = run_cli(root.root, base_arguments, timeout=60)
    steps.append((base_arguments, repaired))
    record_render(repaired)
    assert cache_file.read_bytes() == content

    warm = run_cli(root.root, base_arguments, timeout=60)
    steps.append((base_arguments, warm))
    run_dir = record_render(warm)
    assert len(set(run_names)) == 6
    expected_history.extend([name, "completed", True] for name in sorted(run_names))

    arguments = ["history", "list", "--json", "--root", str(root.root)]
    history = run_cli(root.root, arguments, timeout=30)
    steps.append((arguments, history))
    assert history.exit_code == 0, history.stderr
    summary = {
        "runs": runs,
        "corrupted": {
            "exit_code": corrupted.exit_code,
            "error_code": error["code"],
            "error_name": error["name"],
            "no_new_run_folder": before == after,
        },
        "history": sorted(
            [entry["name"], entry["status"], entry["report_available"]]
            for entry in json.loads(history.stdout)["runs"]
        ),
    }
    record("M3-cache", root, steps, summary, expected, run_dir)


@pytest.mark.e2e
@pytest.mark.vs_required
def test_benchmark_reads_prepared_probe_cache(
    media_files: dict[str, Path],
    run_cli: Callable[..., CommandResult],
    workspace: Callable[..., Workspace],
) -> None:
    root = workspace(
        {
            "analysis": {"random_frame_count": 1, "min_window_seconds": 0},
            "audio_alignment": {"enable": False},
            "sources": {
                "reference": "reference.mkv",
                "overrides": {
                    "comparison.mkv": {"effective_fps": "5/1"},
                    "reference.mkv": {
                        "trim_start_frames": 2,
                        "trim_end_frames": 1,
                        "effective_fps": "5/1",
                    },
                },
            },
            "screenshots": {"active_rect_detection": "aspect_ratio"},
        }
    )
    sources = [root.input_dir / name for name in ("comparison.mkv", "reference.mkv")]
    for source in sources:
        shutil.copy2(media_files["sdr"], source)
    prepare = run_cli(
        root.root,
        ["run", "--root", str(root.root), "--json", "--skip-metadata", "--no-upload"],
        timeout=60,
    )
    assert prepare.exit_code == 0, (prepare.stdout, prepare.stderr)

    benchmark = Path(__file__).resolve().parents[2] / "tools" / "benchmark_analysis_tiers.py"
    arguments = [
        str(benchmark),
        "--root",
        str(root.root),
        "--output",
        "benchmark.json",
        "--repetitions",
        "1",
        "--skip-decode-baseline",
        "--no-progress",
        "--selection-domain",
        "fixed-window-test",
        *(str(path) for path in sources),
    ]
    completed = run_command(
        Path(sys.executable), root.root, [*arguments, "--window-end-exclusive", "9"], timeout=60
    )
    assert completed.exit_code == 0, completed.stderr
    report = json.loads((root.root / "benchmark.json").read_text())
    assert report["config"]["analysis_source_path"] == sources[1].as_posix()
    assert report["config"]["effective_fps"] == "5"
    assert report["config"]["selection_window"] == {"start_frame": 2, "end_frame_exclusive": 11}
    assert report["quality"]["metadata"]["source_frame_count"] == 12

    too_long = run_command(
        Path(sys.executable), root.root, [*arguments, "--window-end-exclusive", "10"], timeout=30
    )
    assert too_long.exit_code != 0
    assert "exceeds the selected prepared analysis frame count (9)" in too_long.stderr
