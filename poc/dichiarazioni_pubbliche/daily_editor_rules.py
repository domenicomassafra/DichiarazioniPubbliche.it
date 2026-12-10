"""DP-638: objective rules that let dp-auto review any stored candidate.

The pilot in daily_auto_editor pins one Senate profile. These rules generalise
the same checks to every row of daily_statement, without trusting a stored
status or a model output: the exact words, the public person, the source link,
the date, current rights, privacy and a challenge hold are re-verified here.

Opinions retain their existing opinion-only lane. A factual claim needs one
authorized DeepSeek verdict, a verified provider receipt, official evidence,
and the authenticated dp-auto review before it can be published.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import date as _date
from hashlib import sha256
from urllib.parse import urlsplit

from dichiarazioni_pubbliche.claim_contract import NON_FACTUAL_CLAIM_TYPES
from dichiarazioni_pubbliche.daily_model import DEFAULT_MODEL
from dichiarazioni_pubbliche.domain_vocabulary import ClaimType

from .high_risk_assertion import classify_high_risk
from .policy.privacy_policy import ProjectionInput, decide_projection
from .privacy_decision_persistence import projection_input_sha256

POLICY = "dp638-auto-source-opinion-v1"
FACT_POLICY = "dp638-auto-factual-verdict-v2"
ACTOR = "dp-auto"
ROLE = "DECISION_REVIEWER"
USES = ("EXTRACT_CANDIDATES", "LINK_PUBLIC", "QUOTATION_EXCERPT_PUBLIC")
PUBLISHABLE_NATURES = frozenset({"OPINION", "FACTUAL"})
MAX_QUOTE = 1200
_AUTOMATION_EXCLUDED_CLAIM_TYPES = frozenset({
    ClaimType.ELECTION_PREDICTION,
    ClaimType.GROUP_MOTIVE,
    ClaimType.MOTIVE_ATTRIBUTION,
})
DAILY_FACTUAL_CLAIM_TYPES = frozenset(
    claim_type.value for claim_type in ClaimType
    if claim_type not in NON_FACTUAL_CLAIM_TYPES
    and claim_type not in _AUTOMATION_EXCLUDED_CLAIM_TYPES
)
FACTUAL_ASSESSMENTS = {
    "TRUE": "SUPPORTED",
    "MOSTLY_TRUE": "PARTLY_TRUE",
    "MISLEADING": "PARTLY_TRUE",
    "FALSE": "FACTUALLY_FALSE",
}
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


def require(condition: bool, code: str) -> None:
    if not condition:
        raise ValueError(f"DP_AUTO_{code}")


def digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()


def valid_cross_publisher_official_evidence(rows: object) -> bool:
    """Require distinct official publishers and declared provenance groups."""
    if not isinstance(rows, (list, tuple)) or not 2 <= len(rows) <= 12:
        return False
    evidence_ids: set[str] = set()
    urls: set[str] = set()
    content_hashes: set[str] = set()
    source_ids: set[str] = set()
    publishers: set[str] = set()
    provenance_groups: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("authoritative") is not True:
            return False
        evidence_id = str(row.get("id") or "").strip()
        url = str(row.get("url") or "").strip()
        source_id = str(row.get("source_id") or "").strip().casefold()
        publisher = " ".join(str(row.get("publisher") or "").casefold().split())
        independence_group = str(row.get("independence_group") or "").strip().casefold()
        content_sha256 = str(row.get("content_sha256") or "").strip().lower()
        evidence_class = str(row.get("evidence_class") or "").strip()
        parsed = urlsplit(url)
        if (
            not evidence_id or not url or parsed.scheme != "https" or not parsed.hostname
            or parsed.username or parsed.password or not source_id or not publisher
            or not independence_group
            or not _SHA256_HEX.fullmatch(content_sha256)
            or not evidence_class.startswith("PRIMARY_OFFICIAL")
            or evidence_id in evidence_ids or url in urls or content_sha256 in content_hashes
        ):
            return False
        evidence_ids.add(evidence_id)
        urls.add(url)
        content_hashes.add(content_sha256)
        source_ids.add(source_id)
        publishers.add(publisher)
        provenance_groups.add(independence_group)
    return (
        len(source_ids) >= 2
        and len(publishers) >= 2
        and len(provenance_groups) >= 2
    )


def provenance_acknowledged(explanation: str, rows: object) -> bool:
    """Do not publish a verdict that hides a declared shared-data methodology."""
    if (
        not isinstance(rows, (list, tuple))
        or not rows
        or any(not isinstance(row, dict) for row in rows)
    ):
        return False
    requires_acknowledgement = any(
        str(row.get("source_id") or "").casefold() == "unhcr-italy"
        or str(row.get("publisher") or "").casefold() == "unhcr"
        or "unhcr" in str(row.get("independence_group") or "").casefold()
        or "not a fully independent measurement"
        in str(row.get("data_basis_note") or "").casefold()
        for row in rows
    )
    if not requires_acknowledgement:
        return True
    text = " ".join(str(explanation or "").casefold().split())
    has_ministry_basis = "ministero" in text or "ministry" in text
    has_corroboration = any(
        token in text for token in ("monitor", "corrobor", "riscontro")
    )
    has_shared_basis = any(
        token in text
        for token in (
            "usa", "utilizza", "uses", "draws on", "base dati mista",
            "mixed data", "shared data",
        )
    ) or (
        ("non" in text or "not" in text)
        and ("indipendent" in text or "independent" in text)
    )
    return (
        "unhcr" in text
        and has_ministry_basis
        and has_corroboration
        and has_shared_basis
    )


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
    claim_type: str | None = None
    verdict_explanation: str = ""
    verdict_evidence: tuple[dict, ...] = ()
    model_id: str = ""
    verdict_receipt_id: str = ""
    verdict_receipt_verified: bool = False
    agreement: str = ""
    models: str = ""
    model_calls: int = 0
    check_pass: dict | None = None

    @property
    def person_id(self) -> str:
        return "person:public:" + digest(" ".join(self.speaker_name.split()).casefold())[:16]

    @property
    def claim(self) -> str:
        # The exact words are the claim: no model writes a paraphrase here.
        return self.quote

    @property
    def version(self) -> str:
        fields = {key: value for key, value in asdict(self).items() if key != "text"}
        if self.claim_nature == "OPINION":
            for key in (
                "claim_type", "verdict_explanation", "verdict_evidence", "model_id",
                "verdict_receipt_id", "verdict_receipt_verified", "agreement", "models",
                "model_calls", "check_pass",
            ):
                fields.pop(key, None)
            policy = POLICY
        else:
            fields["verdict_evidence"] = [
                {
                    key: row.get(key)
                    for key in (
                        "id", "url", "publisher", "content_sha256", "evidence_class",
                        "independence_group", "data_basis_note",
                    )
                }
                for row in self.verdict_evidence
            ]
            policy = FACT_POLICY
        material = json.dumps(fields, sort_keys=True, ensure_ascii=False)
        return policy + ":" + digest(material + digest(self.text) + self.rights_id)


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
    """Map the stored nature to a public label only after its required proofs."""
    nature = candidate.claim_nature
    require(nature in {"OPINION", "FACTUAL"}, "CLAIM_NATURE_INVALID")
    if nature == "OPINION":
        return "OPINION"
    require(candidate.verdict in FACTUAL_ASSESSMENTS, "FACTUAL_VERDICT_UNCERTAIN")
    require(candidate.claim_type in DAILY_FACTUAL_CLAIM_TYPES, "FACTUAL_CLAIM_TYPE_INVALID")
    require(
        candidate.model_id == DEFAULT_MODEL and candidate.models == DEFAULT_MODEL,
        "FACTUAL_MODEL_NOT_AUTHORIZED",
    )
    require(
        candidate.model_calls == 1 and candidate.agreement == "SINGLE_MODEL"
        and candidate.check_pass is None,
        "FACTUAL_SINGLE_MODEL_SHAPE_INVALID",
    )
    require(
        candidate.verdict_receipt_verified and bool(candidate.verdict_receipt_id),
        "FACTUAL_VERDICT_RECEIPT_INVALID",
    )
    require(valid_cross_publisher_official_evidence(candidate.verdict_evidence),
            "FACTUAL_EVIDENCE_PROVENANCE_INVALID")
    require(bool(candidate.verdict_explanation.strip()), "FACTUAL_EXPLANATION_MISSING")
    require(
        provenance_acknowledged(candidate.verdict_explanation, candidate.verdict_evidence),
        "FACTUAL_PROVENANCE_CAVEAT_OMITTED",
    )
    return FACTUAL_ASSESSMENTS[candidate.verdict]


def rationale(candidate: Candidate) -> str:
    return rationale_from_fields(
        claim_nature=candidate.claim_nature,
        quote=candidate.quote,
        source_publisher=candidate.source_publisher,
        verdict_explanation=candidate.verdict_explanation,
    )


def rationale_from_fields(
    *, claim_nature: str, quote: str, source_publisher: str,
    verdict_explanation: str = "",
) -> str:
    if claim_nature == "FACTUAL":
        return str(verdict_explanation or "").strip()[:1200]
    # No numeric date here: a long digit run trips the public PII shape gate.
    return f"«{quote}». È un giudizio, non un fatto controllabile. Fonte: {source_publisher}."


def privacy_inputs_from_fields(
    *, speaker_name: str, speaker_role: str, quote: str,
    source_publisher: str, claim_nature: str, verdict_explanation: str = "",
) -> tuple[ProjectionInput, ...]:
    fields = {
        "speaker_name": str(speaker_name or ""),
        "public_role": str(speaker_role or ""),
        "normalized_claim": str(quote or ""),
        "rationale": rationale_from_fields(
            claim_nature=claim_nature,
            quote=quote,
            source_publisher=source_publisher,
            verdict_explanation=verdict_explanation,
        ),
    }
    return tuple(
        ProjectionInput(name, "PUBLIC_SAFE_TEXT", text, "DOCUMENTED_PUBLIC_ACTIVITY", True)
        for name, text in fields.items() if text
    )


def privacy_inputs(candidate: Candidate) -> tuple[ProjectionInput, ...]:
    return privacy_inputs_from_fields(
        speaker_name=candidate.speaker_name,
        speaker_role=candidate.speaker_role,
        quote=candidate.claim,
        source_publisher=candidate.source_publisher,
        claim_nature=candidate.claim_nature,
        verdict_explanation=candidate.verdict_explanation,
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
    factual = candidate.claim_nature == "FACTUAL"
    evidence = [{
        "id": candidate.content_id, "url": candidate.source_url,
        "publisher": candidate.source_publisher, "source_type": "MEDIA",
        "publication_date": candidate.statement_date,
        "content_sha256": candidate.content_sha256, "relation": "SOURCE",
    }]
    if factual:
        evidence.extend({
            "id": row["id"],
            "url": row["url"],
            "publisher": row["publisher"],
            "source_type": "PRIMARY_OFFICIAL",
            "publication_date": str(row.get("fetched_at") or "")[:10],
            "content_sha256": row["content_sha256"],
            "relation": "SUPPORTING",
            "provenance_group": row.get("independence_group"),
            "methodology_note": row.get("data_basis_note"),
        } for row in candidate.verdict_evidence)
    return {
        "finding_id": finding_id,
        "claim_id": candidate.statement_id,
        "claim": candidate.claim,
        "claim_type": candidate.claim_type if factual else "VALUE_JUDGMENT",
        "claim_contract": {"temporal_scope": {"statement_date": candidate.statement_date},
                           "check_worthy": factual},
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
            "policy_version": FACT_POLICY if factual else POLICY,
            "publication_review_ids": review_ids,
        },
        "evidence": evidence,
        "corrections": [], "rights_of_reply": [],
    }
