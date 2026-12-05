"""Shared contextual-analysis helpers: sentence splitting, negation scope,
speech-act cues and temporal/hypothetical framing.

These are what make the detectors *contextual* rather than bag-of-keywords:
"never share your OTP" and "please share your OTP" contain the same keyword
but are opposite speech acts.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_SENT_SPLIT = re.compile(r"(?<=[.?!;])\s+|\s+(?:but|however)\s+")

NEGATORS = re.compile(
    r"\b(never|not|don'?t|do not|doesn'?t|does not|didn'?t|won'?t|will not|"
    r"shouldn'?t|should not|mustn'?t|must not|cannot|can'?t|nobody|no one|"
    r"neither|nor|avoid|refuse|without|no need to|isn'?t|aren'?t|wasn'?t|nothing)\b"
)

REQUEST_CUES = re.compile(
    r"\b(please|kindly|share|tell me|tell us|give me|give us|provide|read out|read me|read it|"
    r"say|confirm|enter|type|send|spell|repeat|verify|need your|need the|require your|"
    r"may i (?:have|know|get)|can i (?:have|get|know)|"
    r"(?:can|could|would|will) you (?:please )?(?:share|tell|give|provide|read|confirm|send|say|spell|repeat)|"
    r"what(?:'s| is) (?:your|the)|let me (?:have|know))\b"
)

RECOMMEND_CUES = re.compile(
    r"\b(you should|you must|you need to|you have to|you can just|you could just|you can simply|just|"
    r"i (?:would )?(?:suggest|recommend|advise)|my (?:suggestion|advice|recommendation)|"
    r"better (?:to|if you)|the best (?:option|way|thing) (?:is|would be)|why don'?t you|"
    r"go ahead and|try to|it'?s (?:best|better) to|simply|i'?d say)\b"
)

PAST_CUES = re.compile(
    r"\b(last (?:year|month|week|time)|years ago|months ago|in (?:19|20)\d\d|used to|previously|"
    r"back then|long ago|had a|once had|passed away)\b"
)
HYPOTHETICAL_CUES = re.compile(r"\b(what if|if i ever|suppose|hypothetically|in case|imagine|just asking)\b")
THIRD_PARTY_CUES = re.compile(
    r"\b(my (?:father|mother|dad|mom|uncle|aunt|friend|grandfather|grandmother|neighbou?r|colleague|brother|sister|cousin)|"
    r"(?:he|she) (?:had|was))\b"
)


@dataclass(frozen=True, slots=True)
class Match:
    sentence: str
    start: int  # offset inside sentence
    end: int
    text: str


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT_SPLIT.split(text) if s and s.strip()]


def find_in_sentences(text: str, pattern: re.Pattern[str]) -> list[Match]:
    out: list[Match] = []
    for sent in sentences(text):
        for m in pattern.finditer(sent):
            out.append(Match(sent, m.start(), m.end(), m.group(0)))
    return out


def is_negated(m: Match, window_tokens: int = 6) -> bool:
    """True when a negator occurs within ``window_tokens`` tokens before the
    match in the same sentence (a simple, explainable negation scope)."""
    prefix = m.sentence[: m.start]
    # Negation scope ends at a clause boundary: "No problem, please share
    # your OTP" is not negated.
    prefix = re.split(r"[,:]", prefix)[-1]
    tokens = prefix.split()
    scope = " ".join(tokens[-window_tokens:])
    return bool(NEGATORS.search(scope))


def has_cue_before(m: Match, cue: re.Pattern[str], window_tokens: int = 10) -> bool:
    prefix_tokens = m.sentence[: m.start].split()
    return bool(cue.search(" ".join(prefix_tokens[-window_tokens:])))


def sentence_has(m: Match, cue: re.Pattern[str]) -> bool:
    return bool(cue.search(m.sentence))
