"""Real-browser smoke coverage for generated offline reports."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
from collections import deque
from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from typing import Any, cast

import pytest
from tests.tonemap_test_support import libplacebo_tonemap

from frame_compare.config.schema import OverlayMode, ReportConfig
from frame_compare.config.schema_enums import ViewerMode
from frame_compare.render.overlay_text import format_file_size
from frame_compare.services.report.entry import generate_report
from frame_compare.services.report.payload import (
    ClipInfo,
    FrameDetail,
    ReportClipDisplayInfo,
    ReportData,
    ReportImageInfo,
    ReportRenderingInfo,
)
from frame_compare.services.types import TmdbMetadata
from frame_compare.utils.media_facts import (
    ActivePictureFacts,
    PresentationState,
    RenderedFrameFacts,
    RenderedGeometryFacts,
    SourceSignalFacts,
)
from frame_compare.vs.types import TonemapSettings

# Keep the browser acceptance module on one xdist worker for bounded host load.
pytestmark = pytest.mark.xdist_group("browser")

_ONE_PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
_BROWSER_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
_MAC_CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
_REFERENCE_LABEL = "Movie.Title.2026.2160p.WEB-DL.Service-GROUP.with-an-extremely-long-source-name-that-must-stay-on-the-left"
_COMPARISON_LABEL = "Movie.Title.2026.1080p.WEB-DL.Service-ENCODE.with-an-equally-long-source-name-that-must-stay-on-the-right"
_REFERENCE_PRIMARY = "Movie Title (2026) | 2160p | PMTP WEB-DL | DV HDR10+ | REPACK | Bittern"
_REFERENCE_RELEASE = "2160p | PMTP WEB-DL | DV HDR10+ | REPACK | Bittern"
_COMPARISON_PRIMARY = "Encode A"
_COMPARISON_RELEASE = "1080p | ATV WEB-DL | HDR10 | ENCODE"
_FIXTURE_SIZE_BYTES = 17 * 1024**3
_FIXTURE_SIZE_LABEL = format_file_size(_FIXTURE_SIZE_BYTES)


class _InitializedViewerParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.document_attributes: dict[str, str | None] | None = None
        self.stage_attributes: dict[str, str | None] | None = None
        self.mode_attributes: dict[str, dict[str, str | None]] = {}

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        attributes = dict(attrs)
        if tag == "html":
            self.document_attributes = attributes
        classes = (attributes.get("class") or "").split()
        if tag == "div" and "rv-viewer-stage" in classes:
            self.stage_attributes = attributes
        mode = attributes.get("data-mode")
        if tag == "button" and mode is not None:
            self.mode_attributes[mode] = attributes


def _browser_executable() -> str | None:
    configured = os.environ.get("REPORT_BROWSER")
    if configured:
        return configured
    for name in _BROWSER_NAMES:
        executable = shutil.which(name)
        if executable is not None:
            return executable
    if _MAC_CHROME.is_file():
        return str(_MAC_CHROME)
    return None


def _run_browser_dump(
    browser: str,
    report_path: Path,
    *,
    width: int,
    height: int,
    scale: float = 1.0,
) -> subprocess.CompletedProcess[str]:
    command = [
        browser,
        "--headless=new",
        # Let our subprocess timeout bound teardown, not Chrome's shorter macOS watchdog.
        "--test-type",
        "--disable-background-networking",
        "--disable-default-apps",
        "--disable-gpu",
        "--no-first-run",
        "--virtual-time-budget=10000",
        f"--window-size={width},{height}",
        f"--force-device-scale-factor={scale}",
        "--dump-dom",
        report_path.as_uri(),
    ]
    with TemporaryDirectory(prefix="chrome-dump-", dir=report_path.parent) as profile:
        command.insert(1, f"--user-data-dir={profile}")
        return _run_browser_dump_command(command)


def _run_browser_dump_command(command: list[str]) -> subprocess.CompletedProcess[str]:
    for attempt in range(2):
        try:
            return subprocess.run(
                command,
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
        except subprocess.CalledProcessError as error:
            stderr = error.stderr
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", errors="replace")
            error.add_note(f"Chrome stderr (first 8000 characters):\n{(stderr or '')[:8000]}")
            raise
        except subprocess.TimeoutExpired:
            if attempt == 1:
                raise
    raise AssertionError("unreachable")


def test_browser_dump_retries_one_transient_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_path = tmp_path / "report.html"
    report_path.write_text("<html></html>", encoding="utf-8")
    completed = subprocess.CompletedProcess(["chrome"], 0, stdout="<html></html>", stderr="")
    outcomes: list[subprocess.CompletedProcess[str] | subprocess.TimeoutExpired] = [
        subprocess.TimeoutExpired(["chrome"], 30),
        completed,
    ]

    def run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        outcome = outcomes.pop(0)
        if isinstance(outcome, subprocess.TimeoutExpired):
            raise outcome
        return outcome

    monkeypatch.setattr(subprocess, "run", run)

    assert _run_browser_dump("chrome", report_path, width=375, height=240) is completed
    assert outcomes == []


def test_browser_dump_stops_after_second_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def time_out(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        raise subprocess.TimeoutExpired(["chrome"], 30)

    monkeypatch.setattr(subprocess, "run", time_out)

    with pytest.raises(subprocess.TimeoutExpired):
        _run_browser_dump("chrome", tmp_path / "report.html", width=375, height=240)
    assert calls == 2


def test_browser_dump_does_not_retry_non_timeout_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    error = subprocess.CalledProcessError(
        2, ["chrome"], stderr="profile startup failed\n" + "x" * 9000
    )

    def fail(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        raise error

    monkeypatch.setattr(subprocess, "run", fail)

    with pytest.raises(subprocess.CalledProcessError) as raised:
        _run_browser_dump("chrome", tmp_path / "report.html", width=375, height=240)
    assert calls == 1
    assert raised.value is error
    assert raised.value.returncode == 2
    assert "profile startup failed" in error.__notes__[0]
    assert len(error.__notes__[0]) < 8100


def _generated_report(
    tmp_path: Path,
    *,
    tonemapped: bool = False,
    encoded_image_paths: bool = False,
    frames: tuple[int, ...] = (10,),
    frame_details: tuple[FrameDetail, ...] = (),
    comparison_micro: str = "ATV HDR10",
    comparison_control: str = _COMPARISON_RELEASE,
    comparison_explicit_label: str | None = None,
    third_source: bool = False,
    additional_sources: int = 0,
    metadata: TmdbMetadata | None = None,
    slowpics_url: str | None = None,
) -> Path:
    clips: list[ClipInfo] = []
    geometry_by_name = {
        "reference": RenderedGeometryFacts(
            source_size=(1920, 1080),
            active_picture=ActivePictureFacts(0, 0, 1920, 1080, "full_frame", True),
            cropped_size=(1920, 1080),
            scaled_size=(1920, 1080),
            final_canvas_size=(1920, 1080),
            is_noop=True,
        ),
        "encode": RenderedGeometryFacts(
            source_size=(1920, 1080),
            active_picture=ActivePictureFacts(0, 276, 1920, 804, "explicit", False),
            cropped_size=(1920, 804),
            scaled_size=(1920, 804),
            final_canvas_size=(1920, 804),
            is_noop=False,
        ),
    }
    for name, label in (
        ("reference", _REFERENCE_LABEL),
        ("encode", _COMPARISON_LABEL),
    ):
        geometry = geometry_by_name[name]
        screenshots = [
            (
                tmp_path / "screenshots # %20 Ü" / f"{name} {frame} # %20 Ü.png"
                if encoded_image_paths
                else tmp_path / "screenshots" / name / "10.png"
            )
            for frame in frames
        ]
        for screenshot in screenshots:
            screenshot.parent.mkdir(parents=True, exist_ok=True)
            screenshot.write_bytes(_ONE_PIXEL_PNG)
        clips.append(
            ClipInfo(
                name=name,
                label=label,
                path=tmp_path / f"{name}.mkv",
                frame_count=20,
                resolution=(1920, 1080),
                fps=24.0,
                size_bytes=_FIXTURE_SIZE_BYTES,
                signal=SourceSignalFacts(
                    is_hdr=tonemapped,
                    primaries=9 if tonemapped else 1,
                    transfer=16 if tonemapped else 1,
                    matrix=10,
                    color_range="limited",
                ),
                presentation_state=(
                    PresentationState.HDR_TONEMAPPED if tonemapped else PresentationState.SDR
                ),
                tonemap=libplacebo_tonemap(TonemapSettings()) if tonemapped else None,
                active_picture=geometry.active_picture,
                images=[
                    ReportImageInfo(
                        screenshot,
                        frame if name == "reference" else frame + 2,
                        RenderedFrameFacts(frame if name == "reference" else frame + 2, "B"),
                    )
                    for frame, screenshot in zip(frames, screenshots, strict=True)
                ],
                display=ReportClipDisplayInfo(
                    primary=(_REFERENCE_PRIMARY if name == "reference" else _COMPARISON_PRIMARY),
                    release=(_REFERENCE_RELEASE if name == "reference" else _COMPARISON_RELEASE),
                    control=(_REFERENCE_RELEASE if name == "reference" else comparison_control),
                    micro="PMTP DV" if name == "reference" else comparison_micro,
                    filename=f"{label}.mkv",
                ),
            )
        )

    if comparison_explicit_label is not None:
        clip = clips[1]
        clips[1] = replace(
            clip,
            label=comparison_explicit_label,
            display=replace(
                clip.display,
                primary=comparison_explicit_label,
                control=comparison_explicit_label,
                micro=comparison_explicit_label,
            ),
        )
    if third_source:
        clip = clips[1]
        clips.append(
            replace(
                clip,
                name="third",
                label="Third source",
                path=tmp_path / "third.mkv",
                display=ReportClipDisplayInfo(
                    primary="Third source",
                    release="Third",
                    control="Third",
                    micro="Third",
                    filename="third.mkv",
                ),
            )
        )
        geometry_by_name["third"] = geometry_by_name["encode"]
    for index in range(additional_sources):
        name = f"additional-{index + 1}"
        label = f"Additional source {index + 1}"
        clips.append(
            replace(
                clips[1],
                name=name,
                label=label,
                path=tmp_path / f"{name}.mkv",
                display=ReportClipDisplayInfo(
                    primary=label,
                    release=label,
                    control=label,
                    micro=label,
                    filename=f"{name}.mkv",
                ),
            )
        )
        geometry_by_name[name] = geometry_by_name["encode"]
    return generate_report(
        ReportData(
            clips=[replace(clip) for clip in clips],
            frames=list(frames),
            frame_details=list(frame_details),
            metadata=metadata,
            slowpics_url=slowpics_url,
            rendering=ReportRenderingInfo(
                overlay_mode=OverlayMode.DIAGNOSTIC,
                include_frame_number=True,
                geometry_by_label={
                    clip.label or clip.name: geometry_by_name[clip.name] for clip in clips
                },
            ),
        ),
        ReportConfig(
            default_mode=ViewerMode.DIFF,
            embed_images=False,
            auto_open=False,
        ),
        output_path=tmp_path / "report.html",
    )


@pytest.mark.integration
def test_generated_report_loads_percent_encoded_screenshot_paths(tmp_path: Path) -> None:
    from PIL import Image

    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable; CI preflight makes this a required proof")

    report_path = _generated_report(tmp_path, encoded_image_paths=True, frames=(10, 11))
    expected_frames: list[list[dict[str, str | int]]] = []
    for index, frame in enumerate((10, 11)):
        expected = []
        for side, source in enumerate(("reference", "encode")):
            image_path = tmp_path / "screenshots # %20 Ü" / f"{source} {frame} # %20 Ü.png"
            width = 2 * index + side + 1
            Image.new("RGB", (width, 1)).save(image_path)
            expected.append({"url": image_path.as_uri(), "width": width})
        expected_frames.append(expected)

    script = _viewer_input_script(
        r"""
        const expectedFrames = EXPECTED_FRAMES;
        for (const [index, expected] of expectedFrames.entries()) {
            if (index) {
                await evaluate(`(() => {
                    const select = document.getElementById('frame-select');
                    select.value = '${index}';
                    select.dispatchEvent(new Event('change'));
                })()`);
            }
            await waitFor(`(() => {
                const expected = ${JSON.stringify(expected)};
                return [ReportViewer.dom.leftImg, ReportViewer.dom.rightImg]
                    .every((image, i) => image.complete && !image.hidden
                        && image.currentSrc === expected[i].url
                        && image.naturalWidth === expected[i].width);
            })()`, `stage images did not decode their encoded URLs for frame index ${index}`);
        }
""".replace("EXPECTED_FRAMES", json.dumps(expected_frames))
    )
    completed = _run_browser_input(browser, report_path, tmp_path / "chrome-encoded", script)
    assert completed.returncode == 0, completed.stdout + completed.stderr


def _append_screenshot_load_probe(report_path: Path) -> None:
    """Add a test-only DOM marker that proves a sibling file actually loaded."""
    html = report_path.read_text(encoding="utf-8")
    probe = """
<img id="sibling-screenshot-probe" src="screenshots/reference/10.png" alt="" hidden>
<script>
document.addEventListener('DOMContentLoaded', () => {
    const probeHud = () => {
        const frameHud = document.querySelector('.rv-stage-overlay-info');
        const label = document.getElementById('label-left');
        const rightLabel = document.getElementById('label-right');
        const stage = document.querySelector('.rv-viewer-stage');
        const stageLabels = document.querySelector('.rv-stage-labels');
        const palette = document.querySelector('.rv-viewport-palette');
        document.documentElement.dataset.selectAffordances = String(
            Array.from(document.querySelectorAll('select')).every(select => {
                const style = window.getComputedStyle(select);
                return style.backgroundImage !== 'none'
                    && parseFloat(style.paddingRight) >= 24;
            })
        );
        const rectanglesIntersect = (first, second) => !(
            first.right <= second.left
            || second.right <= first.left
            || first.bottom <= second.top
            || second.bottom <= first.top
        );
        const ariaLabelHasSizeOnce = element => {
            const accessibleName = element?.getAttribute('aria-label');
            return typeof accessibleName === 'string'
                && accessibleName.split(__FIXTURE_SIZE_LABEL__).length - 1 === 1;
        };
        const ariaLabelOmitsSize = element => {
            const accessibleName = element?.getAttribute('aria-label');
            return typeof accessibleName === 'string'
                && !accessibleName.includes(__FIXTURE_SIZE_LABEL__);
        };
        ReportViewer.setMode('slider');
        ReportViewer.setMode('diff');
        document.documentElement.dataset.diffSourceHudVisible = String(
            window.getComputedStyle(label).display !== 'none'
            && window.getComputedStyle(rightLabel).display !== 'none'
            && label.textContent.startsWith(__REFERENCE_HUD_LABEL__)
            && rightLabel.textContent.startsWith(__COMPARISON_HUD_LABEL__)
        );
        document.documentElement.dataset.diffHudsSeparate = String(
            !rectanglesIntersect(label.getBoundingClientRect(), frameHud.getBoundingClientRect())
        );
        const expectedStageHudPrefixes = {
            overlay: [__REFERENCE_HUD_LABEL__],
            slider: [
                __REFERENCE_HUD_LABEL__,
                __COMPARISON_HUD_LABEL__,
            ],
            diff: [
                __REFERENCE_HUD_LABEL__,
                __COMPARISON_HUD_LABEL__,
            ],
            blink: [
                __REFERENCE_HUD_LABEL__,
                __COMPARISON_HUD_LABEL__,
            ],
        };
        const stageHudAccessible = Object.entries(expectedStageHudPrefixes).every(
            ([mode, expectedPrefixes]) => {
                ReportViewer.setMode(mode);
                const visibleLabels = [label, rightLabel].filter(
                    item => item.textContent.length > 0
                );
                return stageLabels.getAttribute('aria-hidden') === null
                    && visibleLabels.length === expectedPrefixes.length
                    && visibleLabels.every((item, index) => (
                        item.textContent.startsWith(expectedPrefixes[index])
                        && item.textContent.split(__FIXTURE_SIZE_LABEL__).length - 1 === 1
                    ));
            }
        );
        ReportViewer.setMode('diff');
        const sourceHudStyle = window.getComputedStyle(label);
        document.documentElement.dataset.hudStylesAligned = String(
            label.getBoundingClientRect().bottom === rightLabel.getBoundingClientRect().bottom
            && sourceHudStyle.borderRadius === window.getComputedStyle(rightLabel).borderRadius
        );
        label.style.transition = 'none';
        rightLabel.style.transition = 'none';
        frameHud.style.transition = 'none';
        ReportViewer.setOverlaysHidden(true, { save: false });
        document.documentElement.dataset.hudToggleHidesBoth = String(
            ReportViewer.dom.stage.classList.contains('rv-overlays-hidden')
            && frameHud !== null
            && window.getComputedStyle(label).visibility === 'hidden'
            && window.getComputedStyle(rightLabel).visibility === 'hidden'
        );
        ReportViewer.setOverlaysHidden(false, { save: false });

        ReportViewer.setMode('slider');
        const sliderLabelsSeparate = [0, 50, 100].every(revealPercent => {
            ReportViewer.state.revealPercent = revealPercent;
            ReportViewer.viewport.updateSlider();
            ReportViewer.dom.canvas.style.setProperty('--zoom-level', '2');
            ReportViewer.dom.canvas.style.setProperty('--pan-x', '120px');
            ReportViewer.dom.canvas.style.setProperty('--pan-y', '80px');
            const leftSliderLabel = document.getElementById('label-left').getBoundingClientRect();
            const rightSliderLabel = document.getElementById('label-right').getBoundingClientRect();
            return !rectanglesIntersect(leftSliderLabel, rightSliderLabel);
        });
        document.documentElement.dataset.sliderLabelsSeparate = String(sliderLabelsSeparate);
        const stageRect = stage.getBoundingClientRect();
        const paletteRect = palette.getBoundingClientRect();
        const leftSliderLabel = document.getElementById('label-left').getBoundingClientRect();
        const rightSliderLabel = document.getElementById('label-right').getBoundingClientRect();
        const paletteInset = window.innerWidth <= 768 ? 8 : (window.innerWidth <= 992 ? 12 : 16);
        const labelInset = window.innerWidth <= 768 ? 8 : 12;
        const approximately = (first, second) => Math.abs(first - second) <= 1;
        const originalFilmstripSize = ReportViewer.state.filmstripSize;
        document.documentElement.dataset.filmstripImageSpace = String(
            [['compact', 120], ['normal', 150], ['large', 210]].every(([size, width]) => {
                ReportViewer.setFilmstripSize(size, { save: false });
                const item = document.querySelector('.rv-filmstrip-item');
                const thumb = item.querySelector('.rv-filmstrip-thumb');
                const caption = item.querySelector('.rv-filmstrip-caption');
                const cardRect = item.getBoundingClientRect();
                const thumbRect = thumb.getBoundingClientRect();
                const captionRect = caption.getBoundingClientRect();
                return approximately(cardRect.width, width)
                    && approximately(cardRect.height, cardRect.width * 10 / 16)
                    && approximately(thumbRect.width, item.clientWidth)
                    && approximately(thumbRect.height, item.clientHeight)
                    && approximately(captionRect.width, thumbRect.width)
                    && approximately(captionRect.bottom, thumbRect.bottom)
                    && captionRect.top >= thumbRect.top
                    && window.getComputedStyle(caption).position === 'absolute';
            })
        );
        ReportViewer.setFilmstripSize(originalFilmstripSize, { save: false });
        const toolbar = document.querySelector('.rv-controls');
        const title = toolbar.querySelector('.rv-title');
        const frameControls = toolbar.querySelector('.rv-frame-controls');
        const modeControls = toolbar.querySelector('.rv-mode-controls');
        const contextZone = toolbar.querySelector('.rv-context-zone');
        const actions = toolbar.querySelector('.rv-bar-actions');
        const layouts = ['slider', 'overlay', 'diff', 'blink', 'grid'].map(mode => {
            ReportViewer.setMode(mode);
            const rect = node => node.getBoundingClientRect().toJSON();
            return {mode, bar: rect(toolbar), title: rect(title), frame: rect(frameControls),
                modes: rect(modeControls), context: rect(contextZone), actions: rect(actions)};
        });
        document.documentElement.dataset.toolbarGeometry = JSON.stringify(layouts);
        document.documentElement.dataset.toolbarLayout = String(layouts.every(layout => {
            const {bar, title, frame, modes, context, actions} = layout;
            const boxes = [title, frame, modes, context, actions];
            if (!boxes.every((box, index) => box.left >= bar.left && box.right <= bar.right
                && boxes.slice(index + 1).every(other => !rectanglesIntersect(box, other)))) return false;
            if (innerWidth >= 1280) {
                return title.right <= frame.left && frame.right <= modes.left
                    && modes.right <= context.left && context.right <= actions.left
                    && Math.max(...boxes.map(box => box.top)) < Math.min(...boxes.map(box => box.bottom));
            }
            if (innerWidth > 768) {
                return title.right <= frame.left && frame.bottom <= modes.top
                    && modes.right <= context.left && context.right <= actions.left;
            }
            return title.bottom <= frame.top && frame.bottom <= modes.top
                && modes.bottom <= context.top && context.bottom <= actions.top;
        }));
        const times = [...document.querySelectorAll('time[datetime]')];
        const generated = times[0];
        document.documentElement.dataset.reportTimeLocalized = String(
            times.length === 1 && Boolean(generated.closest('#info-modal'))
            && generated.title === generated.dateTime
            && generated.textContent === new Intl.DateTimeFormat(undefined, {
                dateStyle: 'medium', timeStyle: 'short',
            }).format(new Date(generated.dateTime))
        );
        ReportViewer.setMode('slider');
        document.documentElement.dataset.paletteBottomAnchored = String(
            stageRect.height > 0
            && paletteRect.top >= stageRect.top
            && approximately(paletteRect.bottom, stageRect.bottom - paletteInset)
        );
        document.documentElement.dataset.bottomHudsSeparate = String(
            window.getComputedStyle(frameHud).display === 'none'
            || !rectanglesIntersect(paletteRect, frameHud.getBoundingClientRect())
        );
        document.documentElement.dataset.sliderLabelsSideAnchored = String(
            approximately(leftSliderLabel.left, stageRect.left + labelInset)
            && approximately(rightSliderLabel.right, stageRect.right - labelInset)
        );
        document.documentElement.dataset.sliderLabelsContained = String(
            leftSliderLabel.left >= stageRect.left
            && leftSliderLabel.right <= stageRect.left + (stageRect.width / 2)
            && rightSliderLabel.left >= stageRect.left + (stageRect.width / 2)
            && rightSliderLabel.right <= stageRect.right
        );

        stage.style.transition = 'none';
        ReportViewer.inspector.setOpen(true, { focus: false, save: false });
        ReportViewer.inspector.setTab('clips', { save: false });
        ReportViewer.updateInspectorData();
        const inspectorStageRect = stage.getBoundingClientRect();
        const inspectorPaletteRect = palette.getBoundingClientRect();
        const inspector = document.getElementById('rv-inspector');
        const activeInspectorPanel = document.querySelector('.rv-inspector-panel:not([hidden])');
        const expectedInspectorWidth = window.innerWidth <= 992
            ? Math.min(448, window.innerWidth * 0.92)
            : Math.min(Math.max(448, window.innerWidth * 0.30), 672, window.innerWidth - 32);
        const inspectorCards = Array.from(document.querySelectorAll('.rv-inspector-clip'));
        const inspectorText = inspector?.textContent || '';
        const inspectorPanelsSafe = Array.from(
            document.querySelectorAll('.rv-inspector-panel')
        ).every(panel => {
            const wasHidden = panel.hidden;
            panel.hidden = false;
            const safe = panel.scrollWidth <= panel.clientWidth;
            panel.hidden = wasHidden;
            return safe;
        });
        ReportViewer.inspector.setTab('clips', { save: false });
        ReportViewer.updateInspectorData();
        document.documentElement.dataset.inspectorWidthPolicy = String(
            approximately(inspector.getBoundingClientRect().width, expectedInspectorWidth)
            && (window.innerWidth <= 992
                ? approximately(inspectorStageRect.right, stageRect.right)
                : approximately(
                    stageRect.right - inspectorStageRect.right,
                    inspector.getBoundingClientRect().width
                ))
        );
        document.documentElement.dataset.inspectorOverflowSafe = String(
            inspector.scrollWidth <= inspector.clientWidth
            && activeInspectorPanel.scrollWidth <= activeInspectorPanel.clientWidth
            && inspectorCards.every(card => card.scrollWidth <= card.clientWidth)
            && inspectorPanelsSafe
        );
        document.documentElement.dataset.inspectorIdentityComplete = String(
            inspectorText.includes('Reference')
            && inspectorText.includes('Comparison')
            && inspectorText.includes('shown left')
            && inspectorText.includes(__REFERENCE_FILENAME__)
            && inspectorText.includes(__REFERENCE_RELEASE__)
            && inspectorText.includes('1920×1080')
            && ['2160p', 'PMTP', 'WEB-DL', 'DV HDR10+', 'REPACK', 'Bittern']
                .every(fact => inspectorText.includes(fact))
            && inspectorCards.every(card => {
                const primary = card.querySelector('.rv-inspector-clip-primary');
                const style = window.getComputedStyle(primary);
                return style.whiteSpace !== 'nowrap' && style.textOverflow !== 'ellipsis';
            })
        );
        document.documentElement.dataset.inspectorHudAnchored = String(
            inspectorStageRect.height > 0
            && inspectorPaletteRect.top >= inspectorStageRect.top
            && approximately(inspectorPaletteRect.bottom, inspectorStageRect.bottom - paletteInset)
            && approximately(inspectorPaletteRect.right, inspectorStageRect.right - paletteInset)
        );
        ReportViewer.inspector.setOpen(false, { focus: false, save: false });
        const infoButton = document.getElementById('btn-info');
        infoButton?.focus();
        infoButton?.click();
        const infoModal = document.getElementById('info-modal');
        const infoContent = infoModal?.querySelector('.rv-modal-content');
        const infoText = infoContent?.textContent || '';
        const infoClipHeadings = Array.from(
            infoContent?.querySelectorAll('.rv-clip-meta-heading span:first-child') || []
        );
        document.documentElement.dataset.infoModalOverflowSafe = String(
            infoModal.scrollWidth <= infoModal.clientWidth
            && infoContent.scrollWidth <= infoContent.clientWidth
            && document.documentElement.scrollWidth <= document.documentElement.clientWidth
        );
        const infoCards = Array.from(infoContent?.querySelectorAll('.rv-clip-meta-item') || []);
        document.documentElement.dataset.infoModalIdentityComplete = String(
            infoText.includes(__REFERENCE_FILENAME__)
            && infoText.includes(__COMPARISON_FILENAME__)
            && infoText.includes(__REFERENCE_RELEASE__)
            && infoText.includes(__COMPARISON_RELEASE__)
            && infoCards.length === 2
            && infoCards[0].textContent.includes(__REFERENCE_FILENAME__)
            && infoCards[0].textContent.includes(__REFERENCE_RELEASE__)
            && infoCards[1].textContent.includes(__COMPARISON_FILENAME__)
            && infoCards[1].textContent.includes(__COMPARISON_RELEASE__)
            && infoClipHeadings.every(heading => {
                const style = window.getComputedStyle(heading);
                return style.whiteSpace !== 'nowrap' && style.textOverflow !== 'ellipsis';
            })
        );
        document.documentElement.dataset.infoModalWidthPolicy = String(
            approximately(
                infoContent.getBoundingClientRect().width,
                Math.min(896, window.innerWidth - 32)
            )
        );
        ReportViewer.closeInfoModal();
        document.documentElement.dataset.infoModalFocusRestored = String(
            document.activeElement === infoButton
        );
        const inspectorButton = document.getElementById('btn-inspector');
        const infoBefore = {
            label: infoButton?.getAttribute('aria-label'),
            title: infoButton?.getAttribute('title'),
            pressed: infoButton?.getAttribute('aria-pressed'),
        };
        const infoAfter = {
            label: infoButton?.getAttribute('aria-label'),
            title: infoButton?.getAttribute('title'),
            pressed: infoButton?.getAttribute('aria-pressed'),
        };
        const inspectorInitiallyClosed = inspectorButton?.getAttribute('aria-expanded') === 'false';
        inspectorButton?.focus();
        inspectorButton?.click();
        const inspectorOpened = (
            inspector?.classList.contains('open')
            && inspector?.getAttribute('aria-hidden') === 'false'
            && inspectorButton?.getAttribute('aria-expanded') === 'true'
        );
        inspectorButton?.click();
        document.documentElement.dataset.infoInspectorSemanticsStable = String(
            infoBefore.label === 'Report information'
            && infoBefore.title === 'Report information'
            && infoBefore.pressed === null
            && JSON.stringify(infoBefore) === JSON.stringify(infoAfter)
        );
        document.documentElement.dataset.visibleInspectorBehavior = String(
            inspectorButton?.getAttribute('type') === 'button'
            && inspectorButton?.getAttribute('aria-controls') === 'rv-inspector'
            && inspectorButton?.getAttribute('aria-label') === 'Open Inspector'
            && inspectorButton?.getAttribute('title') === 'Inspector (I)'
            && inspectorInitiallyClosed
            && inspectorOpened
            && inspector?.getAttribute('aria-hidden') === 'true'
            && inspectorButton?.getAttribute('aria-expanded') === 'false'
            && document.activeElement === inspectorButton
            && document.getElementById('inspector-tab-export') === null
            && document.getElementById('inspector-panel-export') === null
            && document.querySelectorAll('[data-inspector-tab]').length === 4
        );

        const filmstripAnchored = [false, true].every(collapsed => {
            ReportViewer.setFilmstripCollapsed(collapsed, { save: false });
            const currentStageRect = stage.getBoundingClientRect();
            const currentPaletteRect = palette.getBoundingClientRect();
            return currentStageRect.height > 0
                && approximately(currentPaletteRect.bottom, currentStageRect.bottom - paletteInset);
        });
        ReportViewer.setFilmstripCollapsed(false, { save: false });
        document.documentElement.dataset.filmstripHudAnchored = String(filmstripAnchored);

        ReportViewer.setPaletteOrientation('vertical', { save: false });
        const firstPaletteGroup = palette.querySelector('.rv-palette-group');
        const zoomRange = document.getElementById('zoom-range');
        document.documentElement.dataset.narrowPaletteHorizontal = String(
            window.innerWidth > 768
            || (
                window.getComputedStyle(palette).flexDirection === 'row'
                && window.getComputedStyle(firstPaletteGroup).flexDirection === 'row'
                && window.getComputedStyle(zoomRange).writingMode === 'horizontal-tb'
                && window.getComputedStyle(document.getElementById('btn-palette-orientation')).display === 'none'
            )
        );
        ReportViewer.setPaletteOrientation('horizontal', { save: false });

        ReportViewer.setMode('grid');
        const gridStageRect = stage.getBoundingClientRect();
        const gridPaletteRect = palette.getBoundingClientRect();
        const gridLabels = Array.from(document.querySelectorAll('.rv-grid-label-text'));
        const gridCells = Array.from(document.querySelectorAll('.rv-grid-cell'));
        const expectedGridLabelCount = window.matchMedia('(max-width: 768px)').matches ? 1 : 2;
        document.documentElement.dataset.gridHudAnchored = String(
            window.getComputedStyle(document.querySelector('.rv-stage-labels')).display === 'none'
            && gridLabels.length === expectedGridLabelCount
            && gridLabels.every(gridLabel => gridLabel.textContent.trim().length > 0)
            && approximately(gridPaletteRect.bottom, gridStageRect.bottom - paletteInset)
        );
        const gridHudAccessible = gridCells.every(ariaLabelHasSizeOnce);
        gridLabels.forEach(gridLabel => {
            gridLabel.closest('.rv-grid-label').style.transition = 'none';
        });
        ReportViewer.setOverlaysHidden(true, { save: false });
        const gridHudHidden = gridLabels.every(gridLabel => (
            window.getComputedStyle(gridLabel.closest('.rv-grid-label')).visibility === 'hidden'
        )) && gridCells.every(ariaLabelOmitsSize);
        ReportViewer.setOverlaysHidden(false, { save: false });
        const gridHudRestored = gridCells.every(ariaLabelHasSizeOnce);
        document.documentElement.dataset.stageHudAccessible = String(stageHudAccessible);
        document.documentElement.dataset.gridHudAccessible = String(gridHudAccessible);
        document.documentElement.dataset.gridHudHidden = String(gridHudHidden);
        document.documentElement.dataset.gridHudRestored = String(gridHudRestored);
        document.documentElement.dataset.sourceHudAccessible = String(
            stageHudAccessible && gridHudAccessible && gridHudHidden && gridHudRestored
        );

        ReportViewer.setMode('overlay');
        const before = label.getBoundingClientRect();
        ReportViewer.dom.canvas.style.setProperty('--zoom-level', '2');
        ReportViewer.dom.canvas.style.setProperty('--pan-x', '120px');
        ReportViewer.dom.canvas.style.setProperty('--pan-y', '80px');
        const after = label.getBoundingClientRect();
        document.documentElement.dataset.sourceHudViewportStable = String(
            before.left === after.left && before.top === after.top
        );
        document.documentElement.dataset.sourceHudText = label.textContent;
        document.documentElement.dataset.sourceHudWraps = String(
            sourceHudStyle.whiteSpace === 'normal'
            && sourceHudStyle.textOverflow !== 'ellipsis'
        );
        ReportViewer.inspector.setOpen(true, { focus: false, save: false });
        const sourceRowsByMode = {};
        ['overlay', 'slider', 'diff', 'blink', 'grid'].forEach(mode => {
            ReportViewer.setMode(mode);
            ReportViewer.inspector.setTab('frame');
            ReportViewer.updateInspectorData();
            sourceRowsByMode[mode] = Array.from(
                document.querySelectorAll('[data-inspector-source-frames] tr')
            ).map(row => row.textContent.trim());
        });
        document.documentElement.dataset.frameSourceRows = JSON.stringify(sourceRowsByMode);
        ReportViewer.inspector.setTab('clips');
        ReportViewer.updateInspectorData();
        document.documentElement.dataset.clipsMetadata = String(
            document.querySelector('[data-inspector-clips]')?.textContent.includes('Size')
            && document.querySelector('[data-inspector-clips]')?.textContent.includes('Signal')
            && (document.querySelector('[data-inspector-clips-shared]')?.textContent ?? '').includes('All sources:')
            && !document.querySelector('[data-inspector-clips]')?.textContent.includes('Advanced tonemap')
        );
        let reviewTabUsable = false;
        try {
            // Exercise the synchronous fallback here. The two-tab test drives
            // real Web Locks with CDP, outside dump-dom's virtual clock.
            Object.defineProperty(navigator, 'locks', { value: undefined, configurable: true });
            ReportViewer.inspector.setTab('review', { save: false });
            const bookmark = document.querySelector('[data-review-bookmark]');
            const note = document.querySelector('[data-review-note]');
            bookmark.checked = true;
            bookmark.dispatchEvent(new Event('change', { bubbles: true }));
            note.value = 'Browser integration proof';
            note.dispatchEvent(new Event('input', { bubbles: true }));
            reviewTabUsable = Boolean(
                ReportViewer.reviewController
                && bookmark.checked
                && note.value === 'Browser integration proof'
                && ReportViewer.reviewController.model.get(0).note === note.value
                && document.querySelector('[data-review-status]')?.textContent
                    === '1 review record saved in this browser. Edit in one tab at a time.'
            );
        } catch (error) {
            document.documentElement.dataset.reviewTabError = String(error);
        } finally {
            delete navigator.locks;
        }
        document.documentElement.dataset.reviewTabUsable = String(reviewTabUsable);
        ReportViewer.inspector.setTab('clips', { save: false });
        document.documentElement.dataset.renderingDisclosure = String(
            document.querySelector('[data-rendering-tonemap-summary]')?.textContent === 'Not applied'
            && !document.querySelector('[data-rendering-details]')
        );
        document.documentElement.dataset.noHorizontalOverflow = String(
            document.documentElement.scrollWidth <= window.innerWidth
            && document.body.scrollWidth <= window.innerWidth
        );
        ReportViewer.inspector.setOpen(false, { focus: false, save: false });
        ReportViewer.setMode('diff');
    };
    probeHud();
    const mark = () => {
        const image = document.getElementById('sibling-screenshot-probe');
        const loaded = image && image.complete && image.naturalWidth > 0;
        if (loaded || !document.documentElement.dataset.siblingScreenshotLoaded) {
            document.documentElement.dataset.siblingScreenshotLoaded = loaded ? 'true' : 'false';
        }
    };
    document.getElementById('sibling-screenshot-probe').addEventListener('load', mark);
    const interval = window.setInterval(mark, 100);
    window.setTimeout(() => window.clearInterval(interval), 5000);
});
</script>
"""
    probe = probe.replace("__REFERENCE_FILENAME__", json.dumps(f"{_REFERENCE_LABEL}.mkv"))
    probe = probe.replace("__COMPARISON_FILENAME__", json.dumps(f"{_COMPARISON_LABEL}.mkv"))
    probe = probe.replace("__REFERENCE_PRIMARY__", json.dumps(_REFERENCE_PRIMARY))
    probe = probe.replace("__COMPARISON_PRIMARY__", json.dumps(_COMPARISON_PRIMARY))
    probe = probe.replace("__REFERENCE_RELEASE__", json.dumps(_REFERENCE_RELEASE))
    probe = probe.replace("__COMPARISON_RELEASE__", json.dumps(_COMPARISON_RELEASE))
    probe = probe.replace("__FIXTURE_SIZE_LABEL__", json.dumps(_FIXTURE_SIZE_LABEL))
    probe = probe.replace("__REFERENCE_HUD_LABEL__", json.dumps(_REFERENCE_RELEASE))
    probe = probe.replace("__COMPARISON_HUD_LABEL__", json.dumps(_COMPARISON_RELEASE))
    report_path.write_text(html.replace("</body>", f"{probe}</body>"), encoding="utf-8")


def _append_tonemap_disclosure_probe(report_path: Path) -> None:
    html = report_path.read_text(encoding="utf-8")
    probe = """
<script>
document.addEventListener('DOMContentLoaded', () => {
    const disclosure = document.querySelector('[data-rendering-details]');
    const summary = disclosure?.querySelector('summary');
    const settings = disclosure?.querySelector('dl');
    const advancedLabels = [
        'Dynamic peak detection', 'Contrast recovery', 'Gamma lift',
        'Destination minimum', 'Knee offset', 'Smoothing period', 'Percentile',
        'Scene thresholds', 'Gamut mapping',
        'Metadata mode', 'Dolby Vision metadata use',
    ];
    document.getElementById('btn-info')?.click();
    const infoContent = document.querySelector('#info-modal .rv-modal-content');
    const infoContentStyle = infoContent ? window.getComputedStyle(infoContent) : null;
    document.documentElement.dataset.infoModalScrollable = String(
        Boolean(
            infoContent
            && infoContentStyle?.overflowY === 'auto'
            && infoContentStyle?.overscrollBehaviorY === 'contain'
            && infoContent.scrollHeight > infoContent.clientHeight
        )
    );
    document.documentElement.dataset.tonemapSummary = String(
        document.querySelector('[data-rendering-tonemap-summary]')?.textContent
        === 'BT.2390 · 100 nits'
    );
    document.documentElement.dataset.tonemapDisclosureInitial = String(
        Boolean(
            ReportViewer.isInfoModalOpen()
            && disclosure
            && summary
            && !disclosure.open
            && settings
        )
    );
    document.documentElement.dataset.tonemapAdvancedRows = String(
        Boolean(settings)
        && advancedLabels.every(label => settings.textContent.includes(label))
        && settings.textContent.includes('On')
        && settings.textContent.includes('Off')
        && settings.textContent.includes('Auto')
    );
    let enterReceived = false;
    summary?.addEventListener('keydown', event => {
        if (event.key === 'Enter') enterReceived = true;
    });
    const pressEnter = () => {
        summary?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
        // Chrome does not run default actions for synthetic keyboard events in dump-dom.
        if (summary) summary.click();
        summary?.focus();
    };
    summary?.focus();
    pressEnter();
    document.documentElement.dataset.tonemapOpenState = String(Boolean(disclosure?.open));
    document.documentElement.dataset.tonemapFocusState = String(document.activeElement === summary);
    document.documentElement.dataset.tonemapDisclosureOpened = String(
        Boolean(enterReceived && disclosure?.open && document.activeElement === summary)
    );
    pressEnter();
    document.documentElement.dataset.tonemapDisclosureClosed = String(
        Boolean(disclosure && !disclosure.open && document.activeElement === summary)
    );
});
</script>
"""
    report_path.write_text(html.replace("</body>", f"{probe}</body>"), encoding="utf-8")


@pytest.mark.integration
def test_applied_tonemap_disclosure_is_focusable_toggleable_and_scrollable(
    tmp_path: Path,
) -> None:
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable; CI preflight makes this a required proof")
    report_path = _generated_report(tmp_path, tonemapped=True)
    _append_tonemap_disclosure_probe(report_path)
    completed = _run_browser_dump(browser, report_path, width=375, height=240)
    parser = _InitializedViewerParser()
    parser.feed(completed.stdout)
    assert parser.document_attributes is not None
    for attribute in (
        "data-tonemap-summary",
        "data-tonemap-disclosure-initial",
        "data-tonemap-advanced-rows",
        "data-tonemap-open-state",
        "data-tonemap-focus-state",
        "data-tonemap-disclosure-opened",
        "data-tonemap-disclosure-closed",
        "data-info-modal-scrollable",
    ):
        assert parser.document_attributes[attribute] == "true", (
            attribute,
            parser.document_attributes[attribute],
            parser.document_attributes,
        )


def _append_pair_offset_mode_transition_probe(report_path: Path) -> None:
    html = report_path.read_text(encoding="utf-8")
    probe = """
<script>
document.addEventListener('DOMContentLoaded', () => {
    const viewer = ReportViewer;
    const storageKey = viewer.viewerStorageKey();
    const results = [];
    const clickMode = mode => document.querySelector(`[data-mode="${mode}"]`).click();
    const selectRight = index => {
        const select = document.getElementById('right-select');
        select.value = String(index);
        select.dispatchEvent(new Event('change', { bubbles: true }));
    };
    const typeOffset = (x, y) => {
        for (const [axis, value] of [['x', x], ['y', y]]) {
            const input = document.getElementById(`align-${axis}`);
            input.value = String(value);
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.dispatchEvent(new Event('blur'));
        }
    };
    for (const mode of ['diff', 'blink']) {
        for (const savedOffset of [false, true]) {
            for (const sameSourceOffset of [false, true]) {
                localStorage.removeItem(storageKey);
                viewer.restorePersistedState();
                clickMode('slider');
                selectRight(1);
                if (savedOffset) typeOffset(7, 3);
                selectRight(0);
                if (sameSourceOffset) typeOffset(2, 2);
                clickMode(mode);
                const canvas = getComputedStyle(viewer.dom.canvas);
                const saved = JSON.parse(localStorage.getItem(storageKey));
                const current = viewer.viewport.currentAlignment();
                const result = {
                    mode, savedOffset, sameSourceOffset,
                    pair: viewer.viewport.currentPairAlignmentKey(),
                    current,
                    stored: saved.pairAlignments['0:1'] || null,
                    storedSameSource: saved.pairAlignments['0:0'] || null,
                    x: canvas.getPropertyValue('--align-x').trim(),
                    y: canvas.getPropertyValue('--align-y').trim(),
                    transform: getComputedStyle(document.querySelector('.rv-right')).transform,
                    status: document.getElementById('alignment-status').textContent.trim(),
                    statusVisible: document.getElementById('alignment-status').getBoundingClientRect().height > 0,
                };
                viewer.restorePersistedState();
                result.restored = viewer.viewport.currentAlignment();
                results.push(result);
            }
        }
    }
    document.documentElement.dataset.pairOffsetTransitions = JSON.stringify(results);
});
</script>
"""
    report_path.write_text(html.replace("</body>", f"{probe}</body>"), encoding="utf-8")


@pytest.mark.integration
def test_pair_offsets_survive_same_source_slider_mode_repair(tmp_path: Path) -> None:
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable; CI preflight makes this a required proof")
    report_path = _generated_report(tmp_path)
    _append_pair_offset_mode_transition_probe(report_path)
    completed = _run_browser_dump(browser, report_path, width=1024, height=768)
    parser = _InitializedViewerParser()
    parser.feed(completed.stdout)
    assert parser.document_attributes is not None
    encoded = parser.document_attributes.get("data-pair-offset-transitions")
    assert encoded is not None, parser.document_attributes
    cases = json.loads(encoded)
    assert len(cases) == 8
    for case in cases:
        expected = {
            "alignmentPreset": "custom" if case["savedOffset"] else "none",
            "alignX": 7 if case["savedOffset"] else 0,
            "alignY": 3 if case["savedOffset"] else 0,
        }
        assert case["pair"] == "0:1", case
        assert case["current"] == expected, case
        assert case["restored"] == expected, case
        assert case["stored"] == (expected if case["savedOffset"] else None), case
        assert case["storedSameSource"] == (
            {"alignmentPreset": "custom", "alignX": 2, "alignY": 2}
            if case["sameSourceOffset"]
            else None
        ), case
        assert case["x"] == f"{expected['alignX']}px", case
        assert case["y"] == f"{expected['alignY']}px", case
        assert case["statusVisible"] == case["savedOffset"], case
        assert case["status"] == ("Offset: custom +7x +3y" if case["savedOffset"] else ""), case
        if case["mode"] == "diff":
            assert case["transform"] == (
                "matrix(1, 0, 0, 1, 7, 3)" if case["savedOffset"] else "matrix(1, 0, 0, 1, 0, 0)"
            ), case


def _append_width_fit_restore_probe(report_path: Path) -> None:
    """Prove the removed Fit width control, its restored-state fallback, and H.

    The floating palette exposes only actual-size and fit-height radios, but a
    returning viewer's saved `fitMode: 'width'` must still compute a real zoom
    and leave the fit radio group keyboard reachable even though neither
    visible radio is checked. The H shortcut must still toggle the renamed
    source-labels control in both directions.
    """
    html = report_path.read_text(encoding="utf-8")
    probe = """
<script>
document.addEventListener('DOMContentLoaded', () => {
    const fitButtons = Array.from(document.querySelectorAll('[data-fit]'));
    document.documentElement.dataset.fitWidthButtonAbsent = String(
        fitButtons.length === 2
        && fitButtons.every(btn => btn.dataset.fit !== 'width')
        && Boolean(document.getElementById('btn-palette-orientation'))
    );

    localStorage.setItem(
        ReportViewer.viewerStorageKey(),
        JSON.stringify({ fitMode: 'width' }),
    );
    ReportViewer.restorePersistedState();
    ReportViewer.viewport.applyFitMode({ resetPan: true });
    ReportViewer.viewport.updateFitButtons();

    const zoomAfterRestore = ReportViewer.state.zoom;
    const checkedStates = fitButtons.map(btn => btn.getAttribute('aria-checked'));
    const tabIndexes = fitButtons.map(btn => btn.tabIndex);
    const reachableButton = fitButtons[tabIndexes.indexOf(0)];
    reachableButton?.focus();
    document.documentElement.dataset.restoredWidthFitState = String(
        ReportViewer.state.fitMode === 'width'
        && Number.isFinite(zoomAfterRestore)
        && zoomAfterRestore > 0
        && checkedStates.every(state => state === 'false')
        && tabIndexes.filter(value => value === 0).length === 1
        && document.activeElement === reachableButton
    );

    const btnOverlays = document.getElementById('btn-overlays');
    const startedHidden = ReportViewer.state.overlaysHidden;
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'h', bubbles: true }));
    const firstPressHidLabels = ReportViewer.state.overlaysHidden === !startedHidden
        && btnOverlays?.getAttribute('aria-label') === 'Show source labels'
        && btnOverlays?.getAttribute('title') === 'Show source labels (H)';
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'H', bubbles: true }));
    const secondPressRestoredLabels = ReportViewer.state.overlaysHidden === startedHidden
        && btnOverlays?.getAttribute('aria-label') === 'Hide source labels'
        && btnOverlays?.getAttribute('title') === 'Hide source labels (H)';
    document.documentElement.dataset.hShortcutTogglesSourceLabels = String(
        firstPressHidLabels && secondPressRestoredLabels
    );
});
</script>
"""
    report_path.write_text(html.replace("</body>", f"{probe}</body>"), encoding="utf-8")


def _append_saved_fit_mode_init_probe(report_path: Path, fit_mode: str) -> None:
    """Seed a saved fit mode before initialization and record the fit radios after it."""
    html = report_path.read_text(encoding="utf-8")
    probe = f"""
<script>
const savedFitReportId = JSON.parse(document.getElementById('report-data').textContent).report_id;
localStorage.setItem(
    `frame-compare:report-viewer:${{savedFitReportId}}:viewport-v2`,
    JSON.stringify({{ fitMode: '{fit_mode}' }}),
);
document.addEventListener('DOMContentLoaded', () => {{
    const fitButtons = Array.from(document.querySelectorAll('[data-fit]'));
    document.documentElement.dataset.savedFitState = JSON.stringify({{
        fitMode: ReportViewer.state.fitMode,
        checked: fitButtons.map(btn => [btn.dataset.fit, btn.getAttribute('aria-checked')]),
        tabStops: fitButtons.filter(btn => btn.tabIndex === 0).length,
    }});
}});
</script>
"""
    report_path.write_text(html.replace("</body>", f"{probe}</body>"), encoding="utf-8")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("fit_mode", "expected_checked"),
    [
        ("height", [["actual", "false"], ["height", "true"]]),
        ("width", [["actual", "false"], ["height", "false"]]),
    ],
)
def test_saved_fit_mode_is_reflected_by_fit_radios_on_page_load(
    tmp_path: Path, fit_mode: str, expected_checked: list[list[str]]
) -> None:
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable; CI preflight makes this a required proof")
    report_path = _generated_report(tmp_path)
    _append_saved_fit_mode_init_probe(report_path, fit_mode)
    completed = _run_browser_dump(browser, report_path, width=1024, height=768)
    parser = _InitializedViewerParser()
    parser.feed(completed.stdout)
    assert parser.document_attributes is not None
    saved_fit_state = parser.document_attributes["data-saved-fit-state"]
    assert saved_fit_state is not None
    state = json.loads(saved_fit_state)
    assert state == {"fitMode": fit_mode, "checked": expected_checked, "tabStops": 1}


@pytest.mark.integration
def test_report_omits_fit_width_keeps_restored_state_reachable_and_h_toggles_labels(
    tmp_path: Path,
) -> None:
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable; CI preflight makes this a required proof")
    report_path = _generated_report(tmp_path)
    _append_width_fit_restore_probe(report_path)
    completed = _run_browser_dump(browser, report_path, width=1024, height=768)
    parser = _InitializedViewerParser()
    parser.feed(completed.stdout)
    assert parser.document_attributes is not None
    assert parser.document_attributes["data-fit-width-button-absent"] == "true"
    assert parser.document_attributes["data-restored-width-fit-state"] == "true"
    assert parser.document_attributes["data-h-shortcut-toggles-source-labels"] == "true"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("width", "height", "scale"),
    [
        (375, 800, 1.0),
        (768, 720, 1.0),
        (900, 720, 1.0),
        (1024, 768, 1.0),
        (1280, 720, 1.0),
        (1366, 768, 1.0),
        (1920, 1080, 1.0),
        (3440, 1440, 1.0),
        (1920, 1080, 1.25),
        (1920, 1080, 1.5),
    ],
)
def test_generated_report_initializes_observable_mode_and_aria_state(
    tmp_path: Path,
    width: int,
    height: int,
    scale: float,
) -> None:
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable; CI preflight makes this a required proof")

    report_path = _generated_report(tmp_path)
    _append_screenshot_load_probe(report_path)
    completed = _run_browser_dump(browser, report_path, width=width, height=height, scale=scale)

    parser = _InitializedViewerParser()
    parser.feed(completed.stdout)

    assert 'src="screenshots/reference/10.png"' in completed.stdout
    assert parser.document_attributes is not None
    assert parser.document_attributes["data-sibling-screenshot-loaded"] == "true"
    assert parser.document_attributes["data-select-affordances"] == "true"
    assert parser.document_attributes["data-filmstrip-image-space"] == "true"
    assert parser.document_attributes["data-source-hud-viewport-stable"] == "true"
    assert parser.document_attributes["data-source-hud-wraps"] == "true"
    assert parser.document_attributes["data-diff-source-hud-visible"] == "true"
    assert parser.document_attributes["data-diff-huds-separate"] == "true"
    assert parser.document_attributes["data-hud-styles-aligned"] == "true"
    assert parser.document_attributes["data-hud-toggle-hides-both"] == "true"
    hud_accessibility = {
        name: parser.document_attributes[f"data-{name.replace('_', '-')}"]
        for name in (
            "stage_hud_accessible",
            "grid_hud_accessible",
            "grid_hud_hidden",
            "grid_hud_restored",
        )
    }
    assert parser.document_attributes["data-source-hud-accessible"] == "true", hud_accessibility
    assert parser.document_attributes["data-slider-labels-separate"] == "true"
    assert parser.document_attributes["data-palette-bottom-anchored"] == "true"
    assert parser.document_attributes["data-bottom-huds-separate"] == "true"
    assert parser.document_attributes["data-slider-labels-side-anchored"] == "true"
    assert parser.document_attributes["data-slider-labels-contained"] == "true"
    assert parser.document_attributes["data-toolbar-layout"] == "true", parser.document_attributes[
        "data-toolbar-geometry"
    ]
    assert parser.document_attributes["data-report-time-localized"] == "true"
    assert parser.document_attributes["data-inspector-hud-anchored"] == "true"
    assert parser.document_attributes["data-inspector-width-policy"] == "true"
    assert parser.document_attributes["data-inspector-overflow-safe"] == "true"
    assert parser.document_attributes["data-inspector-identity-complete"] == "true"
    assert parser.document_attributes["data-info-modal-overflow-safe"] == "true"
    assert parser.document_attributes["data-info-modal-identity-complete"] == "true"
    assert parser.document_attributes["data-info-modal-width-policy"] == "true"
    assert parser.document_attributes["data-info-modal-focus-restored"] == "true"
    assert parser.document_attributes["data-info-inspector-semantics-stable"] == "true"
    assert parser.document_attributes["data-visible-inspector-behavior"] == "true"
    assert parser.document_attributes["data-filmstrip-hud-anchored"] == "true"
    assert parser.document_attributes["data-narrow-palette-horizontal"] == "true"
    assert parser.document_attributes["data-grid-hud-anchored"] == "true"
    assert parser.document_attributes["data-source-hud-text"] == (
        f"{_REFERENCE_RELEASE} · 1920×1080 · {_FIXTURE_SIZE_LABEL}"
    )
    assert parser.document_attributes["data-clips-metadata"] == "true"
    assert parser.document_attributes["data-review-tab-usable"] == "true", (
        parser.document_attributes.get("data-review-tab-error")
    )
    assert parser.document_attributes["data-rendering-disclosure"] == "true"
    assert parser.document_attributes["data-no-horizontal-overflow"] == "true"
    source_rows = json.loads(parser.document_attributes["data-frame-source-rows"] or "{}")
    assert source_rows["overlay"] == ["PMTP DVShown10 / 20B", "ATV HDR1012 / 20B"]
    assert source_rows["slider"] == [
        "PMTP DVShown left10 / 20B",
        "ATV HDR10Shown right12 / 20B",
    ]
    assert source_rows["diff"] == source_rows["slider"]
    assert source_rows["blink"] == source_rows["slider"]
    expected_grid_rows = (
        ["PMTP DVShown10 / 20B", "ATV HDR1012 / 20B"]
        if width <= 768
        else ["PMTP DVShown10 / 20B", "ATV HDR10Shown12 / 20B"]
    )
    assert source_rows["grid"] == expected_grid_rows
    assert parser.stage_attributes is not None
    stage_classes = (parser.stage_attributes["class"] or "").split()
    assert "rv-mode-diff" in stage_classes
    assert "rv-mode-slider" not in stage_classes

    diff_attributes = parser.mode_attributes["diff"]
    assert "active" in (diff_attributes["class"] or "").split()
    assert diff_attributes["aria-checked"] == "true"

    slider_attributes = parser.mode_attributes["slider"]
    assert "active" not in (slider_attributes.get("class") or "").split()
    assert slider_attributes["aria-checked"] == "false"
    if width == 1024:
        _assert_inspector_clears_toolbar_during_image_retry(browser, tmp_path / "status-banner")


@pytest.mark.integration
def test_blink_keeps_failed_image_retry_focused_across_timer_tick(tmp_path: Path) -> None:
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable; CI preflight makes this a required proof")
    report_path = _generated_report(tmp_path)
    # A real missing sibling resource drives the viewer's image error path.
    (tmp_path / "screenshots" / "encode" / "10.png").unlink()
    html = report_path.read_text(encoding="utf-8")
    probe = """
<script>
document.addEventListener('DOMContentLoaded', () => {
    const root = document.documentElement;
    const waitFor = (predicate, callback, remaining = 100) => {
        if (predicate()) callback();
        else if (remaining > 0) setTimeout(() => waitFor(predicate, callback, remaining - 1), 20);
        else {
            const request = ReportViewer.state.mainImageRequests.right;
            root.dataset.blinkRetryError = JSON.stringify({
                attempt: request?.attempt,
                status: request?.status,
                src: request?.image.getAttribute('src'),
                token: request?.token,
                currentToken: ReportViewer.state.imageRequestToken,
            });
        }
    };
    ReportViewer.setMode('blink');
    ReportViewer.setBlinkIntervalMs(300);
    ReportViewer.setBlinkPaused(false);
    waitFor(() => ReportViewer.state.mainImageRequests.right?.status === 'error', () => {
        const button = document.querySelector('[data-empty-state] button');
        if (!button) { root.dataset.blinkRetryError = 'Missing Retry'; return; }
        button.focus();
        const token = ReportViewer.state.imageRequestToken;
        let mutations = 0;
        const observer = new MutationObserver(records => { mutations += records.length; });
        observer.observe(ReportViewer.dom.status, { childList: true, characterData: true, subtree: true });
        waitFor(() => ReportViewer.state.imageRequestToken > token, () => {
            // Pause after a real interval tick so retry observation cannot race another tick.
            ReportViewer.setBlinkPaused(true);
            root.dataset.blinkRetryFocus = String(
                document.activeElement === button && button.isConnected
                && document.querySelector('[data-empty-state] button') === button
            );
            setTimeout(() => {
                observer.disconnect();
                root.dataset.blinkRetryQuiet = String(mutations === 0);
                button.click();
                waitFor(() => ReportViewer.state.mainImageRequests.right?.attempt === 1
                    && ReportViewer.state.mainImageRequests.right?.status === 'error', () => {
                    root.dataset.blinkRetryCurrent = 'true';
                });
            }, 0);
        });
    });
});
</script>
"""
    report_path.write_text(html.replace("</body>", f"{probe}</body>"), encoding="utf-8")
    completed = _run_browser_dump(browser, report_path, width=1024, height=768)
    parser = _InitializedViewerParser()
    parser.feed(completed.stdout)
    assert parser.document_attributes is not None
    for attribute in (
        "data-blink-retry-focus",
        "data-blink-retry-quiet",
        "data-blink-retry-current",
    ):
        assert parser.document_attributes.get(attribute) == "true", parser.document_attributes


def _chrome_diagnostics(stderr_path: Path, returncode: int | None) -> str:
    exit_message = (
        f"Chrome exited with return code {returncode}.\n" if returncode is not None else ""
    )
    with stderr_path.open(encoding="utf-8", errors="replace") as stderr_file:
        tail = "".join(deque(stderr_file, maxlen=40))
    return f"{exit_message}Chrome stderr (last 40 lines):\n{tail}"


def _run_browser_input(
    browser: str,
    report_path: Path,
    profile: Path,
    script: str,
    *,
    timeout: float = 40,
) -> subprocess.CompletedProcess[str]:
    """Own Chrome independently of Node, including helper timeout/failure cleanup."""
    from nodejs_wheel import node

    stderr_path = profile.with_suffix(".stderr.log")
    with stderr_path.open("wb") as stderr_file:
        chrome = subprocess.Popen(
            [
                browser,
                "--headless=new",
                "--test-type",
                "--disable-background-networking",
                "--disable-default-apps",
                "--disable-gpu",
                "--no-first-run",
                "--remote-debugging-port=0",
                f"--user-data-dir={profile}",
                report_path.as_uri(),
            ],
            stdout=subprocess.DEVNULL,
            stderr=stderr_file,
        )
    try:
        port_path = profile / "DevToolsActivePort"
        deadline = monotonic() + 30
        while chrome.poll() is None and monotonic() < deadline:
            # Chrome creates the file before it writes the port.
            if port_path.exists() and port_path.stat().st_size:
                break
            sleep(0.1)
        else:
            raise RuntimeError(
                "Chrome did not expose a debugging port during startup.\n"
                + _chrome_diagnostics(stderr_path, chrome.returncode)
            )

        result = cast(
            subprocess.CompletedProcess[str],
            node(
                ["-e", script, report_path.as_uri(), str(profile)],
                return_completed_process=True,
                capture_output=True,
                encoding="utf-8",
                check=False,
                timeout=timeout,
            ),
        )
    except subprocess.TimeoutExpired as exc:
        exc.add_note(_chrome_diagnostics(stderr_path, chrome.poll()))
        raise
    finally:
        chrome_returncode = chrome.poll()
        if chrome_returncode is None:
            chrome.terminate()
            try:
                chrome.wait(timeout=2)
            except subprocess.TimeoutExpired:
                chrome.kill()
                chrome.wait(timeout=5)

    if result.returncode != 0:
        result.stderr += "\n" + _chrome_diagnostics(stderr_path, chrome_returncode)
    return result


@pytest.mark.integration
def test_diff_review_waits_for_current_pair_through_navigation_and_retry(tmp_path: Path) -> None:
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    report_path = _generated_report(tmp_path, frames=(10, 11, 12, 13), encoded_image_paths=True)
    missing_image = next(tmp_path.glob("screenshots*/encode 13*.png"))
    missing_image.rename(missing_image.with_suffix(".held"))
    script = _viewer_input_script(
        r"""
        await evaluate(`(() => {
            ReportViewer.inspector.setOpen(true, { save: false });
            ReportViewer.inspector.setTab('review', { save: false });
            const { reviewBookmark, reviewPreferred, reviewTag, reviewNote } = ReportViewer.dom;
            globalThis.editors = [reviewBookmark, reviewPreferred, reviewTag, reviewNote];
            globalThis.pairVisible = index => {
                const { canvas, leftImg, rightImg } = ReportViewer.dom;
                return getComputedStyle(canvas).visibility === 'visible'
                    && [leftImg, rightImg].every((img, side) => img.complete && !img.hidden
                        && img.naturalWidth && img.getAttribute('src') ===
                            ReportViewer.state.data.frames[index].images[side].src);
            };
        })()`);
        await waitFor('pairVisible(0)', 'initial Diff pair did not load');
        // Hold one uncached source past the next navigation without relying on a timer.
        await evaluate(`(() => {
            const decode = HTMLImageElement.prototype.decode;
            const delayed = ReportViewer.state.data.frames[2].images[1].src;
            HTMLImageElement.prototype.decode = async function() {
                await decode.call(this);
                if (this.getAttribute('src') === delayed) {
                    await new Promise(resolve => { globalThis.releaseDecode = resolve; });
                }
            };
            ReportViewer.setFrame(2);
        })()`);
        await waitFor('Boolean(globalThis.releaseDecode)', 'second source was not delayed');
        const blocked = `editors.every(control => control.disabled)
            && getComputedStyle(ReportViewer.dom.canvas).visibility === 'hidden'
            && !ReportViewer.dom.emptyState.hidden`;
        assert.ok(await evaluate(blocked));
        assert.match(await evaluate('ReportViewer.dom.emptyState.textContent'), /Loading.*12/);
        await evaluate(`(() => {
            const { reviewBookmark, reviewNote } = ReportViewer.dom;
            reviewBookmark.click();
            reviewNote.value = 'late edit';
            reviewNote.dispatchEvent(new Event('input'));
        })()`);
        assert.equal(await evaluate('ReportViewer.dom.reviewNote.value'), '');
        assert.equal(await evaluate('ReportViewer.reviewController.model.status().count'), 0);

        await evaluate("document.getElementById('btn-next').click()");
        const retry = "document.querySelector('[data-empty-state] button')";
        await waitFor(`Boolean(${retry})`, 'missing frame 13 did not offer retry');
        await evaluate(`releaseDecode();
            requestAnimationFrame(() => requestAnimationFrame(() => { globalThis.settled = true; }))`);
        await waitFor('globalThis.settled', 'stale decode did not settle');
        assert.ok(await evaluate(`${blocked} && Boolean(${retry})`));
        await fs.rename(HELD_IMAGE, MISSING_IMAGE);
        await evaluate(`${retry}.click()`);
        await waitFor('pairVisible(3) && editors.every(control => !control.disabled)',
            'retry did not unlock review on the correct Diff pair');
        await evaluate('ReportViewer.dom.reviewBookmark.click()');
        await waitFor('ReportViewer.reviewController.model.get(3).bookmark', 'bookmark not saved');
        const saved = JSON.parse(await evaluate('ReportViewer.reviewController.model.exportText()'));
        assert.deepEqual(saved.reviews.map(row => [row.frame_ordinal, row.bookmark]), [[3, true]]);
""".replace("HELD_IMAGE", json.dumps(str(missing_image.with_suffix(".held")))).replace(
            "MISSING_IMAGE", json.dumps(str(missing_image))
        )
    )
    result = _run_browser_input(browser, report_path, tmp_path / "chrome-diff-review", script)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.integration
def test_review_note_native_insertion_uses_unicode_scalar_limit(tmp_path: Path) -> None:
    """CDP input enters through Chrome editing, including trusted input events."""
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    report_path = _generated_report(tmp_path)
    script = _viewer_input_script(r"""
        await waitFor('!ReportViewer.dom.reviewNote.disabled', 'initial Diff pair did not load');
        await evaluate(`(() => {
            ReportViewer.inspector.setOpen(true, { save: false });
            ReportViewer.inspector.setTab('review', { save: false });
            globalThis.note = document.querySelector('[data-review-note]');
            globalThis.trustedInputs = 0;
            note.addEventListener('input', event => { if (event.isTrusted) trustedInputs += 1; });
            note.focus();
        })()`);
        for (const prefix of ['a'.repeat(999), '😀'.repeat(999), 'a😀'.repeat(499) + 'é']) {
            // Select existing text and replace it through the browser input pipeline.
            await evaluate('note.focus(); note.select();');
            await command('Input.insertText', { text: prefix });
            assert.equal(await evaluate('note.value'), prefix);
            assert.equal(await evaluate('document.activeElement === note'), true);
            await command('Input.insertText', { text: '🚀xy' });
            const expected = prefix + '🚀';
            assert.equal(await evaluate('note.value'), expected);
            assert.equal(await evaluate("document.querySelector('[data-review-note-count]').textContent"), '1000 / 1000');
            assert.equal(await evaluate('note.selectionStart === note.value.length && note.selectionEnd === note.value.length'), true);
            await waitFor('ReportViewer.reviewController.model.get(0).note === note.value', 'note not saved');
            const exported = JSON.parse(await evaluate('ReportViewer.reviewController.model.exportText()'));
            assert.equal(exported.reviews[0].note, expected);
            // An edit inside the note must keep its selection while below the bound.
            await evaluate('note.setSelectionRange(0, note.value.length);');
            await command('Input.insertText', { text: 'left😀right' });
            await evaluate('note.setSelectionRange(4, 6);');
            await command('Input.insertText', { text: 'é' });
            assert.equal(await evaluate('note.value'), 'leftéright');
            assert.equal(await evaluate('note.selectionStart'), 5);
            assert.equal(await evaluate('document.activeElement === note'), true);
        }
        assert.equal(await evaluate('trustedInputs'), 12);
        await waitFor('ReportViewer.reviewController.model.get(0).note === note.value', 'last edit not saved');
        assert.equal(await evaluate('JSON.parse(localStorage.getItem(ReportViewer.reviewController.model.storageKey)).reviews[0].note'), 'leftéright');
        assert.match(await evaluate("document.querySelector('[data-review-status]').textContent"), /saved in this browser/);
        console.log('Native BMP, supplementary, mixed, bounds, selection, focus and export passed');
""")
    result = _run_browser_input(browser, report_path, tmp_path / "chrome-input-profile", script)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Native BMP, supplementary, mixed" in result.stdout


@pytest.mark.integration
@pytest.mark.parametrize("failure", ["timeout", "command"])
def test_browser_input_cleanup_survives_helper_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    """A real Chrome process is reaped even when subprocess.run kills Node."""
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    processes: list[subprocess.Popen[Any]] = []
    original_popen = subprocess.Popen

    def track_process(*args: Any, **kwargs: Any) -> subprocess.Popen[Any]:
        process = original_popen(*args, **kwargs)
        if args[0][0] == browser:
            processes.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", track_process)
    report_path = tmp_path / "report.html"
    report_path.write_text("<html></html>", encoding="utf-8")
    script = r"""
const fs = require('node:fs/promises');
const path = require('node:path');
const profile = process.argv[2];
(async () => {
    for (let attempt = 0; attempt < 100; attempt += 1) {
        try {
            await fs.readFile(path.join(profile, 'DevToolsActivePort'));
            console.log('Chrome ready');
            FAILURE
            return;
        } catch (error) {
            if (error.code !== 'ENOENT') throw error;
            await new Promise(resolve => setTimeout(resolve, 100));
        }
    }
    throw new Error('Chrome never became ready');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    script = script.replace(
        "FAILURE",
        "setInterval(() => {}, 1000);"
        if failure == "timeout"
        else "throw new Error('CDP failed');",
    )
    if failure == "timeout":
        with pytest.raises(subprocess.TimeoutExpired) as raised:
            _run_browser_input(browser, report_path, tmp_path / "profile", script, timeout=4)
        assert "Chrome ready" in str(raised.value.output)
        assert any("Chrome stderr (last 40 lines):" in note for note in raised.value.__notes__)
    else:
        result = _run_browser_input(browser, report_path, tmp_path / "profile", script)
        assert result.returncode != 0
        assert "Chrome ready" in result.stdout
        assert "CDP failed" in result.stderr
    assert len(processes) == 1
    assert processes[0].poll() is not None
    assert processes[0].wait(timeout=0) == processes[0].returncode


@pytest.mark.integration
def test_review_notes_persist_and_import_replaces(tmp_path: Path) -> None:
    """Review notes reload and the import control replaces them only after confirmation."""
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    report_path = _generated_report(tmp_path, frames=(10, 11))
    script = _viewer_input_script(
        r"""
        const openReview = `(() => {
            ReportViewer.inspector.setOpen(true, { save: false });
            ReportViewer.inspector.setTab('review', { save: false });
        })()`;
        const note = "document.querySelector('[data-review-note]')";
        const status = "document.querySelector('[data-review-status]').textContent";
        const model = 'ReportViewer.reviewController.model';
        const stored = `JSON.parse(localStorage.getItem(${model}.storageKey)).reviews`;
        await evaluate(openReview);
        await waitFor(`!${note}.disabled`, 'initial Diff pair did not load');
        await evaluate(`${note}.focus()`);
        await command('Input.insertText', { text: 'Saved review 😀' });
        assert.equal(await evaluate(`${note}.value`), 'Saved review 😀');
        await waitFor(`${model}.get(0).note === ${note}.value`, 'note not saved before reload');

        await command('Page.enable');
        const beforeReload = await evaluate('performance.timeOrigin');
        await command('Page.reload');
        await waitFor(
            `performance.timeOrigin !== ${beforeReload}
                && typeof ReportViewer !== 'undefined' && Boolean(ReportViewer.inspector)`,
            'viewer did not reinitialize after reload',
        );
        await evaluate(openReview);
        assert.equal(await evaluate(`${note}.value`), 'Saved review 😀');

        const downloadPath = path.join(path.dirname(profile), 'review-downloads');
        await command('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath });
        const reportId = await evaluate('ReportViewer.state.data.report_id');
        await evaluate("document.querySelector('[data-review-export]').click()");
        const download = path.join(downloadPath, `${reportId}-review.json`);
        let exportedText;
        for (let attempt = 0; attempt < 100; attempt += 1) {
            try {
                exportedText = await fs.readFile(download, 'utf8');
                break;
            } catch (error) {
                if (error.code !== 'ENOENT') throw error;
                await pause();
            }
        }
        assert.ok(exportedText, 'review export did not download');
        const exported = JSON.parse(exportedText);
        assert.equal(exported.report.id, reportId);
        assert.equal(exported.reviews.length, 1);
        assert.equal(exported.reviews[0].note, 'Saved review 😀');

        async function importReview(incoming, confirm, expectedStatus) {
            await evaluate(`(() => {
                window.confirm = () => ${confirm};
                const transfer = new DataTransfer();
                transfer.items.add(new File(
                    [JSON.stringify(${JSON.stringify(incoming)})],
                    'review.json', { type: 'application/json' },
                ));
                const input = document.querySelector('[data-review-import]');
                input.files = transfer.files;
                input.dispatchEvent(new Event('change', { bubbles: true }));
            })()`);
            await waitFor(`${status} === ${JSON.stringify(expectedStatus)}`, expectedStatus);
        }

        const incoming = {
            ...exported,
            reviews: [{ ...exported.reviews[0], frame_ordinal: 1, note: 'Replacement review' }],
        };
        await importReview(incoming, true, 'Review import applied.');
        assert.equal(await evaluate(`${note}.value`), '');
        await evaluate('ReportViewer.setFrame(1)');
        assert.equal(await evaluate(`${note}.value`), 'Replacement review');
        assert.deepEqual(await evaluate(stored), incoming.reviews);

        await importReview(exported, false, 'Import cancelled. No changes were made.');
        assert.deepEqual(await evaluate(stored), incoming.reviews);
        assert.equal(await evaluate(`${note}.value`), 'Replacement review');

        const otherReport = { ...exported, report: { ...exported.report, id: 'report_' + 'f'.repeat(32) } };
        await importReview(otherReport, true, 'This review belongs to a different report. No changes were made.');
        assert.deepEqual(await evaluate(stored), incoming.reviews);
        assert.equal(await evaluate(`${note}.value`), 'Replacement review');
        console.log('Review reload, export download, confirmed replacement, cancel and report mismatch passed');
"""
    )
    result = _run_browser_input(browser, report_path, tmp_path / "chrome-review-profile", script)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "Review reload, export download, confirmed replacement, cancel and report mismatch passed"
        in (result.stdout)
    )


@pytest.mark.integration
def test_review_import_keeps_session_warning_after_storage_quota(tmp_path: Path) -> None:
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    report_path = _generated_report(tmp_path, frames=(10, 11))
    script = _viewer_input_script(
        r"""
        const note = "document.querySelector('[data-review-note]')";
        const status = "document.querySelector('[data-review-status]')";
        const warning = 'Changes are kept only for this session. Export review JSON to keep them.';
        const openReview = `(() => {
            document.getElementById('btn-inspector').click();
            document.getElementById('inspector-tab-review').click();
        })()`;
        await evaluate(openReview);
        await waitFor(`!${note}.disabled`, 'initial Diff pair did not load');
        await evaluate(`${note}.focus()`);
        await command('Input.insertText', { text: 'On disk' });
        await waitFor('ReportViewer.reviewController.model.get(0).note === "On disk"', 'initial note not saved');
        const savedNote = "Object.entries(localStorage).find(([key]) => key.startsWith('frame-compare:report-review:'))[1]";
        const savedBytes = await evaluate(savedNote);
        assert.equal(JSON.parse(savedBytes).reviews[0].note, 'On disk');

        await evaluate(`(() => {
            let used = 0;
            for (let step = 16 * 1024 * 1024; step >= 1; step /= 2) {
                try {
                    localStorage.setItem('quota-fixture', 'x'.repeat(used + step));
                    used += step;
                } catch (error) {
                    if (error.name !== 'QuotaExceededError') throw error;
                }
            }
        })()`);
        await evaluate(`${note}.select()`);
        await command('Input.insertText', { text: 'Only in this session' });
        await waitFor('ReportViewer.reviewController.model.status().memoryOnly', 'quota failure not observed');
        assert.equal(await evaluate(`${status}.textContent`), warning);

        const { root } = await command('DOM.getDocument');
        const { nodeId } = await command('DOM.querySelector', {
            nodeId: root.nodeId, selector: '[data-review-import]',
        });
        await command('Page.enable');
        const dismissed = new Promise((resolve, reject) => {
            const onDialog = event => {
                const message = JSON.parse(event.data);
                if (message.method !== 'Page.javascriptDialogOpening') return;
                socket.removeEventListener('message', onDialog);
                command('Page.handleJavaScriptDialog', { accept: false }).then(
                    () => resolve(message.params.type), reject,
                );
            };
            socket.addEventListener('message', onDialog);
        });
        const observations = [];
        for (const [name, bytes, outcome] of [
            ['stored.json', savedBytes, 'Import cancelled. No changes were made.'],
            ['invalid.json', '{bad', 'Import is not valid JSON. No changes were made.'],
        ]) {
            const file = path.join(path.dirname(profile), name);
            await fs.writeFile(file, bytes);
            await command('DOM.setFileInputFiles', { nodeId, files: [file] });
            if (name === 'stored.json') assert.equal(await dismissed, 'confirm');
            await waitFor(`${status}.textContent.startsWith(${JSON.stringify(outcome)})`, outcome);
            observations.push(await evaluate(`[${status}.textContent, ${status}.dataset.tone]`));
            await evaluate("document.getElementById('btn-next').click()");
            assert.equal(await evaluate(`${note}.value`), '');
            await evaluate("document.getElementById('btn-prev').click()");
            assert.equal(await evaluate(`${note}.value`), 'Only in this session');
            assert.equal(await evaluate(savedNote), savedBytes);
        }
        assert.deepEqual(observations, [
            [`Import cancelled. No changes were made. ${warning}`, 'warning'],
            [`Import is not valid JSON. No changes were made. ${warning}`, 'warning'],
        ]);
        const beforeReload = await evaluate('performance.timeOrigin');
        await command('Page.reload');
        await waitFor(
            `performance.timeOrigin !== ${beforeReload} && ${note}?.value === 'On disk'`,
            'reload did not restore the last saved note',
        );
"""
    )
    result = _run_browser_input(browser, report_path, tmp_path / "chrome-quota-profile", script)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.integration
def test_two_tabs_preserve_concurrent_review_edits(tmp_path: Path) -> None:
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    report_path = _generated_report(tmp_path, frames=(10, 11))
    script = _viewer_input_script(
        r"""
        const { targetId } = await command('Target.createTarget', { url: report });
        const { sessionId } = await command('Target.attachToTarget', { targetId, flatten: true });
        // A background tab can suspend Diff's animation-frame callback.
        const open = `ReportViewer.setMode('slider');
            ReportViewer.inspector.setOpen(true, { save: false });
            ReportViewer.inspector.setTab('review', { save: false }); true`;
        await waitFor("typeof ReportViewer !== 'undefined' && Boolean(ReportViewer.inspector)",
            'second tab did not initialize', sessionId);
        await evaluate(open);
        await evaluate(open, sessionId);
        await evaluate('ReportViewer.setFrame(1)', sessionId);
        for (const tab of [undefined, sessionId]) {
            await waitFor('!ReportViewer.dom.reviewNote.disabled', 'pair did not load', tab);
        }

        // Hold the report lock until both tabs have queued edits from an empty snapshot.
        const model = 'ReportViewer.reviewController.model';
        await evaluate(`navigator.locks.request(${model}.storageKey,
            () => new Promise(resolve => { window.releaseLock = resolve; })); true`);
        await waitFor('Boolean(window.releaseLock)', 'unable to hold review lock');
        await evaluate('ReportViewer.dom.reviewBookmark.click()');
        await evaluate(`ReportViewer.dom.reviewNote.value = 'Second';
            ReportViewer.dom.reviewNote.dispatchEvent(new Event('input'))`, sessionId);
        await evaluate('ReportViewer.setFrame(0); ReportViewer.setFrame(1)', sessionId);
        assert.equal(await evaluate('ReportViewer.dom.reviewNote.value', sessionId), 'Second');
        await evaluate(`ReportViewer.dom.reviewNote.value += ' frame';
            ReportViewer.dom.reviewNote.dispatchEvent(new Event('input'))`, sessionId);
        await evaluate('ReportViewer.setFrame(1)');
        assert.equal(await evaluate(`localStorage.getItem(${model}.storageKey)`), null);
        await evaluate('window.releaseLock()');
        for (const tab of [undefined, sessionId]) {
            await waitFor(`${model}.get(0).bookmark && ReportViewer.dom.reviewNote.value === 'Second frame'
                && ${model}.get(1).note === 'Second frame'`, 'tabs did not converge', tab);
        }
        const saved = await evaluate(`JSON.parse(localStorage.getItem(${model}.storageKey)).reviews`);
        assert.deepEqual(saved.map(r => [r.frame_ordinal, r.bookmark, r.note]),
            [[0, true, ''], [1, false, 'Second frame']]);
"""
    )
    result = _run_browser_input(browser, report_path, tmp_path / "chrome-review-tabs", script)
    assert result.returncode == 0, result.stdout + result.stderr


def _viewer_input_script(actions: str) -> str:
    """Use the trusted-input CDP driver for loaded-viewer assertions."""
    return (
        r"""
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const [report, profile] = process.argv.slice(1);
let socket;
let nextId = 0;
const pending = new Map();
const pause = () => new Promise(resolve => setTimeout(resolve, 100));
async function command(method, params = {}, sessionId) {
    const id = ++nextId;
    return new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
            pending.delete(id);
            reject(new Error(`CDP ${method} timed out`));
        }, 5000);
        pending.set(id, { resolve, reject, timer });
        socket.send(JSON.stringify({ id, method, params, sessionId }));
    });
}
async function evaluate(expression, sessionId) {
    const result = await command('Runtime.evaluate', { expression, returnByValue: true }, sessionId);
    assert.equal(result.exceptionDetails, undefined, JSON.stringify(result.exceptionDetails));
    return result.result.value;
}
(async () => {
    try {
        let port;
        for (let attempt = 0; attempt < 100; attempt += 1) {
            try {
                port = (await fs.readFile(path.join(profile, 'DevToolsActivePort'), 'utf8')).split('\n')[0];
                break;
            } catch { await pause(); }
        }
        assert.ok(port, 'Chrome did not expose a debugging port');
        const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`, {
            signal: AbortSignal.timeout(5000),
        })).json();
        const target = targets.find(target => target.type === 'page' && target.url === report);
        assert.ok(target, 'generated report page is missing');
        socket = new WebSocket(target.webSocketDebuggerUrl);
        await new Promise((resolve, reject) => {
            const timer = setTimeout(() => reject(new Error('CDP socket timed out')), 5000);
            socket.addEventListener('open', () => { clearTimeout(timer); resolve(); }, { once: true });
            socket.addEventListener('error', error => { clearTimeout(timer); reject(error); }, { once: true });
        });
        socket.addEventListener('message', event => {
            const message = JSON.parse(event.data);
            const request = pending.get(message.id);
            if (!request) return;
            pending.delete(message.id);
            clearTimeout(request.timer);
            if (message.error) request.reject(new Error(JSON.stringify(message.error)));
            else request.resolve(message.result);
        });
        async function waitFor(expression, message, sessionId) {
            for (let attempt = 0; attempt < 100; attempt += 1) {
                if (await evaluate(expression, sessionId)) return;
                await pause();
            }
            assert.fail(message);
        }
        await waitFor(
            "typeof ReportViewer !== 'undefined' && Boolean(ReportViewer.inspector)",
            'viewer did not initialize',
        );

"""
        + actions
        + r"""
    } finally {
        socket?.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    )


def _assert_inspector_clears_toolbar_during_image_retry(browser: str, tmp_path: Path) -> None:
    report_path = _generated_report(tmp_path, frames=(10, 12), encoded_image_paths=True)
    missing_image = next(tmp_path.glob("screenshots*/encode 12*.png"))
    missing_image.rename(missing_image.with_suffix(".held"))
    script = _viewer_input_script(
        r"""
        await command('Emulation.setDeviceMetricsOverride', {
            width: 1024, height: 768, deviceScaleFactor: 1, mobile: false,
        });
        await evaluate(`(() => {
            document.querySelector('[data-mode="slider"]').click();
            document.getElementById('rv-inspector').style.transition = 'none';
            document.getElementById('btn-inspector').click();
        })()`);
        const toolbarBottom = "document.querySelector('.rv-controls').getBoundingClientRect().bottom";
        const toolbarReachable = `(() => {
            const drawer = document.getElementById('rv-inspector');
            return Math.abs(drawer.getBoundingClientRect().top - ${toolbarBottom}) <= 0.5
                && ['left-select', 'btn-swap-clips', 'right-select'].every(id => {
                    const control = document.getElementById(id);
                    const { x, y, width, height } = control.getBoundingClientRect();
                    return control.contains(document.elementFromPoint(x + width / 2, y + height / 2));
                });
        })()`;
        await waitFor(toolbarReachable, 'open Inspector obscures the toolbar before image failure');
        const before = await evaluate(toolbarBottom);
        await evaluate("document.getElementById('btn-next').click()");
        await waitFor(
            "!document.getElementById('viewer-status').hidden && ReportViewer.dom.rightLayer.dataset.status === 'error'",
            'missing screenshot did not show the status banner',
        );
        assert.ok(await evaluate(toolbarBottom) > before, 'status banner did not move the toolbar');
        await waitFor(toolbarReachable, 'open Inspector obscures the toolbar after image failure');
        await fs.rename(HELD_IMAGE, MISSING_IMAGE);
        await evaluate("document.querySelector('[data-empty-state] button').click()");
        await waitFor(
            "document.getElementById('viewer-status').hidden && ReportViewer.dom.rightLayer.dataset.status === 'ready'",
            'retry did not load the restored screenshot and clear the status banner',
        );
        assert.equal(await evaluate(toolbarBottom), before);
        await waitFor(toolbarReachable, 'open Inspector obscures the toolbar after image recovery');
""".replace("HELD_IMAGE", json.dumps(str(missing_image.with_suffix(".held")))).replace(
            "MISSING_IMAGE", json.dumps(str(missing_image))
        )
    )
    completed = _run_browser_input(browser, report_path, tmp_path / "chrome-status-banner", script)
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.integration
def test_report_toolbar_controls_stay_reachable_with_filter_and_offset(tmp_path: Path) -> None:
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    title = "Amber Reach Comparison Reference!"
    report_path = _generated_report(
        tmp_path,
        frames=(10, 12),
        frame_details=(FrameDetail(category="dark"), FrameDetail(category="selected")),
        comparison_micro="english-dub-only-copy",
        comparison_control="english-dub-only-copy",
        third_source=True,
        additional_sources=4,
        metadata=TmdbMetadata(
            tmdb_id=1, title=title, original_title=title, year=2026, media_type="movie"
        ),
        slowpics_url="https://example.invalid/never-opened",
    )
    script = _viewer_input_script(
        r"""
        assert.equal(await evaluate("document.getElementById('left-select').options.length"), 7);
        const snapshot = `(() => {
            const bar = document.querySelector('.rv-controls');
            const controls = [...bar.querySelectorAll('button,select,a,#alignment-status,#active-filter-badge')]
                .filter(node => node.getBoundingClientRect().height > 0 && getComputedStyle(node).visibility === 'visible')
                .map(node => {
                    const box = node.getBoundingClientRect();
                    const y = (box.top + box.bottom) / 2;
                    const center = (box.left + box.right) / 2;
                    const points = node.matches('select') ? [center, box.right - 2, box.right - 8] : [center];
                    const hits = points.map(x => node.contains(document.elementFromPoint(x, y)));
                    return {id: node.id || node.dataset.mode || node.textContent, box: box.toJSON(), hits};
                });
            const select = document.getElementById('right-select');
            const style = getComputedStyle(select);
            const context = document.createElement('canvas').getContext('2d');
            context.font = style.font;
            const optionText = select.selectedOptions[0].text;
            const offset = document.getElementById('alignment-status');
            const badge = document.getElementById('active-filter-badge');
            return {
                offsetText: offset.textContent,
                offsetFits: offset.scrollWidth <= offset.clientWidth && offset.scrollHeight <= offset.clientHeight,
                filterText: badge.textContent,
                controls, bar: bar.getBoundingClientRect().toJSON(),
                pageWidth: document.documentElement.scrollWidth,
                pageHeight: document.documentElement.scrollHeight,
                optionText,
                labelWidth: context.measureText(optionText).width,
                available: select.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight),
            };
        })()`;
        for (const [width,height] of [[769,844],[900,844],[1280,720],[1366,768],[1920,1080]]) {
            await command('Emulation.setDeviceMetricsOverride',{
                width,height,deviceScaleFactor:1,mobile:false,
            });
            for (const [expectedOffset, x, y] of [
                ['', 0, 0],
                ['Offset: custom +7x 0y', 7, 0],
                ['Offset: preset right 1px'],
                ['Offset: custom +12x -12y', 12, -12],
                ['Offset: custom +120x -120y', 120, -120],
            ]) {
                const active = Boolean(expectedOffset);
                await evaluate(`(() => {
                    document.querySelector('[data-mode=slider]').click();
                    document.querySelector('${active?"[data-frame-filter][data-category=dark]":"[data-frame-filter]"}').click();
                    if (${x === undefined}) {
                        const preset = document.getElementById('alignment-preset');
                        preset.value = 'right-1';
                        preset.dispatchEvent(new Event('change', {bubbles: true}));
                    } else {
                        ReportViewer.viewport.setManualAlignment(${x}, ${y});
                    }
                    window.scrollTo(0, 0);
                })()`);
                const state = await evaluate(snapshot);
                const message = JSON.stringify({width,expectedOffset,...state});
                const {controls,bar,pageWidth} = state;
                assert.ok(pageWidth <= width, message);
                assert.equal(state.filterText, active ? 'Filtered: Dark' : '', message);
                assert.equal(state.offsetText, expectedOffset, message);
                assert.ok(state.offsetFits, message);
                assert.ok(controls.some(control => control.id === 'View on slow.pics ↗'), message);
                for (const id of ['alignment-status','active-filter-badge']) {
                    assert.equal(controls.some(control => control.id === id), active, message);
                }
                for (const [index,{box,hits}] of controls.entries()) {
                    assert.ok(hits.every(Boolean) && box.left >= bar.left && box.right <= bar.right, message);
                    for (const {box:other} of controls.slice(index+1)) {
                        assert.ok(box.right <= other.left || other.right <= box.left
                            || box.bottom <= other.top || other.bottom <= box.top, message);
                    }
                }
                const inOneRow = children => Math.max(...children.map(item => item.box.top))
                    < Math.min(...children.map(item => item.box.bottom));
                assert.equal(state.optionText, 'english-dub-only-copy', message);
                assert.ok(state.available >= state.labelWidth, message);
                if (width >= 1280) {
                    // A typical bar fits one row; a filter and offset may wrap the actions.
                    if (!active) assert.ok(inOneRow(controls), message);
                } else {
                    // Below 1280px the stepper leads; the rest may wrap but never shrinks.
                    const stepperIds = ['btn-prev','frame-select','btn-next','active-filter-badge'];
                    const stepper = controls.filter(item => stepperIds.includes(item.id));
                    const rest = controls.filter(item => !stepperIds.includes(item.id));
                    assert.ok(inOneRow(stepper), message);
                    assert.ok(Math.max(...stepper.map(item => item.box.bottom))
                        <= Math.min(...rest.map(item => item.box.top)), message);
                }
            }
        }

        const unstable = [];
        for (const coarse of [false, true]) {
            await command('Emulation.setTouchEmulationEnabled', {enabled: coarse, maxTouchPoints: 1});
            assert.equal(await evaluate("matchMedia('(pointer: coarse)').matches"), coarse);
            for (const width of [1280, 1366, 1920]) {
                await command('Emulation.setDeviceMetricsOverride', {width, height: 768, deviceScaleFactor: 1, mobile: false});
                for (const offset of [0, 120]) {
                    await evaluate(`ReportViewer.viewport.setManualAlignment(${offset}, ${-offset}); ReportViewer.state.activeClipIdx = ReportViewer.state.rightClipIdx`);
                    const geometry = [];
                    for (const mode of ['slider', 'overlay', 'diff', 'blink', 'grid']) {
                        await evaluate(`ReportViewer.setMode('${mode}')`);
                        await pause();
                        const state = await evaluate(snapshot);
                        const message = JSON.stringify({coarse, width, offset, mode, ...state});
                        assert.ok(state.pageWidth <= width && state.pageHeight <= 768 && state.offsetFits, message);
                        for (const [index, {box, hits}] of state.controls.entries()) {
                            assert.ok(hits.every(Boolean) && box.left >= 0 && box.right <= width, message);
                            for (const {box: other} of state.controls.slice(index + 1)) {
                                assert.ok(box.right <= other.left || other.right <= box.left
                                    || box.bottom <= other.top || other.bottom <= box.top, message);
                            }
                        }
                        geometry.push(await evaluate(`(() => {
                            const bar = document.querySelector('.rv-controls').getBoundingClientRect();
                            const mode = document.querySelector('.rv-mode-controls').getBoundingClientRect();
                            const pager = document.getElementById('btn-grid-next').getBoundingClientRect();
                            return {x: mode.x, height: bar.height, pagerHeight: pager.height};
                        })()`));
                        if (coarse && mode === 'grid') {
                            assert.ok(geometry.at(-1).pagerHeight >= 44, message);
                        }
                    }
                    if (offset === 0) assert.ok(Math.max(...geometry.map(item => item.x)) - Math.min(...geometry.map(item => item.x)) < 1, JSON.stringify(geometry));
                    if (offset === 0 && Math.max(...geometry.map(item => item.height)) - Math.min(...geometry.map(item => item.height)) >= 1) {
                        unstable.push({coarse, width, offset, geometry});
                    }
                }
            }
        }
        assert.deepEqual(unstable, [], 'toolbar height changed across modes: ' + JSON.stringify(unstable));
        await command('Emulation.setTouchEmulationEnabled', {enabled: false});
        await evaluate(`ReportViewer.viewport.setManualAlignment(7, -2); ReportViewer.setMode('overlay')`);
        for (const active of [1, 0, 2]) {
            const offset = await evaluate(`(() => {
                const select = document.getElementById('active-select');
                select.value = '${active}';
                select.dispatchEvent(new Event('change', {bubbles: true}));
                return {hidden: ReportViewer.dom.alignmentStatus.hidden,
                    text: ReportViewer.dom.alignmentStatus.textContent,
                    transform: getComputedStyle(ReportViewer.dom.leftLayer).transform};
            })()`);
            assert.equal(offset.hidden, active !== 1);
            assert.equal(offset.transform, active === 1 ? "matrix(1, 0, 0, 1, 7, -2)" : "none");
            if (active === 1) {
                assert.equal(offset.text, 'Offset: custom +7x -2y');
            }
        }
        await evaluate(`ReportViewer.viewport.setManualAlignment(0, 0)`);
        assert.equal(await evaluate('ReportViewer.dom.alignmentStatus.hidden'), true);
        await command('Emulation.setDeviceMetricsOverride', {width: 1366, height: 768, deviceScaleFactor: 1, mobile: false});
        await evaluate("ReportViewer.setMode('slider'); ReportViewer.dom.btnSwapClips.focus()");
        assert.equal(await evaluate('document.activeElement.id'), 'btn-swap-clips');
        // Exercise the document shortcut path while retaining the original focus target.
        for (const key of ['I', 'G', 'I']) {
            await evaluate(`document.dispatchEvent(new KeyboardEvent('keydown', {key: '${key}', bubbles: true}))`);
        }
        assert.deepEqual(await evaluate(`({
            mode: ReportViewer.state.mode,
            inspectorOpen: ReportViewer.state.inspectorOpen,
            active: document.activeElement === ReportViewer.dom.stage ? 'stage' : document.activeElement.tagName,
            swapRects: ReportViewer.dom.btnSwapClips.getClientRects().length,
            swapVisibility: getComputedStyle(ReportViewer.dom.btnSwapClips).visibility
        })`), {mode: 'grid', inspectorOpen: false, active: 'stage', swapRects: 1, swapVisibility: 'hidden'});

"""
    )
    completed = _run_browser_input(browser, report_path, tmp_path / "chrome-toolbar-offset", script)
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.integration
def test_closed_source_select_keeps_full_overlong_label(tmp_path: Path) -> None:
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    label = "W" * 256
    report_path = _generated_report(tmp_path, comparison_explicit_label=label)
    script = _viewer_input_script(r"""
        await command('Emulation.setDeviceMetricsOverride', {
            width: 390, height: 844, deviceScaleFactor: 1, mobile: false,
        });
        await evaluate("document.querySelector('[data-mode=slider]').click()");
        await command('Accessibility.enable');
        const selected = await command('Runtime.evaluate', {
            expression: "document.querySelector('#right-select').selectedOptions[0]",
        });
        const ax = await command('Accessibility.getPartialAXTree', {objectId: selected.result.objectId});
        const choice = await evaluate(`(() => {
            const select = document.querySelector('#right-select');
            const option = select.selectedOptions[0];
            const style = getComputedStyle(select);
            const text = document.createElement('canvas').getContext('2d');
            text.font = style.font;
            const bar = select.closest('.rv-controls').getBoundingClientRect();
            const box = select.getBoundingClientRect();
            return {
                text: option.text, title: option.title, selectedTitle: select.title, value: select.value,
                selectLabel: select.getAttribute('aria-label'), width: box.width,
                naturalWidth: text.measureText(option.text).width,
                wholeControlInBar: box.left >= bar.left && box.right <= bar.right,
                noOverflow: document.documentElement.scrollWidth <= innerWidth,
            };
        })()`);
        assert.equal(choice.selectLabel, 'Right clip');
        assert.equal(choice.value, '1');
        const longLabel = 'W'.repeat(256);
        assert.equal(choice.text, longLabel);
        assert.ok(choice.title.startsWith(longLabel + ' — '));
        assert.equal(choice.selectedTitle, choice.title);
        assert.equal(ax.nodes[0].name.value, choice.title);
        const select = await command('Runtime.evaluate', {
            expression: "document.querySelector('#right-select')",
        });
        const axSelect = await command('Accessibility.getPartialAXTree', {objectId: select.result.objectId});
        assert.equal(axSelect.nodes[0].name.value, 'Right clip');
        assert.equal(axSelect.nodes[0].value.value, choice.title);
        assert.ok(choice.width > 0 && choice.naturalWidth > choice.width);
        assert.ok(choice.wholeControlInBar && choice.noOverflow);
""")
    completed = _run_browser_input(browser, report_path, tmp_path / "chrome-long-label", script)
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.integration
@pytest.mark.parametrize(("width", "height"), [(390, 844), (1280, 720), (1366, 768), (1920, 1080)])
def test_report_labels_clear_viewport_controls(tmp_path: Path, width: int, height: int) -> None:
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    title = "Amber Reach Comparison Reference!"
    report_path = _generated_report(
        tmp_path,
        third_source=True,
        metadata=TmdbMetadata(
            tmdb_id=1, title=title, original_title=title, year=2026, media_type="movie"
        ),
    )
    script = _viewer_input_script(
        f"const width = {width}; const height = {height};"
        + r"""
        await command('Emulation.setDeviceMetricsOverride', {
            width, height, deviceScaleFactor: 1, mobile: false,
        });
        assert.deepEqual(await evaluate('[innerWidth, innerHeight]'), [width, height]);
        const bar = await evaluate(`(() => {
            document.querySelector('[data-mode=slider]').click();
            const toolbar = document.querySelector('.rv-controls');
            const title = toolbar.querySelector('.rv-title');
            const boxes = [...toolbar.querySelectorAll(
                '.rv-title, .rv-frame-controls, .rv-mode-controls, .rv-context-zone, .rv-bar-actions'
            )].map(node => node.getBoundingClientRect());
            return {
                sourceCount: document.getElementById('left-select').options.length,
                titleLength: title.title.length,
                singleRow: Math.max(...boxes.map(box => box.top)) < Math.min(...boxes.map(box => box.bottom)),
            };
        })()`);
        assert.equal(bar.sourceCount, 3);
        assert.equal(bar.titleLength, 40);
        if (width >= 1280) assert.ok(bar.singleRow, JSON.stringify(bar));
        if (width <= 768) {
            const rows = await evaluate(`['.rv-title', '.rv-frame-controls', '.rv-mode-controls', '.rv-context-zone', '.rv-bar-actions'].map(selector => document.querySelector(selector).getBoundingClientRect().top)`);
            assert.deepEqual(rows, [...rows].sort((a, b) => a - b));
            await evaluate(`ReportViewer.setMode('slider'); document.getElementById('frame-select').focus()`);
            for (const selector of ['[data-mode=slider]', '#left-select', '#btn-swap-clips', '#right-select', '#btn-inspector', '#btn-info', '#btn-help']) {
                await command('Input.dispatchKeyEvent', {type: 'keyDown', key: 'Tab', code: 'Tab'});
                await command('Input.dispatchKeyEvent', {type: 'keyUp', key: 'Tab', code: 'Tab'});
                assert.equal(await evaluate(`document.activeElement.matches('${selector}')`), true, selector);
            }
            const metadata = await evaluate(`(() => {
                const label = document.querySelector('#label-left .rv-stage-label-meta');
                return {width: label.clientWidth, contentWidth: label.scrollWidth,
                    overflow: getComputedStyle(label).overflow,
                    ellipsis: getComputedStyle(label).textOverflow};
            })()`);
            assert.ok(metadata.width > 0 && metadata.contentWidth > metadata.width);
            assert.equal(metadata.overflow, 'hidden');
            assert.equal(metadata.ellipsis, 'ellipsis');
        }
        await evaluate(`ReportViewer.setMode('slider')`);
        const modes = await evaluate(`(() => {
            const stage = ReportViewer.dom.stage;
            const palette = document.querySelector('.rv-viewport-palette');
            const frameChip = document.querySelector('.rv-stage-overlay-info');
            const sourceChips = [...document.querySelectorAll('.rv-stage-labels .rv-overlay-label')];
            const rect = element => element.getBoundingClientRect().toJSON();
            return ['slider', 'overlay', 'diff', 'blink'].flatMap(mode => {
                document.querySelector('[data-mode="' + mode + '"]').click();
                return ['horizontal', 'vertical'].map(orientation => {
                    ReportViewer.setPaletteOrientation(orientation, { save: false });
                    const direction = getComputedStyle(palette).flexDirection;
                    let blinkSpeedReachable = true;
                    if (mode === 'blink' && direction === 'column') {
                        palette.scrollTop = palette.scrollHeight;
                        const speed = rect(document.getElementById('blink-speed'));
                        const controls = rect(palette);
                        blinkSpeedReachable = speed.height > 0
                            && speed.top >= controls.top && speed.bottom <= controls.bottom;
                        palette.scrollTop = 0;
                    }
                    return {
                        mode, orientation, direction, blinkSpeedReachable,
                        frame: rect(frameChip), controls: rect(palette),
                        chips: sourceChips.map(rect).filter(chip => chip.height > 0),
                        stage: rect(stage),
                    };
                });
            });
        })()`);
        const inset = width <= 768 ? 8 : 12;
        const disjoint = (a, b) => !b.height || (
            a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top
        );
        const near = (edge, limit) => edge <= limit && limit - edge <= 16;
        for (const entry of modes) {
            const {mode, direction, chips, frame, controls, stage} = entry;
            const message = JSON.stringify(entry);
            assert.equal(chips.length, mode === 'overlay' ? 1 : 2, message);
            assert.ok(controls.height > 0 && controls.top >= stage.top, message);
            assert.ok(entry.blinkSpeedReachable, message);
            assert.ok(frame.height > 0 || width <= 992, message);
            const [left, right] = chips;
            assert.ok(Math.abs(left.left - stage.left - inset) <= 1, message);
            const lowerEdge = frame.height > 0 ? frame.top : stage.bottom - inset;
            const chipRowEdge = direction === 'column' ? lowerEdge : Math.min(lowerEdge, controls.top);
            assert.ok(near(left.bottom, chipRowEdge), message);
            if (right) {
                const rightEdge = direction === 'column' ? controls.left : stage.right - inset;
                assert.ok(near(right.right, rightEdge) && near(right.bottom, chipRowEdge), message);
                assert.ok(disjoint(left, right), message);
            }
            for (const chip of chips) {
                assert.ok(chip.top >= stage.top, message);
                assert.ok(disjoint(chip, controls) && disjoint(chip, frame), message);
            }
        }
        await evaluate("document.querySelector('[data-mode=grid]').click()");
        const gridLayouts = `(() => {
            const palette = document.querySelector('.rv-viewport-palette');
            const frameChip = document.querySelector('.rv-stage-overlay-info');
            const select = document.getElementById('frame-select');
            const rect = element => element.getBoundingClientRect().toJSON();
            return ['horizontal', 'vertical'].map(orientation => {
                ReportViewer.setPaletteOrientation(orientation, { save: false });
                return {
                    direction: getComputedStyle(palette).flexDirection,
                    controls: rect(palette), frame: rect(frameChip),
                    frameVisible: getComputedStyle(frameChip).visibility === 'visible',
                    chipText: frameChip.textContent.trim().replace(/\\s+/g, ' '),
                    selectedText: select.selectedOptions[0].textContent.trim(),
                    select: rect(select), stage: rect(ReportViewer.dom.stage),
                    footers: [...document.querySelectorAll('.rv-grid-label')].map(rect),
                    expectedFooters: innerWidth <= 768 ? 1 : 3,
                };
            });
        })()`;
        for (const layout of await evaluate(gridLayouts)) {
            const {direction, controls, frame, footers, expectedFooters} = layout;
            const message = JSON.stringify(layout);
            assert.equal(frame.height, 0, message);
            assert.ok(layout.select.height > 0, message);
            assert.ok(controls.height > 0, message);
            assert.equal(footers.length, expectedFooters, message);
            for (const footer of footers) {
                assert.ok(footer.height > 0, message);
                assert.ok(direction === 'row'
                    ? footer.bottom <= controls.top
                    : footer.right <= controls.left, message);
            }
        }

        const fullscreen = await command('Runtime.evaluate', {
            expression: "document.body.requestFullscreen().then(() => 'entered', error => String(error))",
            awaitPromise: true, userGesture: true, returnByValue: true,
        });
        assert.equal(fullscreen.exceptionDetails, undefined);
        const nativeFullscreen = await evaluate('document.fullscreenElement === document.body');
        if (!nativeFullscreen) {
            // Exercise the production fullscreen CSS in hosts that deny fullscreen entry.
            await evaluate(`(() => {
                for (const sheet of document.querySelectorAll('style')) {
                    sheet.textContent = sheet.textContent.replaceAll('body:fullscreen', 'body[data-test-fullscreen]');
                }
                document.body.dataset.testFullscreen = '';
            })()`);
        }
        for (const layout of await evaluate(gridLayouts)) {
            const {controls, frame, footers, stage, expectedFooters} = layout;
            const message = JSON.stringify(layout);
            assert.equal(layout.select.height, 0, message);
            assert.ok(frame.height > 0 && layout.frameVisible, message);
            assert.ok(layout.chipText && layout.chipText === layout.selectedText, message);
            assert.ok(frame.top >= stage.top && frame.bottom <= stage.bottom, message);
            assert.ok(frame.left >= stage.left && frame.right <= stage.right, message);
            assert.ok(controls.height > 0 && disjoint(frame, controls), message);
            assert.equal(footers.length, expectedFooters, message);
            for (const footer of footers) {
                assert.ok(footer.height > 0 && disjoint(footer, controls) && disjoint(footer, frame), message);
            }
        }

"""
    )
    completed = _run_browser_input(browser, report_path, tmp_path / "chrome-stage-chips", script)
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.integration
@pytest.mark.parametrize(("source_width", "window_width"), [(1920, 1024), (3840, 640)])
def test_report_actual_pixels_fit_and_diff_lens_share_coordinates(
    tmp_path: Path, source_width: int, window_width: int
) -> None:
    from PIL import Image, ImageDraw

    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    report_path = _generated_report(tmp_path)
    for name, width in [("reference", source_width), ("encode", source_width // 2)]:
        image = Image.new("RGB", (width, width * 9 // 16), "black")
        ImageDraw.Draw(image).rectangle((int(width * 0.5125), 0, width, image.height), fill="white")
        image.save(tmp_path / "screenshots" / name / "10.png")
    script = _viewer_input_script(
        r"""
        await command('Emulation.setDeviceMetricsOverride', {
            width: WINDOW_WIDTH, height: 768, deviceScaleFactor: 1, mobile: false,
        });
        async function until(expression, message) {
            for (let attempt = 0; attempt < 100; attempt += 1) {
                if (await evaluate(expression)) return;
                await pause();
            }
            assert.fail(message);
        }
        await until(`(() => {
            const viewer = ReportViewer;
            const frame = viewer.currentFrame();
            const leftSource = new URL(frame.images[viewer.state.leftClipIdx].src, document.baseURI).href;
            const rightSource = new URL(frame.images[viewer.state.rightClipIdx].src, document.baseURI).href;
            const loaded = (image, source, width) => image.complete
                && image.currentSrc === source && image.naturalWidth === width && image.naturalHeight > 0;
            return loaded(viewer.dom.leftImg, leftSource, SOURCE_WIDTH)
                && loaded(viewer.dom.sizerImg, leftSource, SOURCE_WIDTH)
                && loaded(viewer.dom.rightImg, rightSource, SOURCE_WIDTH / 2);
        })()`, 'main and sizing images did not load their current sources');
        const proof = await evaluate(`(() => {
            const viewer = ReportViewer;
            viewer.viewport.setFitMode('actual');
            const actualWidth = viewer.dom.leftImg.getBoundingClientRect().width;
            viewer.viewport.setFitMode('width');
            const fitZoom = viewer.state.zoom;
            const fitWidth = viewer.dom.leftImg.getBoundingClientRect().width;
            viewer.viewport.zoomAtPoint(320, 300, 1.1);
            const zoomed = viewer.state.zoom;
            viewer.viewport.setFitMode('actual');
            viewer.lens.setEnabled(true);
            return {actualWidth, fitZoom, fitWidth, zoomed, stageWidth: viewer.dom.stage.clientWidth};
        })()`);
        proof.cases = [];
        for (const offset of [0, 1]) {
            await evaluate(`ReportViewer.viewport.setManualAlignment(${offset}, 0); ReportViewer.lens.refresh()`);
            await until(`(() => {
                const loaded = (slot, source) => {
                    const image = document.querySelector('[data-lens-image="' + slot + '"]');
                    const rect = image.getBoundingClientRect();
                    return !image.hidden && image.complete && image.currentSrc === source
                        && image.naturalWidth > 0 && image.naturalHeight > 0
                        && rect.width > 0 && rect.height > 0;
                };
                return loaded('active', ReportViewer.dom.leftImg.currentSrc)
                    && loaded('difference', ReportViewer.dom.rightImg.currentSrc);
            })()`, 'Diff Lens clones did not become visible for their current sources');
            proof.cases.push(await evaluate(`(() => {
                const left = ReportViewer.dom.leftImg.getBoundingClientRect();
                const right = ReportViewer.dom.rightImg.getBoundingClientRect();
                const active = document.querySelector('[data-lens-image="active"]').getBoundingClientRect();
                const difference = document.querySelector('[data-lens-image="difference"]').getBoundingClientRect();
                return {
                    offset: ${offset},
                    mainSeparation: right.left + right.width * 0.5125 - left.left - left.width * 0.5125,
                    lensSeparation: difference.left + difference.width * 0.5125 - active.left - active.width * 0.5125,
                    lensWidth: active.width,
                };
            })()`));
        }
        console.log(JSON.stringify(proof));
""".replace("WINDOW_WIDTH", str(window_width)).replace("SOURCE_WIDTH", str(source_width))
    )
    completed = _run_browser_input(browser, report_path, tmp_path / "chrome-coordinates", script)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    proof = json.loads(completed.stdout)
    for case in proof["cases"]:
        assert case["mainSeparation"] == pytest.approx(case["offset"], abs=0.1), case
        assert case["lensSeparation"] == pytest.approx(case["offset"] * 4, abs=0.1), case
        assert case["lensWidth"] == source_width * 4, case
    assert proof["actualWidth"] == source_width, proof
    assert proof["fitWidth"] == pytest.approx(proof["stageWidth"], abs=1), proof
    if source_width == 3840:
        assert proof["fitZoom"] < 0.25, proof
    assert proof["zoomed"] > proof["fitZoom"], proof


@pytest.mark.integration
def test_grid_to_single_preserves_pan_for_destination_image_size(tmp_path: Path) -> None:
    from PIL import Image

    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    report_path = _generated_report(tmp_path)
    for name, size in [("reference", (1920, 1080)), ("encode", (1080, 1920))]:
        Image.new("RGB", size).save(tmp_path / "screenshots" / name / "10.png")
    script = _viewer_input_script(
        r"""
        await command('Emulation.setDeviceMetricsOverride', {
            width: 1280, height: 768, deviceScaleFactor: 1, mobile: false,
        });
        await evaluate('document.querySelector(\'[data-mode="overlay"]\').click()');
        await waitFor(
            'ReportViewer.dom.sizerImg.complete && ReportViewer.dom.sizerImg.naturalWidth === 1920',
            'reference Single image did not load',
        );
        await evaluate('document.querySelector(\'[data-mode="grid"]\').click()');
        await waitFor(
            `document.querySelector('.rv-grid-image[data-clip-index="1"]')?.naturalHeight === 1920`,
            'portrait Grid image did not load',
        );
        const reportFile = require('node:url').fileURLToPath(report);
        const portrait = path.join(path.dirname(reportFile), 'screenshots', 'encode', '10.png');
        const body = (await fs.readFile(portrait)).toString('base64');
        const destination = 'https://frame-compare-fixture.invalid/portrait.png';
        const held = [];
        let phase = 'hold';
        const respond = requestId => phase === 'fail'
            ? command('Fetch.failRequest', { requestId, errorReason: 'Failed' })
            : command('Fetch.fulfillRequest', {
                requestId, responseCode: 200,
                responseHeaders: [{ name: 'Content-Type', value: 'image/png' }], body,
            });
        socket.addEventListener('message', event => {
            const { method, params } = JSON.parse(event.data);
            if (method !== 'Fetch.requestPaused') return;
            if (phase === 'hold') held.push(params.requestId);
            else void respond(params.requestId);
        });
        await command('Fetch.enable', { patterns: [{ urlPattern: destination }] });
        const savedViewport = async () => evaluate(`(() => {
            const { mode, panX, panY, overlaysHidden } = JSON.parse(
                localStorage.getItem(ReportViewer.state.storageKey),
            );
            return { mode, panX, panY, overlaysHidden };
        })()`);
        await evaluate(`(() => {
            document.querySelector('.rv-grid-cell[data-clip-index="1"]').focus();
            ReportViewer.viewport.setZoom(4);
            ReportViewer.viewport.setPan(0.2, 0.1);
            // Use a fresh URL so the browser cannot reuse the already loaded Grid image.
            ReportViewer.currentFrame().images[1].src = ${JSON.stringify(destination)};
            document.querySelector('[data-mode="overlay"]').click();
        })()`);
        for (let attempt = 0; !held.length && attempt < 100; attempt += 1) await pause();
        assert.ok(held.length, 'destination image request was not intercepted');
        assert.equal(await evaluate('ReportViewer.state.mode'), 'overlay');
        assert.equal(await evaluate('ReportViewer.dom.sizerImg.complete'), false);
        assert.equal((await savedViewport()).overlaysHidden, false);

        phase = 'fail';
        await Promise.all(held.map(respond));
        await waitFor(
            "ReportViewer.dom.leftLayer.dataset.status === 'error' && ReportViewer.dom.sizerImg.complete",
            'failed destination did not expose the retry state',
        );
        await evaluate("document.getElementById('btn-overlays').click()");
        assert.equal(
            (await savedViewport()).overlaysHidden, true,
            'source label preference was not saved while the destination was unavailable',
        );

        // Keep the same destination unavailable in the reloaded report.
        const html = await fs.readFile(reportFile, 'utf8');
        assert.ok(html.includes('screenshots/encode/10.png'));
        await fs.writeFile(reportFile, html.replace('screenshots/encode/10.png', destination));
        await evaluate('globalThis.beforeReload = true');
        await command('Page.reload', { ignoreCache: true });
        await waitFor(
            "!globalThis.beforeReload && typeof ReportViewer !== 'undefined' && Boolean(ReportViewer.gridView)",
            'viewer did not initialize after reload',
        );
        assert.equal(await evaluate(
            "document.querySelector('[data-mode=overlay]').getAttribute('aria-checked')"
        ), 'true', 'reload did not restore the selected Single mode');
        await waitFor(
            "ReportViewer.dom.leftLayer.dataset.status === 'error' && ReportViewer.dom.sizerImg.complete",
            'reloaded destination did not expose the retry state',
        );
        assert.deepEqual(await savedViewport(), {
            mode: 'overlay', panX: 0, panY: 0, overlaysHidden: true,
        });

        phase = 'recover';
        await evaluate(`(() => {
            ReportViewer.dom.sizerImg.addEventListener('load', () => {
                globalThis.retrySizerLoaded = true;
            }, { once: true });
            document.querySelector('[data-empty-state] button').click();
        })()`);
        await waitFor(
            `globalThis.retrySizerLoaded && ReportViewer.dom.sizerImg.naturalWidth === 1080
                && ReportViewer.dom.leftLayer.dataset.status === 'ready'`,
            'portrait Single image did not load on retry',
        );
        assert.deepEqual(await savedViewport(), {
            mode: 'overlay', panX: 216, panY: 192, overlaysHidden: true,
        });
        const pan = await evaluate(`(() => {
            const { canvas } = ReportViewer.dom;
            const style = getComputedStyle(canvas);
            return {
                x: parseFloat(style.getPropertyValue('--pan-x')),
                y: parseFloat(style.getPropertyValue('--pan-y')),
            };
        })()`);
        console.log(JSON.stringify(pan));
"""
    )
    completed = _run_browser_input(browser, report_path, tmp_path / "chrome-grid-to-single", script)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert json.loads(completed.stdout) == pytest.approx({"x": 216, "y": 192})


@pytest.mark.integration
def test_report_restores_custom_zoom_and_pan_after_reload(tmp_path: Path) -> None:
    from PIL import Image

    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    report_path = _generated_report(tmp_path)
    for name in ("reference", "encode"):
        Image.new("RGB", (960, 540)).save(tmp_path / "screenshots" / name / "10.png")
    script = _viewer_input_script(
        r"""
        const ready = `typeof ReportViewer !== 'undefined' && ReportViewer.dom?.leftImg?.naturalWidth === 960
            && ReportViewer.dom.rightImg.naturalWidth === 960 && ReportViewer.dom.sizerImg.naturalWidth === 960`;
        await waitFor(ready, 'report images did not load');
        await evaluate(`(() => {
            const range = ReportViewer.dom.zoomRange;
            range.value = '2';
            range.dispatchEvent(new Event('input'));
            ReportViewer.viewport.setPan(-173, -125);
        })()`);
        await command('Page.enable');
        const beforeReload = await evaluate('performance.timeOrigin');
        await command('Page.reload');
        await waitFor(
            `performance.timeOrigin !== ${beforeReload} && (${ready})`,
            'new report document did not load its images after reloading',
        );
        const restored = await evaluate(`(() => {
            const {dom, state} = ReportViewer;
            const stage = dom.stage.getBoundingClientRect();
            const image = dom.leftImg.getBoundingClientRect();
            return {
                fitMode: state.fitMode,
                width: image.width,
                range: dom.zoomRange.value,
                readout: dom.zoomVal.textContent,
                panX: image.left + image.width / 2 - stage.left - stage.width / 2,
                panY: image.top + image.height / 2 - stage.top - stage.height / 2,
            };
        })()`);
        assert.deepEqual(restored, {
            fitMode: 'custom', width: 1920, range: '2', readout: '200%', panX: -173, panY: -125,
        });
"""
    )
    completed = _run_browser_input(browser, report_path, tmp_path / "chrome-reload", script)
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.integration
def test_report_can_pan_to_bottom_of_taller_right_image_at_actual_size(tmp_path: Path) -> None:
    from PIL import Image

    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    report_path = _generated_report(tmp_path)
    left = Image.new("RGB", (1920, 800))
    right = Image.new("RGB", (1920, 1080))
    left.save(tmp_path / "screenshots/reference/10.png")
    right.save(tmp_path / "screenshots/encode/10.png")
    script = _viewer_input_script(
        r"""
        await command('Emulation.setDeviceMetricsOverride', {
            width: 1024, height: 768, deviceScaleFactor: 2, mobile: false,
        });
        await waitFor(`ReportViewer.dom.leftImg.naturalHeight === 800
            && ReportViewer.dom.sizerImg.naturalHeight === 800
            && ReportViewer.dom.rightImg.naturalHeight === 1080`, 'unequal images did not load');
        const geometry = await evaluate(`(() => {
            const {dom, viewport} = ReportViewer;
            viewport.setFitMode('actual');
            viewport.setManualAlignment(0, 45);
            viewport.setPan(0, -10000);
            const stage = dom.stage.getBoundingClientRect();
            const left = dom.leftImg.getBoundingClientRect();
            const right = dom.rightImg.getBoundingClientRect();
            viewport.setManualAlignment(0, 0);
            const resetBottom = dom.rightImg.getBoundingClientRect().bottom;
            return {
                width: left.width, height: right.height, stageBottom: stage.bottom,
                rightBottom: right.bottom, resetBottom,
            };
        })()`);
        assert.equal(geometry.width, 1920, 'actual size uses the base CSS width');
        assert.equal(geometry.height, 1080);
        assert.ok(Math.abs(geometry.rightBottom - geometry.stageBottom) < 1, JSON.stringify(geometry));
        assert.ok(Math.abs(geometry.resetBottom - geometry.stageBottom) < 1, JSON.stringify(geometry));
"""
    )
    completed = _run_browser_input(browser, report_path, tmp_path / "chrome-pan", script)
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.integration
def test_report_fit_recalculates_for_filmstrip_and_inspector(tmp_path: Path) -> None:
    from PIL import Image

    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    report_path = _generated_report(tmp_path)
    for name in ("reference", "encode"):
        Image.new("RGB", (960, 540)).save(tmp_path / "screenshots" / name / "10.png")
    script = _viewer_input_script(
        r"""
        await command('Emulation.setDeviceMetricsOverride', {
            width: 1280, height: 768, deviceScaleFactor: 1, mobile: false,
        });
        await waitFor(`ReportViewer.dom.leftImg.naturalWidth === 960
            && ReportViewer.dom.sizerImg.naturalWidth === 960`, 'base images did not load');
        const height = await evaluate(`(() => {
            document.querySelector('[data-fit="height"]').click();
            const height = ReportViewer.dom.stage.getBoundingClientRect().height;
            document.getElementById('btn-filmstrip-toggle').click();
            return height;
        })()`);
        await waitFor(`(() => {
            const {stage, leftImg} = ReportViewer.dom;
            const height = stage.getBoundingClientRect().height;
            return height > ${height} && Math.abs(leftImg.getBoundingClientRect().height - height) < 1;
        })()`, 'fit height did not follow the stage after collapsing the filmstrip');
        const width = await evaluate(`(() => {
            ReportViewer.viewport.setFitMode('width');
            const width = ReportViewer.dom.stage.getBoundingClientRect().width;
            document.getElementById('btn-inspector').click();
            return width;
        })()`);
        await waitFor(`(() => {
            const {stage, leftImg} = ReportViewer.dom;
            const width = stage.getBoundingClientRect().width;
            return width < ${width} - 10 && Math.abs(leftImg.getBoundingClientRect().width - width) < 1;
        })()`, 'fit width did not follow the stage after opening the Inspector');
"""
    )
    completed = _run_browser_input(browser, report_path, tmp_path / "chrome-stage-size", script)
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.integration
@pytest.mark.parametrize("long_caption", [False, True], ids=["short", "long"])
def test_report_lens_keeps_diff_caption_inside_short_stage(
    tmp_path: Path, long_caption: bool
) -> None:
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    report_path = _generated_report(
        tmp_path,
        comparison_micro="ATV " + "Long source name " * 40 if long_caption else "ATV HDR10",
    )
    script = _viewer_input_script(
        r"""
        await command('Emulation.setDeviceMetricsOverride', {
            width: 1024, height: 440, deviceScaleFactor: 1, mobile: false,
        });
        await waitFor(`ReportViewer.dom.leftImg.naturalWidth > 0
            && ReportViewer.dom.rightImg.naturalWidth > 0`, 'Diff images did not load');
        const bounds = await evaluate(`(() => {
            document.getElementById('btn-lens').click();
            document.querySelector('[data-lens-size="large"]').click();
            document.querySelector('[data-lens-caption="on"]').click();
            const lens = document.getElementById('rv-lens');
            const caption = lens.querySelector('[data-lens-caption-row]');
            const second = lens.querySelector('[data-lens-identity="second"]');
            const stage = ReportViewer.dom.stage.getBoundingClientRect();
            return {
                stageBottom: stage.bottom,
                stageHeight: stage.height,
                lensBottom: lens.getBoundingClientRect().bottom,
                imageHeight: lens.querySelector('.rv-lens-view').getBoundingClientRect().height,
                captionBottom: second.getBoundingClientRect().bottom,
                caption: second.textContent,
                scrollable: caption.scrollHeight > caption.clientHeight,
                tabIndex: caption.tabIndex,
                rightIndex: ReportViewer.state.rightClipIdx,
            };
        })()`);
        assert.match(bounds.caption, /ATV/, 'second Diff source caption is present');
        assert.ok(bounds.imageHeight >= bounds.stageHeight / 2, 'the magnified image remains usable');
        assert.ok(bounds.lensBottom <= bounds.stageBottom - 7, 'the Lens fits inside the stage');
        if (LONG_CAPTION) {
            assert.equal(bounds.scrollable, true);
            assert.equal(bounds.tabIndex, 0);
            assert.equal(await evaluate(`(() => {
                const caption = document.querySelector('[data-lens-caption-row]');
                caption.focus();
                return document.activeElement === caption;
            })()`), true);
            await command('Input.dispatchKeyEvent', {type: 'rawKeyDown', key: 'ArrowDown',
                code: 'ArrowDown', windowsVirtualKeyCode: 40});
            await command('Input.dispatchKeyEvent', {type: 'keyUp', key: 'ArrowDown',
                code: 'ArrowDown', windowsVirtualKeyCode: 40});
            await waitFor(`document.querySelector('[data-lens-caption-row]').scrollTop > 0`,
                'focused caption did not scroll with ArrowDown');
            assert.equal(await evaluate('ReportViewer.state.rightClipIdx'), bounds.rightIndex);
        } else {
            assert.equal(bounds.scrollable, false);
            assert.ok(bounds.captionBottom <= bounds.stageBottom, 'the last caption line fits');
        }
""".replace("LONG_CAPTION", json.dumps(long_caption))
    )
    completed = _run_browser_input(browser, report_path, tmp_path / "chrome-lens-caption", script)
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.integration
def test_fullscreen_help_and_inspector_are_reachable_with_trusted_input(tmp_path: Path) -> None:
    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    report_path = _generated_report(tmp_path)
    script = _viewer_input_script(r"""
        async function click(selector) {
            const point = await evaluate(`(() => {
                const rect = document.querySelector('${selector}').getBoundingClientRect();
                return {x: rect.left + rect.width / 2, y: rect.top + rect.height / 2};
            })()`);
            await command('Input.dispatchMouseEvent', {type: 'mousePressed', button: 'left', clickCount: 1, ...point});
            await command('Input.dispatchMouseEvent', {type: 'mouseReleased', button: 'left', clickCount: 1, ...point});
        }
        async function key(key, code, text = '') {
            await command('Input.dispatchKeyEvent', {type: 'keyDown', key, code, text});
            await command('Input.dispatchKeyEvent', {type: 'keyUp', key, code});
            await pause();
        }
        async function until(expression) {
            for (let attempt = 0; attempt < 30; attempt += 1) {
                if (await evaluate(expression)) return;
                await pause();
            }
            assert.fail(expression);
        }
        const hit = selector => `(() => {
            const element = document.querySelector('${selector}');
            const rect = element.getBoundingClientRect();
            return document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2) === element;
        })()`;
        await command('Emulation.setDeviceMetricsOverride', {
            width: 1366, height: 1000, deviceScaleFactor: 1, mobile: false,
        });
        // The initial Diff loading message blocks pointer input to the palette.
        await until(hit('#btn-fullscreen'));
        await click('#btn-fullscreen');
        await until('Boolean(document.fullscreenElement)');
        assert.equal(await evaluate("getComputedStyle(document.querySelector('.rv-controls')).display"), 'none');
        assert.equal(await evaluate("getComputedStyle(document.querySelector('.rv-bottom-panel')).display"), 'none');
        assert.equal(await evaluate('ReportViewer.dom.stage.getBoundingClientRect().height === innerHeight'), true);
        await until('document.activeElement === ReportViewer.dom.stage');
        await key('?', 'Slash', '?');
        await until("ReportViewer.isHelpModalOpen()");
        assert.equal(await evaluate(hit('#btn-close-help')), true, 'Help close button is behind fullscreen');
        await click('#btn-close-help');
        assert.equal(await evaluate('document.fullscreenElement.contains(document.activeElement)'), true);
        assert.equal(await evaluate('document.activeElement === ReportViewer.dom.stage'), true);
        await key('I', 'KeyI', 'I');
        await until('ReportViewer.inspector.isVisible()');
        await until(hit('#btn-inspector-close'));
        await key('Escape', 'Escape');
        await until('document.fullscreenElement === null');
        assert.equal(await evaluate("document.querySelector('#btn-fullscreen').getAttribute('aria-pressed')"), 'false');
        console.log('Fullscreen Help, Inspector, focus and Escape passed');
""")
    result = _run_browser_input(browser, report_path, tmp_path / "chrome-fullscreen", script)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Fullscreen Help, Inspector, focus and Escape passed" in result.stdout


@pytest.mark.integration
def test_empty_report_keeps_information_and_help_available(tmp_path: Path) -> None:
    from tests.services.report_viewer_contracts import script_payload

    from frame_compare.services.report.renderer import build_html

    browser = _browser_executable()
    if browser is None:
        pytest.skip("Chrome/Chromium is unavailable")
    report = _generated_report(tmp_path)
    payload = script_payload(report.read_text(encoding="utf-8"))
    payload.update(clips=[], frames=[], stats={"frame_count": 0, "clip_count": 0})
    report.write_text(build_html(payload), encoding="utf-8")
    script = _viewer_input_script(r"""
        async function click(selector) {
            const point = await evaluate(`(() => {
                const rect = document.querySelector('${selector}').getBoundingClientRect();
                return {x: rect.left + rect.width / 2, y: rect.top + rect.height / 2};
            })()`);
            await command('Input.dispatchMouseEvent', {type: 'mousePressed', button: 'left', clickCount: 1, ...point});
            await command('Input.dispatchMouseEvent', {type: 'mouseReleased', button: 'left', clickCount: 1, ...point});
        }
        await click('#btn-info');
        const empty = await evaluate(`(() => {
            const info = document.getElementById('btn-info');
            const entries = Object.fromEntries([...document.querySelectorAll('#info-modal dt')]
                .map(term => [term.textContent, term.nextElementSibling.textContent]));
            return {infoDisabled: info.disabled, helpDisabled: ReportViewer.dom.btnHelp.disabled,
                frameDisabled: ReportViewer.dom.frameSelect.disabled,
                offsetDisabled: ReportViewer.dom.alignX.disabled,
                inspectorDisabled: ReportViewer.dom.btnInspectorResetCurrentAlign.disabled,
                infoOpen: ReportViewer.isInfoModalOpen(), entries,
                iso: document.querySelector('#info-modal time').dateTime};
        })()`);
        assert.equal(empty.infoDisabled, false);
        assert.equal(empty.helpDisabled, false);
        assert.equal(empty.frameDisabled, true);
        assert.equal(empty.offsetDisabled, true);
        assert.equal(empty.inspectorDisabled, true);
        assert.equal(empty.infoOpen, true);
        assert.equal(empty.entries.Content, '0 frames · 0 sources');
        assert.ok(empty.entries.Generated && empty.iso.includes('T'));
        await click('#btn-close-info');
        assert.equal(await evaluate('document.activeElement === ReportViewer.dom.btnInfo'), true);
        await click('#btn-help');
        assert.equal(await evaluate('ReportViewer.isHelpModalOpen()'), true);
    """)
    completed = _run_browser_input(browser, report, tmp_path / "chrome-empty", script)
    assert completed.returncode == 0, completed.stdout + completed.stderr
