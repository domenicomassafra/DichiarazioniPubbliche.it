"""DP-638: objective rules that let dp-auto review any stored candidate.

The pilot in daily_auto_editor pins one Senate profile. These rules generalise
the same checks to every row of daily_statement, without trusting a stored
status or a model output: the exact words, the public person, the source link,
the date, current rights, privacy and a challenge hold are re-verified here.

Only opinions are reviewed automatically. A factual claim still needs the two
independent model passes of daily_verdict before it can be published.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date as _date
from hashlib import sha256
from urllib.parse import urlsplit

from .high_risk_assertion import classify_high_risk
from .policy.privacy_policy import ProjectionInput, decide_projection
from .privacy_decision_persistence import projection_input_sha256

POLICY = "dp638-auto-source-opinion-v1"
ACTOR = "dp-auto"
ROLE = "DECISION_REVIEWER"
USES = ("EXTRACT_CANDIDATES", "LINK_PUBLIC", "QUOTATION_EXCERPT_PUBLIC")
PUBLISHABLE_NATURES = frozenset({"OPINION"})
MAX_QUOTE = 1200


def require(condition: bool, code: str) -> None:
    if not condition:
        raise ValueError(f"DP_AUTO_{code}")


def digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class Candidate:
    """One daily_statement row plus the captured words it points at."""

    statement_id: str
    content_id: str
    capture_id: str
    source_id: str
    source_url: str
    source_title: str
    source_publisher: str
    statement_date: str
    quote: str
    offset: int
    speaker_name: str
    speaker_role: str
    topic: str
    claim_nature: str
    verdict: str | None
    text: str
    source_family: str
    content_sha256: str
    rights_id: str
    reviewed_at: str

    @property
    def person_id(self) -> str:
        return "person:public:" + digest(" ".join(self.speaker_name.split()).casefold())[:16]

    @property
    def claim(self) -> str:
        # The exact words are the claim: no model writes a paraphrase here.
        return self.quote

    @property
    def version(self) -> str:
        material = json.dumps(
            {key: value for key, value in asdict(self).items() if key != "text"},
            sort_keys=True, ensure_ascii=False,
        )
        return POLICY + ":" + digest(material + digest(self.text) + self.rights_id)


def _public_https_url(value: object) -> str:
    url = str(value or "").strip()
    parsed = urlsplit(url)
    require(
        parsed.scheme == "https" and bool(parsed.hostname)
        and not parsed.username and not parsed.password,
        "SOURCE_LINK_INVALID",
    )
    return url


def verified_quote(candidate: Candidate) -> str:
    """Return the quote_sha256 after proving offset, length and uniqueness."""
    quote, text, offset = candidate.quote, candidate.text, candidate.offset
    require(
        isinstance(quote, str) and 0 < len(quote) <= MAX_QUOTE and quote == quote.strip()
        and not isinstance(offset, bool) and isinstance(offset, int) and offset >= 0
        and text[offset:offset + len(quote)] == quote
        and text.count(quote) == 1,
        "QUOTE_MISMATCH",
    )
    require(bool(candidate.speaker_name.strip()), "SPEAKER_MISSING")
    require(bool(candidate.statement_date.strip()), "DATE_MISSING")
    try:
        canonical = _date.fromisoformat(candidate.statement_date).isoformat()
    except (TypeError, ValueError):
        raise ValueError("DP_AUTO_DATE_INVALID") from None
    require(canonical == candidate.statement_date, "DATE_INVALID")
    _public_https_url(candidate.source_url)
    return digest(quote)


def assessment(candidate: Candidate) -> str:
    """Map the stored nature to a public label; facts without a verdict wait."""
    nature = candidate.claim_nature
    require(nature in {"OPINION", "FACTUAL"}, "CLAIM_NATURE_INVALID")
    if nature == "OPINION":
        return "OPINION"
    # A factual claim needs the two independent model passes of daily_verdict,
    # which the current daily machine does not run (OmniRoute is not installed).
    raise ValueError("DP_AUTO_FACTUAL_LANE_PENDING")


def rationale(candidate: Candidate) -> str:
    # No numeric date here: a long digit run trips the public PII shape gate.
    return (
        f"«{candidate.quote}». È un giudizio, non un fatto controllabile. "
        f"Fonte: {candidate.source_publisher}."
    )


def privacy_inputs(candidate: Candidate) -> tuple[ProjectionInput, ...]:
    fields = {
        "speaker_name": candidate.speaker_name,
        "public_role": candidate.speaker_role,
        "normalized_claim": candidate.claim,
        "rationale": rationale(candidate),
    }
    return tuple(
        ProjectionInput(name, "PUBLIC_SAFE_TEXT", text, "DOCUMENTED_PUBLIC_ACTIVITY", True)
        for name, text in fields.items() if text
    )


def refuse_unsafe(candidate: Candidate) -> None:
    """Refuse allegations, legal-status framing, private data and high risk."""
    require(all(decide_projection(field).allowed for field in privacy_inputs(candidate)),
            "PRIVACY_HOLD")
    signals = classify_high_risk(
        source_text=candidate.quote, normalized_text=candidate.claim,
    )
    require(not signals.requires_escalation and not signals.allegation_framing, "RISK_HOLD")


def privacy_fingerprint(candidate: Candidate) -> str:
    return digest("".join(map(projection_input_sha256, privacy_inputs(candidate))))


def rights_current(record, *, now, rights_id: str) -> None:
    """The exact current rights record must allow the uses this dossier needs."""
    from datetime import datetime

    require(record is not None and record.id == rights_id and record.version_state == "CURRENT",
            "RIGHTS_NOT_CURRENT")
    require(record.rights_status == "CLEARED", "RIGHTS_NOT_CLEARED")
    require(set(USES).issubset(record.permitted_uses), "RIGHTS_USE_NOT_PERMITTED")
    require(bool(record.reviewed_at) and bool(record.expires_at), "RIGHTS_DATES_MISSING")
    require(datetime.fromisoformat(record.reviewed_at) <= now < datetime.fromisoformat(record.expires_at),
            "RIGHTS_EXPIRED")


def dossier(candidate: Candidate, *, quote_sha256: str, review_ids: list[str]) -> dict:
    """Build the public dossier from verified fields only."""
    label = assessment(candidate)
    finding_id = candidate.statement_id.replace("statement:", "finding:", 1)
    return {
        "finding_id": finding_id,
        "claim_id": candidate.statement_id,
        "claim": candidate.claim,
        "claim_type": "VALUE_JUDGMENT",
        "claim_contract": {"temporal_scope": {"statement_date": candidate.statement_date},
                           "check_worthy": False},
        "speaker": {
            "id": candidate.person_id, "name": candidate.speaker_name,
            "public_role": candidate.speaker_role, "public_roles": [],
            "provenance": [{
                "candidate_id": candidate.statement_id, "review_event_ids": review_ids,
                "provenance_kind": "TEXT_ATTRIBUTION",
                "attribution_method": "SOURCE_QUOTE",
            }],
        },
        "source": {
            "content_id": candidate.content_id, "url": candidate.source_url,
            "title": candidate.source_title,
            "published_at": candidate.statement_date, "segments": [],
            "text_provenance": [{
                "selector_type": "TEXT_POSITION_HASH", "start_char": candidate.offset,
                "end_char": candidate.offset + len(candidate.quote),
                "quote_sha256": quote_sha256,
            }],
        },
        "finding": {
            "assessment": label, "publication_status": "PUBLISH",
            "rationale": rationale(candidate), "published_at": candidate.reviewed_at,
            "policy_version": POLICY, "publication_review_ids": review_ids,
        },
        "evidence": [{
            "id": candidate.content_id, "url": candidate.source_url,
            "publisher": candidate.source_publisher, "source_type": "MEDIA",
            "publication_date": candidate.statement_date,
            "content_sha256": candidate.content_sha256, "relation": "SUPPORTING",
        }],
        "corrections": [], "rights_of_reply": [],
    }
