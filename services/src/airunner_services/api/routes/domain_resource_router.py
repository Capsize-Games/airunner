"""Router factory for resource-oriented domain routes."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter

from .domain_resource_contracts import DeleteRequest, MutationRequest, QueryRequest
from .domain_resource_store import (
    create_record,
    delete_record,
    delete_records,
    get_layer_record,
    get_singleton,
    query_records,
    records_to_delete,
    update_record,
)


def build_domain_router(domain: str) -> APIRouter:
    """Build one router for a domain resource namespace."""
    router = APIRouter()
    _register_singleton_routes(router, domain)
    _register_layer_routes(router, domain)
    _register_record_routes(router, domain)
    _register_delete_routes(router, domain)
    return router


def _register_singleton_routes(router: APIRouter, domain: str) -> None:
    """Register the singleton read/write routes for one domain."""

    @router.get("/resources/{resource}/singleton")
    async def get_singleton_route(
        resource: str,
        create_if_missing: bool = True,
    ) -> Dict[str, Any]:
        """Return one singleton resource for this domain."""
        return get_singleton(
            domain,
            resource,
            create_if_missing=create_if_missing,
        )

    @router.put("/resources/{resource}/singleton")
    async def update_singleton(
        resource: str,
        body: MutationRequest,
    ) -> Dict[str, Any]:
        """Create or update one singleton resource for this domain."""
        record = get_singleton(domain, resource, create_if_missing=True).get("record")
        if record is None:
            return create_record(domain, resource, body)
        return update_record(domain, resource, int(record["id"]), body)


def _register_layer_routes(router: APIRouter, domain: str) -> None:
    """Register the layer read/write routes for one domain."""

    @router.get("/resources/{resource}/layers/{layer_id}")
    async def get_layer_resource(
        resource: str,
        layer_id: int,
        create_if_missing: bool = True,
    ) -> Dict[str, Any]:
        """Return one resource layer for this domain."""
        return get_layer_record(
            domain,
            resource,
            layer_id,
            create_if_missing=create_if_missing,
        )

    @router.put("/resources/{resource}/layers/{layer_id}")
    async def update_layer_resource(
        resource: str,
        layer_id: int,
        body: MutationRequest,
    ) -> Dict[str, Any]:
        """Create or update one resource layer for this domain."""
        record = get_layer_record(
            domain,
            resource,
            layer_id,
            create_if_missing=True,
        ).get("record")
        if record is not None:
            return update_record(domain, resource, int(record["id"]), body)
        values = dict(body.values)
        values["layer_id"] = layer_id
        return create_record(
            domain,
            resource,
            MutationRequest(values=values, eager_load=body.eager_load),
        )


def _register_record_routes(router: APIRouter, domain: str) -> None:
    """Register the collection query and record CRUD routes."""

    @router.post("/resources/{resource}/query")
    async def query_collection(
        resource: str,
        body: QueryRequest,
    ) -> Dict[str, Any]:
        """Run one filtered collection query for this domain."""
        return query_records(domain, resource, body, first=False)

    @router.post("/resources/{resource}/first")
    async def first_collection(
        resource: str,
        body: QueryRequest,
    ) -> Dict[str, Any]:
        """Return the first record matching one collection query."""
        return query_records(domain, resource, body, first=True)

    @router.get("/resources/{resource}/{record_id}")
    async def get_record(resource: str, record_id: int) -> Dict[str, Any]:
        """Return one record by id for this domain."""
        return query_records(
            domain,
            resource,
            QueryRequest(filters={"id": record_id}, limit=1),
            first=True,
        )

    @router.post("/resources/{resource}")
    async def create_record_route(
        resource: str,
        body: MutationRequest,
    ) -> Dict[str, Any]:
        """Create one record for this domain."""
        return create_record(domain, resource, body)

    @router.put("/resources/{resource}/{record_id}")
    async def update_record_route(
        resource: str,
        record_id: int,
        body: MutationRequest,
    ) -> Dict[str, Any]:
        """Update one record for this domain."""
        return update_record(domain, resource, record_id, body)


def _register_delete_routes(router: APIRouter, domain: str) -> None:
    """Register the single and batch delete routes for one domain."""

    @router.delete("/resources/{resource}/{record_id}")
    async def delete_record_route(
        resource: str,
        record_id: int,
    ) -> Dict[str, Any]:
        """Delete one record for this domain."""
        if domain == "library" and resource == "Document":
            from .llm_rag_routes import delete_documents_via_worker

            return await delete_documents_via_worker([record_id])
        return delete_record(domain, resource, record_id)

    @router.post("/resources/{resource}/delete")
    async def delete_records_route(
        resource: str,
        body: DeleteRequest,
    ) -> Dict[str, Any]:
        """Delete records matching one filter for this domain."""
        if domain == "library" and resource == "Document":
            from .llm_rag_routes import delete_documents_via_worker

            document_ids = records_to_delete(domain, resource, body.filters)
            return await delete_documents_via_worker(document_ids)
        return delete_records(domain, resource, body)
