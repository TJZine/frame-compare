from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from asyncio import CancelledError
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import tomli_w
from typer.testing import CliRunner

from frame_compare.cli.entry import app
from frame_compare.services.run_result_record import (
    CompletedRunFacts,
    FailedRunFacts,
    completed_record,
    failed_record,
    read_run_result,
    write_run_result,
)
from frame_compare.utils.types import WorkspacePaths

runner = CliRunner()

CONFIG = """\
[paths]
input_dir = "inputs-that-no-longer-exist"
generated_dir = "generated"
config_dir = "config"

[report]
enable = true

[audio_alignment]
enable = false
"""


def _workspace(
    root: Path,
    run_dir: Path,
    *,
    generated_root: Path | None = None,
) -> WorkspacePaths:
    resolved_generated_root = generated_root or root / "generated"
    return WorkspacePaths(
        root=root,
        input_dir=root / "inputs-that-no-longer-exist",
        generated_root=resolved_generated_root,
        run_dir=run_dir,
        screenshots_dir=run_dir / "screenshots",
        generated_dir=run_dir / "generated",
        config_dir=root / "config",
        config_file=root / "config" / "config.toml",
        analysis_cache_dir=resolved_generated_root / "cache" / "analysis",
    )


def _setup_config(root: Path, *, generated_root: Path | None = None) -> None:
    config = root / "config" / "config.toml"
    config.parent.mkdir(parents=True)
    config_text = CONFIG
    if generated_root is not None:
        config_text = CONFIG.replace(
            'generated_dir = "generated"',
            f'generated_dir = "{generated_root.as_posix()}"',
        )
    config.write_text(config_text, encoding="utf-8")


def _setup(
    root: Path,
    name: str = "Exact Run",
    *,
    generated_root: Path | None = None,
) -> Path:
    _setup_config(root, generated_root=generated_root)
    resolved_generated_root = generated_root or root / "generated"
    run_dir = resolved_generated_root / name
    run_dir.mkdir(parents=True)
    report = run_dir / "report.html"
    report.write_text("report", encoding="utf-8")
    started = datetime(2026, 7, 14, 12, tzinfo=UTC)
    record = completed_record(
        workspace=_workspace(root, run_dir, generated_root=resolved_generated_root),
        facts=CompletedRunFacts(
            report_path=report,
            screenshot_dir=run_dir / "screenshots",
            clip_count=2,
            selected_frame_count=4,
            warnings=[],
            metrics_cache_status="miss",
            phase_timings={"render": 1.0},
            slowpics_url=None,
            slowpics_confirmation_status="not_applicable",
        ),
        started_at=started,
        completed_at=started + timedelta(seconds=5),
    )
    write_run_result(run_dir, record)
    return report


def _invoke(root: Path, args: list[str]):
    return runner.invoke(
        app,
        ["history", *args, "--root", str(root)],
        color=False,
        terminal_width=200,
        env={"NO_COLOR": "1", "TERM": "dumb"},
    )


def _make_directory_redirect(path: Path, target: Path) -> None:
    if sys.platform == "win32":
        junction = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(path), str(target)],
            capture_output=True,
            check=False,
        )
        if junction.returncode:
            pytest.skip("Could not create a Windows directory junction")
        return
    try:
        path.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Directory symlinks are unavailable")


def test_history_list_json_is_exact_allowlisted_object_without_inputs(tmp_path: Path) -> None:
    _setup(tmp_path)

    result = _invoke(tmp_path, ["list", "--json"])

    assert result.exit_code == 0
    assert result.stderr == ""
    assert result.stdout.count("\n") == 1
    payload = json.loads(result.stdout)
    assert set(payload) == {"runs"}
    assert len(payload["runs"]) == 1
    assert set(payload["runs"][0]) == {
        "name",
        "status",
        "started_at",
        "completed_at",
        "duration_seconds",
        "report_available",
    }
    assert payload["runs"][0] == {
        "name": "Exact Run",
        "status": "completed",
        "started_at": "2026-07-14T12:00:00Z",
        "completed_at": "2026-07-14T12:00:05Z",
        "duration_seconds": 5.0,
        "report_available": True,
    }


def test_history_list_json_uses_external_generated_root(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    generated_root = tmp_path / "persistent-generated"
    _setup(root, generated_root=generated_root)

    result = _invoke(root, ["list", "--json"])

    assert result.exit_code == 0
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert [entry["name"] for entry in payload["runs"]] == ["Exact Run"]
    assert payload["runs"][0]["report_available"] is True
    assert not (root / "generated").exists()


def test_history_list_malformed_warning_uses_stderr_and_keeps_json_clean(
    tmp_path: Path,
) -> None:
    _setup(tmp_path)
    broken = tmp_path / "generated" / "Broken"
    broken.mkdir()
    (broken / "run_result.toml").write_text("version = 99\n", encoding="utf-8")

    result = _invoke(tmp_path, ["list", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert [entry["status"] for entry in payload["runs"]] == ["completed", "unavailable"]
    assert "Broken" in result.stderr
    assert "unreadable or unsupported" in result.stderr
    assert "Warning" not in result.stdout


def test_history_list_json_isolates_oversized_record(tmp_path: Path) -> None:
    report = _setup(tmp_path)
    broken = tmp_path / "generated" / "Broken"
    broken.mkdir()
    payload = tomllib.loads((report.parent / "run_result.toml").read_text(encoding="utf-8"))
    payload["duration_seconds"] = 10**400
    (broken / "run_result.toml").write_text(tomli_w.dumps(payload), encoding="utf-8")

    result = _invoke(tmp_path, ["list", "--json"])

    assert result.exit_code == 0
    assert result.stdout.count("\n") == 1
    listed = json.loads(result.stdout)["runs"]
    assert [(entry["name"], entry["status"]) for entry in listed] == [
        ("Exact Run", "completed"),
        ("Broken", "unavailable"),
    ]
    assert "Broken" in result.stderr
    assert "unreadable or unsupported" in result.stderr
    assert "OverflowError" not in result.stderr


@pytest.mark.parametrize("identifier_length", [128, 129])
def test_history_validates_slowpics_identifier_length(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, identifier_length: int
) -> None:
    report = _setup(tmp_path)
    uploaded = report.parent.with_name("Uploaded Run")
    uploaded.mkdir()
    uploaded_report = uploaded / report.name
    uploaded_report.write_text("report", encoding="utf-8")
    payload = tomllib.loads((report.parent / "run_result.toml").read_text(encoding="utf-8"))
    payload["slowpics"] = {
        "outcome": "uploaded",
        "url": "https://slow.pics/c/" + "a" * identifier_length,
    }
    (uploaded / "run_result.toml").write_text(tomli_w.dumps(payload), encoding="utf-8")
    opened: list[Path] = []

    def open_report(path: Path) -> bool:
        opened.append(path)
        return True

    monkeypatch.setattr("frame_compare.cli.entry._maybe_open_report", open_report)

    listed = _invoke(tmp_path, ["list", "--json"])
    assert listed.exit_code == 0
    entries = json.loads(listed.stdout)["runs"]
    valid = identifier_length == 128
    assert [(entry["name"], entry["status"], entry["report_available"]) for entry in entries] == [
        (report.parent.name, "completed", True),
        (uploaded.name, "completed" if valid else "unavailable", valid),
    ]
    assert (uploaded.name in listed.stderr) is (not valid)

    result = _invoke(tmp_path, ["open", uploaded.name])
    assert result.exit_code == (0 if valid else 5)
    assert opened == ([uploaded_report.resolve()] if valid else [])
    if not valid:
        assert "[FC-4020]" in result.stderr
        assert "result record is unavailable" in result.stderr


def test_history_list_omits_recordless_folder(tmp_path: Path) -> None:
    _setup(tmp_path)
    recordless = tmp_path / "generated" / "Recordless"
    recordless.mkdir()

    result = _invoke(tmp_path, ["list", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert [entry["name"] for entry in payload["runs"]] == ["Exact Run"]
    assert "Recordless" not in result.stderr


def test_history_list_marks_recordless_redirect_unavailable(tmp_path: Path) -> None:
    report = _setup(tmp_path)
    target = tmp_path / "empty-target"
    target.mkdir()
    redirected = report.parent.with_name("Redirected Recordless")
    _make_directory_redirect(redirected, target)

    result = _invoke(tmp_path, ["list", "--json"])

    assert result.exit_code == 0
    entries = json.loads(result.stdout)["runs"]
    assert [(entry["name"], entry["status"], entry["report_available"]) for entry in entries] == [
        (report.parent.name, "completed", True),
        (redirected.name, "unavailable", False),
    ]
    assert redirected.name in result.stderr


def test_history_list_human_preserves_rows_with_pre_epoch_timestamp(tmp_path: Path) -> None:
    report = _setup(tmp_path)
    completed = read_run_result(report.parent / "run_result.toml")
    historical = report.parent.with_name("Historical Run")
    historical.mkdir()
    start = datetime(1900, 1, 1, tzinfo=UTC)
    end = start + timedelta(seconds=5)
    write_run_result(
        historical, replace(completed, started_at=start, completed_at=end, report_path=None)
    )

    human = _invoke(tmp_path, ["list"])
    machine = _invoke(tmp_path, ["list", "--json"])

    assert human.exit_code == machine.exit_code == 0
    normal_row, historical_row = human.stdout.splitlines()[1:]
    assert normal_row.startswith("Exact Run")
    assert historical_row.startswith("Historical Run")
    try:
        expected_time = end.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        expected_time = "1900-01-01 00:00:05 UTC"
    assert expected_time in historical_row
    historical_json = json.loads(machine.stdout)["runs"][1]
    assert historical_json["started_at"] == "1900-01-01T00:00:00Z"
    assert historical_json["completed_at"] == "1900-01-01T00:00:05Z"


def test_history_list_human_exposes_local_time_counts_and_status(tmp_path: Path) -> None:
    report = _setup(tmp_path)
    generated_root = report.parent.parent
    completed = read_run_result(report.parent / "run_result.toml")
    for name, record in [
        (
            "Warned",
            replace(
                completed,
                status="completed_with_warnings",
                warning_count=1,
                warning_summaries=("A run warning was reported.",),
                report_path=None,
            ),
        ),
        (
            "Interrupted",
            failed_record(
                error=CancelledError(),
                started_at=completed.started_at,
                completed_at=completed.completed_at,
                facts=FailedRunFacts(clip_count=2),
            ),
        ),
        (
            "Failed",
            failed_record(
                error=RuntimeError(),
                started_at=completed.started_at,
                completed_at=completed.completed_at,
            ),
        ),
    ]:
        folder = generated_root / name
        folder.mkdir()
        write_run_result(folder, record)
    broken = generated_root / "Broken"
    broken.mkdir()
    (broken / "run_result.toml").write_text("version = 99\n", encoding="utf-8")

    human = _invoke(tmp_path, ["list"])
    machine = _invoke(tmp_path, ["list", "--json"])

    assert human.exit_code == machine.exit_code == 0
    when = datetime(2026, 7, 14, 12, 0, 5, tzinfo=UTC).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    assert human.stdout.splitlines() == [
        "Name         When                 Sources  Frames  Status                   Report",
        f"Exact Run    {when}        2       4  completed                yes",
        f"Failed       {when}        0       0  failed                   no",
        f"Interrupted  {when}        2       0  interrupted              no",
        f"Warned       {when}        2       4  completed with warnings  no",
        "Broken       unknown                               unavailable              no",
    ]
    assert human.stderr == machine.stderr
    assert "Broken: A run result record is unreadable or unsupported." in human.stderr
    interrupted_json = next(
        item for item in json.loads(machine.stdout)["runs"] if item["name"] == "Interrupted"
    )
    assert interrupted_json == {
        "name": "Interrupted",
        "status": "failed",
        "started_at": "2026-07-14T12:00:00Z",
        "completed_at": "2026-07-14T12:00:05Z",
        "duration_seconds": 5.0,
        "report_available": False,
    }


def test_history_list_human_omits_counts_when_all_records_are_unavailable(tmp_path: Path) -> None:
    _setup_config(tmp_path)
    broken = tmp_path / "generated" / "Broken"
    broken.mkdir(parents=True)
    (broken / "run_result.toml").write_text("version = 99\n", encoding="utf-8")

    result = _invoke(tmp_path, ["list"])

    assert result.exit_code == 0
    assert (
        result.stdout == "Name    When     Status       Report\nBroken  unknown  unavailable  no\n"
    )
    assert "unreadable or unsupported" in result.stderr


@pytest.mark.parametrize("external", [False, True], ids=["contained", "external"])
def test_history_list_json_rejects_missing_generated_root(tmp_path: Path, external: bool) -> None:
    root = tmp_path / "workspace" if external else tmp_path
    generated = (tmp_path / "persistent-generated" if external else root / "generated").resolve()
    _setup_config(root, generated_root=generated if external else None)
    result = _invoke(root, ["list", "--json"])
    stderr = result.stderr.replace("\n", "")
    assert result.exit_code == 4
    assert result.stdout == ""
    assert "[FC-3016]" in stderr
    assert str(generated) in stderr
    assert "Reconnect" in stderr
    assert "permissions" in stderr
    assert not generated.exists()
    assert not (root / "generated").exists()


def test_history_list_json_inaccessible_root_is_typed_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_config(tmp_path)
    generated = tmp_path / "generated"
    generated.mkdir()

    def deny_listing(_path: Path):
        raise PermissionError("history root unavailable")

    monkeypatch.setattr(Path, "iterdir", deny_listing)

    result = _invoke(tmp_path, ["list", "--json"])

    stderr = result.stderr.replace("\n", "")
    assert result.exit_code == 4
    assert result.stdout == ""
    assert "[FC-3016]" in stderr
    assert str(generated.resolve()) in stderr
    assert "Reconnect" in stderr


def test_history_list_json_returns_empty_runs_for_existing_empty_root(tmp_path: Path) -> None:
    _setup_config(tmp_path)
    (tmp_path / "generated").mkdir()

    result = _invoke(tmp_path, ["list", "--json"])

    assert result.exit_code == 0
    assert result.stderr == ""
    assert json.loads(result.stdout) == {"runs": []}


@pytest.mark.parametrize("external", [False, True], ids=["contained", "external"])
def test_history_open_uses_exact_recorded_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, external: bool
) -> None:
    root = tmp_path / "workspace" if external else tmp_path
    generated = tmp_path / "persistent-generated" if external else root / "generated"
    report = _setup(root, generated_root=generated if external else None)
    opened: list[Path] = []
    monkeypatch.setattr(
        "frame_compare.cli.entry._maybe_open_report",
        lambda path: opened.append(path) is None or True,
    )
    result = _invoke(root, ["open", "Exact Run"])
    assert result.exit_code == 0
    assert opened == [report.resolve()]
    if external:
        assert opened[0] == generated / "Exact Run" / "report.html"
        assert not (root / "generated").exists()
    else:
        assert result.stdout.endswith("Opened report for run 'Exact Run'.\n")
        assert result.stdout[:2] in ("✓ ", "+ ")


@pytest.mark.parametrize("redirected", ["report.html", "run_result.toml", "run directory"])
def test_history_refuses_redirected_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, redirected: str
) -> None:
    root = tmp_path / "workspace"
    report = _setup(root)
    run_dir = report.parent
    target = tmp_path / "copied-artifact"
    if redirected == "run directory":
        run_dir.rename(target)
        _make_directory_redirect(run_dir, target)
    else:
        artifact = run_dir / redirected
        artifact.rename(target)
        try:
            artifact.symlink_to(target)
        except (OSError, NotImplementedError):
            pytest.skip("File symlinks are unavailable")

    opened: list[Path] = []

    def open_report(path: Path) -> bool:
        opened.append(path)
        return True

    monkeypatch.setattr("frame_compare.cli.entry._maybe_open_report", open_report)
    listed = _invoke(root, ["list", "--json"])
    assert listed.exit_code == 0
    (entry,) = json.loads(listed.stdout)["runs"]
    assert entry["report_available"] is False
    assert entry["status"] == ("completed" if redirected == "report.html" else "unavailable")

    assert _invoke(root, ["open", run_dir.name]).exit_code != 0
    assert opened == []

    if redirected == "run directory":
        if sys.platform == "win32":
            run_dir.rmdir()
        else:
            run_dir.unlink()
        target.rename(run_dir)
    else:
        artifact = run_dir / redirected
        artifact.unlink()
        target.rename(artifact)
    assert _invoke(root, ["open", run_dir.name]).exit_code == 0
    assert opened == [report.resolve()]


@pytest.mark.parametrize("outcome", [False, RuntimeError("browser secret")])
def test_history_open_browser_false_or_exception_is_typed_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: object
) -> None:
    _setup(tmp_path)

    def open_report(_path: Path) -> bool:
        if isinstance(outcome, Exception):
            raise outcome
        return False

    monkeypatch.setattr("frame_compare.cli.entry._maybe_open_report", open_report)
    result = _invoke(tmp_path, ["open", "Exact Run"])

    assert result.exit_code == 5
    assert result.stdout == ""
    assert "[FC-4020]" in result.stderr
    assert "browser secret" not in result.stderr


def test_history_open_oversized_record_is_typed_failure(tmp_path: Path) -> None:
    report = _setup(tmp_path)
    record_path = report.parent / "run_result.toml"
    payload = tomllib.loads(record_path.read_text(encoding="utf-8"))
    payload["duration_seconds"] = 10**400
    record_path.write_text(tomli_w.dumps(payload), encoding="utf-8")

    result = _invoke(tmp_path, ["open", "Exact Run"])

    assert result.exit_code == 5
    assert result.stdout == ""
    assert "[FC-4020]" in result.stderr
    assert "result record is unavailable" in result.stderr


def test_history_open_rejects_nonexact_name(tmp_path: Path) -> None:
    _setup(tmp_path)

    result = _invoke(tmp_path, ["open", "Exact"])

    assert result.exit_code == 4
    assert "Run was not found" in result.stderr


@pytest.mark.parametrize("command", ["list", "open"])
def test_history_uses_environment_selected_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    root = tmp_path / "workspace"
    report = _setup(root)
    selected = root / "config" / "config.toml"
    literal = root / "$FC_TEST_CONFIG"
    literal.write_text(CONFIG.replace('"generated"', '"wrong-generated"'), encoding="utf-8")
    (root / "wrong-generated").mkdir()
    opened: list[Path] = []

    def open_report(path: Path) -> bool:
        opened.append(path)
        return True

    monkeypatch.setattr("frame_compare.cli.entry._maybe_open_report", open_report)
    for value in (selected.relative_to(root), selected.resolve()):
        monkeypatch.setenv("FC_TEST_CONFIG", str(value))
        arguments = ["list", "--json"] if command == "list" else ["open", "Exact Run"]
        result = _invoke(root, [*arguments, "--config", literal.name])
        assert result.exit_code == 0, result.stderr
        if command == "list":
            assert [entry["name"] for entry in json.loads(result.stdout)["runs"]] == ["Exact Run"]
        else:
            assert opened.pop() == report.resolve()
            assert opened == []
