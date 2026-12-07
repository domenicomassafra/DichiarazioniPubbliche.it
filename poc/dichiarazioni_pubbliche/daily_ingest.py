"""DP-638 daily feed intake: discovery to stored candidate quotes.

One item at a time: source and content row, ingestion-relevance authority,
private rights record for the owner decision of 4 December 2026, durable
capture, then exact-quote extraction through the loopback model gateway.
Publication stays with dp-auto in daily_source_editor.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from dichiarazioni_pubbliche.capture_authorization import private_capture_rights_guard
from dichiarazioni_pubbliche.capture_pipeline import (
    CaptureBodyStore, CapturePipelineStore, StdlibVisibleTextParser, capture_content,
)
from dichiarazioni_pubbliche.corpus_repository import deterministic_corpus_id
from dichiarazioni_pubbliche.daily_capture import DiscoveredItem, load_capture
from dichiarazioni_pubbliche.daily_store import DailyStore
from dichiarazioni_pubbliche.daily_statements import ModelClient, persist_statements
from dichiarazioni_pubbliche.ingestion_relevance import (
    append_ingestion_relevance_authority, replay_current_ingestion_relevance,
)
from dichiarazioni_pubbliche.private_capture_rights import (
    SourceFamilyUseGuard, SourceUseBlocked,
)
from dichiarazioni_pubbliche.rights_registry import (
    PrivateRightsRegistryStore, RightsSubject,
)

POLICY = "dp638-public-feed-owner-20261204"
REVIEWER = "agent:dp638-daily-machine"
RECEIPT = "owner-decision:20261204:dp638-public-feeds"
RELEVANCE_REASON = "DOCUMENTED_PUBLIC_ACTIVITY"
USES = (
    "FETCH", "STORE_BODY", "PARSE_TEXT", "EXTRACT_CANDIDATES",
    "RESEARCH_CAPTURE_PRIVATE", "LINK_PUBLIC", "QUOTATION_EXCERPT_PUBLIC",
)
ATTRIBUTION = ("SOURCE_LINK", "AUTHOR_NAME", "PUBLICATION_DATE")
RIGHTS_VALID_DAYS = 365


@dataclass
class IngestOutcome:
    status: str
    content_id: str = ""
    capture_id: str = ""
    rights_id: str = ""
    statements: list = field(default_factory=list)
    reason: str = ""
    held_statements: int = 0


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def content_identifier(source_id: str, external_id: str) -> str:
    return deterministic_corpus_id("content", source_id, external_id)


def ensure_source(store: DailyStore, item: DiscoveredItem) -> None:
    source = item.source
    store.run(
        """
        INSERT INTO source (id, canonical_name, source_type, canonical_url,
                            language, country_code, metadata)
        VALUES (:'id', :'name', :'kind', :'url', 'it', 'IT', :'metadata'::jsonb)
        ON CONFLICT (id) DO UPDATE SET
            canonical_name = EXCLUDED.canonical_name,
            source_type = EXCLUDED.source_type,
            canonical_url = EXCLUDED.canonical_url,
            metadata = source.metadata || EXCLUDED.metadata,
            updated_at = now();
        """,
        id=source.id,
        name=source.name,
        kind=source.kind,
        url=source.discovery_url,
        metadata=json.dumps({"dp638": {"publisher": source.publisher}}, ensure_ascii=False),
    )


def ensure_content(store: DailyStore, item: DiscoveredItem, content_id: str) -> None:
    content = item.content
    store.run(
        """
        INSERT INTO content_item (id, source_id, source_external_id, canonical_url,
                                  title, description, language, published_at,
                                  duration_ms, rights_status, metadata)
        VALUES (:'id', :'source_id', :'external_id', :'url', :'title',
                NULLIF(:'description',''), 'it', NULLIF(:'published_at','')::timestamptz,
                NULLIF(:'duration','')::bigint, 'CLEARED', :'metadata'::jsonb)
        ON CONFLICT (id) DO UPDATE SET
            canonical_url = EXCLUDED.canonical_url,
            title = COALESCE(NULLIF(EXCLUDED.title,''), content_item.title),
            published_at = COALESCE(content_item.published_at, EXCLUDED.published_at),
            rights_status = 'CLEARED',
            metadata = content_item.metadata || EXCLUDED.metadata;
        """,
        id=content_id,
        source_id=item.source.id,
        external_id=content.external_id,
        url=content.canonical_url,
        title=content.title,
        description=content.description or "",
        published_at=content.published_at or "",
        duration=str(content.duration_seconds) if content.duration_seconds else "",
        metadata=json.dumps({
            "dp638": {"source_kind": item.source.kind, "publisher": item.source.publisher},
        }, ensure_ascii=False),
    )


def ensure_relevance(store: DailyStore, item: DiscoveredItem, content_id: str, now: datetime) -> None:
    replay = replay_current_ingestion_relevance(
        store.run, content_ref=content_id, canonical_url=item.content.canonical_url,
    )
    if replay.allowed:
        return
    if replay.blocker != "INGESTION_RELEVANCE_MISSING":
        raise ValueError(f"DP638_RELEVANCE_{replay.blocker}")
    append_ingestion_relevance_authority(
        store.run, content_ref=content_id, canonical_url=item.content.canonical_url,
        relevance_reason=RELEVANCE_REASON, reviewer_ref=REVIEWER,
        audit_ref=f"dp638:daily-feed:{item.source.id}",
        reviewed_at=now.isoformat(),
    )


def ensure_rights(
    registry: PrivateRightsRegistryStore, item: DiscoveredItem, content_id: str, now: datetime,
):
    subject = RightsSubject(
        item.source.kind, "URL", item.content.canonical_url, content_id=content_id,
    )
    current = registry.read_current(subject)
    if (
        current is not None and current.rights_status == "CLEARED"
        and current.policy_version == POLICY
        and set(USES) <= set(current.permitted_uses)
        and (current.expires_at is None or datetime.fromisoformat(current.expires_at) > now)
    ):
        return current
    return registry.record_rights(
        subject=subject,
        policy_version=POLICY,
        rights_status="CLEARED",
        rights_receipt_ref=RECEIPT,
        permitted_uses=USES,
        attribution_requirements=ATTRIBUTION,
        reviewed_at=now.isoformat(),
        expires_at=(now + timedelta(days=RIGHTS_VALID_DAYS)).isoformat(),
        reviewer_ref=REVIEWER,
        supersedes_record_id=current.id if current is not None else None,
    )


def capture_item(
    store: DailyStore, capture_store: CapturePipelineStore, body_store: CaptureBodyStore,
    registry: PrivateRightsRegistryStore, item: DiscoveredItem, content_id: str,
    record, now: datetime, fetcher=None,
):
    subject = RightsSubject(
        item.source.kind, "URL", item.content.canonical_url, content_id=content_id,
    )
    guard = private_capture_rights_guard(
        read_current=registry.read_current, rights_record_id=record.id,
        content_id=content_id, canonical_url=item.content.canonical_url,
        source_family=item.source.kind,
        read_content_state=capture_store.read_operator_capture_content_state,
    )
    use_guard = SourceFamilyUseGuard(
        read_current=registry.read_current, subject=subject, rights_record_id=record.id,
        policy_version=POLICY,
    )
    options = {} if fetcher is None else {"fetcher": fetcher}
    receipt = capture_content(
        content_id=content_id, url=item.content.canonical_url, store=capture_store,
        body_store=body_store, retention_class="DURABLE_PRIVATE",
        rights_status="CLEARED", actor_ref="dp638-daily-machine",
        observed_at=now.isoformat(), rights_guard=guard, source_use_guard=use_guard,
        **options,
    )
    capture, text = load_capture(
        store, capture_store, body_store, use_guard, content_id=content_id,
        item=item, content_sha256=receipt.content_sha256,
    )
    return capture, text, use_guard


def ingest_item(
    *, store: DailyStore, capture_store: CapturePipelineStore,
    body_store: CaptureBodyStore, registry: PrivateRightsRegistryStore,
    daily_store: DailyStore, client: ModelClient, model: str, item: DiscoveredItem,
    limit: int, now: datetime | None = None, fetcher=None,
) -> IngestOutcome:
    moment = now or utc_now()
    content_id = content_identifier(item.source.id, item.content.external_id)
    try:
        ensure_source(store, item)
        ensure_content(store, item, content_id)
        ensure_relevance(store, item, content_id, moment)
        record = ensure_rights(registry, item, content_id, moment)
    except (OSError, RuntimeError, ValueError) as error:
        return IngestOutcome("SKIPPED", content_id=content_id, reason=str(error)[:160])
    try:
        capture, text, use_guard = capture_item(
            store, capture_store, body_store, registry, item, content_id, record,
            moment, fetcher,
        )
    except (OSError, RuntimeError, ValueError, SourceUseBlocked) as error:
        return IngestOutcome(
            "CAPTURE_REFUSED", content_id=content_id, rights_id=record.id,
            reason=str(error)[:160],
        )
    try:
        persist_statements(
            daily_store, client, model, capture, text, item, use_guard, limit=limit,
        )
    except (OSError, RuntimeError, ValueError) as error:
        return IngestOutcome(
            "EXTRACTION_REFUSED", content_id=content_id, capture_id=capture.id,
            rights_id=record.id, reason=str(error)[:160],
        )
    stored = daily_store.read_statements(since=item.published_day, status=None, limit=200)
    mine = [
        row for row in stored
        if row.get("capture_id") == capture.id and row.get("status") == "CANDIDATE"
    ]
    return IngestOutcome(
        "EXTRACTED", content_id=content_id, capture_id=capture.id,
        rights_id=record.id, statements=mine,
        held_statements=sum(row.get("capture_id") == capture.id
                            and str(row.get("status", "")).startswith("HELD_") for row in stored),
    )
