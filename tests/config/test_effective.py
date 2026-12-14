"""Acquisition applies CLI settings to one loader result without mutating it."""

from pathlib import Path

from frame_compare.config.loader import load_config
from frame_compare.config.overrides import CLIConfigOverrides
from frame_compare.orchestration.run_inputs import acquire_run_config


def test_acquisition_passes_overrides_to_single_load(tmp_path: Path) -> None:
    selected = tmp_path / "config" / "config.toml"
    selected.parent.mkdir()
    selected.write_text("[slowpics]\nauto_upload = true\n", encoding="utf-8")
    calls: list[Path | None] = []

    def load(config_path: Path | None = None, overrides: dict[str, object] | None = None):
        calls.append(config_path)
        return load_config(config_path, overrides)

    inputs = acquire_run_config(
        root=tmp_path,
        overrides=CLIConfigOverrides(
            input_dir=Path("incoming"), random_frame_count=7, no_upload=True
        ),
        load_config_fn=load,
    )
    assert calls == [selected]
    assert inputs.config.paths.input_dir == "incoming"
    assert inputs.config.analysis.random_frame_count == 7
    assert inputs.config.slowpics.auto_upload is False
