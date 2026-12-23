from fractions import Fraction

import pytest

from frame_compare.analysis import selection
from frame_compare.analysis.errors import SelectionError
from frame_compare.analysis.selection import (
    preferred_frame_gap,
    select_frames,
    select_random_frames,
)
from frame_compare.analysis.types import ClipIdentity, FrameMetrics, MetricsMetadata
from frame_compare.config.schema import AnalysisConfig
from frame_compare.config.schema_enums import FrameFilter


def make_metrics(
    luminance: list[float], motion: list[float], *, detail: list[int] | None = None
) -> FrameMetrics:
    return FrameMetrics(
        luminance=luminance,
        motion=motion,
        detail=[100] * len(luminance) if detail is None else detail,
        metadata=MetricsMetadata(
            frame_count=len(luminance),
            fps=Fraction(24),
            config_fingerprint="fp",
            clips=[ClipIdentity(path="video.mkv", size=1, mtime=1.0)],
        ),
    )


def make_sparse_metrics(
    luminance: list[float],
    motion: list[float],
    source_frames: tuple[int, ...],
    *,
    start: int = 100,
    end_exclusive: int = 140,
) -> FrameMetrics:
    return FrameMetrics(
        luminance=luminance,
        motion=motion,
        detail=[100] * len(luminance),
        metadata=MetricsMetadata(
            frame_count=len(luminance),
            fps=Fraction(24),
            config_fingerprint="fp",
            clips=[],
            source_frame_count=200,
            metric_source_start=start,
            metric_source_end_exclusive=end_exclusive,
            performance_mode="performance",
        ),
        sampled_source_frames=source_frames,
    )


LUMINANCE_100 = [i / 100.0 for i in range(100)]
MOTION_100 = [1.0 if i in {50, 60, 70, 80, 90} else 0.1 for i in range(100)]


@pytest.mark.parametrize(
    ("fps", "expected_gap"),
    [
        (Fraction(24), 12),
        (Fraction(24000, 1001), 12),
        (Fraction(25), 13),
        (Fraction(60), 30),
    ],
)
def test_preferred_frame_gap_ceil_half_second_exactly(fps: Fraction, expected_gap: int) -> None:
    assert preferred_frame_gap(fps) == expected_gap


def test_preferred_frame_gap_keeps_one_frame_minimum() -> None:
    assert preferred_frame_gap(Fraction(1, 2)) == 1


def test_selection_uses_supplied_selection_domain_fps_for_spacing() -> None:
    motion = [0.0] * 40
    motion[20] = 1.0
    motion[30] = 0.9

    result = select_frames(
        make_metrics([0.5] * 40, motion),
        AnalysisConfig(
            user_frames=[0],
            random_frame_count=0,
            motion_frame_count=1,
        ),
        selection_fps=Fraction(60),
    )

    assert result.motion == (30,)


def test_explicit_dark_and_bright_counts_return_luminance_extremes() -> None:
    metrics = make_metrics(LUMINANCE_100, MOTION_100)
    config = AnalysisConfig(random_frame_count=0, dark_frame_count=5, bright_frame_count=5)

    result = select_frames(metrics, config)

    assert result.frames == (0, 1, 2, 3, 4, 95, 96, 97, 98, 99)
    assert list(result.quantile_dark) == [0, 1, 2, 3, 4]
    assert list(result.quantile_bright) == [95, 96, 97, 98, 99]


def test_quantile_thresholds_affect_selection_when_pool_is_larger_than_needed() -> None:
    metrics = make_metrics(LUMINANCE_100, MOTION_100)
    config = AnalysisConfig(
        random_frame_count=0,
        dark_frame_count=5,
        bright_frame_count=5,
        dark_quantile=0.2,
        bright_quantile=0.8,
    )

    result = select_frames(metrics, config)

    assert max(result.quantile_dark) > 4
    assert min(result.quantile_bright) < 95


def test_unfiltered_motion_preserves_raw_order_and_temporal_strata() -> None:
    metrics = make_metrics(LUMINANCE_100, MOTION_100)
    config = AnalysisConfig(
        frame_filter=FrameFilter.OFF, random_frame_count=0, motion_frame_count=5
    )

    result = select_frames(metrics, config)

    assert result.frames == (0, 20, 50, 70, 90)


def test_motion_prefers_farther_frame_over_higher_ranked_close_bright_frame() -> None:
    luminance = [0.5] * 40
    luminance[10] = 1.0
    luminance[12] = 0.9
    motion = [0.0] * 40
    motion[12] = 1.0
    motion[25] = 0.9

    result = select_frames(
        make_metrics(luminance, motion),
        AnalysisConfig(
            random_frame_count=0,
            bright_frame_count=1,
            motion_frame_count=1,
        ),
    )

    assert result.quantile_bright == (10,)
    assert result.motion == (25,)
    assert abs(result.motion[0] - result.quantile_bright[0]) >= 12


def test_progressive_spacing_backfill_uses_greatest_attainable_gap() -> None:
    motion = [0.0] * 22
    motion[19] = 1.0
    motion[9] = 0.9
    motion[8] = 0.8

    result = select_frames(
        make_metrics([0.5] * 22, motion),
        AnalysisConfig(
            user_frames=[0],
            random_frame_count=0,
            motion_frame_count=2,
        ),
    )

    assert result.motion == (9, 19)
    assert (
        min(
            abs(frame - other)
            for frame in result.frames
            for other in result.frames
            if frame != other
        )
        == 9
    )


def test_progressive_spacing_finally_selects_close_unique_frame() -> None:
    result = select_frames(
        make_metrics([0.5, 0.5], [0.0, 1.0]),
        AnalysisConfig(
            user_frames=[0],
            random_frame_count=0,
            motion_frame_count=1,
        ),
    )

    assert result.frames == (0, 1)
    assert result.motion == (1,)


def test_very_high_selection_fps_completes_with_small_frame_domain() -> None:
    motion = [0.0, 1.0, 0.9, 0.8]
    config = AnalysisConfig(
        user_frames=[0],
        random_frame_count=0,
        motion_frame_count=3,
    )

    result1 = select_frames(
        make_metrics([0.5] * 4, motion),
        config,
        selection_fps=Fraction(10**12),
    )
    result2 = select_frames(
        make_metrics([0.5] * 4, motion),
        config,
        selection_fps=Fraction(10**12),
    )

    assert result1.frames == (0, 1, 2, 3)
    assert result1.frames == result2.frames
    assert len(result1.frames) == 4
    assert len(set(result1.frames)) == 4


def test_metric_categories_choose_best_candidate_per_temporal_stratum() -> None:
    luminance = [0.5] * 40
    motion = [0.1] * 40
    for rank, frame in enumerate((1, 11, 21, 31)):
        luminance[frame] = 0.01 + rank * 0.01
        motion[frame] = 1.0 - rank * 0.01
    for rank, frame in enumerate((8, 18, 28, 38)):
        luminance[frame] = 0.99 - rank * 0.01

    result = select_frames(
        make_metrics(luminance, motion),
        AnalysisConfig(
            random_frame_count=0,
            dark_frame_count=4,
            bright_frame_count=4,
            motion_frame_count=4,
            dark_quantile=0.2,
            bright_quantile=0.8,
        ),
    )

    assert result.quantile_dark == (1, 11, 21, 31)
    assert result.quantile_bright == (8, 18, 28, 38)
    assert len(result.motion) == 4


def test_random_count_same_seed_deterministic() -> None:
    metrics = make_metrics(LUMINANCE_100, MOTION_100)
    config = AnalysisConfig(random_frame_count=10, random_seed=42)

    result1 = select_frames(metrics, config)
    result2 = select_frames(metrics, config)

    assert result1.frames == result2.frames


def test_zero_random_count_skips_seeded_ordering(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(
            selection.hashlib,
            "blake2b",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("zero random frames must not hash a seeded ordering")
            ),
        )
        assert select_random_frames(100, 0, 42, selection_fps=Fraction(24)) == []

    result = select_frames(
        make_metrics(LUMINANCE_100, MOTION_100),
        AnalysisConfig(user_frames=[0], random_frame_count=0),
    )

    assert result.frames == (0,)
    assert result.random == ()


def test_random_count_different_seed_changes_output() -> None:
    metrics = make_metrics(LUMINANCE_100, MOTION_100)

    result42 = select_frames(metrics, AnalysisConfig(random_frame_count=10, random_seed=42))
    result123 = select_frames(metrics, AnalysisConfig(random_frame_count=10, random_seed=123))

    assert result42.frames != result123.frames
    assert len(result42.frames) == 10
    assert len(result123.frames) == 10
    assert len(set(result42.frames)) == 10
    assert len(set(result123.frames)) == 10


def test_explicit_counts_are_combined_without_mode_allocation() -> None:
    metrics = make_metrics(LUMINANCE_100, MOTION_100)
    config = AnalysisConfig(
        random_frame_count=2,
        dark_frame_count=2,
        bright_frame_count=2,
        motion_frame_count=4,
    )

    result = select_frames(metrics, config)

    assert len(result.quantile_dark) == 2
    assert len(result.quantile_bright) == 2
    assert len(result.motion) == 4
    assert len(result.random) == 2
    assert len(result.frames) == 10


def test_user_frames_have_label_precedence_over_metric_categories() -> None:
    lum = [0.0 if i == 0 else (1.0 if i == 99 else 0.5) for i in range(100)]
    mot = [1.0 if i in {0, 99, 10, 20, 30, 40} else 0.1 for i in range(100)]
    metrics = make_metrics(lum, mot)
    config = AnalysisConfig(
        user_frames=[0, 99],
        random_frame_count=2,
        dark_frame_count=2,
        bright_frame_count=2,
        motion_frame_count=2,
    )

    result = select_frames(metrics, config)

    assert result.user == (0, 99)
    assert len(set(result.frames)) == len(result.frames)


def test_metric_categories_backfill_after_user_collisions() -> None:
    lum = [0.0, 0.1, 0.2, 0.8, 0.9, 1.0]
    mot = [0.0] * len(lum)
    metrics = make_metrics(lum, mot)
    config = AnalysisConfig(
        user_frames=[0, 5],
        random_frame_count=0,
        dark_frame_count=2,
        bright_frame_count=2,
    )

    result = select_frames(metrics, config)

    assert result.user == (0, 5)
    assert result.quantile_dark == (1, 2)
    assert result.quantile_bright == (3, 4)
    assert result.frames == (0, 1, 2, 3, 4, 5)


def test_random_relaxes_spacing_when_short_clip_has_enough_unique_frames() -> None:
    metrics = make_metrics([0.1] * 5, [0.0] * 5)
    config = AnalysisConfig(random_frame_count=2)

    result = select_frames(metrics, config)

    assert len(result.frames) == 2
    assert len(set(result.frames)) == 2


def test_random_selection_uses_every_temporal_stratum() -> None:
    metrics = make_metrics([0.5] * 200, [0.0] * 200)

    frames = select_frames(
        metrics,
        AnalysisConfig(random_frame_count=10, random_seed=42),
    ).random

    assert all(any(start <= frame < start + 20 for frame in frames) for start in range(0, 200, 20))


def test_insufficient_candidates_raises() -> None:
    metrics = make_metrics([0.1] * 5, [0.1] * 5)
    config = AnalysisConfig(random_frame_count=0, dark_frame_count=10)

    with pytest.raises(SelectionError) as exc:
        select_frames(metrics, config)

    assert exc.value.code == "FC-4012"
    assert exc.value.context.details == {
        "reason": "insufficient_candidates",
        "requested": 10,
        "found": 5,
    }


def test_empty_metrics_raises() -> None:
    metrics = make_metrics([], [])
    config = AnalysisConfig(random_frame_count=10)

    with pytest.raises(SelectionError) as exc:
        select_frames(metrics, config)

    assert exc.value.code == "FC-4012"
    assert exc.value.context.details == {"reason": "empty_metrics", "requested": 10, "found": 0}


def test_motion_selection_respects_preferred_gap_when_candidates_allow_it() -> None:
    metrics = make_metrics(LUMINANCE_100, MOTION_100)
    config = AnalysisConfig(random_frame_count=0, motion_frame_count=5)

    frames = select_frames(metrics, config).frames

    for i in range(len(frames)):
        for j in range(i + 1, len(frames)):
            assert abs(frames[i] - frames[j]) >= preferred_frame_gap(metrics.metadata.fps)


def test_random_selection_respects_preferred_gap_when_candidates_allow_it() -> None:
    metrics = make_metrics([0.5] * 200, [0.0] * 200)
    config = AnalysisConfig(random_frame_count=10)

    frames = select_frames(metrics, config).frames

    for i in range(len(frames)):
        for j in range(i + 1, len(frames)):
            assert abs(frames[i] - frames[j]) >= preferred_frame_gap(metrics.metadata.fps)


def test_sparse_selection_uses_source_coordinates_and_full_window_for_user_frames() -> None:
    metrics = make_sparse_metrics(
        [0.1, 0.9, 0.5],
        [0.2, 0.3, 1.0],
        (101, 120, 138),
    )
    config = AnalysisConfig(
        user_frames=[0],
        random_frame_count=0,
        dark_frame_count=1,
        bright_frame_count=1,
        motion_frame_count=1,
    )

    result = select_frames(metrics, config)

    assert result.frames == (0, 1, 20, 38)
    assert result.quantile_dark == (1,)
    assert result.quantile_bright == (20,)
    assert result.motion == (38,)


def test_sparse_metric_selection_stratifies_in_source_coordinates() -> None:
    metrics = make_sparse_metrics(
        [0.4, 0.3, 0.2, 0.1],
        [0.7, 0.8, 0.9, 1.0],
        (101, 111, 121, 131),
    )

    result = select_frames(
        metrics,
        AnalysisConfig(random_frame_count=0, motion_frame_count=4),
    )

    assert result.motion == (1, 11, 21, 31)


def test_sparse_selection_reports_insufficient_metric_candidates() -> None:
    metrics = make_sparse_metrics([0.1, 0.2], [0.0, 0.1], (101, 120))

    with pytest.raises(SelectionError) as exc:
        select_frames(
            metrics,
            AnalysisConfig(random_frame_count=0, dark_frame_count=3),
        )

    assert exc.value.context.details == {
        "reason": "insufficient_candidates",
        "requested": 3,
        "found": 2,
    }


@pytest.mark.parametrize(
    ("frame_filter", "expected_dark", "expected_bright"),
    [
        (FrameFilter.OFF, 0, 11),
        (FrameFilter.BASIC, 1, 10),
        (FrameFilter.BALANCED, 2, 9),
    ],
)
def test_luminance_filter_prefers_detail_within_eligible_quantiles(
    frame_filter: FrameFilter, expected_dark: int, expected_bright: int
) -> None:
    metrics = make_metrics(
        [0.0, 0.1, 0.107, 0.108, 0.3, 0.4, 0.5, 0.6, 0.892, 0.893, 0.9, 1.0],
        [0.0] * 12,
        detail=[0, 40, 160, 255, 100, 100, 100, 100, 255, 160, 40, 0],
    )

    result = select_frames(
        metrics,
        AnalysisConfig(
            frame_filter=frame_filter,
            random_frame_count=0,
            dark_frame_count=1,
            bright_frame_count=1,
            dark_quantile=0.25,
            bright_quantile=0.8,
        ),
        selection_fps=Fraction(2),
    )

    assert result.quantile_dark == (expected_dark,)
    assert result.quantile_bright == (expected_bright,)


@pytest.mark.parametrize(
    ("frame_filter", "low_detail"), [(FrameFilter.BASIC, 0), (FrameFilter.BALANCED, 12)]
)
@pytest.mark.parametrize(
    ("count_setting", "category", "expected_backfill"),
    [
        ("dark_frame_count", "quantile_dark", (0, 1, 2, 3)),
        ("bright_frame_count", "quantile_bright", (0, 1, 2, 11)),
        ("motion_frame_count", "motion", (0, 1, 2, 10)),
    ],
)
def test_metric_backfill_prefers_passing_frames_before_using_low_detail(
    frame_filter: FrameFilter,
    low_detail: int,
    count_setting: str,
    category: str,
    expected_backfill: tuple[int, ...],
) -> None:
    metrics = make_metrics(
        [i / 16 for i in range(12)],
        [0, 0.125, 0.25, 0, 0.0625, 0.125, 0.1875, 0.25, 0.3125, 0.375, 0.4375, 0.4375],
        detail=[50] * 3 + [low_detail] * 9,
    )

    def picks(count: int) -> tuple[int, ...]:
        config = AnalysisConfig.model_validate(
            {"frame_filter": frame_filter, "random_frame_count": 0, count_setting: count}
        )
        result = select_frames(metrics, config, selection_fps=Fraction(2))
        return getattr(result, category)

    assert picks(2) in {(0, 1), (0, 2), (1, 2)}
    assert picks(4) == expected_backfill


def test_explicit_and_random_picks_keep_blank_frames_and_seeded_order() -> None:
    metrics = make_metrics([0.0] * 5, [0.0] * 5, detail=[0] * 5)
    config = AnalysisConfig(frame_filter=FrameFilter.OFF, user_frames=[1], random_frame_count=4)

    result = select_frames(
        metrics, config.model_copy(update={"frame_filter": FrameFilter.BALANCED})
    )

    assert result == select_frames(metrics, config)
    assert result.user == (1,)
    assert result.random == (0, 2, 3, 4)


@pytest.mark.parametrize(
    ("frame_filter", "expected"),
    [(FrameFilter.OFF, 10), (FrameFilter.BASIC, 10), (FrameFilter.BALANCED, 20)],
)
def test_motion_filter_prefers_sustained_action_over_flash_and_cut(
    frame_filter: FrameFilter, expected: int
) -> None:
    luminance = [0.5] * 40
    luminance[5] = 0.98
    motion = [0.0] * 40
    motion[5:7] = [0.48, 0.48]
    motion[10] = 0.9
    motion[20:23] = [0.23, 0.23, 0.23]
    metrics = make_metrics(luminance, motion)

    result = select_frames(
        metrics,
        AnalysisConfig(frame_filter=frame_filter, random_frame_count=0, motion_frame_count=1),
    )

    assert result.motion == (expected,)
    assert metrics.motion[5:7] == [0.48, 0.48]
    assert metrics.motion[10] == 0.9
    assert metrics.motion[20:23] == [0.23, 0.23, 0.23]
    assert metrics.luminance[4:7] == [0.5, 0.98, 0.5]


def test_motion_filter_prefers_animation_on_twos_over_static_noise() -> None:
    motion = [0.002] * 20 + [0.05, 0.002] * 10 + [0.002] * 20
    metrics = make_metrics([0.5] * len(motion), motion)

    result = select_frames(metrics, AnalysisConfig(random_frame_count=0, motion_frame_count=1))

    assert result.motion == (20,)


def test_motion_filter_ignores_brightness_correction_rounding_residue() -> None:
    # The mean rises from luma codes 66 to 130 for one frame. The change
    # expressed as PlaneStatsDiff differs from subtracting the two normalized means.
    luminance = [66 / 255] * 8
    luminance[1] = 130 / 255
    motion = [0, 64 / 255, 64 / 255, 0, 0, 0, 100 / 255, 0]
    metrics = make_metrics(luminance, motion)

    result = select_frames(metrics, AnalysisConfig(random_frame_count=0, motion_frame_count=1))

    assert result.motion == (6,)


def test_sparse_motion_filter_does_not_compare_across_sampling_gaps() -> None:
    metrics = make_sparse_metrics(
        [0.2, 0.2, 0.8, 0.8, 0.8, 0.8],
        [0.95, 0.95, 0.3, 0.3, 0.3, 0.9],
        (101, 105, 112, 113, 114, 119),
    )

    result = select_frames(metrics, AnalysisConfig(random_frame_count=0, motion_frame_count=1))

    assert result.motion == (12,)


def test_motion_cut_does_not_outrank_the_surrounding_action() -> None:
    metrics = make_metrics([0.5] * 5, [0.0, 0.08, 0.40, 0.08, 0.08])
    result = select_frames(metrics, AnalysisConfig(random_frame_count=0, motion_frame_count=1))
    assert result.motion[0] in {1, 3, 4}
