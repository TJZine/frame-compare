"""Run the HDR still comparator's synthetic acceptance and rejection cases."""

import subprocess
import sys
from pathlib import Path


def test_verify_hdr_still_comparator_self_test(tmp_path: Path) -> None:
    tool = Path(__file__).resolve().parents[2] / "tools" / "verify_hdr_still.py"
    result = subprocess.run(
        [sys.executable, str(tool), "--self-test", "--output", str(tmp_path / "comparison")],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
