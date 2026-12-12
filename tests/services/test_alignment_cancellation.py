"""Application-owned cancellation across audio alignment work."""

from __future__ import annotations

import asyncio
import os
import selectors
import signal
import subprocess
import sys
import threading
import time
from fractions import Fraction
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest

from frame_compare.analysis.types import SelectionBreakdown
from frame_compare.orchestration import execution
from frame_compare.orchestration.execution_types import (
    ExecutionState,
    FramePlanPhaseOutput,
    RenderArtifacts,
    RenderPhaseOutput,
)
from frame_compare.orchestration.types import RunDependencies
from frame_compare.services import alignment, alignment_audio
from frame_compare.services.alignment_audio import (
    AudioStreamInfo,
    AudioStreamSelection,
    AudioStreamTimeline,
    ProbedStreams,
    VideoStreamStart,
)
from frame_compare.services.alignment_evidence import CollectionFailureCategory
from frame_compare.services.alignment_streaming import (
    CollectionCleanup,
    CollectionFacts,
    PairedAudioCollectionFailure,
    collect_paired_audio_chunks,
)
from frame_compare.services.errors import (
    AudioAlignmentCleanupError,
    raise_if_alignment_cancelled,
)
from frame_compare.services.types import AlignmentConfig
from frame_compare.utils.progress import NullProgressReporter
from frame_compare.utils.run_warnings import RunWarning
from frame_compare.utils.subproc import SubprocessCleanupError
from tests.orchestration.phase_task_helpers import _clip, _context, prep_for_context
from tests.run_request_support import make_run_request
from tests.services.alignment_request_test_support import alignment_request


async def _wait_until(event: threading.Event) -> None:
    for _ in range(200):
        if event.is_set():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("alignment worker did not reach the expected boundary")


def _stream() -> AudioStreamInfo:
    return AudioStreamInfo(
        audio_stream_index=0,
        absolute_stream_index=0,
        codec_name="pcm_f32le",
        channels=1,
        channel_layout="mono",
        sample_rate=8000,
        language=None,
        is_default=True,
        is_original=False,
        is_commentary=False,
        timeline=AudioStreamTimeline(
            start_time=Fraction(0),
            duration=Fraction(600),
            time_base=Fraction(1, 8000),
            duration_basis="duration_ts",
        ),
    )


def _selection() -> AudioStreamSelection:
    return AudioStreamSelection(
        stream=_stream(),
        video_start=VideoStreamStart(start_time=Fraction(0), basis="default_zero"),
    )


def _probe() -> ProbedStreams:
    selection = _selection()
    return ProbedStreams(audio=(selection.stream,), video_start=selection.video_start)


def _float_writer_argv() -> list[str]:
    script = (
        "import sys,time\n"
        "chunk = bytes(65536)\n"
        "out = sys.stdout.buffer\n"
        "try:\n"
        " while True:\n"
        "  out.write(chunk)\n"
        "  out.flush()\n"
        "  time.sleep(0.001)\n"
        "except (BrokenPipeError, ValueError):\n"
        " pass\n"
    )
    return [sys.executable, "-c", script]


def _paired_kwargs(
    consumer: Any,
    *,
    chunks: tuple[tuple[int, int], ...] = ((0, 8000),),
    cancellation: threading.Event | None = None,
) -> dict[str, Any]:
    return {
        "chunks": chunks,
        "lag_samples": 100,
        "consume_borrowed_chunk": consumer,
        "reference_limit_samples": 8_000_000,
        "comparison_limit_samples": 8_000_000,
        "total_timeout_seconds": 30.0,
        "stall_timeout_seconds": 5.0,
        "cancellation": cancellation,
    }


def test_outer_cancellation_reaches_collection_and_blocks_post_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reference = tmp_path / "reference.mkv"
    comparisons = [tmp_path / "comparison-a.mkv", tmp_path / "comparison-b.mkv"]
    reference.touch()
    for comparison in comparisons:
        comparison.touch()
    config = AlignmentConfig(cache_results=True, use_vsview=True)
    request = alignment_request(
        reference=reference,
        comparisons=comparisons,
        generated_dir=tmp_path,
    )
    pair_reached = threading.Event()
    calls: list[Path] = []

    def collect_until_cancelled(
        _reference: Path,
        comparison: Path,
        *,
        cancellation: threading.Event | None = None,
        **_kwargs: Any,
    ) -> Any:
        assert cancellation is not None
        calls.append(comparison)
        pair_reached.set()
        while not cancellation.is_set():
            time.sleep(0.001)
        raise_if_alignment_cancelled(cancellation)

    monkeypatch.setattr(alignment, "_estimate_audio_pair", collect_until_cancelled)
    diagnostics = MagicMock()
    review = MagicMock()
    cache_write = MagicMock()
    monkeypatch.setattr(alignment, "_write_run_diagnostics", diagnostics)
    monkeypatch.setattr(alignment, "maybe_launch_alignment_vsview", review)
    monkeypatch.setattr(alignment, "save_reusable_offsets", cache_write)

    async def run() -> None:
        task = asyncio.create_task(alignment.align_clips_from_request(request, config))
        await _wait_until(pair_reached)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())

    assert calls == [comparisons[0]]
    diagnostics.assert_not_called()
    review.assert_not_called()
    cache_write.assert_not_called()


@pytest.mark.anyio
async def test_repeated_cancellation_waits_for_worker_cleanup_and_preserves_cancellation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reference = tmp_path / "reference.mkv"
    comparison = tmp_path / "comparison.mkv"
    reference.touch()
    comparison.touch()
    config = AlignmentConfig(cache_results=False)
    request = alignment_request(
        reference=reference,
        comparisons=[comparison],
        generated_dir=tmp_path,
    )
    started = threading.Event()
    cleanup_release = threading.Event()

    def delayed_cleanup(*_args: Any, cancellation: threading.Event, **_kwargs: Any) -> Any:
        started.set()
        while not cancellation.is_set():
            time.sleep(0.001)
        cleanup_release.wait(timeout=2)
        raise_if_alignment_cancelled(cancellation)

    monkeypatch.setattr(alignment, "_estimate_audio_pair", delayed_cleanup)
    task = asyncio.create_task(alignment.align_clips_from_request(request, config))
    await _wait_until(started)
    task.cancel()
    await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.sleep(0.01)
    assert not task.done()
    cleanup_release.set()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.anyio
async def test_worker_error_racing_outer_cancellation_does_not_replace_cancellation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reference = tmp_path / "reference.mkv"
    comparison = tmp_path / "comparison.mkv"
    reference.touch()
    comparison.touch()
    config = AlignmentConfig(cache_results=False)
    request = alignment_request(
        reference=reference,
        comparisons=[comparison],
        generated_dir=tmp_path,
    )
    started = threading.Event()

    def fail_after_cancel(*_args: Any, cancellation: threading.Event, **_kwargs: Any) -> Any:
        started.set()
        while not cancellation.is_set():
            time.sleep(0.001)
        raise RuntimeError("worker failed during cancellation")

    monkeypatch.setattr(alignment, "_estimate_audio_pair", fail_after_cancel)
    task = asyncio.create_task(alignment.align_clips_from_request(request, config))
    await _wait_until(started)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("probe_error_type", "progress_error_type", "cancel"),
    [
        pytest.param(SubprocessCleanupError, None, False, id="probe-failure"),
        pytest.param(SubprocessCleanupError, None, True, id="during-cancellation"),
        pytest.param(SubprocessCleanupError, OSError, False, id="probe-and-progress-failure"),
        pytest.param(
            SubprocessCleanupError,
            OSError,
            True,
            id="probe-and-progress-failure-during-cancellation",
        ),
        pytest.param(None, OSError, False, id="progress-failure-after-success"),
        pytest.param(OSError, KeyboardInterrupt, False, id="probe-error-and-keyboard-interrupt"),
        pytest.param(OSError, asyncio.CancelledError, False, id="probe-error-and-cancelled-error"),
        pytest.param(
            SubprocessCleanupError,
            KeyboardInterrupt,
            False,
            id="cleanup-error-and-keyboard-interrupt",
        ),
        pytest.param(
            SubprocessCleanupError,
            asyncio.CancelledError,
            True,
            id="cleanup-error-and-cancelled-error",
        ),
    ],
)
async def test_optional_alignment_probe_and_progress_error_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    probe_error_type: type[Exception] | None,
    progress_error_type: type[BaseException] | None,
    cancel: bool,
) -> None:
    comparison = tmp_path / "comparison_videos" / "encode.mkv"
    ctx = _context(tmp_path, comparisons=[_clip(comparison, label="Encode")])
    comparison.touch()
    ctx.config.audio_alignment.use_vsview = False
    ctx.config.audio_alignment.reference_stream = None
    ctx.config.audio_alignment.comparison_streams = {}
    nested_progress = MagicMock(spec=NullProgressReporter)
    progress_error = (
        progress_error_type("could not complete nested progress") if progress_error_type else None
    )
    if progress_error is not None:
        nested_progress.complete_phase.side_effect = progress_error
    ctx.reporter = nested_progress
    state = ExecutionState()
    steps = execution.RunSteps(
        reporter=NullProgressReporter(), state=state, monotonic_timer=time.monotonic
    )
    request = make_run_request(
        root=tmp_path, config=ctx.config, skip_analysis=True, skip_metadata=True
    )
    prep = prep_for_context(ctx)
    deps = RunDependencies()
    started = threading.Event()
    cleanup_release = threading.Event()
    probe_error = probe_error_type("ffprobe failed") if probe_error_type else None

    def probe(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        assert "-read_intervals" not in argv
        started.set()
        if cancel:
            assert cleanup_release.wait(timeout=5)
        if probe_error is not None:
            raise probe_error
        # A valid stream with no duration ends the computation without decoding.
        return subprocess.CompletedProcess(
            argv, 0, b'{"streams":[{"index":0,"codec_type":"audio"}]}', b""
        )

    monkeypatch.setattr(alignment_audio, "run_subprocess", probe)
    monkeypatch.setattr(
        execution,
        "select_initial_frame_plan",
        lambda *_a, **_kw: FramePlanPhaseOutput(SelectionBreakdown(user=(0,))),
    )
    render = MagicMock(return_value=RenderPhaseOutput(RenderArtifacts((), None)))
    monkeypatch.setattr(execution, "run_render_phase", render)
    diagnostics = MagicMock()
    review = MagicMock()
    cache_write = MagicMock()
    monkeypatch.setattr(alignment, "_write_run_diagnostics", diagnostics)
    monkeypatch.setattr(alignment, "maybe_launch_alignment_vsview", review)
    monkeypatch.setattr(alignment, "save_reusable_offsets", cache_write)

    async def run() -> None:
        await execution.run_selection_steps(
            ctx, steps, request=request, prep=prep, state=state, deps=deps
        )
        await execution.run_output_steps(
            ctx, steps, request=request, prep=prep, state=state, deps=deps
        )

    if cancel:
        task = asyncio.create_task(run())
        try:
            await _wait_until(started)
            task.cancel()
            await asyncio.sleep(0.01)
            task.cancel()
            await asyncio.sleep(0.01)
            assert not task.done()
        finally:
            cleanup_release.set()
        run_steps = task
    else:
        # Await directly so a KeyboardInterrupt can be caught inside the event loop.
        run_steps = run()

    if isinstance(probe_error, SubprocessCleanupError):
        with pytest.raises(AudioAlignmentCleanupError) as caught:
            await run_steps

        assert caught.value.category == "cleanup_failed"
        assert caught.value.stage == "audio_probe"
        assert caught.value.__cause__ is probe_error
        render.assert_not_called()
    elif isinstance(progress_error, (KeyboardInterrupt, asyncio.CancelledError)):
        with pytest.raises(type(progress_error)) as caught:
            await run_steps

        assert caught.value is progress_error
        assert state.warnings == []
        render.assert_not_called()
    else:
        await run_steps
        assert state.warnings == [RunWarning("alignment", "warning", f"align: {progress_error}")]
        render.assert_called_once()

    nested_progress.complete_phase.assert_called_once_with(retain=False)
    diagnostics.assert_not_called()
    review.assert_not_called()
    cache_write.assert_not_called()


def test_prespawn_cancellation_delivers_no_pairs_and_completes_cleanup() -> None:
    cancellation = threading.Event()
    cancellation.set()
    delivered: list[int] = []

    def consumer(index: int, _reference: np.ndarray, _window: np.ndarray) -> None:
        delivered.append(index)

    result = collect_paired_audio_chunks(
        _float_writer_argv(),
        _float_writer_argv(),
        **_paired_kwargs(consumer, cancellation=cancellation),
    )

    assert isinstance(result, PairedAudioCollectionFailure)
    assert result.category == "cancelled"
    assert result.side is None
    assert delivered == []
    assert result.reference_cleanup.completed
    assert result.comparison_cleanup.completed


def test_in_flight_consumer_finishes_before_cancellation_is_observed() -> None:
    cancellation = threading.Event()
    entered = threading.Event()
    exited = threading.Event()

    def consumer(index: int, _reference: np.ndarray, _window: np.ndarray) -> None:
        assert index == 0
        entered.set()
        time.sleep(0.3)
        exited.set()

    def cancel_once_inside() -> None:
        assert entered.wait(timeout=10)
        cancellation.set()

    canceller = threading.Thread(target=cancel_once_inside, daemon=True)
    canceller.start()
    result = collect_paired_audio_chunks(
        _float_writer_argv(),
        _float_writer_argv(),
        **_paired_kwargs(consumer, cancellation=cancellation),
    )
    canceller.join(timeout=10)

    assert isinstance(result, PairedAudioCollectionFailure)
    assert result.category == "cancelled"
    assert exited.is_set()
    assert result.reference_cleanup.completed
    assert result.comparison_cleanup.completed


def _paired_failure(
    *,
    category: CollectionFailureCategory,
    reference_exited: bool = True,
    comparison_exited: bool = True,
) -> PairedAudioCollectionFailure:
    def facts() -> CollectionFacts:
        return CollectionFacts(
            emitted_sample_count=8000,
            emitted_byte_count=32000,
            retained_sample_count=8000,
            stderr_byte_count=0,
            stderr_retained=b"",
            stderr_truncated=False,
            elapsed_seconds=0.1,
            returncode=0,
        )

    def cleanup(exited: bool) -> CollectionCleanup:
        return CollectionCleanup(
            process_exited=exited,
            stdout_reader_joined=True,
            stderr_reader_joined=True,
            stdout_pipe_closed=True,
            stderr_pipe_closed=True,
            termination_requested=True,
            kill_requested=True,
            failure=None if exited else "process remained live after kill",
        )

    return PairedAudioCollectionFailure(
        category=category,
        side="reference",
        message=f"paired audio collection failed: {category}",
        reference_facts=facts(),
        comparison_facts=facts(),
        reference_cleanup=cleanup(reference_exited),
        comparison_cleanup=cleanup(comparison_exited),
    )


@pytest.mark.parametrize(
    "category, reference_exited, comparison_exited, expected_error, expected_category, detail",
    [
        pytest.param(
            "cancelled",
            False,
            True,
            AudioAlignmentCleanupError,
            "cancelled",
            None,
            id="cancelled_pair_with_incomplete_cleanup_raises_cleanup_error",
        ),
        pytest.param(
            "nonzero_exit",
            True,
            False,
            AudioAlignmentCleanupError,
            "nonzero_exit",
            "cleanup did not complete",
            id="incomplete_cleanup_after_failed_pair_is_fatal",
        ),
    ],
)
def test_pair_failure_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    category: CollectionFailureCategory,
    reference_exited: bool,
    comparison_exited: bool,
    expected_error: type[Exception],
    expected_category: str | None,
    detail: str | None,
) -> None:
    reference = tmp_path / "reference.mkv"
    comparison = tmp_path / "comparison.mkv"
    reference.touch()
    comparison.touch()
    request = alignment_request(
        reference=reference, comparisons=[comparison], generated_dir=tmp_path
    )
    monkeypatch.setattr(alignment_audio, "probe_streams", lambda _path, **_kwargs: _probe())

    def collect(*_args: Any, **_kwargs: Any) -> Any:
        return _paired_failure(
            category=category,
            reference_exited=reference_exited,
            comparison_exited=comparison_exited,
        )

    monkeypatch.setattr(alignment, "collect_paired_audio_chunks", collect)
    with pytest.raises(expected_error) as raised:
        alignment._estimate_audio_pair(
            reference,
            comparison,
            cache_settings=request.settings,
            fps_reference=Fraction(24),
            reference_request=request.reference,
            comparison_request=request.comparisons[0],
        )
    if expected_category is not None:
        assert isinstance(raised.value, AudioAlignmentCleanupError)
        assert raised.value.category == expected_category
    if detail is not None:
        assert detail in str(raised.value)


@pytest.mark.skipif(sys.platform == "win32", reason="os.kill(SIGINT) uses POSIX signal delivery")
def test_ctrl_c_cancels_alignment_cleanup_before_keyboard_interrupt(tmp_path: Path) -> None:
    reference = tmp_path / "reference.mkv"
    comparison = tmp_path / "comparison.mkv"
    reference.touch()
    comparison.touch()
    script = """
import faulthandler
faulthandler.dump_traceback_later(5)
import asyncio
import sys
import time
from pathlib import Path

from frame_compare.services import alignment
from frame_compare.services.errors import raise_if_alignment_cancelled
from frame_compare.services.types import AlignmentConfig
from tests.services.alignment_request_test_support import alignment_request

reference = Path(sys.argv[1])
comparison = Path(sys.argv[2])
config = AlignmentConfig(cache_results=False)
request = alignment_request(
    reference=reference,
    comparisons=[comparison],
    generated_dir=reference.parent,
)

print("ctrl_c_stage=imports-ready", file=sys.stderr, flush=True)

def block(**kwargs):
    print("ctrl_c_stage=worker-ready", file=sys.stderr, flush=True)
    print("ctrl_c_worker=ready", flush=True)
    cancellation = kwargs["cancellation"]
    while not cancellation.is_set():
        time.sleep(0.001)
    print("ctrl_c_stage=worker-cancelled", file=sys.stderr, flush=True)
    raise_if_alignment_cancelled(cancellation)

alignment._compute_requested_alignments = block

try:
    asyncio.run(alignment.align_clips_from_request(request, config))
except KeyboardInterrupt:
    print("ctrl_c_cleanup=ok", flush=True)
else:
    raise SystemExit("SIGINT did not become KeyboardInterrupt")
finally:
    faulthandler.cancel_dump_traceback_later()
"""
    # Keep process-directed SIGINT and the external sender used by Ctrl+C.
    # Readiness, cancellation, and worker cleanup share the same deadline.
    deadline = time.monotonic() + 10
    stderr_path = tmp_path / "alignment-child.stderr"
    with stderr_path.open("w+", encoding="utf-8") as stderr_file:
        process = subprocess.Popen(
            [sys.executable, "-c", script, str(reference), str(comparison)],
            stdout=subprocess.PIPE,
            stderr=stderr_file,
            text=True,
        )
        stdout = ""
        try:
            assert process.stdout is not None
            marker = b"ctrl_c_worker=ready\n"
            ready = bytearray()
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while len(ready) < len(marker):
                    assert selector.select(timeout=max(0, deadline - time.monotonic())), (
                        "alignment child did not report worker-ready before the deadline"
                    )
                    chunk = os.read(process.stdout.fileno(), len(marker) - len(ready))
                    assert chunk, "alignment child exited before reporting worker-ready"
                    ready.extend(chunk)
            assert ready == marker
            os.kill(process.pid, signal.SIGINT)
            stdout, _ = process.communicate(timeout=max(0, deadline - time.monotonic()))
        except (subprocess.TimeoutExpired, AssertionError) as error:
            process.kill()
            stdout, _ = process.communicate(timeout=3)
            stderr_file.seek(0)
            pytest.fail(
                f"alignment child failed: {error}; stdout={stdout!r}; stderr={stderr_file.read()!r}"
            )
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=3)
            if process.stdout is not None:
                process.stdout.close()
        stderr_file.seek(0)
        stderr = stderr_file.read()

    assert process.returncode == 0, stderr
    assert stdout.strip() == "ctrl_c_cleanup=ok"
    assert "ctrl_c_stage=worker-cancelled" in stderr
