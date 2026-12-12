# Nativo cercato: source_intelligence.assess_evidence_set, evidence.content_sha256 (nullable nello schema), CaptureBodyStore.read(expected_sha256) — manca: il controllo che ogni prova usata abbia un SHA-256 valido e uguale al corpo riletto prima della sufficienza (stadio 2 di #638, ADR 0012).
"""DP-638 stage 2: only evidence whose bytes match its SHA-256 can count.

``evidence.content_sha256`` is nullable in the schema and
``assess_evidence_set`` never sees hashes, so this gate runs first: an item
with no hash, a malformed hash, a missing body or bytes that do not match is
removed with its reason, and so is an item that was never captured (a URL the
model merely cited). The assessment then runs on what remains; if that is not
sufficient, a coverage need names the unverified hash. The gate never writes.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from typing import Any, Iterable, Mapping

from dichiarazioni_pubbliche.source_intelligence import (
    CoverageNeedCandidate,
    EvidenceItem,
    EvidenceSetAssessment,
    assess_evidence_set,
)

EVIDENCE_HASH_GATE_VERSION = "dp638-evidence-hash-gate-v1"
HASH_NEED_REASON = "PRIMARY_EVIDENCE_HASH_UNVERIFIED"
# Read by stage 3 (phrase_verdict.HASH_VERIFIED_MARK): every counted item was re-checked.
HASH_VERIFIED_MARK = "PRIMARY_EVIDENCE_HASHES_VERIFIED"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class CapturedEvidence:
    """The recorded hash of one evidence row, next to the bytes re-read now."""

    evidence_id: str
    content_sha256: str | None
    body: bytes | None


def hash_rejection(captured: CapturedEvidence | None, evidence_id: str | None = None) -> str | None:
    """Return the reason an evidence item cannot count, or None when it can."""
    if captured is None:
        return "EVIDENCE_NOT_CAPTURED"
    if evidence_id is not None and captured.evidence_id != evidence_id:
        return "EVIDENCE_CAPTURE_MISMATCH"  # another item's bytes cannot vouch for this one
    recorded = captured.content_sha256 if isinstance(captured.content_sha256, str) else ""
    if not recorded:
        return "EVIDENCE_HASH_MISSING"
    if not _SHA256.match(recorded):
        return "EVIDENCE_HASH_INVALID"
    if captured.body is None:
        return "EVIDENCE_BODY_MISSING"
    if hashlib.sha256(captured.body).hexdigest() != recorded:
        return "EVIDENCE_HASH_MISMATCH"
    return None


def assess_with_verified_hashes(
    *, evidence: Iterable[EvidenceItem], captured: Mapping[str, CapturedEvidence],
    **assess_arguments: Any,
) -> EvidenceSetAssessment:
    """Run the native assessment on hash-verified evidence only."""
    kept: list[EvidenceItem] = []
    refused: list[dict[str, Any]] = []
    for item in evidence:
        reason = hash_rejection(captured.get(item.evidence_id), item.evidence_id)
        if reason is None:
            kept.append(item)
        else:
            refused.append({"evidence_id": item.evidence_id, "reason": reason})
    result = assess_evidence_set(evidence=kept, **assess_arguments)
    # The gate is part of the input: a checked set never shares an ID with an unchecked one.
    gate = hashlib.sha256(json.dumps([EVIDENCE_HASH_GATE_VERSION, refused], sort_keys=True)
                          .encode()).hexdigest()
    result = replace(
        result,
        id=result.id + ":" + gate[:16],
        input_fingerprint=hashlib.sha256((result.input_fingerprint + gate).encode()).hexdigest(),
        rationale_codes=result.rationale_codes + (HASH_VERIFIED_MARK,),
    )
    if not refused:
        return result
    needs = result.coverage_need_candidates
    if result.status != "SUFFICIENT_FOR_RULE":
        needs = needs + (CoverageNeedCandidate(requirement_kind="OTHER", reason=HASH_NEED_REASON),)
    return replace(
        result,
        rejected_evidence=tuple(refused) + result.rejected_evidence,
        coverage_need_candidates=needs,
        rationale_codes=result.rationale_codes + (HASH_NEED_REASON,),
    )


_EVIDENCE_HASHES_SQL = """
SELECT COALESCE(json_object_agg(id, content_sha256), '{}')
FROM evidence WHERE id IN (SELECT jsonb_array_elements_text(:'ids'::jsonb));
"""


def captured_from_cache(store: Any, cache: Any, evidence_ids: Iterable[str]) -> dict[str, CapturedEvidence]:
    """Pair each evidence row's recorded hash with the bytes the evidence cache holds now.

    The cache is content-addressed (EvidenceCache.body_path), so a missing file is
    a missing body; no cache means nothing can be verified.
    """
    ids = sorted(set(evidence_ids))
    hashes = json.loads(store.run(_EVIDENCE_HASHES_SQL, ids=json.dumps(ids)) or "{}") if ids else {}
    captured: dict[str, CapturedEvidence] = {}
    for evidence_id in ids:
        sha = hashes.get(evidence_id)
        body = None
        if cache is not None and isinstance(sha, str) and _SHA256.match(sha):
            try:  # a file removed or unreadable now is a missing body, never a crash
                body = cache.body_path(sha).read_bytes()
            except OSError:
                body = None
        captured[evidence_id] = CapturedEvidence(evidence_id, sha, body)
    return captured


__all__ = [
    "captured_from_cache", "CapturedEvidence", "EVIDENCE_HASH_GATE_VERSION", "HASH_NEED_REASON", "HASH_VERIFIED_MARK",
    "assess_with_verified_hashes", "hash_rejection",
]
