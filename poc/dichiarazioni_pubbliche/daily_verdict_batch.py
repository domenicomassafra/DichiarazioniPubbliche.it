"""Process the bounded queue of factual statements that still lack a verdict."""

from __future__ import annotations

import urllib.error
from pathlib import Path
from typing import Any

from dichiarazioni_pubbliche.capture_pipeline import CapturePipelineError
from dichiarazioni_pubbliche.daily_source_editor import _captured_text, body_root
from dichiarazioni_pubbliche.daily_statements import ModelClient
from dichiarazioni_pubbliche.daily_store import DailyCaptureRecord, DailyStore
from dichiarazioni_pubbliche.daily_verdict_evidence import evidence_for_statement
from dichiarazioni_pubbliche.daily_verdict_persist import persist_verdict
from dichiarazioni_pubbliche.evidence_runtime import (
    EvidencePolicyError,
    EvidenceRateLimited,
)
from dichiarazioni_pubbliche.private_capture_rights import (
    SourceFamilyUseGuard,
    SourceUseBlocked,
)
from dichiarazioni_pubbliche.rights_registry import (
    PrivateRightsRegistryStore,
    RightsSubject,
)


def _record_hold(report: dict[str, Any], reason: str) -> None:
    report["held_statements"] += 1
    reasons = report["verdict_reasons"]
    reasons[reason] = reasons.get(reason, 0) + 1


def _hold_no_verdict(
    store: DailyStore,
    report: dict[str, Any],
    statement_id: str,
    reason: str,
) -> None:
    store.set_statement_status(
        statement_id, status="HELD_NO_VERDICT", reason=reason,
    )
    _record_hold(report, reason)


def process_unverdict_candidates(
    store: DailyStore,
    client: ModelClient,
    *,
    verdict_model: str,
    since: str | None = None,
    created_since: str | None = None,
    body_root_path: Path | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "verdicts": 0,
        "verdicts_saved": 0,
        "held_statements": 0,
        "held_source_unavailable": 0,
        "verdict_failures": 0,
        "verdict_skipped": 0,
        "verified_capture_bodies": 0,
        "verdict_reasons": {},
    }
    rights_registry = PrivateRightsRegistryStore(store.database_url)
    rows = store.read_statements(
        since=since, created_since=created_since, status="CANDIDATE", limit=500,
    )
    eligible = [
        row for row in rows
        if row.get("claim_nature") == "FACTUAL" and row.get("verdict") is None
    ][:max(int(limit), 0)]

    for row in eligible:
        statement_id = str(row.get("id") or "")
        reason = ""
        try:
            capture_meta = store.read_capture_metadata(str(row.get("capture_id") or ""))
            if not capture_meta:
                reason = "DP638_CAPTURE_NOT_CURRENT"
                _hold_no_verdict(store, report, statement_id, reason)
                continue
            if capture_meta.get("capture_status") != "CAPTURED":
                loss_event_id = str(capture_meta.get("body_loss_event_id") or "")
                if capture_meta.get("capture_status") == "QUARANTINED" and loss_event_id:
                    if store.hold_statement_for_source_loss(
                        statement_id, loss_event_id=loss_event_id,
                    ):
                        reason = "DP638_SOURCE_BODY_LOST"
                        report["held_source_unavailable"] += 1
                        _record_hold(report, reason)
                    else:
                        reason = "DP638_SOURCE_LOSS_HOLD_NOT_CONFIRMED"
                        _hold_no_verdict(store, report, statement_id, reason)
                else:
                    reason = (
                        "DP638_BODY_LOSS_EVENT_NOT_VERIFIED"
                        if capture_meta.get("capture_status") == "QUARANTINED"
                        else "DP638_CAPTURE_NOT_CURRENT"
                    )
                    _hold_no_verdict(store, report, statement_id, reason)
                continue

            subject = RightsSubject(
                source_family=str(capture_meta.get("source_type") or ""),
                locator_kind="URL",
                locator_value=str(row.get("source_url") or ""),
                content_id=str(capture_meta.get("content_id") or ""),
            )
            rights = rights_registry.read_current(subject)
            if (
                rights is None
                or rights.rights_status != "CLEARED"
                or rights.version_state != "CURRENT"
                or "RESEARCH_CAPTURE_PRIVATE" not in rights.permitted_uses
            ):
                reason = "DP638_RESEARCH_RIGHTS_NOT_CLEARED"
                store.set_statement_status(statement_id, status="HELD_NO_VERDICT", reason=reason)
                report["held_statements"] += 1
                report["verdict_reasons"][reason] = report["verdict_reasons"].get(reason, 0) + 1
                continue

            _, canonical_text = _captured_text(
                store.database_url, row, capture_meta,
                root=body_root_path or body_root(),
            )
            quote = str(row.get("quote") or "")
            try:
                quote_offset = int(row.get("quote_offset"))
            except (TypeError, ValueError) as error:
                raise ValueError("DAILY_QUOTE_OFFSET_INVALID") from error
            if not quote or quote_offset < 0 or canonical_text[
                quote_offset:quote_offset + len(quote)
            ] != quote or canonical_text.count(quote) != 1:
                raise ValueError("DAILY_QUOTE_SPAN_MISMATCH")
            report["verified_capture_bodies"] += 1
            try:
                evidence = evidence_for_statement(row)
            except EvidenceRateLimited:
                reason = "DP638_EVIDENCE_RATE_LIMITED"
                _hold_no_verdict(store, report, statement_id, reason)
                continue
            except EvidencePolicyError as error:
                code = str(error).split(":", 1)[0]
                if code.startswith("DP638_"):
                    reason = code[:160]
                elif code.startswith("EVIDENCE_"):
                    reason = f"DP638_{code}"
                else:
                    reason = "DP638_EVIDENCE_POLICY_BLOCKED"
                _hold_no_verdict(store, report, statement_id, reason)
                continue
            except urllib.error.URLError:
                reason = "DP638_EVIDENCE_NETWORK_UNAVAILABLE"
                _hold_no_verdict(store, report, statement_id, reason)
                continue
            except OSError:
                reason = "DP638_EVIDENCE_STORAGE_UNAVAILABLE"
                _hold_no_verdict(store, report, statement_id, reason)
                continue
            except ValueError as error:
                code = str(error).split(":", 1)[0]
                if not code.startswith("DP638_"):
                    raise
                reason = code[:160]
                _hold_no_verdict(store, report, statement_id, reason)
                continue
            if not evidence:
                reason = "DP638_NO_SUPPORTED_EVIDENCE_PLAN"
                _hold_no_verdict(store, report, statement_id, reason)
                continue

            capture = DailyCaptureRecord(
                id=str(capture_meta["id"]),
                content_capture_id=str(capture_meta["content_capture_id"]),
                content_id=str(capture_meta["content_id"]),
                source_id=str(capture_meta["source_id"]),
                kind=str(capture_meta["capture_kind"]),
                url=str(capture_meta["url"]),
                char_count=int(capture_meta["char_count"]),
                content_sha256=str(capture_meta["content_sha256"]),
                text_sha256=str(capture_meta["text_sha256"]),
                media_type=str(capture_meta["media_type"]),
                metadata=capture_meta.get("metadata") or {},
                source_kind=str(capture_meta["source_type"]),
            )
            guard = SourceFamilyUseGuard(
                read_current=rights_registry.read_current,
                subject=subject,
                rights_record_id=rights.id,
                policy_version=rights.policy_version,
                expected_sha256=capture.content_sha256,
                expected_media_type=capture.media_type,
            )
            outcome = persist_verdict(
                store,
                client,
                statement_id,
                capture,
                guard,
                verdict_model=verdict_model,
                evidence=evidence,
            )
            if outcome.status == "SAVED":
                report["verdicts"] += 1
                report["verdicts_saved"] += 1
            elif outcome.status in {"HELD", "HELD_UNCERTAIN"}:
                if outcome.status == "HELD_UNCERTAIN":
                    report["verdicts_saved"] += 1
                _hold_no_verdict(store, report, statement_id, outcome.reason)
            else:
                report["verdict_skipped"] += 1
        except Exception as error:
            raw_reason = str(error)
            if isinstance(error, CapturePipelineError):
                code = str(getattr(error, "code", "") or raw_reason or "BODY_READ_FAILED")
                reason = code if code.startswith(("CAPTURE_", "DAILY_")) else f"CAPTURE_{code}"
            elif isinstance(error, SourceUseBlocked):
                code = str(getattr(error, "code", "SOURCE_USE_NOT_CLEARED"))
                reason = code if code.startswith("DP638_") else f"DP638_{code}"
            else:
                reason = (
                    raw_reason[:160]
                    if raw_reason.startswith(("DP638_", "CAPTURE_", "DAILY_"))
                    else type(error).__name__
                )
            if isinstance(error, (CapturePipelineError, SourceUseBlocked)) or reason.startswith(("CAPTURE_", "DAILY_")):
                _hold_no_verdict(store, report, statement_id, reason)
            else:
                report["verdict_failures"] += 1
                report["verdict_reasons"][reason] = (
                    report["verdict_reasons"].get(reason, 0) + 1
                )
    report["verdict_candidates_considered"] = len(eligible)
    return report
