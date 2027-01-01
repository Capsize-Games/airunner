"""Search provider exports used by internet tools.

Provider modules are imported lazily so importing one backend never
loads another backend's third-party dependencies (offline safety:
an unused backend must not break module import).
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "BaseSearchProvider",
    "ArxivProvider",
    "DuckDuckGoProvider",
    "SearchApiProvider",
    "WebRouterProvider",
]

_LAZY_EXPORTS = {
    "BaseSearchProvider": (
        "airunner_services.tools.search_providers.base_provider",
        "BaseSearchProvider",
    ),
    "ArxivProvider": (
        "airunner_services.tools.search_providers.arxiv_provider",
        "ArxivProvider",
    ),
    "DuckDuckGoProvider": (
        "airunner_services.tools.search_providers.duckduckgo_provider",
        "DuckDuckGoProvider",
    ),
    "SearchApiProvider": (
        "airunner_services.tools.search_providers.searchapi_provider",
        "SearchApiProvider",
    ),
    "WebRouterProvider": (
        "airunner_services.tools.search_providers.webrouter_provider",
        "WebRouterProvider",
    ),
}


def __getattr__(name: str) -> Any:
    """Import one provider module on first attribute access."""
    try:
        module_name, attr = _LAZY_EXPORTS[name]
    except KeyError:
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r}"
        ) from None
    import importlib

    module = importlib.import_module(module_name)
    return getattr(module, attr)
