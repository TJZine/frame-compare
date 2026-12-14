"""Workspace builders and a configurable source loader for preparation tests."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from frame_compare.vs.types import SourceInfo

if TYPE_CHECKING:
    import vapoursynth as vs

MINIMAL_CONFIG = """\
[paths]
input_dir = "comparison_videos"
generated_dir = "generated"

[audio_alignment]
enable = false

[screenshots]
active_rect_detection = "aspect_ratio"

[report]
enable = false
"""

METRIC_CONFIG = (
    MINIMAL_CONFIG
    + """
[analysis]
random_frame_count = 0
dark_frame_count = 1
"""
)

AUTO_METRIC_CONFIG = METRIC_CONFIG.replace(
    'active_rect_detection = "aspect_ratio"', 'active_rect_detection = "auto"'
)

AUTO_MINIMAL_CONFIG = MINIMAL_CONFIG.replace(
    'active_rect_detection = "aspect_ratio"', 'active_rect_detection = "auto"'
)

ALIGNMENT_CONFIG = """\
[paths]
input_dir = "comparison_videos"
generated_dir = "generated"

[audio_alignment]
enable = true

[screenshots]
active_rect_detection = "aspect_ratio"

[report]
enable = false
"""


def create_config(tmp_path: Path, content: str = MINIMAL_CONFIG) -> Path:
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / "config.toml"
    config_path.write_text(content, encoding="utf-8")
    return config_path


def create_video_files(input_dir: Path, *filenames: str) -> list[Path]:
    input_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for filename in filenames:
        path = input_dir / filename
        path.write_bytes(b"video")
        paths.append(path)
    return paths


def source_override_config(*, base: str, selector: str, fields: str) -> str:
    return f'{base}\n[sources.overrides."{selector}"]\n{fields}\n'


class FakeVSLoader:
    def __init__(
        self,
        *,
        fps_by_name: dict[str, Fraction] | None = None,
        frame_counts_by_name: dict[str, int] | None = None,
        dimensions_by_name: dict[str, tuple[int, int]] | None = None,
        frame_props_by_name: dict[str, dict[str, object]] | None = None,
    ) -> None:
        self.loaded: list[Path] = []
        self._frame_counts_by_name = frame_counts_by_name or {}
        self._fps_by_name = fps_by_name or {}
        self._dimensions_by_name = dimensions_by_name or {}
        self._frame_props_by_name = frame_props_by_name or {}

    def load(self, path: Path) -> SourceInfo:
        self.loaded.append(path)
        width, height = self._dimensions_by_name.get(path.name, (1920, 1080))
        return SourceInfo(
            clip=cast(Any, object()),
            width=width,
            height=height,
            num_frames=self._frame_counts_by_name.get(path.name, 100),
            fps=self._fps_by_name.get(path.name, Fraction(24000, 1001)),
            format=cast(Any, object()),
            frame_props=self._frame_props_by_name.get(
                path.name,
                {
                    "_Transfer": 16,
                    "DolbyVisionRPU": b"opaque-rpu",
                    "Ignored": {"not": "toml-safe"},
                },
            ),
            is_hdr=False,
            hdr_metadata=None,
        )

    def ensure_core(self) -> vs.Core:
        raise AssertionError("Preparation probing should not request the VS core directly")
