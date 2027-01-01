"""SearchApi search provider (opt-in, needs an API key).

Returns Google results from https://www.searchapi.io. Rows are rebuilt from
their text fields only, because they can also carry inline base64 images.
"""

import json
import os
from typing import Any
from urllib.parse import urlparse

import aiohttp

from airunner_services.tools.search_providers.base_provider import (
    BaseSearchProvider,
)
from airunner_services.utils.application.log_hygiene import summarize_text

API_KEY_ENV = "SEARCHAPI_API_KEY"
_API_URL = "https://www.searchapi.io/api/v1/search"
_SNIPPET_LIMIT = 500
_TITLE_LIMIT = 300
_NO_RESULTS = "didn't return any results"
_HTTP_ERRORS = {
    401: f"SearchApi rejected the key in {API_KEY_ENV}",
    429: "SearchApi rate limit reached",
}


class SearchApiProvider(BaseSearchProvider):
    """Google web search through SearchApi."""

    async def search(
        self,
        query: str,
        num_results: int = 10,
        client: aiohttp.ClientSession | None = None,
    ) -> list[dict[str, str]]:
        """Return Google results, or raise a RuntimeError without the key."""
        if num_results <= 0:
            return []
        rows = _rows(await self._fetch(query, client))
        results = self._to_results(rows, num_results)
        summary = summarize_text(query, label="query")
        self.logger.info("SearchApi: %d results, %s", len(results), summary)
        return results

    async def _fetch(
        self, query: str, client: aiohttp.ClientSession | None
    ) -> Any:
        """Call SearchApi with ``client``, or with a new session."""
        key = _api_key()
        try:
            if client is not None:
                return await _request(client, query, key)
            async with await self.get_async_client() as session:
                return await _request(session, query, key)
        except TimeoutError:
            message = "SearchApi request timed out"
        except (aiohttp.ClientError, json.JSONDecodeError, UnicodeError):
            message = "SearchApi request failed"
        raise RuntimeError(message)

    def _to_results(
        self, rows: list[Any], num_results: int
    ) -> list[dict[str, str]]:
        """Copy title, link, snippet and date of usable rows."""
        results: list[dict[str, str]] = []
        for row in rows:
            link = _text(row, "link")
            if not _is_http_url(link):
                continue
            result = self._format_result(
                title=_title(row, link),
                link=link,
                snippet=_text(row, "snippet")[:_SNIPPET_LIMIT],
                date=_text(row, "date"),
            )
            results.append(result)
        return results[:num_results]


def _api_key() -> str:
    """Return the configured key, or explain how to set it."""
    key = os.getenv(API_KEY_ENV, "").strip()
    if not key:
        raise RuntimeError(
            f"SearchApi search needs the {API_KEY_ENV} environment variable"
        )
    return key


async def _request(
    session: aiohttp.ClientSession, query: str, key: str
) -> Any:
    """Send one search; redirects are refused so the key stays put."""
    async with session.get(
        _API_URL,
        params={"engine": "google", "q": query},
        headers={"Authorization": f"Bearer {key}"},
        allow_redirects=False,
    ) as response:
        if response.status != 200:
            reason = _HTTP_ERRORS.get(
                response.status, f"SearchApi returned HTTP {response.status}"
            )
            raise RuntimeError(reason)
        return json.loads(await response.text())


def _rows(payload: Any) -> list[Any]:
    """Return the organic rows; a failure inside a 200 answer is an error."""
    body = payload if isinstance(payload, dict) else {}
    error = body.get("error")
    if isinstance(error, str) and _NO_RESULTS in error:
        return []
    rows = body.get("organic_results")
    if not error and isinstance(rows, list):
        return rows
    metadata = body.get("search_metadata")
    status = metadata.get("status") if isinstance(metadata, dict) else None
    if not error and rows is None and status == "Success":
        return []
    raise RuntimeError("SearchApi could not complete the search")


def _text(row: Any, field: str) -> str:
    """Return one text field, or an empty string for anything else."""
    value = row.get(field) if isinstance(row, dict) else None
    return value.strip() if isinstance(value, str) else ""


def _is_http_url(url: str) -> bool:
    """Return whether ``url`` is an http(s) URL with a non-empty host."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _title(row: Any, link: str) -> str:
    """Return the title, naming the site behind a Google redirect link."""
    title = _text(row, "title")[:_TITLE_LIMIT] or link
    parsed = urlparse(link)
    is_redirect = (
        parsed.hostname in ("google.com", "www.google.com")
        and parsed.path == "/goto"
    )
    site = _text(row, "domain")
    return f"{title} ({site})" if is_redirect and site else title
