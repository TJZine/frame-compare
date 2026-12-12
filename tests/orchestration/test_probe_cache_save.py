"""Unit tests for probe cache keying logic and I/O."""

import os
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest

from frame_compare.orchestration.context import ClipFingerprint, ClipProbeSnapshot
from frame_compare.orchestration.probing.probe_cache import (
    compute_probe_cache_key,
    load_clip_probe_cache,
    merge_shared_clip_probe_cache,
    save_clip_probe_cache,
)
from frame_compare.vs.types import HDRMetadata


def test_save_clip_probe_cache_raises_when_is_hdr_true_but_hdr_metadata_missing(tmp_path: Path):
    """Invariant: is_hdr=True requires metadata."""
    fp = ClipFingerprint(Path("bad.mkv"), 0, 0, source_token="a" * 64)
    bad_snap = ClipProbeSnapshot(
        fingerprint=fp,
        width=1,
        height=1,
        num_frames=1,
        fps=Fraction(1, 1),
        is_hdr=True,
        hdr_metadata=None,
    )

    with pytest.raises(ValueError, match="is_hdr=True but hdr_metadata is None"):
        save_clip_probe_cache(tmp_path / "out.toml", {"key": bad_snap})


@pytest.fixture
def hdr_snapshot() -> ClipProbeSnapshot:
    """Return a standard HDR snapshot."""
    fp = ClipFingerprint(Path("hdr.mkv"), 2048, 6000, source_token="a" * 64)
    metadata = HDRMetadata(
        mastering_display="G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1)",
        max_cll=1000,
        max_fall=400,
        color_primaries=9,
        transfer=16,
        matrix=9,
    )
    return ClipProbeSnapshot(
        fingerprint=fp,
        width=3840,
        height=2160,
        num_frames=200,
        fps=Fraction(24, 1),
        is_hdr=True,
        hdr_metadata=metadata,
        preserved_frame_props={"scenecut": 1},
    )


@pytest.fixture
def sample_snapshot() -> ClipProbeSnapshot:
    """Return a standard SDR snapshot."""
    fp = ClipFingerprint(Path("video.mkv"), 1024, 5000, source_token="a" * 64)
    # Use cast to Any to bypass type checking for the test case that
    # intentionally provides "dirty" data for sanitization verification.
    return ClipProbeSnapshot(
        fingerprint=fp,
        width=1920,
        height=1080,
        num_frames=100,
        fps=Fraction(24000, 1001),
        is_hdr=False,
        preserved_frame_props=cast(Any, {"some_prop": 1.0, "bad_prop": [1, 2]}),
    )


@pytest.mark.parametrize(
    ("operation", "failure_target", "message"),
    [
        (save_clip_probe_cache, "write_bytes_atomic", "disk full"),
        (merge_shared_clip_probe_cache, "exclusive_file_lock", "lock unavailable"),
    ],
    ids=["atomic-write", "merge-lock"],
)
def test_probe_cache_write_failure_preserves_existing_cache(
    tmp_path: Path,
    sample_snapshot: ClipProbeSnapshot,
    operation: Callable[[Path, dict[str, ClipProbeSnapshot]], None],
    failure_target: str,
    message: str,
) -> None:
    path = tmp_path / "cache.toml"
    existing = ClipProbeSnapshot(
        fingerprint=ClipFingerprint(Path("existing.mkv"), 2048, 6000, source_token="a" * 64),
        width=1280,
        height=720,
        num_frames=50,
        fps=Fraction(24, 1),
        is_hdr=False,
    )
    existing_key = compute_probe_cache_key(existing.fingerprint)
    current_key = compute_probe_cache_key(sample_snapshot.fingerprint)
    save_clip_probe_cache(path, {existing_key: existing})
    with (
        patch(
            f"frame_compare.orchestration.probing.probe_cache.{failure_target}",
            side_effect=OSError(message),
        ),
        patch("frame_compare.orchestration.probing.probe_cache.log.warning") as warning,
    ):
        operation(path, {current_key: sample_snapshot})
    assert warning.call_args.args[0] == "probe_cache_write_error"
    assert set(load_clip_probe_cache(path)) == {existing_key}


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="requires POSIX no-follow open")
def test_probe_cache_merge_refuses_redirected_lock(tmp_path: Path) -> None:
    cache = tmp_path / "cache.toml"
    outside = tmp_path / "unrelated"
    (tmp_path / "cache.toml.lock").symlink_to(outside)

    merge_shared_clip_probe_cache(cache, {})

    assert not outside.exists()
    assert not cache.exists()


def test_merge_shared_clip_probe_cache_read_failure_aborts_without_replacing(
    tmp_path: Path, sample_snapshot: ClipProbeSnapshot
) -> None:
    f = tmp_path / "cache.toml"
    existing = ClipProbeSnapshot(
        fingerprint=ClipFingerprint(Path("existing.mkv"), 2048, 6000, source_token="a" * 64),
        width=1280,
        height=720,
        num_frames=50,
        fps=Fraction(24, 1),
        is_hdr=False,
    )
    existing_key = compute_probe_cache_key(existing.fingerprint)
    current_key = compute_probe_cache_key(sample_snapshot.fingerprint)
    save_clip_probe_cache(f, {existing_key: existing})
    existing_bytes = f.read_bytes()

    with (
        patch(
            "frame_compare.orchestration.probing.probe_cache.tomllib.load",
            side_effect=PermissionError("temporarily unavailable"),
        ),
        patch("frame_compare.orchestration.probing.probe_cache.log.warning") as warning,
    ):
        merge_shared_clip_probe_cache(f, {current_key: sample_snapshot})

    assert f.read_bytes() == existing_bytes
    assert set(load_clip_probe_cache(f)) == {existing_key}
    assert warning.call_args_list[0].args[0] == "probe_cache_read_error"
    assert [call.args[0] for call in warning.call_args_list] == ["probe_cache_read_error"]


@pytest.mark.parametrize(
    ("existing_content", "warning_event"),
    [
        pytest.param("invalid [ toml", "probe_cache_parse_error", id="malformed-toml"),
        pytest.param('version = "unknown"', "probe_cache_version_mismatch", id="unknown-version"),
        pytest.param("version = 1", "probe_cache_version_mismatch", id="integer-version"),
        pytest.param(
            "x = " + "{x=" * 1500 + "0" + "}" * 1500,
            "probe_cache_parse_error",
            id="deep",
        ),
        pytest.param("x = " + "1" * 5000, "probe_cache_parse_error", id="integer-limit"),
    ],
)
def test_merge_shared_clip_probe_cache_replaces_invalid_state(
    tmp_path: Path,
    hdr_snapshot: ClipProbeSnapshot,
    existing_content: str,
    warning_event: str,
) -> None:
    cache_path = tmp_path / "cache.toml"
    cache_path.write_text(existing_content, encoding="utf-8")
    current_key = compute_probe_cache_key(hdr_snapshot.fingerprint)

    with patch("frame_compare.orchestration.probing.probe_cache.log.warning") as warning:
        merge_shared_clip_probe_cache(cache_path, {current_key: hdr_snapshot})

    warning.assert_called_once_with(warning_event, path=str(cache_path))
    assert load_clip_probe_cache(cache_path) == {current_key: hdr_snapshot}


def test_save_clip_probe_cache_creates_parent_directories(
    tmp_path: Path, sample_snapshot: ClipProbeSnapshot
):
    """SSOT §3.5.1: save_clip_probe_cache MUST create parent directories."""
    nested_path = tmp_path / "deep" / "nested" / "cache.toml"
    assert not nested_path.parent.exists()

    key = compute_probe_cache_key(sample_snapshot.fingerprint)
    save_clip_probe_cache(nested_path, {key: sample_snapshot})

    assert nested_path.exists()


def test_pending_interrupt_prevents_atomic_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    hdr_snapshot: ClipProbeSnapshot,
) -> None:
    import asyncio
    import os

    from frame_compare.utils.cancellation import _RunInterrupt, cancellation_checkpoint

    target = tmp_path / "probe.toml"
    real_fsync = os.fsync

    def cancel_at_fsync(fd: int) -> None:
        real_fsync(fd)
        task = asyncio.current_task()
        assert task is not None
        task.cancel()

    monkeypatch.setattr("frame_compare.utils.atomic_write.os.fsync", cancel_at_fsync)

    async def publish() -> None:
        with pytest.raises(_RunInterrupt):
            save_clip_probe_cache(target, {"key": hdr_snapshot})
        await cancellation_checkpoint()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(publish())
    assert not target.exists()
    assert list(target.parent.glob(f".{target.name}.*")) == []
