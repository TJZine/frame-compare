---
description: Open the report, switch views, inspect frames, keep review notes, and choose screenshot overlays.
---

# Reports and overlays

The report is a static HTML page for comparing every rendered frame across your
sources. It opens in any current browser without a server.

[Try the demo report](../showcase/report.html) with six frames from two HDR sources.
Drag the divider across the sailboat to the right of the sun. On a desktop,
press <kbd>G</kbd> to compare both images side by side. The demo pairs frames by
number with audio alignment off. The boat appears in only one shot, a reminder
to check timing before judging image quality. The demo uses 1920 × 1080 images
compressed for the web.

<figure class="fc-figure">
  <img src="../images/report-overview.webp" alt="Frame Compare report in Slider mode comparing the EBU DVB PQ10 reference with the HLG10 comparison at frame 1000." width="1600" height="1000" loading="lazy">
  <figcaption>Slider mode reveals one source against another across the divider; source labels name each side. Footage © EBU, CC BY 4.0.</figcaption>
</figure>

## Open and keep a report

Every completed comparison can produce a report. The canonical `report.html` sits at
the root of the reserved run folder beside `screenshots/`. Keep that folder together so
relative image paths work when you move, archive, or open the result on another machine.

`report.auto_open = true` is the default for an interactive local run. Auto-open is
suppressed for JSON, quiet, and non-TTY output. A Docker container cannot open the host
browser; use the host helper and the exact path printed by the run.

Set `report.embed_images = true` when one HTML file is more convenient than a folder;
the file becomes much larger.

```toml
[report]
embed_images = true
```

## Views

`report.default_mode` sets the view a report opens in: `slider` (default), `overlay`
(Single), `diff`, or `blink`. Grid cannot be the default.

| View | Use it for |
| --- | --- |
| Slider | Reveal one source against another across a draggable divider to inspect spatial differences such as crop, scaling, haloing, texture, denoising, grain, and subtle tone changes. |
| Single | Show one source at a time for source-specific checks. |
| Diff | Highlight pixel differences between the selected pair to find where sources diverge, then judge the difference in Slider or Blink. |
| Blink | Alternate the selected pair to reveal grain structure, small exposure changes, and differences a stationary divider hides; browser timing is not frame-accurate playback. |
| Grid | Show every source together so outliers stand out, then pick a pair for Slider, Diff, or Blink. |

<figure class="fc-figure">
  <img src="../images/report-grid.webp" alt="Report in Grid view showing the PQ10 reference and HLG10 comparison side by side at frame 1000." width="1600" height="1000" loading="lazy">
  <figcaption>Grid view keeps every source on screen; pick the outlier, then switch to Slider. Footage © EBU, CC BY 4.0.</figcaption>
</figure>

## Navigate and inspect

Move between frames with the frame selector, the arrow buttons, or the filmstrip, which
filters by category and has **Compact**, **Normal**, and **Large** sizes. Choose the
pair with the two source selectors and swap them with the button between them.
Each selector starts with the short source name. Hover over the closed selector
to see the full name.

The viewport palette holds zoom, fit, viewport reset, fullscreen, **Source labels**,
and **Lens**. In Grid, the palette sits below or beside the cells, keeping footer
labels clear. The frame selector shows the current frame in the toolbar. In
fullscreen Grid, the frame chip shows it below the cells. In the other modes the
palette floats over the image. `report.include_filmstrip = false` hides the filmstrip.
The toolbar shows **Offset** when the displayed pair has a spatial adjustment.
Image offset moves the picture while leaving timing alignment as it was.

Selectors identify the source at the point of selection. In Slider, Single, Diff,
and Blink, source labels stay near the bottom while you zoom and pan. They sit
above the frame chip and above a horizontal palette or beside a vertical one.
Baked text stays with screenshots uploaded to slow.pics and is unaffected by the
source-labels toggle.

When baked text already provides enough context, hide source labels to reduce
overlapping
text.

Source labels show each source's complete file size. Use file size as context; it does
not measure bitrate or quality. Open **Report Information** to see when the report was generated in your browser's
locale. Hover over **Generated** for the exact timestamp.

### Inspector

Open the **Inspector** with **Inspector** or <kbd>I</kbd>. Its **Frame** tab lists every
source's own frame number and picture type for the current comparison frame. **Clips**
shows each source's name, filename, picture size, length, file size, presentation, and
signal.

**Image offset** shifts a source spatially and never changes timing. **Review**
holds bookmarks, tags, notes, and the preferred source.

<figure class="fc-figure">
  <img src="../images/report-inspector.webp" alt="Report with the Inspector open on the Clips tab, listing each source's picture size, length, file size, presentation, and signal." width="1600" height="1000" loading="lazy">
  <figcaption>The Clips tab shows each source's identity, HDR signal, and how it was presented for review. Footage © EBU, CC BY 4.0.</figcaption>
</figure>

### Lens

Turn the lens on with **Lens** or <kbd>L</kbd> to magnify the area under the pointer.
Lens settings can add a caption naming the magnified source; in Diff it names both
sources. Drag the lens window's grip to move it.

<figure class="fc-figure">
  <img src="../images/report-lens.webp" alt="Report in Slider mode with the lens magnifying the area under the pointer." width="1600" height="1000" loading="lazy">
  <figcaption>The lens magnifies the area under the pointer; drag its grip to move the window. Footage © EBU, CC BY 4.0.</figcaption>
</figure>

### Report information

The toolbar names the comparison. The title uses the title from
TMDB when available, the shared title from the filenames, or the short source labels.
Open the Clips inspector or Report Information to see the original filenames.

The **Report information** button in the toolbar opens the **Report Information** dialog,
including in an empty report. This is the single place for Generated and Content.
It lists the title, report ID, generated time, frame and source counts, the **Opens in** view,
the default pair, the slow.pics link when uploaded, and every source. Its **Rendering** section
states
whether tonemapping ran and the shared applied transform and controls, or that the
transform varies by source. The Clips inspector shows each source's actual transform,
resolved source peak and its origin. Requested settings remain
separate in the report payload. New reports use payload 1.4 and new report identities;
existing saved reports stay viewable, and review imports require an exact report ID
and payload version.

<figure class="fc-figure fc-figure--narrow">
  <img src="../images/report-information.webp" alt="Report Information dialog listing the title, report ID, generated time, content, the Opens in view, the default pair, and the sources." loading="lazy">
  <figcaption>Report Information holds the report's metadata and rendering settings in one place. Footage © EBU, CC BY 4.0.</figcaption>
</figure>

### Keyboard shortcuts

| Action | Keys |
| --- | --- |
| Previous or next frame | <kbd>←</kbd> <kbd>→</kbd> |
| First or last frame | <kbd>Home</kbd> <kbd>End</kbd> |
| Cycle the source | <kbd>↑</kbd> <kbd>↓</kbd> |
| Select a source directly | <kbd>1</kbd>–<kbd>9</kbd> |
| Swap the pair | <kbd>X</kbd> |
| Slider, Single, Diff, Blink, Grid | <kbd>S</kbd> <kbd>O</kbd> <kbd>D</kbd> <kbd>B</kbd> <kbd>G</kbd> |
| Toggle source labels | <kbd>H</kbd> |
| Toggle the filmstrip | <kbd>F</kbd> |
| Toggle the Inspector | <kbd>I</kbd> |
| Toggle the lens | <kbd>L</kbd> |
| Pause Blink or change its speed | <kbd>Space</kbd> <kbd>[</kbd> <kbd>]</kbd> |
| Zoom in or out | <kbd>+</kbd> <kbd>-</kbd> |
| Reset the viewport | <kbd>R</kbd> or double-click |
| Open help | <kbd>?</kbd> |
| Close a panel or exit fullscreen | <kbd>Esc</kbd> |

## Review notes

Review notes stay in this browser for this report. The **Review** tab lets you
bookmark a frame, choose a tag or preferred clip, and write a note of up to
1000 Unicode scalars.

In **Diff**, wait for both images to load before editing a frame. If one
fails to load, choose **Retry** or select another frame.

Use **Export review JSON** to keep a copy and **Import review JSON** to load it.
Import checks that the file matches this report and asks before replacing saved
notes.

Tabs that share browser storage can edit different frames or different fields
on the same frame. If both tabs edit the same note, the last save wins.
Wait for the saved count before closing the tab. In browsers without Web Locks,
edit in one tab at a time to avoid overlapping saves.

If the viewer says changes will last only for this session, export the notes
before closing the report to keep a copy.

For each report, this browser also remembers the current frame, view mode, left,
right, and active sources, reveal position, viewport fit, zoom, and pan
(including Grid pan), overlay visibility, filmstrip size and collapsed state,
Inspector open state and selected tab, Blink speed, palette orientation, and
pair alignments. The viewer keeps this state and review notes in browser storage
outside the report and run folder. Clearing browser storage removes both, and
opening the report from a different URL can make them unavailable. Each generated
report embeds its viewer, so updating Frame Compare leaves existing report files
as they are.

## Screenshot overlays

Choose a baked screenshot overlay with the `--overlay` run option or
`screenshots.overlay_mode`:

| Mode | Use |
| --- | --- |
| `none` | No baked text; exact-frame facts remain available to the report |
| `minimal` | Source identity, then available comparison frame, picture type, and file size |
| `standard` | Minimal provenance plus one selection line, source resolution/size, and transformed output size when relevant |
| `diagnostic` | Standard context plus only observed signal, applied tonemap, HDR static, exceptional geometry, and labeled Dolby Vision RPU presence |

Bake the extra evidence into every screenshot:

```toml
[screenshots]
overlay_mode = "diagnostic"
```

`screenshots.include_frame_number = false` removes the frame number from baked overlays.

Frame numbering distinguishes the comparison frame from each mapped source frame when
they differ. The denominator, when shown, is the untrimmed source total. Picture type is
read from the exact selected original source frame; unknown values are omitted,
and screenshot generation still succeeds. The diagnostic **Signal** line labels
source-level Dolby Vision RPU presence as `DV RPU (clip)`. It adds
`DV RPU (frame)` only when the selected original frame supplies RPU evidence.

File size is the complete container storage cost, formatted with binary MiB/GiB/TiB
units. It does not rank quality, bitrate efficiency, or a comparison winner. Tonemap
target nits describe the configured output transform; they do not measure luminance
for the selected frame.

Overlay text is part of the rendered image. Viewer labels and controls are browser
presentation and can be hidden or changed without modifying the screenshots.
Frame Compare uses its bundled Inter Regular font for deterministic overlay typography
and glyph coverage across packaged Windows and Docker runtimes. The bundled font is
distributed under the SIL Open Font License 1.1.

## Recommended review sequence

1. Start in **Grid** to identify obvious outliers.
2. Choose the reference and one comparison.
3. Use **Slider** for spatial and texture differences.
4. Use **Diff** to locate small changed regions.
5. Use **Blink** to judge grain, exposure, and subtle presentation changes.
6. Inspect metadata and selection context when a frame looks suspicious.
7. Check several categories and both early and late aligned frames.
8. Record notes only after confirming source identity and alignment.

## Archive or share a report

- Keep `report.html` and `screenshots/` together.
- Archive the complete run folder.
- Prefer `report.embed_images = true` only when you need a single-file report.
- Review filenames and metadata before sharing; they may disclose source names.
- Browser-local notes are not automatically included in the run folder.

Hiding source labels does not make the report blind or anonymous. Source identity can
appear in baked overlays, physical filenames, report metadata, and viewer labels.

For exact opening precedence, persistence, and report-generation behavior, see the
[report contract](../current-cli-contract.md#report-auto-open-ownership) and
[Current architecture](../current-architecture.md#report-viewer).
