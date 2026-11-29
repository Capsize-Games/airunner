"""Unit tests for ``PromptWeightBridge``.

Issue #2503: the bridge rewrote ordinary prompt text that is not weight
syntax -- ``a photo at 3:30 pm`` became ``a photo at (3)30 pm`` and
``version 2.55 released`` became ``version 1.4 released``.
"""

from __future__ import annotations

import pytest

from airunner_services.art.managers.stablediffusion.prompt_weight_bridge import (
    PromptWeightBridge,
)


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        # Documented A1111 -> Compel conversions must keep working.
        ("(ABC)", "(ABC)1.1"),
        ("((ABC))", "(ABC)1.21"),
        ("[ABC]", "(ABC)0.9"),
        ("(word:1.2)", "(word)1.2"),
        ("[cat:dog:0.3]", '("cat", "dog").blend(0.3, 0.7)'),
        # Weights above 1.4 are still clamped to 1.4.
        ("(word:3.0)", "(word)1.4"),
    ],
)
def test_documented_weight_syntax_is_converted(prompt: str, expected: str) -> None:
    assert PromptWeightBridge.convert(prompt) == expected


@pytest.mark.parametrize(
    "prompt",
    [
        # Times and aspect ratios are not ``word:number`` weight syntax.
        "a photo at 3:30 pm",
        "an image, 16:9 aspect",
        "ratio 5:4 of a house",
        # Decimals in ordinary text are not weights.
        "version 2.55 released",
        "flat 2.5f",
        "the year 1998",
        "rendered at 1024x1024",
    ],
)
def test_ordinary_prompt_text_is_left_alone(prompt: str) -> None:
    assert PromptWeightBridge.convert(prompt) == prompt
