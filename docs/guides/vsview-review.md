---
description: Confirm or enter alignment by eye in the VSView alignment panel.
---

# VSView alignment review

The VSView alignment panel is the only place to confirm or enter alignment by eye. It
runs inside VSView and saves one decision for the whole set of sources.

## Before you start

The Windows portable bundle includes the panel. On Linux, follow the
[native installation instructions](../getting-started/native.md#install-with-uv)
with `--extra vsview`. Install VSView in the same Python environment as Frame Compare
so it can discover the panel. Docker runs headless.

Turn review on with `audio_alignment.use_vsview = true`, or require it with
`--force-interactive-alignment`:

```toml
[audio_alignment]
use_vsview = true
```

If optional review cannot start, Frame Compare keeps the current alignment and points
you to `doctor`, while forced review fails.

## Confirm matching frames

1. Browse each source to the same visual moment with VSView’s source selector.
   Generated review sessions automatically **Unlink** playheads so each source keeps
   its own original-frame position.
2. Open **Tool Panel → Frame Compare Alignment Review** and check the original-frame
   numbers for Reference and every comparison. Tracking starts when the workspace
   loads, including while the panel is closed or another tool is selected.
3. Pause playback and allow any seek to finish, then choose **Confirm matching frames**.
   This saves the complete set once. Close VSView to resume Frame Compare.

In this example, the first sunset frame is 48 in the reference and 44 in the
comparison. Watch how to match the cut and confirm the four-frame offset.

<div class="fc-lesson" markdown>

<video class="fc-demo__video" aria-label="Match a scene cut in VSView" controls playsinline preload="none" width="1920" height="1080" poster="../../showcase/vsview.webp" src="../showcase/vsview.mp4"></video>

<div class="fc-demo__links" markdown>

<details class="fc-disclosure" markdown>
<summary>Video transcript</summary>

- **0:00** At frame 44, Master shows daylight and Encode shows sunset.
  Find the first sunset frame in each source.
- **0:04** In Reference, step forward from frame 47. The **Original frame**
  label shows 48 at the cut.
- **0:10** In Comparison 1, step forward from frame 43. Encode cuts to
  sunset at 44. The unlinked reference stays at 48.
- **0:16** Open **Tool Panel** at the top right and choose **Frame Compare
  Alignment Review**. Pause and wait for “2/2 frames ready”.
- **0:23** Check both original frames, Master 48 and Encode 44.
- **0:27** Choose **Confirm matching frames** once to save the whole set.
- **0:31** The offset is reference minus comparison, `48 − 44 = +4` frames.
- **0:35** When “Alignment choices saved” appears, close VSView to resume
  Frame Compare.
- **0:38** The sunsets match. The summary reads `Encode +4f · confirmed in VSView`.

[EBU/DVB footage](https://dvb.org/specifications/verification-validation/hevc-test-content/)
© EBU, shot by Frans de Jong (EBU), PQ10 conversion by Andrew Cotton (BBC),
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Tonemapped and edited for this guide.

</details>

Silent · [0:42 MP4](../showcase/vsview.mp4)

</div>

</div>

Browsing and editing never save alignment. The confirmation expresses your intent
that the listed original frames match; it does not certify which pixels finished
presenting. Confirmation is disabled while the workspace is playing, seeking,
loading, draining a paused frame, or unavailable. Other VSView background jobs may
temporarily postpone confirmation while its shared worker pool is busy.
The panel keeps the waiting reason visible even when every frame is manually
entered; manual frame entry does not bypass this wait. Focus a panel action and
press Space to activate it; Space elsewhere retains the viewer playback shortcut.
A changed set refreshes the numbers and requires another
click. A valid frame zero is preserved.

You can enter original frame numbers directly in the source rows. Any edit, including
an empty or invalid value, protects that row from automatic updates. **Use viewer frame**
replaces that manual draft with its source’s retained viewer position and resumes
tracking. Focused editing is protected. Other source rows continue tracking.
Automatic tracking uses a contained bridge to the pinned VSView 0.16.2 workspace;
if unavailable, the panel explains how to unlink playheads and enter frames manually.
Ordinary VSView sessions are unaffected.

### Read the preview labels

Video labels show the source and its native **Original frame**, followed by
**Predicted for this frame (opening hints)** for every other source in output order.
Names and stable roles identify each target. These estimates follow the viewed frame
using immutable session-opening offsets, even after Save or Keep. Provisional edges
are marked; unavailable or outside-range hints never mean matching content is absent.
If the whole list cannot fit, static labels explicitly say live hints are unavailable.
The panel lists the actual tracked or manually entered original frames for confirmation.

The preview is untrimmed and uses VSView's SDR packing. How Frame Compare prepares
the clip depends on the session.

- **HDR with tone mapping enabled.** Source PQ or HLG and other HDR properties guide
  mapping. VSView receives full-range RGB with sRGB transfer and BT.709 primaries.
  If libplacebo is unavailable, the preview keeps the original samples and fills
  missing HDR properties from the source. The preview warns that colors and
  brightness may be inaccurate. Rendering HDR screenshots with tone mapping
  enabled still requires a working libplacebo installation.
- **Tone mapping disabled.** Without a parent frame-property snapshot for the
  source, Frame Compare leaves the clip's properties as-is, including unspecified
  values. When a snapshot is present, Frame Compare sets matrix, transfer, and
  primaries to their BT.709 defaults wherever the corresponding snapshot field
  is missing, unreadable, or unspecified. This can overwrite valid clip tags,
  including PQ transfer and BT.2020 primaries. Other fields retain their clip
  values. VSView then applies its ordinary SDR packing. SDR sources follow this
  path even when tone mapping is enabled.
- **Legacy sessions without tone-map settings.** These follow the disabled path.
  The presence and contents of the parent snapshot govern preview defaults, and
  VSView applies its ordinary SDR packing.

If neither live nor static labels fit, a warning accompanies the preview and explicit
numeric entry remains available.

## Enter known values

Source frame numbers use the stable lineup and the same **Confirm matching frames** action.
For known offsets, expand **Enter alignment manually...**, choose **Known offsets**,
enter every signed `reference − comparison` offset, then choose **Confirm these known offsets**.
This is a separate input basis: source frame drafts are retained but not submitted. Closing the
manual controls returns to source frames without losing the offset drafts.
With no base trims a positive offset trims Reference and a negative offset trims the comparison.

## Keep the current alignment

**Keep current alignment** retains existing applied offsets without confirming a
provisional candidate or the unsaved frame lineup. The terminal message is
**Keep decision saved — frame lineup was not confirmed**.

## What happens next

Successful confirmation shows **Alignment choices saved**, followed by
**Close VSView to resume Frame Compare.** Successful confirmation or Keep freezes edits;
a failed write leaves the drafts editable. Successful confirmation shows
**Saved offset (Reference − Comparison)** with the actual signed frame value.
Video opening hints continue after saving. Known offsets and Keep do not confirm
any source frame drafts that were not submitted. A standalone generated demo has no parent comparison to resume;
its helper says to close the demo, while normal CLI review resumes Frame Compare.
Frame Compare writes one typed, atomic sibling sidecar named
`vsview_*.alignment-result.json` for the complete source set and checks session freshness.
Closing VSView without saving writes no result. Missing, malformed,
stale, mixed-session, duplicate, incomplete, and out-of-bounds results fail closed. An ordinary VSView session
stays inactive.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| Panel missing | Install the vsview extra in the same environment, or reinstall the complete Windows portable bundle |
| Inactive panel | Open a newly generated Frame Compare session; ordinary VSView sessions stay inactive |
| Prediction unavailable | Choose/verify matching original frame numbers manually; unknown hints do not prevent confirmation |
| Seek rejected | Pause playback, activate the intended source, then wait for the frame to settle before confirmation |
| Saved result rejected | Generate a fresh session; stale, mixed-session, duplicate, incomplete and out-of-bounds results are rejected |
