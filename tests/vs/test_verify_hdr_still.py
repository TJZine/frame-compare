"""Run the HDR still comparator's synthetic acceptance and rejection cases."""

import sys
from pathlib import Path

import pytest

from tools import verify_hdr_still


def test_verify_hdr_still_comparator_self_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "comparison"
    monkeypatch.setattr(
        sys, "argv", ["verify_hdr_still.py", "--self-test", "--output", str(output)]
    )

    assert verify_hdr_still.main() == 0
