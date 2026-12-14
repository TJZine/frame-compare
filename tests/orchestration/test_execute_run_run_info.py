"""Run-info persistence tests for run-folder orchestration."""

from __future__ import annotations

import asyncio
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from frame_compare.config.overrides import CLIConfigOverrides
from frame_compare.orchestration import preparation
from frame_compare.orchestration.coordinator import RunDependencies, execute_run
from frame_compare.orchestration.execution_types import ExecutionState
from tests.run_request_support import make_run_request

from .execute_run_helpers import (
    FakeVSLoader,
    create_video_files,
    install_fake_frame_render,
)
from .preparation_test_support import MINIMAL_CONFIG, create_config

TMDB_RUN_FOLDERS_CONFIG = (
    MINIMAL_CONFIG
    + """
[tmdb]
enabled = true
api_key = "test-key"
"""
)


def test_execute_prep_writes_run_info_with_clock_and_no_http_client_skip(
    tmp_path: Path,
) -> None:
    create_config(tmp_path, content=TMDB_RUN_FOLDERS_CONFIG)
    input_dir = tmp_path / "comparison_videos"
    create_video_files(input_dir, "source.mkv", "encode.mkv")

    request = make_run_request(
        root=tmp_path,
        skip_analysis=True,
        skip_metadata=False,
        overrides=CLIConfigOverrides(no_upload=True),
    )
    deps = RunDependencies(
        vs_loader=FakeVSLoader(),
        clock=lambda: datetime(2026, 6, 8, 15, 30, 45, tzinfo=UTC),
    )

    result = asyncio.run(preparation.execute_prep(request, deps=deps, state=ExecutionState()))

    assert result.workspace.run_dir is not None
    run_info_path = result.workspace.run_dir / "run_info.toml"
    run_info = tomllib.loads(run_info_path.read_text(encoding="utf-8"))
    assert run_info["created_at"] == "2026-06-08T15:30:45Z"
    assert run_info["source_filenames"] == ["encode.mkv", "source.mkv"]
    assert run_info["tmdb"] == {
        "enabled": True,
        "attempted": False,
        "resolved": False,
        "failed": False,
        "skip_reason": "no_http_client",
    }


def test_execute_run_writes_run_info_with_skip_metadata_facts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_frame_render(monkeypatch)
    create_config(tmp_path, content=TMDB_RUN_FOLDERS_CONFIG)
    input_dir = tmp_path / "comparison_videos"
    create_video_files(input_dir, "source.mkv")

    request = make_run_request(
        root=tmp_path,
        skip_analysis=True,
        skip_metadata=True,
        overrides=CLIConfigOverrides(no_upload=True),
    )
    deps = RunDependencies(vs_loader=FakeVSLoader())

    result = asyncio.run(execute_run(request, deps=deps))

    assert result.success is True
    assert result.screenshot_dir is not None
    run_info = tomllib.loads(
        (result.screenshot_dir.parent / "run_info.toml").read_text(encoding="utf-8")
    )
    assert run_info["tmdb"] == {
        "enabled": True,
        "attempted": False,
        "resolved": False,
        "failed": False,
        "skip_reason": "skip_metadata",
    }
