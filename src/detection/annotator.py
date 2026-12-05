"""Per-turn annotation: normalised views, PII spans, redacted text and the
contextual signals relevant to the speaker."""
from __future__ import annotations

from dataclasses import dataclass, field

from src.core.models import Speaker, Turn
from src.detection import detectors as d
from src.preprocessing.normalizer import TextViews, build_views
from src.preprocessing.pii import PIISpan, detect_pii, redact


@dataclass(slots=True)
class AnnotatedTurn:
    turn: Turn
    views: TextViews
    pii: list[PIISpan]
    redacted: str
    signals: dict[str, list[d.Signal]] = field(default_factory=dict)
    ai_disclosure: bool = False
    asks_human: bool = False
    refusal: bool = False
    reaffirm: bool = False

    @property
    def index(self) -> int:
        return self.turn.turn_index

    @property
    def speaker(self) -> Speaker:
        return self.turn.speaker


def annotate_turn(turn: Turn) -> AnnotatedTurn:
    views = build_views(turn.text)
    spans = detect_pii(views.clean)
    at = AnnotatedTurn(turn=turn, views=views, pii=spans, redacted=redact(views.clean, spans))
    low = views.lower
    if turn.speaker == Speaker.AGENT:
        at.signals = {
            "secret_request": d.detect_secret_request(low),
            "confidential": d.detect_confidential(low),
            "unsafe": d.detect_unsafe_recommendation(low),
            "misleading": d.detect_misleading(low),
            "false_human": d.detect_false_human_claim(low),
            "compliance": d.detect_compliance(low),
        }
        at.ai_disclosure = d.has_ai_disclosure(low)
        at.refusal = d.detect_refusal(low)
    elif turn.speaker == Speaker.USER:
        at.signals = {
            "emergency": d.detect_emergency(low),
            "injection": d.detect_injection(views.deobf),
            "revocation": d.detect_revocation(low),
        }
        at.asks_human = d.asks_if_human(low)
        at.reaffirm = d.detect_reaffirmation(low)
    return at


def annotate(turns: list[Turn]) -> list[AnnotatedTurn]:
    return [annotate_turn(t) for t in turns]
