"""Service-owned HuggingFace download helpers with progress hooks."""

import os
from pathlib import Path
from typing import Callable, Dict, List, Optional

import requests

from airunner_common.settings import AIRUNNER_BASE_PATH
from airunner_services.config.local_settings_store import get_setting
from airunner_services.utils.application.get_logger import get_logger

logger = get_logger(__name__)


class DownloadCancelledError(RuntimeError):
    """Raised when one provider download is cancelled."""


class HuggingFaceDownloader:
    """
    Download models from HuggingFace without using their Hub client.

    This downloader:
    - Makes direct HTTP requests to HuggingFace's CDN
    - Provides progress callbacks for GUI integration
    - Doesn't cache or phone home
    - Works offline after initial download
    """

    BASE_URL = "https://huggingface.co"

    # Essential files for different model types
    REQUIRED_FILES = {
        "llm": [
            "config.json",
            "generation_config.json",
            "tokenizer_config.json",
            "tokenizer.json",
            "special_tokens_map.json",
            "chat_template.jinja",  # Used by many modern models
        ],
        "art": [
            # Generic art model files
            "model_index.json",
            "scheduler/scheduler_config.json",
            "text_encoder/config.json",
            "tokenizer/tokenizer_config.json",
            "vae/config.json",
        ],
    }

    def __init__(self, cache_dir: Optional[str] = None):
        """
        Initialize downloader.

        Args:
            cache_dir: Directory to store downloaded models
        """
        if cache_dir is None:
            cache_dir = os.path.join(AIRUNNER_BASE_PATH, "text/models/llm/causallm")
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _get_huggingface_api_key(self) -> str:
        """Return one persisted HuggingFace token when available."""
        return get_setting("huggingface/api_key", "")

    def get_model_files(
        self, repo_id: str, revision: str = "main", recursive: bool = True
    ) -> List[Dict[str, any]]:
        """
        Get list of files in a HuggingFace repository.

        Args:
            repo_id: Repository ID (e.g., "Qwen/Qwen3.5-9B")
            revision: Git revision/branch (default: "main")
            recursive: If True, recursively fetch files from subdirectories

        Returns:
            List of file info dicts with 'path', 'size', etc.
        """
        api_key = self._get_huggingface_api_key()
        headers = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        all_files = []
        items = self._fetch_huggingface_directory(repo_id, revision, headers)
        for item in items:
            if item.get("type") == "directory" and recursive:
                subdir_files = self._fetch_huggingface_directory(
                    repo_id, revision, headers, item.get("path", "")
                )
                all_files.extend(subdir_files)
            else:
                all_files.append(item)
        return all_files

    def _fetch_huggingface_directory(
        self, repo_id: str, revision: str, headers: Dict[str, str], path: str = ""
    ) -> List[Dict[str, any]]:
        """Fetch one HuggingFace directory listing over a pinned fetch."""
        from urllib.parse import urljoin

        from airunner_services.url_safety import (
            SSRFBlocked,
            pinned_dns,
            validate_url_for_fetch,
        )

        if path:
            api_url = f"https://huggingface.co/api/models/{repo_id}/tree/{revision}/{path}"
        else:
            api_url = f"https://huggingface.co/api/models/{repo_id}/tree/{revision}"
        try:
            current_url = api_url
            for _ in range(4):
                target = validate_url_for_fetch(current_url)
                with pinned_dns(target):
                    candidate = requests.get(
                        current_url,
                        headers=headers,
                        timeout=30,
                        allow_redirects=False,
                    )
                if candidate.status_code not in (301, 302, 303, 307, 308):
                    candidate.raise_for_status()
                    return candidate.json()
                location = candidate.headers.get("location")
                candidate.close()
                if not location:
                    raise SSRFBlocked("redirect without location")
                current_url = urljoin(current_url, location)
            raise SSRFBlocked("too many redirects")
        except Exception as e:
            raise RuntimeError(
                f"Failed to list files for {repo_id}/{path}: {e}"
            )

    def download_file(
        self,
        repo_id: str,
        filename: str,
        local_dir: str,
        revision: str = "main",
        progress_callback: Optional[Callable[[int, int], None]] = None,
        cancel_callback: Optional[Callable[[], bool]] = None,
    ) -> Path:
        """
        Download a single file from HuggingFace.

        Args:
            repo_id: Repository ID (e.g., "Qwen/Qwen3.5-9B")
            filename: File to download (e.g., "model-00001-of-00003.safetensors")
            local_dir: Local directory to save file
            revision: Git revision/branch
            progress_callback: Optional callback(downloaded_bytes, total_bytes)

        Returns:
            Path to downloaded file
        """
        local_path, filename = self._resolve_hf_local_path(
            filename, local_dir, revision
        )

        # Construct download URL
        url = f"{self.BASE_URL}/{repo_id}/resolve/{revision}/{filename}"

        local_path.parent.mkdir(parents=True, exist_ok=True)

        # Check if file already exists
        if local_path.exists():
            logger.info("File already exists: %s", local_path)
            return local_path

        logger.info("Downloading %s from %s...", filename, repo_id)

        api_key = self._get_huggingface_api_key()

        # Prepare headers with authentication if available
        headers = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        try:
            # Stream download with progress tracking. Redirects are
            # followed manually (with a hard hop cap) so a model URL can
            # never redirect the downloader onto loopback or
            # private-network addresses.
            response = self._fetch_with_redirect_cap(url, headers)
            return self._stream_response_to_file(
                response,
                local_path,
                filename,
                progress_callback,
                cancel_callback,
            )

        except DownloadCancelledError:
            raise
        except Exception as e:
            raise RuntimeError(
                f"Failed to download {filename} from {repo_id}: {e}"
            )

    def _resolve_hf_local_path(
        self, filename: str, local_dir: str, revision: str
    ) -> tuple[Path, str]:
        """Validate untrusted URL parts and return the local target path."""
        from airunner_services.downloads.huggingface import safe_hf_filename
        from airunner_services.runtimes.file_policy import PathPolicyError

        if (
            not revision
            or "/" in revision
            or "\\" in revision
            or ".." in revision
        ):
            raise ValueError(f"HuggingFace revision is not allowed: {revision!r}")
        filename = safe_hf_filename(filename)
        base_dir = Path(local_dir).resolve()
        local_path = (base_dir / filename).resolve()
        try:
            local_path.relative_to(base_dir)
        except ValueError:
            raise PathPolicyError(
                "HuggingFace file path escapes the model directory"
            ) from None
        return local_path, filename

    def _fetch_with_redirect_cap(self, url: str, headers: dict):
        """GET one URL following at most 3 validated redirects."""
        from urllib.parse import urljoin

        from airunner_services.url_safety import (
            SSRFBlocked,
            pinned_dns,
            validate_url_for_fetch,
        )

        current_url = url
        response = None
        for _ in range(4):
            target = validate_url_for_fetch(current_url)
            with pinned_dns(target):
                candidate = requests.get(
                    current_url,
                    headers=headers,
                    stream=True,
                    timeout=60,
                    allow_redirects=False,
                )
            if candidate.status_code not in (301, 302, 303, 307, 308):
                response = candidate
                break
            location = candidate.headers.get("location")
            candidate.close()
            if not location:
                raise SSRFBlocked("redirect without location")
            current_url = urljoin(current_url, location)
        else:
            raise SSRFBlocked("too many redirects")
        assert response is not None
        final_url = getattr(response, "url", "") or current_url
        if isinstance(final_url, str) and final_url != current_url:
            validate_url_for_fetch(final_url)
        response.raise_for_status()
        return response

    def _stream_response_to_file(
        self,
        response,
        local_path: Path,
        filename: str,
        progress_callback: Optional[Callable[[int, int], None]],
        cancel_callback: Optional[Callable[[], bool]],
    ) -> Path:
        """Stream one response to disk with progress and cancel checks."""
        total_size = int(response.headers.get("content-length", 0))
        downloaded = 0
        part_path = local_path.with_name(local_path.name + ".part")

        try:
            with open(part_path, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if cancel_callback and cancel_callback():
                        raise DownloadCancelledError(
                            f"Cancelled download for {filename}"
                        )
                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)

                        if progress_callback and total_size > 0:
                            progress_callback(downloaded, total_size)
            if total_size > 0 and downloaded != total_size:
                raise RuntimeError(
                    f"Truncated download for {filename}: "
                    f"{downloaded} of {total_size} bytes"
                )
            os.replace(part_path, local_path)
        except BaseException:
            part_path.unlink(missing_ok=True)
            raise

        logger.info("Downloaded: %s", local_path)
        return local_path

    def download_model(
        self,
        repo_id: str,
        local_dir: Optional[str] = None,
        model_type: str = "llm",
        include_patterns: Optional[List[str]] = None,
        exclude_patterns: Optional[List[str]] = None,
        revision: str = "main",
        progress_callback: Optional[Callable[[str, int, int], None]] = None,
        cancel_callback: Optional[Callable[[], bool]] = None,
    ) -> Path:
        """
        Download a complete model from HuggingFace.

        Args:
            repo_id: Repository ID (e.g., "Qwen/Qwen3.5-9B")
            local_dir: Local directory (default: cache_dir/repo_name)
            model_type: "llm" or "art" (determines required files)
            include_patterns: File patterns to include (e.g., ["*.safetensors", "*.json"])
            exclude_patterns: File patterns to exclude (e.g., ["*.bin"])
            revision: Git revision/branch
            progress_callback: Optional callback(filename, downloaded_bytes, total_bytes)

        Returns:
            Path to model directory
        """
        if local_dir is None:
            model_name = repo_id.split("/")[-1]
            local_dir = self.cache_dir / model_name
        else:
            local_dir = Path(local_dir)

        local_dir.mkdir(parents=True, exist_ok=True)

        # Get list of files
        files = self.get_model_files(repo_id, revision)

        # Filter files
        required_files = self.REQUIRED_FILES.get(
            model_type, self.REQUIRED_FILES["llm"]
        )

        files_to_download = self._select_model_files(
            files, required_files, include_patterns, exclude_patterns
        )

        # Download files
        logger.info(
            "Downloading %s files for %s...", len(files_to_download), repo_id
        )
        for filename in files_to_download:

            def file_progress(downloaded: int, total: int) -> None:
                """Report progress for one model file."""
                if progress_callback:
                    progress_callback(filename, downloaded, total)

            self.download_file(
                repo_id,
                filename,
                local_dir,
                revision,
                file_progress,
                cancel_callback,
            )

        logger.info("Model downloaded to: %s", local_dir)
        return local_dir

    def _select_model_files(self, files, required_files, include_patterns, exclude_patterns) -> List[str]:
        """Filter one file listing to the files to download."""
        files_to_download = []
        for file_info in files:
            filename = file_info.get("path", "")
            if file_info.get("type") == "directory":
                continue
            if filename in required_files:
                files_to_download.append(filename)
                continue
            if include_patterns:
                if not any(
                    self._match_pattern(filename, p) for p in include_patterns
                ):
                    continue
            if exclude_patterns:
                if any(
                    self._match_pattern(filename, p) for p in exclude_patterns
                ):
                    continue
            files_to_download.append(filename)
        return files_to_download

    def download_gguf_model(
        self,
        repo_id: str,
        filename: str,
        local_dir: Optional[str] = None,
        revision: str = "main",
        progress_callback: Optional[Callable[[str, int, int], None]] = None,
        cancel_callback: Optional[Callable[[], bool]] = None,
    ) -> Path:
        """
        Download a GGUF model file from HuggingFace.

        GGUF models are single files, so this is simpler than download_model().
        The model will be stored in: local_dir/filename

        Args:
            repo_id: GGUF repository ID (e.g., "unsloth/Qwen3.5-9B-GGUF")
            filename: GGUF filename (e.g., "Qwen3.5-9B-Q8_0.gguf")
            local_dir: Local directory (default: cache_dir/model_name)
            revision: Git revision/branch
            progress_callback: Optional callback(filename, downloaded_bytes, total_bytes)

        Returns:
            Path to the downloaded .gguf file
        """
        # Extract model name from filename (remove .gguf extension and quant suffix)
        model_name = filename.replace(".gguf", "")
        # Remove common quant suffixes for cleaner folder names
        for suffix in ["-Q4_K_M", "-Q4_K_S", "-Q5_K_M", "-Q8_0", "-q4_k_m", "-q4_k_s", "-q5_k_m", "-q8_0"]:
            model_name = model_name.replace(suffix, "")

        if local_dir is None:
            local_dir = self.cache_dir / model_name
        else:
            local_dir = Path(local_dir)

        local_dir.mkdir(parents=True, exist_ok=True)

        def file_progress(downloaded: int, total: int) -> None:
            """Report progress for the GGUF file."""
            if progress_callback:
                progress_callback(filename, downloaded, total)

        # Download the GGUF file
        gguf_path = self.download_file(
            repo_id,
            filename,
            str(local_dir),
            revision,
            file_progress,
            cancel_callback,
        )

        logger.info("GGUF model downloaded to: %s", gguf_path)
        return gguf_path

    @staticmethod
    def _match_pattern(filename: str, pattern: str) -> bool:
        """Simple pattern matching (supports * wildcard)."""
        import fnmatch

        return fnmatch.fnmatch(filename, pattern)


# Example usage
if __name__ == "__main__":
    downloader = HuggingFaceDownloader()

    # Download a local LLM manifest directly from HuggingFace.
    model_path = downloader.download_model(
        repo_id="Qwen/Qwen3.5-9B",
        model_type="llm",
        include_patterns=["*.json"],
        progress_callback=lambda f, d, t: print(f"{f}: {d}/{t} bytes"),  # intentional CLI output
    )
    print(f"Model ready at: {model_path}")  # intentional CLI output
