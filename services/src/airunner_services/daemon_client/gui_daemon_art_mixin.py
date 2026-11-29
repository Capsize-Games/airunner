"""Art and TTS synthesis mixin for the GUI daemon client.

Extracted from ``gui_daemon_client`` (issue #2483) so the daemon client's
art-synthesis responsibility lives in one module. ``GuiDaemonClient`` still
inherits :class:`GuiDaemonArtMixin` from here; this module is the only
definition of the mixin and the original module re-exports it.
"""

from __future__ import annotations

import base64
from typing import Any, Callable, Dict, List, Optional

_ART_JOB_POLL_INTERVAL_SECONDS = 0.10


class GuiDaemonArtMixin:
    """Art and TTS synthesis for the GUI daemon client."""

    def synthesize_tts(
        self,
        text: str,
        *,
        voice: Optional[str] = None,
        speed: float = 1.0,
        model: Optional[str] = None,
        model_type: Optional[str] = None,
        request_id: Optional[str] = None,
        auto_start: bool = True,
    ) -> bytes:
        """Synthesize one TTS utterance through the daemon TTS route."""
        response = self._request(
            "POST",
            "/api/v1/tts/synthesize",
            json_payload={
                "text": text,
                "voice": voice,
                "speed": speed,
                "model": model,
                "model_type": model_type,
                "request_id": request_id,
            },
            auto_start=auto_start,
            timeout_seconds=120.0,
        )
        return response.content

    def start_art_generation(
        self,
        *,
        prompt: str,
        negative_prompt: str = "",
        width: int = 1024,
        height: int = 1024,
        steps: int = 20,
        cfg_scale: float = 7.5,
        seed: Optional[int] = None,
        num_images: int = 1,
        model: Optional[str] = None,
        version: Optional[str] = None,
        scheduler: Optional[str] = None,
        pipeline: Optional[str] = None,
        strength: Optional[float] = None,
        image_b64: Optional[str] = None,
        skip_auto_export: bool = False,
        auto_start: bool = True,
    ) -> Dict[str, Any]:
        """Submit one art generation request through the daemon art route."""
        self.logger.info(
            "GuiDaemonClient.start_art_generation model=%s version=%s scheduler=%s steps=%s size=%sx%s",
            model,
            version,
            scheduler,
            steps,
            width,
            height,
        )
        payload = self._art_generation_payload(
            prompt, negative_prompt, width, height, steps, cfg_scale, seed,
            num_images, model, version, scheduler, pipeline, strength,
            image_b64, skip_auto_export,
        )
        response = self._request(
            "POST",
            "/api/v1/art/generate",
            json_payload=payload,
            auto_start=auto_start,
            timeout_seconds=30.0,
        )
        return response.json()

    @staticmethod
    def _art_generation_payload(
        prompt: str, negative_prompt: str, width: int, height: int,
        steps: int, cfg_scale: float, seed: Optional[int],
        num_images: int, model: Optional[str], version: Optional[str],
        scheduler: Optional[str], pipeline: Optional[str],
        strength: Optional[float], image_b64: Optional[str],
        skip_auto_export: bool,
    ) -> Dict[str, Any]:
        """Build one art generation request payload."""
        return {
            "prompt": prompt,
            "negative_prompt": negative_prompt,
            "width": width,
            "height": height,
            "steps": steps,
            "cfg_scale": cfg_scale,
            "seed": seed,
            "num_images": num_images,
            "model": model,
            "version": version,
            "scheduler": scheduler,
            "pipeline": pipeline,
            "strength": strength,
            "image_b64": image_b64,
            "skip_auto_export": skip_auto_export,
        }

    def art_job_status(
        self,
        job_id: str,
        *,
        auto_start: bool = False,
    ) -> Dict[str, Any]:
        """Return the current daemon art-job status payload."""
        response = self._request(
            "GET",
            f"/api/v1/art/status/{job_id}",
            auto_start=auto_start,
        )
        return response.json()

    def art_job_result(
        self,
        job_id: str,
        *,
        auto_start: bool = False,
    ) -> bytes:
        """Return the PNG payload for one completed daemon art job.

        Returns only the first batch image; use ``art_job_results`` for
        every checked image from a multi-image request (release D03).
        """
        response = self._request(
            "GET",
            f"/api/v1/art/result/{job_id}",
            auto_start=auto_start,
            timeout_seconds=120.0,
        )
        return response.content

    def art_job_result_at(
        self,
        job_id: str,
        index: int,
        *,
        auto_start: bool = False,
    ) -> bytes:
        """Return the PNG payload for one image of a completed batch job."""
        response = self._request(
            "GET",
            f"/api/v1/art/result/{job_id}/{index}",
            auto_start=auto_start,
            timeout_seconds=120.0,
        )
        return response.content

    def art_job_results(
        self,
        job_id: str,
        *,
        auto_start: bool = False,
    ) -> List[bytes]:
        """Return every checked image's PNG payload for a completed job.

        Uses the job status's ``image_count`` (release D03) to fetch each
        batch image individually; falls back to a single legacy image
        when the daemon reports none (an older/degraded job record).
        """
        status = self.art_job_status(job_id, auto_start=auto_start)
        image_count = int(status.get("image_count") or 0)
        if image_count <= 1:
            return [self.art_job_result(job_id, auto_start=auto_start)]
        return [
            self.art_job_result_at(job_id, index, auto_start=auto_start)
            for index in range(image_count)
        ]

    def _wait_for_art_job_completion(
        self,
        job_id: str,
        *,
        auto_start: bool,
        timeout_seconds: float,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]],
    ) -> None:
        """Poll one art job until it reaches a terminal state.

        Raises RuntimeError on failure, cancellation, or timeout; returns
        normally once the job status is "completed". Shared by
        ``wait_art_job`` and ``wait_art_job_images`` so both fetch
        results (one image vs. every batch image) after the same wait.
        """
        deadline = self._time_fn() + timeout_seconds
        poll_interval = min(
            self._poll_interval_seconds,
            _ART_JOB_POLL_INTERVAL_SECONDS,
        )
        last_status: Optional[str] = None
        last_progress: Optional[float] = None
        while self._time_fn() < deadline:
            status = self.art_job_status(job_id, auto_start=auto_start)
            state = str(status.get("status", "")).lower()
            progress = float(status.get("progress") or 0.0)
            if progress_callback is not None and (
                state != last_status or progress != last_progress
            ):
                progress_callback(status)
            if state != last_status or progress != last_progress:
                self.logger.debug(
                    "GuiDaemonClient._wait_for_art_job_completion job_id=%s status=%s progress=%.1f",
                    job_id,
                    state,
                    progress,
                )
                last_status = state
                last_progress = progress
            if state == "completed":
                return
            if state == "failed":
                raise RuntimeError(
                    str(status.get("error") or "Art generation failed")
                )
            if state == "cancelled":
                raise RuntimeError("Art generation cancelled")
            self._sleep(poll_interval)
        try:
            self.cancel_art_job(job_id, auto_start=False)
        except RuntimeError:
            pass
        raise RuntimeError("Timed out waiting for art generation")

    def wait_art_job(
        self,
        job_id: str,
        *,
        auto_start: bool = False,
        timeout_seconds: float = 1800.0,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> bytes:
        """Poll one art job until it completes and return the PNG bytes.

        Returns only the first batch image for compatibility with
        existing single-image callers; use ``wait_art_job_images`` to
        receive every checked image from a multi-image request.
        """
        self._wait_for_art_job_completion(
            job_id,
            auto_start=auto_start,
            timeout_seconds=timeout_seconds,
            progress_callback=progress_callback,
        )
        return self.art_job_result(job_id, auto_start=auto_start)

    def wait_art_job_images(
        self,
        job_id: str,
        *,
        auto_start: bool = False,
        timeout_seconds: float = 1800.0,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> List[bytes]:
        """Poll one art job until it completes and return every batch image.

        Release issue D03: the Desktop consumer that requests
        ``num_images`` > 1 should use this instead of ``wait_art_job``,
        which only ever returns the first image.
        """
        self._wait_for_art_job_completion(
            job_id,
            auto_start=auto_start,
            timeout_seconds=timeout_seconds,
            progress_callback=progress_callback,
        )
        return self.art_job_results(job_id, auto_start=auto_start)

    def cancel_art_job(
        self,
        job_id: str,
        *,
        auto_start: bool = False,
    ) -> Dict[str, Any]:
        """Cancel one daemon-backed art job."""
        response = self._request(
            "DELETE",
            f"/api/v1/art/cancel/{job_id}",
            auto_start=auto_start,
        )
        return response.json()

    def remove_background(
        self,
        image_binary: bytes,
        *,
        auto_start: bool = True,
    ) -> bytes:
        """Run background removal through the daemon art route."""
        response = self._request(
            "POST",
            "/api/v1/art/remove-background",
            json_payload={
                "image_b64": base64.b64encode(image_binary).decode("ascii")
            },
            auto_start=auto_start,
            timeout_seconds=120.0,
        )
        return response.content

    def load_art_component(
        self,
        component: str,
        *,
        auto_start: bool = True,
    ) -> Dict[str, Any]:
        """Load one explicit art component through the daemon route."""
        response = self._request(
            "POST",
            f"/api/v1/art/components/{component}/load",
            auto_start=auto_start,
            timeout_seconds=120.0,
        )
        return response.json()

    def unload_art_component(
        self,
        component: str,
        *,
        auto_start: bool = False,
    ) -> Dict[str, Any]:
        """Unload one explicit art component through the daemon route."""
        response = self._request(
            "DELETE",
            f"/api/v1/art/components/{component}/unload",
            auto_start=auto_start,
            timeout_seconds=120.0,
        )
        return response.json()

