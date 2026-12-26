import pytest

import frame_compare.services.metadata_parsing as metadata_parsing
from frame_compare.services.metadata import parse_filename
from frame_compare.services.types import ParsedMetadata


def test_guessit_dependency_parses_supported_episode_filename() -> None:
    filename = "Example.Show.S01E08.Episode.Title.1080p.WEB-DL-GROUP.mkv"
    result = metadata_parsing.parse_filename(
        filename,
        parser_priority="guessit",
        alternate_policy="fallback",
    )

    assert result == ParsedMetadata(
        title="Example Show",
        season=1,
        episode=8,
        episode_title="Episode Title",
        release_group="GROUP",
        source="Web",
        resolution="1080p",
    )
    canonical, release = metadata_parsing.parse_filename_with_release_identity(filename)
    assert canonical == result
    assert release.content.season == 1
    assert release.content.episode == 8


@pytest.mark.parametrize(
    ("filename", "parser_priority", "title", "year"),
    [
        ("Example Feature 2 (2010) Bluray-1080p.mkv", "auto", "Example Feature 2", 2010),
        ("Example.Feature.13.1995.1080p.BluRay.x264-GROUP.mkv", "auto", "Example Feature 13", 1995),
        ("Show ②.mkv", "anitopy", "Show", None),
    ],
    ids=["spaced-movie", "dotted-movie", "circled-digit"],
)
def test_metadata_parsing_does_not_infer_episodes_from_title_numbers(
    filename: str,
    parser_priority: metadata_parsing.ParserPriority,
    title: str,
    year: int | None,
) -> None:
    parsed = metadata_parsing.parse_filename(filename, parser_priority=parser_priority)
    canonical, release = metadata_parsing.parse_filename_with_release_identity(
        filename, parser_priority=parser_priority
    )

    for metadata in (parsed, canonical, release.content):
        assert metadata.title == title
        assert metadata.year == year
        assert metadata.season is None
        assert metadata.episode is None


def test_bracketed_movie_number_is_not_an_episode() -> None:
    canonical, release = metadata_parsing.parse_filename_with_release_identity(
        "[Grp] Example Feature 2 (2010) [1080p].mkv"
    )

    assert canonical.year == release.content.year == 2010
    assert canonical.episode is None
    assert release.content.episode is None


@pytest.mark.parametrize(
    ("filename", "title"),
    [
        ("[Grp] Example Feature 2 (2010) [1080p].mkv", "Example Feature 2"),
        ("[Grp] Show Name 5 [1080p].mkv", "Show Name"),
    ],
    ids=["dated-movie", "undated-number"],
)
def test_bracketed_title_keeps_its_number_only_with_a_year(filename: str, title: str) -> None:
    parsed = metadata_parsing.parse_filename(filename)

    assert parsed.title == title
    assert parsed.episode is None


def test_metadata_parsing_merges_release_group_but_not_episode_after_guessit_title(mocker) -> None:
    mocker.patch(
        "frame_compare.services.metadata_parsing.guessit",
        return_value={
            "title": "Movie.Name",
            "year": "2024",
            "screen_size": "2160p",
        },
    )
    mocker.patch(
        "frame_compare.services.metadata_parsing.anitopy.parse",
        return_value={
            "anime_title": "Alternate Title",
            "episode_number": "07",
            "release_group": "SubsPlease",
        },
    )

    result = metadata_parsing.parse_filename("Movie.Name.2024.E07.2160p.mkv")

    assert result == ParsedMetadata(
        title="Movie Name",
        year=2024,
        release_group="SubsPlease",
        resolution="2160p",
    )
    assert parse_filename is metadata_parsing.parse_filename


def test_metadata_parsing_direct_module_uses_anitopy_first_for_bracketed_names(
    mocker,
) -> None:
    def fake_anitopy_parse(filename: str) -> dict[str, object]:
        assert filename == "[Group] Anime_Title - 03.mkv"
        return {
            "anime_title": "Anime_Title",
            "episode_number": 3,
            "release_group": "Group",
        }

    def fake_guessit(filename: str) -> dict[str, object]:
        assert filename == "[Group] Anime_Title - 03.mkv"
        return {
            "title": "Western Title",
            "year": 2022,
            "episode": 99,
            "release_group": "Wrong Group",
            "source": "Blu-ray",
            "screen_size": "1080p",
        }

    mocker.patch("frame_compare.services.metadata_parsing.anitopy.parse", fake_anitopy_parse)
    mocker.patch("frame_compare.services.metadata_parsing.guessit", fake_guessit)

    result = metadata_parsing.parse_filename("[Group] Anime_Title - 03.mkv")

    assert result.title == "Anime Title"
    assert result.year == 2022
    assert result.episode == 3
    assert result.release_group == "Group"
    assert result.source == "Blu-ray"
    assert result.resolution == "1080p"


def test_metadata_parsing_fallback_policy_stops_after_successful_primary(mocker) -> None:
    calls: list[str] = []

    def fake_anitopy(_filename: str) -> dict[str, object]:
        calls.append("anitopy")
        return {
            "anime_title": "Anime",
            "episode_number": 4,
            "episode_title": "The Arrival",
        }

    def fake_guessit(_filename: str) -> dict[str, object]:
        calls.append("guessit")
        return {"title": "Fallback", "season": 1, "episode": 99}

    mocker.patch("frame_compare.services.metadata_parsing.anitopy.parse", fake_anitopy)
    mocker.patch("frame_compare.services.metadata_parsing.guessit", fake_guessit)

    result = metadata_parsing.parse_filename("show.mkv", parser_priority="anitopy")

    assert calls == ["anitopy", "guessit"]
    assert result.title == "Anime"
    assert result.season == 1
    assert result.episode == 4
    assert result.episode_title == "The Arrival"

    calls.clear()
    result = metadata_parsing.parse_filename(
        "show.mkv",
        parser_priority="anitopy",
        alternate_policy="fallback",
    )

    assert calls == ["anitopy"]
    assert result.title == "Anime"
    assert result.season is None
    assert result.episode == 4
    assert result.episode_title == "The Arrival"


def test_metadata_parsing_fallback_policy_uses_alternate_for_missing_primary_title(
    mocker,
) -> None:
    calls: list[str] = []

    def fake_anitopy(_filename: str) -> dict[str, object]:
        calls.append("anitopy")
        return {"episode_number": 4}

    def fake_guessit(_filename: str) -> dict[str, object]:
        calls.append("guessit")
        return {"title": "Fallback", "season": 1}

    mocker.patch("frame_compare.services.metadata_parsing.anitopy.parse", fake_anitopy)
    mocker.patch("frame_compare.services.metadata_parsing.guessit", fake_guessit)

    result = metadata_parsing.parse_filename(
        "show.mkv",
        parser_priority="anitopy",
        alternate_policy="fallback",
    )

    assert calls == ["anitopy", "guessit"]
    assert result.title == "Fallback"
    assert result.season == 1
    assert result.episode == 4


def test_metadata_parsing_fallback_policy_replaces_unusable_primary_title(mocker) -> None:
    mocker.patch(
        "frame_compare.services.metadata_parsing.anitopy.parse",
        return_value={"anime_title": "---", "episode_number": 4},
    )
    mocker.patch(
        "frame_compare.services.metadata_parsing.guessit",
        return_value={"title": "Fallback"},
    )

    result = metadata_parsing.parse_filename(
        "show.mkv",
        parser_priority="anitopy",
        alternate_policy="fallback",
    )

    assert result.title == "Fallback"
    assert result.episode == 4


def test_metadata_parsing_fallback_policy_rejects_malformed_primary_fields(mocker) -> None:
    calls: list[str] = []

    def fake_anitopy(_filename: str) -> dict[str, object]:
        calls.append("anitopy")
        return {
            "anime_title": {"unexpected": "mapping"},
            "episode_number": True,
            "release_group": {"unexpected": "mapping"},
        }

    def fake_guessit(_filename: str) -> dict[str, object]:
        calls.append("guessit")
        return {"title": "Fallback", "episode": 2, "release_group": "Group"}

    mocker.patch("frame_compare.services.metadata_parsing.anitopy.parse", fake_anitopy)
    mocker.patch("frame_compare.services.metadata_parsing.guessit", fake_guessit)

    result = metadata_parsing.parse_filename(
        "show.mkv",
        parser_priority="anitopy",
        alternate_policy="fallback",
    )

    assert calls == ["anitopy", "guessit"]
    assert result.title == "Fallback"
    assert result.episode == 2
    assert result.release_group == "Group"


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        (
            "[Grp] Show Name - 05 [1080p].mkv",
            ParsedMetadata(
                title="Show Name",
                episode=5,
                release_group="Grp",
                resolution="1080p",
            ),
        ),
        (
            "[Group] Show S02E03 [1080p].mkv",
            ParsedMetadata(
                title="Show",
                season=2,
                episode=3,
                release_group="Group",
                resolution="1080p",
            ),
        ),
        (
            "[Group] Movie (2024) [1080p].mkv",
            ParsedMetadata(
                title="Movie",
                year=2024,
                release_group="Group",
                resolution="1080p",
            ),
        ),
    ],
)
def test_metadata_parsing_direct_module_reads_real_anitopy_fields(
    filename: str,
    expected: ParsedMetadata,
) -> None:
    assert (
        metadata_parsing.parse_filename(
            filename,
            parser_priority="anitopy",
            alternate_policy="fallback",
        )
        == expected
    )
    canonical, release = metadata_parsing.parse_filename_with_release_identity(filename)
    assert canonical == expected
    assert release.content.season == expected.season
    assert release.content.episode == expected.episode


def test_metadata_parsing_fallback_policy_recovers_from_primary_exception(mocker) -> None:
    def fake_anitopy(_filename: str) -> dict[str, object]:
        raise RuntimeError("parser failed")

    mocker.patch("frame_compare.services.metadata_parsing.anitopy.parse", fake_anitopy)
    mocker.patch(
        "frame_compare.services.metadata_parsing.guessit",
        return_value={"title": "Fallback"},
    )

    result = metadata_parsing.parse_filename(
        "show.mkv",
        parser_priority="anitopy",
        alternate_policy="fallback",
    )

    assert result.title == "Fallback"
