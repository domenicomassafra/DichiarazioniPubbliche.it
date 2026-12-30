# Nativo cercato: domain_vocabulary.py, daily_verdict_persist.py (VERDICTS), vincolo SQL di daily_verdict e di finding.assessment — manca: il vocabolario versionato della scala del 17/11 sul finding canonico, con rifiuto senza conversione (ADR 0012).
"""DP-638 stage 3: the owner's six-label scale for a sentence, and nothing else.

The verdict judges the sentence, not the person (owner, 17 November 2026). The
codes are fixed by ``phrase-verdict-v1``; an answer outside them is refused and
never mapped to the nearest label, so a model cannot invent "BUGIA" or
"PROBABILMENTE_VERA" and see it stored (docs/adr/0012-statement-first-verdict-cycle.md).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

PHRASE_VERDICT_VERSION = "phrase-verdict-v1"
PHRASE_VERDICT_LABELS: Mapping[str, str] = {
    "TRUE": "Vera",
    "MOSTLY_TRUE": "In gran parte vera",
    "MISLEADING": "Fuorviante",
    "FALSE": "Falsa",
    "NOT_VERIFIABLE": "Non verificabile",
    "CONTRADICTORY_WITH_ITSELF": "In contraddizione con sé stesso",
}
PHRASE_VERDICTS = frozenset(PHRASE_VERDICT_LABELS)
MAX_EXPLANATION_CHARS = 4000
# Sets NOT_VERIFIABLE may rest on. Conflicts, blocked access, unresolved identity or
# derivation and pending review are HOLDs, never a verdict (ADR 0012, point 5).
NOT_VERIFIABLE_BASES = frozenset({
    "SUFFICIENT_FOR_RULE", "INSUFFICIENT_PRIMARY_SOURCE", "INSUFFICIENT_INDEPENDENCE",
    "TEMPORAL_MISMATCH", "SCOPE_MISMATCH",
})
# Stage 2 adds this rationale code once every counted item's bytes matched its SHA-256.
HASH_VERIFIED_MARK = "PRIMARY_EVIDENCE_HASHES_VERIFIED"


class PhraseVerdictRefused(ValueError):
    """The answer is outside the contract: persist nothing, project nothing."""


@dataclass(frozen=True)
class PhraseVerdict:
    code: str
    explanation: str
    evidence_refs: tuple[str, ...]
    version: str = PHRASE_VERDICT_VERSION

    @property
    def label(self) -> str:
        return PHRASE_VERDICT_LABELS[self.code]


def parse_phrase_verdict(value: object) -> str:
    """Return the code only when it is exactly one of the six; never coerce."""
    if not isinstance(value, str) or value not in PHRASE_VERDICTS:
        raise PhraseVerdictRefused("PHRASE_VERDICT_OUT_OF_SCALE")
    return value


def validate_model_answer(payload: object, *, assessment: Any) -> PhraseVerdict:
    """Check a model answer against the stage-2 evidence assessment it was given.

    The answer must be a JSON object with an exact code, a non-empty explanation
    and evidence references, each a qualifying item of an assessment
    whose hashes were re-checked; only NOT_VERIFIABLE may rest on an insufficient set.
    """
    if not isinstance(payload, Mapping):
        raise PhraseVerdictRefused("PHRASE_VERDICT_NOT_AN_OBJECT")
    code = parse_phrase_verdict(payload.get("verdict"))
    explanation = payload.get("explanation")
    if not isinstance(explanation, str) or not explanation.strip():
        raise PhraseVerdictRefused("PHRASE_VERDICT_EXPLANATION_MISSING")
    if len(explanation) > MAX_EXPLANATION_CHARS:
        raise PhraseVerdictRefused("PHRASE_VERDICT_EXPLANATION_TOO_LONG")
    refs: Any = payload.get("evidence")
    if not isinstance(refs, list) or any(not isinstance(r, str) for r in refs):
        raise PhraseVerdictRefused("PHRASE_VERDICT_EVIDENCE_MISSING")
    if HASH_VERIFIED_MARK not in tuple(getattr(assessment, "rationale_codes", ())):
        raise PhraseVerdictRefused("PHRASE_VERDICT_EVIDENCE_HASHES_UNVERIFIED")
    status = getattr(assessment, "status", "")
    if code == "NOT_VERIFIABLE" and status not in NOT_VERIFIABLE_BASES:
        raise PhraseVerdictRefused("PHRASE_VERDICT_EVIDENCE_HOLD")
    if code != "NOT_VERIFIABLE" and status != "SUFFICIENT_FOR_RULE":
        raise PhraseVerdictRefused("PHRASE_VERDICT_EVIDENCE_INSUFFICIENT")
    allowed = set(getattr(assessment, "qualifying_evidence_ids", ()))
    if not refs and not (
        code == "NOT_VERIFIABLE" and status == "INSUFFICIENT_PRIMARY_SOURCE" and not allowed
    ):
        raise PhraseVerdictRefused("PHRASE_VERDICT_EVIDENCE_MISSING")
    if not set(refs) <= allowed:
        # A URL the model was not given is invented, whatever it looks like.
        raise PhraseVerdictRefused("PHRASE_VERDICT_EVIDENCE_NOT_PROVIDED")
    return PhraseVerdict(code, explanation.strip(), tuple(dict.fromkeys(refs)))


__all__ = [
    "HASH_VERIFIED_MARK", "PHRASE_VERDICTS", "PHRASE_VERDICT_LABELS", "PHRASE_VERDICT_VERSION",
    "PhraseVerdict", "PhraseVerdictRefused", "parse_phrase_verdict", "validate_model_answer",
]
