"""Keep local collection names out of the published example inputs."""

import re
from pathlib import Path, PureWindowsPath

import pytest

from tests.public_media_examples import EGRET, EPISODE, HERON, OWL

_MEDIA_EXTENSION = r"(?:mkv|mp4|avi|m2ts|ts)"


def test_first_comparison_uses_public_capture_names(repo_root: Path) -> None:
    guide = (repo_root / "docs/getting-started/first-comparison.md").read_text(encoding="utf-8")
    _check_first_comparison(guide)


def _check_first_comparison(guide: str) -> None:
    trees = re.findall(r"^```text[^\n]*\ncomparison_videos/\n(.*?)^```", guide, re.M | re.S)
    if len(trees) != 1 or {
        re.sub(r"^[├└]──\s+", "", line).strip().strip("'\"") for line in trees[0].splitlines()
    } != {"pq10-reference.ts", "hlg10-comparison.ts"}:
        pytest.fail("Use the public role names in the comparison_videos example.", pytrace=False)

    output = "\n".join(re.findall(r"^```[^\n]*\.fc-output\b[^\n]*\n(.*?)^```", guide, re.M | re.S))
    tokens = re.findall(
        rf"""(?<!\w)(?:'[^'\n]*'|"[^"\n]*")|[^\s,'"]+\.{_MEDIA_EXTENSION}\b""",
        output,
        re.IGNORECASE,
    )
    filenames = set()
    for token in tokens:
        filename = token[1:-1] if token.startswith(("'", '"')) else token
        if re.search(rf"\.{_MEDIA_EXTENSION}$", filename, re.IGNORECASE):
            filenames.add(filename)
    if filenames != {OWL, HERON, EGRET}:
        pytest.fail(
            "Capture the CLI examples using the releases in tests/public_media_examples.py.",
            pytrace=False,
        )

    folders = set(re.findall(r"\bgenerated[/\\]([^/\\\n]+)[/\\]", output))
    if folders != {f"{EPISODE.replace('.', ' ')} - OwL, HERON, EGRET"}:
        pytest.fail("Capture generated paths using the same fictional releases.", pytrace=False)


@pytest.mark.parametrize(
    ("filename", "approved"),
    [
        pytest.param("pq10-reference.ts", True, id="bare"),
        pytest.param('"pq10-reference.ts"', True, id="quoted"),
        pytest.param("private-source.ts", False, id="unapproved"),
    ],
)
def test_first_comparison_input_tree_guard(repo_root: Path, filename: str, approved: bool) -> None:
    guide = (repo_root / "docs/getting-started/first-comparison.md").read_text(encoding="utf-8")
    example = guide.replace("├── pq10-reference.ts", f"├── {filename}", 1)
    if approved:
        _check_first_comparison(example.replace(OWL, f'"{OWL}"'))
    else:
        with pytest.raises(pytest.fail.Exception, match="public role names") as error:
            _check_first_comparison(example)
        assert filename not in str(error.value)


@pytest.mark.parametrize("quote", ['"', "'"])
def test_first_comparison_rejects_private_prefix_in_quoted_capture(
    repo_root: Path, quote: str
) -> None:
    guide = (repo_root / "docs/getting-started/first-comparison.md").read_text(encoding="utf-8")
    filename = f"Private Cut {OWL}"
    with pytest.raises(pytest.fail.Exception, match="Capture the CLI examples") as error:
        _check_first_comparison(guide.replace(OWL, f"{quote}{filename}{quote}", 1))
    assert filename not in str(error.value)


def test_first_comparison_rejects_quoted_filename_after_contraction(repo_root: Path) -> None:
    guide = (repo_root / "docs/getting-started/first-comparison.md").read_text(encoding="utf-8")
    filename = "Family Trip.mkv"
    example = guide.replace(EGRET, f"{EGRET}\nCouldn't read \"{filename}\": 'file is locked'", 1)
    with pytest.raises(pytest.fail.Exception, match="Capture the CLI examples") as error:
        _check_first_comparison(example)
    assert filename not in str(error.value)


def test_benchmark_preparation_uses_role_named_inputs(repo_root: Path) -> None:
    guide = (repo_root / "docs/analysis-performance-validation.md").read_text(encoding="utf-8")
    _check_benchmark_inputs(guide)


def _check_benchmark_inputs(guide: str) -> None:
    commands = "\n".join(re.findall(r"^```powershell\b[^\n]*\n(.*?)^```", guide, re.M | re.S))
    arguments = re.finditer(
        rf"'(?P<single>[^'\n]+\.{_MEDIA_EXTENSION})'"
        rf'|"(?P<double>[^"\n]+\.{_MEDIA_EXTENSION})"'
        rf"""|(?<![^\s(=,;|&])(?P<bare>[^\s'"(),;|&]+\.{_MEDIA_EXTENSION})(?=$|[\s),;|&])""",
        commands,
        re.I,
    )
    inputs = {
        PureWindowsPath(match["single"] or match["double"] or match["bare"]) for match in arguments
    }
    expected = {
        PureWindowsPath("comparison_videos", f"{case}-{role}.mkv")
        for case in ("hdr-film", "animation")
        for role in ("reference", "comparison")
    }
    if inputs != expected:
        pytest.fail(
            "Use the hdr-film and animation reference/comparison input aliases in benchmark commands.",
            pytrace=False,
        )


def test_benchmark_path_guard_accepts_bare_role_paths(repo_root: Path) -> None:
    guide = (repo_root / "docs/analysis-performance-validation.md").read_text(encoding="utf-8")
    approved = r"comparison_videos\hdr-film-reference.mkv"
    quoted = f"'{approved}'"
    assert quoted in guide
    _check_benchmark_inputs(guide.replace(quoted, approved, 1))


@pytest.mark.parametrize(
    "unapproved",
    [
        pytest.param(r"C:\private\local-source.mkv", id="bare"),
        pytest.param('"C:\\private\'s files\\local-source.mkv"', id="quoted"),
        pytest.param("private-source.mkv|Out-Null", id="adjacent-pipe"),
        pytest.param("private-source.mkv;Out-Null", id="adjacent-semicolon"),
    ],
)
def test_benchmark_path_guard_rejects_extra_positional_path(
    repo_root: Path, unapproved: str
) -> None:
    guide = (repo_root / "docs/analysis-performance-validation.md").read_text(encoding="utf-8")
    example = guide.replace(
        "$FilmReference $FilmComparison", f"$FilmReference $FilmComparison {unapproved}", 1
    )
    with pytest.raises(pytest.fail.Exception, match="input aliases") as error:
        _check_benchmark_inputs(example)
    assert unapproved not in str(error.value)
