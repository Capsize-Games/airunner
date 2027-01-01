"""Web search and scraping tools."""

import asyncio
import ipaddress
import socket
import threading
import time
from typing import Annotated, Any, Callable, Coroutine, Dict, List
from urllib.parse import urlparse

from airunner_services.llm.core.tool_registry import ToolCategory, tool
from airunner_services.llm.tools.research_validation_tools_helpers import (
	prompt_content_rejection_reason,
)
from airunner_common.settings import AIRUNNER_LOG_LEVEL
from airunner_services.downloads.policy import (
	is_duckduckgo_allowed,
	is_searchapi_allowed,
	is_webrouter_allowed,
)
from airunner_services.utils.application.get_logger import get_logger
from airunner_services.utils.application.log_hygiene import (
	fingerprint_value,
	summarize_text,
)

logger = get_logger(__name__, AIRUNNER_LOG_LEVEL)

_last_search_time = 0
_SEARCH_COOLDOWN = 2.0
_cooldown_lock = threading.Lock()

# Local setting that picks the web search backend for search_web.
# "duckduckgo" (default) or "webrouter" (opt-in, keyless; also needs the
# privacy/allow_webrouter switch and the optional "webrouter" extra) or
# "searchapi" (opt-in; also needs the privacy/allow_searchapi switch and the
# SEARCHAPI_API_KEY environment variable).
WEB_SEARCH_PROVIDER_KEY = "search/web_provider"
_WEB_SEARCH_PROVIDERS = ("duckduckgo", "searchapi", "webrouter")


def _respect_search_cooldown(search_label: str) -> None:
	"""Apply rate limiting between successive internet tool requests."""
	global _last_search_time
	with _cooldown_lock:
		time_since_last = time.time() - _last_search_time
		wait_time = _SEARCH_COOLDOWN - time_since_last
		if wait_time > 0:
			logger.info(
				"Rate limiting: waiting %.1fs before %s",
				wait_time,
				search_label,
			)
			time.sleep(wait_time)
		_last_search_time = time.time()


def _run_provider_coro(coro_factory: Callable[[], Coroutine]) -> Any:
	"""Run one provider coroutine with or without a running loop.

	asyncio.run() raises inside a running event loop, so when one is
	already running the coroutine executes on a helper thread with its
	own loop instead.
	"""
	try:
		asyncio.get_running_loop()
		running = True
	except RuntimeError:
		running = False
	if not running:
		return asyncio.run(coro_factory())
	result: dict[str, Any] = {}

	def _runner() -> None:
		try:
			result["value"] = asyncio.run(coro_factory())
		except Exception as exc:
			result["error"] = exc

	worker = threading.Thread(target=_runner, daemon=True)
	worker.start()
	worker.join()
	if "error" in result:
		raise result["error"]
	return result.get("value")


def _filter_injection_search_results(
	results: list[dict], source: str
) -> list[dict]:
	"""Filter records matching known patterns before returning model context."""
	accepted = []
	for result in results:
		if prompt_content_rejection_reason(
			str(result), str(result.get("link") or source)
		) is not None:
			continue
		accepted.append(result)
	return accepted


def _duckduckgo_web_results(query: str, num_results: int = 10) -> list[dict]:
	"""Return DuckDuckGo web results for one query."""
	from airunner_services.tools.search_providers.duckduckgo_provider import (
		DuckDuckGoProvider,
	)

	provider = DuckDuckGoProvider()
	return _run_provider_coro(
		lambda: provider.search(query, num_results=num_results)
	)


def _web_search_provider() -> str:
	"""Return the configured web search backend, DuckDuckGo by default."""
	from airunner_services.config.local_settings_store import get_setting

	raw = get_setting(WEB_SEARCH_PROVIDER_KEY, "duckduckgo")
	value = str(raw or "duckduckgo").strip().lower()
	return value if value in _WEB_SEARCH_PROVIDERS else "duckduckgo"


def _searchapi_web_results(query: str, num_results: int = 10) -> list[dict]:
	"""Return Google web results from SearchApi for one query."""
	from airunner_services.tools.search_providers.searchapi_provider import (
		SearchApiProvider,
	)

	provider = SearchApiProvider()
	return _run_provider_coro(
		lambda: provider.search(query, num_results=num_results)
	)


def _webrouter_web_results(query: str, num_results: int = 10) -> list[dict]:
	"""Return keyless WebRouter web results for one query."""
	from airunner_services.tools.search_providers.webrouter_provider import (
		WebRouterProvider,
	)

	provider = WebRouterProvider()
	return _run_provider_coro(
		lambda: provider.search(query, num_results=num_results)
	)


def _duckduckgo_news_results(
	query: str,
	num_results: int = 10,
) -> list[dict]:
	"""Return DuckDuckGo news results for one query."""
	from airunner_services.tools.search_providers.duckduckgo_provider import (
		DuckDuckGoProvider,
	)

	provider = DuckDuckGoProvider()
	return _run_provider_coro(
		lambda: provider.news_search(query, num_results=num_results)
	)


def validate_scrape_url(url: str) -> str:
	"""Validate one scrape URL against the SSRF gate.

	Only http/https URLs whose hosts resolve exclusively to public
	unicast addresses pass. Loopback, link-local, multicast, reserved
	and cloud metadata addresses are rejected, since this tool fetches
	caller-supplied URLs from an agent context.

	Returns the normalized URL, raising ValueError otherwise.
	"""
	parsed = urlparse((url or "").strip())
	if parsed.scheme not in ("http", "https"):
		raise ValueError(f"Refusing to scrape non-http(s) URL: {url!r}")
	host = parsed.hostname or ""
	if not host:
		raise ValueError(f"Refusing to scrape URL without a host: {url!r}")
	lowered = host.lower()
	if lowered in ("localhost", "metadata.google.internal") or lowered.endswith(
		(".localhost", ".internal", ".local", ".lan", ".home", ".corp")
	):
		raise ValueError(f"Refusing to scrape non-public host: {host!r}")
	try:
		addresses = socket.getaddrinfo(host, None)
	except socket.gaierror as exc:
		raise ValueError(f"Refusing to scrape unresolvable host: {host!r}") from exc
	for _family, _kind, _proto, _canon, sockaddr in addresses:
		try:
			address = ipaddress.ip_address(sockaddr[0])
		except ValueError:
			raise ValueError(
				f"Refusing to scrape unparsable address for host: {host!r}"
			)
		if (
			address.is_loopback
			or address.is_link_local
			or address.is_multicast
			or address.is_reserved
			or address.is_private
			or address.is_unspecified
			or address.is_global is False
		):
			raise ValueError(
				f"Refusing to scrape non-public address {address} "
				f"for host: {host!r}"
			)
	return parsed.geturl()


def _web_search_allowed(provider: str) -> bool:
	"""Return whether the chosen web search backend may be contacted."""
	if provider == "webrouter":
		return is_webrouter_allowed()
	if provider == "searchapi":
		return is_searchapi_allowed()
	return is_duckduckgo_allowed()


def _web_search_fetcher(provider: str):
	"""Return the results function of the chosen web search backend."""
	if provider == "webrouter":
		return _webrouter_web_results
	if provider == "searchapi":
		return _searchapi_web_results
	return _duckduckgo_web_results


@tool(
	name="search_web",
	category=ToolCategory.SEARCH,
	description=(
		"Search the internet for information using DuckDuckGo. "
		"Returns top search results with titles, URLs, and snippets. "
		"Use this to find current information, websites, or answers to questions."
	),
	return_direct=False,
	requires_api=False,
	defer_loading=False,
	keywords=["internet", "google", "duckduckgo", "online", "web", "find"],
	input_examples=[
		{"query": "latest news about artificial intelligence"},
		{"query": "how to install Python on Ubuntu"},
		{"query": "weather forecast for New York"},
	],
)
def search_web(
	query: Annotated[str, "Search query to look up on the internet"],
) -> str:
	"""Search the internet using the configured web search provider."""

	provider = _web_search_provider()
	if not _web_search_allowed(provider):
		logger.info("Web search disabled by privacy settings")
		return {
			"results": [],
			"summary": (
				"Web search is disabled in privacy settings. "
				"You can enable it in Preferences → Privacy & Security → "
				"External Services."
			),
		}

	try:
		_respect_search_cooldown("search")

		logger.info(
			"Searching web (%s)",
			summarize_text(query, label="query"),
		)

		web_results = _web_search_fetcher(provider)(query, num_results=10)
		raw_result_count = len(web_results)
		web_results = _filter_injection_search_results(
			web_results, "web search result"
		)
		logger.info(
			"Retained %d web results; filtered %d matching known patterns",
			len(web_results),
			raw_result_count - len(web_results),
		)

		if not web_results:
			logger.warning("Empty web search results list")
			return {"results": []}

		formatted = _format_web_results(query, web_results)
		return {"results": web_results, "summary": formatted}
	except Exception as exc:
		logger.error("Web search error: %s", exc, exc_info=True)
		return f"Error searching web: {str(exc)}"


def _format_web_results(query: str, results: List[Dict[str, str]]) -> str:
	"""Format one web result list as a readable summary."""
	formatted = f"Web search results for '{query}':\n\n"
	for i, result in enumerate(results[:5], 1):
		title = result.get("title", "N/A")
		link = result.get("link", "#")
		snippet = result.get("snippet", "")[:200]
		formatted += f"{i}. {title}\n"
		formatted += f"   URL: {link}\n"
		if snippet:
			formatted += f"   {snippet}...\n"
		formatted += "\n"
	formatted += "\n" + "=" * 60 + "\n"
	formatted += "📝 NEXT STEPS: You can:\n"
	formatted += (
		"- Use `scrape_website` on a URL to get full article content\n"
	)
	formatted += (
		"- Use `search_web` again with a different query for more info\n"
	)
	formatted += "- Or respond directly if you have enough information\n"
	formatted += "=" * 60 + "\n"
	logger.info("Formatted %d search results", len(results[:5]))
	return formatted


@tool(
	name="search_news",
	category=ToolCategory.SEARCH,
	description=(
		"Search for recent news articles and current events using "
		"DuckDuckGo News. Returns news articles with titles, URLs, "
		"snippets, sources, and dates. ALWAYS use this for current events, "
		"recent decisions, breaking news, or anything time-sensitive. "
		"Better than search_web for: politics, government actions, recent "
		"appointments, etc."
	),
	return_direct=False,
	requires_api=False,
)
def search_news(
	query: Annotated[
		str,
		"News search query - focus on current events and recent information",
	],
) -> str:
	"""Search for recent news articles using DuckDuckGo News."""

	if not is_duckduckgo_allowed():
		logger.info("News search disabled by privacy settings")
		return {
			"results": [],
			"summary": (
				"Web search is disabled in privacy settings. "
				"You can enable it in Preferences → Privacy & Security → "
				"External Services."
			),
		}

	try:
		_respect_search_cooldown("news search")

		logger.info(
			"Searching news (%s)",
			summarize_text(query, label="query"),
		)

		results = _duckduckgo_news_results(query, num_results=10)
		raw_result_count = len(results)
		results = _filter_injection_search_results(
			results, "news search result"
		)

		logger.info(
			"Retained %d news results; filtered %d matching known patterns",
			len(results),
			raw_result_count - len(results),
		)

		if not results:
			logger.warning("No news results returned")
			return {"results": []}

		formatted = _format_news_results(query, results)
		logger.info("Formatted %d news results", len(results[:7]))
		return {"results": results, "summary": formatted}
	except Exception as exc:
		logger.error("News search error: %s", exc, exc_info=True)
		return f"Error searching news: {str(exc)}"


def _format_news_results(query: str, results: list) -> str:
    """Render the numbered news summary with next-step guidance."""
    formatted = f"Recent news articles for '{query}':\n\n"
    for i, result in enumerate(results[:7], 1):
        title = result.get("title", "N/A")
        link = result.get("link", "#")
        snippet = result.get("snippet", "")[:250]
        source = result.get("source", "Unknown source")
        date = result.get("date", "")

        formatted += f"{i}. {title}\n"
        formatted += f"   Source: {source}"
        if date:
            formatted += f" | Date: {date}"
        formatted += f"\n   URL: {link}\n"
        if snippet:
            formatted += f"   {snippet}...\n"
        formatted += "\n"

    formatted += "\n" + "=" * 60 + "\n"
    formatted += "📝 NEXT STEPS: You can:\n"
    formatted += (
        "- Use `scrape_website` on a URL to get full article content\n"
    )
    formatted += (
        "- Use `search_news` again with a different query for more info\n"
    )
    formatted += "- Or respond directly if you have enough information\n"
    formatted += "=" * 60 + "\n"
    return formatted


@tool(
	name="scrape_website",
	category=ToolCategory.SEARCH,
	description=(
		"Scrape and extract clean text content from a website URL. "
		"Automatically removes boilerplate, navigation, ads, and footer "
		"elements. Returns only the main content of the page. Use this to "
		"read articles, blog posts, documentation, or any web page content."
	),
	return_direct=False,
	requires_api=False,
)
def _scrape_extracted_content(safe_url: str, url: str) -> dict:
	"""Extract, screen, and annotate one scraped page's content."""
	from airunner_services.tools.web_content_extractor import (
		WebContentExtractor,
	)

	result = WebContentExtractor.fetch_and_extract_with_metadata(
		safe_url,
		use_cache=True,
	)
	if result and result.get("content"):
		rejection_reason = prompt_content_rejection_reason(
			str(result), safe_url
		)
		if rejection_reason is not None:
			return {"content": None, "error": rejection_reason}
		logger.info(
			"Extracted %d characters from scraped website",
			len(result["content"]),
		)
		logger.info("Title: %s", result.get("title", "N/A"))
		result["_instructions"] = (
			"📝 IMPORTANT: Use this content to answer the user's original "
			"question. Optionally, use record_knowledge() to save key "
			"facts for future reference."
		)
		return result
	return {
		"content": None,
		"error": (
			f"Could not extract content from {url}. The page may be empty, "
			"require JavaScript, or be blocking scrapers."
		),
	}


def scrape_website(
	url: Annotated[
		str,
		"Website URL to scrape content from (must include http:// or https://)",
	],
) -> dict:
	"""Scrape and extract clean content with metadata from a website."""
	logger.info(
		"Scraping website (%s)",
		fingerprint_value(url, label="url"),
	)

	try:
		safe_url = validate_scrape_url(url)
	except ValueError as exc:
		logger.warning(
			"Refusing to scrape URL (%s): %s",
			fingerprint_value(url, label="url"),
			exc,
		)
		return {"content": None, "error": str(exc)}

	try:
		return _scrape_extracted_content(safe_url, url)
	except Exception as exc:
		logger.error(
			"Web scraping error (%s): %s",
			fingerprint_value(url, label="url"),
			exc,
			exc_info=True,
		)
		return {"content": None, "error": f"Error scraping {url}: {str(exc)}"}