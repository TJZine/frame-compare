"""CLI entry point for frame-compare."""

# ruff: noqa: B008
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from frame_compare.cli.cli_helpers import (
    UNEXPECTED_ERROR_MESSAGE,
    FrameCompareTyperGroup,
    copy_text_to_clipboard,
    handle_error,
    open_url_in_browser,
    write_config_to,
)
from frame_compare.cli.cli_helpers import (
    maybe_open_report as _maybe_open_report,
)
from frame_compare.cli.doctor_command import handle_doctor
from frame_compare.cli.errors import ExitCode
from frame_compare.cli.history_command import handle_history_list, handle_history_open
from frame_compare.cli.preset_command import (
    handle_preset_apply,
    handle_preset_list,
    handle_preset_save,
)
from frame_compare.cli.run_command import (
    RunCliRawArgs,
    RunCommandDeps,
    confirm_full_window_retry_on_stderr,
    format_enum_choices,
    handle_run,
)
from frame_compare.cli.wizard_command import (
    handle_wizard,
    prompt_generated_dir,
    prompt_input_dir,
    write_wizard_config_payload,
)
from frame_compare.config.loader import TomlPayload, load_config
from frame_compare.config.presets import apply_preset, list_presets, save_preset
from frame_compare.config.schema_enums import OverlayMode, ToneCurve, TonemapPreset, TonemapSpeed
from frame_compare.orchestration.doctor_types import DoctorConfigSelection
from frame_compare.utils.atomic_write import write_text_atomic
from frame_compare.utils.logging import configure_logging
from frame_compare.utils.terminal import no_color_requested, stream_is_tty
from frame_compare.utils.terminal_theme import (
    human_console,
    use_ascii_fallback_on_non_utf_streams,
)

if TYPE_CHECKING:
    from frame_compare.config.schema import ConfigSchema
    from frame_compare.orchestration.coordinator import RunDependencies, RunRequest, RunResult
    from frame_compare.orchestration.doctor import DoctorCheck, DoctorReport


class _RunnerProxy:
    """Lazy runner proxy to avoid importing VS-dependent modules at CLI import time."""

    def run(self, request: RunRequest, dependencies: RunDependencies | None = None) -> RunResult:
        from frame_compare import runner as runtime_runner

        return runtime_runner.run(request, dependencies=dependencies)


runner = _RunnerProxy()


def run_doctor(
    checks: list[DoctorCheck] | None = None,
    selection: DoctorConfigSelection | None = None,
) -> DoctorReport:
    """Lazy doctor entry point to keep CLI import VS-independent."""
    from frame_compare.orchestration.doctor import run_doctor as runtime_run_doctor

    return runtime_run_doctor(checks=checks, selection=selection)


app = typer.Typer(
    name="frame-compare",
    help=(
        "Reproducible video comparisons with deterministic frame selection, audio "
        "alignment, HDR-aware rendering, and offline review reports.\n\n"
        "Turn two or more local video sources into a repeatable comparison: discover "
        "and validate clips, select representative frames, align edits, render "
        "labeled screenshots, and build an offline HTML report."
    ),
    epilog=(
        "Examples:\n"
        "  First setup: frame-compare wizard\n"
        "  Preview a run: frame-compare run --dry-run\n"
        "  Compare locally: frame-compare run --no-upload"
    ),
    no_args_is_help=False,
    cls=FrameCompareTyperGroup,
)


_copy_text_to_clipboard = copy_text_to_clipboard
_open_url_in_browser = open_url_in_browser
_prompt_input_dir = prompt_input_dir
_prompt_generated_dir = prompt_generated_dir


def _sys_stream_isatty(name: str) -> bool:
    return stream_is_tty(getattr(sys, name, None))


def _is_windows_shell() -> bool:
    """Return whether suggested commands should use Windows PowerShell quoting."""
    return os.name == "nt"


if TYPE_CHECKING:

    def _option[T](default: T, *param_decls: str, **kwargs: object) -> T:
        return default

    def _path_option(default: str, *param_decls: str, **kwargs: object) -> Path:
        return Path(default)

else:
    _option = typer.Option
    _path_option = typer.Option


def _write_config_to(path: Path, config: ConfigSchema) -> None:
    write_config_to(path, config, text_writer=write_text_atomic)


def _write_wizard_config_payload(config_path: Path, data: TomlPayload) -> None:
    write_wizard_config_payload(config_path, data, text_writer=write_text_atomic)


def _prompt_text(text: str, *, default: str) -> str:
    return str(typer.prompt(text, default=default))


@app.callback(invoke_without_command=True)
def main(ctx: typer.Context) -> None:
    """Video frame comparison tool."""
    use_ascii_fallback_on_non_utf_streams()
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit()


@app.command()
def version() -> None:
    """Print version and exit."""
    from frame_compare import __version__

    typer.echo(f"frame-compare {__version__}")


@app.command(
    help=(
        "Compare video sources and generate screenshots and an optional report.\n\n"
        "Overrides apply to this run only. Add --write-config to save the effective "
        "configuration, including the source, frame-selection, rendering, alignment, "
        "and publishing overrides below, to the selected config file and exit without "
        "running. Other options, such as --root or --quiet, are run-only and never persist."
    ),
    epilog=(
        "Examples:\n\n"
        "Preview the configured comparison:\n"
        "frame-compare run --dry-run\n\n"
        "Add exact frames and a diagnostic overlay to one local run "
        "(configured frame selection still applies):\n"
        "frame-compare run --frames 120,1200,2400 --overlay diagnostic --no-upload\n\n"
        "Save an override without running:\n"
        "frame-compare run --overlay diagnostic --write-config"
    ),
)
def run(
    root: Path = _path_option(
        ".",
        "--root",
        "-r",
        help="Workspace root containing configuration, input, and generated output.",
        rich_help_panel="Workspace and configuration",
    ),
    config: Path | None = _option(
        None,
        "--config",
        "-c",
        help="Config file; relative paths resolve from --root.",
        rich_help_panel="Workspace and configuration",
    ),
    input_dir: Path | None = _option(
        None,
        "--input",
        "-i",
        help="Use this source-video directory.",
        rich_help_panel="Sources and frame selection",
    ),
    frames: str | None = _option(
        None,
        "--frames",
        metavar="FRAME[,FRAME…]",
        help="Select reference source-frame numbers to render.",
        rich_help_panel="Sources and frame selection",
    ),
    random_frame_count: str | None = _option(
        None,
        "--random-frame-count",
        metavar="COUNT",
        help="Set the random frame count.",
        rich_help_panel="Sources and frame selection",
    ),
    dark_frame_count: str | None = _option(
        None,
        "--dark-frame-count",
        metavar="COUNT",
        help="Set the dark-frame count; requires analysis.",
        rich_help_panel="Sources and frame selection",
    ),
    bright_frame_count: str | None = _option(
        None,
        "--bright-frame-count",
        metavar="COUNT",
        help="Set the bright-frame count; requires analysis.",
        rich_help_panel="Sources and frame selection",
    ),
    motion_frame_count: str | None = _option(
        None,
        "--motion-frame-count",
        metavar="COUNT",
        help="Set the motion-frame count; requires analysis.",
        rich_help_panel="Sources and frame selection",
    ),
    seed: int | None = _option(
        None,
        "--seed",
        help="Set the frame-selection seed.",
        rich_help_panel="Sources and frame selection",
    ),
    tm_preset: str | None = _option(
        None,
        "--tm-preset",
        metavar="PRESET",
        help=f"Override the tonemap preset. Choose one of: {format_enum_choices(TonemapPreset)}.",
        rich_help_panel="Rendering and alignment",
    ),
    tm_target: int | None = _option(
        None,
        "--tm-target",
        metavar="NITS",
        help="Override tonemap target nits.",
        rich_help_panel="Rendering and alignment",
    ),
    tm_curve: str | None = _option(
        None,
        "--tm-curve",
        metavar="CURVE",
        help=f"Override the tonemap curve. Choose one of: {format_enum_choices(ToneCurve)}.",
        rich_help_panel="Rendering and alignment",
    ),
    tm_speed: str | None = _option(
        None,
        "--tm-speed",
        metavar="SPEED",
        help=f"Override the tonemap speed. Choose one of: {format_enum_choices(TonemapSpeed)}.",
        rich_help_panel="Rendering and alignment",
    ),
    overlay: str | None = _option(
        None,
        "--overlay",
        metavar="MODE",
        help=f"Override screenshot overlay mode. Choose one of: {format_enum_choices(OverlayMode)}.",
        rich_help_panel="Rendering and alignment",
    ),
    force_interactive_alignment: bool = _option(
        False,
        "--force-interactive-alignment",
        help="Force VSView alignment.",
        rich_help_panel="Rendering and alignment",
    ),
    no_upload: bool = _option(
        False,
        "--no-upload",
        help="Do not publish to slow.pics.",
        rich_help_panel="Reports and publishing",
    ),
    skip_analysis: bool = _option(
        False,
        "--skip-analysis",
        help="Skip metric analysis; dark, bright, and motion counts must be zero.",
        rich_help_panel="Planning and diagnostics",
    ),
    skip_metadata: bool = _option(
        False,
        "--skip-metadata",
        help="Skip TMDB metadata lookup for this run.",
        rich_help_panel="Planning and diagnostics",
    ),
    no_cache: bool = _option(
        False,
        "--no-cache",
        help="Refresh the current scoped analysis cache entry; preserve other cached entries.",
        rich_help_panel="Planning and diagnostics",
    ),
    from_cache_only: bool = _option(
        False,
        "--from-cache-only",
        help="Require valid cached analysis; never recompute missing metrics.",
        rich_help_panel="Planning and diagnostics",
    ),
    dry_run: bool = _option(
        False,
        "--dry-run",
        help="Preview what a run would use and create without probing or side effects.",
        rich_help_panel="Planning and diagnostics",
    ),
    write_config: bool = _option(
        False,
        "--write-config",
        help="Write the effective config, then exit without running.",
        rich_help_panel="Planning and diagnostics",
    ),
    diagnose_paths: bool = _option(
        False,
        "--diagnose-paths",
        help="Print resolved workspace paths as JSON, then exit.",
        rich_help_panel="Planning and diagnostics",
    ),
    json_output: bool = _option(
        False,
        "--json",
        help="Emit machine-readable JSON instead of human summaries.",
        rich_help_panel="Output modes",
    ),
    no_color: bool = _option(
        False,
        "--no-color",
        help="Disable colored output.",
        rich_help_panel="Output modes",
    ),
    quiet: bool = _option(
        False,
        "--quiet",
        "-q",
        help="Suppress progress and detailed human summaries.",
        rich_help_panel="Output modes",
    ),
    verbose: bool = _option(
        False,
        "--verbose",
        "-v",
        help="Enable debug logging and verbose error details.",
        rich_help_panel="Output modes",
    ),
) -> None:
    """Compare video sources and generate screenshots and an optional report."""
    resolved_root = root.resolve()
    config_path = config if config is not None else Path("config/config.toml")
    args = RunCliRawArgs(
        resolved_root=resolved_root,
        config_path=config_path,
        input_dir=input_dir,
        no_cache=no_cache,
        from_cache_only=from_cache_only,
        no_upload=no_upload,
        tm_preset=tm_preset,
        tm_target=tm_target,
        tm_curve=tm_curve,
        tm_speed=tm_speed,
        frames=frames,
        random_frame_count=random_frame_count,
        dark_frame_count=dark_frame_count,
        bright_frame_count=bright_frame_count,
        motion_frame_count=motion_frame_count,
        seed=seed,
        overlay=overlay,
        skip_analysis=skip_analysis,
        skip_metadata=skip_metadata,
        force_interactive_alignment=force_interactive_alignment,
        json_output=json_output,
        no_color=no_color,
        dry_run=dry_run,
        write_config=write_config,
        diagnose_paths=diagnose_paths,
        quiet=quiet,
        verbose=verbose,
    )
    deps = RunCommandDeps(
        runner=runner,
        load_config=load_config,
        write_config_to=_write_config_to,
        handle_error=handle_error,
        configure_logging=configure_logging,
        console_factory=human_console,
        open_report=_maybe_open_report,
        copy_to_clipboard=_copy_text_to_clipboard,
        open_url=_open_url_in_browser,
        confirm_upload=typer.confirm,
        confirm_full_window_retry=confirm_full_window_retry_on_stderr,
        stdout_is_tty=_sys_stream_isatty("stdout"),
        stdin_is_tty=_sys_stream_isatty("stdin"),
        no_color_env_present=no_color_requested(),
    )
    handle_run(args, deps)


@app.command()
def wizard(
    root: Path = _path_option(
        ".", "--root", "-r", help="Workspace root containing config and media paths."
    ),
    config: Path | None = _option(
        None, "--config", "-c", help="Config file; relative paths resolve from --root."
    ),
) -> None:
    """Interactively configure input, reference, and frame selection."""
    effective_no_color = no_color_requested()
    handle_wizard(
        root,
        config,
        prompt_input_dir=_prompt_input_dir,
        prompt_generated_dir=_prompt_generated_dir,
        prompt=_prompt_text,
        confirm=typer.confirm,
        write_payload=_write_wizard_config_payload,
        handle_error=handle_error,
        stdin_is_tty=_sys_stream_isatty("stdin"),
        stdout_is_tty=_sys_stream_isatty("stdout"),
        no_color=effective_no_color,
        is_windows=_is_windows_shell(),
    )


@app.command()
def doctor(
    root: Path = _option(Path("."), "--root", "-r", help="Workspace root."),
    config: Path | None = _option(None, "--config", "-c", help="Selected configuration file."),
    json_output: bool = _option(False, "--json", help="Emit the diagnostic report as JSON."),
) -> None:
    """Check required runtimes and optional integrations."""
    handle_doctor(
        json_output,
        root=root,
        config_path=config,
        run_doctor=run_doctor,
        handle_error=handle_error,
        no_color=no_color_requested(),
    )


preset_app = typer.Typer(name="preset", help="Manage configuration presets.", no_args_is_help=True)
app.add_typer(preset_app, name="preset")

history_app = typer.Typer(name="history", help="Inspect recorded runs.", no_args_is_help=True)
app.add_typer(history_app, name="history")


@history_app.command("list")
def history_list(
    root: Path = _path_option(".", "--root", "-r", help="Workspace root containing recorded runs."),
    config: Path | None = _option(
        None, "--config", "-c", help="Config file; relative paths resolve from --root."
    ),
    json_output: bool = _option(False, "--json", help="Emit the run list as JSON."),
) -> None:
    """List recorded runs newest first."""
    handle_history_list(
        root,
        config,
        json_output=json_output,
        handle_error=handle_error,
        no_color=no_color_requested(),
    )


@history_app.command("open")
def history_open(
    run_name: str,
    root: Path = _path_option(".", "--root", "-r", help="Workspace root containing recorded runs."),
    config: Path | None = _option(
        None, "--config", "-c", help="Config file; relative paths resolve from --root."
    ),
) -> None:
    """Open one exact-name recorded report."""
    handle_history_open(
        run_name,
        root,
        config,
        open_report=_maybe_open_report,
        handle_error=handle_error,
        no_color=no_color_requested(),
    )


@preset_app.command("list")
def preset_list(
    root: Path = _path_option(
        ".", "--root", "-r", help="Workspace root containing configuration presets."
    ),
    config: Path | None = _option(
        None,
        "--config",
        "-c",
        help="Validate the config path. Presets are located under --root.",
    ),
) -> None:
    """List available configuration presets."""
    handle_preset_list(
        root,
        config,
        list_presets=list_presets,
        handle_error=handle_error,
        no_color=no_color_requested(),
    )


@preset_app.command("apply")
def preset_apply(
    name: str,
    root: Path = _path_option(
        ".", "--root", "-r", help="Workspace root containing config and presets."
    ),
    config: Path | None = _option(
        None, "--config", "-c", help="Config file; relative paths resolve from --root."
    ),
) -> None:
    """Apply a named preset to the selected config file."""
    handle_preset_apply(
        name,
        root,
        config,
        load_config=load_config,
        apply_preset=apply_preset,
        write_config_to=_write_config_to,
        handle_error=handle_error,
        no_color=no_color_requested(),
    )


@preset_app.command("save")
def preset_save(
    name: str,
    root: Path = _path_option(
        ".", "--root", "-r", help="Workspace root containing config and presets."
    ),
    config: Path | None = _option(
        None, "--config", "-c", help="Config file; relative paths resolve from --root."
    ),
) -> None:
    """Save the selected config as a named preset."""
    handle_preset_save(
        name,
        root,
        config,
        load_config=load_config,
        save_preset=save_preset,
        handle_error=handle_error,
        no_color=no_color_requested(),
    )


def _prepare_interrupted_stderr() -> None:
    stderr = sys.stderr
    if stderr is None:
        return
    try:
        if not getattr(stderr, "closed", False):
            stderr.flush()
        return
    except (Exception, KeyboardInterrupt):
        # CPython turns a shutdown flush failure into exit 120.
        pass

    try:
        stderr_fd = stderr.fileno()
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), stderr_fd)
        return
    except (Exception, KeyboardInterrupt):
        # An injected stream may have no usable descriptor.
        pass

    try:
        # The replacement must stay open through interpreter shutdown.
        replacement = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    except (Exception, KeyboardInterrupt):
        # If devnull is unavailable, detach the stream to prevent another flush.
        replacement = None
    sys.stderr = replacement
    if sys.__stderr__ is stderr:
        sys.__stderr__ = replacement


def console_main() -> None:
    """Run the standalone CLI, retaining its interrupted exit during native teardown."""
    try:
        app()
    except SystemExit as error:
        if error.code == ExitCode.INTERRUPTED:
            if sys.platform == "win32":
                import signal

                # Python resets callable handlers before native module destruction.
                # Ignore survives that reset, keeping a late console event from
                # replacing the selected 130 with Windows STATUS_CONTROL_C_EXIT.
                # Apply only after CLI cleanup, and preserve caller-owned handlers.
                if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
                    signal.signal(signal.SIGINT, signal.SIG_IGN)

            _prepare_interrupted_stderr()
        raise
    except Exception:
        typer.echo(UNEXPECTED_ERROR_MESSAGE, err=True)
        raise SystemExit(int(ExitCode.GENERAL_ERROR)) from None


if __name__ == "__main__":
    console_main()
