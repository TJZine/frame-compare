"""Unit tests for diagnostic checks."""

from __future__ import annotations

from os import stat_result
from pathlib import Path

import pytest

from frame_compare.orchestration.doctor import (
    collect_checks,
)
from frame_compare.orchestration.doctor_types import DoctorConfigSelection


def _clear_tmdb_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    monkeypatch.delenv("FRAME_COMPARE_TMDB__API_KEY", raising=False)
    monkeypatch.delenv("FRAME_COMPARE_TMDB__ENABLED", raising=False)


def test_check_tmdb_reports_malformed_environment_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _clear_tmdb_env(monkeypatch)
    monkeypatch.setenv("FRAME_COMPARE_TMDB", '{"api_key":"private-broken-value"')
    tmdb_check = next(check for check in collect_checks() if check.name == "tmdb_api_key")

    result = tmdb_check.check_fn()

    assert result.passed is False
    assert "Could not decode" in result.message
    assert result.hint and "JSON syntax" in result.hint
    assert "private-broken-value" not in str(result)


def test_check_tmdb_api_key_fails_with_malformed_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Env-backed TMDB keys should use the same format rule as runtime lookup."""
    tmdb_check = next(c for c in collect_checks() if c.name == "tmdb_api_key")

    monkeypatch.chdir(tmp_path)
    _clear_tmdb_env(monkeypatch)
    monkeypatch.setenv("FRAME_COMPARE_TMDB__API_KEY", "not-a-valid-key")

    result = tmdb_check.check_fn()

    assert result.passed is False
    assert result.message == "TMDB API key has invalid format"
    assert result.hint == ("Replace the TMDB credential with a 32-character hexadecimal API key")


@pytest.mark.parametrize(
    (
        "content",
        "passed",
        "message",
        "hint",
        "hint_fragment",
        "forbidden_hint",
        "details",
        "exact_details",
    ),
    [
        pytest.param(
            None,
            False,
            "TMDB API key not configured",
            "Set FRAME_COMPARE_TMDB__API_KEY or tmdb.api_key in {config_file}",
            False,
            None,
            {},
            False,
            id="check_tmdb_api_key_missing_mentions_workspace_config_hint",
        ),
        pytest.param(
            "\n        [tmdb]\n        enabled = true\n        ",
            False,
            "TMDB API key not configured",
            "FRAME_COMPARE_TMDB__API_KEY",
            True,
            None,
            {},
            False,
            id="check_tmdb_api_key_enabled_without_key_still_fails",
        ),
        pytest.param(
            '\n        [tmdb]\n        api_key = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"\n        ',
            True,
            "TMDB API key configured",
            None,
            False,
            None,
            {},
            False,
            id="check_tmdb_api_key_passes_with_workspace_config",
        ),
        pytest.param(
            '\n        [tmdb]\n        api_key = "config_key"\n        ',
            False,
            "TMDB API key has invalid format",
            "Replace the TMDB credential with a 32-character hexadecimal API key",
            False,
            None,
            {},
            False,
            id="check_tmdb_api_key_fails_with_malformed_workspace_config",
        ),
        pytest.param(
            "\n        [tmdb]\n        enabled = false\n        ",
            True,
            "TMDB metadata lookup disabled",
            None,
            False,
            None,
            {"enabled": False},
            True,
            id="check_tmdb_api_key_disabled_without_key_is_non_failing",
        ),
        pytest.param(
            "[tmdb\nenabled = true",
            False,
            "TMDB configuration could not be loaded",
            "Make {config_file} readable and valid TOML, then rerun doctor",
            False,
            None,
            {"exception_type": "ConfigParseError"},
            False,
            id="check_tmdb_parse_failure_points_to_selected_config",
        ),
        pytest.param(
            "[tmdb]\nunknown = true",
            False,
            "tmdb.unknown: unknown key",
            "Closest valid keys for tmdb.unknown",
            True,
            "API_KEY",
            {"exception_type": "ConfigValidationError"},
            False,
            id="check_tmdb_validation_failure_does_not_guess_a_credential_fix",
        ),
    ],
)
def test_check_tmdb_workspace_config(
    content: str | None,
    passed: bool,
    message: str,
    hint: str | None,
    hint_fragment: bool,
    forbidden_hint: str | None,
    details: dict[str, object],
    exact_details: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmdb_check = next(c for c in collect_checks() if c.name == "tmdb_api_key")
    if content is not None:
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        (config_dir / "config.toml").write_text(content, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _clear_tmdb_env(monkeypatch)
    result = tmdb_check.check_fn()
    assert result.passed is passed
    assert message in result.message
    if hint_fragment:
        assert result.hint is not None
        assert hint is not None
        assert hint in result.hint
    else:
        config_file = tmp_path.resolve() / "config" / "config.toml"
        assert result.hint == (hint.format(config_file=config_file) if hint else None)
    if forbidden_hint is not None:
        assert result.hint is not None
        assert forbidden_hint not in result.hint
    if exact_details:
        assert result.details == details
    else:
        for key, value in details.items():
            assert result.details[key] == value


@pytest.mark.parametrize("stat_error", [PermissionError, FileNotFoundError])
def test_check_tmdb_implicit_config_stat_errors(
    stat_error: type[OSError], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path.resolve()
    config_path = root / "config" / "config.toml"
    original_stat = Path.stat

    def config_stat(path: Path, *, follow_symlinks: bool = True) -> stat_result:
        if path == config_path:
            raise stat_error
        return original_stat(path, follow_symlinks=follow_symlinks)

    _clear_tmdb_env(monkeypatch)
    monkeypatch.setenv("FRAME_COMPARE_TMDB__ENABLED", "false")
    monkeypatch.setattr(Path, "stat", config_stat)
    selection = DoctorConfigSelection(root, config_path, explicit=False)
    tmdb_check = next(check for check in collect_checks(selection) if check.name == "tmdb_api_key")

    result = tmdb_check.check_fn()

    if stat_error is FileNotFoundError:
        assert result.passed
        assert result.message == "TMDB metadata lookup disabled"
    else:
        assert not result.passed
        assert result.details["exception_type"] == "ConfigParseError"
        assert result.details["config_file"] == str(config_path)
