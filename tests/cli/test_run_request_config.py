import json
import tomllib
from pathlib import Path

import pytest
from _pytest.monkeypatch import MonkeyPatch

from frame_compare.cli.entry import app
from frame_compare.cli.errors import ExitCode
from frame_compare.config.overrides import CLIConfigOverrides
from frame_compare.config.schema import OverlayMode, ToneCurve, TonemapPreset
from frame_compare.config.schema_enums import TonemapSpeed
from frame_compare.orchestration import RunDependencies, RunRequest, RunResult
from frame_compare.orchestration.run_inputs import acquire_run_config, resolve_run_workspace

from .cli_helpers import (
    MINIMAL_CONFIG,
    _invoke_run_with_minimal_workspace,
    _normalize_cli_help,
    _write_minimal_config,
    isolated_cli_filesystem,
    runner,
)


def test_write_config_validates_after_cli_and_environment_overrides(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.setenv("FRAME_COMPARE_ANALYSIS__USER_FRAMES", "[7]")
    monkeypatch.setenv("FRAME_COMPARE_FFMPEG_EXECUTABLE", "unrelated-runtime-setting")
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = root / "config" / "config.toml"
        config_path.parent.mkdir(parents=True)
        config_path.write_text(
            MINIMAL_CONFIG + "\n[analysis]\nrandom_frame_count = 100\n", encoding="utf-8"
        )

        result = runner.invoke(
            app,
            ["run", "--root", str(root), "--write-config", "--random-frame-count", "0"],
        )

        assert result.exit_code == 0, result.output
        persisted = tomllib.loads(config_path.read_text(encoding="utf-8"))
        assert persisted["analysis"]["random_frame_count"] == 0
        assert persisted["analysis"]["user_frames"] == [7]


@pytest.mark.parametrize("key", ["other_tool", "TMDB"])
def test_write_config_rejects_foreign_root_without_exposing_values(
    key: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = root / "config" / "config.toml"
        config_path.parent.mkdir(parents=True)
        original = MINIMAL_CONFIG + f'\n[{key}]\ntoken = "private-foreign-value"\n'
        config_path.write_text(original, encoding="utf-8")

        result = runner.invoke(app, ["run", "--root", str(root), "--write-config", "--json"])

        assert result.exit_code == int(ExitCode.CONFIG_ERROR), result.output
        assert result.stderr == ""
        payload = json.loads(result.stdout)
        assert payload["error"]["code"] == "FC-1003"
        assert payload["error"]["details"]["validation_errors"][0]["loc"] == [key]
        assert "private-foreign-value" not in result.stdout
        assert config_path.read_text(encoding="utf-8") == original


def test_run_builds_run_request_from_cli_args(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, RunRequest] = {}

    def _run(request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        captured["request"] = request
        return RunResult(success=True)

    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _run)

    result = _invoke_run_with_minimal_workspace(
        [
            "--tm-target",
            "203",
            "--overlay",
            "diagnostic",
            "--force-interactive-alignment",
        ],
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
    )
    assert result.exit_code == 0

    request = captured["request"]
    assert request.inputs.config.color.target_nits == 203
    assert request.inputs.config.screenshots.overlay_mode == OverlayMode.DIAGNOSTIC
    assert request.inputs.config.audio_alignment.force_interactive is True


def test_run_builds_run_request_with_typed_choice_overrides(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured: dict[str, RunRequest] = {}

    def _run(request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        captured["request"] = request
        return RunResult(success=True)

    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _run)

    result = _invoke_run_with_minimal_workspace(
        [
            "--tm-preset",
            "spline",
            "--tm-curve",
            "spline",
            "--tm-speed",
            "fast",
            "--overlay",
            "diagnostic",
        ],
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
    )

    assert result.exit_code == 0
    request = captured["request"]
    assert request.inputs.config.color.preset == TonemapPreset.SPLINE
    assert request.inputs.config.color.tone_curve == ToneCurve.SPLINE
    assert request.inputs.config.color.tonemap_speed is TonemapSpeed.FAST
    assert request.inputs.config.screenshots.overlay_mode == OverlayMode.DIAGNOSTIC


def test_cli_and_runtime_share_the_complete_config_overrides(tmp_path: Path) -> None:
    root = tmp_path
    _write_minimal_config(root)
    inputs = acquire_run_config(
        root=root,
        overrides=CLIConfigOverrides(
            input_dir=Path("external-input"),
            no_upload=True,
            tm_preset=TonemapPreset.SPLINE,
            tm_speed=TonemapSpeed.FAST,
            tm_target_nits=203,
            tm_curve=ToneCurve.SPLINE,
            user_frames=[3, 5],
            random_frame_count=7,
            dark_frame_count=2,
            bright_frame_count=1,
            motion_frame_count=4,
            seed=19,
            overlay_mode=OverlayMode.DIAGNOSTIC,
            force_interactive_alignment=True,
        ),
    )
    assert inputs.config.analysis.user_frames == [3, 5]
    assert inputs.config.slowpics.auto_upload is False
    assert resolve_run_workspace(inputs).input_dir == (root / "external-input").resolve()

    config = inputs.config
    assert config.color.preset == TonemapPreset.SPLINE
    assert config.color.target_nits == 203
    assert config.color.tonemap_speed is TonemapSpeed.FAST
    assert config.color.tone_curve == ToneCurve.SPLINE
    assert config.analysis.random_frame_count == 7
    assert config.analysis.dark_frame_count == 2
    assert config.analysis.bright_frame_count == 1
    assert config.analysis.motion_frame_count == 4
    assert config.analysis.random_seed == 19
    assert config.screenshots.overlay_mode == OverlayMode.DIAGNOSTIC
    assert config.audio_alignment.force_interactive is True
    assert config.audio_alignment.use_vsview is True


def test_cli_and_runtime_preserve_absent_and_explicit_empty_overrides(tmp_path: Path) -> None:
    root = tmp_path
    _write_minimal_config(root).write_text(
        MINIMAL_CONFIG + "\n[analysis]\nuser_frames = [7]\n[slowpics]\nauto_upload = true\n",
        encoding="utf-8",
    )
    inputs = acquire_run_config(
        root=root,
        overrides=CLIConfigOverrides(user_frames=[]),
    )
    assert inputs.config.analysis.user_frames == []
    assert inputs.config.slowpics.auto_upload is True
    assert resolve_run_workspace(inputs).input_dir == (root / "comparison_videos").resolve()


def test_run_builds_run_request_with_input_dir(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, RunRequest] = {}

    def _run(request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        captured["request"] = request
        return RunResult(success=True)

    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _run)

    result = _invoke_run_with_minimal_workspace(
        ["--input", "custom_inputs"], tmp_path=tmp_path, monkeypatch=monkeypatch
    )
    assert result.exit_code == 0
    assert (
        resolve_run_workspace(captured["request"].inputs).input_dir
        == captured["request"].inputs.root / "custom_inputs"
    )


def test_run_write_config_respects_root_and_config_and_does_not_invoke_runner(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    def _run(_request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        raise AssertionError("runner.run should not be invoked for --write-config")

    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _run)
    monkeypatch.setenv(
        "FRAME_COMPARE_SLOWPICS__WEBHOOK_URL",
        "https://discord.com/api/webhooks/env-id/env-secret",
    )
    monkeypatch.setenv("FRAME_COMPARE_TMDB__API_KEY", "sentinel-tmdb-api-key")

    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = root / "configs" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            MINIMAL_CONFIG
            + """
[sources]
label_mode = "parsed"
label_parser = "anitopy"

[sources.overrides."reference.mkv"]
effective_fps = "24/1"
label = "Reference Source"

[slowpics]
title = "Persisted Title"
title_suffix = "[Persisted]"
is_hentai = true
tmdb_id = 42
tmdb_media_type = "movie"
remove_after_days = 30
image_upload_timeout_seconds = 240.0
webhook_url = "https://discord.com/api/webhooks/file-id/file-secret"

[tmdb]
api_key = "sentinel-tmdb-api-key"
""",
            encoding="utf-8",
        )

        result = runner.invoke(
            app,
            [
                "run",
                "--write-config",
                "--root",
                str(root),
                "--config",
                "configs/config.toml",
                "--frames",
                "3,5",
                "--random-frame-count",
                "17",
            ],
        )
        assert result.exit_code == 0
        data = tomllib.loads(config_path.read_text(encoding="utf-8"))
        assert data["analysis"]["user_frames"] == [3, 5]
        assert data["analysis"]["random_frame_count"] == 17
        assert data["sources"]["overrides"]["reference.mkv"]["effective_fps"] == "24/1"
        assert data["sources"]["overrides"]["reference.mkv"]["label"] == "Reference Source"
        assert data["sources"]["label_mode"] == "parsed"
        assert data["sources"]["label_parser"] == "anitopy"
        assert data["slowpics"]["visibility"] == "public"
        assert data["slowpics"]["title"] == "Persisted Title"
        assert data["slowpics"]["title_suffix"] == "[Persisted]"
        assert data["slowpics"]["is_hentai"] is True
        assert data["slowpics"]["tmdb_id"] == 42
        assert data["slowpics"]["tmdb_media_type"] == "movie"
        assert data["slowpics"]["remove_after_days"] == 30
        assert data["slowpics"]["image_upload_timeout_seconds"] == 240.0
        assert "webhook_url" not in data["slowpics"]
        assert "api_key" not in data["tmdb"]
        written_text = config_path.read_text(encoding="utf-8")
        assert "env-secret" not in written_text
        assert "file-secret" not in written_text
        assert "sentinel-tmdb-api-key" not in written_text
        assert "sentinel-tmdb-api-key" not in result.stdout + result.stderr


def test_run_write_config_json_preserves_previous_offsets_and_writes_config(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    def _run(_request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        raise AssertionError("runner.run should not be invoked for --write-config")

    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _run)

    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = root / "config" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            MINIMAL_CONFIG
            + """
[audio_alignment]
previous_offsets = "prompt"
""",
            encoding="utf-8",
        )

        result = runner.invoke(
            app,
            [
                "run",
                "--write-config",
                "--json",
                "--root",
                str(root),
                "--config",
                "config/config.toml",
            ],
        )

        data = tomllib.loads(config_path.read_text(encoding="utf-8"))

    assert result.exit_code == 0
    assert result.stderr == ""
    assert result.stdout == ""
    assert data["audio_alignment"]["previous_offsets"] == "prompt"


@pytest.mark.parametrize(
    ("extra_options", "required_setting"),
    [([], "cache_results"), (["--force-interactive-alignment"], "force_interactive")],
)
def test_run_write_config_json_rejects_offset_conflict_before_disk_write(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
    extra_options: list[str],
    required_setting: str,
) -> None:
    def _run(_request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        raise AssertionError("runner.run should not be invoked for invalid --write-config")

    def _write_text_atomic(_path: Path, _content: str, *, encoding: str = "utf-8") -> None:
        raise AssertionError("config should not be written for invalid effective config")

    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _run)
    monkeypatch.setattr("frame_compare.cli.entry.write_text_atomic", _write_text_atomic)

    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = root / "config" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            MINIMAL_CONFIG
            + """
[audio_alignment]
previous_offsets = "always"
"""
            + ("cache_results = false\n" if required_setting == "cache_results" else ""),
            encoding="utf-8",
        )

        result = runner.invoke(
            app,
            [
                "run",
                "--write-config",
                "--json",
                "--root",
                str(root),
                "--config",
                "config/config.toml",
                *extra_options,
            ],
        )

    assert result.exit_code == int(ExitCode.CONFIG_ERROR)
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    errors = payload["error"]["details"]["validation_errors"]
    assert [error["loc"] for error in errors] == [["audio_alignment", "previous_offsets"]]
    assert f"audio_alignment.{required_setting}" in errors[0]["msg"]


@pytest.mark.parametrize(
    ("args", "raw_present", "present", "absent"),
    [
        pytest.param(
            ["--frames", "-1"],
            ("--frames must contain only non-negative integers",),
            (),
            (
                "Usage:",
                "Traceback",
            ),
            id="invalid_frames_uses_owned_human_error_contract",
        ),
        pytest.param(
            ["--motion-frame-count", "-1"],
            ("--motion-frame-count must be a non-negative integer",),
            ("Hint: Example: --motion-frame-count 3",),
            (
                "Usage:",
                "Traceback",
            ),
            id="negative_metric_count_uses_owned_human_error_contract",
        ),
        pytest.param(
            ["--frames", "abc"],
            ("--frames must contain only non-negative integers",),
            ("Hint: Example: --frames 12,48,100",),
            (),
            id="invalid_frames_names_option_and_example",
        ),
        pytest.param(
            ["--overlay", "banana"],
            (),
            (
                "Invalid value for --overlay: banana",
                "Choose one of: " + ", ".join(member.value for member in OverlayMode) + ".",
            ),
            (
                "Usage:",
                "Traceback",
            ),
            id="invalid_overlay_names_flag_and_choices_without_verbose",
        ),
        pytest.param(
            ["--tm-preset", "bogus"],
            (),
            (
                "Invalid value for --tm-preset: bogus",
                "Choose one of: " + ", ".join(member.value for member in TonemapPreset) + ".",
            ),
            (),
            id="invalid_tm_preset_names_flag_and_choices_without_verbose",
        ),
        pytest.param(
            ["--tm-curve", "bogus"],
            (),
            (
                "Invalid value for --tm-curve: bogus",
                "Choose one of: " + ", ".join(member.value for member in ToneCurve) + ".",
            ),
            (),
            id="invalid_tm_curve_names_flag_and_choices_without_verbose",
        ),
        pytest.param(
            ["--skip-analysis", "--dark-frame-count", "1"],
            ("Metric-based frame selection requires analysis",),
            (),
            (
                "Usage:",
                "Traceback",
            ),
            id="skip_analysis_metric_count_uses_owned_human_error_contract",
        ),
    ],
)
def test_run_invalid_options_use_owned_human_error_contract(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
    args: list[str],
    raw_present: tuple[str, ...],
    present: tuple[str, ...],
    absent: tuple[str, ...],
) -> None:
    def _run(_request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        raise AssertionError("runner.run should not be invoked for invalid CLI options")

    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _run)
    result = _invoke_run_with_minimal_workspace(args, tmp_path=tmp_path, monkeypatch=monkeypatch)
    assert result.exit_code == int(ExitCode.CONFIG_ERROR)
    assert result.stdout == ""
    for fragment in raw_present:
        assert fragment in result.stderr
    stderr = _normalize_cli_help(result.stderr)
    for fragment in present:
        assert fragment in stderr
    for fragment in absent:
        assert fragment not in stderr


def test_run_write_config_write_error_uses_cli_error_contract(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    def _write_text_atomic(_path: Path, _content: str, *, encoding: str = "utf-8") -> None:
        raise PermissionError("permission denied")

    monkeypatch.setattr("frame_compare.cli.entry.write_text_atomic", _write_text_atomic)

    result = _invoke_run_with_minimal_workspace(
        ["--write-config"], tmp_path=tmp_path, monkeypatch=monkeypatch
    )

    assert result.exit_code == int(ExitCode.CONFIG_ERROR)
    assert result.stdout == ""
    assert "FC-1007" in result.stderr
    assert "Failed to write configuration file" in result.stderr
    assert "Traceback" not in result.stderr


def test_run_diagnose_paths_outputs_pinned_json_schema_and_does_not_invoke_runner(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    def _run(_request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        raise AssertionError("runner.run should not be invoked for --diagnose-paths")

    monkeypatch.setattr("frame_compare.cli.entry.runner.run", _run)

    with isolated_cli_filesystem(tmp_path, monkeypatch):
        root = Path("workspace")
        config_path = root / "config" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(MINIMAL_CONFIG)

        result = runner.invoke(
            app,
            [
                "run",
                "--diagnose-paths",
                "--root",
                str(root),
                "--config",
                "config/config.toml",
                "--input",
                "inputs",
            ],
        )
        assert result.exit_code == 0
        payload = json.loads(result.stdout)
        assert set(payload.keys()) == {"cache", "config", "input", "output", "root"}
        assert payload["root"] == str(root.resolve())
        assert payload["config"] == str(config_path.resolve())
        assert payload["input"] == str((root / "inputs").resolve())
        assert payload["output"] == str((root / "generated").resolve())
        assert payload["cache"] == str((root / "generated" / "cache").resolve())
