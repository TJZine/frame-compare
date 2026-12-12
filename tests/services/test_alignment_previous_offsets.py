"""Previous-offset reuse and writeback workflow tests."""

# pyright: reportPrivateUsage=false

import asyncio
import json
import tomllib
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock, patch

import pytest
import tomli_w

from frame_compare.services.alignment import align_clips_from_request as _align_clips_from_request
from frame_compare.services.alignment_evidence import (
    AlignmentStabilitySummary,
)
from frame_compare.services.alignment_reuse_cache import (
    CACHE_FILE_NAME as REUSE_CACHE_FILE_NAME,
)
from frame_compare.services.alignment_reuse_cache import (
    CACHE_VERSION,
    comparison_cache_key,
    load_reusable_offset_entries,
    source_set_cache_key,
)
from frame_compare.services.alignment_reuse_prompt import PreviousOffsetPromptInput
from frame_compare.services.alignment_vsview import AlignmentVSViewOutcome
from frame_compare.services.errors import AudioAlignmentError
from frame_compare.services.types import (
    AlignmentConfig,
    AlignmentResult,
    ComparisonResolution,
    PreviousOffsetReusePolicy,
    ReusableAlignmentEntry,
)
from frame_compare.utils.progress_protocol import ProgressReporter
from frame_compare.utils.types import (
    AlignmentCacheSettings,
    AlignmentClipIdentity,
    AlignmentClipRequest,
    AlignmentRequest,
)
from tests.alignment_review_test_support import (
    frame_lag,
    provisional_audio_attempt,
    trusted_audio_attempt,
)
from tests.services.alignment_resolution_test_support import save_resolutions


def align_clips_from_request(
    request: AlignmentRequest,
    config: AlignmentConfig,
    **kwargs: Any,
) -> list[AlignmentResult]:
    return list(asyncio.run(_align_clips_from_request(request, config, **kwargs)).results)


_DEFAULT_STABILITY = AlignmentStabilitySummary(
    classification="insufficient_evidence",
    valid_windows=0,
    offset_min_frames=None,
    offset_max_frames=None,
    first_offset_frames=None,
    last_offset_frames=None,
    largest_adjacent_jump_frames=None,
    change_position_seconds=None,
)


def _trusted_computed_result(
    reference: Path,
    comparison: Path,
    frame_offset: int = 0,
) -> AlignmentResult:
    return AlignmentResult(
        reference_clip=reference.name,
        comparison_clip=comparison.name,
        frame_offset=frame_offset,
        time_offset_seconds=frame_lag(frame_offset) / 8000,
        correlation_score=0.99,
        algorithm="cross_correlation",
        source="computed",
        stability=_DEFAULT_STABILITY,
        audio_attempt=trusted_audio_attempt(frame_offset=frame_offset),
    )


@pytest.fixture(autouse=True)
def _stub_computed_audio_alignment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep these reuse-policy tests isolated from the FFmpeg owner."""
    monkeypatch.setattr(
        "frame_compare.services.alignment._estimate_audio_pair",
        lambda reference, comparison, **_kwargs: _trusted_computed_result(reference, comparison, 0),
    )


def _request_clip(path: Path, *, label: str | None = None) -> AlignmentClipRequest:
    stat = path.stat()
    return AlignmentClipRequest(
        path=path,
        label=label or path.stem,
        identity=AlignmentClipIdentity(
            path=path,
            size_bytes=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
        ),
        trim_start_frames=0,
        trim_end_frame_inclusive=None,
        effective_fps_num=24,
        effective_fps_den=1,
        source_fps_num=24,
        source_fps_den=1,
        source_frame_count=100,
    )


def _alignment_cache_settings() -> AlignmentCacheSettings:
    return AlignmentCacheSettings(
        max_offset_seconds=30.0,
        channel_strategy="mono_downmix",
    )


def _alignment_request(
    tmp_path: Path,
    *,
    reference: Path,
    comparisons: list[Path],
    previous_offsets: PreviousOffsetReusePolicy = "disabled",
    generated_dir: Path | None = None,
    shared_cache_dir: Path | None = None,
) -> AlignmentRequest:
    return AlignmentRequest(
        reference=_request_clip(reference, label="Reference"),
        selected_reference_relationship="auto",
        comparisons=[_request_clip(comparison) for comparison in comparisons],
        previous_offsets=previous_offsets,
        generated_dir=generated_dir or (tmp_path / "generated"),
        shared_alignment_cache_dir=shared_cache_dir or (tmp_path / "shared-alignment"),
        settings=_alignment_cache_settings(),
    )


def _persisted_entries(request: AlignmentRequest) -> dict[str, Any]:
    path = request.shared_alignment_cache_dir / REUSE_CACHE_FILE_NAME
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return data["source_sets"][source_set_cache_key(request)]["entries"]


def test_typed_alignment_passes_presentation_names_without_changing_vsview_keys(
    tmp_path: Path,
) -> None:
    reference = tmp_path / "raw-reference-stem.mkv"
    comparison = tmp_path / "raw-comparison-stem.mkv"
    reference.touch()
    comparison.touch()
    config = AlignmentConfig(cache_results=False, use_vsview=True)
    request = _alignment_request(
        tmp_path,
        reference=reference,
        comparisons=[comparison],
    )
    request = replace(
        request,
        reference=replace(
            request.reference,
            presentation_name="PMTP WEB-DL | DV HDR10+ | Bittern",
        ),
        comparisons=[
            replace(
                request.comparisons[0],
                presentation_name="ATV WEB-DL | DV HDR10+ | Bittern",
            )
        ],
    )

    with patch(
        "frame_compare.services.alignment.maybe_launch_alignment_vsview",
        return_value=AlignmentVSViewOutcome(None, "not_requested"),
    ) as launch:
        results = align_clips_from_request(
            request,
            config,
        )

    reviews = launch.call_args.kwargs["audio_review_by_key"]
    assert {
        key: json.loads(review)["current_authority"]["frame_offset"]
        for key, review in reviews.items()
    } == {"raw-reference-stem:raw-comparison-stem": 0}
    assert launch.call_args.kwargs["reference"].presentation_name == (
        "PMTP WEB-DL | DV HDR10+ | Bittern"
    )
    assert [clip.presentation_name for clip in launch.call_args.kwargs["comparisons"]] == [
        "ATV WEB-DL | DV HDR10+ | Bittern"
    ]
    assert results[0].reference_clip == reference.name
    assert results[0].comparison_clip == comparison.name


def test_align_clips_from_request_disabled_skips_shared_reuse_io(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = tmp_path / "ref.mkv"
    comp = tmp_path / "comp.mkv"
    generated_dir = tmp_path / "generated"
    ref.touch()
    comp.touch()
    generated_dir.mkdir()
    config = AlignmentConfig(cache_results=False)
    request = _alignment_request(
        tmp_path,
        reference=ref,
        comparisons=[comp],
        previous_offsets="disabled",
        generated_dir=generated_dir,
    )
    monkeypatch.setattr(
        "frame_compare.services.alignment_previous_offsets.load_reusable_offset_entries",
        lambda _request: (_ for _ in ()).throw(AssertionError("shared cache read")),
    )
    monkeypatch.setattr(
        "frame_compare.services.alignment.save_reusable_offsets",
        lambda _request, _candidate: (_ for _ in ()).throw(AssertionError("shared cache write")),
    )
    review_map = Mock(side_effect=AssertionError("native review metadata should be lazy"))
    monkeypatch.setattr("frame_compare.services.alignment._build_audio_review_map", review_map)

    results = align_clips_from_request(request, config)

    assert results[0].source == "computed"
    assert results[0].frame_offset == 0
    review_map.assert_not_called()


@pytest.mark.parametrize("review_outcome", ["no_result", "keep_current"])
def test_align_clips_from_request_always_reuses_shared_offsets_skips_compute_and_allows_vsview(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    review_outcome: str,
) -> None:
    ref = tmp_path / "ref.mkv"
    comp = tmp_path / "comp.mkv"
    generated_dir = tmp_path / "generated"
    shared_cache_dir = tmp_path / "shared-alignment"
    ref.touch()
    comp.touch()
    generated_dir.mkdir()
    shared_cache_dir.mkdir()
    config = AlignmentConfig(use_vsview=True)
    request = _alignment_request(
        tmp_path,
        reference=ref,
        comparisons=[comp],
        previous_offsets="always",
        generated_dir=generated_dir,
        shared_cache_dir=shared_cache_dir,
    )
    reusable = AlignmentResult(
        reference_clip=ref.name,
        comparison_clip=comp.name,
        frame_offset=7,
        time_offset_seconds=frame_lag(7) / 8000,
        correlation_score=0.87,
        algorithm="cross_correlation",
        source="computed",
        stability=_DEFAULT_STABILITY,
        audio_attempt=trusted_audio_attempt(frame_offset=7),
    )
    save_resolutions(
        request,
        [
            ComparisonResolution(
                result=reusable,
                comparison_cache_key=comparison_cache_key(request.comparisons[0]),
                origin="computed_this_run",
            )
        ],
        accepted_at="2026-06-06T12:00:00Z",
    )

    cache_path = request.shared_alignment_cache_dir / REUSE_CACHE_FILE_NAME
    before = (cache_path.read_bytes(), cache_path.stat().st_mtime_ns)

    with (
        patch("frame_compare.services.alignment._estimate_audio_pair"),
        patch("frame_compare.services.alignment.maybe_launch_alignment_vsview") as mock_vs,
    ):
        mock_vs.return_value = AlignmentVSViewOutcome(None, review_outcome)  # type: ignore[arg-type]
        results = align_clips_from_request(request, config)

    assert (cache_path.read_bytes(), cache_path.stat().st_mtime_ns) == before
    assert results[0].source == "cached"
    assert results[0].frame_offset == 7
    assert results[0].algorithm == "cross_correlation"
    assert results[0].correlation_score == pytest.approx(0.87)
    review = json.loads(mock_vs.call_args.kwargs["audio_review_by_key"]["ref:comp"])
    assert review == {
        "current_authority": {"frame_offset": 7, "origin": "shared_computed_offsets"},
        "decision_state": None,
        "candidate_offset": None,
        "summary_lines": [
            "Accepted audio alignment reused: +7f — APPLIED",
            "No additional confirmation needed.",
        ],
        "detail_lines": ["Historical audio details unavailable."],
    }
    terminal = capsys.readouterr().err
    assert "+7f · reused from last run" in terminal
    assert "no audio analysis ran this time" in terminal


def test_stale_policy_entry_is_not_replayed_or_applied(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = tmp_path / "ref.mkv"
    comp = tmp_path / "comp.mkv"
    ref.touch()
    comp.touch()
    config = AlignmentConfig(use_vsview=False)
    request = _alignment_request(
        tmp_path,
        reference=ref,
        comparisons=[comp],
        previous_offsets="always",
    )
    stale_result = _trusted_computed_result(ref, comp, 9)
    with monkeypatch.context() as patch_cache:
        patch_cache.setattr(
            "frame_compare.services.alignment_reuse_cache.ALIGNMENT_ESTIMATOR_POLICY",
            "stale-alignment-policy",
        )
        save_resolutions(
            request,
            [
                ComparisonResolution(
                    result=stale_result,
                    comparison_cache_key=comparison_cache_key(request.comparisons[0]),
                    origin="computed_this_run",
                )
            ],
        )

    attempt = trusted_audio_attempt(frame_offset=0)
    provisional = replace(
        _trusted_computed_result(ref, comp),
        frame_offset=None,
        time_offset_seconds=None,
        applied=False,
        diagnostic="audio_only",
        audio_attempt=replace(
            attempt,
            decision=replace(
                attempt.decision,
                state="provisional",
                primary_reason="audio_only",
            ),
        ),
    )
    estimate = Mock(return_value=provisional)
    monkeypatch.setattr("frame_compare.services.alignment._estimate_audio_pair", estimate)

    (result,) = align_clips_from_request(request, config)

    assert result.source == "computed"
    assert result.applied is False
    assert result.frame_offset is None
    assert result.diagnostic == "audio_only"


def test_align_clips_from_request_prompt_mode_auto_reuses_computed_offsets_without_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = tmp_path / "ref.mkv"
    comp = tmp_path / "comp.mkv"
    generated_dir = tmp_path / "generated"
    ref.touch()
    comp.touch()
    generated_dir.mkdir()
    config = AlignmentConfig(use_vsview=False)
    request = _alignment_request(
        tmp_path,
        reference=ref,
        comparisons=[comp],
        previous_offsets="prompt",
        generated_dir=generated_dir,
    )
    diagnostics_dir = tmp_path / "alignment_diagnostics"
    diagnostics_dir.mkdir()
    request = replace(
        request,
        alignment_diagnostics_dir=diagnostics_dir,
        alignment_diagnostics_root=tmp_path.parent,
    )
    (diagnostics_dir / "comparison-1.json").write_text(
        '{"frame_offset": 999}',
        encoding="utf-8",
    )
    reusable = {
        comparison_cache_key(request.comparisons[0]): ReusableAlignmentEntry(
            result=AlignmentResult(
                ref.name,
                comp.name,
                3,
                0.125,
                0.9,
                "cross_correlation",
                "cached",
            ),
            accepted_at="2026-06-06T12:00:00Z",
            origin="computed",
        )
    }
    monkeypatch.setattr(
        "frame_compare.services.alignment_previous_offsets.load_reusable_offset_entries",
        lambda _request, *, comparisons=None: reusable,
    )
    monkeypatch.setattr(
        "frame_compare.services.alignment_previous_offsets.prompt_for_previous_alignment_offset_reuse",
        lambda **_: (_ for _ in ()).throw(AssertionError("computed offset prompt")),
    )

    with (
        patch("frame_compare.services.alignment._estimate_audio_pair"),
        patch("frame_compare.services.alignment.maybe_launch_alignment_vsview") as mock_vs,
    ):
        mock_vs.return_value = AlignmentVSViewOutcome(None, "no_result")
        results = align_clips_from_request(request, config)

    assert results[0].source == "cached"
    assert results[0].frame_offset == 3
    diagnostic = json.loads(
        (tmp_path / "alignment_diagnostics" / "comparison-1.json").read_text(encoding="utf-8")
    )
    assert diagnostic["evidence_availability"] == "historical_details_unavailable"
    assert diagnostic["original_audio_attempt"] is None


@pytest.mark.parametrize("policy", ["prompt", "always"])
def test_align_clips_from_request_reuses_confirmed_offsets_skips_vsview(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    policy: PreviousOffsetReusePolicy,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ref = tmp_path / "ref.mkv"
    comp = tmp_path / "comp.mkv"
    generated_dir = tmp_path / "generated"
    ref.touch()
    comp.touch()
    generated_dir.mkdir()
    config = AlignmentConfig(use_vsview=True)
    request = _alignment_request(
        tmp_path,
        reference=ref,
        comparisons=[comp],
        previous_offsets=policy,
        generated_dir=generated_dir,
    )
    reusable = {
        comparison_cache_key(request.comparisons[0]): ReusableAlignmentEntry(
            result=AlignmentResult(ref.name, comp.name, 9, 0.375, 1.0, None, "cached"),
            accepted_at="2026-06-06T12:00:00Z",
            origin="interactive_confirmed",
            computed_result=AlignmentResult(
                ref.name,
                comp.name,
                3,
                0.125,
                0.9,
                "cross_correlation",
                "cached",
            ),
        )
    }
    monkeypatch.setattr(
        "frame_compare.services.alignment_previous_offsets.load_reusable_offset_entries",
        lambda _request, *, comparisons=None: reusable,
    )
    prompt = Mock(return_value=True)
    monkeypatch.setattr(
        "frame_compare.services.alignment_previous_offsets.prompt_for_previous_alignment_offset_reuse",
        prompt,
    )

    with (
        patch("frame_compare.services.alignment._estimate_audio_pair"),
        patch("frame_compare.services.alignment.maybe_launch_alignment_vsview"),
    ):
        results = align_clips_from_request(request, config)

    assert results[0].source == "cached"
    assert results[0].frame_offset == 9
    terminal = capsys.readouterr().err
    assert "+9f · previously confirmed" in terminal
    assert "+9f · manual offset" not in terminal


def test_align_clips_from_request_prompt_no_uses_computed_fallback_for_confirmed_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = tmp_path / "ref.mkv"
    comp = tmp_path / "comp.mkv"
    generated_dir = tmp_path / "generated"
    ref.touch()
    comp.touch()
    generated_dir.mkdir()
    config = AlignmentConfig(use_vsview=True)
    request = _alignment_request(
        tmp_path,
        reference=ref,
        comparisons=[comp],
        previous_offsets="prompt",
        generated_dir=generated_dir,
    )
    reusable = {
        comparison_cache_key(request.comparisons[0]): ReusableAlignmentEntry(
            result=AlignmentResult(ref.name, comp.name, 9, 0.375, 1.0, None, "cached"),
            accepted_at="2026-06-06T12:00:00Z",
            origin="interactive_confirmed",
            computed_result=AlignmentResult(
                ref.name,
                comp.name,
                3,
                0.125,
                0.9,
                "cross_correlation",
                "cached",
            ),
        )
    }
    monkeypatch.setattr(
        "frame_compare.services.alignment_previous_offsets.load_reusable_offset_entries",
        lambda _request, *, comparisons=None: reusable,
    )
    monkeypatch.setattr(
        "frame_compare.services.alignment_previous_offsets.prompt_for_previous_alignment_offset_reuse",
        lambda **_: False,
    )
    progress = Mock(spec=ProgressReporter)

    with (
        patch("frame_compare.services.alignment._estimate_audio_pair"),
        patch("frame_compare.services.alignment.maybe_launch_alignment_vsview") as mock_vs,
    ):
        mock_vs.return_value = AlignmentVSViewOutcome(None, "no_result")
        results = align_clips_from_request(request, config, progress=progress)

    assert results[0].source == "cached"
    assert results[0].frame_offset == 3


@pytest.mark.parametrize("stale_cache", [False, True])
def test_conflicting_computed_fallbacks_leave_manual_offsets_reusable(
    tmp_path: Path,
    stale_cache: bool,
) -> None:
    ref = tmp_path / "ref.mkv"
    comparisons = [tmp_path / "a.mkv", tmp_path / "b.mkv"]
    for source in [ref, *comparisons]:
        source.touch()
    request = _alignment_request(tmp_path, reference=ref, comparisons=comparisons)
    confirmed = [
        ComparisonResolution(
            result=AlignmentResult(ref.name, clip.path.name, 0, 0.0, 1.0, None, "manual"),
            comparison_cache_key=comparison_cache_key(clip),
            origin="interactive_confirmed_this_run",
            computed_fallback=_trusted_computed_result(ref, clip.path, offset),
        )
        for clip, offset in zip(request.comparisons, (60, -60), strict=True)
    ]
    save_resolutions(request, confirmed)
    entries = _persisted_entries(request)
    assert all(entry["origin"] == "interactive_confirmed" for entry in entries.values())
    assert all("computed_result" not in entry for entry in entries.values())
    assert [
        (result.source, result.frame_offset)
        for result in align_clips_from_request(
            replace(request, previous_offsets="always"), AlignmentConfig()
        )
    ] == [("cached", 0), ("cached", 0)]

    if stale_cache:
        # Recreate offsets written before publication checked fallback feasibility.
        path = request.shared_alignment_cache_dir / REUSE_CACHE_FILE_NAME
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        stale_entries = data["source_sets"][source_set_cache_key(request)]["entries"]
        for item in confirmed:
            entry = stale_entries[item.comparison_cache_key]
            fallback = item.computed_fallback
            assert fallback is not None
            entry["computed_result"] = {
                "frame_offset": fallback.frame_offset,
                "time_offset_seconds": fallback.time_offset_seconds,
                "correlation_score": fallback.correlation_score,
                "stability": {"classification": "insufficient_evidence", "valid_windows": 0},
            }
        path.write_text(tomli_w.dumps(data), encoding="utf-8")
        loaded = load_reusable_offset_entries(request)
        assert loaded is not None and all(entry.computed_result for entry in loaded.values())
    assert all(
        result.source == "computed" and result.frame_offset == 0
        for result in align_clips_from_request(request, AlignmentConfig())
    )


def test_align_clips_from_request_mixed_cached_computed_and_new_computed_write_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = tmp_path / "ref.mkv"
    comp_confirmed = tmp_path / "comp_confirmed.mkv"
    comp_computed = tmp_path / "comp_computed.mkv"
    generated_dir = tmp_path / "generated"
    for path in (ref, comp_confirmed, comp_computed):
        path.touch()
    generated_dir.mkdir()
    config = AlignmentConfig(use_vsview=True)
    request = _alignment_request(
        tmp_path,
        reference=ref,
        comparisons=[comp_confirmed, comp_computed],
        previous_offsets="prompt",
        generated_dir=generated_dir,
    )
    save_resolutions(
        request,
        [
            ComparisonResolution(
                AlignmentResult(ref.name, comp_confirmed.name, 9, 0.375, 1.0, None, "manual"),
                comparison_cache_key(request.comparisons[0]),
                "interactive_confirmed_this_run",
            ),
            ComparisonResolution(
                _trusted_computed_result(ref, comp_computed, 3),
                comparison_cache_key(request.comparisons[1]),
                "computed_this_run",
            ),
        ],
        accepted_at="2026-06-06T12:00:00Z",
    )
    assert {entry["origin"] for entry in _persisted_entries(request).values()} == {
        "computed",
        "interactive_confirmed",
    }
    monkeypatch.setattr(
        "frame_compare.services.alignment_reuse_cache._accepted_at_now",
        lambda: "2026-06-06T13:00:00Z",
    )
    monkeypatch.setattr(
        "frame_compare.services.alignment_previous_offsets.prompt_for_previous_alignment_offset_reuse",
        lambda **_: False,
    )

    with (
        patch(
            "frame_compare.services.alignment.maybe_launch_alignment_vsview",
            return_value=AlignmentVSViewOutcome(None, "no_result"),
        ),
    ):
        results = align_clips_from_request(request, config)

    assert [(result.comparison_clip, result.source, result.frame_offset) for result in results] == [
        (comp_confirmed.name, "computed", 0),
        (comp_computed.name, "cached", 3),
    ]

    entries = _persisted_entries(request)
    assert set(entries) == {comparison_cache_key(comp) for comp in request.comparisons}
    first, second = (entries[comparison_cache_key(comp)] for comp in request.comparisons)
    assert [first["frame_offset"], second["frame_offset"]] == [0, 3]
    assert [first["correlation_score"], second["correlation_score"]] == [0.99, 0.99]
    for entry in entries.values():
        assert entry["origin"] == "computed"
        assert entry["stability"]["classification"] == "insufficient_evidence"
        assert entry["accepted_at"] == "2026-06-06T13:00:00Z"


def test_align_clips_from_request_prompt_passes_real_shared_prompt_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = tmp_path / "ref.mkv"
    comp = tmp_path / "comp.mkv"
    generated_dir = tmp_path / "generated"
    ref.touch()
    comp.touch()
    generated_dir.mkdir()
    config = AlignmentConfig(use_vsview=True)
    request = _alignment_request(
        tmp_path,
        reference=ref,
        comparisons=[comp],
        previous_offsets="prompt",
        generated_dir=generated_dir,
    )
    reusable = {
        comparison_cache_key(request.comparisons[0]): ReusableAlignmentEntry(
            result=AlignmentResult(
                ref.name,
                comp.name,
                3,
                0.125,
                1.0,
                None,
                "cached",
            ),
            accepted_at="2026-06-06T12:34:56Z",
            origin="interactive_confirmed",
        )
    }
    captured_prompt_input: PreviousOffsetPromptInput | None = None

    def _capture_prompt(**kwargs: object) -> bool:
        nonlocal captured_prompt_input
        captured_prompt_input = cast(PreviousOffsetPromptInput, kwargs["prompt_input"])
        return False

    monkeypatch.setattr(
        "frame_compare.services.alignment_previous_offsets.load_reusable_offset_entries",
        lambda _request, *, comparisons=None: reusable,
    )
    monkeypatch.setattr(
        "frame_compare.services.alignment_previous_offsets.prompt_for_previous_alignment_offset_reuse",
        _capture_prompt,
    )

    with (
        patch(
            "frame_compare.services.alignment.maybe_launch_alignment_vsview",
            return_value=AlignmentVSViewOutcome(None, "no_result"),
        ),
    ):
        align_clips_from_request(request, config)

    assert captured_prompt_input is not None
    rows = captured_prompt_input.rows
    assert len(rows) == 1
    assert rows[0].accepted_at == "2026-06-06T12:34:56Z"
    assert rows[0].source == "confirmed"


def test_align_clips_from_request_disabled_writes_shared_reuse_without_legacy_cache(
    tmp_path: Path,
) -> None:
    ref = tmp_path / "ref.mkv"
    comp = tmp_path / "comp.mkv"
    generated_dir = tmp_path / "generated"
    shared_cache_dir = tmp_path / "shared-alignment"
    ref.touch()
    comp.touch()
    generated_dir.mkdir()
    config = AlignmentConfig(cache_results=True)
    request = _alignment_request(
        tmp_path,
        reference=ref,
        comparisons=[comp],
        previous_offsets="disabled",
        generated_dir=generated_dir,
        shared_cache_dir=shared_cache_dir,
    )

    notify = Mock()
    with (
        patch(
            "frame_compare.services.alignment_previous_offsets.load_reusable_offset_entries",
            return_value=None,
        ),
    ):
        results = align_clips_from_request(request, config, on_reusable_cache_written=notify)

    assert results[0].source == "computed"
    cache_file = shared_cache_dir / REUSE_CACHE_FILE_NAME
    assert cache_file.exists()
    notify.assert_called_once_with()
    assert not (generated_dir / "audio_offsets.toml").exists()
    with cache_file.open("rb") as handle:
        cache_data = tomllib.load(handle)
    source_set = cache_data["source_sets"][source_set_cache_key(request)]
    comparison = request.comparisons[0]
    key = comparison_cache_key(comparison)
    entry = source_set["entries"][key]
    assert entry["origin"] == "computed"
    assert "reference_clip" not in entry
    assert "comparison_clip" not in entry
    assert entry["frame_offset"] == 0
    assert entry["time_offset_seconds"] == 0.0
    assert entry["correlation_score"] == pytest.approx(0.99)
    assert entry["stability"]["classification"] == "insufficient_evidence"

    reusable = load_reusable_offset_entries(request)
    assert reusable is not None
    cached = reusable[key].result
    assert cached.reference_clip == request.reference.path.name
    assert cached.comparison_clip == comparison.path.name


def test_align_clips_from_request_persists_confirmation_without_computed_fallback(
    tmp_path: Path,
) -> None:
    ref = tmp_path / "ref.mkv"
    comp_manual = tmp_path / "comp_manual.mkv"
    comp_computed = tmp_path / "comp_computed.mkv"
    ref.touch()
    comp_manual.touch()
    comp_computed.touch()

    config = AlignmentConfig(use_vsview=True)
    request = _alignment_request(
        tmp_path,
        reference=ref,
        comparisons=[comp_manual, comp_computed],
        previous_offsets="always",
    )
    attempt = provisional_audio_attempt()

    def estimate(reference: Path, comparison: Path, **_kwargs: object) -> AlignmentResult:
        if comparison == comp_computed:
            return _trusted_computed_result(reference, comparison)
        return AlignmentResult(
            reference_clip=reference.name,
            comparison_clip=comparison.name,
            frame_offset=None,
            time_offset_seconds=None,
            correlation_score=0.99,
            algorithm="cross_correlation",
            source="computed",
            applied=False,
            diagnostic=attempt.decision.primary_reason,
            stability=attempt.stability,
            audio_attempt=attempt,
        )

    with (
        patch("frame_compare.services.alignment._estimate_audio_pair", side_effect=estimate),
        patch(
            "frame_compare.services.alignment.maybe_launch_alignment_vsview",
            return_value=AlignmentVSViewOutcome({"ref:comp_manual": 5}, "confirmed"),
        ),
    ):
        results = align_clips_from_request(
            request,
            config,
        )

    assert [(result.source, result.frame_offset) for result in results] == [
        ("manual", 5),
        ("computed", 0),
    ]
    entries = _persisted_entries(request)
    manual = entries[comparison_cache_key(request.comparisons[0])]
    computed = entries[comparison_cache_key(request.comparisons[1])]
    assert manual["origin"] == "interactive_confirmed"
    assert manual["frame_offset"] == 5
    assert manual["time_offset_seconds"] == 5 / 24
    assert "computed_result" not in manual
    assert computed["origin"] == "computed"
    assert computed["frame_offset"] == 0


@pytest.mark.parametrize(
    ("config", "policy", "error_match"),
    [
        (
            AlignmentConfig(cache_results=False),
            "prompt",
            "cache_results",
        ),
        (
            AlignmentConfig(force_interactive=True),
            "always",
            "force_interactive",
        ),
    ],
)
def test_align_clips_from_request_rejects_invalid_previous_offset_policy_combinations(
    tmp_path: Path,
    config: AlignmentConfig,
    policy: PreviousOffsetReusePolicy,
    error_match: str,
) -> None:
    ref = tmp_path / "ref.mkv"
    comp = tmp_path / "comp.mkv"
    ref.touch()
    comp.touch()
    request = _alignment_request(
        tmp_path, reference=ref, comparisons=[comp], previous_offsets=policy
    )

    with pytest.raises(AudioAlignmentError, match=error_match):
        align_clips_from_request(request, config)


def test_serialization_failure_preserves_cache_and_returns_live_alignment(tmp_path: Path) -> None:
    ref = tmp_path / "ref.mkv"
    comp = tmp_path / "comp.mkv"
    ref.touch()
    comp.touch()
    request = _alignment_request(tmp_path, reference=ref, comparisons=[comp])
    cache_file = request.shared_alignment_cache_dir / REUSE_CACHE_FILE_NAME
    cache_file.parent.mkdir(parents=True)
    original = (
        f'version = "{CACHE_VERSION}"\n[source_sets.unrelated]\nnested = '
        + "[" * 400
        + "0"
        + "]" * 400
    ).encode()
    tomllib.loads(original.decode())  # Decoding succeeds. Re-encoding the sibling fails.
    cache_file.write_bytes(original)

    with patch("frame_compare.services.alignment_reuse_cache.log.warning") as warn:
        (result,) = align_clips_from_request(request, AlignmentConfig())
    assert result.applied and result.source == "computed" and result.frame_offset == 0
    assert warn.call_args.args[0] == "alignment_reuse_cache_serialization_failed"
    assert cache_file.read_bytes() == original


@pytest.mark.parametrize(
    ("accepted_at", "expected_utc"),
    [
        pytest.param("0001-01-01T00:00:00+01:00", None, id="utc-overflow"),
        pytest.param("2026-06-06T13:34:56+01:00", "2026-06-06T12:34:56Z", id="utc-normalized"),
    ],
)
def test_prompt_mode_admits_only_normalizable_confirmation_timestamps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    accepted_at: str,
    expected_utc: str | None,
) -> None:
    ref = tmp_path / "ref.mkv"
    comp = tmp_path / "comp.mkv"
    ref.touch()
    comp.touch()
    request = _alignment_request(
        tmp_path, reference=ref, comparisons=[comp], previous_offsets="prompt"
    )
    key = comparison_cache_key(request.comparisons[0])
    save_resolutions(
        request,
        [
            ComparisonResolution(
                AlignmentResult(ref.name, comp.name, 4, 4 / 24, 1.0, None, "manual"),
                key,
                "interactive_confirmed_this_run",
            )
        ],
        accepted_at=accepted_at,
    )
    monkeypatch.setattr(
        "frame_compare.services.alignment_reuse_prompt._stderr_is_visible", lambda: True
    )
    monkeypatch.setattr(
        "frame_compare.services.alignment_reuse_prompt._stdin_is_interactive", lambda: True
    )
    monkeypatch.setattr(
        "frame_compare.services.alignment_reuse_prompt._read_reuse_response",
        lambda *_args, **_kwargs: "yes",
    )
    with patch("frame_compare.services.alignment_reuse_cache.log.warning") as warn:
        (result,) = align_clips_from_request(request, AlignmentConfig())

    stderr = capsys.readouterr().err
    if expected_utc is None:
        assert "Reuse previous offsets?" not in stderr
        assert result.source == "computed" and result.frame_offset == 0
        warn.assert_called_once()
    else:
        assert "Reuse previous offsets?" in stderr
        assert "2026-06-06 12:34:56 UTC" in stderr
        assert result.frame_offset == 4
        entries = load_reusable_offset_entries(request)
        assert entries is not None and entries[key].accepted_at == expected_utc
        warn.assert_not_called()
