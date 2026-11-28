"""
Mixin providing generation data preparation for Stable Diffusion.

This mixin handles preparing all parameters and data for image generation
including prompts, images, masks, and scheduler-specific setup.
"""

from typing import Any, Dict, Optional

import PIL
from PIL.Image import Image

from airunner_services.art.managers.stablediffusion.noise_sampler import (
    DeterministicSDENoiseSampler,
)
from airunner_services.art.managers.stablediffusion.image_request import (
    MAX_IMAGES_PER_BATCH,
    MAX_INFERENCE_STEPS,
    MAX_STRENGTH,
    MIN_IMAGES_PER_BATCH,
    MIN_INFERENCE_STEPS,
    MIN_STRENGTH,
    clamp_float,
    clamp_int,
    snap_dimension,
)
from airunner_common.settings import AIRUNNER_MIN_NUM_INFERENCE_STEPS_IMG2IMG


class SDGenerationPreparationMixin:
    """Mixin providing generation data preparation for Stable Diffusion."""

    def _build_conditioning_tensors(
        self, compel_prompt, compel_negative_prompt
    ):
        """
        Build conditioning tensors using Compel for weighted prompts.

        Args:
            compel_prompt: Prompt string with compel syntax.
            compel_negative_prompt: Negative prompt with compel syntax.

        Returns:
            Tuple of (prompt_embeds, pooled_embeds, negative_embeds, negative_pooled).
        """
        prompt_embeds = self._compel_proc.build_conditioning_tensor(
            compel_prompt
        )
        negative_prompt_embeds = self._compel_proc.build_conditioning_tensor(
            compel_negative_prompt
        )
        return prompt_embeds, None, negative_prompt_embeds, None

    def _prepare_compel_data(self, data: Dict) -> Dict:
        """
        Add Compel prompt embeddings to generation data.

        Args:
            data: Generation parameters dictionary.

        Returns:
            Updated data dictionary with prompt embeddings.
        """
        data.update(
            {
                "prompt_embeds": self._prompt_embeds,
                "negative_prompt_embeds": self._negative_prompt_embeds,
            }
        )
        return data

    def _prepare_data(self, active_rect=None) -> Dict:
        """
        Prepare all parameters for Stable Diffusion generation.

        Args:
            active_rect: Active canvas rectangle for outpainting.

        Returns:
            Dictionary of generation parameters for pipeline.

        Handles txt2img, img2img, inpaint, and outpaint modes.
        """
        self.logger.debug("Preparing data")
        self._set_seed()

        width, height, data = self._prepare_generation_config()
        image, mask = self._resolve_generation_image_and_mask(
            data, width, height, active_rect
        )
        self._apply_generation_image_data(data, image, mask, width, height)

        # DEBUG: Log strength value from image_request
        self.logger.debug(
            "[PREPARE_DATA DEBUG] image_request.strength=%s, is_img2img=%s",
            self.image_request.strength, getattr(self, "is_img2img", False)
        )
        data.update(
            {
                "strength": clamp_float(
                    self.image_request.strength,
                    MIN_STRENGTH,
                    MAX_STRENGTH,
                    0.5,
                ),
            }
        )

        # Prepare deterministic noise for SDE schedulers
        data = self._prepare_sde_noise_sampler(data)

        return data

    def _prepare_generation_config(self):
        """Snap dimensions and build the base generation config."""
        width = snap_dimension(self.image_request.width, 1024)
        height = snap_dimension(self.image_request.height, 1024)
        steps = clamp_int(
            self.image_request.steps,
            MIN_INFERENCE_STEPS,
            MAX_INFERENCE_STEPS,
            20,
        )
        images_per_batch = clamp_int(
            self.image_request.images_per_batch,
            MIN_IMAGES_PER_BATCH,
            MAX_IMAGES_PER_BATCH,
            1,
        )

        data = {
            "width": width,
            "height": height,
            "clip_skip": int(self.image_request.clip_skip),
            "num_inference_steps": steps,
            "callback_on_step_end": self._interrupt_callback,
            "generator": self.generator,
            # Use 1 as default if images_per_batch is None
            "num_images_per_prompt": images_per_batch,
        }

        if self.use_compel:
            data = self._prepare_compel_data(data)

        else:
            data.update(
                {
                    "prompt": self.prompt,
                    "negative_prompt": self.negative_prompt,
                }
            )
        return width, height, data

    def _resolve_generation_image_and_mask(
        self, data, width, height, active_rect=None
    ):
        """Resolve the source image/mask for the active generation mode."""
        if self.is_txt2img or self.is_outpaint or self.is_img2img:
            data.update({"width": width, "height": height})

        if self.is_img2img:
            return self._resolve_img2img_image(data), None
        if self.is_inpaint:
            return self._resolve_inpaint_image_and_mask()
        if self.is_outpaint:
            return self._resolve_outpaint_image_and_mask(
                width, height, active_rect
            )
        if self.image_request.image is not None:
            return self.image_request.image, None
        return None, None

    def _resolve_img2img_image(self, data):
        """Resolve the img2img source image and enforce its step floor."""
        # Use image from image_request if available (passed from GUI),
        # otherwise fall back to img2img_image property
        image = (
            self.image_request.image
            if self.image_request.image is not None
            else self.img2img_image
        )
        if (
            data["num_inference_steps"]
            < AIRUNNER_MIN_NUM_INFERENCE_STEPS_IMG2IMG
        ):
            data["num_inference_steps"] = (
                AIRUNNER_MIN_NUM_INFERENCE_STEPS_IMG2IMG
            )
        return image

    def _resolve_inpaint_image_and_mask(self):
        """Resolve and validate the inpaint image/mask pair."""
        image = self.image_request.image
        if image is None:
            image = self.img2img_image_cached or self.drawing_pad_image
        mask = self.image_request.mask
        if mask is None:
            mask = self.drawing_pad_mask
        if image is None:
            raise ValueError("No image provided for inpainting")
        if mask is None:
            raise ValueError("No mask provided for inpainting")
        return image, mask

    def _resolve_outpaint_image_and_mask(self, width, height, active_rect=None):
        """Resolve and validate the outpaint image/mask pair."""
        image = self.image_request.image
        if image is None:
            image = self.outpaint_image
        if image is None:
            image = self.drawing_pad_image
        mask = self.image_request.mask
        if mask is None:
            mask = self.drawing_pad_mask
        if image is None:
            raise ValueError("No image provided for outpainting")
        if mask is None:
            raise ValueError("No mask provided for outpainting")
        if active_rect is None:
            from airunner_services.art.managers.stablediffusion.rect import (
                Rect,
            )

            active_rect = Rect(0, 0, width, height)

        # Crop the image based on the active grid location
        active_grid_x = active_rect.left()
        active_grid_y = active_rect.top()
        cropped_image = image.crop(
            (
                active_grid_x,
                active_grid_y,
                width + active_grid_x,
                height + active_grid_y,
            )
        )

        # Create a new image with a black strip at the bottom
        new_image = PIL.Image.new("RGBA", (width, height), (0, 0, 0, 255))
        new_image.paste(cropped_image, (0, 0))
        image = new_image.convert("RGB")
        return image, mask

    def _apply_generation_image_data(self, data, image, mask, width, height) -> None:
        """Attach resized image/mask data to the generation config."""
        data["guidance_scale"] = self.image_request.scale

        if image is not None:
            image = self._resize_image(image, width, height)
            data["image"] = image

        if mask is not None and (self.is_outpaint or self.is_inpaint):
            mask = self._resize_image(mask, width, height)
            if self.is_outpaint:
                mask = self._pipe.mask_processor.blur(
                    mask, blur_factor=self.mask_blur
                )
            data["mask_image"] = mask

    @staticmethod
    def _resize_image(
        image: Image, max_width: int, max_height: int
    ) -> Optional[Image]:
        """
        Resize image to fit within max dimensions while maintaining aspect ratio.

        Args:
            image: Input PIL Image.
            max_width: Maximum allowed width.
            max_height: Maximum allowed height.

        Returns:
            Resized PIL Image or original if already within bounds.
        """
        if image is None:
            return None

        # Get the original dimensions
        original_width, original_height = image.size

        # Check if resizing is necessary
        if original_width <= max_width and original_height <= max_height:
            return image

        # Calculate the aspect ratio
        aspect_ratio = original_width / original_height

        # Determine the new dimensions while maintaining the aspect ratio
        if aspect_ratio > 1:
            # Landscape orientation
            new_width = min(max_width, original_width)
            new_height = int(new_width / aspect_ratio)
        else:
            # Portrait orientation or square
            new_height = min(max_height, original_height)
            new_width = int(new_height * aspect_ratio)

        # Resize the image
        resized_image = image.resize(
            (new_width, new_height), PIL.Image.Resampling.LANCZOS
        )
        return resized_image

    def _is_sde_scheduler(self) -> bool:
        """
        Check if current scheduler is an SDE variant.

        Returns:
            True if scheduler uses SDE algorithm.
        """
        if not self._pipe or not hasattr(self._pipe, "scheduler"):
            return False

        scheduler = self._pipe.scheduler
        if not hasattr(scheduler, "config"):
            return False

        algorithm_type = getattr(scheduler.config, "algorithm_type", "")
        return "sde" in algorithm_type.lower()

    def _prepare_sde_noise_sampler(
        self, data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Prepare deterministic noise sampler for SDE schedulers.

        Args:
            data: Generation parameters dictionary.

        Returns:
            Updated data with noise_sampler if using SDE scheduler.

        For DPM++ SDE and similar schedulers, ensures deterministic noise
        generation across batch sizes, matching AUTOMATIC1111's approach.
        """
        if not self._is_sde_scheduler():
            return data

        # Check if determinism is enabled in settings
        if not getattr(
            self.application_settings, "enable_sde_determinism", True
        ):
            return data

        # Get the seed for this generation
        seed = self.image_request.seed

        # Create deterministic noise sampler
        noise_sampler = DeterministicSDENoiseSampler(
            seed=seed, device=self._device
        )

        # Log that we're using deterministic SDE noise
        self.logger.debug(
            "🎲 Using deterministic SDE noise sampler with seed %s for scheduler %s",
            seed,
            self.scheduler_name,
        )

        # Store in data dict - diffusers may use this if the scheduler supports it
        # Note: This is a best-effort approach; not all diffusers schedulers
        # expose a noise_sampler parameter, but we set it in case they do.
        data["noise_sampler"] = noise_sampler

        return data

    def _set_seed(self):
        """
        Set random seed for deterministic generation.

        Uses seed from current image request.
        """
        seed = self.image_request.seed
        self.generator.manual_seed(seed)
