---
template: home.html
title: Documentation
description: Compare two or more videos frame by frame. Generate matching screenshots and an interactive offline report from the command line.
hide:
  - navigation
  - toc
  - path
---

<div class="fc-home" markdown>

<section class="fc-demo" id="watch-demo" aria-labelledby="demo-title" markdown>

<div class="fc-demo__heading" markdown>

<p class="fc-demo__eyebrow">Video demo · 0:50 · Silent</p>

## From terminal to report { #demo-title }

</div>

<video class="fc-demo__video" aria-labelledby="demo-title" controls playsinline preload="none" width="1920" height="1080" poster="showcase/poster.webp" src="showcase/trailer.mp4"></video>

<div class="fc-demo__links" markdown>

<details class="fc-disclosure" markdown>
<summary>Video transcript</summary>

- **0:00** “Two HDR sources. Frame 1000.” A divider splits the sunset over the
  harbour between the PQ10 and HLG10 sources.
- **0:05** The Frame Compare logo appears. The terminal shows
  `frame-compare run --skip-metadata --no-upload`.
- **0:10** “Pick a number or sample bright and dark scenes.” A filmstrip
  scrolls to the requested frame 1000.
- **0:16** The offline report opens. The slider moves across the boats,
  revealing one source against the other.
- **0:23** “Spot the sailboat.” Grid places the screenshots side by side.
  A sailboat to the right of the sun is visible only in the HLG10 shot.
- **0:27** The lens magnifies the hull of the sailboat.
- **0:32** The Clips tab in the Inspector lists each source's HDR signal.
- **0:37** The reviewer bookmarks a frame and saves a note in the browser.
  “Check the highlights around the sailboat.”
- **0:43** The video closes with the Frame Compare documentation address
  (`tjzine.github.io/frame-compare/`) and footage credits.

[Footage](https://dvb.org/specifications/verification-validation/hevc-test-content/)
© EBU, shot by Frans de Jong (EBU), PQ10 conversion by Andrew Cotton
(BBC), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
The video uses tonemapped, cropped and edited footage.

</details>

[Open MP4](showcase/trailer.mp4)

</div>

<div class="fc-demo__copy" markdown>

Open the [six-frame demo report](showcase/report.html) to magnify the sailboat,
check each clip’s HDR signal, or bookmark a frame.

[Run your first comparison](getting-started/first-comparison.md)

</div>

</section>

## Report views

Each run writes one `report.html` with every rendered frame for every source. You
switch views inside the report.

=== "Slider"

    <figure class="fc-figure">
      <img src="images/report-overview.webp" alt="Report in Slider view comparing the PQ10 reference with the HLG10 comparison at frame 1000." width="1600" height="1000" loading="lazy">
      <figcaption>Use Slider for crop, scaling, haloing, texture, grain, and tone. Footage © EBU, CC BY 4.0.</figcaption>
    </figure>

=== "Grid"

    <figure class="fc-figure">
      <img src="images/report-grid.webp" alt="Report in Grid view showing both sources side by side at frame 1000." width="1600" height="1000" loading="lazy">
      <figcaption>Use Grid to find the source that differs, then compare it in Slider. Footage © EBU, CC BY 4.0.</figcaption>
    </figure>

=== "Inspector"

    <figure class="fc-figure">
      <img src="images/report-inspector.webp" alt="Report with the Inspector open on the Clips tab, listing each source's picture size, length, file size, presentation, and signal." width="1600" height="1000" loading="lazy">
      <figcaption>The Clips tab lists each source's size, length, and HDR signal. Footage © EBU, CC BY 4.0.</figcaption>
    </figure>

=== "Lens"

    <figure class="fc-figure">
      <img src="images/report-lens.webp" alt="Report in Slider view with the lens magnifying the area under the pointer." width="1600" height="1000" loading="lazy">
      <figcaption>Drag the lens grip to move the window. Footage © EBU, CC BY 4.0.</figcaption>
    </figure>

## How a comparison runs

<div class="fc-features" markdown>

<div class="fc-feature" markdown>

<div class="fc-feature__visual">
  <ol class="fc-strip" aria-label="Frames selected in the example run">
    <li><img src="images/home-strip-45.webp" alt="" width="480" height="270">45 · Bright</li>
    <li><img src="images/home-strip-83.webp" alt="" width="480" height="270">83 · Random</li>
    <li><img src="images/home-strip-948.webp" alt="" width="480" height="270">948 · Random</li>
    <li class="fc-strip__user"><img src="images/home-strip-1000.webp" alt="" width="480" height="270">1000 · User</li>
    <li><img src="images/home-strip-1050.webp" alt="" width="480" height="270">1050 · Dark</li>
    <li><img src="images/home-strip-1080.webp" alt="" width="480" height="270">1080 · Random</li>
  </ol>
</div>

### Frame selection

Name frames by number, or let Frame Compare add random, dark, bright, and motion
frames. The same seed selects the same frames.

[Frame selection and analysis](guides/analysis-modes.md)

</div>

<div class="fc-feature" markdown>

<div class="fc-feature__visual">
  <img src="images/diagram-audio-offset.svg" alt="The reference and comparison audio tracks show the same pattern shifted in time; the shift is the offset." width="640" height="190">
</div>

### Audio alignment

Frame Compare estimates each comparison's offset from its audio. The offset is
applied only when the video confirms it and every other check passes; otherwise the
run reports `NOT APPLIED` and you review it.

[Audio alignment](guides/audio-alignment.md)

</div>

<div class="fc-feature" markdown>

<div class="fc-feature__visual">
  <img src="images/hdr-diagnostic-overlay.webp" alt="Diagnostic overlay on the HLG10 comparison listing the source, the HLG BT.2020 signal, and the BT.2390 tonemap at 100 nits." width="1920" height="1080" loading="lazy">
</div>

### HDR tonemapping

PQ and HLG sources are tonemapped with vs-placebo. The diagnostic overlay prints the
detected signal and the applied tonemap on each screenshot.

[HDR and tonemapping](guides/hdr-tonemapping.md)

</div>

<div class="fc-feature" markdown>

<div class="fc-feature__visual" markdown>

```text
pq10-reference + hlg10-comparison/
├── report.html
├── screenshots/
├── generated/
├── run_info.toml
└── run_result.toml
```

</div>

### Offline report

Each run writes its own folder. The report links to its screenshots by relative
path, so you can move or archive the folder as a whole.

[Output layout](reference/output-layout.md)

</div>

</div>

## Install

Every route follows the same four steps. The routes differ in who provides Python and
the media libraries.

<div class="fc-cards" markdown>

- [Windows portable](getting-started/windows-portable.md)

    Complete runtime, VSView alignment panel, and a ZIP installer. Use this on Windows 10 or 11.

- [Docker](getting-started/docker.md)

    Headless runtime with software Vulkan for HDR. Reports stay on the host. Use
    this on macOS and Linux.

- [Native source](getting-started/native.md)

    Bring your own FFmpeg, VapourSynth, L-SMASH-Works, vs-placebo, and Vulkan. Use
    this if you already run VapourSynth.

</div>

## Your first comparison

Before running the wizard, put at least two supported videos in the input folder
you’ll select. These examples use the default folder, `comparison_videos/`.
Check the sources, reference, and requested frames in the dry run before
running the final command.

=== "Windows portable"

    Use `comparison_videos/` inside the active portable bundle. Open a new
    PowerShell window after installation.

    ```powershell
    frame-compare wizard           # set the input folder, reference, and frames
    frame-compare doctor           # check the media runtime
    frame-compare run --dry-run    # list what a run would do
    frame-compare run              # run the comparison
    ```

=== "Docker"

    From the root of the cloned repository, prepare the host folders.

    ```bash
    export FRAME_COMPARE_HOST_UID="$(id -u)"
    export FRAME_COMPARE_HOST_GID="$(id -g)"
    mkdir -p config comparison_videos generated
    ```

    Copy the videos into `comparison_videos/` on the host. Run these commands
    in the same terminal.

    ```bash
    docker compose build frame-compare-run
    docker compose run --rm frame-compare-wizard
    docker compose run --rm frame-compare-run doctor
    docker compose run --rm frame-compare-run run --root /workspace --dry-run
    docker compose run --rm frame-compare-run run --root /workspace
    ```

=== "Native with uv"

    Use `comparison_videos/` in the cloned repository. Run these commands
    from the repository root.

    ```bash
    uv run --no-sync frame-compare wizard
    uv run --no-sync frame-compare doctor
    uv run --no-sync frame-compare run --root . --dry-run
    uv run --no-sync frame-compare run --root .
    ```

[Your first comparison](getting-started/first-comparison.md) covers each stage and
the Docker setup.

## Reference

<div class="fc-cards" markdown>

- [Configuration](reference/configuration.md)

    Each key with its values and default.

- [Commands](reference/commands.md)

    Every command and option.

- [Exit codes](reference/commands.md#exit-codes)

    Codes returned to scripts.

- [Troubleshooting](guides/troubleshooting.md)

    Problems listed by stage.

</div>

</div>
