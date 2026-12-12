"""Native mapper and VSView packing proof for generated preview sessions.

Source loading and overlays are injected. The fast and unavailable cases use
real VSView registration and packing. Each case owns an offscreen child process.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

_NATIVE_PREVIEW = r"""
import json
import subprocess
import sys
import time
import types
from fractions import Fraction
from pathlib import Path
from unittest.mock import MagicMock

try:
    import vapoursynth as vs
except ImportError:
    print("VapourSynth unavailable")
    sys.exit(77)
if isinstance(vs, MagicMock) or hasattr(vs, "_mock_methods"):
    print("VapourSynth mocked")
    sys.exit(77)
from frame_compare.vs.env import ensure_vs_environment, detect_plugins
from frame_compare.vs.tonemap_runtime import probe_libplacebo_runtime
ensure_vs_environment()
mode = sys.argv[1]
check_packing = mode in {"fast", "unavailable"}
if mode in {"quality", "fast", "probe"} and (
    not detect_plugins(vs.core).get("libplacebo") or not probe_libplacebo_runtime()
):
    print("libplacebo/Vulkan unavailable")
    sys.exit(77)

from frame_compare.config.schema import ConfigSchema
from frame_compare.render.prepare import resolve_tonemap_settings
from frame_compare.vs import hdr_probe, source_admission
from frame_compare.vs.props import detect_hdr
from frame_compare.vs.tonemap import apply_tonemap
from frame_compare.vs.types import LibplaceboTonemap
from frame_compare.vsview import session_runtime as runtime
from frame_compare.vsview.session_script import write_vsview_session_script
from frame_compare.vsview.alignment_review_contract import (
    AlignmentReviewOutputCandidate, parse_alignment_review_workspace_metadata,
)

if check_packing:
    from PIL import Image
    from PySide6.QtGui import QColorSpace
    from PySide6.QtWidgets import QApplication
    from vsengine.loops import set_loop
    from vsview.api.output import get_outputs
    from vsview.app.outputs.video import VideoOutput
    from vsview.app.packing import Packer
    from vsview.app.plugins.manager import PluginManager
    from vsview.app.settings import SettingsManager
    from vsview.vsenv import QtEventLoop

    from frame_compare.config.schema_enums import VsScreenshotWriter
    from frame_compare.render.encoders import render_frame_detailed
    from frame_compare.render.types import EncoderSettings, RenderRequest

    app = QApplication([])
    set_loop(QtEventLoop(app))
    SettingsManager(noop=True)
    PluginManager.load()
    deadline = time.monotonic() + 10
    while not PluginManager.loaded:
        assert time.monotonic() < deadline, "VSView plugin loading timed out"
        app.processEvents()
        time.sleep(0.01)
else:
    outputs = []
    def capture_output(clip, index, name, *, hdr, **metadata):
        assert hdr is False
        outputs.append((clip, index, name, metadata))
    vsview_module = types.ModuleType("vsview")
    vsview_module.set_output = capture_output
    sys.modules["vsview"] = vsview_module
root = Path(sys.argv[2])
speed = "fast" if mode == "fast" else "quality"
config = ConfigSchema.model_validate({"color": {"tonemap_speed": speed}})
settings = resolve_tonemap_settings(config)
if mode == "disabled":
    settings = None
core = vs.core
def gray(width, luma):
    return core.std.BlankClip(width=width, height=32, length=1, format=vs.YUV420P16,
                              color=[luma, 32768, 32768], fpsnum=24000, fpsden=1001)

# Keep unique luma by frame. Packing checks also sample an eight-step grayscale ramp.
if check_packing:
    source = core.std.Splice([
        core.std.StackHorizontal([gray(8, 4096 + step * 7000 + n * 500) for step in range(8)])
        for n in range(3)
    ])
else:
    source = core.std.Splice([gray(64, 12000 + n * 5000) for n in range(3)])
source = core.std.SetFrameProps(source, _Transfer=16, _Primaries=9, _Matrix=9,
                                _Range=1, ContentLightLevelMax=1000)
if mode == "sdr":
    source = core.std.SetFrameProps(source, _Transfer=1, _Primaries=1, _Matrix=2)
if mode == "probe":
    source = core.std.RemoveFrameProps(source, props=["_Transfer", "_Primaries", "_Matrix"])
if mode == "unavailable":
    # Keep explicit signals that differ from header/default values on frame 1.
    source = core.std.Splice([
        source[0], source[1].std.SetFrameProps(_Transfer=18, _Matrix=1), source[2],
    ])

ref = root / "ref.mkv"
comparisons = [root / "zeta.mkv", root / "alpha.mkv"]
for path in [ref, *comparisons]:
    path.touch()
# Supply the headers for the injected source clips at the FFprobe boundary.
probes = []
scans = []
def probe_headers(argv, **_kwargs):
    probes.append(Path(argv[-1]))
    stream = {"index": 0, "width": 64, "height": 32, "coded_width": 64, "coded_height": 32}
    if mode == "probe":
        stream.update(color_primaries="bt2020", color_transfer="smpte2084", color_space="bt2020nc")
    if mode == "unavailable":
        stream.update(color_primaries="bt2020", color_transfer="smpte2084")
        if Path(argv[-1]) == ref:
            stream["color_space"] = "bt2020nc"
    payload = {"streams": [stream], "format": {"format_name": "matroska,webm"}}
    return subprocess.CompletedProcess(argv, 0, json.dumps(payload).encode(), b"")
def scan_frames(argv, *, stdout_consumer, **_kwargs):
    scans.append(Path(argv[-1]))
    stdout_consumer(b"frame|stream_index=0|width=64|height=32|"
                    b"crop_top=0|crop_bottom=0|crop_left=0|crop_right=0\n")
    return subprocess.CompletedProcess(argv, 0, b"", b"")
source_admission.resolve_optional_executable = lambda _name: sys.executable
hdr_probe.run_subprocess = probe_headers
source_admission.run_subprocess = scan_frames
clips = {"ref": source, "zeta": core.std.AssumeFPS(source, fpsnum=25, fpsden=1),
         "alpha": core.std.AssumeFPS(source, fpsnum=30, fpsden=1)}
if mode == "unavailable":
    clips["ref"] = core.std.Splice([
        source[0].std.RemoveFrameProps(props=["_Transfer", "_Primaries", "_Matrix"]),
        source[1], source[2],
    ])
    clips["zeta"] = core.std.Splice([
        clips["zeta"][0].std.SetFrameProps(_Transfer=2, _Primaries=2, _Matrix=2),
        clips["zeta"][1], clips["zeta"][2],
    ])
class Loader:
    def LWLibavSource(self, path, **kwargs):
        return clips[Path(path).stem]
runtime.resolve_lwlibavsource = lambda core: Loader()
# Isolate preparation pixels from the independently covered display overlay.
models = []
def overlay(core, clip, model, *, warn):
    models.append(model)
    return clip
runtime.apply_alignment_overlay = overlay
# Observe the real product mapper result; never replace native processing.
import frame_compare.vs.tonemap as tonemap_module
if mode == "unavailable":
    tonemap_module.env.detect_plugins = lambda _core: {"libplacebo": False}
applied = []
def observe_mapper(*args, **kwargs):
    result = apply_tonemap(*args, **kwargs)
    applied.append(result.applied)
    return result
tonemap_module.apply_tonemap = observe_mapper
# Parent snapshots deliberately disagree with original HDR evidence. They may
# supply defaults only for clips that were not mapped.
snapshots = {path.stem: {"_Transfer": 2, "_Primaries": 2, "_Matrix": 2, "_Range": 1}
             for path in [ref, *comparisons]}
if mode == "disabled":
    snapshots = {label: dict(source.get_frame(0).props) for label in snapshots}
audio = {
    key: json.dumps({
        "current_authority": {"origin": "shared_computed_offsets" if offset is not None else "none",
                              "frame_offset": offset},
        "decision_state": None,
        "candidate_offset": None,
        "summary_lines": [],
        "detail_lines": [],
    }) for key, offset in {"ref:zeta": 1, "ref:alpha": None}.items()
}
script = write_vsview_session_script(
    reference=ref, comparisons=comparisons,
    audio_review_by_key=audio, cache_dir=root,
    preview_tonemap=settings, frame_props_by_stem=snapshots,
    scan_frame_geometry=mode == "probe",
)
text = script.read_text(encoding="utf-8")
script_module = types.ModuleType("__vsview__")
script_module.__file__ = str(script)
sys.modules[script_module.__name__] = script_module
exec(compile(text, str(script), "exec"), {"__file__": str(script)})
if check_packing:
    registrations = get_outputs()
    native_outputs = vs.get_outputs()
    outputs = [
        (native_outputs[index].clip, index, meta.name, meta.kwargs)
        for index, meta in registrations.items()
    ]
    assert all(meta.hdr is False for meta in registrations.values())
    # Use the same output preparation and packer as the VSView workspace.
    packer = Packer(8)
    packed_outputs = {}
    for index, registration in registrations.items():
        output = VideoOutput(native_outputs[index], index, packer, registration)
        output.prepare_video(None)
        packed_outputs[index] = output
if mode == "unavailable":
    expected = packer.pack_clip(source)
    for n in range(source.num_frames):
        packed_frame = expected.get_frame(n)
        expected_image = packer.frame_to_qimage(packed_frame)
        for output in packed_outputs.values():
            frame = output.prepared_clip.get_frame(n)
            image = packer.frame_to_qimage(frame)
            assert image == expected_image
assert [output[1:3] for output in outputs] == [(0, "Reference"), (1, "Comparison 1"), (2, "Comparison 2")]
workspace = parse_alignment_review_workspace_metadata(tuple(
    AlignmentReviewOutputCandidate(index, clip.num_frames, metadata)
    for clip, index, name, metadata in outputs
))
assert len(models) == 3
if mode in {"quality", "fast", "probe"}:
    assert len(applied) == 3
    for facts in applied:
        assert isinstance(facts.transform, LibplaceboTonemap)
        assert facts.transform.frame_policy == "sequence"
        assert facts.requested == settings
        assert facts.requested.tonemap_speed is settings.tonemap_speed
        assert facts.requested.dynamic_peak_detection is (mode != "fast")
else:
    assert applied == []
assert json.loads(outputs[1][3]["frame_compare_audio_review"])["current_authority"]["frame_offset"] == 1
assert json.loads(outputs[2][3]["frame_compare_audio_review"])["current_authority"]["frame_offset"] is None
assert outputs[1][3]["frame_compare_alignment_key"] == "ref:zeta"
assert outputs[2][3]["frame_compare_alignment_key"] == "ref:alpha"
assert all(output[3]["frame_compare_contract_version"] == 7 for output in outputs)
for clip, index, name, metadata in outputs:
    assert clip.num_frames == 3
    assert clip.fps == Fraction(24000, 1001)
    with clip.get_frame(1) as frame:
        props = dict(frame.props)
    if mode in {"quality", "fast", "probe"}:
        assert props["_Transfer"] == 13, props
        assert props["_Primaries"] == 1, props
        assert props["_Range"] == 1, props
        assert clip.format.id == vs.RGBS
    else:
        assert "transfer" not in metadata and "primaries" not in metadata
        if mode == "unavailable":
            assert (props["_Transfer"], props["_Primaries"], props["_Matrix"]) == (18, 9, 1)
            with clip.get_frame(0) as first:
                assert (first.props["_Transfer"], first.props["_Primaries"], first.props["_Matrix"]) == (16, 9, 9)
        elif mode == "disabled":
            assert (props["_Transfer"], props["_Primaries"], props["_Matrix"]) == (16, 9, 9)
        else:
            assert (props["_Transfer"], props["_Primaries"], props["_Matrix"]) == (1, 1, 1)
        assert clip.format.id == vs.YUV420P16
assert probes == [ref, *comparisons]
assert scans == ([ref, *comparisons] if mode == "probe" else [])
def pixels(clip, n):
    with clip.get_frame(n) as frame:
        return tuple(bytes(frame[p]) for p in range(frame.format.num_planes))
if mode == "unavailable":
    assert all(pixels(clip, n) == pixels(source, n)
               for clip, *_ in outputs for n in range(source.num_frames))
if mode in {"quality", "fast"}:
    with source.get_frame(0) as frame:
        _, metadata = detect_hdr(dict(frame.props))
    expected = apply_tonemap(source, settings, metadata, still_image=False)
    assert isinstance(expected.applied.transform, LibplaceboTonemap)
    assert expected.applied.transform.frame_policy == "sequence"
    assert expected.applied.requested.dynamic_peak_detection is (mode == "quality")
    actual = [pixels(outputs[0][0], n) for n in range(3)]
    assert actual == [pixels(expected.clip, n) for n in range(3)]
    assert len(set(actual)) == 3
    if check_packing:
        stills = apply_tonemap(source, settings, metadata, still_image=True)
        assert isinstance(stills.applied.transform, LibplaceboTonemap)
        assert stills.applied.transform.frame_policy == "shared_stateless"
        assert actual == [pixels(stills.clip, n) for n in range(3)]
if mode == "fast":
    screenshot = root / "sample.png"
    for n in range(source.num_frames):
        render_frame_detailed(RenderRequest(
            clip=stills.clip, diagnostic_source=source, frame_number=n,
            output_path=screenshot, overlay=None,
            encoder_settings=EncoderSettings(vs_writer=VsScreenshotWriter.PILLOW),
        ))
        with Image.open(screenshot) as rgb8:
            for index, output in packed_outputs.items():
                frame = output.prepared_clip.get_frame(n)
                image = packer.frame_to_qimage(frame)
                for x in range(4, source.width, 8):
                    preview_rgb = image.pixelColor(x, 0).getRgb()[:3]
                    screenshot_rgb = rgb8.getpixel((x, 0))
                    assert max(abs(a - b) for a, b in zip(preview_rgb, screenshot_rgb)) <= 1, (
                        mode, index, n, x, preview_rgb, screenshot_rgb
                    )
                assert image.colorSpace() == QColorSpace(QColorSpace.NamedColorSpace.SRgb)
print("OK")
"""


@pytest.mark.vs_required
@pytest.mark.parametrize("mode", ["quality", "fast", "unavailable", "sdr", "disabled", "probe"])
def test_generated_session_native_preview(mode: str, tmp_path: Path) -> None:
    if mode in {"fast", "unavailable"} and importlib.util.find_spec("vsview") is None:
        pytest.skip("VSView unavailable for native preview packing")
    result = subprocess.run(
        [sys.executable, "-c", _NATIVE_PREVIEW, mode, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True,
        text=True,
        errors="replace",
        timeout=90,
        check=False,
    )
    details = f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    if result.returncode == 77:
        if os.environ.get("FRAME_COMPARE_REQUIRE_LIBPLACEBO") == "1":
            pytest.fail(f"Native preview runtime is required.\n{details}")
        pytest.skip(f"Native preview runtime unavailable.\n{details}")
    assert result.returncode == 0, details
    assert result.stdout.strip().endswith("OK"), details
    if mode == "unavailable":
        assert "VSView display assumptions" in result.stderr
        assert result.stderr.casefold().count("untonemapped hdr") == 3
        assert "libplacebo" in result.stderr
