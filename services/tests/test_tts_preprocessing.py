"""Tests for the TTS text preprocessing helpers.

Regression coverage for issue #2502: the emoji filter used a single range
from U+24C2 to U+1F251 that also covers Hiragana, Katakana, CJK
ideographs, and Hangul. Japanese, Chinese, and Korean utterances were
therefore stripped to an empty string before the synthesizer saw them.
"""

from __future__ import annotations

import pytest

from airunner_services.utils.text.tts_preprocessing import (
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
        "👨\u200d👩\u200d👧",  # zero width joiner sequence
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
