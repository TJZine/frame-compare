"""Windows filesystem transaction proof, without downloads or the host installation."""

from __future__ import annotations

import base64
import ctypes
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from ._helpers import (
    get_user_path,
    normalized_powershell_output,
    set_user_path,
    write_bundle_identity,
)


def _run(
    pwsh: str, command: str, root: Path, **environment: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [pwsh, "-NoProfile", "-Command", command],
        cwd=root,
        env=os.environ | {"LOCALAPPDATA": str(root / "appdata"), "NO_COLOR": "1"} | environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _initialize_builder_fixture_repo(root: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is required for the builder source commit lookup")
    subprocess.run(
        ["git", "init", "--quiet", str(root)], check=True, capture_output=True, timeout=30
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "--allow-empty",
            "-m",
            "fixture",
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )


@pytest.mark.parametrize(
    "scenario",
    [
        "occupied",
        "partial",
        "root",
        "repo",
        "ancestor",
        "cwd",
        "cache-parent",
        "cache-child",
        "manifest",
        "malformed",
        "missing",
        "destination",
        "destination-absolute",
        "destination-traversal",
        "destination-normalized-root",
        "manifest-version",
        "fingerprints",
        "reserved-failure",
    ],
)
def test_builder_preserves_existing_state(
    pwsh: str, tmp_path: Path, repo_root: Path, scenario: str
) -> None:
    owner = tmp_path / "repo/tools/windows_portable"
    owner.mkdir(parents=True)
    for name in (
        "build_portable.ps1",
        "version_utils.ps1",
        "path_safety.ps1",
        "portable_launchers.ps1",
        "manifest.schema.json",
    ):
        shutil.copyfile(repo_root / "tools/windows_portable" / name, owner / name)
    manifest = json.loads(
        (repo_root / "tools/windows_portable/manifest.windows-x64.json").read_text()
    )
    manifest_path = owner / "manifest.json"
    out = tmp_path / "repo/dist/new"
    cache = tmp_path / "cache"
    if scenario in {"occupied", "partial"}:
        out.mkdir(parents=True)
        (out / "sentinel").write_bytes(b"existing user data\x00")
    elif scenario == "root":
        out = Path(tmp_path.anchor)
    elif scenario == "repo":
        out = tmp_path / "repo"
    elif scenario == "ancestor":
        out = tmp_path
    elif scenario == "cwd":
        out = tmp_path / "working"
        out.mkdir()
    elif scenario == "cache-parent":
        cache = out / "cache"
    elif scenario == "cache-child":
        out = cache / "out"
    elif scenario == "manifest":
        out = owner / "out"
    elif scenario == "destination":
        manifest["artifacts"][0]["install"]["destination"] = "."
    elif scenario.startswith("destination-"):
        manifest["artifacts"][0]["install"]["destination"] = {
            "destination-absolute": str(tmp_path / "outside"),
            "destination-traversal": "../escape",
            "destination-normalized-root": "sub/..",
        }[scenario]
    elif scenario == "manifest-version":
        manifest["manifest_version"] = 2
    elif scenario == "fingerprints":
        del manifest["bundle"]["runtime_fingerprints"]
    elif scenario == "reserved-failure":
        _initialize_builder_fixture_repo(tmp_path / "repo")
        cache.mkdir()
        (cache / "sentinel").write_bytes(b"existing cache data")
    manifest_path.write_text("{" if scenario == "malformed" else json.dumps(manifest))
    if scenario == "missing":
        manifest_path.unlink()
    # Execute the real Main with only the expensive download boundary failing.
    script = owner / "build_portable.ps1"
    source = script.read_text()
    source = (
        source.rsplit("Main", 1)[0]
        + r"""
function uv { $global:LASTEXITCODE = 0; return 'fixture python' }
function Initialize-PortableRuntime {
  param($BundleRoot)
  Set-Content -LiteralPath (Join-Path $BundleRoot 'partial-runtime.txt') -Value 'partial download'
  throw "injected download failure"
}
Main
"""
    )
    script.write_text(source)
    before = _snapshot(tmp_path)
    result = _run(
        pwsh,
        "& $env:BUILD -ManifestPath $env:MANIFEST -OutDir $env:OUT -CacheDir $env:CACHE -RepoRoot $env:REPO",
        tmp_path,
        BUILD=str(script),
        MANIFEST=str(manifest_path),
        OUT=str(out),
        CACHE=str(cache),
        REPO=str(tmp_path / "repo"),
    )
    assert result.returncode != 0, result.stdout + result.stderr
    assert _snapshot(tmp_path) == before
    if scenario == "reserved-failure":
        assert "injected download failure" in result.stderr
        assert not out.exists()
    elif scenario == "manifest-version":
        assert "Unsupported portable manifest version (expected 3)." in result.stderr
    elif scenario in {"occupied", "partial"}:
        assert str(out) in result.stderr


def _activation_helper(script: Path) -> Path:
    return script.with_name("portable_activation.ps1")


def _inject(path: Path, anchor: str, replacement: str) -> None:
    source = path.read_text(encoding="utf-8")
    assert source.count(anchor) == 1
    path.write_text(source.replace(anchor, replacement), encoding="utf-8")


_REGISTRATION = "      $registrationStarted = $true"
_POINTER_WRITE = "  Write-PortableFile -Path $PointerPath -Bytes $CandidatePointer"
_COMMIT = "      $committed = $true"
_VERSION_LAUNCHER = "Write-Output 'frame-compare 0.1.0'; exit 0"
_RENAME = "          try { [IO.Directory]::Move($folder.Source, $folder.Target) }"
_RENAME_TRIPWIRE = """          [IO.File]::WriteAllText((Join-Path $env:LOCALAPPDATA 'rename-attempted'), $folder.Name)
          throw 'Unexpected user data move'"""
_STOP = "throw [System.Management.Automation.PipelineStoppedException]::new()"


def _interrupt(witness: str) -> str:
    return (
        "[IO.File]::WriteAllText((Join-Path $env:LOCALAPPDATA 'interrupted-at'), "
        f"'{witness}'); {_STOP}"
    )


@pytest.fixture
def source_fixture(tmp_path: Path, repo_root: Path) -> tuple[Path, Path, Path]:
    root = tmp_path / "repo"
    owner = root / "tools/windows_portable"
    owner.mkdir(parents=True)
    for name in ("install-from-source.ps1", "path_safety.ps1", "portable_activation.ps1"):
        shutil.copyfile(repo_root / "tools/windows_portable" / name, owner / name)
    shutil.copyfile(repo_root / "install.ps1", root / "install.ps1")
    (owner / "manifest.windows-x64.json").write_text("{}")
    previous = tmp_path / "previous bundle"
    previous.mkdir()
    write_bundle_identity(previous, version="0.6.1", manifest_version=2)
    for name, payload in {
        "frame-compare.ps1": _VERSION_LAUNCHER,
        "runtime.dll": "runtime",
        "app/src/code.py": "code",
        "config/config.toml": "user config",
        "comparison_videos/x.mkv": "media",
        "generated/run/result": "result",
    }.items():
        path = previous / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload)
    pointer = tmp_path / "appdata/Programs/FrameCompare/state/config.json"
    pointer.parent.mkdir(parents=True)
    pointer.write_text(
        json.dumps(
            {"schema_version": 1, "install_type": "portable_bundle", "bundle_path": str(previous)}
        )
    )
    bin_dir = pointer.parent.parent / "bin"
    bin_dir.mkdir()
    for name in (
        "frame-compare.ps1",
        "frame-compare.cmd",
    ):
        shim = previous / "shim" / name
        shim.parent.mkdir(exist_ok=True)
        shim.write_bytes(f"old {name}".encode())
        (bin_dir / name).write_bytes(shim.read_bytes())
    # Run the actual transaction. Provisioning and the user PATH registry are
    # replaced only in this fixture; the lifecycle tests exercise real PATH.
    activation = owner / "portable_activation.ps1"
    _inject(
        activation,
        "function Get-PortableUserPath() {",
        r"""function Get-PortableUserPath() {
  $path = Join-Path $env:LOCALAPPDATA 'test-user-path'
  $value = 'C:\fixture-path'
  if (Test-Path -LiteralPath $path) { $value = [IO.File]::ReadAllText($path) }
  return [pscustomobject]@{ Value = $value; Kind = [Microsoft.Win32.RegistryValueKind]::String }
}

function Get-RealPortableUserPath() {""",
    )
    _inject(
        activation,
        "function Set-PortableUserPath($State) {",
        """function Set-PortableUserPath($State) {
  [IO.File]::WriteAllText((Join-Path $env:LOCALAPPDATA 'test-user-path'), $State.Value)
}

function Set-RealPortableUserPath($State) {""",
    )
    _inject(
        activation,
        _POINTER_WRITE,
        """  Add-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'activation-events') -Value 'new-shims-written'
  if ($env:FAILURE -eq 'before-pointer') { throw 'activation before pointer' }
"""
        + _POINTER_WRITE
        + """
  Add-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'activation-events') -Value 'new-pointer-written'
  if ($env:FAILURE -eq 'locked-pointer') {
    $global:lockedPointer = [IO.File]::Open($PointerPath, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    throw 'activation locked pointer'
  }
  if ($env:FAILURE -eq 'after-pointer') { throw 'activation after pointer' }
  if ($env:FAILURE -eq 'third-pointer') {
    [IO.File]::WriteAllBytes($PointerPath, [IO.File]::ReadAllBytes($env:THIRD_POINTER))
    throw 'activation superseded by third pointer'
  }""",
    )
    _inject(
        activation,
        _COMMIT,
        """      if ($env:FAILURE -eq 'after-registration') { throw 'activation after registration' }
      if ($env:FAILURE -eq 'marker-cleanup') {
        $global:markerLock = [IO.File]::Open($pendingMigrationPath, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
      }
"""
        + _COMMIT,
    )
    metadata = json.loads((previous / "bundle_info.json").read_text(encoding="utf-8"))
    (owner / "fixture-bundle-info.json").write_text(
        json.dumps(metadata | {"app_version": "0.7.0", "manifest_version": 3})
    )
    (owner / "build_portable.ps1").write_text(r"""
param($ManifestPath, $OutDir, $CacheDir, $RepoRoot)
if ($env:FAILURE -eq 'build') { throw 'injected build failure' }
if (Test-Path -LiteralPath $OutDir) { throw "occupied: $OutDir" }
New-Item -ItemType Directory -Path $OutDir | Out-Null
foreach ($name in @('config', 'comparison_videos', 'shim')) { New-Item -ItemType Directory -Path (Join-Path $OutDir $name) | Out-Null }
if ($env:FAILURE -eq 'occupied-target') { Set-Content -LiteralPath (Join-Path $OutDir 'comparison_videos/unexpected') -Value 'preserve new data' }
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'fixture-bundle-info.json') -Destination (Join-Path $OutDir 'bundle_info.json')
foreach ($leaf in @('python/python.exe', 'app/src/frame_compare/__init__.py')) {
  $path = Join-Path $OutDir $leaf
  [IO.Directory]::CreateDirectory((Split-Path -Parent $path)) | Out-Null
  [IO.File]::WriteAllText($path, 'fixture layout')
}
Set-Content -LiteralPath (Join-Path $OutDir 'frame-compare.ps1') -Value "Write-Output 'frame-compare 0.1.0'; exit 0"
foreach ($name in @('portable_activation.ps1', 'path_safety.ps1')) {
  Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $OutDir
}
foreach ($name in @('frame-compare.ps1', 'frame-compare.cmd')) {
  Set-Content -LiteralPath (Join-Path $OutDir "shim/$name") -Value "new $name"
}
$global:LASTEXITCODE = 0
""")
    return owner / "install-from-source.ps1", previous, pointer


@pytest.mark.parametrize("managed", ["bin", "state"])
@pytest.mark.parametrize("extended", [False, True], ids=["drive", "extended-drive"])
def test_source_install_refuses_managed_output_before_provisioning(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path], managed: str, extended: bool
) -> None:
    script, previous, pointer = source_fixture
    out = pointer.parent.parent / managed / "fresh-child"
    requested_out = ("\\\\?\\" if extended else "") + str(out)
    old_pointer = pointer.read_bytes()
    before = _snapshot(previous)

    result = _run(
        pwsh,
        "function uv { throw 'Unexpected Python provisioning' }; & $env:INSTALL -OutDir $env:OUT",
        tmp_path,
        INSTALL=str(script),
        OUT=requested_out,
    )

    assert result.returncode != 0
    assert "Bundle must not overlap the Frame Compare install root" in result.stderr
    assert not out.exists()
    assert pointer.read_bytes() == old_pointer
    assert _snapshot(previous) == before


@pytest.mark.parametrize("entrypoint", ["root", "direct"])
@pytest.mark.parametrize("mode", ["provision", "failure", "SkipPythonInstall", "SkipSync"])
def test_source_install_provisions_only_python_before_build(
    pwsh: str,
    tmp_path: Path,
    source_fixture: tuple[Path, Path, Path],
    entrypoint: str,
    mode: str,
) -> None:
    script, previous, pointer = source_fixture
    builder = script.with_name("build_portable.ps1")
    builder.write_text(
        builder.read_text().replace(
            "param($ManifestPath, $OutDir, $CacheDir, $RepoRoot)",
            "param($ManifestPath, $OutDir, $CacheDir, $RepoRoot)\n"
            "Add-Content -LiteralPath $env:EVENTS -Value 'build'",
        )
    )
    events = tmp_path / "provisioning-events"
    old_data = _snapshot(previous)
    old_pointer = pointer.read_bytes()
    old_shims = _snapshot(pointer.parent.parent / "bin")
    installer = script.parents[2] / "install.ps1" if entrypoint == "root" else script
    switch = f" -{mode}" if mode.startswith("Skip") else ""
    result = _run(
        pwsh,
        """
function uv {
  if (($args -join ' ') -ne 'python install 3.13') { throw "Unexpected uv arguments: $args" }
  Add-Content -LiteralPath $env:EVENTS -Value ($args -join ' ')
  $global:LASTEXITCODE = [int]$env:UV_EXIT
}
"""
        + "& $env:INSTALL"
        + switch,
        tmp_path,
        INSTALL=str(installer),
        EVENTS=str(events),
        UV_EXIT="23" if mode == "failure" else "0",
    )
    assert events.is_file(), result.stdout + result.stderr
    recorded = events.read_text(encoding="utf-8-sig").splitlines()
    if mode == "failure":
        assert result.returncode != 0
        assert "uv python install 3.13 failed with exit code 23" in result.stdout + result.stderr
        assert recorded == ["python install 3.13"]
        assert _snapshot(previous) == old_data
        assert pointer.read_bytes() == old_pointer
        assert _snapshot(pointer.parent.parent / "bin") == old_shims
        assert not (script.parents[2] / "dist").exists()
        assert not (tmp_path / "appdata/activation-events").exists()
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        expected = ["build"] if switch else ["python install 3.13", "build"]
        assert recorded == expected
        assert json.loads(pointer.read_text())["bundle_path"] != str(previous)


@pytest.mark.parametrize("switch", ["SkipPythonInstall", "SkipSync"])
def test_source_install_skip_still_requires_builder_python_lookup(
    pwsh: str,
    tmp_path: Path,
    repo_root: Path,
    source_fixture: tuple[Path, Path, Path],
    switch: str,
) -> None:
    script, previous, pointer = source_fixture
    owner = script.parent
    for name in (
        "build_portable.ps1",
        "version_utils.ps1",
        "portable_launchers.ps1",
        "manifest.schema.json",
        "manifest.windows-x64.json",
    ):
        shutil.copyfile(repo_root / "tools/windows_portable" / name, owner / name)
    _initialize_builder_fixture_repo(script.parents[2])
    before = _snapshot(previous)
    pointer_before = pointer.read_bytes()
    shims_before = _snapshot(pointer.parent.parent / "bin")
    events = tmp_path / "lookup-events"
    result = _run(
        pwsh,
        """
function uv {
  if (($args -join ' ') -ne 'python find --system --no-project --no-python-downloads 3.13') {
    throw "Unexpected uv arguments: $args"
  }
  Add-Content -LiteralPath $env:EVENTS -Value ($args -join ' ')
  $global:LASTEXITCODE = 7
  return 'fixture missing Python 3.13'
}
"""
        + f"& $env:INSTALL -{switch}",
        tmp_path,
        INSTALL=str(script),
        EVENTS=str(events),
    )
    assert result.returncode != 0
    assert "find the host Python 3.13 interpreter failed with exit code 7" in (
        result.stdout + result.stderr
    )
    assert events.read_text(encoding="utf-8-sig").splitlines() == [
        "python find --system --no-project --no-python-downloads 3.13"
    ]
    assert _snapshot(previous) == before
    assert pointer.read_bytes() == pointer_before
    assert _snapshot(pointer.parent.parent / "bin") == shims_before
    assert not list((script.parents[2] / "dist").glob("*/bundle_info.json"))
    assert not (tmp_path / "appdata/activation-events").exists()


@pytest.mark.parametrize(
    ("policy", "owned"),
    [("Move", True), ("Leave", True), ("Leave", False)],
    ids=["move", "leave", "leave-unrelated"],
)
def test_source_install_moves_only_documented_data(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path], policy: str, owned: bool
) -> None:
    script, previous, pointer = source_fixture
    if not owned:
        (previous / "bundle_info.json").write_text('{"product": "unrelated"}')
    before = _snapshot(previous)
    result = _run(
        pwsh,
        "function uv {}; & $env:INSTALL -SkipSync -UserData $env:POLICY",
        tmp_path,
        INSTALL=str(script.parents[2] / "install.ps1"),
        POLICY=policy,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    new = Path(json.loads(pointer.read_text())["bundle_path"])
    assert new != previous
    assert new.name.startswith("frame-compare-portable-win-x64-") and new.name.endswith("Z")
    for relative, payload in before.items():
        is_data = relative.split("/")[0] in {"config", "comparison_videos", "generated"}
        assert (new if is_data and policy == "Move" else previous).joinpath(
            relative
        ).read_bytes() == payload
    if policy == "Move":
        assert not (previous / "config").exists()
    else:
        assert _snapshot(previous) == before
        assert not any(
            _snapshot(new / name) for name in ("config", "comparison_videos", "generated")
        )
        assert "older AppData state config" in result.stdout + result.stderr


def _short_path(path: Path) -> str | None:
    short = ctypes.create_unicode_buffer(32768)
    count = ctypes.windll.kernel32.GetShortPathNameW(str(path), short, len(short))
    if 0 < count < len(short) and Path(short.value).parent != path.parent:
        return short.value
    return None


def test_source_install_refuses_to_move_data_while_previous_bundle_is_running(
    pwsh: str,
    tmp_path: Path,
    source_fixture: tuple[Path, Path, Path],
) -> None:
    script, previous, pointer = source_fixture
    ping = previous / "ping.exe"
    shutil.copyfile(Path(os.environ["SYSTEMROOT"]) / "System32/ping.exe", ping)
    before = _snapshot(previous)
    pointer_before = pointer.read_bytes()
    out = script.parents[2] / "dist/new"
    process = subprocess.Popen(
        [str(ping), "-t", "127.0.0.1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        result = _run(
            pwsh,
            "function uv {}; & $env:INSTALL -SkipSync -OutDir $env:OUT",
            tmp_path,
            INSTALL=str(script),
            OUT=str(out),
        )
        assert process.poll() is None
        assert result.returncode != 0
        assert f"process is running from the previous bundle (PID {process.pid}" in (
            result.stdout + result.stderr
        )
        assert _snapshot(previous) == before
        assert pointer.read_bytes() == pointer_before
        assert not (pointer.parent / "source-migration.pending.json").exists()
        assert not (tmp_path / "appdata/activation-events").exists()
    finally:
        process.terminate()
        process.wait(timeout=5)


@pytest.mark.parametrize("interpreter", ["pwsh", "powershell"])
def test_windows_image_containment_normalizes_paths(
    tmp_path: Path, repo_root: Path, interpreter: str
) -> None:
    if os.name != "nt":
        pytest.skip("Windows native path lookup required")
    executable = shutil.which(interpreter)
    if executable is None:
        pytest.skip(f"{interpreter} not available")
    bundle = tmp_path / "existing bundle"
    (bundle / "bin").mkdir(parents=True)
    image = bundle / "ping.exe"
    image.touch()
    alias_image = image
    alias = _short_path(alias_image)
    if alias is None and (installed_pwsh := shutil.which("pwsh")):
        # New 8.3 names can be disabled while existing system aliases still work.
        alias_image = Path(installed_pwsh).resolve()
        alias = _short_path(alias_image)
    neighbor = bundle.with_name(bundle.name + "-neighbor")
    neighbor.mkdir()
    (neighbor / "ping.exe").touch()
    result = _run(
        executable,
        r"""
$ErrorActionPreference = 'Stop'
# Native type as loaded by path_safety.ps1 before path comparison was added.
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class FrameCompareNativeDirectory {
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool CreateDirectory(string path, IntPtr securityAttributes);
}
'@
. $env:PATH_SAFETY
. $env:PATH_SAFETY
$unc = Remove-WindowsExtendedPathPrefix '\\?\unc\SERVER\share\bundle\'
if ($unc -cne '\\SERVER\share\bundle\' -or
    !(Test-PathWithin '\\server\share\bundle\ping.exe' $unc)) {
  throw 'extended UNC directory not recognized'
}
if (!(Test-WindowsImageWithinDirectory $env:EXTENDED_IMAGE $env:BUNDLE)) {
  throw 'extended drive image not recognized'
}
if (!(Test-WindowsImageWithinDirectory $env:LONG_IMAGE ('\\?\' + $env:BUNDLE))) {
  throw 'extended drive directory not recognized'
}
if ($env:SHORT_IMAGE) {
  if (!(Test-WindowsImageWithinDirectory $env:SHORT_IMAGE $env:ALIAS_LONG_DIR)) {
    throw 'short image missed'
  }
  if (!(Test-WindowsImageWithinDirectory $env:ALIAS_LONG_IMAGE $env:SHORT_DIR)) {
    throw 'short bundle missed'
  }
}
if (Test-WindowsImageWithinDirectory $env:NEIGHBOR_IMAGE $env:BUNDLE) {
  throw 'sibling accepted as a descendant'
}
""",
        tmp_path,
        PATH_SAFETY=str(repo_root / "tools/windows_portable/path_safety.ps1"),
        EXTENDED_IMAGE="\\\\?\\" + str(bundle / "bin" / ".." / "ping.exe"),
        BUNDLE=bundle.as_posix().upper() + "/",
        LONG_IMAGE=str(image),
        ALIAS_LONG_IMAGE=str(alias_image),
        ALIAS_LONG_DIR=str(alias_image.parent),
        SHORT_IMAGE=alias or "",
        SHORT_DIR=str(Path(alias).parent) if alias else "",
        NEIGHBOR_IMAGE=str(neighbor / "ping.exe"),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    if alias is None:
        pytest.skip("Extended and sibling checks ran, but no distinct 8.3 alias was found")


@pytest.mark.parametrize(
    "failure",
    [
        "build",
        "before-pointer",
        "after-pointer",
        "after-registration",
        "rename",
        "cross-volume",
        "occupied-target",
    ],
)
def test_source_install_failure_restores_data_and_pointer(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path], failure: str
) -> None:
    script, previous, pointer = source_fixture
    before = _snapshot(previous)
    pointer_before = pointer.read_bytes()
    bin_before = _snapshot(pointer.parent.parent / "bin")
    if failure in {"rename", "cross-volume"}:
        # Inject the filesystem failure at the actual rename, after config moved.
        failing_folder = "config" if failure == "cross-volume" else "comparison_videos"
        injected_error = (
            "throw [ComponentModel.Win32Exception]::new(17, 'injected cross-volume failure')"
            if failure == "cross-volume"
            else "throw 'injected rename failure'"
        )
        _inject(
            _activation_helper(script),
            "[IO.Directory]::Move($folder.Source, $folder.Target)",
            f"if ($folder.Name -eq '{failing_folder}') {{ {injected_error} }}; [IO.Directory]::Move($folder.Source, $folder.Target)",
        )
    elif failure == "occupied-target":
        _inject(_activation_helper(script), _RENAME, _RENAME_TRIPWIRE)
    result = _run(
        pwsh,
        "function uv {}; & $env:INSTALL -SkipSync",
        tmp_path,
        INSTALL=str(script),
        FAILURE=failure,
    )
    assert result.returncode != 0
    expected_boundary = {
        "build": "injected build failure",
        "before-pointer": "activation before pointer",
        "after-pointer": "activation after pointer",
        "after-registration": "activation after registration",
        "rename": "injected rename failure",
        "cross-volume": "injected cross-volume failure",
        "occupied-target": "New user folder is occupied",
    }[failure]
    output = result.stdout + result.stderr
    assert expected_boundary in output
    if failure == "cross-volume":
        assert "-UserData Leave" in output
    if failure == "occupied-target":
        assert not (tmp_path / "appdata/rename-attempted").exists()
        assert not pointer.with_name("source-migration.pending.json").exists()
    assert _snapshot(previous) == before
    assert pointer.read_bytes() == pointer_before
    assert _snapshot(pointer.parent.parent / "bin") == bin_before
    candidates = list((script.parents[2] / "dist").glob("*"))
    assert len(candidates) == (0 if failure == "build" else 1)
    if failure in {"before-pointer", "after-pointer", "after-registration"}:
        events = (tmp_path / "appdata/activation-events").read_text().splitlines()
        assert events == ["new-shims-written"] + (
            [] if failure == "before-pointer" else ["new-pointer-written"]
        )
    assert not (pointer.parent / "config.toml").exists()
    if failure == "after-registration":
        assert (tmp_path / "appdata/test-user-path").read_text() == r"C:\fixture-path"
    for new in candidates:
        assert not list((new / "config").iterdir())
        if failure == "occupied-target":
            occupied = new / "comparison_videos"
            assert str(occupied) in output
            assert (occupied / "unexpected").read_text().strip() == "preserve new data"
        else:
            assert not list((new / "comparison_videos").iterdir())
        assert not (new / "generated").exists()


@pytest.mark.parametrize(
    "pointer_kind",
    [
        "missing",
        "malformed",
        "stale",
        "no-info",
        "unrelated-info",
        "old-schema",
        "wrong-layout",
        "self",
        "nested-child",
        "nested-parent",
        "empty-data",
    ],
)
def test_source_install_pointer_edges(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path], pointer_kind: str
) -> None:
    script, previous, pointer = source_fixture
    out = script.parents[2] / "dist/explicit"
    if pointer_kind == "missing":
        pointer.unlink()
    elif pointer_kind == "malformed":
        pointer.write_text("{")
    elif pointer_kind == "stale":
        registration = json.loads(pointer.read_text())
        registration["bundle_path"] = str(tmp_path / "absent")
        pointer.write_text(json.dumps(registration))
    elif pointer_kind == "no-info":
        (previous / "bundle_info.json").unlink()
    elif pointer_kind == "unrelated-info":
        (previous / "bundle_info.json").write_text('{"product": "unrelated"}')
    elif pointer_kind == "old-schema":
        info = previous / "bundle_info.json"
        metadata = json.loads(info.read_bytes())
        metadata["schema_version"] = 2
        info.write_text(json.dumps(metadata), encoding="utf-8")
    elif pointer_kind == "wrong-layout":
        (previous / "app/src/frame_compare/__init__.py").unlink()
    elif pointer_kind == "self":
        out = previous
    elif pointer_kind == "nested-child":
        out = previous / "new"
    elif pointer_kind == "nested-parent":
        out = tmp_path / "legacy"
        out.mkdir()
        relocated = out / previous.name
        previous.rename(relocated)
        previous = relocated
        registration = json.loads(pointer.read_text())
        registration["bundle_path"] = str(previous)
        pointer.write_text(json.dumps(registration))
    elif pointer_kind == "empty-data":
        for name in ("config", "comparison_videos", "generated"):
            shutil.rmtree(previous / name)
            (previous / name).mkdir()
    before = _snapshot(previous)
    original = pointer.read_bytes() if pointer.exists() else None
    result = _run(
        pwsh,
        "function uv {}; & $env:INSTALL -SkipSync -OutDir $env:OUT",
        tmp_path,
        INSTALL=str(script),
        OUT=str(out),
    )
    if pointer_kind == "malformed":
        assert result.returncode != 0
        assert str(pointer) in result.stderr
        assert pointer.read_bytes() == original
        assert not out.exists()
        assert _snapshot(previous) == before
    elif pointer_kind in {"no-info", "unrelated-info", "old-schema", "wrong-layout"}:
        assert result.returncode != 0
        error = normalized_powershell_output(result.stderr)
        assert "Ambiguous Frame Compare bundle ownership" in error
        assert str(previous) in error
        assert pointer.read_bytes() == original
        assert not out.exists()
        assert _snapshot(previous) == before
    elif pointer_kind in {"nested-child", "nested-parent", "self"}:
        assert result.returncode != 0
        if pointer_kind != "self":
            assert "must not nest" in result.stderr
        # A self pointer is absent for migration, but occupied output still refuses.
        assert _snapshot(previous) == before
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert Path(json.loads(pointer.read_text())["bundle_path"]) == out
        assert _snapshot(previous) == before
        if pointer_kind == "empty-data":
            assert (previous / "config").is_dir()


def test_source_install_refuses_array_wrapped_pointer_before_build_or_migration(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path]
) -> None:
    script, previous, pointer = source_fixture
    wrapped = b"[" + pointer.read_bytes() + b"]"
    pointer.write_bytes(wrapped)
    before = _snapshot(previous)
    out = script.parents[2] / "dist/explicit"

    result = _run(
        pwsh,
        "function uv {}; & $env:INSTALL -SkipSync -OutDir $env:OUT",
        tmp_path,
        INSTALL=str(script),
        OUT=str(out),
    )

    assert result.returncode != 0, result.stdout + result.stderr
    assert "expected a top-level JSON object" in result.stderr
    assert pointer.read_bytes() == wrapped
    assert not (pointer.parent / "source-migration.pending.json").exists()
    assert not out.exists()
    assert _snapshot(previous) == before


def test_source_install_repeat_uses_fresh_default(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path]
) -> None:
    script, previous, pointer = source_fixture
    first = _run(pwsh, "function uv {}; & $env:INSTALL -SkipSync", tmp_path, INSTALL=str(script))
    assert first.returncode == 0, first.stdout + first.stderr
    first_bundle = Path(json.loads(pointer.read_text())["bundle_path"])
    # UTC default names have second precision; move the real clock past that name.
    second = _run(
        pwsh,
        "Start-Sleep -Milliseconds 1100; function uv {}; & $env:INSTALL -SkipSync",
        tmp_path,
        INSTALL=str(script),
    )
    assert second.returncode == 0, second.stdout + second.stderr
    second_bundle = Path(json.loads(pointer.read_text())["bundle_path"])
    assert first_bundle != second_bundle
    assert first_bundle.is_dir() and previous.is_dir()
    assert (second_bundle / "config/config.toml").read_text() == "user config"


@pytest.mark.parametrize("mode", ["capture-head", "supplied-sha", "mismatched-release"])
def test_builder_uses_committed_version_and_empty_workspace(
    pwsh: str, tmp_path: Path, repo_root: Path, mode: str
) -> None:
    """Observe Main's assembled metadata/layout with native/download work stubbed."""
    if shutil.which("git") is None or shutil.which("tar") is None:
        pytest.skip("git and tar required for committed-source fixture")
    root = tmp_path / "repo"
    owner = root / "tools/windows_portable"
    owner.mkdir(parents=True)
    for name in (
        "build_portable.ps1",
        "portable_runtime.py",
        "portable_archive.py",
        "portable_bundle.py",
        "portable_launchers.ps1",
        "version_utils.ps1",
        "path_safety.ps1",
        "manifest.schema.json",
        "manifest.windows-x64.json",
    ):
        shutil.copyfile(repo_root / "tools/windows_portable" / name, owner / name)
    shutil.copytree(repo_root / "tools/windows_portable/licenses", owner / "licenses")
    init = root / "src/frame_compare/__init__.py"
    init.parent.mkdir(parents=True)
    init.write_text('__version__ = "1.2.3"\n')
    (root / "pyproject.toml").write_text(
        '[project]\nname = "frame-compare"\nversion = "1.2.3"\n'
        'requires-python = ">=3.13"\n'
        '[project.scripts]\nframe-compare = "frame_compare.cli.entry:console_main"\n'
        "[project.entry-points.vsview]\n"
        'frame-compare-alignment-review = "frame_compare.vsview.alignment_review_panel"\n'
    )
    (root / "LICENSE").write_text("fixture license")
    script = owner / "build_portable.ps1"
    source = script.read_text().rsplit("Main", 1)[0]
    source += r"""
function uv { $global:LASTEXITCODE = 0; return $env:FIXTURE_PYTHON }
function Initialize-PortableRuntime {
  param($BundleRoot, $CommitSha)
  Set-Content -LiteralPath (Join-Path $BundleRoot 'requirements.lock.txt') -Value $CommitSha
  git -C $env:REPO update-ref HEAD $env:LATER_SHA
}
function Assert-BundleRuntime {}
function Remove-PythonBytecodeCaches {}
function Write-LauncherFiles {}
function Copy-InstallerFiles {}
function Copy-Licenses {}
function Assert-RequiredPySideLicenseMetadata {}
function Write-BundleInventory {
  param($BundleRoot, $CommitSha)
  Set-Content -LiteralPath (Join-Path $BundleRoot 'inventory-sha.txt') -Value $CommitSha
}
Main
"""
    script.write_text(source)
    for arguments in (
        ["init"],
        ["add", "."],
        [
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            "fixture",
        ],
    ):
        subprocess.run(["git", "-C", str(root), *arguments], check=True, capture_output=True)

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(root), *args], text=True, timeout=30
        ).strip()

    captured = git("rev-parse", "HEAD")
    init.write_text('__version__ = "9.9.9"\n')
    git("add", "src")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "later checkout",
    )
    later = git("rev-parse", "HEAD")
    if mode == "capture-head":
        git("update-ref", "HEAD", captured)
    out = root / "dist/new"
    command = "& $env:BUILD -OutDir $env:OUT -CacheDir $env:CACHE -RepoRoot $env:REPO"
    if mode != "capture-head":
        command += " -ExpectedCommitSha $env:CAPTURED_SHA"
    if mode == "mismatched-release":
        assert git("status", "--porcelain", "--untracked-files=all") == ""
        command += " -ReleaseBuild"
    cache = tmp_path / "cache"
    result = _run(
        pwsh,
        command,
        tmp_path,
        BUILD=str(script),
        OUT=str(out),
        CACHE=str(cache),
        REPO=str(root),
        FIXTURE_PYTHON=sys.executable,
        CAPTURED_SHA=captured,
        LATER_SHA=later,
    )
    if mode == "mismatched-release":
        assert result.returncode != 0
        output = result.stdout + result.stderr
        assert "Portable release source commit must match the live checkout" in output
        assert f"expected={captured}" in output
        assert f"actual={later}" in output
        assert not out.exists()
        assert not cache.exists()
        return
    assert result.returncode == 0, result.stdout + result.stderr
    assert git("rev-parse", "HEAD") == later
    assert (out / "requirements.lock.txt").read_text().strip() == captured
    assert (out / "inventory-sha.txt").read_text().strip() == captured
    assert json.loads((out / "bundle_info.json").read_text())["app_version"] == "1.2.3"
    for name in ("config", "comparison_videos"):
        assert (out / name).is_dir()
        assert not list((out / name).iterdir())
    assert not (out / "screenshots").exists()


def test_source_install_reversal_failure_retains_and_reports_locations(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path]
) -> None:
    script, previous, pointer = source_fixture
    pointer_before = pointer.read_bytes()
    _inject(
        _activation_helper(script),
        "[IO.Directory]::Move($folder.Target, $folder.Source)",
        "throw 'injected reversal failure'",
    )
    result = _run(
        pwsh,
        "function uv {}; & $env:INSTALL -SkipSync",
        tmp_path,
        INSTALL=str(script),
        FAILURE="after-pointer",
    )
    assert result.returncode != 0
    assert pointer.read_bytes() == pointer_before
    new = next((script.parents[2] / "dist").iterdir())
    for name in ("config", "comparison_videos", "generated"):
        assert (new / name).is_dir()
        assert not (previous / name).exists()
        assert str(new / name) in result.stdout + result.stderr
        assert str(previous / name) in result.stdout + result.stderr
    assert "Recovery stopped" in result.stdout + result.stderr
    assert "Recovery failed" in result.stderr
    assert "injected reversal failure" in result.stderr
    marker = pointer.with_name("source-migration.pending.json")
    assert Path(json.loads(marker.read_text())["candidate_bundle"]) == new


@pytest.mark.parametrize("failure", ["", "after-pointer"])
def test_source_install_refreshes_pointer_after_build(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path], failure: str
) -> None:
    script, previous, pointer = source_fixture
    activated_during_build = tmp_path / "activated-during-build"
    shutil.copytree(previous, activated_during_build)
    for name in ("config", "comparison_videos", "generated"):
        shutil.rmtree(activated_during_build / name)
    for shim in (activated_during_build / "shim").iterdir():
        shim.write_bytes(b"boundary bundle " + shim.name.encode())
    boundary_bytes = json.dumps(
        {
            "schema_version": 1,
            "install_type": "portable_bundle",
            "bundle_path": str(activated_during_build),
        },
        indent=4,
    ).encode()
    snapshot = tmp_path / "boundary-pointer.json"
    snapshot.write_bytes(boundary_bytes)
    builder = script.parent / "build_portable.ps1"
    builder.write_text(
        builder.read_text()
        + r"""
foreach ($name in @('config', 'comparison_videos', 'generated')) {
  [IO.Directory]::Move((Join-Path $env:ORIGINAL $name), (Join-Path $env:BOUNDARY_BUNDLE $name))
}
$statePointer = Join-Path $env:LOCALAPPDATA 'Programs/FrameCompare/state/config.json'
[IO.File]::WriteAllBytes($statePointer, [IO.File]::ReadAllBytes($env:BOUNDARY_POINTER))
Get-ChildItem -LiteralPath (Join-Path $env:BOUNDARY_BUNDLE 'shim') | ForEach-Object {
  Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $env:LOCALAPPDATA 'Programs/FrameCompare/bin') -Force
}
Write-Host 'build-boundary activation completed'
"""
    )
    result = _run(
        pwsh,
        "function uv {}; & $env:INSTALL -SkipSync",
        tmp_path,
        INSTALL=str(script),
        FAILURE=failure,
        ORIGINAL=str(previous),
        BOUNDARY_BUNDLE=str(activated_during_build),
        BOUNDARY_POINTER=str(snapshot),
    )
    assert "build-boundary activation completed" in result.stdout
    candidates = list((script.parents[2] / "dist").iterdir())
    assert len(candidates) == 1
    candidate = candidates[0]
    if failure:
        assert result.returncode != 0
        assert "activation after pointer" in result.stdout + result.stderr
        assert pointer.read_bytes() == boundary_bytes
        destination = activated_during_build
        assert _snapshot(pointer.parent.parent / "bin") == _snapshot(
            activated_during_build / "shim"
        )
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert Path(json.loads(pointer.read_text())["bundle_path"]) == candidate
        destination = candidate
    for relative, payload in {
        "config/config.toml": "user config",
        "comparison_videos/x.mkv": "media",
        "generated/run/result": "result",
    }.items():
        assert (destination / relative).read_text() == payload
        assert not (previous / relative).exists()
    assert (previous / "runtime.dll").read_text() == "runtime"


@pytest.mark.parametrize(
    "pointer_kind", ["drive-relative", "root-relative", "extended-device", "extended-dot"]
)
def test_source_install_refuses_unsafe_pointer_paths(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path], pointer_kind: str
) -> None:
    script, previous, pointer = source_fixture
    path = str(previous)
    extended = "\\\\?\\"
    malformed = {
        "drive-relative": previous.drive + previous.name,
        "root-relative": path[len(previous.drive) :],
        "extended-device": extended + r"\\server\share\bundle",
        "extended-dot": extended + str(previous.parent / "." / ".." / previous.name),
    }[pointer_kind]
    pointer.write_text(
        json.dumps(
            {"schema_version": 1, "install_type": "portable_bundle", "bundle_path": malformed}
        )
    )
    before = _snapshot(previous)
    result = _run(pwsh, "function uv {}; & $env:INSTALL -SkipSync", tmp_path, INSTALL=str(script))
    assert result.returncode != 0
    assert malformed in result.stderr
    assert _snapshot(previous) == before
    assert json.loads(pointer.read_text())["bundle_path"] == malformed
    assert not (script.parents[2] / "dist").exists()


@pytest.mark.parametrize("interpreter", ["pwsh", "powershell"])
@pytest.mark.parametrize("identity", ["current", "newer", "unrelated"])
def test_zip_install_from_builder_identity(
    pwsh: str,
    tmp_path: Path,
    repo_root: Path,
    source_fixture: tuple[Path, Path, Path],
    interpreter: str,
    identity: str,
) -> None:
    shell = pwsh if interpreter == "pwsh" else shutil.which("powershell")
    assert shell is not None
    script, previous, pointer = source_fixture
    tooling = repo_root / "tools/windows_portable"
    shutil.copyfile(
        repo_root / "src/frame_compare/__init__.py", previous / "app/src/frame_compare/__init__.py"
    )
    (previous / "requirements.lock.txt").write_text("fixture requirements", encoding="utf-8")
    # Run the actual writer and launcher generator without provisioning the runtime.
    build = _run(
        pwsh,
        r"""
$ErrorActionPreference = 'Stop'
$builder = Join-Path $env:TOOLING 'build_portable.ps1'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
  $builder, [ref]$tokens, [ref]$errors
)
if ($errors.Count -ne 0) { throw "Build script failed to parse: $errors" }
foreach ($definition in $ast.FindAll({
  param($node)
  $node -is [System.Management.Automation.Language.FunctionDefinitionAst]
}, $false)) {
  Invoke-Expression $definition.Extent.Text
}
. (Join-Path $env:TOOLING 'version_utils.ps1')
. (Join-Path $env:TOOLING 'portable_launchers.ps1')
$manifest = Get-Content -LiteralPath (Join-Path $env:TOOLING 'manifest.windows-x64.json') -Raw |
  ConvertFrom-Json
$version = Get-AppVersionFromSource (Join-Path $env:PREVIOUS 'app')
Write-BundleInfo -BundleRoot $env:PREVIOUS -AppVersion $version -Manifest $manifest
Write-LauncherFiles -BundleRoot $env:PREVIOUS
""",
        tmp_path,
        TOOLING=str(tooling),
        PREVIOUS=str(previous),
    )
    assert build.returncode == 0, build.stdout + build.stderr

    out = tmp_path / "candidate"
    out.mkdir()
    info = previous / "bundle_info.json"
    shutil.copyfile(info, out / info.name)
    (out / "frame-compare.ps1").write_text(_VERSION_LAUNCHER)
    shutil.copytree(tooling / "shim", out / "shim")
    shutil.copyfile(tooling / "install.ps1", out / "install.ps1")
    for name in ("portable_activation.ps1", "path_safety.ps1"):
        shutil.copyfile(script.with_name(name), out / name)

    policy = "Move"
    if identity == "newer":
        metadata = json.loads(info.read_bytes())
        metadata["schema_version"] += 1
        metadata["manifest_version"] += 1
        info.write_text(json.dumps(metadata), encoding="utf-8")
    elif identity == "unrelated":
        info.write_text('{"product": "unrelated"}', encoding="utf-8")
        policy = "Leave"

    before = _snapshot(previous)
    folders = ("config", "comparison_videos", "generated")
    data = {name: _snapshot(previous / name) for name in folders}
    result = _run(
        shell,
        "& $env:INSTALL -UserData $env:POLICY",
        tmp_path,
        INSTALL=str(out / "install.ps1"),
        POLICY=policy,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert Path(json.loads(pointer.read_bytes())["bundle_path"]) == out
    assert not pointer.with_name("source-migration.pending.json").exists()
    if policy == "Move":
        assert {name: _snapshot(out / name) for name in folders} == data
        assert all(not (previous / name).exists() for name in folders)
        assert _snapshot(previous) == {
            name: payload
            for name, payload in before.items()
            if name.split("/", 1)[0] not in folders
        }
    else:
        assert _snapshot(previous) == before
        assert not any((out / name).exists() for name in folders)


@pytest.mark.parametrize("interpreter", ["pwsh", "powershell"])
def test_extended_drive_pointer_migrates_populated_bundle(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path], interpreter: str
) -> None:
    shell = pwsh if interpreter == "pwsh" else shutil.which("powershell")
    assert shell is not None
    script, previous, pointer = source_fixture
    registration = json.loads(pointer.read_text())
    registration["bundle_path"] = "\\\\?\\" + str(previous)
    pointer.write_text(json.dumps(registration))
    out = tmp_path / "candidate"
    out.mkdir()
    shutil.copyfile(previous / "bundle_info.json", out / "bundle_info.json")
    (out / "frame-compare.ps1").write_text(_VERSION_LAUNCHER)
    shutil.copytree(previous / "shim", out / "shim")
    data = ("config", "comparison_videos", "generated")
    before = {name: _snapshot(previous / name) for name in data}

    result = _run(
        shell,
        r"""
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. $env:HELPER
if ((ConvertTo-PortableBundlePath '\\?\UNC\server\share\bundle') -cne '\\server\share\bundle') {
  throw 'Extended UNC did not normalize to a share path'
}
Invoke-PortableActivation -BundleRoot $env:OUT -StateDirectory (Get-PortableStateDirectory)
""",
        tmp_path,
        HELPER=str(_activation_helper(script)),
        OUT=str(out),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert Path(json.loads(pointer.read_text())["bundle_path"]) == out
    assert {name: _snapshot(out / name) for name in data} == before
    assert all(not (previous / name).exists() for name in data)


def test_source_install_locked_pointer_still_reports_every_recovery_location(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path]
) -> None:
    script, previous, pointer = source_fixture
    result = _run(
        pwsh,
        "function uv {}; & $env:INSTALL -SkipSync",
        tmp_path,
        INSTALL=str(script),
        FAILURE="locked-pointer",
    )
    assert result.returncode != 0
    output = result.stdout + result.stderr
    assert "activation locked pointer" in output
    assert "Recovery failed" in output and "Pointer contents unavailable" in output
    assert str(pointer) in output
    candidates = list((script.parents[2] / "dist").iterdir())
    assert len(candidates) == 1
    candidate = candidates[0]
    assert Path(json.loads(pointer.read_text())["bundle_path"]) == candidate
    marker = pointer.with_name("source-migration.pending.json")
    assert Path(json.loads(marker.read_text())["candidate_bundle"]) == candidate
    for name in ("config", "comparison_videos", "generated"):
        assert str(previous / name) in output and str(candidate / name) in output
        assert (candidate / name).is_dir() and not (previous / name).exists()


def test_source_install_owns_activation_until_recovery_or_commit(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path]
) -> None:
    import time

    script, previous, pointer = source_fixture
    pointer_before = pointer.read_bytes()
    marker = pointer.parent / "source-migration.pending.json"
    _inject(
        _activation_helper(script),
        _REGISTRATION,
        """
if ($env:HOLD_ACTIVATION -eq '1') {
  Set-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'activation-held') -Value 'ready'
  $deadline = [DateTime]::UtcNow.AddSeconds(15)
  while (!(Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA 'activation-release'))) {
    if ([DateTime]::UtcNow -gt $deadline) { throw 'activation hold timed out' }
    Start-Sleep -Milliseconds 50
  }
}
"""
        + _REGISTRATION,
    )
    first_out = script.parents[2] / "dist/first"
    second_out = script.parents[2] / "dist/second"
    environment = os.environ | {
        "LOCALAPPDATA": str(tmp_path / "appdata"),
        "INSTALL": str(script),
        "OUT": str(first_out),
        "HOLD_ACTIVATION": "1",
    }
    first = subprocess.Popen(
        [
            pwsh,
            "-NoProfile",
            "-Command",
            "function uv {}; & $env:INSTALL -SkipSync -OutDir $env:OUT",
        ],
        cwd=tmp_path,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        ready = tmp_path / "appdata/activation-held"
        deadline = time.monotonic() + 10
        while not ready.exists() and first.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ready.exists(), "first installer did not reach the held post-migration boundary"
        assert marker.exists()
        marker_payload = json.loads(marker.read_text())
        assert marker_payload["previous_bundle"] == str(previous)
        assert marker_payload["candidate_bundle"] == str(first_out)
        assert marker_payload["pointer_bytes_base64"] == base64.b64encode(pointer_before).decode()
        assert {
            (folder["name"], Path(folder["source"]), Path(folder["target"]))
            for folder in marker_payload["folders"]
        } == {
            (name, previous / name, first_out / name)
            for name in ("config", "comparison_videos", "generated")
        }
        second = _run(
            pwsh,
            "function uv {}; & $env:INSTALL -SkipSync -OutDir $env:OUT",
            tmp_path,
            INSTALL=str(script),
            OUT=str(second_out),
            HOLD_ACTIVATION="",
        )
        assert second.returncode != 0
        assert "Cannot own source-install activation lock" in second.stdout + second.stderr
        assert Path(json.loads(pointer.read_text())["bundle_path"]) == previous
        assert (first_out / "config/config.toml").read_text() == "user config"
        assert not second_out.exists()
        first.kill()
        stdout, stderr = first.communicate(timeout=10)
        assert first.returncode != 0, stdout + stderr
        assert marker.exists()
        for name in ("config", "comparison_videos", "generated"):
            assert not (previous / name).exists()
            assert (first_out / name).exists()

        retry = _run(
            pwsh,
            "function uv {}; & $env:INSTALL -SkipSync -OutDir $env:OUT",
            tmp_path,
            INSTALL=str(script),
            OUT=str(second_out),
            HOLD_ACTIVATION="",
        )
        assert retry.returncode != 0
        output = retry.stdout + retry.stderr
        assert "pending source migration" in output
        assert "migration was not committed" in output
        assert "Move back manually" in output
        assert str(previous) in output and str(first_out) in output
        for name in ("config", "comparison_videos", "generated"):
            assert str(previous / name) in output and str(first_out / name) in output
        assert not second_out.exists()
        assert pointer.read_bytes() == pointer_before
        assert marker.exists()

        # This is the manual repair the refused retry instructs the user to perform.
        for name in ("config", "comparison_videos", "generated"):
            if (first_out / name).exists():
                (first_out / name).rename(previous / name)
        marker.unlink()

        # An occupied leftover lock file is reusable after its owning handle closes.
        third = _run(
            pwsh,
            "function uv {}; & $env:INSTALL -SkipSync -OutDir $env:OUT",
            tmp_path,
            INSTALL=str(script),
            OUT=str(script.parents[2] / "dist/third"),
            HOLD_ACTIVATION="",
            FAILURE="",
        )
        assert third.returncode == 0, third.stdout + third.stderr
    finally:
        if first.poll() is None:
            first.kill()
        first.communicate(timeout=5)


@pytest.mark.parametrize(
    "boundary",
    [
        "after-commit",
        "after-pointer",
        "before-pointer",
        "before-first-move",
        "before-first-move-shim-mismatch",
        "partial-move",
        "conflicting-target",
        "unrelated-pointer",
        "rewritten-previous-pointer",
        "unreadable-pointer",
    ],
)
def test_source_install_refusal_reports_interrupted_migration_state(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path], boundary: str
) -> None:
    import time

    script, previous, pointer = source_fixture
    pointer_before = pointer.read_bytes()
    marker = pointer.parent / "source-migration.pending.json"
    first_out = script.parents[2] / "dist/first"
    second_out = script.parents[2] / "dist/second"
    candidate_states = {"after-commit", "after-pointer", "unrelated-pointer", "unreadable-pointer"}
    injected_script = _activation_helper(script)
    installed_shim = pointer.parent.parent / "bin/frame-compare.ps1"
    before_pointer = boundary in {"before-pointer", "rewritten-previous-pointer"}
    if before_pointer:
        # The installed legacy shim can differ from the copy in the former bundle.
        installed_shim.write_text(
            "if (($args -join ' ') -ne 'doctor --json') { exit 1 }\n"
            'Write-Output \'{"version":"0.6.1"}\'\n'
        )
    legacy_shim = installed_shim.read_bytes()
    if before_pointer:
        anchor = _POINTER_WRITE
    elif boundary == "after-pointer":
        anchor = (
            "Add-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'activation-events')"
            " -Value 'new-pointer-written'"
        )
    else:
        anchor = _COMMIT if boundary in candidate_states else _RENAME
    condition = "$env:HOLD_ACTIVATION -eq '1'"
    if boundary == "partial-move":
        condition += " -and $folder.Name -eq 'comparison_videos'"
    hold = r"""
if (HOLD_CONDITION) {
  Set-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'activation-held') -Value 'ready'
  $deadline = [DateTime]::UtcNow.AddSeconds(15)
  while (!(Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA 'activation-release'))) {
    if ([DateTime]::UtcNow -gt $deadline) { throw 'migration hold timed out' }
    Start-Sleep -Milliseconds 50
  }
}
""".replace("HOLD_CONDITION", condition)
    source = injected_script.read_text()
    assert source.count(anchor) == 1
    replacement = anchor + hold if boundary in candidate_states else hold + anchor
    injected_script.write_text(source.replace(anchor, replacement, 1))
    environment = os.environ | {
        "LOCALAPPDATA": str(tmp_path / "appdata"),
        "INSTALL": str(script),
        "OUT": str(first_out),
        "HOLD_ACTIVATION": "1",
        "FAILURE": "",
        "NO_COLOR": "1",
    }
    first = subprocess.Popen(
        [
            pwsh,
            "-NoProfile",
            "-Command",
            "function uv {}; & $env:INSTALL -SkipSync -OutDir $env:OUT",
        ],
        cwd=tmp_path,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    sentinels = {
        "config/config.toml": "user config",
        "comparison_videos/x.mkv": "media",
        "generated/run/result": "result",
    }
    try:
        ready = tmp_path / "appdata/activation-held"
        deadline = time.monotonic() + 10
        while not ready.exists() and first.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ready.exists(), f"installer did not reach {boundary}"
        assert marker.exists()
        if boundary == "conflicting-target":
            target = first_out / "config"
            target.mkdir(exist_ok=True)
            (target / "conflicting-user-data").write_text("keep both copies")
        first.kill()
        stdout, stderr = first.communicate(timeout=10)
        assert first.returncode != 0, stdout + stderr
        if boundary in candidate_states:
            assert Path(json.loads(pointer.read_text())["bundle_path"]) == first_out
            for name in ("config", "comparison_videos", "generated"):
                assert not (previous / name).exists()
        else:
            assert pointer.read_bytes() == pointer_before
            if before_pointer:
                assert installed_shim.read_bytes() != legacy_shim
                assert not (previous / "comparison_videos").exists()
            elif boundary == "partial-move":
                # Its empty target was removed just before the paused rename.
                assert not (first_out / "comparison_videos").exists()
            else:
                assert (first_out / "comparison_videos").is_dir()
                assert not list((first_out / "comparison_videos").iterdir())
        for relative, payload in sentinels.items():
            moved = (
                before_pointer
                or boundary in candidate_states
                or (boundary == "partial-move" and relative.startswith("config/"))
            )
            assert ((first_out if moved else previous) / relative).read_text() == payload
        if boundary == "rewritten-previous-pointer":
            pointer.write_bytes(pointer_before + b"\r\n")
        if boundary == "unrelated-pointer":
            unrelated = tmp_path / "unrelated"
            unrelated.mkdir()
            (unrelated / "bundle_info.json").write_text("{}")
            pointer.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "install_type": "portable_bundle",
                        "bundle_path": str(unrelated),
                    }
                )
            )
        if boundary == "before-first-move-shim-mismatch":
            (pointer.parent.parent / "bin/frame-compare.cmd").write_bytes(b"interrupted shim")
        before = _snapshot(tmp_path)
        retry_command = "function uv {}; & $env:INSTALL -SkipSync -OutDir $env:OUT"
        if boundary == "unreadable-pointer":
            # An unreadable pointer may refuse at the earlier containment read.
            retry_command = r"""
$held = [IO.File]::Open($env:POINTER, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
try { & $env:INSTALL -SkipSync -OutDir $env:OUT }
finally { $held.Dispose() }
"""
        retry = _run(
            pwsh,
            retry_command,
            tmp_path,
            INSTALL=str(script),
            OUT=str(second_out),
            POINTER=str(pointer),
            HOLD_ACTIVATION="",
            FAILURE="",
        )

        assert retry.returncode != 0
        output = (retry.stdout + retry.stderr).lower()
        assert "migration completed" not in output
        if boundary not in {"partial-move", "before-pointer"}:
            assert "move back" not in output
        if boundary == "unreadable-pointer":
            assert "readallbytes" in output
            assert "safe to delete" not in output
        else:
            assert "pending source migration" in output
            assert str(marker).lower() in output
        if boundary in {"after-commit", "after-pointer"}:
            assert "active pointer names the candidate" in output
            assert "activation may be incomplete" in output
            assert "keep user data in the candidate" in output
            assert "retain the pending marker" in output
            assert "config.toml" in output and "installed shim" in output and "user path" in output
            assert str(first_out).lower() in output
            assert "safe to delete" not in output
        elif boundary == "before-first-move":
            assert "not committed" in output
            assert "user folders are in place" in output
            assert "already in place" in output
            assert "safe to delete" in output
        elif boundary == "before-first-move-shim-mismatch":
            assert "not committed" in output
            assert "restore and verify the installed launcher shims" in output
            assert "safe to delete" not in output
        elif boundary == "partial-move":
            assert "not committed" in output
            assert (
                f"move back manually: {first_out / 'config'} -> {previous / 'config'}".lower()
                in output
            )
            for name in ("comparison_videos", "generated"):
                assert f"already in place: {previous / name}".lower() in output
                assert f"move back manually: {first_out / name}".lower() not in output
            assert "safe to delete" not in output
        elif boundary in {"conflicting-target", "unrelated-pointer", "rewritten-previous-pointer"}:
            assert "migration state conflict" in output
            assert "-restorepreviousshims" not in output
            assert "safe to delete" not in output
            assert "after restoring the listed folders, delete" not in output
            if boundary == "rewritten-previous-pointer":
                assert "bytes differ from the saved registration" in output
            assert "current pointer value" in output
            assert "do not move anything" in output
            for name in ("config", "comparison_videos", "generated"):
                assert str(previous / name).lower() in output
                assert str(first_out / name).lower() in output
        assert not second_out.exists()
        assert marker.exists()
        assert _snapshot(tmp_path) == before
        if boundary == "before-pointer":
            assert "saved bytes" in output
            assert "safe to delete" not in output
            damaged_shim = installed_shim.read_bytes()
            assert damaged_shim != legacy_shim
            for executable in (pwsh, shutil.which("powershell")):
                if executable is None:
                    continue
                installed_shim.write_bytes(damaged_shim)
                refusal = retry
                if executable != pwsh:
                    refusal = _run(
                        executable,
                        "$ErrorActionPreference = 'Stop'; . $env:HELPER; "
                        "Assert-NoPendingPortableMigration (Get-PortableStateDirectory)",
                        tmp_path,
                        HELPER=str(injected_script),
                    )
                    assert refusal.returncode != 0
                lines = refusal.stdout.splitlines()
                command_index = next(
                    i + 1 for i, line in enumerate(lines) if line.endswith("In PowerShell run:")
                )
                command = lines[command_index].removeprefix("WARNING: ")
                restore = _run(
                    executable,
                    "$ErrorActionPreference = 'Stop'; "
                    "Set-ExecutionPolicy Restricted -Scope Process -Force; "
                    "if ((Get-ExecutionPolicy) -ne 'Restricted') { throw 'Expected Restricted' }; "
                    + command,
                    tmp_path,
                )
                assert restore.returncode == 0, (executable, restore.stdout, restore.stderr)
                assert "Restored and verified the previous installed shims" in restore.stdout
                assert installed_shim.read_bytes() == legacy_shim
            doctor = _run(pwsh, "& $env:SHIM doctor --json", tmp_path, SHIM=str(installed_shim))
            assert doctor.returncode == 0, doctor.stdout + doctor.stderr
            assert json.loads(doctor.stdout) == {"version": "0.6.1"}
            assert marker.exists()
            assert pointer.read_bytes() == pointer_before
            for name in ("config", "comparison_videos", "generated"):
                (first_out / name).rename(previous / name)
            verified = _run(pwsh, retry_command, tmp_path, INSTALL=str(script), OUT=str(second_out))
            assert "It is safe to delete" in verified.stdout
    finally:
        if first.poll() is None:
            first.kill()
        first.communicate(timeout=5)


def test_source_install_keeps_marker_when_a_shim_rolls_back_incompletely(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path]
) -> None:
    script, previous, pointer = source_fixture
    shim = pointer.parent.parent / "bin/frame-compare.cmd"
    data_before = _snapshot(previous)
    pointer_before = pointer.read_bytes()
    failure = "  if ($env:FAILURE -eq 'after-pointer') { throw 'activation after pointer' }"
    _inject(
        _activation_helper(script),
        failure,
        """  if ($env:FAILURE -eq 'after-pointer') {
    [IO.File]::WriteAllText($env:SHIM, 'concurrent shim change')
    throw 'activation after pointer'
  }""",
    )
    result = _run(
        pwsh,
        "function uv {}; & $env:INSTALL -SkipSync",
        tmp_path,
        INSTALL=str(script),
        SHIM=str(shim),
        FAILURE="after-pointer",
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "activation after pointer" in output
    assert "Restore and verify the original installed shim" in " ".join(
        output.replace("|", " ").split()
    ), output
    assert pointer.read_bytes() == pointer_before and _snapshot(previous) == data_before
    assert shim.read_bytes() == b"concurrent shim change"
    assert (pointer.parent / "source-migration.pending.json").is_file()


def test_source_install_marker_cleanup_failure_keeps_successful_activation(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path]
) -> None:
    script, previous, pointer = source_fixture
    previous_files = _snapshot(previous)
    result = _run(
        pwsh,
        "function uv {}; & $env:INSTALL -SkipSync",
        tmp_path,
        INSTALL=str(script),
        FAILURE="marker-cleanup",
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "but the pending migration marker could not be removed" in output
    assert "The new installation is active at" in output
    assert "Recovery stopped" not in output and "Recovery failed" not in output
    assert "Move back" not in output and "Recover these paths" not in output
    candidate = Path(json.loads(pointer.read_text())["bundle_path"])
    assert candidate != previous
    marker = pointer.parent / "source-migration.pending.json"
    record = json.loads(marker.read_text())
    assert Path(record["previous_bundle"]) == previous
    assert Path(record["candidate_bundle"]) == candidate
    for relative, payload in previous_files.items():
        moved = relative.split("/", 1)[0] in {"config", "comparison_videos", "generated"}
        assert ((candidate if moved else previous) / relative).read_bytes() == payload
        if moved:
            assert not (previous / relative).exists()
    assert (
        pointer.parent.parent / "bin/frame-compare.ps1"
    ).read_text().strip() == "new frame-compare.ps1"


def test_source_install_pipeline_stop_reverses_data_and_removes_marker(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path]
) -> None:
    script, previous, pointer = source_fixture
    before = _snapshot(previous)
    pointer_before = pointer.read_bytes()
    _inject(
        _activation_helper(script),
        _REGISTRATION,
        f"      {_interrupt('before-registration')}",
    )
    result = _run(
        pwsh,
        "function uv {}; & $env:INSTALL -SkipSync",
        tmp_path,
        INSTALL=str(script),
    )
    assert result.returncode != 0
    assert (tmp_path / "appdata/interrupted-at").read_text() == "before-registration"
    assert _snapshot(previous) == before
    assert pointer.read_bytes() == pointer_before
    assert not (pointer.parent / "source-migration.pending.json").exists()
    candidate = next((script.parents[2] / "dist").iterdir())
    for name in ("config", "comparison_videos"):
        assert (previous / name).exists()
        assert (candidate / name).is_dir()
        assert not list((candidate / name).iterdir())
    assert not (candidate / "generated").exists()


def test_source_install_pipeline_stop_after_first_rename_restores_planned_folders(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path]
) -> None:
    script, previous, pointer = source_fixture
    before = _snapshot(previous)
    pointer_before = pointer.read_bytes()
    _inject(
        _activation_helper(script),
        _RENAME,
        _RENAME.removesuffix(" }") + f"; {_interrupt('after-first-rename')} }}",
    )
    result = _run(pwsh, "function uv {}; & $env:INSTALL -SkipSync", tmp_path, INSTALL=str(script))
    assert result.returncode != 0
    assert (tmp_path / "appdata/interrupted-at").read_text() == "after-first-rename"
    assert _snapshot(previous) == before
    assert pointer.read_bytes() == pointer_before
    assert not (pointer.parent / "source-migration.pending.json").exists()
    candidate = next((script.parents[2] / "dist").iterdir())
    for name in ("config", "comparison_videos"):
        assert (candidate / name).is_dir()
        assert not list((candidate / name).iterdir())
    assert not (candidate / "generated").exists()


_FOLDER_STATES = ("absent", "empty", "populated")


@pytest.mark.parametrize("source_state", _FOLDER_STATES)
@pytest.mark.parametrize("target_state", _FOLDER_STATES)
def test_source_install_rollback_folder_model(
    pwsh: str,
    tmp_path: Path,
    source_fixture: tuple[Path, Path, Path],
    source_state: str,
    target_state: str,
) -> None:
    script, previous, pointer = source_fixture
    pointer_before = pointer.read_bytes()
    original_config = (previous / "config/config.toml").read_bytes()
    clips = _snapshot(previous / "comparison_videos")
    generated = _snapshot(previous / "generated")
    _inject(
        _activation_helper(script),
        _COMMIT,
        """      $oldConfig = Join-Path $previousBundle 'config'
      $newConfig = Join-Path $BundleRoot 'config'
      if ($env:SOURCE_STATE -ne 'absent') {
        [IO.Directory]::CreateDirectory($oldConfig) | Out-Null
        if ($env:SOURCE_STATE -eq 'populated') {
          [IO.File]::WriteAllText((Join-Path $oldConfig 'config.toml'), 'concurrent edit')
        }
      }
      if ($env:TARGET_STATE -ne 'populated') {
        [IO.File]::Delete((Join-Path $newConfig 'config.toml'))
        if ($env:TARGET_STATE -eq 'absent') { [IO.Directory]::Delete($newConfig) }
      }
      throw 'injected activation failure'""",
    )
    result = _run(
        pwsh,
        "function uv {}; try { & $env:INSTALL -SkipSync } "
        "catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }",
        tmp_path,
        INSTALL=str(script),
        SOURCE_STATE=source_state,
        TARGET_STATE=target_state,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0 and "injected activation failure" in output, output
    assert pointer.read_bytes() == pointer_before
    candidate = next((script.parents[2] / "dist").iterdir())
    marker = pointer.parent / "source-migration.pending.json"

    rename_trace = (("populated", "empty"), ("populated", "absent"), ("absent", "populated"))
    observed = (source_state, target_state)
    if observed in rename_trace:
        assert not marker.exists(), observed
    else:
        assert marker.is_file(), f"Rollback discarded the marker for {observed}"
        assert Path(json.loads(marker.read_text())["candidate_bundle"]) == candidate
        assert "Could not reconcile user folders: config" in output
        assert str(previous / "config") in output and str(candidate / "config") in output

    old_config = previous / "config"
    new_config = candidate / "config"
    assert new_config.is_dir()
    if observed == rename_trace[-1]:
        assert _snapshot(old_config) == {"config.toml": original_config}
        assert not list(new_config.iterdir())
    else:
        assert old_config.is_dir() == (source_state != "absent")
        expected_source = {"config.toml": b"concurrent edit"} if source_state == "populated" else {}
        assert _snapshot(old_config) == expected_source
        if source_state == "empty":
            assert not list(old_config.iterdir())
        expected_target = {"config.toml": original_config} if target_state == "populated" else {}
        assert _snapshot(new_config) == expected_target
        if target_state != "populated":
            assert not list(new_config.iterdir())
    assert _snapshot(previous / "comparison_videos") == clips
    assert _snapshot(previous / "generated") == generated
    assert not list((candidate / "comparison_videos").iterdir())
    assert not (candidate / "generated").exists()


@pytest.mark.parametrize("stop_at", ["before-write", "after-write"])
def test_source_install_pipeline_stop_during_shim_registration(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path], stop_at: str
) -> None:
    script, previous, pointer = source_fixture
    bin_dir = pointer.parent.parent / "bin"
    if stop_at == "after-write":
        (bin_dir / "frame-compare.ps1").unlink()
    bin_before = _snapshot(bin_dir)
    pointer_before = pointer.read_bytes()
    before = _snapshot(previous)
    write = "    Write-PortableFile -Path $shim.Path -Bytes $shim.WrittenBytes"
    stop = f"    {_interrupt(stop_at)}"
    lines = (write, stop) if stop_at == "after-write" else (stop, write)
    _inject(_activation_helper(script), write, "\n".join(lines))

    result = _run(pwsh, "function uv {}; & $env:INSTALL -SkipSync", tmp_path, INSTALL=str(script))

    assert result.returncode != 0
    assert (tmp_path / "appdata/interrupted-at").read_text() == stop_at
    assert "Registration rollback conflict" not in result.stdout + result.stderr
    assert _snapshot(bin_dir) == bin_before
    assert pointer.read_bytes() == pointer_before
    assert not pointer.with_name("config.toml").exists()
    assert not pointer.with_name("source-migration.pending.json").exists()
    assert not (tmp_path / "appdata/activation-events").exists()
    assert _snapshot(previous) == before


@pytest.mark.parametrize("identical", [True, False], ids=["identical-shim", "different-shim"])
@pytest.mark.parametrize("failure", ["", "after-pointer"], ids=["success", "rollback"])
def test_source_install_over_read_only_shim(
    pwsh: str,
    tmp_path: Path,
    source_fixture: tuple[Path, Path, Path],
    failure: str,
    identical: bool,
) -> None:
    script, previous, pointer = source_fixture
    candidate = script.parents[2] / "dist/candidate"
    bin_dir = pointer.parent.parent / "bin"
    shim = bin_dir / "frame-compare.ps1"
    shim_before = shim.read_bytes()
    pointer_before = pointer.read_bytes()
    previous_before = _snapshot(previous)
    bin_before = _snapshot(bin_dir)
    if identical:
        _inject(
            script.with_name("build_portable.ps1"),
            "$global:LASTEXITCODE = 0",
            "[IO.File]::WriteAllBytes((Join-Path $OutDir 'shim/frame-compare.ps1'), "
            "[IO.File]::ReadAllBytes($env:INSTALLED_SHIM))\n"
            "$global:LASTEXITCODE = 0",
        )

    shim.chmod(stat.S_IREAD)
    try:
        result = _run(
            pwsh,
            "function uv {}; & $env:INSTALL -SkipSync -OutDir $env:OUT",
            tmp_path,
            INSTALL=str(script),
            OUT=str(candidate),
            INSTALLED_SHIM=str(shim),
            FAILURE=failure,
        )
        output = result.stdout + result.stderr
        candidate_bytes = (candidate / "shim" / shim.name).read_bytes()
        assert (candidate_bytes == shim_before) == identical
        if identical:
            assert shim.read_bytes() == shim_before
            assert not shim.stat().st_mode & stat.S_IWRITE
        assert not pointer.with_name("source-migration.pending.json").exists(), output

        if failure:
            assert result.returncode != 0
            assert "activation after pointer" in output
            assert _snapshot(previous) == previous_before
            assert pointer.read_bytes() == pointer_before
            assert _snapshot(bin_dir) == bin_before
            assert not shim.stat().st_mode & stat.S_IWRITE
            for name in ("config", "comparison_videos"):
                assert (candidate / name).is_dir()
                assert not list((candidate / name).iterdir())
            assert not (candidate / "generated").exists()
        else:
            assert result.returncode == 0, output
            assert Path(json.loads(pointer.read_text(encoding="utf-8"))["bundle_path"]) == candidate
            for name in ("config", "comparison_videos", "generated"):
                assert not (previous / name).exists()
            assert _snapshot(candidate / "shim") == _snapshot(bin_dir)
            for relative, payload in previous_before.items():
                if relative.split("/", 1)[0] in {"config", "comparison_videos", "generated"}:
                    assert (candidate / relative).read_bytes() == payload
    finally:
        if shim.exists():
            shim.chmod(stat.S_IWRITE)


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("missing-info", "Bundle runtime identity not found"),
        ("nonzero-version", "Bundle launcher version check failed"),
        ("invalid-version-output", "Bundle launcher version check failed"),
        ("slow-version", "Version probe timed out after 5000 ms"),
    ],
)
def test_source_install_rejects_invalid_candidate_before_moving_data(
    pwsh: str,
    tmp_path: Path,
    source_fixture: tuple[Path, Path, Path],
    defect: str,
    message: str,
) -> None:
    script, previous, pointer = source_fixture
    before = _snapshot(previous)
    registration = _snapshot(pointer.parent.parent)
    builder = script.with_name("build_portable.ps1")
    change = {
        "missing-info": "Remove-Item -LiteralPath (Join-Path $OutDir 'bundle_info.json')",
        "nonzero-version": "Set-Content -LiteralPath (Join-Path $OutDir 'frame-compare.ps1') "
        "-Value \"Write-Output 'frame-compare 0.1.0'; exit 1\"",
        "invalid-version-output": "Set-Content -LiteralPath (Join-Path $OutDir 'frame-compare.ps1') "
        "-Value \"Write-Output 'unrecognised'; exit 0\"",
        "slow-version": r"""Set-Content -LiteralPath (Join-Path $OutDir 'frame-compare.ps1') -Value @'
$child = Start-Process -FilePath (Join-Path $PSHOME 'pwsh.exe') -ArgumentList '-NoProfile -Command Start-Sleep -Seconds 45' -WindowStyle Hidden -PassThru
[IO.File]::WriteAllText($env:PROBE_CHILD_PID, [string]$child.Id)
$child.WaitForExit()
'@""",
    }[defect]
    if defect == "slow-version":
        _inject(
            _activation_helper(script), "$versionTimeoutMs = 120000", "$versionTimeoutMs = 5000"
        )
    _inject(_activation_helper(script), _RENAME, _RENAME_TRIPWIRE)
    _inject(builder, "$global:LASTEXITCODE = 0", f"{change}\n$global:LASTEXITCODE = 0")
    child_pid = tmp_path / "probe-child-pid"
    try:
        result = _run(
            pwsh,
            "function uv {}; & $env:INSTALL -SkipSync",
            tmp_path,
            INSTALL=str(script),
            PROBE_CHILD_PID=str(child_pid),
        )
    finally:
        if child_pid.is_file():
            descendant = _run(
                pwsh,
                """
$childId = [int][IO.File]::ReadAllText($env:PROBE_CHILD_PID)
Wait-Process -Id $childId -Timeout 5 -ErrorAction SilentlyContinue
$child = Get-Process -Id $childId -ErrorAction SilentlyContinue
if ($null -ne $child) {
  Stop-Process -InputObject $child -Force
  throw 'Version probe descendant survived the timeout'
}
exit 0
""",
                tmp_path,
                PROBE_CHILD_PID=str(child_pid),
            )
            assert descendant.returncode == 0, descendant.stdout + descendant.stderr
    if defect == "slow-version":
        assert int(child_pid.read_text()) > 0
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert message in output
    assert not (tmp_path / "appdata/rename-attempted").exists()
    assert _snapshot(previous) == before
    assert {
        path: data
        for path, data in _snapshot(pointer.parent.parent).items()
        if path != "state/source-install.lock"
    } == registration
    assert not (pointer.parent / "source-migration.pending.json").exists()
    assert not (tmp_path / "appdata/activation-events").exists()
    assert not (tmp_path / "appdata/test-user-path").exists()


@pytest.mark.parametrize(
    ("relative_path", "allowed"),
    [(".", False), ("bin", False), ("state", False), ("v0.7.0", True)],
)
def test_bundle_activation_respects_managed_install_paths(
    pwsh: str,
    tmp_path: Path,
    source_fixture: tuple[Path, Path, Path],
    relative_path: str,
    allowed: bool,
) -> None:
    script, previous, pointer = source_fixture
    install_root = pointer.parent.parent
    candidate = install_root / relative_path
    candidate.mkdir(exist_ok=True)
    (candidate / "frame-compare.ps1").write_text(_VERSION_LAUNCHER, encoding="ascii")
    (candidate / "bundle_info.json").write_text("{}", encoding="ascii")
    shutil.copytree(previous / "shim", candidate / "shim")
    before = _snapshot(previous)
    registration = _snapshot(install_root)
    result = _run(
        pwsh,
        ". $env:ACTIVATION; Invoke-PortableActivation -BundleRoot $env:CANDIDATE "
        "-StateDirectory (Get-PortableStateDirectory)",
        tmp_path,
        ACTIVATION=str(_activation_helper(script)),
        CANDIDATE=str(candidate),
    )
    if allowed:
        assert result.returncode == 0, result.stdout + result.stderr
        assert Path(json.loads(pointer.read_text(encoding="utf-8"))["bundle_path"]) == candidate
        assert _snapshot(install_root / "bin") == _snapshot(candidate / "shim")
        assert (candidate / "config/config.toml").read_bytes() == before["config/config.toml"]
        assert not (previous / "config").exists()
        assert not pointer.with_name("source-migration.pending.json").exists()
        return
    assert result.returncode != 0
    assert "Bundle must not overlap the Frame Compare install root" in result.stdout + result.stderr
    assert _snapshot(previous) == before
    assert _snapshot(install_root) == registration
    assert not (tmp_path / "appdata/test-user-path").exists()


@pytest.mark.parametrize("stop_at", ["before-write", "after-write", "after-edit"])
def test_source_install_rolls_back_owned_fallback_config_only(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path], stop_at: str
) -> None:
    script, previous, pointer = source_fixture
    fallback = pointer.with_name("config.toml")
    assert not fallback.exists()
    before = _snapshot(previous)
    pointer_before = pointer.read_bytes()
    bin_before = _snapshot(pointer.parent.parent / "bin")
    edited = tmp_path / "updated-config.toml"
    if stop_at == "after-edit":
        edited.write_bytes(b'[paths]\r\ngenerated_dir = "updated"\r\n')
        _inject(
            _activation_helper(script),
            _COMMIT,
            """      $fallback = Join-Path $StateDirectory 'config.toml'
      if (!(Test-Path -LiteralPath $fallback -PathType Leaf)) { throw 'fallback was not initialised' }
      [IO.File]::WriteAllBytes($fallback, [IO.File]::ReadAllBytes($env:EDITED_CONFIG))
      throw 'injected failure after fallback edit'
""",
        )
    else:
        write = "      Write-PortableFile -Path $portableConfigToml -Bytes $fallback -NewOnly"
        expected_exists = "$true" if stop_at == "after-write" else "$false"
        stop = (
            f"      if ([IO.File]::Exists($portableConfigToml) -ne {expected_exists}) "
            "{ throw 'Unexpected fallback state at interruption' }\n"
            f"      {_interrupt(stop_at)}"
        )
        lines = (write, stop) if stop_at == "after-write" else (stop, write)
        _inject(_activation_helper(script), write, "\n".join(lines))
    result = _run(
        pwsh,
        "function uv {}; & $env:INSTALL -SkipSync",
        tmp_path,
        INSTALL=str(script),
        EDITED_CONFIG=str(edited),
    )
    assert result.returncode != 0
    output = result.stdout + result.stderr
    if stop_at == "after-edit":
        assert "injected failure after fallback edit" in output
        assert f"Registration rollback conflict: preserving changed file {fallback}" in output
        assert fallback.read_bytes() == edited.read_bytes()
        assert (tmp_path / "appdata/test-user-path").read_text() == r"C:\fixture-path"
    else:
        assert (tmp_path / "appdata/interrupted-at").read_text() == stop_at
        assert not fallback.exists()
        assert not (tmp_path / "appdata/test-user-path").exists()
        assert "Registration rollback conflict" not in output
    assert _snapshot(previous) == before
    assert pointer.read_bytes() == pointer_before
    assert _snapshot(pointer.parent.parent / "bin") == bin_before
    assert not (pointer.parent / "source-migration.pending.json").exists()


def _junction(pwsh: str, root: Path, alias: Path, target: Path) -> None:
    alias.parent.mkdir(parents=True, exist_ok=True)
    result = _run(
        pwsh,
        "New-Item -ItemType Junction -Path $env:ALIAS -Target $env:TARGET | Out-Null",
        root,
        ALIAS=str(alias),
        TARGET=str(target),
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("role", ["source", "destination"])
def test_source_install_refuses_user_folder_junction_before_any_move(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path], role: str
) -> None:
    script, previous, pointer = source_fixture
    out = script.parents[2] / "dist/new"
    outside = tmp_path / "outside"
    if role == "source":
        shutil.move(previous / "generated", outside)
        _junction(pwsh, tmp_path, previous / "generated", outside)
    else:
        outside.mkdir()
        builder = script.with_name("build_portable.ps1")
        source = builder.read_text()
        builder.write_text(
            source + "\nNew-Item -ItemType Junction -Path (Join-Path $OutDir 'generated')"
            " -Target $env:JUNCTION_TARGET | Out-Null\n"
        )
    before = _snapshot(previous)
    outside_before = _snapshot(outside)
    pointer_before = pointer.read_bytes()

    result = _run(
        pwsh,
        "function uv {}; & $env:INSTALL -SkipSync -OutDir $env:OUT",
        tmp_path,
        INSTALL=str(script),
        OUT=str(out),
        JUNCTION_TARGET=str(outside),
    )

    assert result.returncode != 0
    assert "User data location has a reparse-point ancestor" in (result.stdout + result.stderr)
    assert pointer.read_bytes() == pointer_before
    assert _snapshot(previous) == before and _snapshot(outside) == outside_before
    assert (previous / "generated/run/result").read_bytes() == b"result"
    assert not (out / "config/config.toml").exists()
    assert not (pointer.parent / "source-migration.pending.json").exists()
    assert not (tmp_path / "appdata/activation-events").exists()


@pytest.mark.parametrize(
    "alias_role",
    ["output-cache", "output-repo", "output-manifest", "output-cwd", "cache", "manifest"],
)
def test_builder_refuses_junction_ancestry_before_mutation(
    pwsh: str, tmp_path: Path, repo_root: Path, alias_role: str
) -> None:
    root = tmp_path / "repo"
    owner = root / "tools/windows_portable"
    owner.mkdir(parents=True)
    for name in (
        "build_portable.ps1",
        "portable_launchers.ps1",
        "version_utils.ps1",
        "path_safety.ps1",
        "manifest.windows-x64.json",
    ):
        shutil.copyfile(repo_root / "tools/windows_portable" / name, owner / name)
    cache = tmp_path / "cache"
    cache.mkdir()
    sentinel = cache / "sentinel"
    sentinel.write_bytes(b"cache contents")
    out = root / "dist/new"
    alias = root / "dist/linked"
    manifest = owner / "manifest.windows-x64.json"
    if alias_role.startswith("output-"):
        target = {
            "output-cache": cache,
            "output-repo": root,
            "output-manifest": owner,
            "output-cwd": tmp_path,
        }[alias_role]
        _junction(pwsh, tmp_path, alias, target)
        out = alias / "new"
    elif alias_role == "cache":
        _junction(pwsh, tmp_path, alias, cache)
        cache = alias
    else:
        _junction(pwsh, tmp_path, alias, owner)
        manifest = alias / "manifest.windows-x64.json"
    result = _run(
        pwsh,
        "& $env:BUILD -ManifestPath $env:MANIFEST -OutDir $env:OUT -CacheDir $env:CACHE -RepoRoot $env:REPO",
        tmp_path,
        BUILD=str(owner / "build_portable.ps1"),
        MANIFEST=str(manifest),
        OUT=str(out),
        CACHE=str(cache),
        REPO=str(root),
    )
    assert result.returncode != 0
    assert "reparse-point ancestor" in result.stdout + result.stderr
    assert not out.exists()
    assert sentinel.read_bytes() == b"cache contents"


@pytest.mark.parametrize("alias_role", ["new-output", "previous-pointer"])
def test_source_install_refuses_junction_aliases_into_previous_bundle(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path], alias_role: str
) -> None:
    script, previous, pointer = source_fixture
    alias = script.parents[2] / "dist/linked"
    out = script.parents[2] / "dist/new"
    if alias_role == "new-output":
        _junction(pwsh, tmp_path, alias, previous / "generated")
        out = alias / "new"
    else:
        _junction(pwsh, tmp_path, alias, previous)
        pointer.write_text(
            json.dumps(
                {"schema_version": 1, "install_type": "portable_bundle", "bundle_path": str(alias)}
            )
        )
    before = _snapshot(previous)
    pointer_before = pointer.read_bytes()
    result = _run(
        pwsh,
        "function uv {}; & $env:INSTALL -SkipSync -OutDir $env:OUT",
        tmp_path,
        INSTALL=str(script),
        OUT=str(out),
        FAILURE="",
    )
    assert result.returncode != 0
    assert "reparse-point ancestor" in result.stdout + result.stderr
    assert not out.exists()
    assert _snapshot(previous) == before and pointer.read_bytes() == pointer_before


@pytest.mark.mutates_user_path
@pytest.mark.parametrize("interpreter", ["pwsh", "powershell"])
@pytest.mark.parametrize("ownership", ["refuse", "borrow", "borrow-pending", "own", "own-pending"])
def test_bundle_activation_coordinates_with_source_install_lock(
    tmp_path: Path, repo_root: Path, interpreter: str, ownership: str
) -> None:
    if os.name != "nt":
        pytest.skip("Windows bundle activation semantics required")
    executable = shutil.which(interpreter)
    if executable is None:
        pytest.skip(f"{interpreter} not available")
    bundle = tmp_path / "bundlé"
    (bundle / "shim").mkdir(parents=True)
    (bundle / "frame-compare.ps1").write_text(_VERSION_LAUNCHER, encoding="ascii")
    (bundle / "bundle_info.json").write_text("{}")
    names = (
        "frame-compare.ps1",
        "frame-compare.cmd",
    )
    for name in names:
        (bundle / "shim" / name).write_bytes(f"candidate {name}".encode())
    owners = repo_root / "tools/windows_portable"
    for name in ("install.ps1", "portable_activation.ps1", "path_safety.ps1"):
        shutil.copyfile(owners / name, bundle / name)
    installer = bundle / "install.ps1"
    # Confirm that both interpreters publish BOM-less UTF-8 and then roll back.
    _inject(
        _activation_helper(installer),
        _POINTER_WRITE,
        _POINTER_WRITE
        + """
  [IO.File]::WriteAllBytes($env:PUBLISHED, [IO.File]::ReadAllBytes($PointerPath))
  throw 'activation boundary reached'""",
    )
    state = tmp_path / "appdata/Programs/FrameCompare/state"
    state.mkdir(parents=True)
    pointer = state / "config.json"
    pointer_before = (
        json.dumps(
            {
                "schema_version": 1,
                "install_type": "portable_bundle",
                "bundle_path": str(tmp_path / "missing previous bundle"),
            },
            indent=2,
        ).encode()
        + b"\r\n"
    )
    pointer.write_bytes(pointer_before)
    bin_dir = state.parent / "bin"
    bin_dir.mkdir()
    for name in names:
        (bin_dir / name).write_bytes(b"old shim")
    marker = state / "source-migration.pending.json"
    marker_bytes = b'{"folders": []}\r\n'
    if ownership.endswith("-pending"):
        marker.write_bytes(marker_bytes)
    before = _snapshot(bin_dir)
    result = _run(
        executable,
        r"""
$held = $null
if ($env:OWNERSHIP -notlike 'own*') {
  $held = [IO.File]::Open($env:LOCK, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
}
try {
  try {
    if ($env:OWNERSHIP -like 'borrow*') {
      $ErrorActionPreference = 'Stop'
      Set-StrictMode -Version Latest
      . $env:HELPER
      Invoke-PortableActivation -BundleRoot $env:BUNDLE -StateDirectory (Get-PortableStateDirectory) -ActivationLock $held
    } else { & $env:INSTALL }
    throw 'installer unexpectedly completed'
  } catch { Write-Host $_.Exception.Message }
  if ($null -eq $held) {
    $probe = [IO.File]::Open($env:LOCK, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    $probe.Dispose()
    Write-Host 'owned-lock-released'
  } else {
  if (!$held.CanWrite) { throw 'installer closed caller-owned activation lock' }
  $probe = $null
  try { $probe = [IO.File]::Open($env:LOCK, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None) }
  catch [IO.IOException] { Write-Host 'borrowed-lock-retained' }
  if ($null -ne $probe) { $probe.Dispose(); throw 'activation lock was released early' }
  }
} finally { if ($null -ne $held) { $held.Dispose() } }
""",
        tmp_path,
        INSTALL=str(installer),
        HELPER=str(_activation_helper(installer)),
        BUNDLE=str(bundle),
        LOCK=str(state / "source-install.lock"),
        OWNERSHIP=ownership,
        PUBLISHED=str(tmp_path / "published-pointer"),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "owned-lock-released" if ownership.startswith("own") else "borrowed-lock-retained"
    ) in result.stdout
    if ownership.endswith("-pending"):
        assert marker.read_bytes() == marker_bytes
        assert "A pending source migration must be repaired manually" in result.stdout
        assert not (tmp_path / "published-pointer").exists()
    elif ownership != "refuse":
        published = (tmp_path / "published-pointer").read_bytes()
        assert not published.startswith(b"\xef\xbb\xbf")
        assert "activation boundary reached" in result.stdout
        assert Path(json.loads(published.decode("utf-8"))["bundle_path"]) == bundle
    else:
        assert "Cannot own source-install activation lock" in result.stdout
        assert not (tmp_path / "published-pointer").exists()
    assert _snapshot(bin_dir) == before and pointer.read_bytes() == pointer_before


@pytest.mark.parametrize(
    ("kind", "user_data", "should_fail"),
    [
        ("absent", "Move", True),
        ("malformed", "Move", True),
        ("stale", "Move", True),
        ("self", "Move", True),
        ("non-ascii-previous", "Move", True),
        ("missing-drive", "Move", True),
        ("missing-drive", "Leave", True),
        ("missing-drive", "Move", False),
        ("missing-drive", "Leave", False),
    ],
)
def test_zip_activation_restores_original_pointer_state_under_windows_powershell(
    tmp_path: Path,
    source_fixture: tuple[Path, Path, Path],
    kind: str,
    user_data: str,
    should_fail: bool,
) -> None:
    if os.name != "nt":
        pytest.skip("Windows PowerShell 5.1 activation required")
    powershell = shutil.which("powershell")
    if powershell is None:
        pytest.skip("Windows PowerShell 5.1 not available")
    script, previous, pointer = source_fixture
    candidate = tmp_path / "new café"
    candidate.mkdir()
    for name in ("portable_activation.ps1", "path_safety.ps1"):
        shutil.copyfile(script.with_name(name), candidate / name)
    (candidate / "frame-compare.ps1").write_text(_VERSION_LAUNCHER, encoding="ascii")
    (candidate / "bundle_info.json").write_text("{}")
    shutil.copytree(previous / "shim", candidate / "shim")
    stop = "  if ($env:FAILURE -eq 'after-pointer') { throw 'activation after pointer' }"
    _inject(
        candidate / "portable_activation.ps1",
        stop,
        """  if (Test-Path -LiteralPath (Join-Path $BundleRoot 'generated/run/result')) {
    Set-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'observed-migration') -Value 'moved'
  }
"""
        + stop,
    )
    non_ascii_previous = previous.with_name("previous café")
    previous.rename(non_ascii_previous)

    original: bytes | None
    if kind == "absent":
        pointer.unlink()
        original = None
        for shim in (pointer.parent.parent / "bin").iterdir():
            shim.unlink()
    elif kind == "malformed":
        original = b"\xef\xbb\xbf{malformed\xff\r\n"
    else:
        roots = {
            "stale": tmp_path / "stale café",
            "self": candidate,
            "non-ascii-previous": non_ascii_previous,
        }
        if kind == "missing-drive":
            mounted = {drive.upper() for drive in os.listdrives()}
            root = next(
                f"{letter}:\\"
                for letter in "ZYXWVUTSRQPONMLKJIHGFED"
                if f"{letter}:\\" not in mounted
            )
            assert not Path(root).exists()
            roots[kind] = Path(root) / "former bundle"
        original = (
            json.dumps(
                {
                    "schema_version": 1,
                    "install_type": "portable_bundle",
                    "bundle_path": str(roots[kind]),
                },
                ensure_ascii=False,
                indent=4,
            ).encode("utf-8")
            + b"\r\n"
        )
        if kind == "self":
            (candidate / "config").mkdir()
            (candidate / "config/self-data").write_bytes(b"retain")
    if original is not None:
        pointer.write_bytes(original)
    bin_before = _snapshot(pointer.parent.parent / "bin")
    previous_before = _snapshot(non_ascii_previous)
    candidate_before = _snapshot(candidate)
    result = _run(
        powershell,
        """
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. $env:HELPER
Invoke-PortableActivation -BundleRoot $env:CANDIDATE -StateDirectory (Get-PortableStateDirectory) -UserData $env:USER_DATA
""",
        tmp_path,
        HELPER=str(candidate / "portable_activation.ps1"),
        CANDIDATE=str(candidate),
        USER_DATA=user_data,
        FAILURE="after-pointer" if should_fail else "",
    )
    if should_fail:
        assert result.returncode != 0
        expected = (
            "Cannot safely read the previous registration"
            if kind == "malformed"
            else ("activation after pointer")
        )
        assert expected in result.stdout + result.stderr
        assert (pointer.read_bytes() if pointer.exists() else None) == original
        assert _snapshot(pointer.parent.parent / "bin") == bin_before
        assert not (pointer.parent / "config.toml").exists()
    else:
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert Path(json.loads(pointer.read_text(encoding="utf-8"))["bundle_path"]) == candidate
        assert _snapshot(pointer.parent.parent / "bin") == _snapshot(candidate / "shim")
    if kind == "non-ascii-previous":
        # Observe the data move at the fault boundary before testing reversal.
        observed = tmp_path / "appdata/observed-migration"
        assert observed.read_text().strip() == "moved"
    else:
        assert not (tmp_path / "appdata/observed-migration").exists()
    assert _snapshot(non_ascii_previous) == previous_before
    assert _snapshot(candidate) == candidate_before
    assert not (pointer.parent / "source-migration.pending.json").exists()


def test_source_install_retains_marker_and_folders_when_third_pointer_supersedes_activation(
    pwsh: str, tmp_path: Path, source_fixture: tuple[Path, Path, Path]
) -> None:
    script, previous, pointer = source_fixture
    initial = _snapshot(previous)
    third = tmp_path / "third-pointer.json"
    third.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "install_type": "portable_bundle",
                "bundle_path": str(tmp_path / "third-bundle"),
            }
        )
    )
    result = _run(
        pwsh,
        """
function uv {}
try { & $env:INSTALL -SkipSync }
catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }
""",
        tmp_path,
        INSTALL=str(script),
        FAILURE="third-pointer",
        THIRD_POINTER=str(third),
    )
    assert result.returncode != 0
    assert pointer.read_bytes() == third.read_bytes()
    marker = pointer.parent / "source-migration.pending.json"
    candidate = Path(json.loads(marker.read_text())["candidate_bundle"])
    output = result.stdout + result.stderr
    assert (
        "Pointer changed unexpectedly during activation; refusing data reversal." in result.stderr
    )
    assert base64.b64encode(third.read_bytes()).decode() in output
    for relative, contents in initial.items():
        name = relative.partition("/")[0]
        moved = name in {"config", "comparison_videos", "generated"}
        assert ((candidate if moved else previous) / relative).read_bytes() == contents
        if moved:
            assert not (previous / relative).exists()
            assert str(previous / name) in output and str(candidate / name) in output


@pytest.mark.mutates_user_path
def test_uninstall_refuses_before_any_registration_mutation_with_pending_marker(
    pwsh: str, tmp_path: Path, repo_root: Path, source_fixture: tuple[Path, Path, Path]
) -> None:
    import winreg

    _, previous, pointer = source_fixture
    bin_dir = pointer.parent.parent / "bin"
    configured_path = (rf"C:\FrameCompare-E2E\preserve-me;{bin_dir}", winreg.REG_EXPAND_SZ)
    marker = pointer.parent / "source-migration.pending.json"
    marker.write_text(
        json.dumps(
            {
                "previous_bundle": str(previous),
                "candidate_bundle": str(tmp_path / "candidate"),
                "folders": [
                    {
                        "name": "config",
                        "source": str(previous / "config"),
                        "target": str(tmp_path / "candidate/config"),
                    }
                ],
                "pointer_bytes_base64": base64.b64encode(pointer.read_bytes()).decode(),
            }
        ),
        encoding="utf-8",
    )
    before = _snapshot(pointer.parent.parent)
    original_path = get_user_path()
    try:
        set_user_path(configured_path)
        result = _run(
            pwsh,
            "& $env:UNINSTALL",
            tmp_path,
            UNINSTALL=str(repo_root / "tools/windows_portable/uninstall.ps1"),
        )
        assert result.returncode != 0
        output = result.stdout + result.stderr
        assert "pending source migration" in output and str(marker) in output
        assert get_user_path() == configured_path
        assert (pointer.parent / "source-install.lock").is_file()
        assert {
            name: content
            for name, content in _snapshot(pointer.parent.parent).items()
            if name != "state/source-install.lock"
        } == before
    finally:
        set_user_path(original_path)


@pytest.mark.mutates_user_path
def test_uninstall_refuses_managed_file_path_that_is_a_directory(
    pwsh: str, tmp_path: Path, repo_root: Path, source_fixture: tuple[Path, Path, Path]
) -> None:
    import winreg

    _, _, pointer = source_fixture
    install_root = pointer.parent.parent
    bin_dir = install_root / "bin"
    managed_directory = pointer.with_name("config.json.tmp")
    managed_directory.mkdir()
    (managed_directory / "child").write_bytes(b"preserve me")
    before = _snapshot(install_root)
    configured_path = (rf"C:\FrameCompare-E2E\preserve-me;{bin_dir}", winreg.REG_EXPAND_SZ)
    original_path = get_user_path()
    try:
        set_user_path(configured_path)
        result = _run(
            pwsh,
            "& $env:UNINSTALL",
            tmp_path,
            UNINSTALL=str(repo_root / "tools/windows_portable/uninstall.ps1"),
        )
        assert result.returncode != 0
        output = result.stdout + result.stderr
        assert "Expected a regular installed file" in output and str(managed_directory) in output
        assert get_user_path() == configured_path
        assert managed_directory.is_dir()
        assert {
            name: content
            for name, content in _snapshot(install_root).items()
            if name != "state/source-install.lock"
        } == before
    finally:
        set_user_path(original_path)


@pytest.mark.xdist_group("windows-install-lifecycle")
@pytest.mark.parametrize("interpreter", ["pwsh", "powershell"])
def test_uninstall_retries_legacy_updater_cleanup_after_activation(
    pwsh: str,
    tmp_path: Path,
    repo_root: Path,
    source_fixture: tuple[Path, Path, Path],
    interpreter: str,
) -> None:
    shell = pwsh if interpreter == "pwsh" else shutil.which("powershell")
    assert shell is not None
    script, _, pointer = source_fixture
    bin_dir = pointer.parent.parent / "bin"
    legacy = bin_dir / "frame-compare-update.ps1"
    directory = bin_dir / "frame-compare-version.ps1"
    unknown = bin_dir / "unknown-file.txt"
    legacy.write_bytes(b"old updater")
    directory.mkdir()
    (directory / "sentinel").write_bytes(b"directory payload")
    unknown.write_bytes(b"unrelated")
    with legacy.open("rb"):
        activation = _run(
            pwsh, "function uv {}; & $env:INSTALL -SkipSync", tmp_path, INSTALL=str(script)
        )
        assert activation.returncode == 0, activation.stdout + activation.stderr
        assert "Could not remove legacy file" in activation.stdout
        assert legacy.read_bytes() == b"old updater"
    fallback = pointer.with_name("config.toml")
    fallback_before = fallback.read_bytes()
    uninstall = script.with_name("uninstall.ps1")
    shutil.copyfile(repo_root / "tools/windows_portable/uninstall.ps1", uninstall)

    result = _run(shell, "& $env:UNINSTALL", tmp_path, UNINSTALL=str(uninstall))

    assert result.returncode == 0, result.stdout + result.stderr
    assert not legacy.exists()
    assert not pointer.exists()
    assert not (bin_dir / "frame-compare.ps1").exists()
    assert not (bin_dir / "frame-compare.cmd").exists()
    assert fallback.read_bytes() == fallback_before
    assert unknown.read_bytes() == b"unrelated"
    assert (directory / "sentinel").read_bytes() == b"directory payload"


@pytest.mark.mutates_user_path
def test_uninstall_removes_read_only_managed_config(
    pwsh: str, tmp_path: Path, repo_root: Path, source_fixture: tuple[Path, Path, Path]
) -> None:
    import winreg

    _, _, pointer = source_fixture
    bin_dir = pointer.parent.parent / "bin"
    retained_path = r"C:\FrameCompare-E2E\preserve-me"
    original_path = get_user_path()
    try:
        pointer.chmod(stat.S_IREAD)
        set_user_path((f"{retained_path};{bin_dir}", winreg.REG_EXPAND_SZ))
        result = _run(
            pwsh,
            "& $env:UNINSTALL",
            tmp_path,
            UNINSTALL=str(repo_root / "tools/windows_portable/uninstall.ps1"),
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert not pointer.exists()
        assert not bin_dir.exists()
        assert get_user_path() == (retained_path, winreg.REG_EXPAND_SZ)
    finally:
        set_user_path(original_path)
        if pointer.exists():
            pointer.chmod(stat.S_IWRITE)
