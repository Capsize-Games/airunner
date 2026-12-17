"""WebRouter search provider (opt-in, keyless).

WebRouter tries several search services' free tiers in order and returns
the first usable result set. Environment keys are never read, so a user's
own provider API keys are never used here.
"""

from urllib.parse import urlparse

import aiohttp

from airunner_services.tools.search_providers.base_provider import (
    BaseSearchProvider,
)
from airunner_services.utils.application.log_hygiene import summarize_text

_SNIPPET_LIMIT = 500


def _is_http_url(url: str) -> bool:
    """Return whether ``url`` is an http(s) URL with a non-empty host."""
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


class WebRouterProvider(BaseSearchProvider):
    """Keyless web search through the optional ``webrouter`` package."""

    def __init__(self, timeout: float = 20.0):
        """Initialize the provider.

        Args:
            timeout: One deadline in seconds for the whole WebRouter search.
        """
        super().__init__()
        self._timeout = timeout

    async def search(
        self,
        query: str,
        num_results: int = 10,
        client: aiohttp.ClientSession | None = None,
    ) -> list[dict[str, str]]:
        """Search keylessly; ``client`` is unused (interface parity)."""
        if num_results <= 0:
            return []
        response = await self._fetch(query, num_results)
        results = self._to_results(response, num_results)
        self.logger.info(
            "WebRouter returned %d results for %s",
            len(results),
            summarize_text(query, label="query"),
        )
        return results

    async def _fetch(self, query: str, num_results: int):
        """Run one keyless search; environment keys are never read."""
        router_class = _router_class()
        async with router_class(use_environment=False) as router:
            return await router.search(
                query,
                max_results=num_results,
                timeout=self._timeout,
                data_apis=False,
            )

    def _to_results(self, response, num_results: int) -> list[dict[str, str]]:
        """Keep http(s) results only, formatted like other providers."""
        items = getattr(response, "results", None) or []
        results: list[dict[str, str]] = []
        for item in items:
            if len(results) >= num_results:
                break
            url = str(getattr(item, "url", "") or "").strip()
            if not _is_http_url(url):
                continue
            title = str(getattr(item, "title", "") or "").strip() or url
            raw_snippet = (
                getattr(item, "description", None)
                or getattr(item, "content", None)
                or ""
            )
            snippet = str(raw_snippet)[:_SNIPPET_LIMIT]
            results.append(
                self._format_result(title=title, link=url, snippet=snippet)
            )
        return results


def _router_class():
    """Import ``AsyncWebRouter`` lazily, with an install hint if missing."""
    try:
        from web_router import AsyncWebRouter
    except ImportError as exc:
        raise RuntimeError(
            "WebRouter search needs the optional 'webrouter' package: "
            "pip install 'airunner-services[webrouter]'"
        ) from exc
    return AsyncWebRouter
