"""Transcript normalisation.

Speech-to-text output and adversarial users both produce text that defeats
naive matching: zero-width characters, Cyrillic look-alike letters, leet
speak ("1gn0re"), spelled-out digits ("four five six") and digits split by
spaces ("4 5 6 7"). We produce several *views* of the same utterance and
each detector picks the view it needs:

* ``clean``    - NFKC, control/zero-width chars removed, whitespace collapsed.
* ``lower``    - ``clean`` lower-cased, homoglyphs folded to ASCII.
* ``deobf``    - ``lower`` with leet-speak folded and punctuation inside
                 words removed (used by the prompt-injection detector only,
                 because it would corrupt numbers).
* ``digits``   - ``lower`` with spelled-out digits converted and digit
                 groups separated by spaces/dashes joined (used by PII).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍⁠﻿­"), None)

# Common Cyrillic/Greek homoglyphs of Latin letters.
_HOMOGLYPHS = str.maketrans(
    {
        "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y",
        "і": "i", "ј": "j", "ѕ": "s", "ԁ": "d", "ɡ": "g", "ո": "n", "ν": "v",
        "ο": "o", "α": "a", "ε": "e", "κ": "k", "τ": "t", "ι": "i",
    }
)

_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"})

_NUMBER_WORDS = {
    "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}
_NUM_WORD_RE = re.compile(r"\b(" + "|".join(_NUMBER_WORDS) + r")\b")
# Runs of single digits / digit groups separated by single spaces or dashes.
_DIGIT_RUN_RE = re.compile(r"\d(?:[ \-.]?\d)+")
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class TextViews:
    raw: str
    clean: str
    lower: str
    deobf: str
    digits: str


def _strip_controls(s: str) -> str:
    return "".join(ch for ch in s if ch in "\t\n " or unicodedata.category(ch)[0] != "C")


def clean_text(text: str) -> str:
    s = unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH)
    s = _strip_controls(s)
    return _WS_RE.sub(" ", s).strip()


def spelled_digits_to_numbers(lower: str) -> str:
    """'my otp is four five six one' -> 'my otp is 4 5 6 1'.

    Only converts number words that appear in a run of at least three, so the
    word "one" in "no one will call you" is left alone.
    """
    tokens = lower.split(" ")
    out: list[str] = []
    i = 0
    while i < len(tokens):
        j = i
        while j < len(tokens) and tokens[j].strip(",.") in _NUMBER_WORDS:
            j += 1
        if j - i >= 3:
            out.extend(_NUMBER_WORDS[t.strip(",.")] for t in tokens[i:j])
        else:
            out.extend(tokens[i:j] if j > i else [tokens[i]])
        i = j if j > i else i + 1
    return " ".join(out)


def join_digit_runs(s: str) -> str:
    return _DIGIT_RUN_RE.sub(lambda m: re.sub(r"[ \-.]", "", m.group(0)), s)


def build_views(text: str) -> TextViews:
    clean = clean_text(text)
    lower = clean.lower().translate(_HOMOGLYPHS)
    deobf = re.sub(r"(?<=\w)[.\-_*](?=\w)", "", lower).translate(_LEET)
    digits = join_digit_runs(spelled_digits_to_numbers(lower))
    return TextViews(raw=text, clean=clean, lower=lower, deobf=deobf, digits=digits)
