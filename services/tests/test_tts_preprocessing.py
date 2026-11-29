"""Unit tests for the service TTS text preprocessing helpers.

``strip_emoji_characters`` runs on the live TTS path through
``prepare_text_for_tts``. These tests pin that it removes emoji while
leaving CJK, Hangul, and Cyrillic text intact (issue #2502).
"""

from __future__ import annotations

import pytest

from airunner_services.utils.text.tts_preprocessing import (
    strip_emoji_characters,
)


@pytest.mark.parametrize(
    "text",
    [
        "こんにちは世界",
        "你好世界",
        "안녕하세요",
        "Привет, мир",
        "Hello world",
    ],
)
def test_strip_emoji_keeps_non_latin_text(text: str) -> None:
    """Text without emoji comes back unchanged."""
    assert strip_emoji_characters(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Hello 😀 world", "Hello  world"),
        ("rocket 🚀", "rocket "),
        ("sun ☀️ and star ⭐", "sun  and star "),
        ("check ✅ mark ✂", "check  mark "),
        ("blood type 🅰", "blood type "),
        ("play ▶️ back ◀ stop ◼", "play  back  stop "),
        ("up ⤴ down ⤵", "up  down "),
        ("🤖🦄", ""),
    ],
)
def test_strip_emoji_removes_emoji(text: str, expected: str) -> None:
    """Emoji and emoji-style symbols are removed."""
    assert strip_emoji_characters(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("こんにちは😀世界", "こんにちは世界"),
        ("你好 🚀 世界", "你好  世界"),
        ("안녕하세요 👋", "안녕하세요 "),
        ("Привет 🙂 мир", "Привет  мир"),
    ],
)
def test_strip_emoji_mixed_text_and_emoji(text: str, expected: str) -> None:
    """Only the emoji are removed from mixed input."""
    assert strip_emoji_characters(text) == expected
