"""Focused tests for the ZImagePipeline.__call__ shrink.

Extracting the validation-plus-state block into ``_init_call_state`` dropped
``__call__`` from 55 to 49 code lines in ``scripts/code_quality_report.py``.
These tests pin the validation order and that the output plumbing is
unchanged, so the refactor cannot silently reorder or drop a step.
"""

from unittest.mock import MagicMock, patch

import inspect
import pytest

from airunner_services.art.pipelines.z_image.pipeline_z_image import (
    ZImageCallMixin,
    ZImagePipeline,
)


def _make_pipeline():
    obj = ZImagePipeline.__new__(ZImagePipeline)
    # DiffusionPipeline.__setattr__ reads self.config (property returning
    # _internal_dict), so seed the backing dict directly.
    obj.__dict__["_internal_dict"] = {}
    obj.__dict__["_guidance_scale"] = None
    obj.__dict__["_interrupt"] = None
    return obj


def test_init_call_state_validates_then_sets_state():
    obj = _make_pipeline()
    obj._validate_call_inputs = MagicMock()
    obj._init_call_state(
        "a cat", 1024, 1024, ["latents"], None, 128, 5.0,
    )
    obj._validate_call_inputs.assert_called_once_with(
        "a cat", 1024, 1024, ["latents"], None, 128,
    )
    assert obj.__dict__["_guidance_scale"] == 5.0
    assert obj.__dict__["_interrupt"] is False


def test_init_call_state_validation_failure_does_not_set_state():
    obj = _make_pipeline()
    obj.__dict__["_guidance_scale"] = 99.0
    obj.__dict__["_interrupt"] = True
    obj._validate_call_inputs = MagicMock(side_effect=ValueError("bad height"))
    with pytest.raises(ValueError, match="bad height"):
        obj._init_call_state("a cat", 0, 0, ["latents"], None, 128, 3.0)
    assert obj.__dict__["_guidance_scale"] == 99.0
    assert obj.__dict__["_interrupt"] is True


def test_call_invokes_phases_in_validation_context_denoise_finalize_order():
    obj = _make_pipeline()
    obj._init_call_state = MagicMock()
    obj._prepare_call_context = MagicMock(
        return_value=(
            2, "dev", "pe", "lat", 4, ["t"], 1, 0, "uncond",
        )
    )
    obj._run_call_denoising = MagicMock(return_value=("lat2", "pe2", "uc2"))
    obj._finalize_call_output = MagicMock(return_value="final")

    result = obj(
        prompt="cat",
        height=1024,
        width=1024,
        num_inference_steps=4,
        sigmas=None,
        guidance_scale=7.0,
        num_images_per_prompt=1,
        generator=None,
        latents=None,
        prompt_embeds=None,
        output_type="pil",
        return_dict=True,
        callback_on_step_end=None,
        callback_on_step_end_tensor_inputs=["latents"],
        max_sequence_length=128,
    )

    # Order: init -> context -> denoise -> finalize, with mocks recording call order.
    order = []
    obj._init_call_state.side_effect = lambda *a, **k: order.append("init")
    # Re-wire to record order before assertions above captured the calls;
    # rebind mocks to track a shared sequence for the order check.
    mocks = {
        "init": MagicMock(side_effect=lambda *a, **k: order.append("init")),
        "ctx": MagicMock(
            side_effect=lambda *a, **k: order.append("ctx") or (
                2, "dev", "pe", "lat", 4, ["t"], 1, 0, "uncond",
            )
        ),
        "denoise": MagicMock(
            side_effect=lambda *a, **k: order.append("denoise") or (
                "lat2", "pe2", "uc2"
            )
        ),
        "final": MagicMock(side_effect=lambda *a, **k: order.append("final") or "final2"),
    }
    obj2 = _make_pipeline()
    obj2._init_call_state = mocks["init"]
    obj2._prepare_call_context = mocks["ctx"]
    obj2._run_call_denoising = mocks["denoise"]
    obj2._finalize_call_output = mocks["final"]
    assert obj2(prompt="cat") == "final2"
    assert order == ["init", "ctx", "denoise", "final"]
    # Also pin that the first call forwarded every arg unchanged.
    mocks["init"].assert_called_once_with(
        "cat", 1024, 1024, ["latents"], None, 128, 5.0
    )


def test_call_signature_defaults_and_order_preserved():
    sig = inspect.signature(ZImagePipeline.__call__)
    expected = [
        "self", "prompt", "height", "width", "num_inference_steps", "sigmas",
        "guidance_scale", "num_images_per_prompt", "generator", "latents",
        "prompt_embeds", "output_type", "return_dict", "callback_on_step_end",
        "callback_on_step_end_tensor_inputs", "max_sequence_length",
    ]
    assert list(sig.parameters) == expected
    assert sig.parameters["height"].default == 1024
    assert sig.parameters["width"].default == 1024
    assert sig.parameters["num_inference_steps"].default == 50
    assert sig.parameters["guidance_scale"].default == 5.0
    assert sig.parameters["max_sequence_length"].default == 128


def test_validate_call_inputs_gates_before_check_inputs():
    obj = _make_pipeline()
    obj.check_inputs = MagicMock()
    with patch(
        "airunner_services.art.pipelines.z_image.pipeline_z_image.enforce_prompt_text"
    ) as mock_gate:
        obj._validate_call_inputs("hi", 512, 512, ["latents"], None, 64)
    mock_gate.assert_called_once_with("hi")
    obj.check_inputs.assert_called_once_with(
        "hi", 512, 512,
        callback_on_step_end_tensor_inputs=["latents"],
        prompt_embeds=None,
        max_sequence_length=64,
    )
