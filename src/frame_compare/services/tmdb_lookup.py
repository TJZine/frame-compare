"""TMDB metadata lookup service."""

import re
from collections.abc import Mapping
from datetime import date
from typing import Literal, cast

import httpx

from frame_compare.services.errors import TmdbError, TmdbRateLimitedError
from frame_compare.services.tmdb_cache import TmdbCache
from frame_compare.services.types import MetadataConfig, ParsedMetadata, TmdbMetadata
from frame_compare.utils.http_logging import hide_transport_logs

type _TmdbMediaType = Literal["movie", "tv"]


TMDB_API_BASE_URL = "https://api.themoviedb.org/3"
TMDB_MULTI_SEARCH_URL = f"{TMDB_API_BASE_URL}/search/multi"
TMDB_MOVIE_SEARCH_URL = f"{TMDB_API_BASE_URL}/search/movie"
TMDB_TV_SEARCH_URL = f"{TMDB_API_BASE_URL}/search/tv"
TMDB_KEY_REGEX = re.compile(r"^[0-9a-fA-F]{32}$")


def _build_search_params(
    parsed: ParsedMetadata,
    api_key: str,
    *,
    year_param_name: str = "year",
) -> dict[str, str | int]:
    params: dict[str, str | int] = {
        "api_key": api_key,
        "query": parsed.title,
        "language": "en-US",
        "page": 1,
        "include_adult": "false",
    }
    if parsed.year:
        params[year_param_name] = parsed.year
    return params


async def _request_tmdb_search(
    url: str,
    params: Mapping[str, str | int],
    config: MetadataConfig,
    client: httpx.AsyncClient,
) -> httpx.Response:
    with hide_transport_logs():
        return await client.get(
            url,
            params=params,
            timeout=config.timeout_seconds,
        )


def _raise_for_tmdb_response(response: httpx.Response) -> None:
    if response.status_code == 401:
        raise TmdbError("Invalid API key")
    if response.status_code == 429:
        raise TmdbRateLimitedError()
    if response.status_code >= 500:
        raise TmdbError(f"TMDB service error: {response.status_code}")

    response.raise_for_status()


def _decode_tmdb_json(response: httpx.Response) -> object:
    return response.json()


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _tmdb_id(value: object) -> int | None:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            value = int(value)
        except ValueError:
            return None
    return value if type(value) is int and value > 0 else None


def _tmdb_result_year(item: Mapping[str, object], media_type: _TmdbMediaType) -> int | None:
    date_key = "release_date" if media_type == "movie" else "first_air_date"
    date_text = item.get(date_key)
    if date_text is None or date_text == "":
        return 0
    if not isinstance(date_text, str):
        return None
    try:
        parsed = date.fromisoformat(date_text)
    except ValueError:
        return None
    return parsed.year if parsed.isoformat() == date_text else None


def _normalize_media_type(value: object) -> _TmdbMediaType | None:
    if value == "movie":
        return "movie"
    if value == "tv":
        return "tv"
    return None


def _map_tmdb_result(
    item: Mapping[str, object],
    endpoint_media_type: _TmdbMediaType | None = None,
) -> TmdbMetadata | None:
    media_type = endpoint_media_type or _normalize_media_type(item.get("media_type"))
    if media_type is None:
        return None

    tmdb_id = _tmdb_id(item.get("id"))
    year = _tmdb_result_year(item, media_type)
    if tmdb_id is None or year is None:
        return None

    title = _optional_str(item.get("title"))
    if title is None or not title.strip():
        title = _optional_str(item.get("name"))
    if title is None or not title.strip():
        return None
    original_title = (_optional_str(item.get("original_title")) or "").strip() or (
        _optional_str(item.get("original_name")) or ""
    ).strip()

    return TmdbMetadata(
        tmdb_id=tmdb_id,
        title=title,
        original_title=original_title,
        year=year,
        media_type=media_type,
        original_language=_optional_str(item.get("original_language")),
    )


def _map_tmdb_results(
    data: object,
    *,
    endpoint_media_type: _TmdbMediaType | None = None,
) -> tuple[list[TmdbMetadata], bool]:
    """Map search results, caching only structurally complete responses."""
    if not isinstance(data, dict):
        raise TmdbError("Malformed TMDB response")

    data_dict = cast(dict[str, object], data)
    results_raw = data_dict.get("results", [])
    if not isinstance(results_raw, list):
        raise TmdbError("Malformed TMDB response")

    cacheable = "results" in data_dict
    mapped_results: list[TmdbMetadata] = []
    for item in cast(list[object], results_raw):
        if not isinstance(item, dict):
            cacheable = False
            continue
        typed_item = cast(dict[str, object], item)
        if endpoint_media_type is None and typed_item.get("media_type") == "person":
            name = _optional_str(typed_item.get("name"))
            if _tmdb_id(typed_item.get("id")) is None or not (name and name.strip()):
                cacheable = False
            continue
        metadata = _map_tmdb_result(typed_item, endpoint_media_type=endpoint_media_type)
        if metadata is None:
            cacheable = False
        else:
            mapped_results.append(metadata)
    return mapped_results, cacheable


def _map_tmdb_alternative_titles(
    data: object,
    media_type: _TmdbMediaType,
) -> list[str]:
    if not isinstance(data, dict):
        return []

    data_dict = cast(dict[str, object], data)
    key = "titles" if media_type == "movie" else "results"
    titles_raw = data_dict.get(key, [])
    if not isinstance(titles_raw, list):
        return []

    titles: list[str] = []
    for item in cast(list[object], titles_raw):
        if not isinstance(item, dict):
            continue
        title = _optional_str(cast(dict[str, object], item).get("title"))
        if title:
            titles.append(title)

    return titles


def _map_tmdb_alternative_titles_with_cacheability(
    data: object,
    media_type: _TmdbMediaType,
) -> tuple[list[str], bool]:
    """Map alternative titles and reject incomplete containers for caching."""
    titles = _map_tmdb_alternative_titles(data, media_type)
    if not isinstance(data, dict):
        return titles, False
    key = "titles" if media_type == "movie" else "results"
    titles_raw = cast(dict[str, object], data).get(key)
    if not isinstance(titles_raw, list):
        return titles, False
    cacheable = all(
        isinstance(item, dict)
        and isinstance(cast(dict[str, object], item).get("title"), str)
        and bool(cast(dict[str, object], item).get("title"))
        for item in cast(list[object], titles_raw)
    )
    return titles, cacheable


def _build_alternative_titles_url(tmdb_id: int, media_type: _TmdbMediaType) -> str:
    return f"{TMDB_API_BASE_URL}/{media_type}/{tmdb_id}/alternative_titles"


def _validate_tmdb_api_key(config: MetadataConfig) -> str | None:
    api_key = config.api_key
    if api_key is None:
        return None

    if not is_valid_tmdb_api_key(api_key):
        raise TmdbError("Invalid API key format")

    return api_key


async def _request_tmdb_json(
    url: str,
    params: Mapping[str, str | int],
    config: MetadataConfig,
    client: httpx.AsyncClient,
) -> object:
    failure: TmdbError | None = None
    try:
        response = await _request_tmdb_search(url, params, config, client)
        _raise_for_tmdb_response(response)
        return _decode_tmdb_json(response)
    except httpx.TimeoutException:
        failure = TmdbError("Request timed out")
    except httpx.RequestError:
        failure = TmdbError("Request failed")
    except httpx.HTTPStatusError as exc:
        failure = TmdbError(f"HTTP error occurred: {exc.response.status_code}")
    except Exception as exc:
        if isinstance(exc, TmdbError | TmdbRateLimitedError):
            raise
        failure = TmdbError("Unexpected error during TMDB lookup")

    # Raise after leaving the handler so the raw HTTPX exception and its
    # credential-bearing request URL are not retained as exception context.
    raise failure


async def _search_tmdb_endpoint(
    parsed: ParsedMetadata,
    config: MetadataConfig,
    client: httpx.AsyncClient,
    *,
    url: str,
    endpoint_media_type: _TmdbMediaType | None = None,
    cache: TmdbCache | None = None,
) -> list[TmdbMetadata]:
    api_key = _validate_tmdb_api_key(config)
    if api_key is None:
        return []

    year_param_name = "first_air_date_year" if endpoint_media_type == "tv" else "year"
    params = _build_search_params(parsed, api_key, year_param_name=year_param_name)
    if cache is not None:
        cached = cache.get_search(url, params)
        if cached is not None:
            return cached
    data = await _request_tmdb_json(url, params, config, client)
    results, cacheable = _map_tmdb_results(
        data,
        endpoint_media_type=endpoint_media_type,
    )
    if cache is not None and cacheable:
        await cache.store_search(url, params, results)
    return results


async def search_tmdb(
    parsed: ParsedMetadata,
    config: MetadataConfig,
    client: httpx.AsyncClient,
    *,
    cache: TmdbCache | None = None,
) -> list[TmdbMetadata]:
    return await _search_tmdb_endpoint(
        parsed,
        config,
        client,
        url=TMDB_MULTI_SEARCH_URL,
        cache=cache,
    )


async def search_tmdb_movie(
    parsed: ParsedMetadata,
    config: MetadataConfig,
    client: httpx.AsyncClient,
    *,
    cache: TmdbCache | None = None,
) -> list[TmdbMetadata]:
    return await _search_tmdb_endpoint(
        parsed,
        config,
        client,
        url=TMDB_MOVIE_SEARCH_URL,
        endpoint_media_type="movie",
        cache=cache,
    )


async def search_tmdb_tv(
    parsed: ParsedMetadata,
    config: MetadataConfig,
    client: httpx.AsyncClient,
    *,
    cache: TmdbCache | None = None,
) -> list[TmdbMetadata]:
    return await _search_tmdb_endpoint(
        parsed,
        config,
        client,
        url=TMDB_TV_SEARCH_URL,
        endpoint_media_type="tv",
        cache=cache,
    )


async def fetch_tmdb_alternative_titles(
    tmdb_id: int,
    media_type: _TmdbMediaType,
    config: MetadataConfig,
    client: httpx.AsyncClient,
    *,
    cache: TmdbCache | None = None,
) -> list[str]:
    api_key = _validate_tmdb_api_key(config)
    if api_key is None:
        return []

    url = _build_alternative_titles_url(tmdb_id, media_type)
    params = {"api_key": api_key}
    if cache is not None:
        cached = cache.get_alternative_titles(url, params)
        if cached is not None:
            return cached
    data = await _request_tmdb_json(url, params, config, client)
    titles, cacheable = _map_tmdb_alternative_titles_with_cacheability(data, media_type)
    if cache is not None and cacheable:
        await cache.store_alternative_titles(url, params, titles)
    return titles


def is_valid_tmdb_api_key(api_key: str) -> bool:
    """Return whether a TMDB API key matches the API v3 key format."""
    return TMDB_KEY_REGEX.fullmatch(api_key) is not None
