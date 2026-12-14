"""Native Windows portable verification environment."""

from __future__ import annotations

import os
import shutil

import pytest


def pytest_itemcollected(item: pytest.Item) -> None:
    if item.get_closest_marker("mutates_user_path") is None:
        return
    # All workers share one user PATH, even with separate LOCALAPPDATA fixtures.
    if item.get_closest_marker("xdist_group") is None:
        item.add_marker(pytest.mark.xdist_group("windows-install-lifecycle"))
    if (
        os.environ.get("CI") != "true"
        and os.environ.get("FRAME_COMPARE_ALLOW_USER_PATH_MUTATION") != "1"
    ):
        item.add_marker(
            pytest.mark.skipif(
                True,
                reason="Modifies the Windows user PATH. Set FRAME_COMPARE_ALLOW_USER_PATH_MUTATION=1 to opt in.",
            ),
            append=False,
        )


@pytest.fixture(autouse=True)
def native_powershell_module_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name == "nt":
        # PS5.1 launched through Python otherwise inherits incompatible PS7 modules.
        # Each child interpreter initializes its own defaults; restore the parent
        # environment after the test instead of changing machine/user settings.
        monkeypatch.delenv("PSModulePath", raising=False)


@pytest.fixture
def pwsh() -> str:
    if os.name != "nt":
        pytest.skip("Windows filesystem semantics and PowerShell 7 required")
    executable = shutil.which("pwsh")
    if executable is None:
        pytest.skip("PowerShell 7 not available")
    return executable
