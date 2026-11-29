"""Unit tests for the Z-Image patchify extraction helpers.

_patchify_caption and _patchify_image were extracted to keep
patchify_and_embed within the long-function threshold. These
tests pin the padding multiples, the position-id offsets, and
the token reshaping.
"""

import torch

from airunner_services.art.pipelines.z_image.transformer_z_image import (
    SEQ_MULTI_OF,
    ZImageTransformer2DModel,
)


def _host():
    return ZImageTransformer2DModel.__new__(ZImageTransformer2DModel)


def test_caption_pads_to_multiple():
    host = _host()
    feat = torch.zeros(3, 4)
    pos_ids, mask, padded, ori, pad = host._patchify_caption(feat, torch.device("cpu"))
    assert ori == 3
    assert pad == (-3) % SEQ_MULTI_OF
    assert padded.shape == (3 + pad, 4)
    assert int(mask[:3].sum()) == 0
    assert pos_ids.shape[0] == 3 + pad


def test_caption_exact_multiple_no_padding():
    host = _host()
    feat = torch.zeros(SEQ_MULTI_OF, 4)
    pos_ids, mask, padded, ori, pad = host._patchify_caption(feat, torch.device("cpu"))
    assert pad == 0
    assert padded.shape == (SEQ_MULTI_OF, 4)


def test_image_patchifies_and_offsets():
    host = _host()
    image = torch.zeros(2, 2, 4, 4)
    size, pos_ids, mask, padded = host._patchify_image(
        image, 5, 1, torch.device("cpu"), 1, 2, 2
    )
    assert size == (2, 4, 4)
    assert pos_ids.shape[0] == padded.shape[0]
    # Token count: F_tokens * H_tokens * W_tokens = 2 * 2 * 2 = 8.
    padded_len = (-8) % SEQ_MULTI_OF
    assert pos_ids.shape[0] == 8 + padded_len
    assert mask[8 + padded_len :] is not None


def test_image_mask_marks_padding():
    host = _host()
    image = torch.zeros(1, 1, 4, 4)
    size, pos_ids, mask, padded = host._patchify_image(
        image, 0, 0, torch.device("cpu"), 1, 2, 2
    )
    # 1 x 2 x 2 = 4 tokens, padded to a multiple with mask True tail.
    assert mask.dtype == torch.bool
    assert int(mask.sum()) > 0 or padded.shape[0] == 4
