"""Unit tests for the image export metadata builder.

_build_metadata_dict was extracted to keep _initialize_metadata
within the long-function threshold. These tests pin the per-flag
inclusion, the action dispatch, and the exclusion of unflagged
fields.
"""

from types import SimpleNamespace

from airunner_services.workers.image_export_worker import ImageExportWorker


def _make_worker():
    return ImageExportWorker.__new__(ImageExportWorker)


def _settings(**flags):
    settings = SimpleNamespace(
        export_metadata=True,
        image_export_metadata_prompt=False,
        image_export_metadata_negative_prompt=False,
        image_export_metadata_scale=False,
        image_export_metadata_seed=False,
        image_export_metadata_steps=False,
        image_export_metadata_ddim_eta=False,
        image_export_metadata_iterations=False,
        image_export_metadata_samples=False,
        image_export_metadata_model=False,
        image_export_metadata_version=False,
        image_export_metadata_scheduler=False,
        image_export_metadata_strength=False,
        image_export_metadata_timestamp=False,
    )
    for key, value in flags.items():
        setattr(settings, key, value)
    return settings


def _request():
    return SimpleNamespace(
        seed=42, steps=20, ddim_eta=0.5, n_samples=2
    )


def test_prompt_and_negative_flags():
    worker = _make_worker()
    settings = _settings(
        image_export_metadata_prompt=True,
        image_export_metadata_negative_prompt=True,
    )
    data = {
        "current_prompt": "p",
        "current_prompt_2": "p2",
        "current_negative_prompt": "n",
        "current_negative_prompt_2": "n2",
    }
    out = worker._build_metadata_dict(settings, data, _request())
    assert out["prompt"] == "p"
    assert out["prompt_2"] == "p2"
    assert out["negative_prompt"] == "n"
    assert out["negative_prompt_2"] == "n2"


def test_unflagged_fields_excluded():
    worker = _make_worker()
    out = worker._build_metadata_dict(
        _settings(), {"guidance_scale": 7}, _request()
    )
    assert "scale" not in out
    assert "seed" not in out


def test_request_fields_present_when_flagged():
    worker = _make_worker()
    settings = _settings(
        image_export_metadata_seed=True,
        image_export_metadata_steps=True,
        image_export_metadata_ddim_eta=True,
        image_export_metadata_samples=True,
    )
    out = worker._build_metadata_dict(settings, {}, _request())
    assert out["seed"] == 42
    assert out["steps"] == 20
    assert out["ddim_eta"] == 0.5
    assert out["n_samples"] == 2


def test_action_txt2img_preferred():
    worker = _make_worker()
    data = {"is_txt2img": True, "is_img2img": True}
    out = worker._build_metadata_dict(_settings(), data, _request())
    assert out["action"] == "txt2img"


def test_action_inpaint_and_outpaint():
    worker = _make_worker()
    out = worker._build_metadata_dict(
        _settings(), {"is_inpaint": True}, _request()
    )
    assert out["action"] == "inpaint"
    out = worker._build_metadata_dict(
        _settings(), {"is_outpaint": True, "mask_blur": 3}, _request()
    )
    assert out["action"] == "outpaint"
    assert out["mask_blur"] == 3


def test_no_action_keys_without_flags():
    worker = _make_worker()
    out = worker._build_metadata_dict(_settings(), {}, _request())
    assert "action" not in out
