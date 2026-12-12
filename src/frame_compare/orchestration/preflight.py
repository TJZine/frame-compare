"""Preflight validation for Frame Compare.

This module handles pre-run validation including configuration loading,
workspace path resolution, and input verification.
"""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path, PureWindowsPath

from frame_compare.config.errors import ConfigValidationError
from frame_compare.config.schema import ConfigSchema
from frame_compare.errors import PathEscapesRootError
from frame_compare.orchestration.errors import (
    InputDiscoveryError,
    NoVideosFoundError,
)
from frame_compare.utils.paths import require_managed_descendant
from frame_compare.utils.types import WorkspacePaths

_VIDEO_PATTERNS: list[str] = ["*.mkv", "*.mp4", "*.avi", "*.m2ts", "*.ts"]


def resolve_input_path(path_str: str, root: Path) -> Path:
    """Expand env vars and resolve relative to root."""
    expanded = os.path.expandvars(path_str)
    _validate_filesystem_path(expanded, field_name="input_dir")
    try:
        path = Path(expanded)
        if path.is_absolute():
            return path.resolve()
        return (root / path).resolve()
    except ValueError as exc:
        raise _invalid_filesystem_path_error(expanded, field_name="input_dir") from exc


def _safe_path_value(path_value: str | Path) -> str:
    """Render a path value without emitting undecodable or NUL characters."""
    return (
        str(path_value)
        .encode("utf-8", errors="backslashreplace")
        .decode("utf-8")
        .replace("\x00", "\\x00")
    )


def _invalid_filesystem_path_error(
    path_value: str | Path,
    *,
    field_name: str,
) -> ConfigValidationError:
    return ConfigValidationError(
        [
            {
                "type": "value_error",
                "loc": ["paths", field_name],
                "msg": f"paths.{field_name} is not representable by the filesystem",
                "input": _safe_path_value(path_value),
            }
        ],
        message="Invalid configuration path",
        hint="Choose a filesystem path without NUL or unsupported characters",
    )


def _validate_filesystem_path(path_value: str | Path, *, field_name: str) -> str:
    """Reject path values that the host filesystem cannot represent."""
    value = str(path_value)
    try:
        encoded = os.fsencode(value)
    except UnicodeError as exc:
        raise _invalid_filesystem_path_error(value, field_name=field_name) from exc
    if b"\x00" in encoded:
        raise _invalid_filesystem_path_error(value, field_name=field_name)
    return value


def _is_filesystem_root(path_value: str, resolved_path: Path | None = None) -> bool:
    """Return whether a generated-directory value names a filesystem root."""
    windows_path = PureWindowsPath(path_value)
    windows_root = bool(windows_path.anchor) and windows_path == PureWindowsPath(
        windows_path.anchor
    )
    if windows_root:
        return True
    if resolved_path is None:
        return False
    posix_root = resolved_path.anchor != "" and resolved_path == Path(resolved_path.anchor)
    return windows_root or posix_root


def _invalid_generated_root_error(path_value: str | Path) -> ConfigValidationError:
    return ConfigValidationError(
        [
            {
                "type": "value_error",
                "loc": ["paths", "generated_dir"],
                "msg": "paths.generated_dir must name a dedicated directory, not a filesystem root",
                "input": str(path_value),
            }
        ],
        message="Invalid generated-data location",
        hint=(
            "Choose a normal directory for generated data; filesystem roots, drive roots, "
            "and bare UNC share roots are not supported"
        ),
    )


def _empty_generated_root_error(path_value: str | Path) -> ConfigValidationError:
    return ConfigValidationError(
        [
            {
                "type": "value_error",
                "loc": ["paths", "generated_dir"],
                "msg": "paths.generated_dir must not be empty or whitespace-only",
                "input": str(path_value),
            }
        ],
        message="Invalid generated-data location",
        hint="Choose a non-empty directory for generated data",
    )


def _generated_root_resolution_error(
    path_value: str | Path,
    cause: OSError | RuntimeError,
) -> ConfigValidationError:
    return ConfigValidationError(
        [
            {
                "type": "value_error",
                "loc": ["paths", "generated_dir"],
                "msg": f"Unable to resolve paths.generated_dir: {cause}",
                "input": str(path_value),
            }
        ],
        message=f"Unable to resolve generated-data location {path_value}: {cause}",
        hint=(
            "Reconnect the selected location, repair its link/junction, or choose "
            "another paths.generated_dir"
        ),
    )


def _resolve_generated_root(path_value: str | Path, root: Path) -> Path:
    """Resolve and structurally validate the configured generated-data root."""
    expanded = os.path.expandvars(str(path_value))
    _validate_filesystem_path(expanded, field_name="generated_dir")
    if not expanded.strip():
        raise _empty_generated_root_error(path_value)
    if _is_filesystem_root(expanded):
        raise _invalid_generated_root_error(path_value)
    candidate = Path(expanded)
    try:
        resolved_root = root.resolve()
        resolved_path = (
            candidate.resolve()
            if candidate.is_absolute()
            else (resolved_root / candidate).resolve()
        )
    except (OSError, RuntimeError) as exc:
        raise _generated_root_resolution_error(path_value, exc) from exc
    except ValueError as exc:
        raise _invalid_filesystem_path_error(path_value, field_name="generated_dir") from exc
    if _is_filesystem_root(expanded, resolved_path):
        raise _invalid_generated_root_error(path_value)
    return resolved_path


def _validate_generated_descendants(generated_root: Path) -> None:
    """Reject redirected shared generated paths before any cache or run use."""
    try:
        for managed_path in (
            generated_root / "cache" / "analysis",
            generated_root / "cache" / "alignment",
            generated_root / "cache" / "source-indexes",
            generated_root / "cache" / "tmdb.toml",
            generated_root / "clip_probe.toml",
        ):
            require_managed_descendant(generated_root, managed_path)
    except (OSError, RuntimeError) as exc:
        raise _generated_root_resolution_error(generated_root, exc) from exc


def _windows_portable_state_config_path() -> Path | None:
    """Return the installed Windows shim's sole external config destination."""
    if os.name != "nt":
        return None
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return None
    state_dir = (Path(local_app_data) / "Programs" / "FrameCompare" / "state").resolve()
    return state_dir / "config.toml"


def resolve_selected_config_path(
    path_value: str | Path, root: Path, *, expand_environment: bool = True
) -> Path:
    """Resolve a selected config, including the one Windows portable exception."""
    resolved_root = root.resolve()
    expanded = os.path.expandvars(str(path_value)) if expand_environment else str(path_value)
    _validate_filesystem_path(expanded, field_name="config_path")
    try:
        candidate = Path(expanded)
        resolved_path = (
            candidate.resolve()
            if candidate.is_absolute()
            else (resolved_root / candidate).resolve()
        )
    except ValueError as exc:
        raise _invalid_filesystem_path_error(expanded, field_name="config_path") from exc
    if resolved_path.is_relative_to(resolved_root):
        return resolved_path

    portable_state_config = _windows_portable_state_config_path()
    if portable_state_config is not None and resolved_path == portable_state_config:
        return resolved_path
    raise PathEscapesRootError(resolved_path, resolved_root)


def validate_config_paths(config: ConfigSchema, root: Path) -> None:
    """Validate the configured generated root before persisting settings."""
    _resolve_generated_root(config.paths.generated_dir, root.resolve())


def resolve_paths(config: ConfigSchema, root: Path) -> WorkspacePaths:
    """Resolve all workspace paths from config."""
    resolved_root = root.resolve()
    paths = config.paths
    generated_dir = _resolve_generated_root(paths.generated_dir, resolved_root)
    _validate_generated_descendants(generated_dir)

    return WorkspacePaths(
        root=resolved_root,
        input_dir=resolve_input_path(paths.input_dir, resolved_root),
        generated_root=generated_dir,
        run_dir=None,  # Real runs reserve a child before rendering.
        screenshots_dir=generated_dir / "screenshots",
        generated_dir=generated_dir,
        analysis_cache_dir=generated_dir / "cache" / "analysis",
        alignment_cache_dir=generated_dir / "cache" / "alignment",
    )


def discover_inputs(input_dir: Path) -> list[Path]:
    """Discover video files in input directory."""
    try:
        videos = [
            path
            for path in input_dir.iterdir()
            if any(fnmatch.fnmatch(path.name.lower(), pattern) for pattern in _VIDEO_PATTERNS)
            and path.is_file()
        ]
    except OSError as exc:
        raise InputDiscoveryError(input_dir, exc) from exc

    if not videos:
        raise NoVideosFoundError(input_dir.resolve(), patterns=_VIDEO_PATTERNS)
    return sorted(videos, key=lambda path: (path.name.casefold(), path.name))
