"""Service-owned helpers for HuggingFace download request planning."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Optional

import requests

from airunner_services.llm.provider_config import LLMProviderConfig
from airunner_services.runtimes.file_policy import PathPolicyError
from airunner_services.url_safety import (
    SSRFBlocked,
    pinned_dns,
    validate_url_for_fetch,
)
from airunner_common.settings import AIRUNNER_BASE_PATH

#: owner/repo with safe characters only; rejects ".." and absolute IDs.
REPO_ID_RE = re.compile(r"^[\w.-]+/[\w.-]+$")


def validate_repo_id(repo_id: str) -> str:
    """Return repo_id when it matches owner/repo charset, else raise."""
    if not isinstance(repo_id, str) or not REPO_ID_RE.match(repo_id):
        raise ValueError(f"Invalid HuggingFace repo_id: {repo_id!r}")
    if any(part in (".", "..", "") for part in repo_id.split("/")):
        raise ValueError(f"Invalid HuggingFace repo_id: {repo_id!r}")
    return repo_id

_LLM_DOWNLOAD_TYPES = {"gguf", "llm"}


def safe_hf_filename(filename: str) -> str:
    """Return one normalized HF-relative path, rejecting escape attempts.

    HuggingFace file names legitimately contain ``/`` subdirectories
    (``tokenizer/merges.txt``), so unlike ``job_service._safe_filename``
    this keeps relative subpaths but still rejects NUL bytes, absolute
    paths, backslashes, and ``..`` components so a server-supplied name
    can never escape the model directory.
    """
    raw = str(filename or "").strip()
    if not raw or "\x00" in raw:
        raise PathPolicyError("HuggingFace filename is not allowed")
    if "\\" in raw:
        raise PathPolicyError("HuggingFace filename is not allowed")
    pure = PurePosixPath(raw)
    if pure.is_absolute() or ".." in pure.parts:
        raise PathPolicyError("HuggingFace filename is not allowed")
    normalized = str(pure)
    if not normalized or normalized in {".", ".."}:
        raise PathPolicyError("HuggingFace filename is not allowed")
    return normalized


@dataclass(frozen=True)
class HuggingFaceDownloadRequest:
    """Normalized payload for one HuggingFace download request."""

    repo_id: str
    model_type: str
    output_dir: Optional[str] = None
    version: Optional[str] = None
    pipeline_action: Optional[str] = None
    missing_files: Optional[list[str]] = None
    gguf_filename: Optional[str] = None

    def as_payload(self) -> dict[str, Any]:
        """Return one worker-ready payload dictionary."""
        return {
            "repo_id": self.repo_id,
            "model_type": self.model_type,
            "output_dir": self.output_dir,
            "version": self.version,
            "pipeline_action": self.pipeline_action,
            "missing_files": self.missing_files,
            "gguf_filename": self.gguf_filename,
        }


def prepare_huggingface_download_request(
    repo_id: str,
    model_type: str = "llm",
    output_dir: Optional[str] = None,
    version: Optional[str] = None,
    pipeline_action: Optional[str] = None,
    missing_files: Optional[list[str]] = None,
    gguf_filename: Optional[str] = None,
    prefer_pre_quantized: bool = True,
) -> HuggingFaceDownloadRequest:
    """Return one normalized request for the shared HF download worker."""
    validate_repo_id(repo_id)
    resolved_download = _resolve_preferred_download(
        repo_id,
        model_type,
        prefer_pre_quantized,
    )
    repo_id, model_type, gguf_filename, missing_files = _apply_preferred_gguf(
        repo_id,
        model_type,
        gguf_filename,
        missing_files,
        resolved_download,
    )
    output_dir = _resolve_output_dir(
        output_dir,
        repo_id,
        model_type,
        resolved_download,
        prefer_pre_quantized,
    )
    if gguf_filename is not None:
        safe_hf_filename(gguf_filename)
    for missing_name in missing_files or []:
        safe_hf_filename(missing_name)
    repo_id = _resolved_repo_id(repo_id, resolved_download)
    validate_repo_id(repo_id)
    return HuggingFaceDownloadRequest(
        repo_id=repo_id,
        model_type=model_type,
        output_dir=output_dir,
        version=version,
        pipeline_action=pipeline_action,
        missing_files=missing_files,
        gguf_filename=gguf_filename,
    )


def _resolve_preferred_download(
    repo_id: str,
    model_type: str,
    prefer_pre_quantized: bool,
) -> Optional[dict[str, Any]]:
    """Return one preferred local download target when HF lookup applies."""
    if model_type not in _LLM_DOWNLOAD_TYPES:
        return None
    return LLMProviderConfig.resolve_download_target(
        "local",
        repo_id=repo_id,
        prefer_pre_quantized=prefer_pre_quantized,
    )


def _apply_preferred_gguf(
    repo_id: str,
    model_type: str,
    gguf_filename: Optional[str],
    missing_files: Optional[list[str]],
    resolved_download: Optional[dict[str, Any]],
) -> tuple[str, str, Optional[str], Optional[list[str]]]:
    """Prefer a pre-quantized GGUF target when the provider config exposes one."""
    if not resolved_download or resolved_download.get("model_type") != "gguf":
        return repo_id, model_type, gguf_filename, missing_files
    return (
        resolved_download["repo_id"],
        "gguf",
        resolved_download["gguf_filename"],
        None,
    )


def _resolved_repo_id(
    repo_id: str,
    resolved_download: Optional[dict[str, Any]],
) -> str:
    """Return the normalized repository ID for one preferred download."""
    if not resolved_download:
        return repo_id
    return str(resolved_download.get("repo_id") or repo_id)


def _resolve_output_dir(
    output_dir: Optional[str],
    repo_id: str,
    model_type: str,
    resolved_download: Optional[dict[str, Any]],
    prefer_pre_quantized: bool,
) -> Optional[str]:
    """Return one default local output path for LLM-family downloads."""
    if output_dir is not None or model_type not in _LLM_DOWNLOAD_TYPES:
        return output_dir
    return LLMProviderConfig.get_local_storage_path(
        AIRUNNER_BASE_PATH,
        "local",
        model_id=(resolved_download or {}).get("model_id"),
        repo_id=repo_id,
        prefer_pre_quantized=prefer_pre_quantized and model_type == "gguf",
    )


_HF_MAX_REDIRECTS = 3

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def _open_validated_hf_response(
    method: str,
    url: str,
    headers: dict,
    timeout: int,
) -> "requests.Response":
    """Return one HF response after validating every redirect hop.

    Redirects are followed manually (with a hard hop cap) so a model URL
    can never redirect the downloader onto loopback or private-network
    addresses, mirroring ``civitai._get_streaming_response``.
    """
    from urllib.parse import urljoin

    from airunner_services.url_safety import (
        SSRFBlocked,
        pinned_dns,
        validate_url_for_fetch,
    )

    current = url
    hops = 0
    while True:
        target = validate_url_for_fetch(current)
        with pinned_dns(target):
            if method == "head":
                response = requests.head(
                    current,
                    headers=headers,
                    allow_redirects=False,
                    timeout=timeout,
                )
            else:
                response = requests.get(
                    current,
                    headers=headers,
                    stream=True,
                    allow_redirects=False,
                    timeout=timeout,
                )
        if response.status_code in _REDIRECT_STATUSES:
            location = response.headers.get("location")
            response.close()
            if not location:
                raise SSRFBlocked("redirect without location")
            hops += 1
            if hops > _HF_MAX_REDIRECTS:
                raise SSRFBlocked("too many redirects")
            current = urljoin(current, location)
            continue
        final_url = getattr(response, "url", "") or current
        if isinstance(final_url, str) and final_url != current:
            validate_url_for_fetch(final_url)
        return response


def _contained_hf_path(base_dir: Path, filename: str) -> Path:
    """Return one resolved HF write path verified inside its base directory."""
    candidate = (base_dir.resolve() / safe_hf_filename(filename)).resolve()
    try:
        candidate.relative_to(base_dir.resolve())
    except ValueError:
        raise PathPolicyError(
            "HuggingFace file path escapes the model directory"
        ) from None
    return candidate


def _safe_hf_revision(revision: str) -> str:
    """Return one HF revision segment, rejecting path escapes.

    The revision becomes one URL path segment; ``/``, backslashes, and
    ``..`` would let a malicious listing rewrite the fetch URL.
    """
    raw = str(revision or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError(f"HuggingFace revision is not allowed: {revision!r}")
    return raw
