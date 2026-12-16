"""WebRouter search provider (opt-in, keyless).

WebRouter tries several search services' free tiers in order and returns
the first usable result set. Environment keys are never read, so a user's
own provider API keys are never used here.
"""

import aiohttp

from airunner_services.tools.search_providers.base_provider import (
    BaseSearchProvider,
)
from airunner_services.utils.application.log_hygiene import summarize_text

_SNIPPET_LIMIT = 500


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
        """Perform one keyless WebRouter web search.

        Args:
            query: Search query string
            num_results: Maximum number of results to return
            client: Unused, kept for interface consistency

        Returns:
            List of formatted result dictionaries
        """
        try:
            from web_router import AsyncWebRouter
        except ImportError as exc:
            raise RuntimeError(
                "WebRouter search needs the optional 'webrouter' package: "
                "pip install 'airunner-services[webrouter]'"
            ) from exc

        async with AsyncWebRouter(use_environment=False) as router:
            response = await router.search(
                query,
                max_results=num_results,
                timeout=self._timeout,
                data_apis=False,
            )

        results = []
        for item in response.results[:num_results]:
            url = (item.url or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            snippet = (item.description or item.content or "")[:_SNIPPET_LIMIT]
            results.append(
                self._format_result(
                    title=item.title or url,
                    link=url,
                    snippet=snippet,
                )
            )
        self.logger.info(
            "WebRouter returned %d results for %s",
            len(results),
            summarize_text(query, label="query"),
        )
        return results
