"""Frame Compare credentials that must stay in the owning process."""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Mapping
from typing import Literal

# Both section JSON and nested overrides can carry credentials. Match explicit
# names so unrelated runtime settings (e.g. plugin paths) still reach children.
_CREDENTIAL_NAMES = frozenset(
    {
        "FRAME_COMPARE_SLOWPICS",
        "FRAME_COMPARE_SLOWPICS__WEBHOOK_URL",
        "FRAME_COMPARE_TMDB",
        "FRAME_COMPARE_TMDB__API_KEY",
        "SIGNING_KEY_XML_PATH",
        "WINDOWS_UPDATE_SIGNING_KEY_XML",
        "SOURCE_SIGNING_KEY",
        "SIGNING_KEY_MIGRATION_TOKEN",
    }
)
_SLOWPICS_CREDENTIAL = re.compile(
    r"FRAME_COMPARE_SLOWPICS__(?:API_KEY|TOKEN|API_TOKEN|PASSWORD|COOKIE|SECRET)\Z"
)
_MIN_REDACTED_FRAGMENT_BYTES = 8


def _is_app_credential(name: str) -> bool:
    name = name.upper()
    return name in _CREDENTIAL_NAMES or _SLOWPICS_CREDENTIAL.fullmatch(name) is not None


def child_environment(environment: Mapping[str, str] | None = None) -> dict[str, str]:
    """Filter the complete effective environment after any caller overrides."""
    source = os.environ if environment is None else environment
    return {name: value for name, value in source.items() if not _is_app_credential(name)}


def diagnostic_secrets(environment: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Snapshot app-owned secret values before launching a child."""
    values = {
        value
        for source in (os.environ, environment or {})
        for name, value in source.items()
        if value and _is_app_credential(name)
    }
    return tuple(sorted(values, key=lambda value: (-len(value), value)))


def _truncated_edge_cut(
    output: bytes, encoded_secrets: tuple[bytes, ...], edge: Literal["start", "end"]
) -> int:
    # Match raw bytes so a cut inside a UTF-8 character still removes the fragment.
    fragment_size = 0
    for secret in encoded_secrets:
        min_size = max(_MIN_REDACTED_FRAGMENT_BYTES, fragment_size + 1)
        for size in range(min(len(output), len(secret) - 1), min_size - 1, -1):
            matches = (
                output.startswith(secret[-size:])
                if edge == "start"
                else output.endswith(secret[:size])
            )
            if matches:
                fragment_size = size
                break
    if not fragment_size:
        return 0 if edge == "start" else len(output)

    # Keep complete matches redacted when they overlap the fragment's inner edge.
    cut = fragment_size if edge == "start" else len(output) - fragment_size
    pattern = b"|".join(re.escape(secret) for secret in encoded_secrets)
    for match in re.finditer(pattern, output):
        if match.start() < cut < match.end():
            cut = match.end() if edge == "start" else match.start()
            break
    return cut


def sanitize_diagnostic(
    output: bytes,
    secrets: tuple[str, ...],
    *,
    truncated_edge: Literal["start", "end", "both"] | None = None,
) -> bytes:
    if secrets and truncated_edge is not None:
        encoded_secrets = tuple(value.encode("utf-8", errors="replace") for value in secrets)
        # Match both cuts against the original bytes so overlapping fragments are covered.
        start = (
            0 if truncated_edge == "end" else _truncated_edge_cut(output, encoded_secrets, "start")
        )
        end = (
            len(output)
            if truncated_edge == "start"
            else _truncated_edge_cut(output, encoded_secrets, "end")
        )
        excerpt = output[start:end]
        # A retained excerpt may sit entirely inside a credential.
        if len(excerpt) >= _MIN_REDACTED_FRAGMENT_BYTES and any(
            excerpt in secret for secret in encoded_secrets
        ):
            return b"<redacted>"
        prefix = b"<redacted>" if start else b""
        suffix = b"<redacted>" if end < len(output) and (not start or start < end) else b""
        output = prefix + excerpt + suffix
    text = output.decode("utf-8", errors="replace")
    if secrets:
        pattern = "|".join(re.escape(value) for value in secrets)
        text = re.sub(pattern, "<redacted>", text)
    return "".join(
        char if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cf"} else " "
        for char in text
    ).encode("utf-8")
