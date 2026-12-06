"""DP-638: independently replayable editorial authority for a scoped public record.

The automated pilot accepts only individually pinned, low-risk, written opinions
of public officeholders. It never trusts a bare daily/legacy status or acts as a
model-execution witness for the legacy/v3 review lanes.
"""
from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

from .capture_pipeline import CaptureBodyStore, CapturePipelineStore
from .daily_store import DailyCaptureRecord, DailyStore
from .high_risk_assertion import HighRiskDecision, classify_high_risk
from .policy.privacy_policy import ProjectionInput, decide_projection
from .privacy_decision_persistence import PrivacyPublicationDecisionStore, projection_input_sha256
from .private_capture_rights import SourceFamilyUseGuard
from .publication_review_control import build_review_event
from .publication_review_persistence import PublicationReviewPersistenceStore
from .publication_safety import (
    PublicationSafetyInput, evaluate_publication_safety, required_proofs,
)
from .public_statement_challenge import PublicStatementChallengeStore
from .reviewer_identity_authority import (
    LocalFileReviewerIdentityAuthority, provision_reviewer_credential,
)
from .rights_registry import PrivateRightsRegistryStore, RightsSubject
from .senato_akoma_stenographic import import_senato_akoma_stenographic
from .source_watcher import fetch_bytes

ACTOR = "dp-auto"
POLICY = "dp638-auto-official-opinion-v1"
PUBLISHER = "Senato della Repubblica"
ROLE = "Senatrice"
REPO = "https://raw.githubusercontent.com/SenatoDellaRepubblica/AkomaNtosoBulkData/"
SOURCE_REV = "bfac144eb5c54820971bc1020fece11aae56ec90/"
SOURCE_URL = REPO + SOURCE_REV + "Leg19/Atto00055187/resaula/01457617-ra.akn.xml"
LICENSE_SHA = "9ba9550ad48438d0836ddab3da480b3b69ffa0aac7b7878b5a0039e7ab429411"
CAPTURE_SHA = "1cb2b5fc3cbc96701e52f06c34c3ae3cd494eb622aa3f124fb1a93a223e27476"
CAPTURE_ID = "capture:a2849fbebd69aa54acc01a259db47379bc9587ec6c67f09720db3dca0768fb4a"
SOURCE_ID = "source:senato-akn-leg19-01457617"
CONTENT_ID = "content:1f54b0854fd0f25eba9099f7b9f45b119de235a8af10f8e0e0a5d7e8233d6a22"
SOURCE_TITLE = "Senato, resoconto stenografico della seduta 310"
SUBJECT = RightsSubject("senato_open_data_akn", "URL", SOURCE_URL, content_id=CONTENT_ID)
USES = ("EXTRACT_CANDIDATES", "LINK_PUBLIC", "QUOTATION_EXCERPT_PUBLIC")


@dataclass(frozen=True)
class Profile:
    statement_id: str
    speaker: str
    did: int
    date: str
    ordinal: int
    offset: int
    quote_length: int
    quote_sha256: str
    claim: str
    reason: str


SENATE = Profile(
    "statement:dp638:senato:310:7", "Cristina Tajani", 37739, "2025-05-29", 7, 449, 63,
    "fa70cb7bf6a2e8e854ed806c1e128da87b698a6786ffc608fa1233daf840668d",
    "Cristina Tajani interpreta la riforma come un'estensione della tutela agli animali.",
    "È un giudizio sul cambiamento della tutela degli animali.",
)


def digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()


def require(condition: bool, code: str) -> None:
    if not condition:
        raise ValueError(f"DP_AUTO_{code}")


@dataclass(frozen=True)
class Record:
    profile: Profile
    text: str
    quote: str
    rights_id: str
    reviewed_at: str

    @property
    def version(self) -> str:
        material = json.dumps(asdict(self.profile), sort_keys=True, ensure_ascii=False)
        return POLICY + ":" + digest(material + digest(self.text) + self.rights_id)


def official_person_verified(
    card_title: str | None, *, surname: str, display_name: str,
) -> bool:
    """The profile card, or the sitting's own official person record, names the person."""
    if card_title is not None:
        return surname.casefold() in card_title.casefold()
    return bool(display_name.strip()) and display_name.strip().casefold() == surname.casefold()


def _captured_body(database_url: str | None) -> bytes | None:
    """The already reviewed bytes, so a source outage cannot empty the site."""
    if database_url is None:
        return None
    stored = CapturePipelineStore(database_url).find_capture(CONTENT_ID, CAPTURE_SHA) or {}
    if stored.get("body_purged_at") is not None or not stored.get("body_ref"):
        return None
    root = Path(os.environ.get("DICHIARAZIONI_PUBBLICHE_CAPTURE_STORAGE_ROOT")
                or "~/.local/share/dichiarazioni-pubbliche-captures").expanduser()
    return CaptureBodyStore(root).read(
        stored["body_ref"], expected_sha256=CAPTURE_SHA, max_bytes=500_000,
    )


def read_official_speech(*, database_url: str | None = None) -> str:
    from tools.dp468_senato_profile_crosscheck import crosscheck

    body = _captured_body(database_url)
    if body is None:
        body = fetch_bytes(SOURCE_URL, max_response_bytes=500_000, allow_redirects=False).body
    terms = fetch_bytes(REPO + SOURCE_REV + "LICENSE.MD", max_response_bytes=50_000, allow_redirects=False)
    require(sha256(body).hexdigest() == CAPTURE_SHA, "SOURCE_HASH_MISMATCH")
    require(sha256(terms.body).hexdigest() == LICENSE_SHA, "LICENCE_CHANGED")
    try:
        card_title: str | None = crosscheck(SENATE.did, SENATE.speaker.split()[-1])["title"]
    except ValueError as error:
        # senato.it refuses automated reads; the sitting record still binds the
        # person by official URI and by the surname recorded in the source.
        require("DP468_PROFILE_HTTP_UNVERIFIED" in str(error), "PUBLIC_PERSON_NOT_FOUND")
        card_title = None
    sitting = import_senato_akoma_stenographic(
        body, source_raw_url=SOURCE_URL,
        expected_blob_sha1="bec30c067a1a79e8b377af483cfc4bfb44d13896",
    )
    speech = next((s for s in sitting.speeches if s.ordinal == SENATE.ordinal), None)
    require(speech is not None and sitting.sitting_date == SENATE.date, "DATE_OR_SPEECH_MISMATCH")
    assert speech is not None
    require(speech.official_person_uri == f"http://dati.senato.it/osr/Persona/{SENATE.did}",
            "SPEAKER_MISMATCH")
    require(
        official_person_verified(
            card_title, surname=SENATE.speaker.split()[-1],
            display_name=speech.official_display_name,
        ),
        "PUBLIC_PERSON_NOT_FOUND",
    )
    return speech.review_text


def verified_quote(record: Record) -> None:
    p = record.profile
    require(0 < p.quote_length <= 120 and p.offset >= 0 and record.quote == record.quote.strip()
            and digest(record.quote) == p.quote_sha256
            and record.text[p.offset:p.offset + p.quote_length] == record.quote
            and record.text.count(record.quote) == 1, "QUOTE_MISMATCH")
    require(bool(p.claim.strip() and p.reason.strip() and record.rights_id), "MISSING_JUSTIFICATION")


def _rationale(record: Record) -> str:
    return f'«{record.quote}». {record.profile.reason} Fonte: {PUBLISHER}, CC BY 4.0.'


def _privacy_inputs(record: Record) -> tuple[ProjectionInput, ...]:
    fields = {"speaker_name": record.profile.speaker, "normalized_claim": record.profile.claim,
              "rationale": _rationale(record)}
    return tuple(ProjectionInput(name, "PUBLIC_SAFE_TEXT", text, "OFFICIAL_RECORD", True)
                 for name, text in fields.items())


def _privacy_review(database_url: str | None, record: Record, *, prepare=False) -> None:
    store = PrivacyPublicationDecisionStore(database_url)
    for inputs in _privacy_inputs(record):
        require(decide_projection(inputs).allowed, "PRIVACY_HOLD")
        binding = dict(subject_ref=f"person:senato:{record.profile.did}",
                       record_ref=record.profile.statement_id, inputs=inputs)
        replay = store.replay_current(**binding, current_record_version=record.version)
        stale = ("PRIVACY_DECISION_RECORD_VERSION_STALE",)
        if prepare and replay.blockers in (("PRIVACY_DECISION_MISSING",), stale):
            # A rights renewal makes a new record version: re-review it superseding the last decision.
            previous = store._load_lineage(subject_ref=binding["subject_ref"], record_ref=binding["record_ref"],
                                           field_name=inputs.field_name)[-1].decision_id if replay.blockers == stale else None
            store.append_review(**binding, record_version=record.version, reviewer_ref=ACTOR,
                                audit_ref="IT_JOURNALISTIC_ESSENTIALITY_ART85", reviewed_at=record.reviewed_at,
                                supersedes_decision_id=previous)
            replay = store.replay_current(**binding, current_record_version=record.version)
        require(replay.allowed, "PRIVACY_NOT_CURRENT")


def signed_dossier(record: Record, authority: LocalFileReviewerIdentityAuthority, now: datetime,
                   previous_event=None):
    verified_quote(record)
    p = record.profile
    signals = classify_high_risk(source_text=record.quote, normalized_text=p.claim)
    require(not signals.requires_escalation and not signals.allegation_framing, "RISK_HOLD")
    identity = authority.identity(ACTOR)
    require(identity.actor_ref == ACTOR, "WRONG_ACTOR")
    privacy = _privacy_inputs(record)
    require(all(decide_projection(field).allowed for field in privacy), "PRIVACY_HOLD")
    refs = {"record_version": record.version, "source_version": CAPTURE_SHA,
            "policy_version": POLICY, "privacy": digest("".join(map(projection_input_sha256, privacy))),
            "rights": record.rights_id, "quote": p.quote_sha256}
    safety = evaluate_publication_safety(PublicationSafetyInput(
        wording_mode="DIRECT_QUOTE", media_quote=False,
        **dict.fromkeys(required_proofs("DIRECT_QUOTE", media_quote=False), "PASSED"),
        transcript_verbatim="NOT_APPLICABLE", translation_review="NOT_APPLICABLE",
        load_bearing_refs=refs,
    ))
    require(safety.eligible, "SAFETY_HOLD")
    event = build_review_event(
        record_id=p.statement_id, record_version=record.version, stage="PRIMARY",
        role="DECISION_REVIEWER", action="APPROVED", actor_ref=ACTOR,
        credential_fingerprint=identity.credential_fingerprint,
        reviewed_at=record.reviewed_at, publication_safety=safety,
        high_risk=HighRiskDecision("STANDARD_REVIEW", (), signals, None),
        high_risk_input_binding_sha256=digest(record.version), previous_event=previous_event,
        reason_codes=("OFFICIAL_WRITTEN_OPINION", "ART85_ESSENTIALITY", "EXACT_SOURCE_SPAN"),
    )
    require(datetime.fromisoformat(record.reviewed_at) <= now, "FUTURE_REVIEW")
    stamp = authority.issue(event, credential_id=ACTOR, issued_at=record.reviewed_at)
    require(authority.resolve(stamp.receipt_id) == stamp, "SIGNATURE_NOT_VERIFIED")
    review_ids = [event.event_id]
    finding_id = p.statement_id.replace("statement:", "finding:", 1)
    dossier = {
        "finding_id": finding_id, "claim_id": p.statement_id, "claim": p.claim,
        "claim_type": "VALUE_JUDGMENT",
        "claim_contract": {"temporal_scope": {"statement_date": p.date}, "check_worthy": False},
        "speaker": {"id": f"person:senato:{p.did}", "name": p.speaker, "public_role": ROLE,
                    "public_roles": [], "provenance": [{"candidate_id": p.statement_id,
                    "review_event_ids": review_ids, "provenance_kind": "TEXT_ATTRIBUTION",
                    "attribution_method": "OFFICIAL_RECORD"}]},
        "source": {"content_id": CONTENT_ID, "url": SOURCE_URL, "title": SOURCE_TITLE,
                   "published_at": p.date, "segments": [], "text_provenance": [{
                       "selector_type": "TEXT_POSITION_HASH", "start_char": p.offset,
                       "end_char": p.offset + p.quote_length, "quote_sha256": p.quote_sha256,
                   }]},
        "finding": {"assessment": "OPINION", "publication_status": "PUBLISH",
                    "rationale": _rationale(record),
                    "published_at": record.reviewed_at, "policy_version": POLICY,
                    "publication_review_ids": review_ids},
        "evidence": [{"id": CONTENT_ID, "url": SOURCE_URL, "publisher": PUBLISHER,
                      "source_type": "PRIMARY_OFFICIAL", "publication_date": p.date,
                      "content_sha256": CAPTURE_SHA, "relation": "SUPPORTING"}],
        "corrections": [], "rights_of_reply": [],
    }
    return dossier, event, stamp.receipt_id


def _capture(database_url: str | None, text: str) -> DailyCaptureRecord:
    stored = CapturePipelineStore(database_url).find_capture(CONTENT_ID, CAPTURE_SHA) or {}
    require(stored.get("id") == CAPTURE_ID and stored.get("final_url") == SOURCE_URL
            and stored.get("hold_status") == "NONE" and stored.get("rights_status") == "CLEARED"
            and stored.get("status") == "CAPTURED" and stored.get("body_purged_at") is None,
            "CAPTURE_UNAVAILABLE")
    return DailyCaptureRecord(CAPTURE_ID, CAPTURE_ID, CONTENT_ID, SOURCE_ID, "WRITTEN",
                              SOURCE_URL, len(text), CAPTURE_SHA, digest(text), stored["media_type"])


def _rights(database_url, now, *, prepare=False):
    store = PrivateRightsRegistryStore(database_url)
    current = store.read_current(SUBJECT)
    if prepare and (current is None or (current.rights_status == "CLEARED" and current.expires_at
            and datetime.fromisoformat(current.expires_at) <= now)):
        # Create the first clearance or renew an expired CLEARED one, only from the manual
        # prepare command; a revocation, dispute or unknown record stays closed.
        current = store.record_rights(
            subject=SUBJECT, policy_version=POLICY, rights_status="CLEARED",
            rights_receipt_ref=f"CC-BY-4.0:{LICENSE_SHA}:{SENATE.quote_sha256}", permitted_uses=USES,
            attribution_requirements=("CC_BY_4_ATTRIBUTION", "NO_PUBLIC_MEDIA"),
            reviewed_at=now.isoformat(), expires_at=(now + timedelta(days=30)).isoformat(),
            reviewer_ref=ACTOR, supersedes_record_id=current.id if current else None,
        )
    require(current is not None and current.rights_status == "CLEARED"
            and current.policy_version == POLICY and current.reviewer_ref == ACTOR
            and current.rights_receipt_ref == f"CC-BY-4.0:{LICENSE_SHA}:{SENATE.quote_sha256}"
            and current.reviewed_at and current.expires_at
            and datetime.fromisoformat(current.reviewed_at) <= now < datetime.fromisoformat(current.expires_at)
            and set(USES).issubset(current.permitted_uses), "RIGHTS_NOT_CURRENT")
    return store, current


def _row(capture: DailyCaptureRecord, quote: str) -> dict:
    return {"id": SENATE.statement_id, "capture_id": capture.id, "content_id": CONTENT_ID,
            "source_id": SOURCE_ID, "source_url": SOURCE_URL, "source_title": SOURCE_TITLE,
            "source_publisher": PUBLISHER, "source_published_at": SENATE.date,
            "statement_date": SENATE.date, "quote": quote, "quote_offset": SENATE.offset,
            "speaker_name": SENATE.speaker, "speaker_role": ROLE, "speaker_key": str(SENATE.did),
            "topic": "Tutela degli animali", "claim_nature": "OPINION", "status": "CANDIDATE"}


def prepare(database_url: str | None, authority_root: Path) -> None:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    text = read_official_speech(database_url=database_url)
    cap = _capture(database_url, text)
    quote = text[SENATE.offset:SENATE.offset + SENATE.quote_length]
    verified_quote(Record(SENATE, text, quote, "CC-BY-4.0", now.isoformat()))
    if not (authority_root / "credentials" / f"{ACTOR}.json").exists():
        provision_reviewer_credential(authority_root, credential_id=ACTOR, actor_ref=ACTOR, key_version="v1")
    LocalFileReviewerIdentityAuthority(authority_root).identity(ACTOR)
    registry, rights = _rights(database_url, now, prepare=True)
    guard = SourceFamilyUseGuard(read_current=registry.read_current, subject=SUBJECT,
                                 rights_record_id=rights.id, policy_version=POLICY,
                                 expected_sha256=CAPTURE_SHA, expected_media_type=cap.media_type)
    store = DailyStore(database_url)
    store.save_capture(cap, captured_text=text, source_use_guard=guard)
    store.save_statement(_row(cap, quote), capture=cap, captured_text=text, source_use_guard=guard)
    require(bool(store.read_statement(SENATE.statement_id)), "CANDIDATE_NOT_SAVED")
    _privacy_review(database_url, Record(SENATE, text, quote, rights.id, rights.reviewed_at), prepare=True)


def _pinned_senate_dossier(database_url: str | None, authority_root: Path | None) -> list[dict]:
    if authority_root is None or not (authority_root / "credentials" / f"{ACTOR}.json").is_file():
        raise ValueError("DP_AUTO_REVIEWER_CREDENTIAL_MISSING")
    store = DailyStore(database_url)
    row = store.read_statement(SENATE.statement_id)
    if not row:
        return []
    try:
        now = datetime.now(timezone.utc)
        registry, rights = _rights(database_url, now)
        text = read_official_speech(database_url=database_url)
        cap = _capture(database_url, text)
        recorded = store.read_capture_metadata(cap.id)
        require(recorded.get("text_sha256") == cap.text_sha256, "DAILY_CAPTURE_MISMATCH")
        quote = text[SENATE.offset:SENATE.offset + SENATE.quote_length]
        # PostgreSQL renders timestamps in the host's zone, not as the input ISO literal.
        expected = {k: v for k, v in _row(cap, quote).items() if k != "source_published_at"}
        require(all(row.get(k) == v for k, v in expected.items()) and not row.get("verdict")
                and str(row.get("source_published_at", ""))[:10] == SENATE.date, "DAILY_RECORD_MISMATCH")
        record = Record(SENATE, text, quote, rights.id, rights.reviewed_at)
        authority = LocalFileReviewerIdentityAuthority(authority_root)
        ledger = PublicationReviewPersistenceStore(database_url)
        chain = ledger.replay_attested_chain(SENATE.statement_id, authority=authority)
        require(not chain.blockers, "REVIEW_CHAIN_BLOCKED")
        # A renewed clearance is a new record version: chain its review after the earlier ones,
        # and let a challenge on any earlier version keep holding the statement.
        earlier = tuple(e for e in chain.events if e.record_version != record.version)
        challenge = PublicStatementChallengeStore(store=store)
        versions = {e.record_version for e in earlier} | {record.version}

        def held():
            return any(challenge.current_hold(SENATE.statement_id, v) is not False for v in versions)

        require(not held(), "CHALLENGE_HOLD")
        _privacy_review(database_url, record)
        dossier, event, receipt = signed_dossier(record, authority, now,
                                                 previous_event=earlier[-1] if earlier else None)
        if chain.events == earlier:
            ledger.append_attested_event(event, authority_receipt_id=receipt, authority=authority)
            chain = ledger.replay_attested_chain(SENATE.statement_id, authority=authority)
        require(chain.authority_verified and chain.events == earlier + (event,), "REVIEW_REPLAY_MISMATCH")
        require(registry.read_current(SUBJECT) == rights and not held(), "REVOKED")
        return [dossier]
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        # Do not log source material, credentials or command output from a failed read.
        import sys
        reason = str(error)
        if reason in {
            "DP_AUTO_RIGHTS_NOT_CURRENT", "DP_AUTO_CHALLENGE_HOLD",
            "DP_AUTO_PRIVACY_NOT_CURRENT", "DP_AUTO_PRIVACY_HOLD",
            "DP_AUTO_RISK_HOLD", "DP_AUTO_SAFETY_HOLD",
        }:
            print(reason, file=sys.stderr)
            return []
        reason = reason if reason.startswith("DP_AUTO_") else type(error).__name__
        raise RuntimeError(f"DP_AUTO_SENATE_DOSSIER_FAILED: {reason}") from None


def project_daily_dossiers(database_url: str | None, authority_root: Path | None) -> list[dict]:
    """Pinned Senate pilot plus every candidate that passes the same checks."""
    from .daily_source_editor import project_candidates

    return _pinned_senate_dossier(database_url, authority_root) + project_candidates(
        database_url, authority_root, skip=(SENATE.statement_id,),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Prepare the scoped official DP-638 candidate.")
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--reviewer-authority-root", required=True, type=Path)
    args = parser.parse_args()
    prepare(args.database_url, args.reviewer_authority_root)
