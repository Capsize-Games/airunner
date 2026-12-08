"""Pydantic models for art API routes."""

import base64
import io
import os
from typing import Any, List, Literal, Optional

from PIL import Image
from pydantic import (
    BaseModel,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from airunner_services.art.config.image_generator_capabilities import (
    ImageGeneratorCapabilities,
)

# The shared default capability profile already used elsewhere (e.g.
# llm/tools/image_tools.py) as the fallback "unknown model" profile is
# reused here as the dimension bound source (release issue D04). Full
# per-request dynamic profile resolution (matching GenerationRequest's
# own model/version/pipeline fields to a specific generator) would need
# the daemon's ApplicationSettings.current_image_generator DB row, which
# is out of scope for this request-shape validation layer; using the
# shared default keeps the bound real and configurable rather than an
# arbitrary new constant, while remaining conservative for every model.
_DEFAULT_CAPABILITIES = ImageGeneratorCapabilities()
_MAX_PIXELS = _DEFAULT_CAPABILITIES.max_width * _DEFAULT_CAPABILITIES.max_height


def _max_steps() -> int:
    return int(os.environ.get("AIRUNNER_ART_MAX_STEPS", "150"))


def _max_batch_size() -> int:
    return int(os.environ.get("AIRUNNER_ART_MAX_BATCH_SIZE", "8"))


def _max_prompt_chars() -> int:
    return int(os.environ.get("AIRUNNER_ART_MAX_PROMPT_CHARS", "4000"))


def _max_image_bytes() -> int:
    """Maximum decoded (not base64-encoded) input-image size, in bytes."""
    return int(
        os.environ.get("AIRUNNER_ART_MAX_IMAGE_BYTES", str(25 * 1024 * 1024))
    )


def _validate_b64_image_field(
    value: Optional[str],
    field_name: str,
) -> Optional[str]:
    """Validate base64 encoding and decoded byte bound for an image field."""
    if not value:
        return value
    try:
        decoded_size = len(base64.b64decode(value, validate=True))
    except Exception as exc:
        raise ValueError(f"{field_name} is not valid base64") from exc
    max_bytes = _max_image_bytes()
    if decoded_size > max_bytes:
        raise ValueError(
            f"Decoded {field_name} ({decoded_size} bytes) exceeds the "
            f"maximum allowed size ({max_bytes} bytes)"
        )
    return value


def decode_input_image(
    value: str,
    field_name: str = "image_b64",
) -> Image.Image:
    """Return one decoded input image, kept strictly in memory.

    The payload must be valid base64 within the decoded size bound and
    must decode to a real image; anything else raises ``ValueError``.
    Decoding never writes, previews, or exports anything: the pixels
    exist only in the returned object for mandatory screening.

    Raises:
        ValueError: when the payload is not base64, exceeds the size
            bound, or does not decode to a supported image.
    """
    try:
        raw = base64.b64decode(value, validate=True)
    except Exception as exc:
        raise ValueError(f"{field_name} is not valid base64") from exc
    max_bytes = _max_image_bytes()
    if len(raw) > max_bytes:
        raise ValueError(
            f"Decoded {field_name} ({len(raw)} bytes) exceeds the "
            f"maximum allowed size ({max_bytes} bytes)"
        )
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
    except Exception as exc:
        raise ValueError(
            f"{field_name} does not decode to a supported image"
        ) from exc
    return image


class GenerationRequest(BaseModel):
    """Image generation request.

    Numeric and size bounds are validated here (release issue D04) so a
    negative, zero, excessive, non-finite, or malformed value is
    rejected before any tracker/model side effect — FastAPI validates
    the request body into this model before the route handler ever
    runs. Out-of-bounds values are rejected outright, never silently
    clamped, so a caller's request is never silently shrunk.
    """

    provider: Literal["local", "muse"] = "local"
    prompt: str = Field(..., min_length=1, max_length=_max_prompt_chars())
    negative_prompt: Optional[str] = Field(
        default="", max_length=_max_prompt_chars()
    )
    # Full generation params surface (additive): checkpoint selection
    # aliases ``model`` — a web caller may send either. Scheduler and
    # generation dims above complete the set; all fields are optional
    # so existing prompt-only callers are unaffected.
    checkpoint: Optional[str] = Field(
        default=None, max_length=1024
    )
    width: int = Field(
        default=_DEFAULT_CAPABILITIES.default_width,
        ge=_DEFAULT_CAPABILITIES.min_width,
        le=_DEFAULT_CAPABILITIES.max_width,
    )
    height: int = Field(
        default=_DEFAULT_CAPABILITIES.default_height,
        ge=_DEFAULT_CAPABILITIES.min_height,
        le=_DEFAULT_CAPABILITIES.max_height,
    )
    steps: int = Field(default=20, ge=1, le=_max_steps())
    # ge=0, not gt=0: Z-Image Turbo is documented to work best with
    # guidance_scale=0.0 (see zimage_generation_mixin.py), so 0 is a real,
    # supported value here rather than a meaningless edge case.
    cfg_scale: float = Field(
        default=7.5, ge=0, le=100.0, allow_inf_nan=False
    )
    seed: Optional[int] = None
    num_images: int = Field(default=1, ge=1, le=_max_batch_size())
    model: Optional[str] = None
    version: Optional[str] = None
    scheduler: Optional[str] = None
    pipeline: Optional[str] = None
    strength: Optional[float] = Field(
        default=None, ge=0.0, le=1.0, allow_inf_nan=False
    )
    image_b64: Optional[str] = None
    mask_b64: Optional[str] = None
    skip_auto_export: bool = False

    @model_validator(mode="before")
    @classmethod
    def _fold_checkpoint_into_model(cls, data: Any) -> Any:
        """Alias ``checkpoint`` to ``model`` (additive, v1)."""
        if isinstance(data, dict):
            checkpoint = data.get("checkpoint")
            if checkpoint and not data.get("model"):
                data = dict(data)
                data["model"] = checkpoint
        return data

    @field_validator("image_b64", "mask_b64")
    @classmethod
    def _validate_image_b64_size(
        cls,
        value: Optional[str],
        info: ValidationInfo,
    ) -> Optional[str]:
        """Reject an input image or mask whose decoded size exceeds the bound.

        Checked against the decoded byte size (not the base64 string
        length) so the actual payload the runtime would receive is what
        gets bounded. Within-bound opaque bytes still pass here (D04);
        whether the payload decodes to a real image is checked at the
        route's input-image screen via :func:`decode_input_image`.
        """
        return _validate_b64_image_field(
            value, info.field_name or "image_b64"
        )

    @model_validator(mode="after")
    def _validate_pixel_count(self) -> "GenerationRequest":
        """Bound total pixel count separately from each dimension.

        With today's single symmetric default profile (max_width ==
        max_height), any width/height pair that individually passes
        already satisfies this too, so it is not independently
        reachable yet. It becomes load-bearing the moment a per-model
        profile with an asymmetric max_width/max_height is wired in
        (e.g. a model capped wider than it is tall): a request could
        then pass both individual bounds while its product still
        exceeds a sane total pixel budget.
        """
        if self.width * self.height > _MAX_PIXELS:
            raise ValueError(
                f"Requested resolution {self.width}x{self.height} exceeds "
                f"the maximum pixel count ({_MAX_PIXELS})"
            )
        return self


class GenerationResponse(BaseModel):
    """Image generation response."""

    job_id: str
    status: str


class JobStatusResponse(BaseModel):
    """Generation job status."""

    job_id: str
    status: str
    progress: float
    image_url: Optional[str] = None
    # Number of images available once completed (release issue D03); a
    # caller fetches each one from GET /result/{job_id}/{index}. 0 while
    # the job has not completed yet.
    image_count: int = 0
    error: Optional[str] = None
    # False while a reserved art execution still owns runtime capacity,
    # including after its public status has become terminal.
    execution_finished: bool = False


class ModelInfo(BaseModel):
    """Art model information.

    ``loaded`` is catalog-configured state (the configured art
    model equals this entry), not runtime-loaded proof; see
    ``registry_model_info`` in ``art_catalog_routes``.
    """

    id: str
    name: str
    loaded: bool
    type: str


class LocalArtModel(BaseModel):
    """One installed local art model.

    ``path`` is the ``model`` value to send to POST /generate; a
    diffusers bundle directory is a valid value as well as a file.
    """

    id: str
    name: str
    path: str
    size_bytes: int
    version: str = ""
    pipeline: str = ""


class ArtModelsVersion(BaseModel):
    """Installed models for one art model version."""

    version: str
    models: List[LocalArtModel]


class LocalArtModelsResponse(BaseModel):
    """Response payload for local art models."""

    base_dir: str
    models: List[LocalArtModel]
    versions: List[ArtModelsVersion] = []
    schedulers: List[str] = []


class BackgroundRemovalRequest(BaseModel):
    """Background-removal request payload."""

    image_b64: str


class ArtComponentResponse(BaseModel):
    """Art component control response."""

    component: str
    status: str


__all__ = [
    "ArtComponentResponse",
    "ArtModelsVersion",
    "BackgroundRemovalRequest",
    "decode_input_image",
    "GenerationRequest",
    "GenerationResponse",
    "JobStatusResponse",
    "LocalArtModel",
    "LocalArtModelsResponse",
    "ModelInfo",
]
