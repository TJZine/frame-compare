"""Tests for CLI override logic."""

from pathlib import Path

import pytest

from frame_compare.config.overrides import (
    CLIConfigOverrides,
    cli_config_overrides,
)
from frame_compare.config.schema import (
    OverlayMode,
    ToneCurve,
    TonemapPreset,
)
from frame_compare.config.schema_enums import TonemapSpeed


def test_no_upload_disables_automatic_upload() -> None:
    assert cli_config_overrides(CLIConfigOverrides(no_upload=True)) == {
        "slowpics": {"auto_upload": False}
    }


def test_omitted_options_leave_settings_sources_in_control() -> None:
    assert cli_config_overrides(CLIConfigOverrides()) == {}


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        (
            CLIConfigOverrides(
                tm_preset=TonemapPreset.SPLINE,
                tm_speed=TonemapSpeed.FAST,
                tm_curve=ToneCurve.REINHARD,
                overlay_mode=OverlayMode.DIAGNOSTIC,
            ),
            [
                ("color", "preset", TonemapPreset.SPLINE),
                ("color", "tonemap_speed", TonemapSpeed.FAST),
                ("color", "tone_curve", ToneCurve.REINHARD),
                ("screenshots", "overlay_mode", OverlayMode.DIAGNOSTIC),
            ],
        ),
        (
            CLIConfigOverrides(force_interactive_alignment=True),
            [
                ("audio_alignment", "force_interactive", True),
                ("audio_alignment", "use_vsview", True),
            ],
        ),
        (CLIConfigOverrides(input_dir=Path("inputs")), [("paths", "input_dir", "inputs")]),
        (
            CLIConfigOverrides(
                user_frames=[12, 24],
                random_frame_count=3,
                dark_frame_count=2,
                bright_frame_count=1,
                motion_frame_count=4,
            ),
            [
                ("analysis", "user_frames", [12, 24]),
                ("analysis", "random_frame_count", 3),
                ("analysis", "dark_frame_count", 2),
                ("analysis", "bright_frame_count", 1),
                ("analysis", "motion_frame_count", 4),
            ],
        ),
        (
            CLIConfigOverrides(tm_target_nits=400),
            [("color", "target_nits", 400)],
        ),
    ],
    ids=["enums", "force-interactive", "input-dir", "selectors", "target"],
)
def test_cli_config_overrides_maps_explicit_fields(
    overrides: CLIConfigOverrides, expected: list[tuple[str, str, object]]
) -> None:
    mapped: dict[str, dict[str, object]] = {}
    for section, name, value in expected:
        mapped.setdefault(section, {})[name] = value
    assert cli_config_overrides(overrides) == mapped
