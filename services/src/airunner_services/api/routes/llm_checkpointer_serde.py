"""BaseMessage <-> JSON serde for the checkpoint surface."""

from __future__ import annotations

from typing import Any


def _builders() -> dict[str, Any]:
    """Message-class map, built lazily: langchain_core is OPTIONAL.

    The no-ML boundary gate imports this module to verify the daemon
    boots without the ml extra, so the langchain import must not run
    at module scope.
    """
    from langchain_core.messages import (
        AIMessage,
        ChatMessage,
        FunctionMessage,
        HumanMessage,
        SystemMessage,
        ToolMessage,
    )

    return {
        "human": HumanMessage,
        "ai": AIMessage,
        "system": SystemMessage,
        "tool": ToolMessage,
        "function": FunctionMessage,
        "chat": ChatMessage,
    }
_OPTIONAL = (
    "tool_call_id",
    "tool_calls",
    "name",
    "id",
    "role",
    "additional_kwargs",
    "response_metadata",
)


class SerdeError(ValueError):
    """Raised for an unmappable message entry."""


def _content_of(entry: dict[str, Any]) -> Any:
    if "content" in entry:
        return entry["content"]
    data = entry.get("data")
    if isinstance(data, dict) and "content" in data:
        return data["content"]
    raise SerdeError("message entry requires content")


def _extras_of(entry: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    data = entry.get("data") if isinstance(entry.get("data"), dict) else {}
    extras = {}
    for key in _OPTIONAL:
        if key in entry and entry[key] is not None:
            extras[key] = entry[key]
        elif key in data and data[key] is not None:
            extras[key] = data[key]
    if "id" in extras and extras["id"] is None:
        del extras["id"]
    return {**base, **extras}


def _build_message(entry: Any) -> Any:
    from langchain_core.messages import (
        AIMessage,
        ChatMessage,
        FunctionMessage,
        ToolMessage,
    )

    if not isinstance(entry, dict):
        raise SerdeError("message entry must be an object")
    msg_type = entry.get("type")
    builder = _builders().get(str(msg_type or ""))
    if builder is None:
        raise SerdeError(f"unsupported message type: {msg_type!r}")
    content = _content_of(entry)
    if not isinstance(content, (str, list)):
        raise SerdeError("message content must be str or list")
    kwargs = _extras_of(entry, {"content": content})
    # LangChain names the id field ``id`` via model_extra; keep only
    # constructor-compatible extras.
    kwargs.pop("additional_kwargs", None)
    kwargs.pop("response_metadata", None)
    kwargs.pop("id", None)
    if "role" in kwargs and builder is not ChatMessage:
        kwargs.pop("role")
    if "tool_call_id" in kwargs and builder is not ToolMessage:
        kwargs.pop("tool_call_id")
    if "tool_calls" in kwargs and builder is not AIMessage:
        kwargs.pop("tool_calls")
    if "name" in kwargs and builder not in (
        FunctionMessage,
        ChatMessage,
    ):
        kwargs.pop("name")
    try:
        return builder(**kwargs)
    except Exception as exc:
        raise SerdeError(f"cannot build {msg_type}: {exc}") from exc


def serialize_messages(entries: list[Any]) -> list[dict[str, Any]]:
    """Map minimal or canonical entries to canonical dicts."""
    from langchain_core.messages import message_to_dict

    if not isinstance(entries, list):
        raise SerdeError("messages must be a list")
    return [message_to_dict(_build_message(e)) for e in entries]


def _minimal_from(obj: Any) -> dict[str, Any]:
    dump = obj.model_dump()
    out: dict[str, Any] = {
        "type": str(dump.get("type", "")),
        "content": dump.get("content", ""),
    }
    for key in _OPTIONAL:
        value = dump.get(key)
        if value is not None:
            out[key] = value
    return out


def deserialize_messages(entries: list[Any]) -> list[dict[str, Any]]:
    """Map canonical dicts to minimal dicts preserving type+content."""
    from langchain_core.messages import messages_from_dict

    if not isinstance(entries, list):
        raise SerdeError("messages must be a list")
    for entry in entries:
        if not isinstance(entry, dict) or "type" not in entry:
            raise SerdeError("canonical entry requires type and data")
        if not isinstance(entry.get("data"), dict):
            raise SerdeError("canonical entry requires data object")
    try:
        objects = messages_from_dict(list(entries))
    except ValueError as exc:
        raise SerdeError(str(exc)) from exc
    return [_minimal_from(obj) for obj in objects]


__all__ = [
    "SerdeError",
    "deserialize_messages",
    "serialize_messages",
]
