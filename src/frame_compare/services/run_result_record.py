"""Versioned run-outcome persistence and read-only history discovery."""

from __future__ import annotations

import os
import re
import tomllib
from asyncio import CancelledError
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISDIR, S_ISREG
from typing import Annotated, Literal, Self

import tomli_w
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    field_serializer,
    field_validator,
    model_validator,
)

from frame_compare.errors import FrameCompareError
from frame_compare.services.errors import HistoryAccessError, HistoryOpenError
from frame_compare.services.slowpics_url import require_comparison_url
from frame_compare.utils.atomic_write import write_text_atomic
from frame_compare.utils.cancellation import raise_if_cancelling

RUN_RESULT_FILENAME = "run_result.toml"
_MAX_WARNING_SUMMARIES = 8
_INTERRUPTED_FAILURE_NAME = "RUN_INTERRUPTED"
_SAFE_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,79}$")

type RunStatus = Literal["completed", "completed_with_warnings", "failed"]
type HistoryStatus = RunStatus | Literal["unavailable"]
type FailureCategory = Literal[
    "configuration", "dependency", "input", "processing", "network", "internal"
]
type SlowpicsOutcome = Literal["not_uploaded", "uploaded", "declined", "report_unavailable"]

_FAILURE_MESSAGES: dict[FailureCategory, str] = {
    "configuration": "The run failed because the configuration was invalid.",
    "dependency": "The run failed because a required dependency was unavailable.",
    "input": "The run failed because an input could not be used.",
    "processing": "The run failed during media processing.",
    "network": "The run failed during a network operation.",
    "internal": "The run failed because of an internal error.",
}


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    name: str
    status: HistoryStatus
    started_at: datetime | None
    completed_at: datetime | None
    duration_seconds: float | None
    report_available: bool
    record: RunResultRecord | None = None
    warning: str | None = None


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _relative_path(value: object, field: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError(f"{field} must be a run-folder-relative POSIX path")
    if any(segment in ("", ".", "..") for segment in value.split("/")):
        raise ValueError(f"{field} contains an unsafe path segment")
    path = Path(value)
    windows = PureWindowsPath(value)
    if path.is_absolute() or windows.is_absolute() or windows.drive:
        raise ValueError(f"{field} must be relative")
    return path.as_posix()


def _safe_relative_path(path: Path | None, run_dir: Path | None) -> str | None:
    """Return a safe artifact path relative to its owning run folder."""
    if path is None or run_dir is None:
        return None
    try:
        relative = path.resolve().relative_to(run_dir.resolve())
        if not relative.parts:
            return None
        return _relative_path(relative.as_posix(), "artifact_path")
    except (OSError, RuntimeError, ValueError):
        return None


def _failure_category(error: BaseException) -> FailureCategory:
    if not isinstance(error, FrameCompareError):
        return "internal"
    category = error.code.removeprefix("FC-")[:1]
    return {
        "1": "configuration",
        "2": "dependency",
        "3": "input",
        "4": "processing",
        "5": "network",
    }.get(category, "internal")  # type: ignore[return-value]


def _failure_from_exception(error: BaseException) -> RunFailure:
    category = _failure_category(error)
    if isinstance(error, FrameCompareError):
        code = error.code if re.fullmatch(r"FC-[0-9]{4}", error.code) else "FC-0001"
        name = error.name if _SAFE_NAME.fullmatch(error.name) else "RUN_FAILED"
    else:
        code = "FC-0001"
        name = (
            _INTERRUPTED_FAILURE_NAME
            if isinstance(error, (CancelledError, KeyboardInterrupt))
            else "INTERNAL_ERROR"
        )
    return RunFailure(
        code=code,
        name=name,
        category=category,
        message=_FAILURE_MESSAGES[category],
    )


def write_run_result(run_dir: Path, record: RunResultRecord) -> None:
    """Atomically write one run outcome below an existing reserved run folder."""
    if not run_dir.is_dir():
        raise FileNotFoundError("reserved run folder is unavailable")
    write_text_atomic(
        run_dir / RUN_RESULT_FILENAME,
        serialize_run_result(record),
        encoding="utf-8",
        publish_guard=None if record.status == "failed" else raise_if_cancelling,
    )


_NonnegativeCount = Annotated[StrictInt, Field(ge=0)]
_NonnegativeSeconds = Annotated[StrictFloat, Field(ge=0, allow_inf_nan=False)]


class RunSlowpics(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    outcome: SlowpicsOutcome
    url: str | None = None

    @model_validator(mode="after")
    def validate_upload(self) -> Self:
        if (self.outcome == "uploaded") != (self.url is not None):
            raise ValueError("Only uploaded outcomes must include a slowpics.url")
        if self.url is not None:
            require_comparison_url(self.url)
        return self


class RunFailure(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    code: str
    name: str
    category: FailureCategory
    message: str


class RunResultRecord(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    version: Literal[1]
    status: RunStatus
    started_at: AwareDatetime
    completed_at: AwareDatetime
    duration_seconds: _NonnegativeSeconds
    clip_count: _NonnegativeCount
    selected_frame_count: _NonnegativeCount
    warning_count: _NonnegativeCount
    warning_summaries: tuple[str, ...]
    metrics_cache_status: Literal["skipped", "hit", "miss"]
    phase_timings: dict[str, _NonnegativeSeconds]
    slowpics: RunSlowpics
    report_path: str | None = None
    screenshot_dir: str | None = None
    failure: RunFailure | None = None

    @field_validator("version", mode="before")
    @classmethod
    def require_integer_version(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("run-result version must be an integer")
        return value

    @field_validator("started_at", "completed_at", mode="before")
    @classmethod
    def parse_timestamp(cls, value: object) -> datetime:
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if not isinstance(value, datetime) or value.utcoffset() is None:
            raise ValueError("run-result timestamp must be an aware ISO datetime")
        return value.astimezone(UTC)

    @field_serializer("started_at", "completed_at")
    def serialize_timestamp(self, value: datetime) -> str:
        return value.isoformat(timespec="seconds").replace("+00:00", "Z")

    @field_serializer("phase_timings")
    def serialize_phase_timings(self, timings: dict[str, float]) -> dict[str, float]:
        return dict(sorted(timings.items()))

    @model_validator(mode="after")
    def validate_outcome(self) -> Self:
        if self.completed_at < self.started_at:
            raise ValueError("Run completion precedes its start")
        if (self.status == "failed") != (self.failure is not None):
            raise ValueError("Only failed runs must include a failure table")
        if len(self.warning_summaries) != min(self.warning_count, _MAX_WARNING_SUMMARIES):
            raise ValueError("Run warning count and summaries disagree")
        if self.status != "failed" and (self.status == "completed_with_warnings") != (
            self.warning_count > 0
        ):
            raise ValueError("Run completion status and warning count disagree")
        return self

    @property
    def was_interrupted(self) -> bool:
        return (
            self.status == "failed"
            and self.failure is not None
            and self.failure.name == _INTERRUPTED_FAILURE_NAME
        )


def build_run_record(
    *,
    started_at: datetime,
    completed_at: datetime,
    duration_seconds: float,
    clip_count: int = 0,
    selected_frame_count: int = 0,
    warning_count: int = 0,
    metrics_cache_status: Literal["skipped", "hit", "miss"] = "skipped",
    phase_timings: dict[str, float] | None = None,
    run_dir: Path | None = None,
    report_path: Path | None = None,
    screenshot_dir: Path | None = None,
    slowpics_url: str | None = None,
    slowpics_unpublished_outcome: Literal["not_uploaded", "declined", "report_unavailable"] = (
        "not_uploaded"
    ),
    error: BaseException | None = None,
) -> RunResultRecord:
    """Build a sanitized record from facts owned by the run."""
    safe_url = None
    if slowpics_url is not None:
        try:
            safe_url = require_comparison_url(slowpics_url)
        except ValueError:
            slowpics_unpublished_outcome = "not_uploaded"
    started_at = _normalize_utc(started_at)
    status: RunStatus = "completed_with_warnings" if warning_count else "completed"
    if error is not None:
        status = "failed"
    return RunResultRecord(
        version=1,
        status=status,
        started_at=started_at,
        completed_at=max(started_at, _normalize_utc(completed_at)),
        duration_seconds=max(0.0, duration_seconds),
        clip_count=clip_count,
        selected_frame_count=selected_frame_count,
        warning_count=warning_count,
        warning_summaries=("A run warning was reported.",)
        * min(warning_count, _MAX_WARNING_SUMMARIES),
        metrics_cache_status=metrics_cache_status,
        phase_timings={key: max(0.0, value) for key, value in (phase_timings or {}).items()},
        report_path=_safe_relative_path(report_path, run_dir),
        screenshot_dir=_safe_relative_path(screenshot_dir, run_dir),
        slowpics=RunSlowpics(
            outcome="uploaded" if safe_url is not None else slowpics_unpublished_outcome,
            url=safe_url,
        ),
        failure=None if error is None else _failure_from_exception(error),
    )


def serialize_run_result(record: RunResultRecord) -> str:
    """Serialize the validated V1 record deterministically without null values."""
    return tomli_w.dumps(record.model_dump(exclude_none=True))


def read_run_result(path: Path) -> RunResultRecord:
    """Read and validate one result record."""
    if not S_ISREG(path.stat().st_mode):
        raise ValueError("run result is not a regular file")
    with path.open("rb") as handle:
        try:
            payload = tomllib.load(handle)
        except RecursionError:
            raise ValueError("run result exceeds TOML parser limits") from None
    for key in ("started_at", "completed_at"):
        if not isinstance(payload.get(key), str):
            raise ValueError("run-result timestamp must be ISO datetime text")
    return RunResultRecord.model_validate(payload)


_HISTORY_ROOT_HINT = (
    "Reconnect the selected generated-data location, correct its permissions, or "
    "choose another paths.generated_dir."
)


def _history_root_unavailable(root: Path) -> HistoryAccessError:
    """Build the actionable error for an unavailable selected history root."""
    return HistoryAccessError(
        f"Configured generated-data history root is unavailable: {root}",
        _HISTORY_ROOT_HINT,
    )


def _require_history_root(generated_root: Path) -> Path:
    """Resolve and verify the configured history root without creating it."""
    try:
        root = generated_root.resolve()
    except (OSError, RuntimeError) as exc:
        raise _history_root_unavailable(generated_root) from exc
    try:
        root.stat()
        if not root.is_dir():
            raise NotADirectoryError(root)
    except (OSError, RuntimeError) as exc:
        raise _history_root_unavailable(root) from exc
    return root


def _resolve_history_child(owner: Path, path: Path, *, directory: bool = False) -> Path:
    info = path.lstat()
    expected_type = S_ISDIR if directory else S_ISREG
    if not expected_type(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("History path is not a real directory or regular file")
    resolved = path.resolve(strict=True)
    if resolved.parent != owner:
        raise ValueError("History path is outside its owning directory")
    return resolved


def _canonical_history_report(run_dir: Path, report_path: str | None) -> Path:
    if report_path != "report.html":
        raise ValueError("History report path is not canonical")
    report = _resolve_history_child(run_dir, run_dir / report_path)
    if report.suffix.casefold() != ".html":
        raise ValueError("History report does not resolve to an HTML file")
    return report


def _history_entry(root: Path, run_dir: Path) -> HistoryEntry | None:
    try:
        resolved_dir = _resolve_history_child(root, run_dir, directory=True)
        record_path = _resolve_history_child(resolved_dir, resolved_dir / RUN_RESULT_FILENAME)
        record = read_run_result(record_path)
    except FileNotFoundError:
        return None
    except Exception:
        return HistoryEntry(
            run_dir.name,
            "unavailable",
            None,
            None,
            None,
            False,
            warning="A run result record is unreadable or unsupported.",
        )

    try:
        _canonical_history_report(resolved_dir, record.report_path)
        report_available = True
    except (OSError, RuntimeError, ValueError):
        report_available = False
    return HistoryEntry(
        run_dir.name,
        record.status,
        record.started_at,
        record.completed_at,
        record.duration_seconds,
        report_available,
        record=record,
    )


def list_history(generated_root: Path) -> list[HistoryEntry]:
    """List recorded immediate run-folder children newest first."""
    root = _require_history_root(generated_root)
    if os.name == "posix" and not os.access(root, os.X_OK):
        raise _history_root_unavailable(root)
    try:
        children = list(root.iterdir())
    except (OSError, RuntimeError) as exc:
        raise _history_root_unavailable(root) from exc
    entries: list[HistoryEntry] = []
    for child in children:
        if child.name == "cache" or any(
            ord(character) < 32 or ord(character) == 127 for character in child.name
        ):
            continue
        try:
            if not child.is_dir():
                continue
        except (OSError, RuntimeError) as exc:
            if (
                os.name == "posix"
                and isinstance(exc, PermissionError)
                and not os.access(root, os.X_OK)
            ):
                raise _history_root_unavailable(root) from exc
            entries.append(
                HistoryEntry(
                    child.name,
                    "unavailable",
                    None,
                    None,
                    None,
                    False,
                    warning="A run folder could not be inspected.",
                )
            )
            continue
        entry = _history_entry(root, child)
        if entry is not None:
            entries.append(entry)
    entries.sort(key=lambda entry: entry.name)
    entries.sort(
        key=lambda entry: (
            entry.completed_at or entry.started_at or datetime.min.replace(tzinfo=UTC)
        ),
        reverse=True,
    )
    return entries


def resolve_run_directory(generated_root: Path, run_name: str) -> Path:
    """Resolve an exact single-child run name beneath the generated root."""
    windows = PureWindowsPath(run_name)
    if (
        not run_name
        or run_name in (".", "..")
        or "/" in run_name
        or "\\" in run_name
        or Path(run_name).is_absolute()
        or windows.is_absolute()
        or bool(windows.drive)
        or any(ord(character) < 32 or ord(character) == 127 for character in run_name)
    ):
        raise HistoryAccessError(
            "Run name is invalid.", "Use an exact folder name shown by 'history list'."
        )
    root = _require_history_root(generated_root)
    candidate = root / run_name
    try:
        return _resolve_history_child(root, candidate, directory=True)
    except (FileNotFoundError, ValueError) as exc:
        raise HistoryAccessError(
            "Run was not found.", "Use an exact folder name shown by 'history list'."
        ) from exc
    except (OSError, RuntimeError) as exc:
        raise _history_root_unavailable(root) from exc


def resolve_history_report(generated_root: Path, run_name: str) -> Path:
    """Find the canonical report named by a run's result record."""
    run_dir = resolve_run_directory(generated_root, run_name)
    try:
        record_path = _resolve_history_child(run_dir, run_dir / RUN_RESULT_FILENAME)
        record = read_run_result(record_path)
    except FileNotFoundError as exc:
        raise HistoryOpenError(
            "This run has no result record.", "Only completed recorded reports can be opened."
        ) from exc
    except (OSError, RuntimeError, ValueError, OverflowError) as exc:
        raise HistoryOpenError(
            "This run's result record is unavailable.", "Inspect or recreate the run."
        ) from exc
    if record.report_path is None:
        raise HistoryOpenError(
            "This run has no recorded report.", "Enable report generation for a future run."
        )
    if record.report_path != "report.html":
        raise HistoryOpenError(
            "The result record does not name the canonical report.html.",
            "Inspect or recreate the run.",
        )
    try:
        return _canonical_history_report(run_dir, record.report_path)
    except (OSError, RuntimeError, ValueError) as exc:
        raise HistoryOpenError(
            "The recorded report is missing or unavailable.",
            "Check whether generated files were moved or redirected.",
        ) from exc
