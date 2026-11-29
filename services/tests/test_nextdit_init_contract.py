"""Contract tests for ``NextDiT.__init__`` (issue #2484 slice).

The initializer was shrunk by extracting a ``_init_transformer_blocks``
helper; these tests pin the public contract: every assigned attribute,
the exact signature/defaults, block construction order, and that the
built blocks actually run.
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest
import torch

from airunner_services.art.managers.zimage.native.embedders import EmbedND
from airunner_services.art.managers.zimage.native.embedders import (
    TimestepEmbedder,
)
from airunner_services.art.managers.zimage.native.nextdit_model import NextDiT
from airunner_services.art.managers.zimage.native.transformer_block import (
    FinalLayer,
    JointTransformerBlock,
)

# Plain attributes __init__ must assign (plus nn.Module's ``training``).
_EXPECTED_PLAIN_ATTRS = {
    "dtype",
    "in_channels",
    "out_channels",
    "patch_size",
    "time_scale",
    "pad_tokens_multiple",
    "dim",
    "n_heads",
    "n_kv_heads",
    "z_image_modulation",
    "n_refiner_layers",
    "n_layers",
    "axes_dims",
    "axes_lens",
    "training",
}

# Submodules __init__ must register (on ``_modules`` via nn.Module).
_EXPECTED_MODULES = {
    "x_embedder",
    "t_embedder",
    "cap_embedder",
    "noise_refiner",
    "context_refiner",
    "layers",
    "norm_final",
    "final_layer",
    "rope_embedder",
}

# Parameters __init__ must register when padding is enabled.
_EXPECTED_PARAMETERS = {"x_pad_token", "cap_pad_token"}

# Exact public signature (parameter name, default) in order.
_EXPECTED_SIGNATURE = [
    ("patch_size", 2),
    ("in_channels", 16),
    ("dim", 3840),
    ("n_layers", 32),
    ("n_refiner_layers", 2),
    ("n_heads", 30),
    ("n_kv_heads", None),
    ("multiple_of", 256),
    ("ffn_dim_multiplier", 4.0),
    ("norm_eps", 1e-5),
    ("qk_norm", False),
    ("cap_feat_dim", 2560),
    ("axes_dims", None),
    ("axes_lens", None),
    ("rope_theta", 10000),
    ("z_image_modulation", True),
    ("time_scale", 1.0),
    ("pad_tokens_multiple", None),
    ("image_model", None),
    ("device", None),
    ("dtype", None),
]


def _tiny(**overrides: Any) -> NextDiT:
    """Build a CPU NextDiT small enough for unit tests."""
    config: dict[str, Any] = dict(
        patch_size=2,
        in_channels=4,
        dim=32,
        n_layers=2,
        n_refiner_layers=1,
        n_heads=2,
        n_kv_heads=2,
        multiple_of=16,
        ffn_dim_multiplier=2.0,
        norm_eps=1e-5,
        qk_norm=False,
        cap_feat_dim=16,
        axes_dims=[4, 6, 6],
        axes_lens=[8, 8, 8],
        rope_theta=10000,
        z_image_modulation=False,
        time_scale=1000.0,
        pad_tokens_multiple=4,
        device="cpu",
        dtype=torch.float32,
    )
    config.update(overrides)
    return NextDiT(**config)


def _forward(model: NextDiT) -> torch.Tensor:
    """Run one full forward pass on tiny tensors."""
    model.eval()
    with torch.no_grad():
        return model(
            torch.randn(1, 4, 8, 8),
            torch.full((1,), 0.5),
            torch.randn(1, 3, 16),
            num_tokens=3,
        )


def test_init_assigns_exact_attribute_set() -> None:
    """Happy path: every assigned attribute exists, and no extras."""
    model = _tiny()

    plain = {name for name in vars(model) if not name.startswith("_")}
    assert plain == _EXPECTED_PLAIN_ATTRS
    assert set(model._modules) == _EXPECTED_MODULES
    assert set(model._parameters) == _EXPECTED_PARAMETERS

    assert model.dim == 32
    assert model.n_heads == 2
    assert model.n_kv_heads == 2
    assert model.n_layers == 2
    assert model.n_refiner_layers == 1
    assert model.in_channels == 4
    assert model.out_channels == 4
    assert model.patch_size == 2
    assert model.time_scale == 1000.0
    assert model.pad_tokens_multiple == 4
    assert model.z_image_modulation is False
    assert model.dtype == torch.float32
    assert model.axes_dims == [4, 6, 6]
    assert model.axes_lens == [8, 8, 8]

    assert isinstance(model.x_embedder, torch.nn.Linear)
    assert model.x_embedder.in_features == 2 * 2 * 4
    assert model.x_embedder.out_features == 32
    assert isinstance(model.t_embedder, TimestepEmbedder)
    assert isinstance(model.rope_embedder, EmbedND)
    assert isinstance(model.final_layer, FinalLayer)

    assert model.x_pad_token.shape == (1, 32)
    assert model.cap_pad_token.shape == (1, 32)

    assert len(model.layers) == 2
    assert len(model.noise_refiner) == 1
    assert len(model.context_refiner) == 1
    for block in (*model.layers, *model.noise_refiner, *model.context_refiner):
        assert isinstance(block, JointTransformerBlock)


def test_init_signature_and_defaults_unchanged() -> None:
    """The public signature/defaults must stay exactly as before."""
    params = [
        (name, param.default)
        for name, param in inspect.signature(NextDiT).parameters.items()
        if name != "self"
    ]
    assert params == _EXPECTED_SIGNATURE


def test_blocks_run_full_forward() -> None:
    """All built blocks run: output shape matches the latent shape."""
    model = _tiny()
    out = _forward(model)
    assert tuple(out.shape) == (1, 4, 8, 8)


def test_blocks_run_without_padding_tokens() -> None:
    """Sad path: pad_tokens_multiple=None builds no pad token params."""
    model = _tiny(pad_tokens_multiple=None)

    assert not hasattr(model, "x_pad_token")
    assert not hasattr(model, "cap_pad_token")

    out = _forward(model)
    assert tuple(out.shape) == (1, 4, 8, 8)


def test_kv_heads_defaults_to_n_heads() -> None:
    """n_kv_heads=None must fall back to n_heads (existing behavior)."""
    model = _tiny(n_kv_heads=None)
    assert model.n_kv_heads == model.n_heads == 2


def test_default_axes_when_omitted() -> None:
    """Omitted axes_dims/axes_lens keep their historical defaults."""
    config: dict[str, Any] = dict(
        patch_size=2,
        in_channels=4,
        dim=128,
        n_layers=1,
        n_refiner_layers=1,
        n_heads=1,
        n_kv_heads=1,
        multiple_of=16,
        ffn_dim_multiplier=2.0,
        norm_eps=1e-5,
        qk_norm=False,
        cap_feat_dim=16,
        rope_theta=10000,
        z_image_modulation=False,
        time_scale=1000.0,
        pad_tokens_multiple=None,
        device="cpu",
        dtype=torch.float32,
    )
    model = NextDiT(**config)

    assert model.axes_dims == [16, 56, 56]
    assert model.axes_lens == [1, 512, 512]


def test_head_dim_mismatch_raises() -> None:
    """Bad config: sum(axes_dims) must equal dim // n_heads."""
    with pytest.raises(AssertionError, match="head_dim"):
        _tiny(axes_dims=[4, 4, 4])


def test_block_registration_order_preserved() -> None:
    """Refs/main/final must register in the pre-refactor order."""
    model = _tiny()
    keys = list(model.state_dict())
    order = [
        "x_embedder",
        "t_embedder",
        "cap_embedder",
        "noise_refiner",
        "context_refiner",
        "layers",
        "norm_final",
        "final_layer",
    ]
    positions = [
        next(i for i, key in enumerate(keys) if key.startswith(root + "."))
        for root in order
    ]
    assert positions == sorted(positions)
