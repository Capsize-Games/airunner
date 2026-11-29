"""Unit tests for the TTS text-preparation helpers.

Issue #2505: ``roman_to_int`` rewrote every all-caps run of Roman-numeral
letters, so ordinary English words were converted too -- ``I am happy``
became ``1 am happy`` and ``MIX the CIVIC`` became ``1009 the 203``.
"""

from __future__ import annotations

import pytest

from airunner_services.utils.text.tts_preprocessing import roman_to_int


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Canonical numerals still convert.
        ("World War II ended", "World War 2 ended"),
        ("chapter IV", "chapter 4"),
        ("born in XIV", "born in 14"),
        ("the year MCMXCIV", "the year 1994"),
        ("page LVIII", "page 58"),
        ("section MMXXV", "section 2025"),
        # A single Roman letter is an ordinary word far more often than a
        # numeral, so it is never converted.
        ("I am happy", "I am happy"),
        ("a V shaped hull", "a V shaped hull"),
        # Words spelled with Roman-numeral letters that are not canonical
        # spellings are left untouched.
        ("CIVIC pride", "CIVIC pride"),
        ("DID you know", "DID you know"),
        ("IIII is not a numeral", "IIII is not a numeral"),
        ("VX is not a numeral", "VX is not a numeral"),
        # Lowercase text was already outside the pattern; pin it.
        ("lowercase iv stays", "lowercase iv stays"),
        ("mixed case Ii stays", "mixed case Ii stays"),
        # Text without numeral runs is returned unchanged.
        ("no numerals here", "no numerals here"),
    ],
)
def test_roman_to_int_only_converts_canonical_numerals(text: str, expected: str) -> None:
    assert roman_to_int(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("I", "I"),
        ("II", "2"),
        ("III", "3"),
        ("IV", "4"),
        ("IX", "9"),
        ("XL", "40"),
        ("XC", "90"),
        ("CD", "400"),
        ("CM", "900"),
        ("MMMCMXCIX", "3999"),
    ],
)
def test_roman_to_int_boundary_tokens(text: str, expected: str) -> None:
    assert roman_to_int(text) == expected
