"""Process supervision for the llama.cpp sidecar runtime."""

from __future__ import annotations

import os
import secrets
import stat
import subprocess
import time
from typing import Any, Callable, Optional
from urllib.error import URLError
from urllib.request import urlopen

from airunner_services.runtimes.contracts import RuntimeHealthStatus
from airunner_services.runtimes.file_policy import PathPolicyError
from airunner_services.runtimes.file_policy import resolve_existing_file
from airunner_services.runtimes.native_backend_profiles import (
	NativeBackendUnavailable,
)
from airunner_services.runtimes.llama_cpp_runtime_settings import (
	LlamaCppRuntimeSettings,
)
from airunner_services.config.runtime_layout import (
	build_runtime_directory_layout,
)
from airunner_services.api.loopback_token import (
	get_or_create_loopback_token,
	load_loopback_token,
	loopback_token_path,
)


HealthOpener = Callable[..., Any]
ProcessFactory = Callable[..., subprocess.Popen]
FULL_GPU_OFFLOAD_LAYERS = 999


class SidecarLauncher:
	"""Own the lifecycle of a long-lived llama.cpp server process."""

	def __init__(
		self,
		settings: LlamaCppRuntimeSettings,
		*,
		process_factory: ProcessFactory = subprocess.Popen,
		health_opener: HealthOpener = urlopen,
		sleep: Callable[[float], None] = time.sleep,
		time_fn: Callable[[], float] = time.monotonic,
	) -> None:
		self.settings = settings
		self._process_factory = process_factory
		self._health_opener = health_opener
		self._sleep = sleep
		self._time_fn = time_fn
		self._process: Optional[subprocess.Popen] = None
		self._last_error = ""
		self._log_handle = None
		self._api_key: Optional[str] = None

	@property
	def endpoint(self) -> str:
		"""Return the local HTTP endpoint for the managed process."""
		return self.settings.endpoint

	@property
	def last_error(self) -> str:
		"""Return the last launcher error message when one exists."""
		return self._last_error

	def command(self) -> list[str]:
		"""Build the llama-server command line for the current settings."""
		model_path = self._required_model_path()
		# Service negative values request full GPU offload. Native llama.cpp
		# b9523 with --fit off mis-assigns layer 0 of Qwen3.5 Gated Delta Net
		# models to CPU when passed -2 or 'all', breaking multi-batch streams.
		gpu_layers = (
			FULL_GPU_OFFLOAD_LAYERS
			if self.settings.n_gpu_layers < 0
			else self.settings.n_gpu_layers
		)
		command = [
			self.settings.executable,
			"--host",
			self.settings.host,
			"--port",
			str(self.settings.port),
			"--model",
			model_path,
			"--ctx-size",
			str(self.settings.n_ctx),
			"--n-gpu-layers",
			str(gpu_layers),
			"--api-key-file",
			str(loopback_token_path()),
		]
		optional_flags = (
			("--device", self.settings.requested_device),
			("--fit", self.settings.fit),
			("--batch-size", self.settings.n_batch),
			(
				"--flash-attn",
				None
				if self.settings.flash_attn is None
				else "on" if self.settings.flash_attn else "off",
			),
			("--cache-type-k", self.settings.cache_type_k),
			("--cache-type-v", self.settings.cache_type_v),
			("--repeat-last-n", self.settings.repeat_last_n),
		)
		for flag, value in optional_flags:
			if value is not None:
				command.extend((flag, str(value)))
		return command

	def start(self) -> None:
		"""Start the sidecar and wait until its health endpoint responds."""
		self._api_key = self._ensure_api_key_file()
		if self.is_ready():
			return
		self._last_error = ""
		self._spawn_if_needed()
		self._wait_until_ready()

	def stop(self) -> None:
		"""Stop the managed process when one is running."""
		process = self._process
		self._process = None
		try:
			if process is None or process.poll() is not None:
				return
			process.terminate()
			try:
				process.wait(timeout=5)
			except subprocess.TimeoutExpired:
				process.kill()
				process.wait(timeout=5)
		finally:
			self._close_log_handle()

	def is_running(self) -> bool:
		"""Return True when the subprocess is still alive."""
		return self._process is not None and self._process.poll() is None

	def is_ready(self) -> bool:
		"""Return True when the subprocess health endpoint is responding."""
		if not self.is_running():
			return False
		try:
			with self._health_opener(self._health_url(), timeout=1) as response:
				return 200 <= getattr(response, "status", 0) < 300
		except (OSError, URLError):
			return False

	def health_status(self) -> tuple[RuntimeHealthStatus, str]:
		"""Return the runtime health state exposed to AIRunner."""
		if self.is_ready():
			return RuntimeHealthStatus.READY, "ready"
		if self.is_running():
			return RuntimeHealthStatus.STARTING, "starting"
		if self._process is not None and self._process.poll() is not None:
			code = self._process.poll()
			return RuntimeHealthStatus.FAILED, f"exited with code {code}"
		if self._last_error:
			return RuntimeHealthStatus.FAILED, self._last_error
		return RuntimeHealthStatus.STOPPED, "not loaded"

	def _required_model_path(self) -> str:
		"""Return the configured GGUF path or raise a helpful error."""
		model_path = self.settings.model_path
		if not model_path:
			raise RuntimeError("No GGUF model is configured for llama.cpp")
		try:
			return resolve_existing_file(
				model_path,
				label="Configured GGUF model",
				allowed_suffixes=(".gguf",),
			)
		except PathPolicyError as error:
			raise RuntimeError(str(error)) from error

	@staticmethod
	def _ensure_api_key_file() -> str:
		"""Provision and validate the existing private loopback credential."""
		token = get_or_create_loopback_token()
		persisted = load_loopback_token()
		path = loopback_token_path()
		try:
			info = path.lstat()
			private_regular_file = (
				stat.S_ISREG(info.st_mode)
				and stat.S_IMODE(info.st_mode) == 0o600
			)
		except OSError:
			private_regular_file = False
		if (
			persisted is None
			or not private_regular_file
			or not secrets.compare_digest(token, persisted)
		):
			raise RuntimeError(
				"Unable to validate the private local runtime credential file"
			)
		return token

	def internal_auth_headers(self) -> dict[str, str]:
		"""Return auth headers for requests made to this managed child only."""
		if not self._api_key:
			return {}
		return {"Authorization": f"Bearer {self._api_key}"}

	def _spawn_if_needed(self) -> None:
		"""Spawn the subprocess when it is not already alive."""
		if self.is_running():
			return
		command = self.command()
		environment = self._environment()
		stdout_handle = self._stdout_target()
		try:
			self._process = self._process_factory(
				command,
				stdout=stdout_handle,
				stderr=subprocess.STDOUT,
				env=environment,
			)
		except OSError as exc:
			self._close_log_handle()
			self._last_error = str(exc)
			raise RuntimeError(str(exc)) from exc

	def _wait_until_ready(self) -> None:
		"""Poll the sidecar until it becomes healthy or times out."""
		deadline = self._time_fn() + self.settings.startup_timeout_seconds
		while self._time_fn() < deadline:
			if self.is_ready():
				return
			if self._process is not None and self._process.poll() is not None:
				code = self._process.poll()
				self._last_error = f"llama.cpp exited with code {code}"
				raise RuntimeError(self._last_error)
			self._sleep(0.1)

		self.stop()
		self._last_error = "Timed out waiting for llama.cpp to become ready"
		raise RuntimeError(self._last_error)

	def _health_url(self) -> str:
		"""Return the sidecar health-check URL."""
		return f"{self.endpoint}/health"

	def _environment(self) -> dict[str, str]:
		"""Return the child-process environment for the llama sidecar."""
		layout = build_runtime_directory_layout()
		layout.ensure_exists()
		environment = os.environ.copy()
		environment.update(layout.as_environment())
		if self.settings.backend_profile == "cuda-sm120a":
			if "CUDA_VISIBLE_DEVICES" in environment:
				raise NativeBackendUnavailable(
					"CUDA SM120a runtime does not support CUDA_VISIBLE_DEVICES "
					"remapping; unset it and retry"
				)
			environment["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
		return environment

	def _open_log_handle(self):
		"""Open the standardized log file for the llama sidecar."""
		layout = build_runtime_directory_layout()
		layout.ensure_exists()
		self._close_log_handle()
		self._log_handle = open(layout.log_file("llama-sidecar"), "ab")
		return self._log_handle

	def _stdout_target(self):
		"""Return the stdout target based on explicit file-logging opt-in."""
		if os.environ.get("AIRUNNER_SAVE_LOG_TO_FILE", "0") == "1":
			return self._open_log_handle()
		return subprocess.DEVNULL

	def _close_log_handle(self) -> None:
		"""Close the launcher-owned log file handle when one exists."""
		log_handle = self._log_handle
		self._log_handle = None
		if log_handle is not None:
			log_handle.close()


__all__ = ["SidecarLauncher"]
