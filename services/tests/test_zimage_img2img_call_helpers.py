"""Focused tests for the img2img __call__ residual slice (issue #2484).

Proves the extracted image-conditioning helpers preserve order,
errors, and outputs. All collaborators are mocked; no models load.
"""

from unittest.mock import MagicMock, call, patch

import pytest
import torch
from PIL import Image

from airunner_services.art.pipelines.z_image import pipeline_z_image_img2img as mod


def _make_pipe():
    pipe = mod.ZImageImg2ImgPipeline.__new__(mod.ZImageImg2ImgPipeline)
    pipe.__dict__["vae_scale_factor"] = 8
    pipe.__dict__["_internal_dict"] = {}
    pipe.__dict__["_guidance_scale"] = 5.0
    pipe.__dict__["_interrupt"] = False
    pipe.__dict__["vae"] = MagicMock(dtype="dtype")
    pipe.__dict__["image_processor"] = MagicMock()
    return pipe


def test_validate_image_input_pil_fill_and_round():
    pipe = _make_pipe()
    img = Image.new("RGB", (33, 35))  # (width=33, height=35)
    h, w = pipe._validate_image_input(img, None, None)
    assert (h, w) == (32, 32)


def test_validate_image_input_tensor_fill_and_round():
    pipe = _make_pipe()
    t = torch.zeros(1, 3, 35, 33)
    h, w = pipe._validate_image_input(t, None, None)
    assert (h, w) == (32, 32)


def test_validate_image_input_keeps_explicit_dims_rounded():
    pipe = _make_pipe()
    h, w = pipe._validate_image_input(object(), 64, 48)
    assert (h, w) == (64, 48)
    h, w = pipe._validate_image_input(object(), 35, 33)
    assert (h, w) == (32, 32)


def test_validate_call_gates_then_checks_and_returns_dims():
    pipe = _make_pipe()
    pipe.check_inputs = MagicMock()
    with patch.object(mod, "enforce_prompt_text") as mock_gate:
        h, w = pipe._validate_img2img_call(
            "hi", Image.new("RGB", (32, 32)), 0.8, None, None, ["latents"], None, 128
        )
    assert (h, w) == (32, 32)
    mock_gate.assert_called_once_with("hi")
    pipe.check_inputs.assert_called_once()
    # kwargs preserved
    _, kwargs = pipe.check_inputs.call_args
    assert kwargs["callback_on_step_end_tensor_inputs"] == ["latents"]


def test_validate_call_preserves_strength_error():
    pipe = _make_pipe()
    with patch.object(mod, "enforce_prompt_text"):
        with pytest.raises(ValueError, match="The value of strength should be in"):
            pipe._validate_img2img_call(
                "hi", Image.new("RGB", (32, 32)), 1.5, 32, 32, ["latents"], None, 128
            )


def test_compute_image_embeds_order_and_args():
    pipe = _make_pipe()
    mgr = MagicMock()
    mgr._call_parameters.return_value = (2, "cpu")
    mgr.prepare_image.return_value = "init"
    mgr.encode_prompt.return_value = "emb"
    mgr.attach_mock(pipe, "__self__")
    # attach mocks by replacing methods on the instance
    pipe._call_parameters = MagicMock(return_value=(2, "cpu"))
    pipe.prepare_image = MagicMock(return_value="init")
    pipe.encode_prompt = MagicMock(return_value="emb")
    out = pipe._compute_image_embeds("hi", "img", 32, 48, 1, None, 128, None)
    assert out == (2, "cpu", "init", "emb")
    pipe._call_parameters.assert_called_once_with("hi", None)
    pipe.prepare_image.assert_called_once_with("img", 48, 32, "cpu", "dtype")
    pipe.encode_prompt.assert_called_once()
    assert pipe.encode_prompt.call_args.kwargs["prompt"] == "hi"


def test_setup_init_latents_threads_warmup_and_cfg():
    pipe = _make_pipe()
    pipe._prepare_img2img_timesteps = MagicMock(return_value=("ts", 3, "lt", 7))
    pipe._prepare_img2img_latents = MagicMock(return_value=("lat", 4))
    pipe._prepare_call_cfg = MagicMock(return_value="uncond")
    out = pipe._setup_init_latents(32, 48, 50, None, 0.8, "cpu", "init", 2, 1, None, None, 128)
    assert out == ("ts", 3, "lt", "lat", 4, "uncond", 7)
    pipe._prepare_img2img_timesteps.assert_called_once_with(32, 48, 50, None, 0.8, "cpu")
    # latentimestep passed through
    assert pipe._prepare_img2img_latents.call_args.args[1] == "lt"


def test_prepare_context_delegates_to_helpers_and_keeps_warmup():
    pipe = _make_pipe()
    pipe._compute_image_embeds = MagicMock(return_value=(2, "cpu", "init", "emb"))
    pipe._setup_init_latents = MagicMock(return_value=("ts", 3, "lt", "lat", 4, "uncond", 5))
    ctx = pipe._prepare_img2img_context("hi", "img", 0.8, 32, 48, 50, None, 1, None, 128)
    assert ctx == (2, "cpu", "init", "emb", "ts", 3, "lt", "lat", 4, "uncond", 5)
    pipe._compute_image_embeds.assert_called_once()
    pipe._setup_init_latents.assert_called_once()


def test_finish_latent_branches():
    pipe = _make_pipe()
    pipe._run_call_denoising = MagicMock(return_value=("lat2", "emb2", "un2"))
    ctx = (1, "cpu", "init", "emb", "ts", 3, "lt", "lat", 1, "uncond", 0)
    out = pipe._finish_img2img_call(ctx, 5.0, None, ["latents"], "latent", False)
    assert out == ("lat2",)
    out2 = pipe._finish_img2img_call(ctx, 5.0, None, ["latents"], "latent", True)
    assert out2.images == "lat2"
    # denoise received warmup 0
    assert pipe._run_call_denoising.call_args.args[8] == 0


def test_finish_decode_branch_offloads():
    pipe = _make_pipe()
    pipe._run_call_denoising = MagicMock(return_value=("lat2", "emb2", "un2"))
    pipe._decode_img2img_latents = MagicMock(return_value="img")
    pipe.maybe_free_model_hooks = MagicMock()
    ctx = (1, "cpu", "init", "emb", "ts", 3, "lt", "lat", 1, "uncond", 2)
    out = pipe._finish_img2img_call(ctx, 5.0, None, ["latents"], "pil", False)
    assert out == ("img",)
    pipe.maybe_free_model_hooks.assert_called_once()
    out2 = pipe._finish_img2img_call(ctx, 5.0, None, ["latents"], "pil", True)
    assert out2.images == "img"


def _mocked_leaf_pipe():
    pipe = _make_pipe()
    pipe.check_inputs = MagicMock()
    pipe._call_parameters = MagicMock(return_value=(1, "cpu"))
    pipe.prepare_image = MagicMock(return_value="init")
    pipe.encode_prompt = MagicMock(return_value="emb")
    pipe._prepare_img2img_timesteps = MagicMock(return_value=("ts", 3, "lt", 7))
    pipe._prepare_img2img_latents = MagicMock(return_value=("lat", 1))
    pipe._prepare_call_cfg = MagicMock(return_value="uncond")
    pipe._run_call_denoising = MagicMock(return_value=("lat2", "emb2", "un2"))
    pipe._decode_img2img_latents = MagicMock(return_value="img")
    pipe.maybe_free_model_hooks = MagicMock()
    return pipe


def test_call_end_to_end_threads_warmup_order_and_output():
    pipe = _mocked_leaf_pipe()
    with patch.object(mod, "enforce_prompt_text") as gate:
        img = Image.new("RGB", (32, 32))
        out = pipe(prompt="hi", image=img, output_type="pil", return_dict=False)
    assert out == ("img",)
    gate.assert_called_once_with("hi")
    # warmup 7 threaded through context to denoise (regression for NameError)
    assert pipe._run_call_denoising.call_args.args[8] == 7
    pipe.check_inputs.assert_called_once()
    pipe.maybe_free_model_hooks.assert_called_once()


def test_call_latent_tuple_and_dict():
    pipe = _mocked_leaf_pipe()
    with patch.object(mod, "enforce_prompt_text"):
        img = Image.new("RGB", (32, 32))
        out = pipe(prompt="hi", image=img, output_type="latent", return_dict=False)
    assert out == ("lat2",)
    pipe2 = _mocked_leaf_pipe()
    with patch.object(mod, "enforce_prompt_text"):
        out2 = pipe2(prompt="hi", image=Image.new("RGB", (32, 32)), output_type="latent", return_dict=True)
    assert out2.images == "lat2"
    # latent path does not decode/offload
    pipe2._decode_img2img_latents.assert_not_called()


def test_call_signature_defaults_unchanged():
    import inspect

    sig = inspect.signature(mod.ZImageImg2ImgPipeline.__call__)
    p = sig.parameters
    assert p["strength"].default == 0.8
    assert p["num_inference_steps"].default == 50
    assert p["guidance_scale"].default == 5.0
    assert p["output_type"].default == "pil"
    assert p["return_dict"].default is True
    assert p["max_sequence_length"].default == 128
    assert list(p.keys()) == [
        "self",
        "prompt",
        "image",
        "strength",
        "height",
        "width",
        "num_inference_steps",
        "sigmas",
        "guidance_scale",
        "num_images_per_prompt",
        "generator",
        "latents",
        "prompt_embeds",
        "output_type",
        "return_dict",
        "callback_on_step_end",
        "callback_on_step_end_tensor_inputs",
        "max_sequence_length",
    ]
