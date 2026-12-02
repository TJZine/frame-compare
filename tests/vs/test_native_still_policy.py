"""Experimental native-still identity, routing and safety-cache boundaries."""

from __future__ import annotations

import hashlib
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest
import vapoursynth as vs

from frame_compare.config.schema_enums import TonemapSpeed
from frame_compare.vs import tonemap, tonemap_libplacebo, tonemap_runtime
from frame_compare.vs.errors import TonemapError
from frame_compare.vs.types import (
    HDRMetadata,
    LibplaceboTonemap,
    TonemapFallbackCause,
    TonemapResult,
    TonemapSettings,
)


def _reviewed_plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    binary = tmp_path / "libvs_placebo.dll"
    binary.write_bytes(b"reviewed-test-build")
    monkeypatch.setattr(
        tonemap_runtime,
        "EXPERIMENTAL_NATIVE_STILL_BUILD",
        replace(
            tonemap_runtime.EXPERIMENTAL_NATIVE_STILL_BUILD,
            sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        ),
    )
    plugin = SimpleNamespace(
        identifier="com.vs.placebo", namespace="placebo", plugin_path=str(binary)
    )
    function = Mock(return_value=SimpleNamespace(result="native"))
    function.plugin = plugin
    function.signature = "clip:vnode;independent:int:opt;"
    return SimpleNamespace(placebo=SimpleNamespace(Tonemap=function))


def _rgb48() -> SimpleNamespace:
    return SimpleNamespace(
        width=64,
        height=32,
        format=SimpleNamespace(
            id=vs.RGB48,
            color_family=vs.RGB,
            sample_type=vs.INTEGER,
            bits_per_sample=16,
            num_planes=3,
            subsampling_w=0,
            subsampling_h=0,
        ),
    )


@pytest.mark.parametrize("value", ["0", "true", "yes", " 1", "1 ", "secret-value"])
def test_invalid_native_still_opt_in_is_typed_and_does_not_echo_value(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("FRAME_COMPARE_EXPERIMENTAL_NATIVE_STILLS", value)
    with pytest.raises(TonemapError) as error:
        tonemap_runtime.experimental_native_stills_enabled()
    assert error.value.code == "FC-4003"
    assert error.value.hint and "Unset" in error.value.hint
    assert value not in error.value.context.message


def test_native_still_opt_in_is_default_off_and_rechecked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FRAME_COMPARE_EXPERIMENTAL_NATIVE_STILLS", raising=False)
    assert not tonemap_runtime.experimental_native_stills_enabled()
    monkeypatch.setenv("FRAME_COMPARE_EXPERIMENTAL_NATIVE_STILLS", "1")
    assert tonemap_runtime.experimental_native_stills_enabled()
    monkeypatch.setenv("FRAME_COMPARE_EXPERIMENTAL_NATIVE_STILLS", "")
    assert not tonemap_runtime.experimental_native_stills_enabled()


@pytest.mark.parametrize(
    "violation",
    [
        "old_signature",
        "substring_signature",
        "forced_id",
        "forced_namespace",
        "unknown_binary",
        "missing_path",
        "relative_path",
        "missing_function_plugin",
    ],
)
def test_native_still_capability_requires_bound_identity_and_reviewed_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, violation: str
) -> None:
    core = _reviewed_plugin(tmp_path, monkeypatch)
    assert tonemap_runtime.experimental_native_still_plugin(core) is not None
    function = core.placebo.Tonemap
    if violation == "old_signature":
        function.signature = "clip:vnode;"
    elif violation == "substring_signature":
        function.signature = "clip:vnode;not_independent:int:opt;"
    elif violation == "forced_id":
        function.plugin.identifier = "experiment.followup"
    elif violation == "forced_namespace":
        function.plugin.namespace = "followup"
    elif violation == "unknown_binary":
        Path(function.plugin.plugin_path).write_bytes(b"unreviewed")
    elif violation == "missing_path":
        function.plugin.plugin_path = str(tmp_path / "absent.dll")
    elif violation == "relative_path":
        function.plugin.plugin_path = "libvs_placebo.dll"
    else:
        function.plugin = None
    assert tonemap_runtime.experimental_native_still_plugin(core) is None


@pytest.mark.parametrize(
    "case",
    [
        "off",
        "old_plugin",
        "hlg",
        "native_dovi",
        "unknown_csp",
        "hdr_destination",
        "el_none",
        "variable_format",
        "variable_size",
        "float",
        "subsampled",
        "admitted_rpu",
    ],
)
def test_still_routing_preserves_supported_fresh_path_and_native_kwargs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    core = _reviewed_plugin(tmp_path, monkeypatch)
    monkeypatch.setenv("FRAME_COMPARE_EXPERIMENTAL_NATIVE_STILLS", "1")
    verified_identity = tonemap_runtime.experimental_native_still_plugin(core)
    clip = _rgb48()
    kwargs: dict[str, object] = {
        "src_csp": 1,
        "dst_csp": 0,
        "metadata": 0,
        "use_dovi": 1,
        "smoothing_period": 45.0,
        "contrast_recovery": 0.3,
    }
    unchanged = dict(kwargs)
    if case == "off":
        monkeypatch.delenv("FRAME_COMPARE_EXPERIMENTAL_NATIVE_STILLS")
    elif case == "old_plugin":
        core.placebo.Tonemap.signature = "clip:vnode;"
    elif case == "hlg":
        kwargs["src_csp"] = 2
    elif case == "native_dovi":
        kwargs["src_csp"] = 3
    elif case == "unknown_csp":
        kwargs.pop("src_csp")
    elif case == "hdr_destination":
        kwargs["dst_csp"] = 1
    elif case == "el_none":
        kwargs["dovi_el"] = None
    elif case == "variable_format":
        clip.format = None
    elif case == "variable_size":
        clip.width = 0
    elif case == "float":
        clip.format.sample_type = vs.FLOAT
    elif case == "subsampled":
        clip.format.subsampling_w = 1
    original_kwargs = dict(kwargs)
    legacy = Mock(return_value=SimpleNamespace(result="fresh"))
    monkeypatch.setattr(tonemap_libplacebo, "_independent_frame_tonemap", legacy)
    result = tonemap_libplacebo._still_frame_tonemap(
        cast("vs.VideoNode", clip),
        cast("vs.Core", core),
        kwargs,
        verified_identity=verified_identity,
    )
    assert kwargs == original_kwargs
    if case == "admitted_rpu":
        assert result is core.placebo.Tonemap.return_value
        core.placebo.Tonemap.assert_called_once_with(clip, **unchanged, independent=1)
        legacy.assert_not_called()
    else:
        assert result is legacy.return_value
        legacy.assert_called_once_with(clip, core, original_kwargs)
        core.placebo.Tonemap.assert_not_called()


def test_native_constructor_failure_is_not_retried_as_fresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = _reviewed_plugin(tmp_path, monkeypatch)
    core.placebo.Tonemap.side_effect = RuntimeError("native constructor")
    monkeypatch.setenv("FRAME_COMPARE_EXPERIMENTAL_NATIVE_STILLS", "1")
    legacy = Mock()
    monkeypatch.setattr(tonemap_libplacebo, "_independent_frame_tonemap", legacy)
    with pytest.raises(RuntimeError, match="native constructor"):
        tonemap_libplacebo._still_frame_tonemap(
            cast("vs.VideoNode", _rgb48()),
            cast("vs.Core", core),
            {"src_csp": 1, "dst_csp": 0},
            verified_identity=tonemap_runtime.experimental_native_still_plugin(core),
        )
    assert core.placebo.Tonemap.call_count == 1
    legacy.assert_not_called()


def test_fast_still_bypasses_experimental_native_still_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clip = Mock()
    clip.format.bits_per_sample = 16
    clip.format.color_family = vs.RGB
    clip.get_frame.return_value.props = {"_Transfer": 16, "_Primaries": 9}
    clip.std.SetFrameProps.return_value = clip
    clip.std.Expr.return_value = clip
    clip.std.RemoveFrameProps.return_value = clip
    clip.resize.Point.return_value = clip
    core = SimpleNamespace(placebo=SimpleNamespace(Tonemap=Mock(return_value=clip)))
    still_gate = Mock(side_effect=AssertionError("fast mode entered native still gate"))
    monkeypatch.setattr(tonemap_libplacebo, "_still_frame_tonemap", still_gate)

    result = tonemap_libplacebo.apply_libplacebo(
        clip,
        TonemapSettings(tonemap_speed=TonemapSpeed.FAST, dynamic_peak_detection=False),
        cast("vs.Core", core),
        HDRMetadata(None, 1000, 400, 9, 16, 9),
        still_image=True,
    )

    assert isinstance(result, TonemapResult)
    assert result.applied is not None
    assert isinstance(result.applied.transform, LibplaceboTonemap)
    assert result.applied.transform.frame_policy == "shared_stateless"
    still_gate.assert_not_called()
    core.placebo.Tonemap.assert_called_once()


def test_safety_cache_does_not_authorize_a_different_loaded_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "FRAME_COMPARE_REQUIRE_LIBPLACEBO",
        "FRAME_COMPARE_DISABLE_LIBPLACEBO",
        "FRAME_COMPARE_LIBPLACEBO_PROBE",
    ):
        monkeypatch.delenv(name, raising=False)
    state = tonemap_runtime.LibplaceboRuntimeState()
    first = tonemap_runtime.LibplaceboPluginIdentity("first.dll", "a" * 64)
    second = tonemap_runtime.LibplaceboPluginIdentity("second.dll", "a" * 64)
    probe = Mock(side_effect=[True, False, True])
    assert tonemap_runtime.libplacebo_runtime_usable(state, probe, plugin_identity=first)
    assert tonemap_runtime.libplacebo_runtime_usable(state, probe, plugin_identity=first)
    assert not tonemap_runtime.libplacebo_runtime_usable(state, probe, plugin_identity=second)
    assert tonemap_runtime.libplacebo_runtime_usable(state, probe)
    assert probe.call_count == 3


def test_concurrent_safety_probes_publish_their_own_identity() -> None:
    state = tonemap_runtime.LibplaceboRuntimeState()
    first = tonemap_runtime.LibplaceboPluginIdentity("first.dll", "a" * 64)
    second = tonemap_runtime.LibplaceboPluginIdentity("second.dll", "b" * 64)
    first_started = Event()
    both_started = Barrier(2)
    second_published = Event()

    def first_probe() -> bool:
        first_started.set()
        both_started.wait(timeout=5)
        assert second_published.wait(timeout=5)
        return True

    def second_probe() -> bool:
        both_started.wait(timeout=5)
        return False

    cached_probe = tonemap_runtime.cached_libplacebo_runtime_probe
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(cached_probe, state, first_probe, plugin_identity=first)
        assert first_started.wait(timeout=5)
        try:
            other = pool.submit(cached_probe, state, second_probe, plugin_identity=second)
            assert other.result(timeout=5) is False
        finally:
            second_published.set()
        assert pending.result(timeout=5) is True

    assert not cached_probe(state, lambda: False, plugin_identity=second)


@pytest.mark.parametrize("receipt_case", ["matching", "wrong_hash", "wrong_path"])
@pytest.mark.parametrize(
    ("frame_policy", "override"),
    [
        pytest.param("sequence", False, id="sequence"),
        pytest.param("shared_stateless", False, id="fast-still"),
        pytest.param("independent_frames", False, id="quality-still"),
        pytest.param("independent_frames", True, id="quality-still-override"),
    ],
)
def test_experimental_backend_admission_uses_identity_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    receipt_case: str,
    frame_policy: str,
    override: bool,
) -> None:
    core = _reviewed_plugin(tmp_path, monkeypatch)
    identity = tonemap_runtime.experimental_native_still_plugin(core)
    assert identity is not None
    receipt = {"path": identity.path, "sha256": identity.sha256}
    if receipt_case == "wrong_hash":
        receipt["sha256"] = "b" * 64
    elif receipt_case == "wrong_path":
        receipt["path"] = str(tmp_path / "stock.dll")

    def run_child(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        stdout = json.dumps(receipt).encode() if "plugin_sha256" in argv[-1] else b""
        return subprocess.CompletedProcess(argv, 0, stdout, b"")

    child = Mock(side_effect=run_child)
    monkeypatch.setattr(tonemap_runtime, "run_subprocess", child)
    monkeypatch.setenv("FRAME_COMPARE_EXPERIMENTAL_NATIVE_STILLS", "1")
    for name in (
        "FRAME_COMPARE_REQUIRE_LIBPLACEBO",
        "FRAME_COMPARE_DISABLE_LIBPLACEBO",
        "FRAME_COMPARE_LIBPLACEBO_PROBE",
    ):
        monkeypatch.delenv(name, raising=False)
    if override:
        monkeypatch.setenv("FRAME_COMPARE_REQUIRE_LIBPLACEBO", "1")
    monkeypatch.setattr(
        tonemap, "_LIBPLACEBO_RUNTIME_STATE", tonemap_runtime.LibplaceboRuntimeState()
    )
    monkeypatch.setattr(
        tonemap, "_NATIVE_STILL_RUNTIME_STATE", tonemap_runtime.LibplaceboRuntimeState()
    )
    monkeypatch.setattr(vs, "core", core)
    monkeypatch.setattr(tonemap.env, "detect_plugins", lambda _core: {"libplacebo": True})

    clip = Mock(width=64, height=32, format=_rgb48().format)
    clip.get_frame.return_value.props = {"_Transfer": 16, "_Primaries": 9}
    clip.std.SetFrameProps.return_value = clip
    clip.std.Expr.return_value = clip
    clip.std.RemoveFrameProps.return_value = clip
    clip.resize.Point.return_value = clip
    core.placebo.Tonemap.return_value = clip
    fresh = Mock(return_value=clip)
    monkeypatch.setattr(tonemap_libplacebo, "_independent_frame_tonemap", fresh)
    fallback = Mock(return_value=TonemapResult(clip, None))
    monkeypatch.setattr(tonemap.tonemap_fallback, "fallback_tonemap", fallback)

    fast = frame_policy == "shared_stateless"
    settings = TonemapSettings(
        tonemap_speed=TonemapSpeed.FAST if fast else TonemapSpeed.QUALITY,
        dynamic_peak_detection=not fast,
    )
    result = tonemap.apply_tonemap(clip, settings, still_image=frame_policy != "sequence")

    if not override and receipt_case != "matching":
        assert result is fallback.return_value
        fallback.assert_called_once_with(
            clip, settings, None, cause=TonemapFallbackCause.RUNTIME_UNUSABLE
        )
        core.placebo.Tonemap.assert_not_called()
        fresh.assert_not_called()
    elif receipt_case == "matching":
        assert result.applied is not None
        assert isinstance(result.applied.transform, LibplaceboTonemap)
        assert result.applied.transform.frame_policy == frame_policy
        core.placebo.Tonemap.assert_called_once()
        assert core.placebo.Tonemap.call_args.kwargs.get("independent") == (
            1 if frame_policy == "independent_frames" else None
        )
        fallback.assert_not_called()
        fresh.assert_not_called()
    else:
        assert result.applied is not None
        assert isinstance(result.applied.transform, LibplaceboTonemap)
        core.placebo.Tonemap.assert_not_called()
        fresh.assert_called_once()
        fallback.assert_not_called()
    child.assert_called_once()
    assert "plugin_sha256" in child.call_args.args[0][-1]


@pytest.mark.parametrize(
    "receipt_case", ["matching", "missing", "wrong_hash", "wrong_path", "nonobject"]
)
def test_experimental_safety_child_must_confirm_loaded_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, receipt_case: str
) -> None:
    identity = tonemap_runtime.LibplaceboPluginIdentity(str(tmp_path / "selected.dll"), "a" * 64)
    receipt: object = {"path": identity.path, "sha256": identity.sha256}
    if receipt_case == "wrong_hash":
        receipt = {"path": identity.path, "sha256": "b" * 64}
    elif receipt_case == "wrong_path":
        receipt = {"path": str(tmp_path / "stock.dll"), "sha256": identity.sha256}
    elif receipt_case == "nonobject":
        receipt = []
    stdout = "" if receipt_case == "missing" else json.dumps(receipt)
    child = Mock(return_value=subprocess.CompletedProcess([], 0, stdout.encode(), b""))
    monkeypatch.setattr(tonemap_runtime, "run_subprocess", child)
    assert tonemap_runtime.probe_libplacebo_runtime(plugin_identity=identity) is (
        receipt_case == "matching"
    )
    script = child.call_args.args[0][-1]
    assert "plugin.identifier" in script and "function.signature.split" in script
    compile(script, "probe", "exec")
