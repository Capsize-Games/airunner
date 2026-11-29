"""Streaming PII placeholder-restore routes (buffered, additive v1).

Stdlib port of the fork's PII restore rules
(``airunner_engine.llm.pii.{vault,restorer,streaming_restorer}``
in the web fork): the vault arrives as a caller-supplied
placeholder to original mapping (nothing is stored), restore
replaces the longest mapped placeholders first (``[PERSON_10]``
before ``[PERSON_1]``) and leaves unknown placeholders as-is,
and buffering holds everything from the first unmatched ``[``
to the stream end so a placeholder split across chunk
boundaries is never emitted half-restored. An unmatched ``[``
at the end flushes as literal text.
"""

from __future__ import annotations

from fastapi import APIRouter

from .llm_contracts import StreamPiiRequest, StreamPiiResponse

router = APIRouter()


def _safe_prefix_len(buffer: str) -> int:
    """Return the length of the longest safe prefix.

    Everything before the first unmatched ``[`` is safe to
    flush; balanced brackets make the whole buffer safe.
    """
    if not buffer:
        return 0
    open_positions: list[int] = []
    for i, ch in enumerate(buffer):
        if ch == "[":
            open_positions.append(i)
        elif ch == "]":
            if open_positions:
                open_positions.pop()
    if not open_positions:
        return len(buffer)
    unsafe_start = open_positions[0]
    if unsafe_start == 0:
        return 0
    return unsafe_start


def _restore_text(
    text: str,
    vault: dict[str, str],
    ordered: list[str],
) -> tuple[str, int]:
    """Replace mapped placeholders longest-first; count hits."""
    if not text or not text.strip():
        return text, 0
    result = text
    count = 0
    for placeholder in ordered:
        original = vault.get(placeholder)
        if original is None:
            continue
        if placeholder in result:
            count += result.count(placeholder)
            result = result.replace(placeholder, original)
    return result, count


def _restore_chunks(
    chunks: list[str],
    vault: dict[str, str],
) -> tuple[list[str], int]:
    """Restore a chunk sequence with cross-chunk buffering."""
    ordered = sorted(vault, key=len, reverse=True)
    buffer = ""
    out: list[str] = []
    restored = 0
    for chunk in chunks:
        buffer += chunk
        safe = _safe_prefix_len(buffer)
        if safe > 0:
            text, hits = _restore_text(
                buffer[:safe], vault, ordered
            )
            out.append(text)
            restored += hits
            buffer = buffer[safe:]
    if buffer:
        text, hits = _restore_text(buffer, vault, ordered)
        if text:
            out.append(text)
            restored += hits
    return out, restored


@router.post(
    "/pii",
    response_model=StreamPiiResponse,
    response_model_exclude_none=True,
)
async def stream_pii(body: StreamPiiRequest) -> StreamPiiResponse:
    """Restore vault placeholders across the given chunks."""
    chunks, restored = _restore_chunks(body.chunks, body.vault)
    return StreamPiiResponse(chunks=chunks, restored=restored)
