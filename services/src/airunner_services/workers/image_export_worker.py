"""Service-owned image export worker."""

import datetime
import os
from typing import Any, Dict, List, Optional

from airunner_services.art.managers.stablediffusion import image_generation
from airunner_services.utils.application.enum_resolver import signal_code_proxy
from airunner_services.workers.worker import QueueType, Worker


SignalCode = signal_code_proxy({"IMAGE_EXPORTED": "image_exported_signal"})


class ImageExportWorker(Worker):
	"""Export generated images and metadata to disk."""

	queue_type = QueueType.GET_LAST_ITEM

	def handle_message(self, message: Dict):
		"""Export one queued image batch and emit its path signal."""
		images = message.get("images", [])
		data = message.get("data", {})
		self._export_images(images, data)

	def _export_images(self, images, data):
		image_request = data.get("image_request")
		if data.get("skip_auto_export") or getattr(
			image_request,
			"skip_auto_export",
			False,
		):
			return
		application_settings = data.get("application_settings")
		path_settings = data.get("path_settings")
		if not application_settings.auto_export_images:
			return
		extension = application_settings.image_export_type
		filename = "image"
		file_path = os.path.expanduser(
			os.path.join(path_settings.image_path, f"{filename}.{extension}")
		)
		metadata = self._initialize_metadata(images, data)
		image_generation.export_images_with_metadata(
			images,
			file_path,
			metadata,
		)
		self.emit_signal(SignalCode.IMAGE_EXPORTED, {"file_path": file_path})

	def _initialize_metadata(
		self,
		images: List[Any],
		data: Dict,
	) -> Optional[dict]:
		metadata = None
		metadata_settings = data.get("metadata_settings")
		if metadata_settings.export_metadata:
			image_request = data.get("image_request")
			metadata_dict = self._build_metadata_dict(
				metadata_settings, data, image_request
			)
			memory_settings_flags = data.get("memory_settings_flags", {})
			metadata_dict["tome_sd"] = memory_settings_flags.get(
				"use_tome_sd",
				False,
			)
			metadata_dict["tome_ratio"] = memory_settings_flags.get(
				"tome_ratio",
				0.0,
			)
			metadata = [metadata_dict for _ in range(len(images))]
		return metadata

	def _build_metadata_dict(
		self,
		metadata_settings,
		data: Dict,
		image_request,
	) -> dict:
		"""Build the per-export metadata dict from settings flags."""
		metadata_dict = self._prompt_metadata(metadata_settings, data)
		if metadata_settings.image_export_metadata_scale:
			metadata_dict["scale"] = data.get("guidance_scale", 0)
		if metadata_settings.image_export_metadata_seed:
			metadata_dict["seed"] = image_request.seed
		if metadata_settings.image_export_metadata_steps:
			metadata_dict["steps"] = image_request.steps
		if metadata_settings.image_export_metadata_ddim_eta:
			metadata_dict["ddim_eta"] = image_request.ddim_eta
		if metadata_settings.image_export_metadata_iterations:
			metadata_dict["num_inference_steps"] = data[
				"num_inference_steps"
			]
		if metadata_settings.image_export_metadata_samples:
			metadata_dict["n_samples"] = image_request.n_samples
		if metadata_settings.image_export_metadata_model:
			metadata_dict["model"] = data.get("model_path", "")
		if metadata_settings.image_export_metadata_version:
			metadata_dict["version"] = data.get("version", "")
		if metadata_settings.image_export_metadata_scheduler:
			metadata_dict["scheduler"] = data.get("scheduler_name", "")
		if metadata_settings.image_export_metadata_strength:
			metadata_dict["strength"] = data.get("strength", 0)
		if metadata_settings.image_export_metadata_timestamp:
			metadata_dict["timestamp"] = datetime.datetime.now(
				datetime.timezone.utc
			).isoformat()
		metadata_dict.update(self._action_metadata(data))
		return metadata_dict

	@staticmethod
	def _prompt_metadata(metadata_settings, data: Dict) -> dict:
		"""Build the prompt-related metadata entries for set flags."""
		metadata_dict = {}
		if metadata_settings.image_export_metadata_prompt:
			metadata_dict["prompt"] = data.get("current_prompt", "")
			metadata_dict["prompt_2"] = data.get("current_prompt_2", "")
		if metadata_settings.image_export_metadata_negative_prompt:
			metadata_dict["negative_prompt"] = data.get(
				"current_negative_prompt",
				"",
			)
			metadata_dict["negative_prompt_2"] = data.get(
				"current_negative_prompt_2",
				"",
			)
		return metadata_dict

	@staticmethod
	def _action_metadata(data: Dict) -> dict:
		"""Return the action (and outpaint extras) for the export mode."""
		if data.get("is_txt2img", False):
			return {"action": "txt2img"}
		if data.get("is_img2img", False):
			return {"action": "img2img"}
		if data.get("is_inpaint", False):
			return {"action": "inpaint"}
		if data.get("is_outpaint", False):
			return {
				"action": "outpaint",
				"mask_blur": data.get("mask_blur", 0),
			}
		return {}