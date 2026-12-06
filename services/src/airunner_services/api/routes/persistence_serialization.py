"""Serialization helpers for daemon-backed persistence routes."""

from __future__ import annotations

import base64
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import DateTime, LargeBinary
from sqlalchemy.inspection import inspect as sqlalchemy_inspect

from airunner_services.database.secret_store import (
    MODEL_SECRET_COLUMNS,
    clear_secret,
    retrieve_secret,
    store_secret,
)

#: Sentinel returned in HTTP JSON payloads when a credential is configured.
REDACTED_SECRET_SENTINEL = "__REDACTED__"


def _safe_value(value: Any, column_type: Any) -> Any:
    """Base64-encode large binary columns for JSON-safe transport."""
    if value is None:
        return None
    if isinstance(column_type, LargeBinary):
        if isinstance(value, (bytes, bytearray, memoryview)):
            return base64.b64encode(bytes(value)).decode("ascii")
    return value


def column_payload(record: Any) -> Dict[str, Any]:
    """Return mapped column values for one ORM record."""
    mapper = sqlalchemy_inspect(record).mapper
    return {
        column.key: _safe_value(
            getattr(record, column.key),
            column.columns[0].type,
        )
        for column in mapper.column_attrs
    }


def _apply_secret_serialization(
    record: Any,
    payload: Dict[str, Any],
    *,
    redact_secrets: bool = True,
) -> Dict[str, Any]:
    """Handle credential columns in serialized payloads.

    By default (``redact_secrets=True``), decrypted credentials are never
    returned in HTTP JSON payloads; callers receive ``__REDACTED__`` (or
    ``""`` when unset) alongside ``<column>_configured: bool``.
    """
    secret_columns = MODEL_SECRET_COLUMNS.get(
        type(record).__name__, set()
    )
    for secret_column in secret_columns:
        if secret_column not in payload:
            continue
        secret_value = retrieve_secret(
            secret_column,
            str(payload[secret_column] or ""),
        )
        if redact_secrets:
            configured = bool(secret_value)
            payload[secret_column] = (
                REDACTED_SECRET_SENTINEL if configured else ""
            )
            payload[f"{secret_column}_configured"] = configured
        else:
            payload[secret_column] = secret_value
    return payload


def serialize_record(
    record: Any,
    *,
    eager_load: Optional[List[str]] = None,
    redact_secrets: bool = True,
) -> Dict[str, Any]:
    """Serialize one ORM record for API responses.

    Credential columns are redacted (returning ``__REDACTED__`` or ``""``
    plus ``<column>_configured``) so plaintext secrets never cross the HTTP
    boundary.
    """
    payload = _apply_secret_serialization(
        record,
        column_payload(record),
        redact_secrets=redact_secrets,
    )
    mapper = sqlalchemy_inspect(type(record)).mapper
    for relationship_name in eager_load or []:
        if relationship_name not in mapper.relationships:
            continue
        relationship_value = getattr(record, relationship_name)
        relationship_prop = mapper.relationships[relationship_name]
        if relationship_value is None:
            payload[relationship_name] = None
            continue
        if relationship_prop.uselist:
            payload[relationship_name] = [
                _apply_secret_serialization(
                    item,
                    column_payload(item),
                    redact_secrets=redact_secrets,
                )
                for item in relationship_value
            ]
            continue
        payload[relationship_name] = _apply_secret_serialization(
            relationship_value,
            column_payload(relationship_value),
            redact_secrets=redact_secrets,
        )
    return payload


def normalized_values(
    model_cls: type[Any],
    values: Dict[str, Any],
    *,
    allow_pk: bool = False,
) -> Dict[str, Any]:
    """Convert serialized payload values into ORM-ready Python values.

    Only mapped column keys pass through: relationship attributes and
    other unknown keys are dropped so a caller cannot mass-assign them,
    and the ``id`` primary key is dropped unless ``allow_pk`` is set
    (create/merge paths, which need it; update paths must not let a
    caller rewrite row identity).

    Credential columns are moved into the OS keyring; the database column
    stores only a reference (or plaintext with explicit
    AIRUNNER_ALLOW_PLAINTEXT_SECRETS=1 opt-in when no keyring backend
    is available, raising otherwise).
    """
    mapper = sqlalchemy_inspect(model_cls).mapper
    column_types = {
        column.key: column.columns[0].type
        for column in mapper.column_attrs
    }
    normalized: Dict[str, Any] = {}
    for key, value in values.items():
        if key not in column_types:
            continue
        if key == "id" and not allow_pk:
            continue
        column_type = column_types.get(key)
        if isinstance(value, str) and isinstance(column_type, DateTime):
            try:
                normalized[key] = datetime.fromisoformat(value)
                continue
            except ValueError:
                pass
        normalized[key] = value

    secret_columns = MODEL_SECRET_COLUMNS.get(
        model_cls.__name__, set()
    )
    for secret_column in secret_columns:
        if secret_column not in normalized:
            continue
        raw_value = normalized[secret_column]
        if raw_value == REDACTED_SECRET_SENTINEL:
            # Round-tripped redacted placeholder must not clobber stored secrets.
            normalized.pop(secret_column, None)
            continue
        if raw_value:
            normalized[secret_column] = store_secret(
                secret_column,
                str(raw_value),
            )
        else:
            normalized[secret_column] = clear_secret(
                secret_column,
                str(raw_value or ""),
            )
    return normalized