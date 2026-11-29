"""Pin per-tenant database URL construction (issue #2446).

The tenant URL must preserve the base URL's connection behavior
(TLS flags such as ``sslmode`` and unrelated ``-c`` options) while
keeping the tenant ``search_path`` authoritative for schema isolation.
Passwords travel via driver connect args, never in the rendered URL.
CPU-only; no database connection is opened. Query assertions
round-trip through ``make_url`` so they never depend on URL-encoding
details.
"""

from __future__ import annotations

from sqlalchemy.engine import make_url

from airunner_services.database.session import _tenant_db_url


def _query(rendered: str) -> dict:
    """Return the rendered URL's query mapping as a plain dict."""
    return dict(make_url(rendered).query or {})


def test_tenant_url_preserves_tls_query_params() -> None:
    """``sslmode`` and other flags survive the tenant rewrite."""
    rendered = _tenant_db_url(
        "postgresql://app:s3cret@db.internal:5432/service?sslmode=require",
        "tenant_abc",
    )
    query = _query(rendered)
    assert query["sslmode"] == "require"
    assert query["options"] == "-csearch_path=tenant_abc"
    assert "s3cret" not in rendered


def test_tenant_url_keeps_unrelated_options() -> None:
    """Unrelated ``-c`` flags are kept; the tenant search_path is added."""
    rendered = _tenant_db_url(
        "postgresql://app@db.internal/service"
        "?options=-c%20statement_timeout%3D5000",
        "tenant_abc",
    )
    query = _query(rendered)
    assert (
        query["options"]
        == "-c statement_timeout=5000 -csearch_path=tenant_abc"
    )


def test_tenant_url_replaces_base_search_path() -> None:
    """A base-URL ``search_path`` never leaks into the tenant URL."""
    rendered = _tenant_db_url(
        "postgresql://app@db.internal/service"
        "?options=-c%20search_path%3Dpublic",
        "tenant_xyz",
    )
    query = _query(rendered)
    assert query["options"] == "-csearch_path=tenant_xyz"
