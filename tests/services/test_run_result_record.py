from __future__ import annotations

import os
import tomllib
from asyncio import CancelledError
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import tomli_w

from frame_compare.services.errors import HistoryAccessError, HistoryOpenError
from frame_compare.services.run_result_record import (
    RUN_RESULT_FILENAME,
    CompletedRunFacts,
    FailedRunFacts,
    RunResultRecord,
    completed_record,
    failed_record,
    list_history,
    read_run_result,
    resolve_history_report,
    resolve_run_directory,
    serialize_run_result,
    write_run_result,
)
from frame_compare.utils.run_warnings import RunWarning
from frame_compare.utils.types import WorkspacePaths


def _workspace(root: Path, run_dir: Path) -> WorkspacePaths:
    return WorkspacePaths(
        root=root,
        input_dir=root / "moved-inputs",
        generated_root=root / "generated",
        run_dir=run_dir,
        screenshots_dir=run_dir / "screenshots",
        generated_dir=run_dir / "generated",
        config_dir=root / "config",
        config_file=root / "config" / "config.toml",
        analysis_cache_dir=root / "generated" / "cache" / "analysis",
    )


def _record(root: Path, run_dir: Path, *, seconds: int = 10) -> RunResultRecord:
    started = datetime(2026, 7, 14, 12, tzinfo=UTC)
    report = run_dir / "report.html"
    report.write_text("ok", encoding="utf-8")
    return completed_record(
        workspace=_workspace(root, run_dir),
        facts=CompletedRunFacts(
            report_path=report,
            screenshot_dir=run_dir / "screenshots",
            clip_count=2,
            selected_frame_count=3,
            warnings=[RunWarning("sources", "warning", "secret=/Users/private token=abc")],
            metrics_cache_status="hit",
            phase_timings={"render": 2.0, "align": 1.0},
            slowpics_url="https://slow.pics/c/safe",
            slowpics_confirmation_status="confirmed",
        ),
        started_at=started,
        completed_at=started + timedelta(seconds=seconds),
    )


def test_completed_record_omits_memory_only_review_wait(tmp_path: Path) -> None:
    from frame_compare.orchestration.run_result_lifecycle import record_completed_run_result
    from frame_compare.orchestration.types import RunResult

    run_dir = tmp_path / "generated" / "run"
    run_dir.mkdir(parents=True)
    started = datetime(2026, 7, 14, 12, tzinfo=UTC)
    record_completed_run_result(
        workspace=_workspace(tmp_path, run_dir),
        result=RunResult(
            success=True,
            duration_seconds=60.0,
            phase_timings={"align": 50.0},
            vsview_review_seconds=42.5,
        ),
        started_at=started,
        completed_at=started + timedelta(seconds=60),
    )

    from frame_compare.services.run_result_record import read_run_result

    record = read_run_result(run_dir / "run_result.toml")
    assert record.phase_timings == {"align": 50.0}


def test_v1_round_trip_is_deterministic_and_redacted(tmp_path: Path) -> None:
    run_dir = tmp_path / "generated" / "run"
    run_dir.mkdir(parents=True)
    record = _record(tmp_path, run_dir)

    first = serialize_run_result(record)
    second = serialize_run_result(record)
    write_run_result(run_dir, record)

    assert first == second
    assert "secret" not in first
    assert "/Users/private" not in first
    assert "token=abc" not in first
    assert 'report_path = "report.html"' in first
    assert 'screenshot_dir = "screenshots"' in first
    assert first.index("align = 1.0") < first.index("render = 2.0")
    assert read_run_result(run_dir / "run_result.toml") == record


def test_run_record_accepts_only_canonical_slowpics_identifier_lengths(tmp_path: Path) -> None:
    run_dir = tmp_path / "generated" / "run"
    run_dir.mkdir(parents=True)
    url = "https://slow.pics/c/" + "a" * 128
    record = replace(_record(tmp_path, run_dir), slowpics_url=url)
    path = run_dir / RUN_RESULT_FILENAME

    write_run_result(run_dir, record)
    assert read_run_result(path) == record

    with pytest.raises(ValueError, match="must be a canonical https://slow.pics/c/ URL"):
        write_run_result(run_dir, replace(record, slowpics_url=url + "a"))
    assert read_run_result(path) == record


def test_read_run_result_rejects_slowpics_identifier_over_128_characters(tmp_path: Path) -> None:
    record = _record(tmp_path, tmp_path)
    payload = tomllib.loads(serialize_run_result(record))
    payload["slowpics"]["url"] = "https://slow.pics/c/" + "a" * 129
    path = tmp_path / RUN_RESULT_FILENAME
    path.write_text(tomli_w.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="must be a canonical https://slow.pics/c/ URL"):
        read_run_result(path)


@pytest.mark.parametrize(
    ("unsafe_url", "secret"),
    [
        ("https://user:secret@slow.pics/c/nope", "secret"),
        ("https://slow.pics/c/nope?token=secret", "secret"),
        ("https://slow.pics/c/nope#secret", "secret"),
        ("https://slow.pics:444/c/nope", "444"),
    ],
    ids=["credentials", "query", "fragment", "port"],
)
def test_completed_record_omits_unsafe_slowpics_urls(
    tmp_path: Path, unsafe_url: str, secret: str
) -> None:
    started = datetime(2026, 7, 14, 12, tzinfo=UTC)
    record = completed_record(
        workspace=_workspace(tmp_path, tmp_path / "generated" / "run"),
        facts=CompletedRunFacts(
            report_path=None,
            screenshot_dir=None,
            clip_count=2,
            selected_frame_count=3,
            warnings=[],
            metrics_cache_status="skipped",
            phase_timings={},
            slowpics_url=unsafe_url,
            slowpics_confirmation_status="confirmed",
        ),
        started_at=started,
        completed_at=started + timedelta(seconds=1),
    )

    assert record.slowpics_url is None
    assert secret not in serialize_run_result(record)


def test_atomic_write_failure_leaves_no_partial_or_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = tmp_path / "generated" / "run"
    run_dir.mkdir(parents=True)
    record = _record(tmp_path, run_dir)

    def fail_replace(_source: str, _target: Path) -> None:
        raise PermissionError("private-path-sentinel")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(PermissionError):
        write_run_result(run_dir, record)

    assert not (run_dir / "run_result.toml").exists()
    assert [path for path in run_dir.iterdir() if path.name.startswith(".run_result.toml.")] == []


def test_naive_lifecycle_times_follow_existing_run_info_utc_convention(tmp_path: Path) -> None:
    run_dir = tmp_path / "generated" / "run"
    run_dir.mkdir(parents=True)
    started = datetime(2026, 7, 14, 12)

    record = completed_record(
        workspace=_workspace(tmp_path, run_dir),
        facts=CompletedRunFacts(
            report_path=None,
            screenshot_dir=None,
            clip_count=1,
            selected_frame_count=1,
            warnings=[],
            metrics_cache_status="skipped",
            phase_timings={},
            slowpics_url=None,
            slowpics_confirmation_status="not_applicable",
        ),
        started_at=started,
        completed_at=started + timedelta(seconds=1),
    )

    assert record.started_at == datetime(2026, 7, 14, 12, tzinfo=UTC)


def test_failed_record_preserves_only_bounded_generic_warning_facts(tmp_path: Path) -> None:
    started = datetime(2026, 7, 14, 12, tzinfo=UTC)
    record = failed_record(
        error=RuntimeError("secret failure"),
        started_at=started,
        completed_at=started + timedelta(seconds=1),
        facts=FailedRunFacts(
            warnings=[
                RunWarning("sources", "warning", "token=secret"),
                RunWarning("sources", "warning", "path=/Users/private"),
            ]
        ),
    )

    assert record.warning_count == 2
    assert record.warning_summaries == (
        "A run warning was reported.",
        "A run warning was reported.",
    )
    serialized = serialize_run_result(record)
    assert "token=secret" not in serialized
    assert "/Users/private" not in serialized


@pytest.mark.parametrize(
    ("error", "name"),
    [
        (CancelledError(), "RUN_INTERRUPTED"),
        (KeyboardInterrupt(), "RUN_INTERRUPTED"),
        (RuntimeError("an ordinary error"), "INTERNAL_ERROR"),
    ],
)
def test_failed_record_serializes_interruption_without_changing_status(
    tmp_path: Path,
    error: BaseException,
    name: str,
) -> None:
    instant = datetime(2026, 7, 14, 12, tzinfo=UTC)
    record = failed_record(error=error, started_at=instant, completed_at=instant)
    payload = tomllib.loads(serialize_run_result(record))

    assert payload["version"] == 1
    assert payload["status"] == "failed"
    assert payload["failure"] == {
        "code": "FC-0001",
        "name": name,
        "category": "internal",
        "message": "The run failed because of an internal error.",
    }
    write_run_result(tmp_path, record)
    stored = read_run_result(tmp_path / RUN_RESULT_FILENAME)
    assert stored.was_interrupted is (name == "RUN_INTERRUPTED")


def test_failed_record_uses_run_relative_artifact_paths(tmp_path: Path) -> None:
    run_dir = tmp_path / "generated" / "run"
    run_dir.mkdir(parents=True)
    record = failed_record(
        error=RuntimeError("failed"),
        started_at=datetime(2026, 7, 14, 12, tzinfo=UTC),
        completed_at=datetime(2026, 7, 14, 12, 0, 1, tzinfo=UTC),
        facts=FailedRunFacts(
            report_path=run_dir / "report.html",
            screenshot_dir=run_dir / "screenshots",
        ),
        workspace=_workspace(tmp_path, run_dir),
    )

    assert record.report_path == "report.html"
    assert record.screenshot_dir == "screenshots"


def test_history_lists_supported_and_malformed_records_independently(tmp_path: Path) -> None:
    generated = tmp_path / "generated"
    valid = generated / "valid"
    legacy = generated / "legacy"
    broken = generated / "broken"
    for path in (valid, legacy, broken, generated / "cache"):
        path.mkdir(parents=True)
    write_run_result(valid, _record(tmp_path, valid, seconds=20))
    (broken / "run_result.toml").write_text("version = 99\n", encoding="utf-8")

    entries = list_history(generated)

    assert [(entry.name, entry.status) for entry in entries] == [
        ("valid", "completed_with_warnings"),
        ("broken", "unavailable"),
    ]
    assert entries[1].warning == "A run result record is unreadable or unsupported."
    assert not (legacy / "run_result.toml").exists()
    assert (broken / "run_result.toml").read_text(encoding="utf-8") == "version = 99\n"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("completed_at", "2026-07-14T11:59:59Z"),
        ("status", "failed"),
        ("status", "completed"),
        ("warning_count", 2),
        ("slowpics", {"outcome": "uploaded"}),
        ("slowpics", {"outcome": "declined", "url": "https://slow.pics/c/safe"}),
        ("slowpics", {"outcome": "uploaded", "url": "https://slow.pics/c/safe?"}),
    ],
    ids=[
        "reversed-times",
        "missing-failure",
        "warnings-on-completed",
        "summary-count",
        "missing-upload-url",
        "unexpected-upload-url",
        "noncanonical-upload-url",
    ],
)
def test_history_isolates_inconsistent_record(tmp_path: Path, field: str, value: object) -> None:
    generated = tmp_path / "generated"
    valid = generated / "valid"
    broken = generated / "broken"
    for path in (valid, broken):
        path.mkdir(parents=True)
    write_run_result(valid, _record(tmp_path, valid))
    payload = tomllib.loads(serialize_run_result(_record(tmp_path, broken)))
    payload[field] = value
    (broken / RUN_RESULT_FILENAME).write_text(tomli_w.dumps(payload), encoding="utf-8")

    assert [
        (entry.name, entry.status, entry.report_available) for entry in list_history(generated)
    ] == [
        ("valid", "completed_with_warnings", True),
        ("broken", "unavailable", False),
    ]
    with pytest.raises(HistoryOpenError, match="result record is unavailable"):
        resolve_history_report(generated, broken.name)


@pytest.mark.parametrize("version", [True, 1.0], ids=["boolean", "float"])
def test_history_rejects_noninteger_record_version(tmp_path: Path, version: bool | float) -> None:
    generated = tmp_path / "generated"
    run_dir = generated / "run"
    run_dir.mkdir(parents=True)
    payload = tomllib.loads(serialize_run_result(_record(tmp_path, run_dir)))
    payload["version"] = version
    (run_dir / RUN_RESULT_FILENAME).write_text(tomli_w.dumps(payload), encoding="utf-8")

    (entry,) = list_history(generated)

    assert entry.status == "unavailable"
    assert entry.warning == "A run result record is unreadable or unsupported."
    with pytest.raises(HistoryOpenError, match="result record is unavailable"):
        resolve_history_report(generated, run_dir.name)


@pytest.mark.parametrize(
    ("field", "value"),
    [("started_at", 0), ("completed_at", "0")],
    ids=["integer-started-at", "numeric-text-completed-at"],
)
def test_history_rejects_epoch_record_timestamp(
    tmp_path: Path, field: str, value: int | str
) -> None:
    generated = tmp_path / "generated"
    run_dir = generated / "run"
    run_dir.mkdir(parents=True)
    payload = tomllib.loads(serialize_run_result(_record(tmp_path, run_dir)))
    payload[field] = value
    (run_dir / RUN_RESULT_FILENAME).write_text(tomli_w.dumps(payload), encoding="utf-8")

    (entry,) = list_history(generated)

    assert entry.status == "unavailable"
    assert entry.report_available is False
    with pytest.raises(HistoryOpenError, match="result record is unavailable"):
        resolve_history_report(generated, run_dir.name)


def test_history_normalizes_explicit_record_timestamp_offsets(tmp_path: Path) -> None:
    generated = tmp_path / "generated"
    run_dir = generated / "run"
    run_dir.mkdir(parents=True)
    record = _record(tmp_path, run_dir)
    payload = tomllib.loads(serialize_run_result(record))
    payload["started_at"] = "2026-07-14T14:30:00+02:30"
    payload["completed_at"] = "2026-07-14T08:00:10-04:00"
    (run_dir / RUN_RESULT_FILENAME).write_text(tomli_w.dumps(payload), encoding="utf-8")

    (entry,) = list_history(generated)

    assert entry.status == record.status
    assert entry.started_at == record.started_at
    assert entry.completed_at == record.completed_at
    assert entry.started_at is not None and entry.started_at.tzinfo is UTC
    assert entry.completed_at is not None and entry.completed_at.tzinfo is UTC
    assert entry.report_available is True
    assert resolve_history_report(generated, run_dir.name) == run_dir / "report.html"


@pytest.mark.parametrize("field", ["duration_seconds", "phase_timings"])
def test_history_isolates_oversized_numeric_record(tmp_path: Path, field: str) -> None:
    generated = tmp_path / "generated"
    valid = generated / "valid"
    broken = generated / "broken"
    valid.mkdir(parents=True)
    broken.mkdir()
    write_run_result(valid, _record(tmp_path, valid))

    payload = tomllib.loads(serialize_run_result(_record(tmp_path, broken)))
    if field == "duration_seconds":
        payload[field] = 10**400
    else:
        payload[field] = {"render": 10**400}
    (broken / "run_result.toml").write_text(tomli_w.dumps(payload), encoding="utf-8")

    entries = list_history(generated)

    assert [(entry.name, entry.status) for entry in entries] == [
        ("valid", "completed_with_warnings"),
        ("broken", "unavailable"),
    ]
    assert entries[1].warning == "A run result record is unreadable or unsupported."


def test_history_report_remains_available_when_screenshots_are_missing(tmp_path: Path) -> None:
    generated = tmp_path / "generated"
    run_dir = generated / "run"
    run_dir.mkdir(parents=True)
    record = _record(tmp_path, run_dir)
    write_run_result(run_dir, record)

    entries = list_history(generated)

    assert entries[0].report_available is True
    assert resolve_history_report(generated, "run") == run_dir / "report.html"


def test_history_preserves_valid_record_when_report_check_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    generated = tmp_path / "generated"
    run_dir = generated / "run"
    run_dir.mkdir(parents=True)
    record = _record(tmp_path, run_dir)
    write_run_result(run_dir, record)

    report = run_dir / "report.html"
    original_lstat = Path.lstat

    def deny_report_check(path: Path) -> os.stat_result:
        if path == report:
            raise PermissionError("report cannot be inspected")
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", deny_report_check)

    (entry,) = list_history(generated)

    assert entry.status == record.status
    assert entry.started_at == record.started_at
    assert entry.completed_at == record.completed_at
    assert entry.duration_seconds == record.duration_seconds
    assert entry.report_available is False
    assert entry.warning is None
    with pytest.raises(HistoryOpenError, match="recorded report is missing"):
        resolve_history_report(generated, run_dir.name)


def test_run_relative_record_survives_moving_complete_run_folder(tmp_path: Path) -> None:
    source_root = tmp_path / "source-generated"
    source_run = source_root / "run"
    source_run.mkdir(parents=True)
    record = _record(tmp_path, source_run)
    write_run_result(source_run, record)

    destination_root = tmp_path / "destination-generated"
    destination_root.mkdir()
    destination_run = destination_root / "moved-run"
    source_run.rename(destination_run)

    entries = list_history(destination_root)

    assert [(entry.name, entry.status, entry.report_available) for entry in entries] == [
        ("moved-run", "completed_with_warnings", True)
    ]
    assert resolve_history_report(destination_root, "moved-run") == (
        destination_run / "report.html"
    )


def test_history_order_ties_use_exact_name(tmp_path: Path) -> None:
    generated = tmp_path / "generated"
    for name in ("b", "A", "z"):
        run_dir = generated / name
        run_dir.mkdir(parents=True)
        write_run_result(run_dir, _record(tmp_path, run_dir))

    assert [entry.name for entry in list_history(generated)] == ["A", "b", "z"]


def test_history_omits_recordless_run_info_folders(tmp_path: Path) -> None:
    generated = tmp_path / "generated"
    older = generated / "older"
    newer = generated / "newer"
    older.mkdir(parents=True)
    newer.mkdir()
    (older / "run_info.toml").write_text('created_at = "2026-07-13T12:00:00Z"\n', encoding="utf-8")
    (newer / "run_info.toml").write_text('created_at = "2026-07-14T12:00:00Z"\n', encoding="utf-8")

    entries = list_history(generated)

    assert entries == []


def test_history_missing_root_is_actionable_and_read_only(tmp_path: Path) -> None:
    generated = tmp_path / "external-generated"

    with pytest.raises(HistoryAccessError) as raised:
        list_history(generated)

    error = raised.value
    assert error.code == "FC-3016"
    assert str(generated.resolve()) in str(error)
    assert error.hint is not None
    assert "Reconnect" in error.hint
    assert "permissions" in error.hint
    assert not generated.exists()

    with pytest.raises(HistoryAccessError) as opening:
        resolve_run_directory(generated, "run")
    assert opening.value.code == "FC-3016"
    assert str(generated.resolve()) in str(opening.value)


def test_history_inaccessible_root_is_actionable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    generated = tmp_path / "generated"
    generated.mkdir()

    def deny_listing(_path: Path):
        raise PermissionError("history root unavailable")

    monkeypatch.setattr(Path, "iterdir", deny_listing)

    with pytest.raises(HistoryAccessError) as raised:
        list_history(generated)

    error = raised.value
    assert error.code == "FC-3016"
    assert str(generated.resolve()) in str(error)
    assert error.hint is not None
    assert "Reconnect" in error.hint


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX directory search permissions")
@pytest.mark.parametrize(
    "child_name", [None, "cache", "run"], ids=["empty", "cache-only", "populated"]
)
def test_history_listable_but_unsearchable_root_is_actionable(
    tmp_path: Path, child_name: str | None
) -> None:
    generated = tmp_path / "generated"
    generated.mkdir()
    children = [] if child_name is None else [generated / child_name]
    for child in children:
        child.mkdir()
    generated.chmod(0o400)
    try:
        if os.access(generated, os.X_OK):
            pytest.skip("directory search permissions are bypassed for this user")
        assert list(generated.iterdir()) == children
        with pytest.raises(HistoryAccessError) as raised:
            list_history(generated)
    finally:
        generated.chmod(0o700)

    error = raised.value
    assert error.code == "FC-3016"
    assert str(generated.resolve()) in str(error)
    assert error.hint is not None
    assert "Reconnect" in error.hint
    assert "permissions" in error.hint


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\\b", "/tmp/x", "C:\\x"])
def test_exact_run_name_validation_rejects_paths(tmp_path: Path, name: str) -> None:
    generated = tmp_path / "generated"
    generated.mkdir()
    with pytest.raises(HistoryAccessError):
        resolve_run_directory(generated, name)


def test_history_rejects_noncanonical_report_path_and_traversal(tmp_path: Path) -> None:
    generated = tmp_path / "generated"
    run_dir = generated / "run"
    run_dir.mkdir(parents=True)
    external = tmp_path / "external.html"
    external.write_text("outside", encoding="utf-8")
    record = _record(tmp_path, run_dir)

    for unsafe in ("../external.html", str(external)):
        payload = tomllib.loads(serialize_run_result(record))
        payload["report_path"] = unsafe
        (run_dir / "run_result.toml").write_text(
            __import__("tomli_w").dumps(payload), encoding="utf-8"
        )
        with pytest.raises(HistoryOpenError):
            resolve_history_report(generated, "run")

    link = run_dir / "linked.html"
    link.symlink_to(external)
    safe_payload = tomllib.loads(serialize_run_result(record))
    safe_payload["report_path"] = "generated/run/linked.html"
    (run_dir / "run_result.toml").write_text(
        __import__("tomli_w").dumps(safe_payload), encoding="utf-8"
    )
    with pytest.raises(HistoryOpenError):
        resolve_history_report(generated, "run")


def test_history_open_rejects_missing_report(tmp_path: Path) -> None:
    generated = tmp_path / "generated"
    run_dir = generated / "run"
    run_dir.mkdir(parents=True)
    record = _record(tmp_path, run_dir)
    report = run_dir / "report.html"
    report.unlink()
    write_run_result(run_dir, record)

    with pytest.raises(HistoryOpenError, match="missing"):
        resolve_history_report(generated, "run")

    entries = list_history(generated)
    assert len(entries) == 1
    assert entries[0].report_available is False


@pytest.mark.parametrize("failed", [False, True])
def test_run_record_interrupt_guard_allows_only_failure_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failed: bool,
) -> None:
    import asyncio

    from frame_compare.services.run_result_record import RUN_RESULT_FILENAME
    from frame_compare.utils.cancellation import _RunInterrupt, cancellation_checkpoint

    run_dir = tmp_path / "generated" / "run"
    run_dir.mkdir(parents=True)
    record = _record(tmp_path, run_dir)
    if failed:
        record = failed_record(
            error=asyncio.CancelledError(),
            started_at=record.started_at,
            completed_at=record.completed_at,
            facts=FailedRunFacts(),
            workspace=_workspace(tmp_path, run_dir),
        )
    real_fsync = os.fsync

    def cancel_at_fsync(fd: int) -> None:
        real_fsync(fd)
        task = asyncio.current_task()
        assert task is not None
        task.cancel()

    monkeypatch.setattr("frame_compare.utils.atomic_write.os.fsync", cancel_at_fsync)

    async def publish() -> None:
        if failed:
            write_run_result(run_dir, record)
        else:
            with pytest.raises(_RunInterrupt):
                write_run_result(run_dir, record)
        await cancellation_checkpoint()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(publish())
    target = run_dir / RUN_RESULT_FILENAME
    assert target.exists() is failed
    if failed:
        assert read_run_result(target).status == "failed"
    assert list(run_dir.glob(f".{RUN_RESULT_FILENAME}.*")) == []


@pytest.mark.parametrize("failed", [False, True], ids=["completed", "failed"])
@pytest.mark.parametrize(("count", "summary_count"), [(2, 2), (10, 8)])
def test_warning_record_bytes_preserve_count_cap_and_sanitization(
    tmp_path: Path,
    failed: bool,
    count: int,
    summary_count: int,
) -> None:
    started = datetime(2026, 7, 14, 12, tzinfo=UTC)
    warnings = [
        RunWarning("sources", "warning", "token=secret /Users/private") for _ in range(count)
    ]
    if failed:
        record = failed_record(
            error=RuntimeError("secret failure"),
            started_at=started,
            completed_at=started + timedelta(seconds=1),
            facts=FailedRunFacts(warnings=warnings),
        )
    else:
        record = completed_record(
            workspace=_workspace(tmp_path, tmp_path / "generated" / "run"),
            facts=CompletedRunFacts(
                report_path=None,
                screenshot_dir=None,
                clip_count=2,
                selected_frame_count=3,
                warnings=warnings,
                metrics_cache_status="skipped",
                phase_timings={},
                slowpics_url=None,
                slowpics_confirmation_status="not_applicable",
            ),
            started_at=started,
            completed_at=started + timedelta(seconds=1),
        )
    # Exact V1 bytes captured from ec2fc6ca; producer text never enters the record.
    expected = (
        "version = 1\n"
        + ('status = "failed"\n' if failed else 'status = "completed_with_warnings"\n')
        + 'started_at = "2026-07-14T12:00:00Z"\n'
        'completed_at = "2026-07-14T12:00:01Z"\nduration_seconds = 1.0\n'
        + (
            "clip_count = 0\nselected_frame_count = 0\n"
            if failed
            else "clip_count = 2\nselected_frame_count = 3\n"
        )
        + f"warning_count = {count}\nwarning_summaries = [\n"
        + '    "A run warning was reported.",\n' * summary_count
        + ']\nmetrics_cache_status = "skipped"\n\n[phase_timings]\n\n'
        '[slowpics]\noutcome = "not_uploaded"\n'
        + (
            '\n[failure]\ncode = "FC-0001"\nname = "INTERNAL_ERROR"\n'
            'category = "internal"\nmessage = "The run failed because of an internal error."\n'
            if failed
            else ""
        )
    )
    assert serialize_run_result(record).encode("utf-8") == expected.encode("utf-8")
    assert record.warning_count == count
    assert len(record.warning_summaries) == summary_count
    path = tmp_path / RUN_RESULT_FILENAME
    path.write_bytes(expected.encode("utf-8"))
    assert read_run_result(path) == record


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("x = " + "{x=" * 1500 + "0" + "}" * 1500, id="deep"),
        pytest.param("x = " + "1" * 5000, id="integer-limit"),
    ],
)
def test_parser_limits_isolate_history_and_refuse_open(tmp_path: Path, content: str) -> None:
    generated = tmp_path / "generated"
    valid = generated / "valid"
    broken = generated / "broken"
    valid.mkdir(parents=True)
    broken.mkdir()
    write_run_result(valid, _record(tmp_path, valid))
    path = broken / "run_result.toml"
    path.write_text(content, encoding="utf-8")
    entries = {entry.name: entry for entry in list_history(generated)}
    assert entries["valid"].report_available
    assert entries["broken"].status == "unavailable"
    with pytest.raises(HistoryOpenError):
        resolve_history_report(generated, "broken")
    assert path.read_text(encoding="utf-8") == content
