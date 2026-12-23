"""Tests for configuration loading logic."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from frame_compare.config.errors import (
    ConfigNotFoundError,
    ConfigParseError,
    ConfigValidationError,
)
from frame_compare.config.loader import (
    get_default_config,
    load_config,
    load_raw_config,
)
from frame_compare.config.schema_enums import FrameFilter, TonemapSpeed


def test_load_from_toml_file(tmp_path: Path) -> None:
    """Test loading config from a TOML file."""
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        """
        [analysis]
        random_frame_count = 20
        frame_filter = "basic"

        [tmdb]
        api_key = "sentinel-tmdb-api-key"
        """,
        encoding="utf-8",
    )

    config = load_config(config_path=config_file)
    assert config.analysis.random_frame_count == 20
    assert config.analysis.frame_filter is FrameFilter.BASIC
    assert config.tmdb.api_key == "sentinel-tmdb-api-key"
    # Other values remain defaults
    assert config.paths.input_dir == "comparison_videos"


def test_load_slowpics_naming_and_source_label_fields_from_toml(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        """
        [sources]
        label_mode = "parsed"
        label_parser = "anitopy"

        [sources.overrides."reference.mkv"]
        label = "Reference Source"

        [slowpics]
        title_template = "${Title} (${Year})"
        title_suffix = "[Compare]"
        is_hentai = true
        tmdb_id = 7
        tmdb_media_type = "tv"
        remove_after_days = 30
        image_upload_timeout_seconds = 240.0
        """,
        encoding="utf-8",
    )

    config = load_config(config_path=config_file)
    assert config.sources.label_mode == "parsed"
    assert config.sources.label_parser == "anitopy"
    assert config.sources.overrides["reference.mkv"].label == "Reference Source"
    assert config.slowpics.title_template == "${Title} (${Year})"
    assert config.slowpics.title_suffix == "[Compare]"
    assert config.slowpics.is_hentai is True
    assert config.slowpics.tmdb_id == 7
    assert config.slowpics.tmdb_media_type == "tv"
    assert config.slowpics.remove_after_days == 30
    assert config.slowpics.image_upload_timeout_seconds == 240.0


@pytest.mark.parametrize(
    ("raw", "filename", "content", "error_type", "message"),
    [
        (False, "non_existent.toml", None, ConfigNotFoundError, "Configuration file not found"),
        (False, "bad.toml", "invalid = [", ConfigParseError, "Failed to parse"),
        (True, "missing.toml", None, ConfigNotFoundError, None),
    ],
)
def test_config_load_rejects_missing_or_malformed_files(
    tmp_path: Path,
    raw: bool,
    filename: str,
    content: str | None,
    error_type: type[ConfigNotFoundError] | type[ConfigParseError],
    message: str | None,
) -> None:
    path = tmp_path / filename
    if content is not None:
        path.write_text(content, encoding="utf-8")
    with pytest.raises(error_type) as exc:
        if raw:
            load_raw_config(path)
        else:
            load_config(config_path=path)
    if message is not None:
        assert message in str(exc.value)
    else:
        assert isinstance(exc.value, ConfigNotFoundError)
        assert exc.value.path == path


def test_toml_with_utf8_bom_is_accepted(tmp_path: Path) -> None:
    """UTF-8 BOM-prefixed TOML should load (common on Windows)."""
    config_file = tmp_path / "bom.toml"
    config_file.write_bytes(b"\xef\xbb\xbf[analysis]\nrandom_frame_count = 20\n")

    config = load_config(config_path=config_file)
    assert config.analysis.random_frame_count == 20


def test_config_with_invalid_utf8_raises_config_parse_error(tmp_path: Path) -> None:
    config_file = tmp_path / "invalid-encoding.toml"
    config_file.write_bytes(b"[analysis]\nrandom_frame_count = 20\n\xff")

    with pytest.raises(ConfigParseError, match="not valid UTF-8"):
        load_config(config_path=config_file)


@pytest.mark.parametrize(
    ("invalid_source", "supplied"), [("file", -1), ("environment", "-1"), ("table", {"count": 1})]
)
def test_validation_error_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    invalid_source: str,
    supplied: int | str | dict[str, int],
) -> None:
    config_file = tmp_path / "validation.toml"
    file_value = (
        "{ count = 1 }" if invalid_source == "table" else -1 if invalid_source == "file" else 7
    )
    config_file.write_text(f"[analysis]\nrandom_frame_count = {file_value}\n", encoding="utf-8")
    if invalid_source == "environment":
        monkeypatch.setenv("FRAME_COMPARE_ANALYSIS__RANDOM_FRAME_COUNT", "-1")

    with pytest.raises(ConfigValidationError) as exc:
        load_config(config_path=config_file)

    if invalid_source == "table":
        assert (
            "analysis.random_frame_count: Input should be a valid integer"
            in exc.value.context.message
        )
        assert "(given" not in exc.value.context.message
    else:
        assert exc.value.context.message == (
            f"Invalid effective configuration (selected file: {config_file}): "
            f"analysis.random_frame_count: Input should be greater than or equal to 0 (given {supplied!r})"
        )
    assert exc.value.hint == "Correct the listed settings using the expected values above."
    # Check context is available
    assert exc.value.context.details is not None
    errors = exc.value.context.details.get("validation_errors")
    assert isinstance(errors, list)
    assert len(errors) > 0


def test_raw_config_load_ignores_environment_and_redacts_invalid_input(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        '[tmdb]\napi_key = "file-secret"\n[analysis]\nrandom_frame_count = 7\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("FRAME_COMPARE_TMDB__API_KEY", "environment-secret")
    monkeypatch.setenv("FRAME_COMPARE_SLOWPICS__AUTO_UPLOAD", "true")

    document = load_raw_config(config_file)

    assert document.payload["tmdb"] == {"api_key": "file-secret"}
    assert document.config.tmdb.api_key == "file-secret"
    assert document.config.analysis.random_frame_count == 7

    config_file.write_text('[paths]\ninput_dir = "comparison_videos"\n', encoding="utf-8")
    omitted_environment = load_raw_config(config_file)
    assert omitted_environment.config.tmdb.api_key is None
    assert omitted_environment.config.slowpics.auto_upload is False

    config_file.write_text(
        '[analysis]\nrandom_frame_count = "raw-secret"\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigValidationError) as exc_info:
        load_raw_config(config_file)
    validation_errors = exc_info.value.validation_errors
    assert validation_errors
    assert all(error.get("input") == "<redacted>" for error in validation_errors)
    assert "raw-secret" not in str(exc_info.value.context.to_dict())


def test_empty_overrides_leave_defaults_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    config = load_config(overrides={})
    assert config.analysis.random_frame_count == 10


def test_precedence_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test full precedence order: Overrides > Env > TOML > Defaults."""
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        """
        [analysis]
        random_frame_count = 10  # TOML
        """,
        encoding="utf-8",
    )

    # Env
    monkeypatch.setenv("FRAME_COMPARE_ANALYSIS__RANDOM_FRAME_COUNT", "20")

    # 1. Env overrides TOML
    config = load_config(config_path=config_file)
    assert config.analysis.random_frame_count == 20

    # 2. Explicit overrides override Env
    overrides: dict[str, Any] = {"analysis": {"random_frame_count": 30}}
    config = load_config(config_path=config_file, overrides=overrides)
    assert config.analysis.random_frame_count == 30


def test_color_tonemap_speed_environment_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FRAME_COMPARE_COLOR__TONEMAP_SPEED", "fast")

    config = load_config()

    assert config.color.tonemap_speed is TonemapSpeed.FAST


def test_nested_runtime_memory_limit_environment_value_is_decoded_without_relaxing_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        "[runtime]\nmemory_limit_mb = 1024\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("FRAME_COMPARE_RUNTIME__MEMORY_LIMIT_MB", "2048")

    config = load_config(config_path=config_file)

    assert config.runtime.memory_limit_mb == 2048

    with pytest.raises(ConfigValidationError):
        load_config(
            config_path=config_file,
            overrides={"runtime": {"memory_limit_mb": "2048"}},
        )

    with monkeypatch.context() as whole_section:
        whole_section.setenv("FRAME_COMPARE_RUNTIME", '{"memory_limit_mb":"4096"}')
        assert load_config(config_file).runtime.memory_limit_mb == 2048
        whole_section.delenv("FRAME_COMPARE_RUNTIME__MEMORY_LIMIT_MB")
        assert load_config(config_file).runtime.memory_limit_mb == 4096

    monkeypatch.delenv("FRAME_COMPARE_RUNTIME__MEMORY_LIMIT_MB")
    config_file.write_text(
        '[runtime]\nmemory_limit_mb = "2048"\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigValidationError):
        load_config(config_path=config_file)


@pytest.mark.parametrize(
    "value",
    ["511", "512.0", "true", "not-an-integer", "9" * 5000],
    ids=["below-minimum", "float", "bool", "non-integer", "overlong-decimal"],
)
def test_invalid_nested_runtime_memory_limit_environment_value_is_typed_failure(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("FRAME_COMPARE_RUNTIME__MEMORY_LIMIT_MB", value)

    with pytest.raises(ConfigValidationError) as exc_info:
        load_config()

    assert exc_info.value.validation_errors


def test_raw_config_ignores_runtime_memory_limit_environment_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text("[runtime]\nmemory_limit_mb = 1024\n", encoding="utf-8")
    monkeypatch.setenv("FRAME_COMPARE_RUNTIME__MEMORY_LIMIT_MB", "not-an-integer")

    document = load_raw_config(config_file)

    assert document.payload["runtime"] == {"memory_limit_mb": 1024}
    assert document.config.runtime.memory_limit_mb == 1024


def test_default_config_ignores_runtime_memory_limit_environment_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FRAME_COMPARE_RUNTIME__MEMORY_LIMIT_MB", "2048")

    assert get_default_config().runtime.memory_limit_mb is None


@pytest.mark.parametrize(
    ("environment", "section", "field", "expected"),
    [
        ({"TMDB_API_KEY": "legacy_key"}, "tmdb", "api_key", None),
        (
            {"TMDB_API_KEY": "legacy_key", "FRAME_COMPARE_TMDB__API_KEY": "sentinel-tmdb-api-key"},
            "tmdb",
            "api_key",
            "sentinel-tmdb-api-key",
        ),
        ({"FRAME_COMPARE_LOG_LEVEL": "DEBUG"}, "logging", "level", "INFO"),
    ],
)
def test_config_environment_aliases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    environment: dict[str, str],
    section: str,
    field: str,
    expected: object,
) -> None:
    monkeypatch.chdir(tmp_path)
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    config = load_config()
    assert getattr(getattr(config, section), field) == expected


def test_load_config_accepts_credentials_from_section_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    api_key = "synthetic-section-key"
    webhook_url = "https://example.test/hooks/synthetic-section-hook"
    monkeypatch.setenv("frame_compare_tmdb", json.dumps({"api_key": api_key}))
    monkeypatch.setenv("FRAME_COMPARE_SLOWPICS", json.dumps({"webhook_url": webhook_url}))

    config = load_config()

    assert config.tmdb.api_key == api_key
    assert config.slowpics.webhook_url == webhook_url


@pytest.mark.parametrize("raw", [False, True])
def test_config_acquisition_rejects_directories_and_sanitizes_read_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: bool
) -> None:
    load = load_raw_config if raw else load_config
    with pytest.raises(ConfigParseError, match="regular file"):
        load(tmp_path)

    path = tmp_path / "config.toml"
    path.write_text("[analysis]\nrandom_frame_count = 12\n")

    def denied(*_args: object, **_kwargs: object) -> str:
        raise PermissionError("sentinel-sensitive-read-detail")

    monkeypatch.setattr(Path, "read_text" if raw else "read_bytes", denied)
    with pytest.raises(ConfigParseError) as exc_info:
        load(path)
    error = exc_info.value
    assert "sentinel-sensitive-read-detail" not in str(error.context.to_dict())
    assert error.__suppress_context__
    assert error.__cause__ is None


@pytest.mark.parametrize("raw", [False, True])
def test_config_acquisition_follows_regular_file_symlink(tmp_path: Path, raw: bool) -> None:
    target = tmp_path / "target.toml"
    target.write_text("[analysis]\nrandom_frame_count = 12\n")
    link = tmp_path / "config.toml"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("file symlinks unavailable on this host")
    loaded = load_raw_config(link).config if raw else load_config(link)
    assert loaded.analysis.random_frame_count == 12


@pytest.mark.parametrize(
    "variable",
    ["FRAME_COMPARE_SLOWPICS", "FRAME_COMPARE_ANALYSIS__USER_FRAMES"],
)
def test_malformed_environment_json_is_sanitized_typed_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    path = tmp_path / "config.toml"
    path.write_text("")
    monkeypatch.setenv(variable, '{"webhook_url":"sentinel-environment-secret"')
    with pytest.raises(ConfigValidationError) as exc_info:
        load_config(path)
    error = exc_info.value
    assert "sentinel-environment-secret" not in str(error.context.to_dict())
    assert error.__suppress_context__
    assert error.__cause__ is None


def test_default_config_location_directory_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config" / "config.toml").mkdir(parents=True)
    with pytest.raises(ConfigParseError, match="regular file"):
        load_config()


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("x = " + "{x=" * 1500 + "0" + "}" * 1500, id="deep"),
        pytest.param("x = " + "1" * 5000, id="integer-limit"),
    ],
)
@pytest.mark.parametrize("raw", [False, True])
def test_parser_limits_are_typed_config_errors(tmp_path: Path, content: str, raw: bool) -> None:
    path = tmp_path / "config.toml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigParseError, match="parser limits"):
        if raw:
            load_raw_config(path)
        else:
            load_config(path)


def test_deep_environment_json_is_typed_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FRAME_COMPARE_TMDB", "[" * 10000)
    with pytest.raises(ConfigValidationError):
        load_config()


def test_raw_config_narrowing_limits_are_typed_at_default_recursion(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[unknown" + ".nested" * 500 + "]\nvalue=1\n", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys, tomllib
from pathlib import Path
from frame_compare.config.errors import ConfigParseError
from frame_compare.config.loader import load_raw_config
assert sys.getrecursionlimit() == 1000
path = Path(sys.argv[1])
tomllib.loads(path.read_text(encoding="utf-8"))
try:
    load_raw_config(path)
except ConfigParseError as error:
    assert error.code == "FC-1002"
    assert error.__suppress_context__ and error.__cause__ is None
else:
    raise AssertionError("raw config nesting must fail through its typed error boundary")
assert sys.getrecursionlimit() == 1000
""",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


@pytest.mark.parametrize(
    "section, field",
    [
        ("slowpics", "timeout_seconds"),
        ("slowpics", "image_upload_timeout_seconds"),
        ("tmdb", "timeout_seconds"),
    ],
)
@pytest.mark.parametrize("source", ["toml", "env"])
def test_nonfinite_timeouts_are_typed_config_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, section: str, field: str, source: str
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(f"[{section}]\n{field} = inf\n" if source == "toml" else "", encoding="utf-8")
    if source == "env":
        monkeypatch.setenv(f"FRAME_COMPARE_{section.upper()}__{field.upper()}", "inf")
    with pytest.raises(ConfigValidationError):
        load_config(path)


@pytest.mark.parametrize(
    "content", ["[tmdb]\nenabled = false\n", "[malformed"], ids=["valid-cwd", "malformed-cwd"]
)
def test_environment_config_never_stats_or_reads_cwd_toml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    content: str,
) -> None:
    from frame_compare.config.loader import load_environment_config

    config_file = tmp_path / "config/config.toml"
    config_file.parent.mkdir()
    config_file.write_text(content)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FRAME_COMPARE_TMDB__ENABLED", "true")
    monkeypatch.setenv("FRAME_COMPARE_RUNTIME__MEMORY_LIMIT_MB", "2048")
    original_stat, original_read = Path.stat, Path.read_bytes

    def stat(path: Path, *args, **kwargs):
        assert path.absolute() != config_file, "environment-only loading must not stat cwd TOML"
        return original_stat(path, *args, **kwargs)

    def read(path: Path):
        assert path.absolute() != config_file, "environment-only loading must not read cwd TOML"
        return original_read(path)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "read_bytes", read)
    config = load_environment_config()
    assert config.tmdb.enabled is True
    assert config.runtime.memory_limit_mb == 2048


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("FRAME_COMPARE_ANALYSIS", "["),
        ("FRAME_COMPARE_ANALYSIS", "[" * 10000),
        ("FRAME_COMPARE_TMDB__TIMEOUT_SECONDS", "inf"),
        ("FRAME_COMPARE_RUNTIME__MEMORY_LIMIT_MB", "1.5"),
    ],
    ids=["malformed-json", "deep-json", "infinite-timeout", "strict-memory"],
)
def test_environment_only_config_keeps_typed_validation_failures(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str,
) -> None:
    from frame_compare.config.loader import load_environment_config

    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigValidationError) as raised:
        load_environment_config()
    assert raised.value.code == "FC-1003"


@pytest.mark.parametrize(
    "variable, content",
    [
        ("FRAME_COMPARE_ANALYSIS", "[" * 2000 + '{"api_key":"sentinel-deep-secret"}' + "]" * 2000),
        ("FRAME_COMPARE_TMDB", "[" * 1000 + '{"api_key":"sentinel-deep-secret"}' + "]" * 1000),
        (
            "FRAME_COMPARE_TMDB",
            '{"api_key":' + '{"nested":' * 1000 + '"sentinel-deep-secret"' + "}" * 1000 + "}",
        ),
    ],
)
@pytest.mark.parametrize("route", ["file", "environment"])
def test_valid_deep_environment_shape_has_bounded_typed_error_at_default_recursion(
    tmp_path: Path, variable: str, content: str, route: str
) -> None:
    path = tmp_path / "config.toml"
    path.write_text("", encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("FRAME_COMPARE_")}
    env[variable] = content
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import json, sys
from pathlib import Path
from frame_compare.config.loader import load_config, load_environment_config
from frame_compare.config.errors import ConfigValidationError
assert sys.getrecursionlimit() == 1000
try:
    if sys.argv[2] == "file":
        load_config(Path(sys.argv[1]))
    else:
        load_environment_config()
except ConfigValidationError as error:
    print(json.dumps(error.context.to_dict()))
else:
    raise AssertionError("invalid section must fail validation")
assert sys.getrecursionlimit() == 1000
""",
            str(path),
            route,
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert "sentinel-deep-secret" not in result.stdout
    payload = json.loads(result.stdout)
    assert payload["code"] == "FC-1003"
    validation_errors = payload["details"]["validation_errors"]
    assert validation_errors[0]["type"] == (
        "string_type" if content.startswith('{"api_key":') else "model_type"
    )
    assert "input" in validation_errors[0]
    assert len(result.stdout) < 4000


@pytest.mark.parametrize("route", ["file", "environment"])
@pytest.mark.parametrize("content", ["[0]", '[{"api_key":"sentinel-shallow-secret"}]'])
def test_shallow_environment_shape_and_valid_control_keep_config_policy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, route: str, content: str
) -> None:
    path = tmp_path / "config.toml"
    path.write_text("", encoding="utf-8")
    from frame_compare.config.loader import load_environment_config

    def load():
        return load_config(path) if route == "file" else load_environment_config()

    monkeypatch.setenv("FRAME_COMPARE_TMDB", '{"enabled":false}')
    assert load().tmdb.enabled is False
    monkeypatch.setenv("FRAME_COMPARE_TMDB", content)
    with pytest.raises(ConfigValidationError) as caught:
        load()
    payload = caught.value.context.to_dict()
    assert payload["code"] == "FC-1003"
    assert "sentinel-shallow-secret" not in json.dumps(payload)


@pytest.mark.parametrize(
    ("is_hentai", "tmdb_id", "remove_after_days"),
    [(True, 123, 30), (False, 456, 0)],
    ids=["true-and-positive-retention", "false-and-zero-retention"],
)
def test_slowpics_environment_decodes_strict_nested_scalars(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    is_hentai: bool,
    tmdb_id: int,
    remove_after_days: int,
) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text('[slowpics]\ntmdb_media_type = "movie"\n', encoding="utf-8")
    values = {
        "is_hentai": is_hentai,
        "tmdb_id": tmdb_id,
        "remove_after_days": remove_after_days,
    }
    strings = {name: str(value).lower() for name, value in values.items()}
    for name, value in strings.items():
        monkeypatch.setenv(f"FRAME_COMPARE_SLOWPICS__{name.upper()}", value)

    config = load_config(config_file)
    assert {name: getattr(config.slowpics, name) for name in values} == values

    for name in strings:
        monkeypatch.delenv(f"FRAME_COMPARE_SLOWPICS__{name.upper()}")
    with monkeypatch.context() as whole_section:
        whole_section.setenv(
            "FRAME_COMPARE_SLOWPICS", json.dumps({"tmdb_media_type": "movie", **values})
        )
        config = load_config(config_file)
        assert {name: getattr(config.slowpics, name) for name in values} == values

        whole_section.setenv(
            "FRAME_COMPARE_SLOWPICS", json.dumps({"tmdb_media_type": "tv", **strings})
        )
        with pytest.raises(ConfigValidationError) as quoted_json_error:
            load_config(config_file)

        # Nested keys win over the whole-section strings; untouched JSON
        # fields still come from the whole section.
        for name, value in strings.items():
            whole_section.setenv(f"FRAME_COMPARE_SLOWPICS__{name.upper()}", value)
        config = load_config(config_file)
        assert {name: getattr(config.slowpics, name) for name in values} == values
        assert config.slowpics.tmdb_media_type == "tv"

    with pytest.raises(ConfigValidationError) as overrides_error:
        load_config(config_file, overrides={"slowpics": {**strings, "tmdb_media_type": "movie"}})
    config_file.write_text(
        '[slowpics]\ntmdb_media_type = "movie"\n'
        + "".join(f'{name} = "{value}"\n' for name, value in strings.items()),
        encoding="utf-8",
    )
    with pytest.raises(ConfigValidationError) as toml_error:
        load_config(config_file)
    for error in (quoted_json_error.value, overrides_error.value, toml_error.value):
        assert all(
            any(item["loc"] == ["slowpics", name] for item in error.validation_errors)
            for name in values
        )
