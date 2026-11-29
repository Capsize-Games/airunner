"""Tests for the TTS text preprocessing helpers.

Regression coverage for issue #2502: the emoji filter used a single range
from U+24C2 to U+1F251 that also covers Hiragana, Katakana, CJK
ideographs, and Hangul. Japanese, Chinese, and Korean utterances were
therefore stripped to an empty string before the synthesizer saw them.

Issue #2505: ``roman_to_int`` rewrote every all-caps run of Roman-numeral
letters, so ordinary English words were converted too -- ``I am happy``
became ``1 am happy`` and ``MIX the CIVIC`` became ``1009 the 203``.
"""

from __future__ import annotations

import pytest

from airunner_services.utils.text.tts_preprocessing import (
    roman_to_int,
    strip_emoji_characters,
)


@pytest.mark.parametrize(
    ("text", "script"),
    [
        ("こんにちは世界", "Japanese hiragana and CJK ideographs"),
        ("カタカナとひらがな", "katakana and hiragana"),
        ("你好世界", "CJK ideographs"),
        ("안녕하세요", "Hangul syllables"),
        ("Привет, мир", "Cyrillic"),
        ("สวัสดีชาวโลก", "Thai"),
    ],
)
def test_strip_emoji_characters_keeps_speakable_script_text(
    text: str, script: str
) -> None:
    """Speakable script text survives emoji stripping unchanged."""
    assert strip_emoji_characters(text) == text, f"{script} was modified"


@pytest.mark.parametrize(
    "emoji",
    [
        "😀",  # emoticons
        "🎉",  # misc symbols and pictographs
        "🚀",  # transport and map symbols
        "❤",  # misc symbols
        "⭐",  # geometric shapes
        "🇯🇵",  # regional indicator pair
        "👍🏽",  # pictograph plus skin tone modifier
        "👨‍👩‍👧",  # zero width joiner sequence
    ],
)
def test_strip_emoji_characters_removes_emoji(emoji: str) -> None:
    """Emoji code points are still removed."""
    assert strip_emoji_characters(emoji) == ""


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Hello 😀 world", "Hello  world"),
        ("こんにちは😀世界", "こんにちは世界"),
        ("你好 🎉 世界", "你好  世界"),
        ("안녕하세요 🚀 세계", "안녕하세요  세계"),
    ],
)
def test_strip_emoji_characters_mixed_text(text: str, expected: str) -> None:
    """Emoji drop out of mixed text and the surrounding words stay."""
    assert strip_emoji_characters(text) == expected


def test_strip_emoji_characters_leaves_plain_text_untouched() -> None:
    """Plain ASCII text, punctuation, and units pass through unchanged."""
    text = "The temperature is 25 °C today."
    assert strip_emoji_characters(text) == text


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
        # Canonical spellings that collide with ordinary English words
        # are preserved via the word denylist (issue #2505).
        ("MIX the batter", "MIX the batter"),
        # Lowercase text was already outside the pattern; pin it.
        ("lowercase iv stays", "lowercase iv stays"),
        ("mixed case Ii stays", "mixed case Ii stays"),
        # Text without numeral runs is returned unchanged.
        ("no numerals here", "no numerals here"),
    ],
)
def test_roman_to_int_only_converts_canonical_numerals(
    text: str, expected: str
) -> None:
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
