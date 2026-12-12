from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from ._helpers import read_text_or_fail as _read_text_or_fail


def test_windows_portable_shim_source_recognizes_equals_config_flag(
    repo_root: Path,
) -> None:
    shim = _read_text_or_fail(
        repo_root / "tools" / "windows_portable" / "shim" / "frame-compare.ps1"
    )

    assert re.search(r"\$arg\.StartsWith\(\"--config=\"\)", shim)
    assert "Pop-Location" in shim
    assert re.search(r"&\s*\$bundleLauncher\s+@forwardArgs", shim)
    assert re.search(r'\$MyInvocation\.InvocationName\s*-ne\s*["\']\.[\'"]', shim)


def test_published_shims_read_install_state_as_utf8(repo_root: Path) -> None:
    shim = _read_text_or_fail(repo_root / "tools/windows_portable/shim/frame-compare.ps1")
    assert "Get-Content -LiteralPath $configPath -Raw -Encoding UTF8" in shim


@pytest.mark.parametrize("shell", ["powershell", "pwsh"])
@pytest.mark.parametrize(
    ("schema_version", "short_path", "expected_exit"),
    [(1, False, 0), ("1", False, 15), (1, True, 13)],
    ids=["bomless-nonascii", "string-schema", "relative-bundle"],
)
def test_windows_shims_validate_bundle_state(
    repo_root: Path,
    tmp_path: Path,
    shell: str,
    schema_version: int | str,
    short_path: bool,
    expected_exit: int,
) -> None:
    import json
    import os
    import subprocess

    if os.name != "nt":
        pytest.skip("Windows PowerShell path semantics required")
    exe = shutil.which(shell)
    if exe is None:
        pytest.skip(f"{shell} not available")
    install_root = tmp_path / "install"
    shim_dir = install_root / "shim"
    state_dir = install_root / "state"
    bundle_dir = install_root / "café-日本語"
    for directory in (shim_dir, state_dir, bundle_dir):
        directory.mkdir(parents=True)
    (state_dir / "config.json").write_text(
        json.dumps(
            {
                "schema_version": schema_version,
                "install_type": "portable_bundle",
                "bundle_path": bundle_dir.name if short_path else str(bundle_dir),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (bundle_dir / "frame-compare.ps1").write_text(
        'Write-Output "frame-compare 1.0.0"; exit 0', encoding="utf-8"
    )
    shim = shim_dir / "frame-compare.ps1"
    shim.write_bytes((repo_root / "tools/windows_portable/shim/frame-compare.ps1").read_bytes())
    proc = subprocess.run(
        [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(shim), "version"],
        cwd=install_root,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == expected_exit, proc.stderr
    if expected_exit == 0:
        assert "frame-compare 1.0.0" in proc.stdout
    elif short_path:
        assert "Bundle path is not fully qualified" in proc.stderr
    else:
        assert "Unsupported config schema version" in proc.stderr
