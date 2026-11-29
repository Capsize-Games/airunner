"""Helpers for the Muse cloud art runtime client."""

from __future__ import annotations

import base64
import binascii
import os
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Protocol
from urllib.parse import urlparse

from airunner_services.runtimes.contracts import ArtInvocationRequest

DEFAULT_BASE_URL = "https://api.meta.ai/v1"
DEFAULT_MODEL = "muse-image-1.0"
DEFAULT_TIMEOUT_S = 120.0
DEFAULT_MAX_IMAGE_BYTES = 25 * 1024 * 1024

class MuseArtError(Exception):
    """Muse failure carrying a stable code and retryable flag."""

    def __init__(self, code: str, message: str, retryable: bool) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable

class MuseSession(Protocol):
    """HTTP session contract used by the Muse client."""

    def post(self, url: str, **kwargs: Any) -> Any: ...

    def get(self, url: str, **kwargs: Any) -> Any: ...

@dataclass(frozen=True)
class MuseArtSettings:
    """Resolved Muse settings; the key stays out of repr/logs."""

    api_key: str = field(default="", repr=False)
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    timeout_s: float = DEFAULT_TIMEOUT_S
    max_image_bytes: int = DEFAULT_MAX_IMAGE_BYTES

    @classmethod
    def from_env(
        cls, environ: Optional[Mapping[str, str]] = None
    ) -> "MuseArtSettings":
        """Build settings from MODEL_API_KEY and AIRUNNER_MUSE_*."""
        env = os.environ if environ is None else environ
        return cls(
            api_key=env.get("MODEL_API_KEY", ""),
            base_url=_base_url(env.get("AIRUNNER_MUSE_BASE_URL")),
            model=_model(env.get("AIRUNNER_MUSE_MODEL")),
            timeout_s=_timeout(env.get("AIRUNNER_MUSE_TIMEOUT_S")),
            max_image_bytes=_max_bytes(
                env.get("AIRUNNER_MUSE_MAX_IMAGE_BYTES")
            ),
        )

def _base_url(raw: Optional[str]) -> str:
    cleaned = (raw or DEFAULT_BASE_URL).strip().rstrip("/")
    if not cleaned:
        raise ValueError("AIRUNNER_MUSE_BASE_URL must not be blank")
    return cleaned

def _model(raw: Optional[str]) -> str:
    return (raw or "").strip() or DEFAULT_MODEL

def _timeout(raw: Optional[str]) -> float:
    if raw is None or not raw.strip():
        return DEFAULT_TIMEOUT_S
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(
            "AIRUNNER_MUSE_TIMEOUT_S must be a number"
        ) from exc
    if value <= 0:
        raise ValueError("AIRUNNER_MUSE_TIMEOUT_S must be positive")
    return value

def _max_bytes(raw: Optional[str]) -> int:
    if raw is None or not raw.strip():
        return DEFAULT_MAX_IMAGE_BYTES
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(
            "AIRUNNER_MUSE_MAX_IMAGE_BYTES must be an integer"
        ) from exc
    if value <= 0:
        raise ValueError(
            "AIRUNNER_MUSE_MAX_IMAGE_BYTES must be positive"
        )
    return value

def validate_muse_invocation(invocation: ArtInvocationRequest) -> None:
    """Reject inputs the Muse image endpoint cannot honour."""
    if invocation.negative_prompt:
        raise ValueError("Muse does not support negative_prompt")
    if (invocation.metadata or {}).get("image_b64"):
        raise ValueError("Muse does not support image_b64 input")

def build_muse_payload(
    invocation: ArtInvocationRequest, model: str
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "prompt": invocation.prompt,
        "n": invocation.num_images,
        "size": f"{invocation.width}x{invocation.height}",
    }
    if invocation.seed is not None:
        payload["seed"] = invocation.seed
    return payload

def status_error(status_code: int) -> MuseArtError:
    if status_code in (401, 403):
        return MuseArtError("muse_auth_error", "Muse auth failed", False)
    if status_code == 429:
        return MuseArtError("muse_rate_limited", "Muse rate limit", True)
    if 500 <= status_code <= 599:
        return MuseArtError("muse_upstream_error", "Muse error", True)
    if 400 <= status_code <= 499:
        return MuseArtError("muse_request_error", "Muse rejected", False)
    return MuseArtError("muse_upstream_error", "Muse failed", True)

def transport_error(exc: Exception) -> MuseArtError:
    if "timeout" in type(exc).__name__.lower() or isinstance(
        exc, TimeoutError
    ):
        return MuseArtError("muse_timeout", "Muse timed out", True)
    return MuseArtError("muse_upstream_error", "Muse request failed", True)

def checked_b64_image(value: str, max_bytes: int) -> str:
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise MuseArtError(
            "muse_malformed_response", "Muse invalid image", False
        ) from exc
    if len(raw) > max_bytes:
        raise MuseArtError(
            "muse_image_too_large", "Muse image too large", False
        )
    return value

def fetch_url_image(
    session: MuseSession, url: str, settings: MuseArtSettings
) -> str:
    """Fetch one https image URL and return it base64-encoded."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise MuseArtError(
            "muse_invalid_image_url", "Muse non-https URL", False
        )
    try:
        response = session.get(url, timeout=settings.timeout_s)
    except Exception as exc:
        raise transport_error(exc) from exc
    status = int(getattr(response, "status_code", 200) or 200)
    if not 200 <= status <= 299:
        raise status_error(status)
    return _encode_content(response, settings)

def _encode_content(response: Any, settings: MuseArtSettings) -> str:
    content = getattr(response, "content", b"") or b""
    if isinstance(content, str):
        content = content.encode("utf-8")
    if len(content) > settings.max_image_bytes:
        raise MuseArtError(
            "muse_image_too_large", "Muse image too large", False
        )
    return base64.b64encode(content).decode("ascii")

def extract_images(
    payload: Any, session: MuseSession, settings: MuseArtSettings
) -> list[str]:
    """Return validated base64 images from one Muse response."""
    if not isinstance(payload, dict):
        raise _malformed()
    data = payload.get("data", payload.get("images"))
    if data is None or data == []:
        raise MuseArtError(
            "muse_missing_data", "Muse missing image data", False
        )
    if not isinstance(data, list):
        raise _malformed()
    return [_one(item, session, settings) for item in data]

def _malformed() -> MuseArtError:
    return MuseArtError(
        "muse_malformed_response", "Muse malformed response", False
    )

def _one(item: Any, session: MuseSession, st: MuseArtSettings) -> str:
    if isinstance(item, str):
        return checked_b64_image(item, st.max_image_bytes)
    if not isinstance(item, dict):
        raise _malformed()
    b64 = item.get("b64_json") or item.get("b64")
    b64 = b64 or item.get("image_b64") or item.get("base64")
    if isinstance(b64, str) and b64:
        return checked_b64_image(b64, st.max_image_bytes)
    url = item.get("url") or item.get("image_url")
    if isinstance(url, dict):
        url = url.get("url")
    if isinstance(url, str) and url:
        return fetch_url_image(session, url, st)
    raise MuseArtError(
        "muse_missing_data", "Muse missing image data", False
    )

def post_images(
    session: MuseSession,
    settings: MuseArtSettings,
    invocation: ArtInvocationRequest,
    model: str,
) -> list[str]:
    url = f"{settings.base_url}/images/generations"
    headers = {"Authorization": f"Bearer {settings.api_key}",
        "Content-Type": "application/json"}
    try:
        response = session.post(
            url, json=build_muse_payload(invocation, model),
            headers=headers, timeout=settings.timeout_s,
        )
    except MuseArtError:
        raise
    except Exception as exc:
        raise transport_error(exc) from exc
    return extract_images(_json_payload(response), session, settings)

def _json_payload(response: Any) -> Any:
    status = int(getattr(response, "status_code", 200) or 200)
    if not 200 <= status <= 299:
        raise status_error(status)
    try:
        return response.json()
    except Exception as exc:
        raise MuseArtError(
            "muse_malformed_response", "Muse malformed JSON", False
        ) from exc

__all__ = ["DEFAULT_BASE_URL", "DEFAULT_MAX_IMAGE_BYTES",
    "DEFAULT_MODEL", "DEFAULT_TIMEOUT_S", "MuseArtError",
    "MuseArtSettings", "MuseSession", "build_muse_payload",
    "checked_b64_image", "extract_images", "fetch_url_image",
    "post_images", "status_error", "transport_error",
    "validate_muse_invocation"]
