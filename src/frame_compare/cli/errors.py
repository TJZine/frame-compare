"""CLI exit-code mapping and console/JSON error formatting adapters."""

from __future__ import annotations

from collections.abc import Iterator
from enum import IntEnum
from pathlib import Path

from rich.text import Text

from frame_compare.config.errors import ConfigValidationError
from frame_compare.errors import FrameCompareError, JSONValue
from frame_compare.utils.terminal_theme import FAIL, MUTED, WARN


class ExitCode(IntEnum):
    SUCCESS = 0
    GENERAL_ERROR = 1
    CONFIG_ERROR = 2
    DEPENDENCY_ERROR = 3
    INPUT_ERROR = 4
    PROCESSING_ERROR = 5
    NETWORK_ERROR = 6
    INTERRUPTED = 130


def get_exit_code(error: FrameCompareError) -> ExitCode:
    """Map exception to exit code."""
    code = error.code
    if code.startswith("FC-"):
        category = code.split("-", 1)[1][:1]
        if category == "1":
            return ExitCode.CONFIG_ERROR
        if category == "2":
            return ExitCode.DEPENDENCY_ERROR
        if category == "3":
            return ExitCode.INPUT_ERROR
        if category == "4":
            return ExitCode.PROCESSING_ERROR
        if category == "5":
            return ExitCode.NETWORK_ERROR
    return ExitCode.GENERAL_ERROR


def format_error_console(
    error: FrameCompareError,
    *,
    verbose: bool = False,
    verbose_hint: str | None = "--verbose",
) -> Text:
    """Format error for Rich console output with styled code and hint."""
    output = Text.assemble(
        ("\u2717", f"bold {FAIL}"),
        " Error ",
        (f"[{error.code}]", FAIL),
        f": {error.context.message}\n",
    )
    if error.hint:
        output.append("  ").append("Hint:", style=WARN).append(f" {error.hint}\n")

    details = error.context.details
    if details and any(str(value) not in error.context.message for value in details.values()):
        if verbose or verbose_hint is None:
            output.append("\n  ").append("Details:", style=MUTED).append("\n")
            for k, v in details.items():
                output.append("    ").append(f"{k}:", style=MUTED).append(f" {v}\n")
        else:
            output.append("\n  ").append(f"For more details, run with {verbose_hint}", style=MUTED)

    output.rstrip()
    return output


def error_display_paths(error: FrameCompareError) -> Iterator[str]:
    """Find the paths represented by the typed error's public details."""
    if isinstance(error, ConfigValidationError) and error.source_path is not None:
        yield str(error.source_path)
    for key, value in (error.context.details or {}).items():
        if (key in {"path", "root", "selector"} or key.endswith("_path")) and isinstance(
            value, str
        ):
            yield value
            yield repr(value)
            yield Path(value).name
        elif key == "matches" and isinstance(value, list):
            # Lists are rendered using their repr, with paths quoted and escaped.
            yield from (repr(item) for item in value if isinstance(item, str))


def format_error_json(error: FrameCompareError) -> dict[str, JSONValue]:
    """Format error for JSON output."""
    return {
        "success": False,
        "error": error.context.to_dict(),
    }
