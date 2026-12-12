from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from frame_compare.utils.ffmpeg_errors import FFmpegError
from frame_compare.vs.hdr_probe import hdr_metadata_from_stream, probe_admission_headers


@pytest.mark.parametrize("payload", [b"not-json", b"[]"])
def test_probe_admission_headers_rejects_malformed_payload(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    payload: bytes,
) -> None:
    executable = tmp_path.resolve() / "ffprobe"
    monkeypatch.setattr(
        "frame_compare.vs.hdr_probe.run_subprocess",
        lambda argv, **_kwargs: subprocess.CompletedProcess(argv, 0, payload, b""),
    )

    with pytest.raises(FFmpegError) as exc:
        probe_admission_headers(Path("malformed.mkv"), executable, abort=lambda: False)
    assert exc.value.context.details is not None
    assert str(exc.value.context.details["stderr"]).startswith("ffprobe returned invalid json")


@pytest.mark.parametrize(
    "stream, expected",
    [
        pytest.param(
            {
                "color_transfer": " SMPTE2084 ",
                "color_primaries": "bt2020",
                "color_space": "bt2020nc",
            },
            (16, 9, 9),
            id="pq_bt2020",
        ),
        pytest.param(
            {"color_transfer": "bt709", "color_primaries": "bt709", "color_space": "bt709"},
            (1, 1, 1),
            id="explicit_sdr",
        ),
        pytest.param({}, None, id="empty_signal"),
        pytest.param(
            {"color_transfer": "unknown", "color_primaries": "bt2020"},
            (2, 9, 2),
            id="partial_primaries",
        ),
        pytest.param(
            {"color_transfer": "smpte2084", "color_primaries": "unknown"},
            (16, 2, 2),
            id="partial_transfer",
        ),
    ],
)
def test_admitted_hdr_signal_cases(
    stream: dict[str, object], expected: tuple[int, int, int] | None
) -> None:
    metadata = hdr_metadata_from_stream(stream)
    if expected is None:
        assert metadata is None
    else:
        assert metadata is not None
        assert (metadata.transfer, metadata.color_primaries, metadata.matrix) == expected
