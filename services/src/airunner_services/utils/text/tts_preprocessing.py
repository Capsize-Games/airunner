"""Service-owned helpers for preparing text for TTS synthesis."""

from __future__ import annotations

import re


def prepare_text_for_tts(text: str) -> str:
    """Normalize text into a form that synthesizes cleanly."""
    text = replace_unspeakable_characters(text)
    text = strip_emoji_characters(text)
    text = replace_numbers_with_words(text)
    text = replace_misc_with_words(text)
    return text


def replace_unspeakable_characters(text: str) -> str:
    """Replace punctuation and whitespace that degrade TTS output."""
    text = text.replace("...", " ")
    text = text.replace("…", " ")
    text = text.replace("“", "")
    text = text.replace("”", "")
    text = text.replace("–", "")
    text = text.replace("—", "")
    text = text.replace('"', "")
    text = text.replace("-", "")
    text = text.replace("\r\n", " ")
    text = text.replace("\n", " ")
    text = text.replace("\t", " ")
    text = re.sub(r"(?<=\W)'|'(?=\W)", "", text)
    text = re.sub(r"'|'", "", text)
    return text


_EMOJI_CODEPOINT_RANGES: tuple[tuple[int, int], ...] = (
    (0x1F000, 0x1F0FF),  # mahjong tiles, dominoes, playing cards
    (0x1F100, 0x1F1FF),  # enclosed alphanumerics, flags
    (0x1F200, 0x1F2FF),  # enclosed ideographs
    (0x1F300, 0x1F5FF),  # misc symbols and pictographs, transport, map
    (0x1F600, 0x1F64F),  # emoticons
    (0x1F680, 0x1F6FF),  # transport and map symbols
    (0x1F700, 0x1F77F),  # alchemical symbols
    (0x1F780, 0x1F7FF),  # geometric shapes extended
    (0x1F800, 0x1F8FF),  # supplemental arrows-C
    (0x1F900, 0x1F9FF),  # supplemental symbols and pictographs
    (0x1FA00, 0x1FA6F),  # chess symbols
    (0x1FA70, 0x1FAFF),  # symbols and pictographs extended-A
    (0x02600, 0x026FF),  # misc symbols (sun, warning, hearts)
    (0x02700, 0x027BF),  # dingbats
    (0x02B00, 0x02BFF),  # arrows and geometric shapes (stars)
)
_EMOJI_SINGLE_CODEPOINTS = frozenset({0x200D, 0x20E3, 0xFE0F})


def _is_emoji_codepoint(codepoint: int) -> bool:
    """Return True when ``codepoint`` is an emoji or emoji-plumbing scalar."""
    if codepoint in _EMOJI_SINGLE_CODEPOINTS:
        return True
    return any(lo <= codepoint <= hi for lo, hi in _EMOJI_CODEPOINT_RANGES)


def strip_emoji_characters(text: str) -> str:
    """Remove emoji code points before sending text to TTS.

    Every range is emoji or emoji plumbing. The previous revision ended
    with one catch-all range from ``U+24C2`` to ``U+1F251``, which also
    covers Hiragana, Katakana, CJK ideographs, and Hangul, so Japanese,
    Chinese, and Korean utterances were deleted before the synthesizer
    saw them (issue #2502). Keep the ranges explicit and stop well below
    ``U+2E80`` (CJK radicals) so script text survives.
    """
    return "".join(ch for ch in text if not _is_emoji_codepoint(ord(ch)))


def replace_numbers_with_words(text: str) -> str:
    """Convert numeric text into a more speakable word form."""
    import inflect  # imported lazily: inflect costs ~1.2s at import time

    engine = inflect.engine()

    def format_time_with_meridiem(match: re.Match[str]) -> str:
        """Expand one time with meridiem into spoken words."""
        minutes = engine.number_to_words(match.group(2))
        minutes = minutes.replace("zero", "")
        minutes = minutes.replace("-", " ")
        meridiem = match.group(3)
        return (
            f"{engine.number_to_words(match.group(1))} {minutes} "
            f"{meridiem[0].upper()} {meridiem[1].upper()}"
        )

    def format_time(match: re.Match[str]) -> str:
        """Expand one time without meridiem into spoken words."""
        minutes = engine.number_to_words(match.group(2))
        minutes = minutes.replace("-", " ")
        return f"{engine.number_to_words(match.group(1))} {minutes}"

    text = re.sub(
        r"(\d+):(\d+)([APap][Mm])",
        format_time_with_meridiem,
        text,
    )
    text = re.sub(
        r"(\d+):(\d+)",
        format_time,
        text,
    )
    words = re.findall(r"\d+|\D+", text)
    for index, word in enumerate(words):
        if word.isdigit():
            words[index] = engine.number_to_words(word).replace("-", " ")
    result = " ".join(words).replace("  ", " ")
    return re.sub(r"\b([AP])M\b", r"\1 M", result)


def replace_misc_with_words(text: str) -> str:
    """Expand common symbols into words that TTS can pronounce."""
    text = text.replace("°F", "degrees Fahrenheit")
    text = text.replace("°C", "degrees Celsius")
    text = text.replace("°", "degrees")
    return text


_ROMAN_NUMERAL_VALUES = {
    "I": 1,
    "V": 5,
    "X": 10,
    "L": 50,
    "C": 100,
    "D": 500,
    "M": 1000,
}

# The canonical spelling of every value from 1 to 3999. Symbol groups may
# only appear in descending order, with the standard subtractive pairs, and
# no symbol repeats more than three times -- so malformed runs such as
# ``IIII`` or ``VX``, and ordinary words such as ``CIVIC`` or ``DID``, do
# not match.
_CANONICAL_ROMAN_NUMERAL = re.compile(
    r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})"
)

# Canonical spellings that collide with ordinary English words are never
# numerals in practice (issue #2505). ``MIX`` is the canonical spelling
# of 1009, but in running text it is the verb far more often. Keep this
# list small and deliberate: extend it only with words observed to
# convert in real utterances, never preemptively.
_ROMAN_NUMERAL_WORD_DENYLIST = frozenset({"MIX"})


def roman_to_int(text: str) -> str:
    """Convert canonical Roman numeral tokens to integers.

    Only runs of two or more Roman-numeral letters that spell a value
    between 1 and 3999 canonically are converted. A single letter is far
    more often an ordinary word (``I am happy``), and non-canonical runs
    are usually words too (``CIVIC``, ``DID``), so both are left alone.
    Canonical spellings that collide with ordinary English words are
    preserved via ``_ROMAN_NUMERAL_WORD_DENYLIST``.
    """

    def convert_roman_to_int(roman: str) -> str:
        """Return one Roman numeral token as a decimal string."""
        total = 0
        previous_value = 0
        for char in reversed(roman):
            value = _ROMAN_NUMERAL_VALUES[char]
            if value < previous_value:
                total -= value
            else:
                total += value
            previous_value = value
        return str(total)

    def replace(match: re.Match[str]) -> str:
        token = match.group(0)
        if (
            len(token) < 2
            or token in _ROMAN_NUMERAL_WORD_DENYLIST
            or _CANONICAL_ROMAN_NUMERAL.fullmatch(token) is None
        ):
            return token
        return convert_roman_to_int(token)

    return re.sub(r"\b[IVXLCDM]+\b", replace, text)


__all__ = [
    "prepare_text_for_tts",
    "replace_misc_with_words",
    "replace_numbers_with_words",
    "replace_unspeakable_characters",
    "roman_to_int",
    "strip_emoji_characters",
]
