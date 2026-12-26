# Supported Media Runtime

Frame Compare treats its media dependencies as one compatibility-sensitive runtime.
Decoder plugins, FFmpeg libraries, tone mapping, generated indexes, cache identities,
portable artifacts, and license/source metadata are selected and validated together.
A version shown here is supported only as part of the complete profile described below.

## Supported component matrix

| Component | Previous baseline | Selected component | Upstream date | Selection kind | Why this selection |
| --- | --- | --- | --- | --- | --- |
| Python | 3.13.17 | **3.13.18** (Docker), **3.15.3** (Windows portable) | 2026-10-25 (Docker), 2026-12-08 (Windows) | Stable releases | Docker retains Python 3.13. Python.org distributes 3.13.18 as source and provides the official Windows embeddable ZIP for 3.15.3. |
| VapourSynth | R81 | **R82**, commit `e0fadcc1c8977e99b11ce2e478996a867a939874` | 2026-11-01 | Formal stable release | Retains API R4.3 and CPython 3.12 ABI3 wheels. Includes Matroska output metadata and GPU interoperability fixes. |
| VSView | 0.14.0 | **0.16.2** | 2026-12-11 | Stable Python release | Retains named outputs, SDR packing options and the base dependency graph. The Frame Compare alignment panel uses the version-gated workspace bridge, which reads the 0.16 loader lifecycle for readiness. |
| PySide6 | 6.12.0 | **6.12.1** | 2026-12-01 | Locked Python resolution | VSView's documented Qt backend. The portable bundle pins the matching Qt runtime and requires native startup proof before release. |
| Qt PDF (Windows) | 6.140.0, source commit `d505fc23640d2bd6345e6483eb73daf4e19f5829` | **6.140.0**, source commit `3a2e0225bb1a65795dcbd4b150279085d19d956a` | SDK build 2026-11-26 | Paired installer source commit | PySide6-Pdf 6.12.1.140 uses the separately versioned Qt PDF product. PDF remains in the portable profile; WebEngine runtime files remain excluded. |
| Qt Multimedia (Windows) | FFmpeg backend | **Native Windows backend** in Qt 6.12.1 | Paired with PySide6 6.12.1 | PySide6 Addons Windows wheel | VSView plays PCM audio through `QAudioSink`. The bundle excludes Qt's FFmpeg plugin and DLLs. |
| VSJetEngine | 1.8.1 | **2.2.0** | 2026-11-22 | Stable Python release | Selected in the locked VSView 0.16.2 graph; VSView 0.16 requires 2.2.0 or newer. |
| VSView support graph | Cyclopts 5.3.0; vsjetengine 1.8.1; BestSource 22 | **Cyclopts 5.7.5; jetpytools 3.3.2; vsjetengine 2.2.0; BestSource 23 (tag `R23`, commit `bca32dac44794d93f3e580f9573c58c4a0e7671f`); vspackrgb 2.0.0** | BestSource 2026-10-28 | Locked Python resolution | BestSource 23 requires VapourSynth R81 or newer. Its published Intel and Apple Silicon wheels require macOS 15 or newer. |
| L-SMASH-Works | 1296.0.0.0 | **1310.0.0.0**, commit `7e65185d3f08ba4ad191e9a5cbba3e2c6fd3bb67` | 2026-08-23 | Formal native release | Latest stable native release. It preserves the API 4 video source surface and adds audio source filters plus audio-gap corrections. |
| Windows L-SMASH-Works package | 1296.0.0.1 | **vapoursynth-lsmas 1310.0.0.0** | 2026-08-23 | Non-yanked official PyPI wheel | Official wheel for the 1310 native lineage. Its plugin DLL imports only Windows/UCRT system libraries; unlike the release archive DLL, it does not require external MSVCP140 or VCRUNTIME140 DLLs. |
| L-SMASH | commit `84740c5d960ab622f4c08b971dc59192bc27ef74` | commit **`d186eb95388710a7a91f6fd353169b457ebbb9db`** | 2026-07-28 | Pinned maintainer-fork commit, not a release | Exact L-SMASH revision selected and tested by L-SMASH-Works 1310. No newer appropriate formal stable tag supersedes it. |
| OBUParse (Docker) | Not present | commit **`a67fcab9cd9d56c866a7a860f8c4aeb91b8817e8`** | 2026-06-22 | Pinned commit, shared library | Required directly by the selected L-SMASH revision (`obuparse.h` and `-lobuparse`). Docker builds the shared target and preserves `libobuparse.so.2` plus its unversioned symlink. |
| FFMS2 | 5.0 | **5.0**, commit `7ed5e4d039ca9a6236bd2ebdfdd656c4304fbe04` | 2024-05-28 | Formal stable release | 5.0 remains the latest formal stable release. It is rebuilt for Docker against the selected VapourSynth and Debian FFmpeg stack and remains excluded from Windows. |
| vs-placebo | 2.0.4 | **2.0.5**, commit `e965afc70167b27924585737477fcd587942824d` | 2026-11-05 | Non-yanked stable release | Updates Dolby Vision mapping for libplacebo v7.387.0. |
| libplacebo used by vs-placebo | commit `a7a18af88ff0a17c04840dcb3246047bb6b46df3` | **v7.387.0**, commit `275f7dea27924cdd34ab2e6c20e448b6bc4fab65` | 2026-10-25 | Upstream-pinned tag | Version selected by vs-placebo 2.0.5. |
| libdovi used by vs-placebo | 3.3.2 | **3.3.2** for Docker, **3.4.0** for Windows portable | Platform-specific wheel builds | Upstream source tags | The Linux build explicitly selects 3.3.2. The Windows wheel uses the MSYS2 UCRT64 package. |
| Windows FFmpeg | `n8.1.3-9-g29e619e767` (September 2026 build) | **`n9.1-7-gb19b76de55`**, BtbN build `autobuild-2026-11-30-12-45` | 2026-11-30 | Immutable retained release artifact | End-of-month Windows x64 LGPL-only artifact from the stable FFmpeg 9.1 branch. |
| Linux FFmpeg | Debian Trixie packages | **`7:7.1.6-0+deb13u1`** | Resolved during validation | GPL-enabled Debian package | Runtime and development packages remain aligned to Debian Trixie. Required Docker fixtures use the packaged `libx264` and `libx265` encoders; Frame Compare does not replace Debian FFmpeg with a custom upstream build. |

Primary upstream evidence is recorded in `Dockerfile` and
`tools/windows_portable/manifest.windows-x64.json`. Docker fetches each exact
40-character Git commit and verifies a deterministic SHA-256 over the complete tracked
tree; it does not rely on GitHub-generated archive bytes as an immutable boundary.
Windows binary/source artifacts remain fail-closed on exact downloaded byte size and
SHA-256. Both surfaces record source revisions and license metadata.

The official L-SMASH-Works, vs-placebo, and PySide6 wheels keep the library
versions actually used by their upstream builds. New standalone dav1d, libxml2,
libvpx, xxHash, nv-codec-headers, or libdovi releases do not change those binaries;
only a new verified upstream wheel can refresh their corresponding-source records.
The selected PySide6 6.12.1 graph includes the separately packaged WebEngine and
PDF distributions. The portable bundle retains its WebEngine/Chromium payload
exclusion and keeps PDF support. Physical Windows acceptance for this candidate
remains required.

Qt PDF's source is pinned to the [official installer source package](https://download.qt.io/online/qtsdkrepository/all_os/extensions/qtwebengine/6121/61400/src_doc_examples/extensions.qtwebengine.6121.61400.src/6.12.1-0-202611261246qtwebengine-everywhere-src-6.140.0.tar.xz)
paired with [Windows SDK build `6.12.1-0-202611261246`](https://download.qt.io/online/qtsdkrepository/windows_x86/extensions/qtpdf/6121/61400/msvc2022_64/Updates.xml).
The SDK's source inventory identifies commit `3a2e0225bb1a65795dcbd4b150279085d19d956a`,
the head of the upstream `6.140.0` branch; this selection does not claim a formal final source tag.
The three PDF DLL images in the SDK and wheel match after excluding Authenticode
signing metadata. The manifest records the actual source archive's size and SHA-256;
the main Qt 6.12 source archive alone does not contain these PDF sources.

## Runtime profiles

Frame Compare owns two deterministic packaged deployment profiles. Unmanaged Windows,
Linux, and native macOS are reported as separate `unmanaged-windows`,
`unmanaged-linux`, and `native-macos` profiles so they cannot inherit portable Windows
or Debian package identity or reuse those decoder caches; they are not packaged support
profiles. Their fingerprints identify the selected Frame Compare runtime contract and
operating-system class, not independently verified installed native binaries.
Persistent cache compatibility is guaranteed only while an unmanaged installation
continues to satisfy that selected contract; replacing native decoder or FFmpeg
binaries outside the supported deployment profiles requires clearing generated caches
and Frame Compare-owned indexes before reuse.

### Windows x64 portable

- CPython 3.15.3 embeddable runtime. The bundle includes the Python license and
  omits the optional `_sqlite3.pyd` and `sqlite3.dll` files. Frame Compare and
  packaged VSView use this interpreter for the application runtime.
- VapourSynth R82 portable runtime with its CPython ABI3 wheel.
- L-SMASH-Works 1310 through the official `vapoursynth-lsmas 1310.0.0.0`
  Windows wheel.
- vs-placebo 2.0.5 Windows wheel with its selected libplacebo and libdovi
  lineages.
- VSView 0.16.2 with its base dependency graph, PySide6 6.12.1, BestSource,
  vspackrgb, and the packaged `frame-compare-alignment-review` panel entry point
  for optional native interactive review. The runtime and panel metadata must come
  from the same environment; a PATH-only VSView executable is unsupported. BestSource
  remains UI-only; generated Frame Compare sessions continue to load media through
  L-SMASH-Works.
- Standalone BtbN FFmpeg 9.1-branch Windows x64 LGPL-only artifact.
- Qt Multimedia with Qt's native Windows backend. The portable launcher selects it
  with `QT_MEDIA_BACKEND=windows`.
- FFMS2 intentionally excluded.
- Plugins load from the deterministic canonical VapourSynth package path; the
  standalone FFmpeg directory is not used for recursive DLL discovery.

### Debian Trixie / Docker

- CPython 3.13.18 slim-trixie image, with uv 0.13.14 pinned by image digest.
  Both images publish native AMD64 and ARM64 variants.
- VapourSynth R82 manylinux wheel.
- L-SMASH-Works 1310 built from source against VapourSynth API 4 and the Debian
  FFmpeg development ABI.
- OBUParse built as `libobuparse.so.2` from the pinned commit required by the
  selected L-SMASH source; the runtime image preserves the SONAME/symlink and
  verifies actual L-SMASH linkage.
- FFMS2 5.0 built from source against the same VapourSynth and Debian FFmpeg stack.
- vs-placebo 2.0.5 manylinux wheel.
- Debian Trixie FFmpeg runtime package `7:7.1.6-0+deb13u1`.
- Software Vulkan through Mesa is the canonical headless validation path.

VSView and the native Frame Compare alignment panel are optional for native
workflows. Its base package is the supported choice; the upstream `recommended` and
`full` extras add unrelated graph features and are intentionally excluded. Install
`frame-compare[vsview]` in the same environment as Frame Compare so the exact
`frame-compare-alignment-review` entry point is discoverable and loads
`AlignmentReviewPanel`. Generated Frame Compare sessions retain L-SMASH-Works source
loading and owned index paths; the panel reads only their trusted metadata and writes
an atomic typed sibling result sidecar. VSView's BestSource workspace is not a
migration of Frame Compare's analysis, probe, render, index, or cache-key source
loader.

The Linux build retains L-SMASH-Works' narrow VapourSynth-only Meson path even
though upstream marks Meson deprecated. The upstream CMake build enables several
optional dependencies by default; selecting it without an explicit option audit would
silently expand the runtime and licensing surface. This exception should be revisited
when upstream removes the Meson path or provides an equivalently narrow documented
CMake configuration. The Frame Compare maintainer owns this exception. Its stable
verification evidence is the exact-head, no-cache Docker integration workflow linked
from the active pull request and the corresponding `SOURCES.json` provenance artifact.

## Relevant compatibility changes

### VapourSynth R82

Runtime diagnostics read the release from `vapoursynth.__version__` and the API
version from `vapoursynth.__api_version__`. R82 reports API R4.3. L-SMASH-Works
1310 and FFMS2 5.0 use API 4 headers. The Linux and Windows runtimes use the
CPython 3.12 ABI3 wheels with their respective interpreters and continue to
use CPU frames for Frame Compare operations.

### VSView 0.16 and BestSource 23

The locked VSView 0.16 graph uses VSJetEngine 2.2.0. The portable verifier checks the resolved
viewer graph, the `vsview.cli` entry point, and the `vspackrgb.rust` extension.
BestSource serves the VSView workspace. Frame Compare opens comparison sources
through L-SMASH-Works.

### L-SMASH-Works 1310

The selected release preserves the VapourSynth API 4 implementation and the video
source/index behavior established by 1296. It adds `LibavSMASHAudioSource` and
`LWLibavAudioSource` and fixes partial audio-gap rendering, post-resampling gap
coordinates, and lossy-audio pre-roll. Frame Compare does not consume the new audio
filters; its two required video functions must remain registered under `lsmas`:

- `LibavSMASHSource`
- `LWLibavSource`

Range validation follows VapourSynth's current H.273 `_Range` property and normalizes
the deprecated, inverse-numbered `_ColorRange` property through the application-owned
frame-property helper before comparing loader results.

A changed frame count, duration, or frame property is not automatically treated as a
Frame Compare regression; it must be classified against the upstream correction and
the media specification.

### FFMS2 5.0

Docker requires the `ffms2` namespace, `Source`, and `Version`. In the pinned FFMS2
source, the C++ callback is named `GetVersion` internally, but its registered
VapourSynth function is `Version`; the runtime version must report `5.0.0.0`.
Windows continues to use L-SMASH-Works only; FFMS2 is not added for artificial
cross-platform symmetry.

### Experimental native still reuse

`FRAME_COMPARE_EXPERIMENTAL_NATIVE_STILLS=1` enables a default-off development
runtime policy for one reviewed patched UCRT build. Unset the variable to retain
the normal fresh-per-frame behavior; other nonempty values raise a typed tonemap
error. This is not a persisted color setting or a supported-runtime upgrade.
Selection checks the actual canonical loaded plugin's identifier, signature,
path and code-owned reviewed SHA256. Only fixed integer RGB48 HDR10/PQ-to-SDR
input without an enhancement layer is admitted. Retained base-layer Dolby Vision
RPU remains supported; HLG, explicit native DOVI and other unsupported classes
keep their existing route. Sequence behavior and tone settings stay unchanged.

The ordinary runtime safety child must resolve the same experimental plugin;
changing only the main process's Python import path is insufficient. Existing
runtime safety overrides keep their precedence but do not establish this proof.
Use an owned disposable runtime; do not overwrite installed native files or
alter registry/user VapourSynth configuration for acceptance.

The reviewed build record in `vs.tonemap_runtime` retains source/dependency
revisions and native source hashes. It is experimental provenance, not an
upstream wheel identity or accepted deployment fingerprint. Distribution still
requires an honestly identified downstream/upstream wheel, matching sources and
licenses, full runtime identity and artifact/physical-Windows acceptance. A native
replacement is delivered in a complete portable ZIP.

### vs-placebo 2.0.5

The runtime requires the `placebo` namespace and `Tonemap`. Validation covers actual
filter invocation, software Vulkan in Docker, target nits, peak detection, range and
bit-depth preservation, and the existing Dolby Vision fallback path. Metric equality
alone is not evidence of perceptual equivalence; final Windows validation includes
objective output capture and manual visual review.

## Cache and index compatibility

`frame_compare.vs.runtime_contract` is the sole identity owner. It emits separate
fingerprints for:

| Scope | Included runtime surface | Intentionally excluded |
| --- | --- | --- |
| `analysis` | VapourSynth and the profile-specific L-SMASH-Works decoder lineage, including OBUParse on Docker | vs-placebo and standalone FFmpeg |
| `probe` | VapourSynth and the profile-specific L-SMASH-Works decoder lineage, including OBUParse on Docker, plus profile-specific standalone FFmpeg/ffprobe | vs-placebo |
| `alignment` | VapourSynth and the profile-specific L-SMASH-Works decoder lineage, plus profile-specific standalone FFmpeg/ffprobe | vs-placebo and tone mapping |
| `index` | L-SMASH-Works, L-SMASH, profile-specific decoder FFmpeg, Docker OBUParse, and index policy | standalone FFmpeg and tone mapping |
| `full` | Complete supported deployment profile | None |

This avoids both unsafe reuse and unnecessary invalidation. A tone-mapping-only update
does not discard metric arrays; a standalone FFmpeg update invalidates alignment reuse
without discarding L-SMASH-Works indexes.

The R82 refresh changes the VapourSynth decoder identity for every profile, so
`analysis`, `probe`, `alignment`, `index`, and `full` fingerprints change everywhere.
The Windows portable `alignment` fingerprint also changes because the retained BtbN
FFmpeg artifact moved to the November 30, 2026 build. Existing entries and indexes under the
previous fingerprints miss and rebuild under the normal cache policy; there is no migration.

The shared alignment reuse cache uses schema "3". It stores eligible computed
offsets with origin `computed` and eligible offsets confirmed in VSView with origin
`interactive_confirmed`. Older formats miss and offsets are recomputed.

Frame Compare keys its managed L-SMASH-Works cache under
`<resolved paths.generated_dir>/cache/source-indexes/` by resolved source path and
profile-scoped decoder token. The current managed/portable Windows token is
`lsw1310-47d07506e489`, the unmanaged Windows token is `lsw1310-7a882880f599`, and the
Debian/Docker token is `lsw1310-d48df578bc43`. An unmanaged token does not attest to
the installed decoder ABI. Legacy media-adjacent indexes remain inert. See
[managed index behavior](current-architecture.md#shared-caches-and-decoder-indexes).

## Portable update boundary

Install a fresh extraction of the complete Windows portable ZIP when the native
runtime changes. Follow the [Windows reinstall steps](getting-started/windows-portable.md#update-behavior)
to carry bundle-local data forward or leave it in the active bundle. The manifest
and bundle inventory identify the runtime pins and fingerprints for each bundle.

## Licensing and corresponding source

The Windows manifest's `ffmpeg_policy` and the `doctor` license profile
describe the standalone BtbN tools, which must remain LGPL-only. Nonfree
FFmpeg builds are prohibited. Windows plugins may embed GPL-enabled FFmpeg
subject to [maintainer review](ENGINEERING_RUNBOOK.md#native-binary-publication-prerequisite).

BestSource R23 embeds FFmpeg revision `28fda48`
with `--enable-gpl --enable-version3`. The L-SMASH-Works 1310 Windows
[wheel recipe](https://github.com/HomeOfAviSynthPlusEvolution/L-SMASH-Works/blob/7e65185d3f08ba4ad191e9a5cbba3e2c6fd3bb67/.github/workflows/publish-pypi.yml)
also enables GPL. The recipe informs the license assessment even when
the original build log is unavailable.
Docker uses Debian's GPL-enabled FFmpeg for integration fixtures
that use `libx264` and `libx265`.

| Component | License profile |
| --- | --- |
| VapourSynth | LGPL-2.1-or-later |
| L-SMASH-Works | ISC source, with GPL-2.0-or-later FFmpeg in the Windows wheel recipe |
| BestSource | MIT source, with GPL-3.0-or-later FFmpeg in the Windows DLL |
| L-SMASH | ISC |
| OBUParse | ISC |
| FFMS2 | MIT |
| vs-placebo | LGPL-2.1-only |
| libplacebo | LGPL-2.1-or-later |
| libdovi | MIT |
| VSView | EUPL-1.2 plus the bundled MIT/Apache-2.0/ISC/OFL-1.1 components declared by its distribution metadata |
| PySide6 family | LGPL-3.0-only or GPL-2.0-only or GPL-3.0-only, as advertised by the distribution metadata |
| Qt libraries | Terms vary by module. The open-source licenses for [Charts](https://doc.qt.io/qt-6/qtcharts-index.html) and [Graphs](https://doc.qt.io/qt-6/qtgraphs-index.html) require GPLv3. |
| Windows BtbN FFmpeg | LGPL-only |
| Docker Debian FFmpeg | GPL-2.0-or-later |

The Windows manifest identifies the vendored notices and records source
archives for the listed dependencies. Build scripts
verify every artifact's exact byte size and SHA-256 and stop on mismatch. The bundle
inventory records installed distributions, native artifacts, source URLs, license
paths, and hashes. The Docker image also retains Debian FFmpeg's package copyright
file and records its GPL-2.0-or-later profile in runtime provenance.

VSView uses Qt Multimedia from the PySide6 Addons distribution to play PCM audio.
The Windows portable build verifies that Qt loads the bundled native Windows
backend and can query audio outputs. The current bundle excludes Qt's FFmpeg
plugin and DLLs, plus the Qt WebEngine and Chromium runtime files. The standalone
BtbN FFmpeg executable is unchanged. These exclusions are checked in the assembled
tree and in the exact ZIP before upload. See the
[packed ZIP proof in the engineering runbook](ENGINEERING_RUNBOOK.md#windows-portable-release-path-verification).

Qt PDF retains PDFium and its dependencies even when the browser runtime is
excluded. The portable `licenses/` directory includes their [third-party
notices](https://doc.qt.io/qtpdf/qtpdf-licensing.html) in `*--QtPdf-NOTICES.txt`.
The maintainer checks the deployed Qt subset against its third-party notices,
license texts, SBOM, provenance records and corresponding-source access.
The [final-artifact security evidence](ENGINEERING_RUNBOOK.md#final-artifact-security-evidence)
gate specifies native advisory coverage and the retained evidence.

This classification follows [FFmpeg's GPL configuration rule](https://ffmpeg.org/doxygen/7.1/md_LICENSE.html)
and the exact [Debian Trixie package copyright record](https://sources.debian.org/copyright/license/ffmpeg/7%3A7.1.6-0%2Bdeb13u1/).

## Validation boundary

GitHub-hosted Linux, Docker on AMD64 and ARM64, and Windows validation cover packaging,
plugin loading, generated fixtures, runtime identities, portable ZIP installation, and
deterministic layout. For generated HDR fixtures, `ffprobe` is the encoded
stream-signal authority;
the Docker gate separately proves that both source plugins retain at least 10-bit
decoded precision because L-SMASH-Works does not expose every stream color tag as a
frame property. Visual alignment review on Linux uses the
[native installation](getting-started/native.md#install-with-uv) with `--extra vsview`.

Offscreen proof does not replace final validation on the supported physical Windows system.
macOS offscreen or synthetic-panel proof exercises the Python/Qt/plugin contract only;
when the host does not provide `core.lsmas`, it is not native L-SMASH media proof and
must not be reported as such.
Before merge, that pass must still cover the RTX/Vulkan path, HDR10 and Dolby Vision
real media, perceptual comparisons, timing/VFR/interlacing/repeated-field cases, alpha
where available, audio synchronization, old/new index behavior, and an actual
old-bundle-to-full-reinstall transition.
