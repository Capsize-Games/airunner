"""Runtime registry bootstrap helpers."""

import os
from typing import Any, Optional

from airunner_services.runtimes.contracts import RuntimeKind, RuntimeMode
from airunner_services.runtimes.registry import RuntimeRegistry, RuntimeRoute
from airunner_services.runtimes.sidecar_art_client import (
    register_sidecar_art_client,
)
from airunner_services.runtimes.sidecar_llm_client import (
    register_sidecar_llm_client,
)
from airunner_services.runtimes.sidecar_stt_client import (
    register_sidecar_stt_client,
)
from airunner_services.runtimes.sidecar_tts_client import (
    register_sidecar_tts_client,
)
from airunner_services.runtimes.local_fallback import (
    LocalFallbackArtClient,
    LocalFallbackSTTClient,
    LocalFallbackTTSClient,
    register_local_fallback_clients,
)
from airunner_services.runtimes.sidecar_art_client import SidecarArtClient
from airunner_services.runtimes.sidecar_llm_client import SidecarLLMClient
from airunner_services.runtimes.sidecar_stt_client import SidecarSTTClient
from airunner_services.runtimes.sidecar_tts_client import SidecarTTSClient


def _register_muse_art_client(registry: RuntimeRegistry) -> None:
    if not os.environ.get("MODEL_API_KEY"):
        return
    try:
        from airunner_services.runtimes import muse_art_client as muse
    except ImportError:
        return
    register = getattr(muse, "register_muse_art_client", None)
    if callable(register):
        register(registry)
        return
    client_cls = getattr(muse, "MuseArtClient", None)
    if client_cls is None:
        return
    route = RuntimeRoute(
        RuntimeKind.ART,
        provider="muse",
        deployment_mode=RuntimeMode.CLOUD.value,
    )
    registry.register(route, client_cls())


def build_runtime_registry(
    app_instance: Optional[Any] = None,
) -> RuntimeRegistry:
    """Build the default runtime registry for the current process."""
    registry = RuntimeRegistry()
    signal_source = app_instance if hasattr(app_instance, "emit_signal") else None
    register_local_fallback_clients(
        registry,
        include_llm=False,
        stt_client=(
            LocalFallbackSTTClient(signal_source=signal_source)
            if signal_source is not None
            else None
        ),
        tts_client=(
            LocalFallbackTTSClient(signal_source=signal_source)
            if signal_source is not None
            else None
        ),
        art_client=(
            LocalFallbackArtClient(signal_source=signal_source)
            if signal_source is not None
            else None
        ),
    )
    register_sidecar_llm_client(registry, SidecarLLMClient())
    register_sidecar_stt_client(registry, SidecarSTTClient())
    if os.environ.get("AIRUNNER_ART_SIDECAR_PROCESS") != "1":
        register_sidecar_art_client(registry, SidecarArtClient())
    if os.environ.get("AIRUNNER_TTS_SIDECAR_PROCESS") != "1":
        register_sidecar_tts_client(registry, SidecarTTSClient())
    _register_muse_art_client(registry)
    return registry