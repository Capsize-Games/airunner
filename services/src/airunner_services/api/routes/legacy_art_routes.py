"""Legacy compatibility routes for synchronous art generation."""

import base64
import io
import threading
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request

from airunner_common.contract_enums import SignalCode
from airunner_common.settings import AIRUNNER_LOG_LEVEL
from airunner_services.content_safety_gate import (
    evaluate_prompt_fields,
    rejection_message,
)
from airunner_services.utils.application import get_logger
from airunner_services.utils.application.signal_mediator import SignalMediator

from .art_contracts import (
    _DEFAULT_CAPABILITIES,
    _MAX_PIXELS,
    _max_batch_size,
    _max_steps,
)
from .legacy_common import get_airunner_app
from .legacy_contracts import LegacyArtRequest

router = APIRouter()
logger = get_logger(__name__, AIRUNNER_LOG_LEVEL)


def _bounded_int(value: Any, low: int, high: int, code: str) -> int:
    """Return one caller int inside bounds, else raise a fixed 400."""
    if isinstance(value, bool):
        raise HTTPException(status_code=400, detail=code)
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=code) from None
    if not low <= parsed <= high:
        raise HTTPException(status_code=400, detail=code)
    return parsed


def _resolve_legacy_art_params(body: LegacyArtRequest) -> dict:
    """Extract and normalize parameters from the legacy art request."""
    prompt = (body.prompt or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Missing 'prompt' field")
    try:
        cfg_scale = (
            float(body.cfg_scale)
            if body.cfg_scale is not None
            else float(body.scale) if body.scale is not None else 7.5
        )
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=400, detail="cfg_scale_out_of_bounds"
        ) from None
    if not 0.0 <= cfg_scale <= 100.0:
        raise HTTPException(
            status_code=400, detail="cfg_scale_out_of_bounds"
        )
    sampling = _resolve_legacy_sampling(body)
    return {
        "prompt": prompt,
        "negative_prompt": body.negative_prompt or "",
        "cfg_scale": float(cfg_scale),
        **sampling,
    }


def _resolve_legacy_sampling(body: LegacyArtRequest) -> dict[str, Any]:
    """Resolve bounds-checked sampling parameters from a legacy request."""
    want_random = (
        bool(body.random_seed)
        if body.random_seed is not None
        else body.seed is None
    )
    seed = None if want_random else (
        int(body.seed) if body.seed is not None else None
    )
    num_images = _bounded_int(
        body.n_samples or 1, 1, _max_batch_size(), "n_samples_out_of_bounds"
    )
    width = _bounded_int(
        body.width,
        _DEFAULT_CAPABILITIES.min_width,
        _DEFAULT_CAPABILITIES.max_width,
        "width_out_of_bounds",
    )
    height = _bounded_int(
        body.height,
        _DEFAULT_CAPABILITIES.min_height,
        _DEFAULT_CAPABILITIES.max_height,
        "height_out_of_bounds",
    )
    steps = _bounded_int(body.steps, 1, _max_steps(), "steps_out_of_bounds")
    if width * height > _MAX_PIXELS:
        raise HTTPException(
            status_code=400, detail="resolution_out_of_bounds"
        )
    return {
        "width": width,
        "height": height,
        "steps": steps,
        "seed": seed,
        "num_images": int(num_images),
    }


def _setup_signal_handlers(
    num_images: int,
) -> tuple[
    SignalMediator,
    threading.Event,
    dict[str, str],
    list[Any],
    Callable[[dict], None],
    Callable[[dict], None],
]:
    """Wire signal handlers and return mediator state collection."""
    mediator = SignalMediator()
    done = threading.Event()
    error_holder: dict[str, str] = {"error": ""}
    images: list[Any] = []

    def on_image_generated(data: dict) -> None:
        """Collect one generated image and finish when enough arrive."""
        image = data.get("image")
        if image is not None:
            images.append(image)
        if len(images) >= num_images:
            done.set()

    def on_error(data: dict) -> None:
        """Record one art error and finish the request."""
        error_holder["error"] = str(
            data.get("message") or "Unknown error"
        )
        done.set()

    mediator.register(
        SignalCode.SD_IMAGE_GENERATED_SIGNAL, on_image_generated
    )
    mediator.register(SignalCode.APPLICATION_ERROR_SIGNAL, on_error)
    return (
        mediator,
        done,
        error_holder,
        images,
        on_image_generated,
        on_error,
    )


def _cleanup_signal_handlers(
    mediator: SignalMediator,
    on_image_generated: Callable[[dict], None],
    on_error: Callable[[dict], None],
) -> None:
    """Best-effort unregister of signal handlers."""
    try:
        mediator.unregister(
            SignalCode.SD_IMAGE_GENERATED_SIGNAL,
            on_image_generated,
        )
        mediator.unregister(SignalCode.APPLICATION_ERROR_SIGNAL, on_error)
    except Exception as exc:
        logger.debug("Legacy art signal cleanup failed: %s", exc)


def _encode_images_as_base64(images: list[Any]) -> list[str]:
    """Convert PIL images to base64-encoded PNG strings."""
    encoded: list[str] = []
    for image in images:
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        encoded.append(
            base64.b64encode(buffer.getvalue()).decode("utf-8")
        )
    return encoded


@router.post("/art")
def legacy_art_generate(body: LegacyArtRequest, req: Request) -> dict[str, Any]:
    """Serve the legacy synchronous art endpoint."""
    # Content-safety input gate: reject policy-matching prompt text before
    # any signal is emitted, so this legacy entry point cannot bypass the
    # gate that the versioned generation route and the in-pipeline
    # choke apply.
    gate_result = evaluate_prompt_fields(
        {
            "prompt": body.prompt,
            "negative_prompt": body.negative_prompt,
        }
    )
    if not gate_result.allowed:
        raise HTTPException(
            status_code=400,
            detail=rejection_message(gate_result),
        )
    _ = get_airunner_app(req)
    params = _resolve_legacy_art_params(body)
    (
        mediator,
        done,
        error_holder,
        images,
        on_image_generated,
        on_error,
    ) = _setup_signal_handlers(params["num_images"])
    try:
        mediator.emit_signal(
            SignalCode.SD_GENERATE_IMAGE_SIGNAL, params
        )
        if not done.wait(timeout=300):
            raise HTTPException(
                status_code=504, detail="Image generation timeout"
            )
        if error_holder["error"]:
            raise HTTPException(
                status_code=500, detail="Image generation failed"
            )
        if not images:
            raise HTTPException(
                status_code=500, detail="No image returned"
            )
        encoded = _encode_images_as_base64(images)
        return {
            "images": encoded,
            "metadata": {},
            "seed": body.seed,
            "summary": "Generated image(s) returned as base64 strings.",
        }
    finally:
        _cleanup_signal_handlers(
            mediator, on_image_generated, on_error
        )
