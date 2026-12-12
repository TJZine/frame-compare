from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from pytest import MonkeyPatch
from typer.testing import Result

from frame_compare.cli.entry import app
from frame_compare.cli.errors import ExitCode

from .cli_helpers import MINIMAL_CONFIG, isolated_cli_filesystem, runner


def _write_workspace(root: Path, *, config_suffix: str = "") -> Path:
    config_dir = root / "config"
    config_dir.mkdir(parents=True)
    config_path = config_dir / "config.toml"
    config_path.write_text(MINIMAL_CONFIG + config_suffix, encoding="utf-8")
    return config_path


def _invoke(root: Path, config_path: Path, *args: str) -> Result:
    return runner.invoke(
        app,
        [
            "run",
            "--root",
            str(root),
            "--config",
            str(config_path.relative_to(root)),
            "--dry-run",
            *args,
        ],
    )


def _unexpected(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("runtime boundary must not be reached by --dry-run")


def test_run_dry_run_json_has_exact_allowlisted_shape_and_no_secrets(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        "frame_compare.cli.run_command.build_run_request_from_cli",
        _unexpected,
    )
    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _unexpected)

    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_workspace(
            root,
            config_suffix="""
[sources]
reference = "Zulu.mp4"

[analysis]
user_frames = [7, 9]
random_frame_count = 3
dark_frame_count = 1
bright_frame_count = 0
motion_frame_count = 2
random_seed = 99
performance_mode = "performance"

[slowpics]
auto_upload = true
visibility = "unlisted"
webhook_url = "https://secret.invalid/sentinel-token"

[tmdb]
api_key = "sentinel-api-key"
""",
        )
        input_dir = root / "comparison_videos"
        input_dir.mkdir()
        for name in ("Zulu.mp4", "alpha.MKV", "ignored.txt"):
            (input_dir / name).write_bytes(b"")
        resolved_input = input_dir.resolve()

        result = _invoke(root, config_path, "--json")

    assert result.exit_code == 0
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert payload == {
        "checks_not_performed": [
            "doctor",
            "ffprobe_or_ffmpeg",
            "media_probe",
            "analysis",
            "alignment",
            "cache_reads_or_writes",
            "run_folder_reservation_or_metadata_writes",
            "render_or_report_generation",
            "network_publishing_or_metadata",
            "browser_clipboard_or_vsview",
        ],
        "dry_run": True,
        "input": {
            "resolved_directory": str(resolved_input),
            "source_filenames": ["alpha.MKV", "Zulu.mp4"],
        },
        "outputs": {
            "report": True,
            "report_auto_open_configured": True,
            "run_folders": True,
            "screenshots": True,
        },
        "publishing": {
            "copy_url_to_clipboard_configured": True,
            "create_url_shortcut_configured": True,
            "open_in_browser_configured": True,
            "slowpics_upload": True,
            "slowpics_visibility": "unlisted",
            "webhook_configured": True,
        },
        "reference": {
            "configured_selector": "Zulu.mp4",
            "resolved_filename": "Zulu.mp4",
        },
        "runtime_facts": {
            "clip_metadata": {
                "reason": "requires media probing",
                "status": "unknown",
                "value": None,
            },
            "final_selected_frames": {
                "reason": "requires media probing and runtime frame selection",
                "status": "unknown",
                "value": None,
            },
            "output_dimensions": {
                "reason": "requires media probing and render planning",
                "status": "unknown",
                "value": None,
            },
            "run_folder_name": {
                "reason": "resolved during run-folder reservation",
                "status": "unknown",
                "value": None,
            },
        },
        "selection": {
            "analysis_metrics_required": True,
            "analysis_performance_mode": "performance",
            "bright_frame_count": 0,
            "dark_frame_count": 1,
            "motion_frame_count": 2,
            "random_frame_count": 3,
            "random_seed": 99,
            "requested_user_frames": [7, 9],
            "strategy": ["user", "random", "dark", "motion"],
        },
    }
    assert "sentinel-api-key" not in result.stdout
    assert "sentinel-token" not in result.stdout
    assert "secret.invalid" not in result.stdout


@pytest.mark.parametrize(
    ("names", "quiet"),
    [
        (("source.mkv",), False),
        (("source.mkv",), True),
        (("reference.mkv", "comparison.mkv"), True),
    ],
    ids=["normal-one", "quiet-one", "quiet-two"],
)
def test_run_dry_run_source_count_and_quiet_semantics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, names: tuple[str, ...], quiet: bool
) -> None:
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_workspace(root)
        input_dir = root / "comparison_videos"
        input_dir.mkdir()
        for name in names:
            (input_dir / name).write_bytes(b"")
        result = _invoke(root, config_path, *(["--quiet"] if quiet else []))
    assert result.exit_code == 0
    assert result.stderr == ""
    if quiet:
        if len(names) == 1:
            assert "Dry run: 1 source file; no side effects performed." in result.stdout
            assert "source files" not in result.stdout
        else:
            assert "Dry run: 2 source files; no side effects performed." in result.stdout
    else:
        assert "No side effects:" in result.stdout
        for section in (
            "Will use",
            "Would create in a real run",
            "Publishing after success",
            "Unknown until execution",
            "Not performed by dry-run",
        ):
            assert section in result.stdout
        assert "source.mkv" in result.stdout
        assert "ffprobe_or_ffmpeg" not in result.stdout
        assert "runtime readiness checks" in result.stdout
        assert "Input directory: comparison_videos" in result.stdout


@pytest.mark.parametrize("columns", ["80", "240"])
def test_run_dry_run_human_reports_workspace_root_input_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    columns: str,
) -> None:
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", columns)
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace with enough spaces to force a line break")
        config_path = _write_workspace(root)
        config_path.write_text(
            MINIMAL_CONFIG.replace(
                'input_dir = "comparison_videos"',
                'input_dir = "."',
            ),
            encoding="utf-8",
        )
        (root / "source.mkv").write_bytes(b"")
        resolved_root = root.resolve()

        result = _invoke(root, config_path)

    assert result.exit_code == 0
    assert "Input directory: .\n" in result.stdout
    assert any(str(resolved_root) in line for line in result.stdout.splitlines())


def test_run_dry_run_preserves_quoted_windows_selector_in_human_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    selector = r"C:\A Long Project Name With Spaces\reference.mkv"
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "80")
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_workspace(
            root, config_suffix=f"\n[sources]\nreference = '{selector}'\n"
        )
        input_dir = root / "comparison_videos"
        input_dir.mkdir()
        (input_dir / "source.mkv").touch()
        result = _invoke(root, config_path, "--skip-metadata", "--no-upload")

    assert result.exit_code == int(ExitCode.INPUT_ERROR)
    assert f"\n{selector!r} " in result.stderr
    assert all(len(line) <= 80 for line in result.stderr.splitlines())


@pytest.mark.skipif(os.name != "nt", reason="Windows path separators")
def test_run_dry_run_keeps_bracketed_windows_path_at_narrow_width(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "20")
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("library") / "[BD]" / "Episode 01"
        config_path = _write_workspace(root)
        input_dir = root / "comparison_videos"
        input_dir.mkdir()
        (input_dir / "source.mkv").touch()
        expected_path = str(root.resolve())
        result = _invoke(root, config_path, "--skip-metadata", "--no-upload")

    assert result.exit_code == 0
    assert " ".join(expected_path.split()) in " ".join(result.stdout.split()), result.stdout


def test_run_dry_run_wraps_after_a_full_width_source_filename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "a" * 76 + ".mkv"
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "80")
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_workspace(root)
        input_dir = root / "comparison_videos"
        input_dir.mkdir()
        for filename in (name, "source.mkv"):
            (input_dir / filename).touch()
        result = _invoke(root, config_path, "--skip-metadata", "--no-upload")

    assert result.exit_code == 0
    assert "Sources (2):" in result.stdout
    assert any(name in line for line in result.stdout.splitlines())
    assert any("source.mkv" in line for line in result.stdout.splitlines())
    sources = result.stdout.split("Sources (2):", 1)[1].split("Reference:", 1)[0]
    assert all(len(line) <= 80 for line in sources.splitlines())


@pytest.mark.skipif(os.name == "nt", reason="Windows filenames do not permit tabs")
def test_run_dry_run_keeps_a_tabbed_posix_filename_on_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "a" * 45 + "\t" + "b" * 22 + ".mkv"
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "80")
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_workspace(root)
        input_dir = root / "comparison_videos"
        input_dir.mkdir()
        (input_dir / name).touch()
        result = _invoke(root, config_path, "--skip-metadata", "--no-upload")

    assert result.exit_code == 0
    assert re.search(r"^a{45} {1,8}b{22}\.mkv$", result.stdout, re.MULTILINE)


def test_run_dry_run_human_marks_disabled_parent_actions_not_applicable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_workspace(
            root,
            config_suffix="""
[report]
enable = false
auto_open = true

[slowpics]
auto_upload = false
copy_url_to_clipboard = true
open_in_browser = true
create_url_shortcut = true
webhook_url = "https://example.com/frame-compare"
""",
        )
        input_dir = root / "comparison_videos"
        input_dir.mkdir()
        (input_dir / "source.mkv").write_bytes(b"")

        human = _invoke(root, config_path)
        json_result = _invoke(root, config_path, "--json")

    assert human.exit_code == 0
    for label in (
        "Open report after success",
        "Copy URL to clipboard",
        "Open the published URL",
        "Create a URL shortcut",
        "Send a webhook notification",
    ):
        assert f"{label}: not applicable" in human.stdout

    payload = json.loads(json_result.stdout)
    assert payload["outputs"]["report_auto_open_configured"] is True
    assert payload["publishing"]["copy_url_to_clipboard_configured"] is True
    assert payload["publishing"]["open_in_browser_configured"] is True
    assert payload["publishing"]["create_url_shortcut_configured"] is True
    assert payload["publishing"]["webhook_configured"] is True


def test_run_dry_run_human_preserves_child_configuration_when_parents_are_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_workspace(
            root,
            config_suffix="""
[report]
enable = true
auto_open = false

[slowpics]
auto_upload = true
copy_url_to_clipboard = false
open_in_browser = true
create_url_shortcut = false
""",
        )
        input_dir = root / "comparison_videos"
        input_dir.mkdir()
        (input_dir / "source.mkv").write_bytes(b"")

        result = _invoke(root, config_path)

    assert result.exit_code == 0
    assert "Open report after success: not configured" in result.stdout
    assert "Copy URL to clipboard: not configured" in result.stdout
    assert "Open the published URL: configured" in result.stdout
    assert "Create a URL shortcut: not configured" in result.stdout
    assert "Send a webhook notification: not configured" in result.stdout


def test_run_dry_run_accepts_external_input_override_and_reports_only_that_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_workspace(root)
        external_input = Path("external-media").resolve()
        external_input.mkdir()
        (external_input / "external.ts").write_bytes(b"")

        human_result = _invoke(root, config_path, "--input", str(external_input))
        result = _invoke(root, config_path, "--input", str(external_input), "--json")

    assert human_result.exit_code == 0
    compact_human_output = "".join(human_result.stdout.split())
    assert f"Inputdirectory:{external_input}" in compact_human_output
    assert human_result.stderr == ""
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["input"] == {
        "resolved_directory": str(external_input),
        "source_filenames": ["external.ts"],
    }


@pytest.mark.parametrize(
    ("setup_input", "expected_code"),
    [
        (True, "FC-3001"),
    ],
)
def test_run_dry_run_rejects_missing_or_empty_input(
    setup_input: bool,
    expected_code: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_workspace(root)
        if setup_input:
            input_dir = root / "comparison_videos"
            input_dir.mkdir()
            (input_dir / "not-video.txt").write_text("ignored", encoding="utf-8")

        result = _invoke(root, config_path, "--json")

    assert result.exit_code == int(ExitCode.INPUT_ERROR)
    assert result.stderr == ""
    assert json.loads(result.stdout)["error"]["code"] == expected_code


def test_run_dry_run_validates_reference_selector_without_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_workspace(
            root,
            config_suffix='\n[sources]\nreference = "missing-source"\n',
        )
        input_dir = root / "comparison_videos"
        input_dir.mkdir()
        (input_dir / "source.mkv").write_bytes(b"")

        result = _invoke(root, config_path, "--json")

    assert result.exit_code == int(ExitCode.INPUT_ERROR)
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "FC-3012"
    assert payload["error"]["details"]["role"] == "sources.reference"


@pytest.mark.parametrize("early_mode", ["--write-config", "--diagnose-paths"])
def test_run_dry_run_rejects_other_early_exit_modes(
    early_mode: str,
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _unexpected)
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_workspace(root)

        result = _invoke(root, config_path, early_mode, "--json")

    assert result.exit_code == int(ExitCode.CONFIG_ERROR)
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "FC-1003"
    assert payload["error"]["message"] == ("--dry-run is incompatible with another early-exit mode")


def test_run_dry_run_validates_existing_cache_and_interactive_contracts(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _unexpected)
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_workspace(root)

        cache_result = _invoke(
            root,
            config_path,
            "--no-cache",
            "--from-cache-only",
            "--json",
        )
        interactive_result = _invoke(
            root,
            config_path,
            "--force-interactive-alignment",
            "--json",
        )

    assert cache_result.exit_code == int(ExitCode.CONFIG_ERROR)
    assert json.loads(cache_result.stdout)["error"]["message"] == (
        "Cache mode flags are mutually exclusive"
    )
    assert interactive_result.exit_code == int(ExitCode.CONFIG_ERROR)
    assert json.loads(interactive_result.stdout)["error"]["message"] == (
        "Interactive alignment is not supported with --json"
    )


def test_run_dry_run_preserves_fastest_analysis_cache_only_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_workspace(
            root,
            config_suffix="""
[sources]
analysis_source = "fastest"

[analysis]
random_frame_count = 0
dark_frame_count = 1
""",
        )
        input_dir = root / "comparison_videos"
        input_dir.mkdir()
        (input_dir / "source.mkv").write_bytes(b"")

        result = _invoke(root, config_path, "--from-cache-only", "--json")

    assert result.exit_code == int(ExitCode.INPUT_ERROR)
    assert result.stderr == ""
    assert json.loads(result.stdout)["error"]["code"] == "FC-3014"


@pytest.mark.parametrize(
    ("config_suffix", "extra_args", "expected_loc"),
    [
        ("\n[analysis]\nunknown_selector = 1\n", (), ["analysis", "unknown_selector"]),
        ("", ("--frames", "1,,2"), ["analysis", "user_frames"]),
    ],
)
def test_run_dry_run_rejects_invalid_config_and_frame_selectors(
    config_suffix: str,
    extra_args: tuple[str, ...],
    expected_loc: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = _write_workspace(root, config_suffix=config_suffix)

        result = _invoke(root, config_path, *extra_args, "--json")

    assert result.exit_code == int(ExitCode.CONFIG_ERROR)
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "FC-1003"
    assert payload["error"]["details"]["validation_errors"][0]["loc"] == expected_loc


def test_run_dry_run_does_not_import_or_call_runtime_side_effect_owners(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    config_path = _write_workspace(root)
    input_dir = root / "comparison_videos"
    input_dir.mkdir()
    (input_dir / "source.mkv").write_bytes(b"")
    script = r"""
import importlib.abc
import json
import socket
import subprocess
import sys
import webbrowser
from pathlib import Path

blocked = (
    "frame_compare.orchestration.coordinator",
    "frame_compare.runner",
    "frame_compare.vs",
    "frame_compare.vsview",
    "frame_compare.services.report",
    "frame_compare.services.metadata",
    "frame_compare.services.publishers",
    "frame_compare.services.run_info",
    "frame_compare.services.slowpics",
    "frame_compare.analysis.cache_io",
    "frame_compare.services.alignment_reuse_cache",
    "frame_compare.orchestration.preparation",
)

class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == name or fullname.startswith(name + ".") for name in blocked):
            raise AssertionError(f"forbidden import: {fullname}")
        return None

def unexpected(*args, **kwargs):
    raise AssertionError("forbidden side effect")

sys.meta_path.insert(0, Blocker())

from typer.testing import CliRunner
from frame_compare.cli.entry import app
import frame_compare.cli.entry as entry
import frame_compare.cli.run_command as run_command

def snapshot_tree(root):
    snapshot = []
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix()
        if path.is_dir():
            snapshot.append((relative, "directory", None))
        else:
            snapshot.append((relative, "file", path.read_bytes()))
    return snapshot

root = Path(sys.argv[1])
config = Path(sys.argv[2])
before = snapshot_tree(root)
subprocess.run = unexpected
subprocess.Popen = unexpected
webbrowser.open = unexpected
socket.create_connection = unexpected
socket.socket = unexpected
entry._copy_text_to_clipboard = unexpected
entry._open_url_in_browser = unexpected
entry._maybe_open_report = unexpected
entry.configure_logging = unexpected
entry.runner.run = unexpected
run_command.build_run_request_from_cli = unexpected
result = CliRunner().invoke(
    app,
    ["run", "--root", str(root), "--config", str(config.relative_to(root)), "--dry-run", "--json"],
)
assert result.exit_code == 0, result.output
assert json.loads(result.stdout)["dry_run"] is True
assert result.stderr == ""
assert snapshot_tree(root) == before
"""

    result = subprocess.run(
        [sys.executable, "-c", script, str(root), str(config_path)],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stderr
