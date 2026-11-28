"""Pin the GuiDaemonArtMixin split (issue #2483).

The art/TTS synthesis mixin moved from ``gui_daemon_client`` to
``gui_daemon_art_mixin``. These tests lock the contract the split must
preserve: class identity, the import surface, MRO wiring, and the moved
methods' observable behavior.
"""

from __future__ import annotations

from unittest.mock import Mock

import pytest

import airunner_services.daemon_client.gui_daemon_client as client_module
from airunner_services.daemon_client.gui_daemon_art_mixin import (
    GuiDaemonArtMixin as MixinFromNewModule,
)
from airunner_services.daemon_client.gui_daemon_client import (
    GuiDaemonArtMixin,
    GuiDaemonClient,
)


def test_mixin_identity_and_reexport() -> None:
    """One class object, reachable from both the old and new module."""
    assert GuiDaemonArtMixin is MixinFromNewModule
    assert client_module.GuiDaemonArtMixin is MixinFromNewModule


def test_client_mro_still_includes_mixin() -> None:
    """GuiDaemonClient composition is unchanged by the move."""
    assert GuiDaemonArtMixin in GuiDaemonClient.__mro__
    assert GuiDaemonClient.__mro__.index(GuiDaemonArtMixin) == 2


@pytest.fixture
def art_client() -> GuiDaemonClient:
    """Bare client instance with a stubbed transport for art calls."""
    client = GuiDaemonClient.__new__(GuiDaemonClient)
    response = Mock()
    response.json.return_value = {"job_id": "job-1"}
    response.content = b"png-bytes"
    client.forwarded = Mock(return_value=response)
    client._request = client.forwarded
    client.logger = Mock()
    return client


def test_moved_methods_forward_routes(art_client) -> None:
    """Moved art methods still issue the same daemon requests."""
    art_client.start_art_generation(prompt="a cat")
    args, kwargs = art_client.forwarded.call_args
    assert args[0] == "POST"
    assert args[1] == "/api/v1/art/generate"
    assert kwargs["json_payload"]["prompt"] == "a cat"

    art_client.forwarded.reset_mock()
    assert art_client.remove_background(b"raw") == b"png-bytes"
    args, _ = art_client.forwarded.call_args
    assert args[1] == "/api/v1/art/remove-background"

    art_client.forwarded.reset_mock()
    art_client.synthesize_tts("hello")
    args, _ = art_client.forwarded.call_args
    assert args[1] == "/api/v1/tts/synthesize"


def test_payload_builder_shape() -> None:
    """The static payload builder keeps its exact key set."""
    payload = GuiDaemonArtMixin._art_generation_payload(
        "p", "n", 512, 256, 10, 5.0, 7, 2, "m", "v", "s", "pi", 0.5, "b64", True
    )
    assert payload == {
        "prompt": "p",
        "negative_prompt": "n",
        "width": 512,
        "height": 256,
        "steps": 10,
        "cfg_scale": 5.0,
        "seed": 7,
        "num_images": 2,
        "model": "m",
        "version": "v",
        "scheduler": "s",
        "pipeline": "pi",
        "strength": 0.5,
        "image_b64": "b64",
        "skip_auto_export": True,
    }
