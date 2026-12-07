"""DP-638: review every stored candidate that passes the objective checks.

The pinned Senate pilot stays in daily_auto_editor. This module walks the
private daily_statement rows, re-reads the durable capture body, verifies the
exact words at their offset, and only then signs a dossier with dp-auto.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from .capture_pipeline import (
    CaptureBodyStore, CapturePipelineError, CapturePipelineStore, StdlibVisibleTextParser,
)
from .daily_editor_rules import (
    ACTOR, Candidate, assessment, digest, dossier, privacy_fingerprint,
    privacy_inputs, refuse_unsafe, require, rights_current, verified_quote,
)
from .daily_store import DailyStore
from .high_risk_assertion import HighRiskDecision, classify_high_risk
from .policy.privacy_policy import decide_projection
from .privacy_decision_persistence import PrivacyPublicationDecisionStore
from .private_capture_rights import SourceFamilyUseGuard
from .publication_review_control import build_review_event
from .publication_review_persistence import PublicationReviewPersistenceStore
from .publication_safety import (
    PublicationSafetyInput, evaluate_publication_safety, required_proofs,
)
from .public_statement_challenge import PublicStatementChallengeStore
from .reviewer_identity_authority import LocalFileReviewerIdentityAuthority
from .rights_registry import PrivateRightsRegistryStore, RightsSubject
from .source_watcher import FetchedBytes, MAX_DISCOVERY_RESPONSE_BYTES

BODY_ROOT_ENV = "DICHIARAZIONI_PUBBLICHE_CAPTURE_STORAGE_ROOT"
DEFAULT_BODY_ROOT = "~/.local/share/dichiarazioni-pubbliche-captures"


def body_root() -> Path:
    import os
    return Path(os.environ.get(BODY_ROOT_ENV) or DEFAULT_BODY_ROOT).expanduser()


def _captured_text(database_url, row, meta, root: Path) -> tuple[dict, str]:
    capture = CapturePipelineStore(database_url).find_capture(
        row["content_id"], meta.get("content_sha256"),
    )
    require(
        capture is not None and capture["status"] == "CAPTURED"
        and capture["rights_status"] == "CLEARED" and capture["hold_status"] == "NONE"
        and capture["retention_class"] in {"DURABLE_PRIVATE", "DURABLE_PROVENANCE"}
        and capture["body_purged_at"] is None and capture["body_ref"],
        "CAPTURE_UNAVAILABLE",
    )
    parser = StdlibVisibleTextParser(extract_metadata=False)
    require(
        (capture["parser_method"], capture["parser_version"])
        == (parser.parser_method, parser.parser_version),
        "CAPTURE_PARSER_MISMATCH",
    )
    charset = (capture.get("metadata") or {}).get("response_charset")
    raw = CaptureBodyStore(root).read(
        capture["body_ref"], expected_sha256=capture["content_sha256"],
        max_bytes=MAX_DISCOVERY_RESPONSE_BYTES,
    )
    result = parser.parse(FetchedBytes(
        raw, capture["final_url"], 200, capture["media_type"], charset, len(raw),
    ))
    require(result.status == "SUCCEEDED" and bool(result.canonical_text), "CAPTURE_PARSE_FAILED")
    require(digest(result.canonical_text) == meta.get("text_sha256"), "DAILY_CAPTURE_MISMATCH")
    return capture, result.canonical_text


def _privacy(database_url: str, candidate: Candidate, version: str) -> None:
    store = PrivacyPublicationDecisionStore(database_url)
    for inputs in privacy_inputs(candidate):
        require(decide_projection(inputs).allowed, "PRIVACY_HOLD")
        binding = dict(
            subject_ref=candidate.person_id, record_ref=candidate.statement_id, inputs=inputs,
        )
        replay = store.replay_current(**binding, current_record_version=version)
        record_stale = ("PRIVACY_DECISION_RECORD_VERSION_STALE",)
        policy_stale = ("PRIVACY_DECISION_POLICY_VERSION_STALE",)
        if replay.blockers == ("PRIVACY_DECISION_MISSING",) or replay.blockers in (
            record_stale, policy_stale,
        ):
            # A record or policy version change gets a new decision in the same lineage.
            lineage = store._load_lineage(subject_ref=candidate.person_id,
                                          record_ref=candidate.statement_id, field_name=inputs.field_name)
            store.append_review(
                **binding, record_version=version, reviewer_ref=ACTOR,
                audit_ref="IT_JOURNALISTIC_ESSENTIALITY_ART85",
                reviewed_at=candidate.reviewed_at,
                supersedes_decision_id=(
                    lineage[-1].decision_id
                    if replay.blockers in (record_stale, policy_stale) else None
                ),
            )
            replay = store.replay_current(**binding, current_record_version=version)
        require(replay.allowed, "PRIVACY_NOT_CURRENT")


def _review(candidate: Candidate, authority, ledger, now, quote_sha256: str):
    signals = classify_high_risk(
        source_text=candidate.quote, normalized_text=candidate.claim,
    )
    refs = {
        "record_version": candidate.version, "source_version": candidate.content_sha256,
        "privacy": privacy_fingerprint(candidate), "rights": candidate.rights_id,
        "quote": quote_sha256,
    }
    safety = evaluate_publication_safety(PublicationSafetyInput(
        wording_mode="DIRECT_QUOTE", media_quote=False,
        **dict.fromkeys(required_proofs("DIRECT_QUOTE", media_quote=False), "PASSED"),
        transcript_verbatim="NOT_APPLICABLE", translation_review="NOT_APPLICABLE",
        load_bearing_refs=refs,
    ))
    require(safety.eligible, "SAFETY_HOLD")
    current = ledger.replay_attested_chain(candidate.statement_id, authority=authority)
    require(not current.blockers, "REVIEW_CHAIN_BLOCKED")
    previous = current.events[-1] if current.events else None
    if previous is not None and previous.record_version == candidate.version:
        return previous
    identity = authority.identity(ACTOR)
    require(identity.actor_ref == ACTOR, "WRONG_ACTOR")
    event = build_review_event(
        record_id=candidate.statement_id, record_version=candidate.version,
        stage="PRIMARY", role="DECISION_REVIEWER", action="APPROVED", actor_ref=ACTOR,
        credential_fingerprint=identity.credential_fingerprint,
        reviewed_at=candidate.reviewed_at, publication_safety=safety,
        high_risk=HighRiskDecision("STANDARD_REVIEW", (), signals, None),
        high_risk_input_binding_sha256=digest(candidate.version),
        previous_event=previous,
        reason_codes=("SOURCE_QUOTE_OPINION", "ART85_ESSENTIALITY", "EXACT_SOURCE_SPAN"),
    )
    require(datetime.fromisoformat(candidate.reviewed_at) <= now, "FUTURE_REVIEW")
    stamp = authority.issue(event, credential_id=ACTOR, issued_at=candidate.reviewed_at)
    require(authority.resolve(stamp.receipt_id) == stamp, "SIGNATURE_NOT_VERIFIED")
    ledger.append_attested_event(
        event, authority_receipt_id=stamp.receipt_id, authority=authority,
    )
    replay = ledger.replay_attested_chain(candidate.statement_id, authority=authority)
    require(replay.authority_verified and replay.events[-1:] == (event,), "REVIEW_REPLAY_MISMATCH")
    return event


def publish_row(database_url, row: dict, *, authority, now: datetime, root: Path | None = None) -> dict:
    """Verify one row end to end and return its public dossier, or raise."""
    meta = DailyStore(database_url).read_capture_metadata(row["capture_id"])
    require(meta.get("capture_status") == "CAPTURED", "CAPTURE_UNAVAILABLE")
    capture, text = _captured_text(database_url, row, meta, root or body_root())
    subject = RightsSubject(
        str(meta.get("source_type") or ""), "URL", row["source_url"],
        content_id=row["content_id"],
    )
    registry = PrivateRightsRegistryStore(database_url)
    record = registry.read_current(subject)
    require(record is not None, "RIGHTS_NOT_CURRENT")
    rights_current(record, now=now, rights_id=record.id)
    guard = SourceFamilyUseGuard(
        read_current=registry.read_current, subject=subject, rights_record_id=record.id,
        policy_version=record.policy_version,
        expected_sha256=capture["content_sha256"], expected_media_type=capture["media_type"],
    )
    guard.bind_capture(content_id=row["content_id"], url=capture["final_url"])
    require(
        guard.require(
            "EXTRACT_CANDIDATES", content_sha256=capture["content_sha256"],
            media_type=capture["media_type"],
        ).permitted,
        "SOURCE_USE_NOT_PROVENED",
    )
    candidate = Candidate(
        statement_id=row["id"], content_id=row["content_id"], capture_id=row["capture_id"],
        source_id=row["source_id"], source_url=row["source_url"],
        source_title=row["source_title"], source_publisher=row["source_publisher"],
        statement_date=str(row["statement_date"])[:10], quote=row["quote"],
        offset=int(row["quote_offset"]), speaker_name=row["speaker_name"].strip(),
        speaker_role=row["speaker_role"].strip(), topic=row["topic"], claim_nature=row["claim_nature"],
        verdict=row.get("verdict"), text=text, source_family=subject.source_family,
        content_sha256=capture["content_sha256"], rights_id=record.id,
        reviewed_at=record.reviewed_at,
    )
    quote_sha = verified_quote(candidate)
    assessment(candidate)
    refuse_unsafe(candidate)
    require(
        PublicStatementChallengeStore(
            store=DailyStore(database_url),
        ).current_hold(candidate.statement_id, candidate.version) is False,
        "CHALLENGE_HOLD",
    )
    _privacy(database_url, candidate, candidate.version)
    ledger = PublicationReviewPersistenceStore(database_url)
    event = _review(candidate, authority, ledger, now, quote_sha)
    return dossier(candidate, quote_sha256=quote_sha, review_ids=[event.event_id])


def project_candidates(
    database_url: str | None, authority_root: Path | None, *, days: int = 30,
    limit: int = 500, skip: Iterable[str] = (),
) -> list[dict]:
    """Return one dossier per eligible row; a refused row stays private."""
    if authority_root is None or not (authority_root / "credentials" / f"{ACTOR}.json").is_file():
        # Fail the export: an empty list would replace the last good projection.
        raise ValueError("DP_AUTO_REVIEWER_CREDENTIAL_MISSING")
    store = DailyStore(database_url)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()
    authority = LocalFileReviewerIdentityAuthority(authority_root)
    skip_ids = set(skip)
    dossiers: list[dict] = []
    for row in store.read_statements(since=since, status="CANDIDATE", limit=limit):
        if row["id"] in skip_ids:
            continue
        try:
            dossiers.append(publish_row(database_url, row, authority=authority,
                                        now=datetime.now(timezone.utc)))
        except (OSError, RuntimeError, TypeError, ValueError) as error:
            # Never print source material, credentials or command output.
            reason = str(error)
            if isinstance(error, CapturePipelineError) and error.code in {
                "BODY_FILE_MISSING", "BODY_FILE_HASH_MISMATCH", "BODY_FILE_TOO_LARGE",
                "BODY_STORE_ROOT_UNAVAILABLE", "BODY_REF_INVALID", "BODY_REF_OUTSIDE_ROOT",
            }:
                print(error.code, file=sys.stderr)
                continue
            print(reason if reason.startswith("DP_AUTO_") or reason.startswith("SOURCE_USE_")
                  else type(error).__name__, file=sys.stderr)
    return dossiers
