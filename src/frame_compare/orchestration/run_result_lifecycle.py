"""Record the run outcome without masking the result of the comparison."""

from collections.abc import Callable
from contextlib import suppress
from datetime import datetime

import structlog

from frame_compare.orchestration.execution_types import ExecutionState
from frame_compare.services.run_result_record import build_run_record, write_run_result
from frame_compare.utils.cancellation import raise_if_cancelling
from frame_compare.utils.run_warnings import RunWarning

log = structlog.get_logger()

RUN_RESULT_WRITE_WARNING = RunWarning(
    "history", "warning", "history: run result could not be recorded"
)


def record_run_result(
    state: ExecutionState,
    *,
    started_at: datetime,
    completed_at: Callable[[], datetime],
    duration_seconds: float,
    error: BaseException | None = None,
) -> bool:
    if error is None:
        raise_if_cancelling()
    workspace = state.workspace
    if workspace is None or workspace.run_dir is None:
        return True

    artifacts = state.artifacts
    confirmation = artifacts.slowpics_upload_confirmation_status
    try:
        record = build_run_record(
            started_at=started_at,
            completed_at=completed_at(),
            duration_seconds=duration_seconds,
            clip_count=state.clip_count,
            selected_frame_count=state.selected_frame_count or 0,
            warning_count=len(state.preflight_warnings) + len(state.warnings),
            metrics_cache_status=artifacts.metrics_cache_status,
            phase_timings=state.phase_timings,
            run_dir=workspace.run_dir,
            report_path=artifacts.report_path,
            screenshot_dir=None if artifacts.render is None else artifacts.render.screenshot_dir,
            slowpics_url=artifacts.slowpics_url,
            slowpics_unpublished_outcome=(
                confirmation
                if error is None
                and (confirmation == "declined" or confirmation == "report_unavailable")
                else "not_uploaded"
            ),
            error=error,
        )
        write_run_result(workspace.run_dir, record)
    except Exception:
        with suppress(Exception):
            log.warning(
                "run_result_write_degraded", status="completed" if error is None else "failed"
            )
        return False
    return True
