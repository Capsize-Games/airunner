"""Unit tests for the image export prompt/action metadata helpers.

_prompt_metadata and _action_metadata were extracted to keep
_build_metadata_dict within the long-function threshold. These
tests pin the flag pairing and the action priority.
"""

from types import SimpleNamespace

from airunner_services.workers.image_export_worker import ImageExportWorker


def _settings(**flags):
    settings = SimpleNamespace(
        image_export_metadata_prompt=False,
        image_export_metadata_negative_prompt=False,
    )
    for key, value in flags.items():
        setattr(settings, key, value)
    return settings


def test_prompt_metadata_both_flags():
    settings = _settings(
        image_export_metadata_prompt=True,
        image_export_metadata_negative_prompt=True,
    )
    data = {"current_prompt": "p", "current_negative_prompt": "n"}
    out = ImageExportWorker._prompt_metadata(settings, data)
    assert out == {
        "prompt": "p",
        "prompt_2": "",
        "negative_prompt": "n",
        "negative_prompt_2": "",
    }


def test_prompt_metadata_none_flagged():
    assert (
        ImageExportWorker._prompt_metadata(_settings(), {}) == {}
    )


def test_action_txt2img():
    assert ImageExportWorker._action_metadata({"is_txt2img": True}) == {
        "action": "txt2img"
    }


def test_action_img2img():
    assert ImageExportWorker._action_metadata({"is_img2img": True}) == {
        "action": "img2img"
    }


def test_action_inpaint_and_outpaint():
    assert ImageExportWorker._action_metadata({"is_inpaint": True}) == {
        "action": "inpaint"
    }
    assert ImageExportWorker._action_metadata(
        {"is_outpaint": True, "mask_blur": 9}
    ) == {"action": "outpaint", "mask_blur": 9}


def test_action_none_without_flags():
    assert ImageExportWorker._action_metadata({}) == {}
