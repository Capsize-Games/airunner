"""Art PNG validation and checkpoint helpers (additive v1)."""

from __future__ import annotations

import base64
import io

from fastapi import APIRouter
from pydantic import BaseModel, Field
from PIL import Image

router = APIRouter()

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_MAX_PNG_BYTES = 15_000_000
_MAX_PNG_B64_CHARS = ((_MAX_PNG_BYTES + 2) // 3) * 4


class PngValidateRequest(BaseModel):
    """Request payload for PNG validation."""

    image_b64: str = Field(..., min_length=1, max_length=_MAX_PNG_B64_CHARS)
    max_bytes: int = Field(default=_MAX_PNG_BYTES, gt=0, le=_MAX_PNG_BYTES)


class PngValidateResponse(BaseModel):
    """Validation result for one PNG payload."""

    valid: bool
    format: str = ""
    size_bytes: int = 0
    width: int = 0
    height: int = 0
    error: str | None = None


def validate_png_bytes(
    raw: bytes, max_bytes: int = _MAX_PNG_BYTES
) -> PngValidateResponse:
    """Validate one raw PNG payload (magic, size, decode)."""
    if not raw:
        return PngValidateResponse(valid=False, error="empty")
    if len(raw) > max_bytes:
        return PngValidateResponse(
            valid=False, size_bytes=len(raw), error="too_large"
        )
    if not raw.startswith(_PNG_MAGIC):
        return PngValidateResponse(
            valid=False, size_bytes=len(raw), error="bad_magic"
        )
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
        width, height = image.size
        fmt = image.format or "PNG"
    except Exception as exc:
        return PngValidateResponse(
            valid=False, size_bytes=len(raw), error=str(exc)[:128]
        )
    return PngValidateResponse(
        valid=True, format=fmt, size_bytes=len(raw),
        width=width, height=height,
    )


@router.post(
    "/png/validate", response_model=PngValidateResponse
)
async def validate_png(request: PngValidateRequest) -> PngValidateResponse:
    """Validate that a base64 PNG is well-formed and bounded.

    Additive surface: loopback auth applies via the shared
    middleware. The payload is decoded in memory only and never
    written to disk.
    """
    max_b64_chars = ((request.max_bytes + 2) // 3) * 4
    if len(request.image_b64) > max_b64_chars:
        return PngValidateResponse(valid=False, error="too_large")
    try:
        raw = base64.b64decode(request.image_b64, validate=True)
    except Exception:
        return PngValidateResponse(valid=False, error="bad_base64")
    result = validate_png_bytes(raw, request.max_bytes)
    # HTTP 400 is not used for an invalid PNG: the shape is valid
    # JSON, the image content is the thing being validated.
    return result


__all__ = ["router", "validate_png_bytes"]
