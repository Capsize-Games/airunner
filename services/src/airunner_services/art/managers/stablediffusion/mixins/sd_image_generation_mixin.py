"""
Mixin providing image generation execution for Stable Diffusion.

This mixin handles the actual image generation process including signal
handling, generation loop, interruption, and result processing.
"""

from typing import Dict, Optional

import torch

from airunner_services.application_exceptions import (
    PipeNotLoadedException,
    InterruptedException,
)
from airunner_services.art.managers.stablediffusion.image_response import (
    ImageResponse,
)
from airunner_services.art.managers.stablediffusion.image_request import (
    MAX_BATCHES_PER_REQUEST,
    MAX_N_SAMPLES,
    MIN_N_SAMPLES,
    clamp_int,
)
from airunner_services.art.runtime_enums import (
    HandlerState,
    EngineResponseCode,
)
from airunner_common.settings import AIRUNNER_CUDA_OUT_OF_MEMORY_MESSAGE
from airunner_services.art.runtime_memory import clear_memory
from airunner_services.content_safety_gate import (
    ContentSafetyDenied,
    enforce_prompt_fields,
    prompt_fields_from_request,
)

# Generic, content-free message surfaced when the mandatory output gate
# withholds a batch. It never names a reason code or image content.
OUTPUT_WITHHELD_MESSAGE = "Art generation failed"


def _is_out_of_memory_error(exc: Exception) -> bool:
    """Return whether an exception represents GPU memory exhaustion."""
    return "out of memory" in str(exc).lower() or isinstance(
        exc,
        torch.cuda.OutOfMemoryError,
    )


class SDImageGenerationMixin:
    """Mixin providing image generation execution for Stable Diffusion."""

    def handle_generate_signal(self, message: Optional[Dict] = None):
        """
        Handle image generation request signal.

        Args:
            message: Signal message containing image_request.

        Main entry point for image generation. Handles scheduler changes,
        state management, and delegates to _generate().
        """
        self.image_request = message.get("image_request", None)

        if not self.image_request:
            raise ValueError("ImageRequest is None")

        # Always (re)apply the requested scheduler to avoid lingering config
        requested_scheduler = self.image_request.scheduler
        current_scheduler = self.scheduler_name
        self.logger.debug(
            f"[SCHEDULER CHECK] Requested: '{requested_scheduler}', Current: '{current_scheduler}'"
        )
        if requested_scheduler != current_scheduler:
            self.logger.info(
                f"[SCHEDULER CHANGE] Switching from '{current_scheduler}' to '{requested_scheduler}'"
            )
        # Reload even if names match to guarantee fresh config/flags
        if requested_scheduler:
            self._load_scheduler(requested_scheduler)

        self._clear_cached_properties()

        if self._current_state not in (
            HandlerState.GENERATING,
            HandlerState.PREPARING_TO_GENERATE,
        ):
            try:
                self._generate()
            except ContentSafetyDenied as denied:
                self._deny_generate(denied)
            else:
                self._current_state = HandlerState.READY
                clear_memory()
        self.handle_requested_action()

        # Clear the image request so that we no longer
        # use its values in the next request.
        self.image_request = None

    def interrupt_image_generation(self):
        """
        Request interruption of ongoing image generation.

        Sets flag that will be checked during generation loop to stop early.
        """
        if self._current_state in (
            HandlerState.PREPARING_TO_GENERATE,
            HandlerState.GENERATING,
        ):
            self.do_interrupt_image_generation = True
            try:
                self.logger.debug(
                    "interrupt_image_generation called: setting do_interrupt_image_generation=True for %s",
                    getattr(self, "model_type", None),
                )
            except Exception:
                pass

    def _deny_generate(self, denied: ContentSafetyDenied) -> None:
        """Route an in-pipeline gate denial to the generic error path.

        Only the generic message and the generic reason code leave;
        the request text is never logged or surfaced.
        """
        message = str(denied)
        self.logger.warning(
            "Art generation rejected by content safety policy "
            "(reason=%s)",
            denied.result.reason,
        )
        if self.image_request is not None:
            callback = self.image_request.callback
            if callable(callback):
                callback(message)
        self.api.worker_response(
            code=EngineResponseCode.ERROR,
            message=message,
        )

    def _generate(self):
        """
        Execute image generation process.

        Main generation loop that:
        1. Prepares data and loads prompt embeddings
        2. Runs pipeline inference
        3. Exports images
        4. Sends responses

        Handles interruption and errors gracefully.

        The input gate runs first: this is the in-pipeline choke point
        shared by every BaseDiffusersModelManager subclass, so a direct
        in-process generate call cannot bypass the mandatory hash check.
        Raises :class:`ContentSafetyDenied` with only the generic
        message before any pipeline, embedding, or inference work.
        """
        data = self._prepare_generation()

        try:
            self._run_generation_loop(data)
        except InterruptedException:
            self._handle_generation_interrupt()

        clear_memory()

    def _prepare_generation(self):
        """Run the input gate and stage generation data."""
        enforce_prompt_fields(
            prompt_fields_from_request(self.image_request)
        )
        self.logger.debug(f"[GEN DEBUG] _generate called: self._pipe={self._pipe}, self={id(self)}")
        if self._pipe is None:
            raise PipeNotLoadedException()

        self._load_prompt_embeds()
        clear_memory()
        data = self._prepare_data(self.active_rect)
        self._current_state = HandlerState.GENERATING
        return data

    def _run_generation_loop(self, data) -> None:
        """Process pipeline results until one batch withholds generation."""
        for results in self._get_results(data):
            if not self._handle_generation_results(data, results):
                break

    def _handle_generation_results(self, data, results) -> bool:
        """Process one pipeline result; False stops the generation loop."""
        # Benchmark getting images from results
        images = results.get("images", [])

        nsfw_flags = []

        if images is not None:
            if images:
                gated_images = self._apply_mandatory_output_gate(
                    images
                )
                if gated_images is None:
                    self._withhold_generation_batch()
                    return False
                images = gated_images
                images, nsfw_flags = self._gate_nsfw_images(images)

            self.api.art.final_progress_update(
                total=self.image_request.steps
            )

            export_data = {**data, **self._build_export_data(nsfw_flags)}

            self.image_export_worker.add_to_queue(
                {
                    "images": images,
                    "data": export_data,
                }
            )
        else:
            images = images or []
            nsfw_flags = [False] * len(images)
            export_data = data

        self._current_state = HandlerState.PREPARING_TO_GENERATE
        response, code = self._build_image_response(export_data, images)
        if self.image_request.callback:
            self.image_request.callback(response)
        self.api.worker_response(code=code, message=response)
        return True

    def _withhold_generation_batch(self) -> None:
        """Report one withheld batch on the callback and response channels."""
        if self.image_request.callback:
            self.image_request.callback(
                OUTPUT_WITHHELD_MESSAGE
            )
        self.api.worker_response(
            code=EngineResponseCode.ERROR,
            message=OUTPUT_WITHHELD_MESSAGE,
        )

    def _gate_nsfw_images(self, images):
        """Mark NSFW images and log when any flag was raised."""
        processed_images, nsfw_flags = (
            self._check_and_mark_nsfw_images(images)
        )
        if any(nsfw_flags):
            self.logger.info(
                "NSFW content detected in generated batch; marked images will be returned"
            )
        return processed_images, nsfw_flags

    def _build_export_data(self, nsfw_flags) -> dict:
        """Assemble the export metadata dict for one generated batch."""
        return {
            "current_prompt": self._current_prompt,
            "current_prompt_2": self._current_prompt_2,
            "current_negative_prompt": self._current_negative_prompt,
            "current_negative_prompt_2": self._current_negative_prompt_2,
            "image_request": self.image_request,
            "model_path": self.model_path,
            "version": self.version,
            "scheduler_name": self.scheduler_name,
            "loaded_embeddings": self._loaded_embeddings,
            "is_txt2img": self.is_txt2img,
            "is_img2img": self.is_img2img,
            "is_inpaint": self.is_inpaint,
            "is_outpaint": self.is_outpaint,
            "mask_blur": self.mask_blur,
            "memory_settings_flags": self._memory_settings_flags,
            "application_settings": self.application_settings,
            "path_settings": self.path_settings,
            "metadata_settings": self.metadata_settings,
            "nsfw_detected": nsfw_flags,
            "nsfw_filter_active": self.use_safety_checker,
        }

    def _build_image_response(self, data, images):
        """Build one result response and its status code."""
        response = None
        code = EngineResponseCode.NONE
        try:
            response = ImageResponse(
                images=images,
                data=data,
                active_rect=self.active_rect,
                is_outpaint=self.is_outpaint,
                node_id=self.image_request.node_id,
            )
            code = EngineResponseCode.IMAGE_GENERATED

            # Send image to canvas for layer support (if not a node-based generation)
            self._send_response_to_canvas(response)
        except PipeNotLoadedException as e:
            self.logger.error(e)
        except InterruptedException:
            code = EngineResponseCode.INTERRUPTED
        except Exception as e:
            code = EngineResponseCode.ERROR
            error_message = f"Error generating image: {e}"
            response = error_message
            if _is_out_of_memory_error(e):
                code = EngineResponseCode.INSUFFICIENT_GPU_MEMORY
                response = AIRUNNER_CUDA_OUT_OF_MEMORY_MESSAGE
            self.logger.error(error_message)
        return response, code

    def _send_response_to_canvas(self, response) -> None:
        """Send one response to the canvas when art support is available."""
        if response.node_id is None and hasattr(self.api, "art"):
            try:
                self.api.art.canvas.send_image_to_canvas(response)
            except Exception as e:
                self.logger.debug(
                    f"Failed to send image to canvas: {e}"
                )

    def _handle_generation_interrupt(self) -> None:
        """Report interruption and reset generation state."""
        self.logger.debug("Image generation interrupted")
        self._current_state = HandlerState.READY
        self.api.worker_response(
            code=EngineResponseCode.INTERRUPTED,
            message="Image generation interrupted",
        )
        self.do_interrupt_image_generation = False

    def _apply_mandatory_output_gate(self, images):
        """
        Run the mandatory output gate over one batch.

        Returns the gated images when every batch member is released,
        or None when the batch must be withheld (flagged, uncertain,
        error, or evaluator unavailable). Runs independently of the
        optional NSFW preference: disabling that filter never skips
        this gate, and allowed batches still reach the optional filter.
        """
        from airunner_services.art.utils.nsfw_checker import (
            check_images_mandatory,
        )

        outputs, _withheld, batch = check_images_mandatory(list(images))
        if batch.all_allowed:
            return outputs
        self.logger.warning(
            "Art output withheld by mandatory image check (reason=%s)",
            ",".join(batch.reasons),
        )
        return None

    def _get_results(self, data):
        """
        Run pipeline inference and yield results.

        Args:
            data: Generation parameters dictionary.

        Yields:
            Pipeline results for each batch.

        Handles infinite generation mode and interruption checks.
        """
        with torch.no_grad(), torch.amp.autocast(
            "cuda", dtype=self.data_type, enabled=True
        ):
            requested = clamp_int(
                self.image_request.n_samples,
                MIN_N_SAMPLES,
                MAX_N_SAMPLES,
                1,
            )
            # Infinite mode still requires an explicit opt-in flag and is
            # capped: batches stop after MAX_BATCHES_PER_REQUEST so one
            # request can never loop forever.
            budgeted = (
                MAX_BATCHES_PER_REQUEST
                if self.image_request.generate_infinite_images
                else min(requested, MAX_BATCHES_PER_REQUEST)
            )
            total = 0
            while total < budgeted:
                if self.do_interrupt_image_generation:
                    raise InterruptedException()
                results = self._pipe(**data)

                # Debug: Check what we got from the pipeline
                import numpy as np
                from PIL import Image

                if "images" in results and len(results["images"]) > 0:
                    img = results["images"][0]
                    if isinstance(img, Image.Image):
                        img_array = np.array(img)
                        self.logger.info(
                            f"[PIPELINE DEBUG] Image type: PIL Image"
                        )
                        self.logger.info(
                            f"[PIPELINE DEBUG] Image shape: {img_array.shape}"
                        )
                        self.logger.info(
                            f"[PIPELINE DEBUG] Image dtype: {img_array.dtype}"
                        )
                        self.logger.info(
                            f"[PIPELINE DEBUG] Image min: {img_array.min()}, max: {img_array.max()}"
                        )
                        self.logger.info(
                            f"[PIPELINE DEBUG] Unique values: {len(np.unique(img_array))}"
                        )
                    else:
                        self.logger.info(
                            f"[PIPELINE DEBUG] Image type: {type(img)}"
                        )

                yield results
                total += 1

    def _callback(self, _pipe, _i, _t, callback_kwargs):
        """
        Progress callback during generation.

        Args:
            _pipe: Pipeline instance.
            _i: Current step index.
            _t: Current timestep.
            callback_kwargs: Additional callback parameters.

        Returns:
            Updated callback_kwargs.
        """
        self.api.art.progress_update(step=_i, total=self.image_request.steps)
        return callback_kwargs

    def _interrupt_callback(self, _pipe, _i, _t, callback_kwargs):
        """
        Interrupt-aware callback during generation.

        Args:
            _pipe: Pipeline instance.
            _i: Current step index.
            _t: Current timestep.
            callback_kwargs: Additional callback parameters.

        Returns:
            Updated callback_kwargs.

        Raises:
            InterruptedException: If interruption was requested.
        """
        if self.do_interrupt_image_generation:
            self.do_interrupt_image_generation = False
            raise InterruptedException()
        else:
            self._callback(_pipe, _i, _t, callback_kwargs)
        return callback_kwargs
