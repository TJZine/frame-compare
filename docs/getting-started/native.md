---
description: Install Frame Compare from source with uv or pip on a system where you manage the media libraries.
---

# Native source

Native source installation is for advanced users who manage their own media runtime.
Install these host prerequisites first:

- Python 3.13 or newer;
- FFmpeg available on `PATH`;
- VapourSynth R82;
- L-SMASH-Works 1310 available to the VapourSynth runtime;
- vs-placebo 2.0.5 and a compatible Vulkan implementation for HDR tonemapping;
- `uv` (recommended for the repository's locked environment) or pip;
- optionally VSView 0.16.2 with the native Frame Compare panel for alignment review.

Screenshots render through VapourSynth.

## Install with uv

From a clone of the repository:

```bash
uv sync --no-dev --extra vsview --frozen
```

The `vsview` extra pins VSView 0.16.2, PySide6 6.12.1, the native Frame Compare alignment panel, and
the repository-managed VapourSynth Python package to R82.

It uses VSView's base
dependency graph, including its documented PySide6 backend; the upstream `recommended`
and `full` extras are intentionally not selected. Its current resolution includes
vsjetengine 2.2.0, BestSource 23, vspackrgb, and jetpytools 3.3.2. Install and run
Frame Compare and VSView from this same environment: a PATH-only VSView executable
does not provide the panel contract and is unsupported.

On Windows it also installs the selected `vapoursynth-lsmas 1310.0.0.0` and
`vs-placebo 2.0.5` plugin wheels so the locked environment matches the supported native
media stack. Linux and macOS still require host-managed L-SMASH-Works and vs-placebo
installations.

On Apple Silicon with macOS 15 or newer, you can install the plugin wheels
into the same environment after syncing. You still need a working Vulkan
implementation for HDR. Repeat this step if a later exact sync removes the wheels.

```bash
uv pip install "vapoursynth-lsmas==1310.0.0.0" "vs-placebo==2.0.5"
```

On macOS, the BestSource 23 wheels used by the viewer require macOS 15 or newer
on Intel and Apple Silicon. Check the native plugin prerequisites when building
from source on an older system.

If you do not need native panel review, omit `--extra vsview` while
retaining the required native renderer dependencies. BestSource is owned by VSView's
UI workspace; generated Frame Compare sessions continue to load sources through
L-SMASH-Works and its Frame Compare-owned index paths.

Put at least two versions of the same video in `comparison_videos/` in the
repository. Use the managed entry point for every command:

```bash
uv run --no-sync frame-compare wizard
uv run --no-sync frame-compare doctor
uv run --no-sync frame-compare run --root . --dry-run
uv run --no-sync frame-compare run --root .
```

## Install with pip

Create and activate a Python 3.13+ virtual environment, then install from the clone:

```bash
python -m pip install ".[vsview]"
```

For a pip-managed installation, run `frame-compare wizard`, `doctor`, and `run`
directly, without the `uv run --no-sync` prefix. The pip installation still relies
on your native FFmpeg, VapourSynth R82, and L-SMASH-Works 1310 setup.

Put at least two supported video files in `comparison_videos/`, then follow
[Your first comparison](first-comparison.md).

## Check the runtime

[Requirements](../reference/requirements.md) summarizes what you need. The
[Supported media runtime](../supported-media-runtime.md) record lists the supported
reference stack, exact source revisions, and platform policies. Native installs
may resolve distribution-managed FFmpeg and Vulkan components differently, so
`frame-compare doctor --json` and a generated-fixture smoke test are required after
any runtime change.

Unmanaged Windows, Linux, and macOS use OS-scoped selected-contract identities; their
native binary hashes are not verified. After replacing native FFmpeg,
VapourSynth, or source-plugin binaries, clear generated caches and Frame Compare-owned
indexes before reuse.
