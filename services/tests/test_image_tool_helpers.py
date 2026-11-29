"""Unit tests for the image generation param helpers.

_adjust_generation_params and _content_safety_rejection were
extracted to keep generate_image within the long-function
threshold. These tests pin the dimension normalization, the
second-prompt merging, and the safety gate mapping.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from airunner_services.llm.tools import image_tools


def _caps(**overrides):
    base = {
        "dimension_step": 64,
        "min_width": 256,
        "max_width": 2048,
        "min_height": 256,
        "max_height": 2048,
        "supports_second_prompt": True,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_dimensions_rounded_to_step_and_clamped():
    width, height, prompt, second = image_tools._adjust_generation_params(
        _caps(), "gen", "p", "", 100, 5000
    )
    assert width == 256
    assert height == 2048
    assert second == ""


def test_second_prompt_kept_when_supported():
    width, height, prompt, second = image_tools._adjust_generation_params(
        _caps(supports_second_prompt=True), "gen", "p", "bg", 512, 512
    )
    assert second == "bg"
    assert prompt == "p"


def test_second_prompt_merges_when_unsupported():
    width, height, prompt, second = image_tools._adjust_generation_params(
        _caps(supports_second_prompt=False), "gen", "p", "bg", 512, 512
    )
    assert second == ""
    assert prompt == "p. bg"


def test_safety_rejection_returns_none_when_allowed(monkeypatch):
    monkeypatch.setattr(
        image_tools,
        "evaluate_prompt_fields",
        lambda fields: SimpleNamespace(allowed=True, reason=None),
    )
    assert image_tools._content_safety_rejection("p", "") is None


def test_safety_rejection_returns_json_when_denied(monkeypatch):
    monkeypatch.setattr(
        image_tools,
        "evaluate_prompt_fields",
        lambda fields: SimpleNamespace(allowed=False, reason="x"),
    )
    out = image_tools._content_safety_rejection("bad", "")
    payload = json.loads(out)
    assert payload["status"] == "rejected"
    assert payload["message"] == image_tools.GENERIC_REJECTION_MESSAGE


def test_dispatch_builds_generating_payload():
    import json

    api = MagicMock()
    api.art.llm_image_generated = MagicMock()
    caps = SimpleNamespace(
        supports_negative_prompt=True, supports_second_prompt=False
    )
    from airunner_services.llm.tools.image_tools import (
        _dispatch_image_generation,
    )

    out = _dispatch_image_generation(
        api, "gen", "enh", "", caps, "orig", 512, 512
    )
    payload = json.loads(out)
    assert payload["status"] == "generating"
    assert payload["generator"] == "gen"
    assert payload["prompt"] == "enh"
    assert payload["second_prompt"] is None
    assert payload["original_prompt"] == "orig"
    api.art.llm_image_generated.assert_called_once_with(
        prompt="enh", second_prompt="", section="txt2img", width=512, height=512
    )


def test_dispatch_includes_second_prompt_when_supported():
    import json

    api = MagicMock()
    caps = SimpleNamespace(
        supports_negative_prompt=False, supports_second_prompt=True
    )
    from airunner_services.llm.tools.image_tools import (
        _dispatch_image_generation,
    )

    out = _dispatch_image_generation(
        api, "gen", "enh", "second", caps, "orig", 512, 512
    )
    payload = json.loads(out)
    assert payload["second_prompt"] == "second"
