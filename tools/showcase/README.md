# Refresh the harbour demo

The published media in `docs/showcase/` is static. A normal docs build needs
neither a media runtime nor a browser. Run the following from the checkout root
when changing the report UI, the demonstration, or its footage.

Use the project's working native environment with the dev group, FFmpeg with
libwebp, libx264 and prores_ks, and desktop Chromium. The scripts use the Node 24
binary from the dev environment and an isolated browser profile. On Windows they
default to Microsoft Edge. Set `REPORT_BROWSER` to another Chromium executable
if needed. Allow several GB outside the checkout for footage, indexes, PNGs
and the ProRes master.

## Make the real reports

Check the two official [EBU/DVB HEVC streams](https://dvb.org/specifications/verification-validation/hevc-test-content/)
against the SHA-256 values in [the capture record](../../docs/images/README.md).
Use a fresh working folder. The commands below expect the short names from
that record in a separate input folder. They remux the video streams without
transcoding to avoid decoder seek failures observed on the original TS files.
Audio is omitted. The comparison uses equal frame numbers, which can show
different moments in the two edits.

```powershell
$source = 'C:\FrameCompareDemo\source'
$work = Join-Path $env:TEMP ("harbour-" + [guid]::NewGuid())
New-Item -ItemType Directory "$work/config","$work/comparison_videos" | Out-Null
Copy-Item tools/showcase/harbour.toml "$work/config/config.toml"
foreach ($name in 'pq10-reference','hlg10-comparison') {
    ffmpeg -v error -nostdin -i "$source/$name.ts" -map 0:v:0 -c:v copy -tag:v hvc1 "$work/comparison_videos/$name.mp4"
    if ($LASTEXITCODE) { throw "Remux failed for $name" }
    ffprobe -v error -show_entries stream=nb_frames,width,height,color_transfer,r_frame_rate "$work/comparison_videos/$name.mp4"
    if ($LASTEXITCODE) { throw "Probe failed for $name" }
}
uv run --no-sync frame-compare doctor --root $work
if ($LASTEXITCODE) { throw 'Check media runtime' }
uv run --no-sync frame-compare run --root $work --skip-metadata --no-upload
if ($LASTEXITCODE) { throw 'Comparison failed' }
$run = (Get-ChildItem "$work/generated/*/report.html").DirectoryName
uv run --no-sync frame-compare run --root $work --skip-metadata --no-upload --overlay diagnostic --frames 1000 --random-frame-count 0 --bright-frame-count 0 --dark-frame-count 0 --motion-frame-count 0 --skip-analysis
if ($LASTEXITCODE) { throw 'Diagnostic run failed' }
$diagnostic = (Get-ChildItem "$work/generated/*/report.html" | Where-Object DirectoryName -ne $run).DirectoryName
```

Both probes should show 1,500 frames, 50 fps, 7680 × 4320, with PQ
(`smpte2084`) and HLG (`arib-std-b67`), respectively. Check the six pairs in
the first report. Look for scene cuts, timing differences, broken images and
private data. Check that the sailboat appears only on the HLG side at frame
1000. The filmstrip in `film/timeline.js`, the export list in `stills.mjs`,
the sample checks and the homepage all depend on this exact set.

## Capture and render

Run each block as a unit. Stop on any failure and discard partial exports
before retrying. The still exporter checks all inputs before starting FFmpeg,
but a conversion can still fail after earlier images have been written.

```powershell
$node = uv run --no-sync python -c "from nodejs_wheel import node; node(['-p','process.execPath'])"
if ($LASTEXITCODE) { throw 'Node lookup failed' }
& $node tools/showcase/capture.mjs $run "$work/captures"
if ($LASTEXITCODE) { throw 'Capture failed' }
& $node tools/showcase/stills.mjs $run "$work/captures" $diagnostic "$work/stills"
if ($LASTEXITCODE) { throw 'Still export failed' }
& $node tools/showcase/film/render.mjs $run "$work/captures" "$work/film" proof
if ($LASTEXITCODE) { throw 'Trailer proof failed' }
```

Inspect the stills and `film/proof.jpg`. Check the Grid fills both cells, the lens
tracks the hull, the Inspector shows both signals, and text fits the screen.
The main edit and shorter cut share the timeline. Titles, the command and
the pointer are composited over real frames and UI captures. The slider
close-up animates the divider continuously between two captured positions.
Update the transcript in `docs/index.md` when the edit changes.

```powershell
& $node tools/showcase/film/render.mjs $run "$work/captures" "$work/film" all
if ($LASTEXITCODE) { throw 'Trailer render failed' }
```

The output includes a silent 50-second H.264 trailer, a ProRes master, an
18-second cutdown, a poster and the proof sheet. Use `trailer`, `cutdown`,
`poster` or `proof` instead of `all` for individual outputs. Review the final
encodes before replacing the site assets.

## Render the two guide videos

The `alignment` animation draws illustrative waveforms and needs no media
captures. The `vsview` edit needs a separate capture session. See the
[VSView alignment example](../../docs/images/README.md#vsview-alignment-example)
for the source edit, frame numbers and runtime. Use `tools/showcase/vsview.toml`
as `config/config.toml` in that workspace, with `Harbour Master.mp4` and
`Harbour Encode.mp4` in its `comparison_videos` folder. From an interactive
native terminal in that workspace, run:

```powershell
frame-compare run --force-interactive-alignment --skip-metadata --no-upload --skip-analysis
```

Keep the following PNG inputs in the film capture directory. Review every
crop if the VSView layout, font, device scaling or source names change.

| Images | Capture |
| --- | --- |
| `cut-Master-44.png`, `cut-Master-48.png`, `cut-Encode-44.png` | Original SDR frames at 1280 × 720, decoded with the BT.709 matrix |
| `native-ref-before-window.png`, `native-ref-window.png` | Reference at 47 and 48, with the video fitted to the viewer |
| `native-comparison-before-window.png`, `native-comparison-window.png` | Comparison at 43 and 44, with the reference held at 48 |
| `native-ready-window.png`, `native-saved-window.png` | Paused at 48 and 44, before and after confirming the matching frames |

The Qt captures are 2880 × 1800, with a 1440 × 900 logical window at scale 2.
Use the original full-window grabs, excluding desktop chrome. Close VSView
after confirmation and check the resumed run's summary and screenshot pairs.
Do not reuse a saved session or sidecar for a fresh capture.

```powershell
foreach ($film in 'alignment','vsview') {
    & $node tools/showcase/film/render.mjs $run "$work/captures" "$work/film" $film proof
    if ($LASTEXITCODE) { throw "Proof failed for $film" }
}
```

Inspect the proof sheets, then repeat without the final `proof` argument for
the MP4s. Copy the reviewed `alignment` and `vsview` WebPs and MP4s into
`docs/showcase/`. Check the transcript timings and both player URLs in the
built site. Zensical rewrites the `src` attribute but leaves `poster` relative
to the built guide URL, so the Markdown uses `../showcase/` for the video
and `../../showcase/` for its poster.

## Stage the sample

Choose a new output directory outside `docs/`. The generator makes it
available only after it has written the report and all twelve WebPs.

```powershell
$sample = Join-Path $work 'sample'
uv run --no-sync python tools/showcase/sample/prepare.py $run $sample
if ($LASTEXITCODE) { throw 'Sample generation failed' }
```

The sample script reads the trusted local report payload and rebuilds the viewer
with this checkout. It writes a web-specific report ID, opens on frame 1000 and
keeps review storage separate from the original run. On first visit at widths
up to 768 px, the sample uses Fit height to keep the sailboat in view. Saved
fit settings take precedence. Report Information includes attribution and an
explanation of the lossy previews.

Open `$sample/report.html` and check all six pairs, the source labels and
the credits before copying anything. Keep the staged folder intact.

## Update and verify the site

Back up the current report and frames together. Copy the reviewed frames
first and the report last. Leave the guide videos and posters in place.

```powershell
$stills = Get-ChildItem -LiteralPath "$work/stills" -Filter *.webp -File -ErrorAction Stop
if ($stills.Count -ne 14 -or ($stills | Where-Object Length -eq 0)) { throw 'Incomplete still export' }
$frames = Get-ChildItem -LiteralPath "$sample/frames" -Filter *.webp -File -ErrorAction Stop
if ($frames.Count -ne 12 -or ($frames | Where-Object Length -eq 0)) { throw 'Incomplete sample frames' }
$report = Get-Item -LiteralPath "$sample/report.html" -ErrorAction Stop
if (!$report.Length) { throw 'Empty report' }

$backup = New-Item -ItemType Directory -Path "$work/previous-sample" -ErrorAction Stop
Copy-Item -LiteralPath docs/showcase/frames,docs/showcase/report.html -Destination $backup.FullName -Recurse -ErrorAction Stop
foreach ($file in $frames + $report) {
    $target = Join-Path docs/showcase $file.FullName.Substring($sample.Length + 1)
    Copy-Item -LiteralPath $file.FullName -Destination $target -ErrorAction Stop
    if ((Get-FileHash -LiteralPath $file.FullName).Hash -ne (Get-FileHash -LiteralPath $target).Hash) {
        throw "Sample copy failed for $target"
    }
}
Copy-Item -LiteralPath $stills.FullName -Destination docs/images/ -ErrorAction Stop
Copy-Item "$work/film/poster.webp","$work/film/trailer.mp4" docs/showcase/ -ErrorAction Stop
uv run --isolated --only-group docs --frozen zensical build --clean --strict
if ($LASTEXITCODE) { throw 'Documentation build failed' }
```

The copy is not atomic. If interrupted, restore both `frames/` and
`report.html` from `$work/previous-sample` or repeat the complete copy from
the reviewed folder. Check the hashes and rebuild before committing.

Serve the build locally under `/frame-compare/`. Check the homepage and both
guide links, the keyboard divider, playback and transcript, the six pairs,
Inspector, bookmarks and note export. Check a narrow viewport and both themes.
Update the capture record with changes to the source, runtime or processing.
Keep EBU, Frans de Jong and Andrew Cotton credits and the CC BY 4.0 link with
the footage. Keep drafts, source clips, captures, masters and caches outside Git.
