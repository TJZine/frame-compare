from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import runpy
import signal
import site
import subprocess
import sys
import types
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

import pytest

from frame_compare.utils.subproc_errors import SubprocessCleanupError
from frame_compare.vs.source_index_cache import ManagedSourceIndexCache
from frame_compare.vsview.adapter import (
    VSViewAvailabilityStatus,
    VSViewConfig,
    VSViewSessionRequest,
    _build_vsview_child_env,
    _run_startup_probe,
    _run_vsview_command,
    _write_vsview_session_script,
    check_vsview_availability,
    launch_alignment_verification_session,
)
from frame_compare.vsview.alignment_overlay import LaunchOverlay
from frame_compare.vsview.alignment_review_contract import (
    ALIGNMENT_REVIEW_METADATA_VERSION,
    AlignmentReviewContractError,
    AlignmentReviewExpectedComparison,
    AlignmentReviewResult,
    ConfirmedAlignmentReviewDecision,
    alignment_review_session_from_script,
    read_alignment_review_result,
    write_alignment_review_result,
)
from frame_compare.vsview.alignment_selection import OpeningHint
from frame_compare.vsview.errors import VSViewError
from frame_compare.vsview.session_runtime import (
    PreviewSourceLoader,
    install_workspace_log_filter,
    load_preview_source,
)
from frame_compare.vsview.session_script import write_vsview_session_script
from tests.alignment_review_test_support import audio_review


def test_startup_probe_and_review_launcher_strip_explicit_credential_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FRAME_COMPARE_TMDB__API_KEY", "parent-secret")
    env = _build_vsview_child_env(no_color=True) | {
        "FRAME_COMPARE_SLOWPICS__WEBHOOK_URL": "override-secret",
        "FRAME_COMPARE_RUNTIME_KIND": "fixture-runtime",
    }
    command = [
        sys.executable,
        "-c",
        "import os; "
        "assert 'FRAME_COMPARE_TMDB__API_KEY' not in os.environ; "
        "assert 'FRAME_COMPARE_SLOWPICS__WEBHOOK_URL' not in os.environ; "
        "assert os.environ['FRAME_COMPARE_RUNTIME_KIND'] == 'fixture-runtime'; "
        "assert os.environ['NO_COLOR'] == '1'",
    ]
    assert _run_startup_probe(command, env=env).returncode == 0
    assert _run_vsview_command(command, env=env)[0] == 0


def test_oversize_preview_header_never_reaches_native_loader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "frame_compare.vsview.session_runtime.admit_source",
        MagicMock(side_effect=ValueError("33,177,600 pixels total")),
    )
    loader = MagicMock()
    with pytest.raises(ValueError, match="33,177,600 pixels total"):
        load_preview_source(cast(PreviewSourceLoader, loader), Path("clip.mkv"), None)
    loader.LWLibavSource.assert_not_called()


@pytest.mark.parametrize(
    ("available", "streams", "message"),
    [
        (False, [{"width": 1920, "height": 1080}], "ffprobe is required"),
        (True, [], "no verifiable video stream"),
        (True, [{"width": None, "height": 1080}], "dimensions could not be verified"),
    ],
)
def test_unproven_preview_dimensions_never_reach_native_loader(
    monkeypatch: pytest.MonkeyPatch,
    available: bool,
    streams: list[dict[str, object]],
    message: str,
) -> None:
    del available, streams
    monkeypatch.setattr(
        "frame_compare.vsview.session_runtime.admit_source",
        MagicMock(side_effect=ValueError(message)),
    )
    loader = MagicMock()
    with pytest.raises(ValueError, match=message):
        load_preview_source(cast(PreviewSourceLoader, loader), Path("clip.mkv"), None)
    loader.LWLibavSource.assert_not_called()


def _audio_review_map(offsets: dict[str, int | None]) -> dict[str, str]:
    return {key: audio_review(offset) for key, offset in offsets.items()}


def _session_request(tmp_path: Path) -> VSViewSessionRequest:
    return VSViewSessionRequest(
        reference=tmp_path / "ref.mkv",
        comparisons=[tmp_path / "comparison.mkv"],
        cache_dir=tmp_path,
        audio_review_by_key=_audio_review_map({"ref:comparison": 4}),
    )


def _mock_available_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "frame_compare.vsview.adapter.importlib.util.find_spec",
        lambda _name: object(),
    )
    entry_point = SimpleNamespace(
        name="frame-compare-alignment-review",
        value="frame_compare.vsview.alignment_review_panel",
    )
    monkeypatch.setattr(
        "frame_compare.vsview.adapter.importlib.metadata.entry_points",
        lambda **_kwargs: [entry_point],
    )


def test_child_environment_isolated_and_preserves_warning_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTHONWARNINGS", "error::ResourceWarning")
    monkeypatch.setenv("PYTHONPATH", "/caller/python-path")
    monkeypatch.setenv("PYTHONHOME", "/caller/python-home")
    monkeypatch.setenv("PYTHONSTARTUP", "/caller/startup.py")
    monkeypatch.setenv("PYTHONINSPECT", "1")
    monkeypatch.setenv("PYTHONUSERBASE", "/caller/user-base")
    monkeypatch.delenv("NO_COLOR", raising=False)
    parent_env = os.environ.copy()

    child_env = _build_vsview_child_env(no_color=True)

    assert child_env["PYTHONWARNINGS"] == "error::ResourceWarning"
    assert child_env["PYTHONSAFEPATH"] == "1"
    assert "PYTHONNOUSERSITE" not in child_env
    assert "PYTHONPATH" not in child_env
    assert "PYTHONHOME" not in child_env
    assert "PYTHONSTARTUP" not in child_env
    assert "PYTHONINSPECT" not in child_env
    if site.ENABLE_USER_SITE and not sys.flags.no_user_site:
        assert child_env["PYTHONUSERBASE"] == "/caller/user-base"
    else:
        assert "PYTHONUSERBASE" not in child_env
    assert child_env["NO_COLOR"] == "1"
    assert os.environ == parent_env


def test_windows_portable_child_env_relies_on_managed_embedded_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FRAME_COMPARE_RUNTIME_KIND", "windows-portable")
    monkeypatch.setenv("FRAME_COMPARE_MEDIA_RUNTIME_FINGERPRINT", "managed-fingerprint")
    monkeypatch.setenv("PYTHONPATH", r"C:\bundle\app\src;C:\bundle\app\site-packages")

    child_env = _build_vsview_child_env(no_color=False)

    assert child_env["FRAME_COMPARE_RUNTIME_KIND"] == "windows-portable"
    assert child_env["FRAME_COMPARE_MEDIA_RUNTIME_FINGERPRINT"] == "managed-fingerprint"
    assert "PYTHONPATH" not in child_env
    from tools.windows_portable.portable_runtime import embedded_search_path

    assert embedded_search_path("314").splitlines() == [
        b"python314.zip",
        b".",
        rb"..\app\site-packages",
        rb"..\app\src",
        b"import site",
    ]


@pytest.mark.parametrize(
    ("modules", "has_plugin", "expected"),
    [
        (frozenset({"vsview", "PySide6"}), True, VSViewAvailabilityStatus.AVAILABLE),
        (frozenset({"vsview", "PySide6"}), False, VSViewAvailabilityStatus.MISSING_PLUGIN),
        (frozenset({"vsview"}), True, VSViewAvailabilityStatus.MISSING_RUNTIME),
        (frozenset(), True, VSViewAvailabilityStatus.MISSING_RUNTIME),
    ],
)
def test_check_vsview_availability_requires_same_environment_panel(
    monkeypatch: pytest.MonkeyPatch,
    modules: frozenset[str],
    has_plugin: bool,
    expected: VSViewAvailabilityStatus,
) -> None:
    calls: list[str] = []

    def fake_find_spec(name: str) -> object | None:
        calls.append(name)
        return object() if name in modules else None

    monkeypatch.setattr("frame_compare.vsview.adapter.importlib.util.find_spec", fake_find_spec)
    entry_point = SimpleNamespace(
        name="frame-compare-alignment-review",
        value="frame_compare.vsview.alignment_review_panel",
    )
    monkeypatch.setattr(
        "frame_compare.vsview.adapter.importlib.metadata.entry_points",
        lambda **_kwargs: [entry_point] if has_plugin else [],
    )

    result = check_vsview_availability()

    assert result.status is expected
    assert result.is_available is (expected is VSViewAvailabilityStatus.AVAILABLE)
    assert calls == ["vsview", "PySide6"]


def test_check_vsview_availability_redacts_probe_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "frame_compare.vsview.adapter.importlib.util.find_spec",
        MagicMock(side_effect=ValueError("private details")),
    )

    result = check_vsview_availability()

    assert result.public_probe_failure_details() == {"exception_type": "ValueError"}
    assert result.public_probe_failure_reason() == "availability probe failed (ValueError)"
    assert "private details" not in result.public_probe_failure_reason()


@pytest.mark.parametrize(
    "python_args",
    [
        ("-c", "import json"),
        ("-m", "json.tool", "--help"),
    ],
)
def test_managed_python_children_ignore_hostile_inherited_python_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    python_args: tuple[str, ...],
) -> None:
    hostile_python_path = tmp_path / "hostile-python-path"
    hostile_python_path.mkdir()
    sitecustomize_marker = tmp_path / "hostile-sitecustomize-imported"
    shadow_marker = tmp_path / "hostile-json-imported"
    (hostile_python_path / "sitecustomize.py").write_text(
        f"from pathlib import Path\nPath({str(sitecustomize_marker)!r}).touch()\n",
        encoding="utf-8",
    )
    (hostile_python_path / "json.py").write_text(
        f"from pathlib import Path\nPath({str(shadow_marker)!r}).touch()\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", str(hostile_python_path))
    child_env = _build_vsview_child_env(no_color=False)

    returncode, _wait_seconds = _run_vsview_command(
        [sys.executable, *python_args],
        env=child_env,
    )

    assert returncode == 0
    assert not sitecustomize_marker.exists()
    assert not shadow_marker.exists()


def test_run_vsview_command_returns_measured_wait_with_fake_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import frame_compare.vsview.adapter as adapter

    clock = iter([100.0, 100.0, 142.5])
    monkeypatch.setattr(adapter, "monotonic", lambda: next(clock))

    class _FakeProcess:
        def __enter__(self) -> _FakeProcess:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            return 0

    monkeypatch.setattr(
        adapter, "spawn_owned_process", lambda *args, **kwargs: (_FakeProcess(), MagicMock())
    )

    returncode, wait_seconds = _run_vsview_command(["vsview"], env={})

    assert returncode == 0
    assert wait_seconds == pytest.approx(42.5)


def test_preloaded_vapoursynth_wins_over_hostile_generated_session_module(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    session = write_vsview_session_script(
        reference=Path("ref.mkv"),
        comparisons=[Path("comparison.mkv")],
        audio_review_by_key=_audio_review_map({"ref:comparison": 0}),
        cache_dir=workspace / "generated",
    )
    hostile_marker = tmp_path / "hostile-vapoursynth-imported"
    (session.parent / "vapoursynth.py").write_text(
        f"from pathlib import Path\nPath({str(hostile_marker)!r}).touch()\n"
        "raise RuntimeError('hostile VapourSynth shadow loaded')\n",
        encoding="utf-8",
    )

    runtime_dir = tmp_path / "selected-runtime"
    runtime_dir.mkdir()
    safe_marker = tmp_path / "selected-vapoursynth-imported"
    (runtime_dir / "vapoursynth.py").write_text(
        f"from pathlib import Path\nPath({str(safe_marker)!r}).touch()\ncore = object()\n",
        encoding="utf-8",
    )
    source_dir = Path(__file__).parents[2] / "src"
    probe_code = f"""
import sys
sys.path.insert(0, {str(source_dir)!r})
sys.path.insert(0, {str(runtime_dir)!r})
from frame_compare.vsview.launcher import preload_vapoursynth_runtime
preload_vapoursynth_runtime()
sys.path.insert(0, {str(session.parent)!r})
import vapoursynth
assert vapoursynth.__file__ == {str(runtime_dir / "vapoursynth.py")!r}
"""

    result = subprocess.run(
        [sys.executable, "-c", probe_code],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=10.0,
        env=_build_vsview_child_env(no_color=False),
        cwd=Path(sys.executable).resolve().parent,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert safe_marker.exists()
    assert not hostile_marker.exists()


@pytest.mark.parametrize("timeout", [False, True], ids=["missing-panel", "timeout"])
def test_startup_probe_failure_reports_reason_and_redacted_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, timeout: bool
) -> None:
    secret = "timeout-secret-token"
    monkeypatch.setenv("FRAME_COMPARE_SECRET", secret)
    _mock_available_runtime(monkeypatch)
    failure = (
        MagicMock(
            side_effect=subprocess.TimeoutExpired(
                [sys.executable], 10.0, stderr=f"waiting with {secret}".encode()
            )
        )
        if timeout
        else MagicMock(
            return_value=subprocess.CompletedProcess(
                [], 1, "", "RuntimeError: Frame Compare alignment panel entry point is unavailable"
            )
        )
    )
    monkeypatch.setattr("frame_compare.vsview.adapter._run_startup_probe", failure)
    monkeypatch.setattr(
        "frame_compare.vsview.adapter.spawn_owned_process",
        MagicMock(side_effect=AssertionError("Failed startup checks must not launch VSView")),
    )
    with pytest.raises(VSViewError) as excinfo:
        launch_alignment_verification_session(
            _session_request(tmp_path), VSViewConfig(enabled=True)
        )
    if timeout:
        assert excinfo.value.public_reason == "startup dependency check timed out"
        assert excinfo.value.startup_stderr == "waiting with <redacted>"
    else:
        assert excinfo.value.public_reason == "VSView failed its startup dependency check."
        assert "entry point is unavailable" in (excinfo.value.startup_stderr or "")


def test_launch_uses_managed_launcher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_available_runtime(monkeypatch)
    monkeypatch.setenv("PYTHONPATH", "/caller/python-path")
    monkeypatch.setenv("PYTHONHOME", "/caller/python-home")
    mock_run = MagicMock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr("frame_compare.vsview.adapter._run_startup_probe", mock_run)
    process = MagicMock()
    process.wait.return_value = 0
    spawn = MagicMock(return_value=(process, MagicMock()))
    monkeypatch.setattr("frame_compare.vsview.adapter.spawn_owned_process", spawn)

    session, _wait_seconds = launch_alignment_verification_session(
        _session_request(tmp_path),
        VSViewConfig(enabled=True),
    )

    flags = ["-P"] if site.ENABLE_USER_SITE and not sys.flags.no_user_site else ["-P", "-s"]
    assert spawn.call_args.args[0] == [
        sys.executable,
        *flags,
        "-m",
        "frame_compare.vsview.launcher",
        str(session.script_path),
    ]
    launch_env = spawn.call_args.kwargs["env"]
    assert "PYTHONPATH" not in launch_env
    assert "PYTHONHOME" not in launch_env
    assert launch_env["PYTHONSAFEPATH"] == "1"
    assert "PYTHONNOUSERSITE" not in launch_env
    process.terminate.assert_not_called()
    process.kill.assert_not_called()


def test_disabled_launch_writes_vsview_named_session_without_starting_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    availability = MagicMock(side_effect=AssertionError("disabled launch must not probe"))
    monkeypatch.setattr("frame_compare.vsview.adapter.check_vsview_availability", availability)

    session, wait_seconds = launch_alignment_verification_session(
        _session_request(tmp_path),
        VSViewConfig(enabled=False),
    )

    assert wait_seconds == 0.0
    assert session.script_path.parent == tmp_path / "vsview_sessions"
    assert session.script_path.name.startswith("vsview_ref_")
    assert session.result_path.name.endswith(".alignment-result.json")


def test_session_setup_contract_failure_raises_typed_vsview_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract_failure = AlignmentReviewContractError("invalid VSView session script filename")
    monkeypatch.setattr(
        "frame_compare.vsview.adapter.alignment_review_session_from_script",
        MagicMock(side_effect=contract_failure),
    )

    with pytest.raises(VSViewError, match="VSView session setup failed"):
        launch_alignment_verification_session(
            _session_request(tmp_path),
            VSViewConfig(enabled=False),
        )


def test_launch_timeout_terminates_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_available_runtime(monkeypatch)
    monkeypatch.setattr("frame_compare.vsview.adapter._REVIEW_PROCESS_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(
        "frame_compare.vsview.adapter._run_startup_probe",
        MagicMock(return_value=subprocess.CompletedProcess([], 0, "", "")),
    )
    process = MagicMock()
    process.wait.side_effect = [subprocess.TimeoutExpired(["vsview"], 1)]
    process_tree = MagicMock()
    monkeypatch.setattr(
        "frame_compare.vsview.adapter.spawn_owned_process",
        MagicMock(return_value=(process, process_tree)),
    )

    with pytest.raises(VSViewError, match="timed out"):
        launch_alignment_verification_session(
            _session_request(tmp_path),
            VSViewConfig(enabled=True),
        )

    process_tree.reap.assert_called_once_with(process)
    process.terminate.assert_not_called()


@pytest.mark.parametrize(
    "wait_error",
    [
        pytest.param(subprocess.TimeoutExpired(["vsview"], 1), id="timeout"),
        pytest.param(asyncio.CancelledError(), id="cancellation"),
    ],
)
def test_launch_preserves_tree_cleanup_failure_after_failed_wait(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wait_error: BaseException,
) -> None:
    _mock_available_runtime(monkeypatch)
    monkeypatch.setattr("frame_compare.vsview.adapter._REVIEW_PROCESS_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(
        "frame_compare.vsview.adapter._run_startup_probe",
        MagicMock(return_value=subprocess.CompletedProcess([], 0, "", "")),
    )
    process = MagicMock()
    process.wait.side_effect = [
        wait_error,
        subprocess.TimeoutExpired(["vsview"], 1),
        0,
    ]
    process_tree = MagicMock()
    process_tree.reap.side_effect = RuntimeError("tree cleanup unavailable")
    monkeypatch.setattr(
        "frame_compare.vsview.adapter.spawn_owned_process",
        MagicMock(return_value=(process, process_tree)),
    )

    with pytest.raises(SubprocessCleanupError, match="could not reap the VSView process tree"):
        launch_alignment_verification_session(
            _session_request(tmp_path),
            VSViewConfig(enabled=True),
        )

    process.terminate.assert_called_once_with()
    process.kill.assert_called_once_with()
    assert all(call.kwargs == {"timeout": 5.0} for call in process.wait.call_args_list[1:])


def test_run_vsview_command_reaps_child_after_interruption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = MagicMock()
    process.wait.side_effect = [KeyboardInterrupt()]
    process_tree = MagicMock()
    monkeypatch.setattr(
        "frame_compare.vsview.adapter.spawn_owned_process",
        MagicMock(return_value=(process, process_tree)),
    )

    with pytest.raises(KeyboardInterrupt):
        _run_vsview_command(["vsview"], env={})

    process_tree.reap.assert_called_once_with(process)
    process.terminate.assert_not_called()


@pytest.mark.skipif(os.name == "nt", reason="SIGINT wait interruption is POSIX-specific")
def test_real_child_is_reaped_after_interruption(tmp_path: Path) -> None:
    marker = tmp_path / "child.pid"
    child_code = (
        "import os, time\n"
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text(str(os.getpid()), encoding='ascii')\n"
        "time.sleep(60)\n"
    )
    helper_code = (
        "import os, signal, sys, threading, time\n"
        "from pathlib import Path\n"
        "from frame_compare.vsview.adapter import _run_vsview_command\n"
        "marker = Path(sys.argv[1])\n"
        "child_code = sys.argv[2]\n"
        "def interrupt_parent():\n"
        "    startup_deadline = time.monotonic() + 2.0\n"
        "    while not marker.exists() and time.monotonic() < startup_deadline:\n"
        "        time.sleep(0.01)\n"
        "    os.kill(os.getpid(), signal.SIGINT)\n"
        "threading.Thread(target=interrupt_parent, daemon=True).start()\n"
        "try:\n"
        "    _run_vsview_command([sys.executable, '-c', child_code], env=os.environ.copy())\n"
        "except KeyboardInterrupt:\n"
        "    deadline = time.monotonic() + 2.0\n"
        "    while not marker.exists() and time.monotonic() < deadline:\n"
        "        time.sleep(0.01)\n"
        "    if not marker.exists():\n"
        "        raise SystemExit('child startup marker was not written before the deadline')\n"
        "    child_pid = int(marker.read_text(encoding='ascii'))\n"
        "    while time.monotonic() < deadline:\n"
        "        try:\n"
        "            os.kill(child_pid, 0)\n"
        "        except ProcessLookupError:\n"
        "            raise SystemExit(0)\n"
        "        time.sleep(0.01)\n"
        "    raise SystemExit('child still exists after interruption cleanup')\n"
        "else:\n"
        "    raise SystemExit('expected KeyboardInterrupt')\n"
    )

    runner = subprocess.Popen(
        [sys.executable, "-c", helper_code, str(marker), child_code],
        cwd=Path(__file__).parents[2],
        env=os.environ.copy(),
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        try:
            stdout, stderr = runner.communicate(timeout=5.0)
        except subprocess.TimeoutExpired as exc:
            pytest.fail(f"interruption helper exceeded bound: {exc}")
        assert runner.returncode == 0, f"stdout={stdout!r}\nstderr={stderr!r}"
    finally:
        if runner.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(runner.pid, signal.SIGKILL)
            runner.wait(timeout=2.0)
        if marker.exists():
            child_pid = int(marker.read_text(encoding="ascii"))
            with suppress(ProcessLookupError):
                os.kill(child_pid, signal.SIGKILL)


def _execute_generated_script(
    *,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    comparison_stems: tuple[str, ...],
    audio_review_by_key: dict[str, str],
    frame_props_by_stem: dict[str, dict[str, str | int | float]] | None = None,
    presentation_names_by_stem: dict[str, str] | None = None,
    unusable_index_stems: set[str] | None = None,
    successful_index_stems: set[str] | None = None,
    cache_free_failure_stems: set[str] | None = None,
    admission_scan_calls: list[Path] | None = None,
    scan_frame_geometry: bool = False,
    output_sink: list[tuple[str, int, str]] | None = None,
    overlay_sink: list[LaunchOverlay] | None = None,
    legacy_index_payload: bool = False,
) -> tuple[
    list[tuple[str, int, str]],
    list[dict[str, object]],
    dict[str, dict[str, int]],
    list[tuple[str, str | None, int | None]],
]:
    reference = tmp_path / "ref.mkv"
    comparisons = [tmp_path / f"{stem}.mkv" for stem in comparison_stems]
    reference.touch()
    for comparison in comparisons:
        comparison.touch()

    output_calls = output_sink if output_sink is not None else []
    output_metadata: list[dict[str, object]] = []
    applied_props: dict[str, dict[str, int]] = {}
    loader_calls: list[tuple[str, str | None, int | None]] = []
    default_props: dict[str, dict[str, str | int | float]] = {
        stem: {"_Matrix": 1, "_Transfer": 1, "_Primaries": 1, "_Range": 0}
        for stem in ("ref", *comparison_stems)
    }
    default_props.update(frame_props_by_stem or {})
    rejected_indexes = unusable_index_stems or set()
    managed_indexes = rejected_indexes | (successful_index_stems or set())
    rejected_cache_free = cache_free_failure_stems or set()
    cache_owner = ManagedSourceIndexCache(tmp_path.resolve() / "generated")
    source_indexes: dict[Path, Path] = {}
    admission = MagicMock(geometry_probe_token="a" * 64)
    if admission_scan_calls is not None:
        admission.scan.side_effect = lambda path, **_kwargs: admission_scan_calls.append(path)

    def seed_index(_source: Path, cache: int, index: Path) -> bool:
        assert cache == 1
        index.write_bytes(b"managed")
        return True

    for path in (reference, *comparisons):
        if path.stem in managed_indexes:
            assert cache_owner.try_load(
                path, seed_index, admission=admission, scan_frame_geometry=scan_frame_geometry
            )
            index = cache_owner.validated_index(path)
            assert index is not None
            source_indexes[path] = index

    class FakeClip:
        def __init__(self, stem: str) -> None:
            self.stem = stem
            self.width = 1920
            self.height = 1080
            self.num_frames = 20_000
            self.fps = SimpleNamespace(numerator=24, denominator=1)

    clips = {stem: FakeClip(stem) for stem in ("ref", *comparison_stems)}

    class FakeLsmas:
        def LWLibavSource(
            self,
            path: str,
            *,
            cachefile: str | None = None,
            cache: int | None = None,
            cachedir: str | None = None,
            ff_options: str | None = None,
        ) -> FakeClip:
            assert ff_options == "max_pixels=33177600"
            stem = Path(path).stem
            private_cache = cachefile is not None and Path(cachefile).name == "disabled.lwi"
            loader_calls.append((stem, None if private_cache else cachefile, cache))
            assert cache == 0
            if private_cache:
                assert cachefile is not None
                assert not Path(cachefile).exists()
                assert cachedir is None
            else:
                assert cachefile is not None
                assert cachedir is None
                assert cachefile == str(source_indexes[Path(path)])
            if not private_cache and stem in rejected_indexes:
                raise RuntimeError("failed to construct index")
            if cache == 0 and stem in rejected_cache_free:
                raise RuntimeError("cache-free fallback failed")
            return clips[stem]

    class FakeStd:
        def AssumeFPS(self, clip: FakeClip, *, fpsnum: int, fpsden: int) -> FakeClip:
            assert (fpsnum, fpsden) == (24, 1)
            return clip

        def SetFrameProps(self, clip: FakeClip, **props: int) -> FakeClip:
            applied_props[clip.stem] = props
            return clip

    core = SimpleNamespace(lsmas=FakeLsmas(), std=FakeStd())
    fake_vapoursynth = types.ModuleType("vapoursynth")
    fake_vapoursynth.core = core  # pyright: ignore[reportAttributeAccessIssue]
    fake_vsview = types.ModuleType("vsview")

    def set_output(clip: FakeClip, index: int, name: str, *, hdr: bool, **kwargs: object) -> None:
        assert hdr is False
        output_calls.append((clip.stem, index, name))
        output_metadata.append(kwargs)

    fake_vsview.set_output = set_output  # pyright: ignore[reportAttributeAccessIssue]
    monkeypatch.setitem(sys.modules, "vapoursynth", fake_vapoursynth)
    monkeypatch.setitem(sys.modules, "vsview", fake_vsview)
    monkeypatch.setattr(
        "frame_compare.vsview.session_runtime.admit_source",
        lambda _path, **_kwargs: admission,
    )

    def capture_overlay(_core, clip, model, *, warn):
        del warn
        if overlay_sink is not None:
            overlay_sink.append(model)
        return clip

    monkeypatch.setattr(
        "frame_compare.vsview.session_runtime.apply_alignment_overlay", capture_overlay
    )

    generated_root = cache_owner.generated_root
    session_path = _write_vsview_session_script(
        VSViewSessionRequest(
            reference=reference,
            comparisons=comparisons,
            audio_review_by_key=audio_review_by_key,
            cache_dir=generated_root / "run" / "generated",
            frame_props_by_stem=default_props,
            presentation_names_by_stem=presentation_names_by_stem,
            source_indexes=source_indexes,
            source_index_generated_root=generated_root,
            scan_frame_geometry=scan_frame_geometry,
        )
    )
    script = session_path.read_text(encoding="utf-8")
    if legacy_index_payload:
        legacy = tmp_path / "ref.mkv.frame-compare-old.lwi"
        legacy.write_bytes(b"legacy")
        script = script.replace(
            "run_session(SESSION_DATA,",
            f"SESSION_DATA['reference']['index_path'] = {str(legacy)!r}\nrun_session(SESSION_DATA,",
        )
    exec(
        compile(script, "<vsview-generated>", "exec"),
        {
            "__name__": "vsview_loaded_script",
            "__file__": str(tmp_path / f"session_{'1' * 32}.py"),
        },
    )
    return output_calls, output_metadata, applied_props, loader_calls


@pytest.mark.parametrize(
    "metadata_version",
    [None, ALIGNMENT_REVIEW_METADATA_VERSION - 1, ALIGNMENT_REVIEW_METADATA_VERSION + 1],
    ids=["unstamped", "older", "newer"],
)
def test_generated_session_requires_current_metadata_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    metadata_version: int | None,
) -> None:
    script = write_vsview_session_script(
        reference=tmp_path / "ref.mkv",
        comparisons=[tmp_path / "a.mkv"],
        audio_review_by_key={"ref:a": audio_review(0)},
        cache_dir=tmp_path,
    )
    source = script.read_text(encoding="utf-8")
    stamp = f", metadata_version={ALIGNMENT_REVIEW_METADATA_VERSION}"
    assert source.count(stamp) == 1
    replacement = "" if metadata_version is None else f", metadata_version={metadata_version}"
    script.write_text(source.replace(stamp, replacement), encoding="utf-8")

    media_loader = MagicMock(side_effect=AssertionError("loaded media for an unsupported script"))
    monkeypatch.setattr("frame_compare.vsview.session_runtime.load_preview_source", media_loader)
    output_registrar = MagicMock()
    viewer = types.ModuleType("vsview")
    monkeypatch.setattr(viewer, "set_output", output_registrar, raising=False)
    monkeypatch.setitem(sys.modules, "vsview", viewer)
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(script))

    assert stopped.value.code == 1
    err = capsys.readouterr().err
    assert "Alignment review requires a newly generated session." in err
    assert f"this version requires v{ALIGNMENT_REVIEW_METADATA_VERSION}." in err
    if metadata_version is not None:
        assert f"This session uses metadata v{metadata_version};" in err
    assert "VSView is open" not in err
    media_loader.assert_not_called()
    output_registrar.assert_not_called()


def test_adapter_writer_emits_parent_source_index_root(
    tmp_path: Path,
) -> None:
    import ast

    generated_root = (tmp_path / "workspace-generated").resolve()
    run_generated = generated_root / "run-20261110" / "generated"
    cache = ManagedSourceIndexCache(generated_root)
    reference = tmp_path / "ref.mkv"
    comparison = tmp_path / "comparison.mkv"
    reference.touch()
    comparison.touch()
    admission = MagicMock(geometry_probe_token="a" * 64)

    def create_index(_source: Path, _cache: int, index: Path) -> bool:
        index.write_bytes(b"managed")
        return True

    indexes = {}
    for source in (reference, comparison):
        assert cache.try_load(source, create_index, admission=admission)
        index = cache.validated_index(source)
        assert index is not None
        indexes[source] = index

    script_path = _write_vsview_session_script(
        VSViewSessionRequest(
            reference=reference,
            comparisons=[comparison],
            audio_review_by_key=_audio_review_map({"ref:comparison": 0}),
            cache_dir=run_generated,
            source_indexes=indexes,
            source_index_generated_root=cache.generated_root,
        )
    )
    assignment = next(
        node
        for node in ast.parse(script_path.read_text(encoding="utf-8")).body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "SESSION_DATA"
    )
    payload = next(
        node.value
        for node in ast.walk(assignment)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    )
    data = json.loads(payload)

    emitted_root = Path(data["source_index_generated_root"])
    assert emitted_root == cache.generated_root
    emitted_cache = ManagedSourceIndexCache(emitted_root)
    assert emitted_cache.validated_index(reference) == Path(data["reference"]["managed_index_path"])
    assert emitted_cache.validated_index(comparison) == Path(
        data["targets"]["comparison"]["managed_index_path"]
    )


def test_generated_session_registers_named_outputs_in_input_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_calls, output_metadata, _props, loader_calls = _execute_generated_script(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        comparison_stems=("zeta", "alpha"),
        audio_review_by_key=_audio_review_map({"ref:zeta": 4, "ref:alpha": None}),
        legacy_index_payload=True,
    )

    assert output_calls == [
        ("ref", 0, "Reference"),
        ("zeta", 1, "Comparison 1"),
        ("alpha", 2, "Comparison 2"),
    ]
    assert loader_calls == [(stem, None, 0) for stem in ("ref", "zeta", "alpha")]
    assert (tmp_path / "ref.mkv.frame-compare-old.lwi").read_bytes() == b"legacy"
    assert [metadata["frame_compare_output_role"] for metadata in output_metadata] == [
        "reference",
        "comparison",
        "comparison",
    ]
    assert "frame_compare_comparison_ordinal" not in output_metadata[0]
    assert "frame_compare_alignment_key" not in output_metadata[0]
    assert "frame_compare_audio_review" not in output_metadata[0]
    assert [metadata["frame_compare_comparison_ordinal"] for metadata in output_metadata[1:]] == [
        1,
        2,
    ]
    assert {metadata["frame_compare_contract_version"] for metadata in output_metadata} == {
        ALIGNMENT_REVIEW_METADATA_VERSION
    }
    assert {metadata["frame_compare_session_id"] for metadata in output_metadata} == {"1" * 32}


@pytest.mark.parametrize("scan_frame_geometry", [False, True])
def test_generated_session_passes_validated_indexes_read_only_and_retries_privately(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scan_frame_geometry: bool,
) -> None:
    admission_scan_calls: list[Path] = []
    output_calls, _metadata, _props, loader_calls = _execute_generated_script(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        comparison_stems=("a",),
        audio_review_by_key=_audio_review_map({"ref:a": 0}),
        unusable_index_stems={"a"},
        successful_index_stems={"ref"},
        admission_scan_calls=admission_scan_calls,
        scan_frame_geometry=scan_frame_geometry,
    )

    index_cache = ManagedSourceIndexCache(tmp_path.resolve() / "generated")
    reference_index = index_cache.validated_index(tmp_path / "ref.mkv")
    comparison_index = index_cache.validated_index(tmp_path / "a.mkv")
    assert reference_index is not None
    assert comparison_index is not None
    assert loader_calls == [
        ("ref", str(reference_index), 0),
        ("a", str(comparison_index), 0),
        ("a", None, 0),
    ]
    expected_scans = [tmp_path / "ref.mkv", tmp_path / "a.mkv", tmp_path / "a.mkv"]
    assert admission_scan_calls == (expected_scans if scan_frame_geometry else [])
    assert output_calls == [("ref", 0, "Reference"), ("a", 1, "Comparison 1")]


def test_generated_session_load_failure_registers_no_partial_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_calls: list[tuple[str, int, str]] = []

    with pytest.raises(SystemExit) as excinfo:
        _execute_generated_script(
            tmp_path=tmp_path,
            monkeypatch=monkeypatch,
            comparison_stems=("a", "b"),
            audio_review_by_key=_audio_review_map({"ref:a": 0, "ref:b": 1}),
            unusable_index_stems={"b"},
            cache_free_failure_stems={"b"},
            output_sink=output_calls,
        )

    assert excinfo.value.code == 1
    assert output_calls == []


def test_generated_session_applies_bt709_defaults_for_unspecified_color_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_calls, _metadata, applied_props, _loader_calls = _execute_generated_script(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        comparison_stems=("a",),
        audio_review_by_key=_audio_review_map({"ref:a": 7}),
        frame_props_by_stem={"ref": {"_Matrix": 2, "_Transfer": 2, "_Primaries": 2}},
    )

    assert output_calls == [("ref", 0, "Reference"), ("a", 1, "Comparison 1")]
    assert applied_props["ref"] == {"_Matrix": 1, "_Transfer": 1, "_Primaries": 1}


def test_generated_session_keeps_accepted_provisional_and_unavailable_hints_distinct(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    overlays: list[LaunchOverlay] = []
    reviews = {
        f"ref:{label}": json.dumps(
            {
                "current_authority": {"origin": origin, "frame_offset": authority_offset},
                "decision_state": state,
                "candidate_offset": candidate,
                "summary_lines": [],
                "detail_lines": [],
            }
        )
        for label, origin, authority_offset, state, candidate in (
            ("accepted", "computed_this_run", 0, "trusted_automatic", 0),
            ("provisional", "none", None, "provisional", 0),
            ("unavailable", "none", None, "unavailable", None),
        )
    }

    _execute_generated_script(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        comparison_stems=("accepted", "provisional", "unavailable"),
        audio_review_by_key=reviews,
        overlay_sink=overlays,
    )

    assert [(model.name, model.hint) for model in overlays] == [
        ("ref", OpeningHint(0)),
        ("accepted", OpeningHint(0)),
        ("provisional", OpeningHint(0, provisional=True)),
        ("unavailable", OpeningHint(None)),
    ]
    assert [(peer.name, peer.hint) for peer in overlays[0].peers] == [
        (model.name, model.hint) for model in overlays[1:]
    ]


def test_generated_script_suppresses_only_redundant_vsview_load_success() -> None:
    logger = logging.getLogger("vsview.app.workspace.loader")
    existing_filters = tuple(logger.filters)
    install_workspace_log_filter()
    added_filters = [item for item in logger.filters if item not in existing_filters]

    try:
        cases = (
            (logging.INFO, "Content loaded successfully: %r", False),
            (logging.INFO, "Content reloaded successfully: %r", True),
            (logging.ERROR, "Failed to load content: %r", True),
        )
        for level, message, expected in cases:
            record = logging.LogRecord(logger.name, level, "loader.py", 1, message, (), None)
            assert bool(logger.filter(record)) is expected
    finally:
        for item in added_filters:
            logger.removeFilter(item)


def test_generated_session_guides_panel_discovery_and_unlinked_playheads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    overlays: list[LaunchOverlay] = []
    _execute_generated_script(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        comparison_stems=("a",),
        audio_review_by_key=_audio_review_map({"ref:a": 0}),
        overlay_sink=overlays,
    )
    assert [[peer.heading for peer in model.peers] for model in overlays] == [
        ["CMP 1 - a"],
        ["REF - ref"],
    ]
    output = capsys.readouterr().err
    assert (
        "│ 2  Browse each source to the same visual moment; original frames update automatically."
        in output
    )
    assert (
        "│ 3  Confirm matching frames in the panel, then close VSView to continue Frame Compare."
        in output
    )
    assert "VSView is open" in output
    assert "hints" not in output


def test_write_vsview_session_script_uses_unique_uuid_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Path] = []

    def fake_write(path: Path, content: str, *, encoding: str = "utf-8") -> None:
        calls.append(path)
        path.write_text(content, encoding=encoding)

    monkeypatch.setattr("frame_compare.vsview.session_script.write_text_atomic", fake_write)
    first = write_vsview_session_script(
        reference=Path("ref.mkv"),
        comparisons=[Path("a.mkv")],
        audio_review_by_key=_audio_review_map({"ref:a": 1}),
        cache_dir=tmp_path,
    )
    second = write_vsview_session_script(
        reference=Path("ref.mkv"),
        comparisons=[Path("a.mkv")],
        audio_review_by_key=_audio_review_map({"ref:a": 1}),
        cache_dir=tmp_path,
    )

    assert first.parent.name == "vsview_sessions"
    assert first.name.startswith("vsview_ref_")
    assert re.fullmatch(r"vsview_ref_\d{8}T\d{6}Z_[0-9a-f]{32}\.py", first.name)
    assert re.fullmatch(r"vsview_ref_\d{8}T\d{6}Z_[0-9a-f]{32}\.py", second.name)
    assert first != second
    assert first.read_bytes() == second.read_bytes()
    compile(first.read_text(encoding="utf-8"), str(first), "exec")


@pytest.mark.parametrize(
    ("stem", "expected_prefix"),
    [
        pytest.param("r" * 170, "r" * 64, id="ascii"),
        pytest.param("xy" + "映" * 60 + "画" * 12, "xy" + "映" * 49, id="multibyte"),
    ],
)
def test_long_reference_stem_allows_review_result_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stem: str, expected_prefix: str
) -> None:
    reference = tmp_path / f"{stem}.mkv"
    comparison = tmp_path / "a.mkv"
    reference.touch()
    comparison.touch()
    key = f"{stem}:a"
    script = write_vsview_session_script(
        reference=reference,
        comparisons=[comparison],
        audio_review_by_key=_audio_review_map({key: 1}),
        cache_dir=tmp_path,
    )
    session = alignment_review_session_from_script(script)
    result = AlignmentReviewResult(
        session.session_id, (ConfirmedAlignmentReviewDecision(key, 11, 10),)
    )
    write_alignment_review_result(session, result)
    assert (
        read_alignment_review_result(session, (AlignmentReviewExpectedComparison(key, 100, 100),))
        == result
    )

    # Read the generated session data without launching a native decoder.
    monkeypatch.setattr(
        "frame_compare.vsview.session_runtime.run_session", lambda *_args, **_kwargs: None
    )
    data = runpy.run_path(str(script))["SESSION_DATA"]
    assert data["reference"]["display_name"] == stem
    assert script.stem.removeprefix("vsview_").rsplit("_", 2)[0] == expected_prefix


def test_write_vsview_session_script_retries_uuid_path_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_ids = iter(("1" * 32, "2" * 32))
    attempts: list[Path] = []

    monkeypatch.setattr(
        "frame_compare.vsview.session_script.uuid.uuid4",
        lambda: SimpleNamespace(hex=next(session_ids)),
    )

    def reserve(path: Path) -> bool:
        attempts.append(path)
        if len(attempts) == 1:
            return False
        path.touch(exist_ok=False)
        return True

    monkeypatch.setattr("frame_compare.vsview.session_script._reserve_empty_file", reserve)

    script = write_vsview_session_script(
        reference=Path("ref.mkv"),
        comparisons=[Path("a.mkv")],
        audio_review_by_key=_audio_review_map({"ref:a": 1}),
        cache_dir=tmp_path,
    )

    assert script.name.endswith(f"_{'2' * 32}.py")


def test_adapter_children_preserve_trusted_parent_user_site(tmp_path: Path) -> None:
    import textwrap

    import structlog

    environment = os.environ.copy()
    for name in (
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONUSERBASE",
        "PYTHONNOUSERSITE",
        "PYTHONSTARTUP",
        "PYTHONINSPECT",
    ):
        environment.pop(name, None)
    environment.update(
        {
            "HOME": str(tmp_path / "home"),
            "PYTHONUSERBASE": str(tmp_path / "userbase"),
            "PYTHONPATH": os.pathsep.join(
                (
                    str(Path(__file__).parents[2] / "src"),
                    str(Path(structlog.__file__).resolve().parent.parent),
                )
            ),
        }
    )
    script = textwrap.dedent("""
        import site, sys
        from pathlib import Path
        from frame_compare.vsview.adapter import (
            _build_vsview_child_env, _run_startup_probe, _run_vsview_command,
        )
        assert site.ENABLE_USER_SITE and not sys.flags.no_user_site
        user_site = Path(site.getusersitepackages())
        user_site.mkdir(parents=True, exist_ok=True)
        (user_site / "vsview.py").write_text("INSTALLED = True\\n", encoding="utf-8")
        env = _build_vsview_child_env(no_color=True)
        command = [sys.executable, "-c", "import vsview; assert vsview.INSTALLED"]
        assert _run_startup_probe(command, env=env).returncode == 0
        assert _run_vsview_command(command, env=env)[0] == 0
    """)
    result = subprocess.run(
        [getattr(sys, "_base_executable", sys.executable), "-c", script],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_adapter_forwards_preview_tonemap_to_generated_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from frame_compare.vs.types import TonemapSettings
    from frame_compare.vsview import adapter

    settings = TonemapSettings(target_nits=120)
    captured: dict[str, object] = {}

    def write(**kwargs: object) -> Path:
        captured.update(kwargs)
        return tmp_path / "session.py"

    monkeypatch.setattr(adapter, "write_vsview_session_script", write)
    request = adapter.VSViewSessionRequest(
        reference=Path("ref.mkv"),
        comparisons=[Path("comparison.mkv")],
        audio_review_by_key=_audio_review_map({"ref:comparison": 0}),
        cache_dir=tmp_path,
        preview_tonemap=settings,
    )
    adapter._write_vsview_session_script(request)
    assert captured["preview_tonemap"] is settings
