"""Discover daily sources and read text from an authorized durable capture."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Iterable
from zoneinfo import ZoneInfo

from dichiarazioni_pubbliche.capture_pipeline import (
    CaptureBodyStore,
    CapturePipelineStore,
    ParserAdapter,
    StdlibVisibleTextParser,
)
from dichiarazioni_pubbliche.daily_config import DailyConfig, SourceSpec
from dichiarazioni_pubbliche.daily_store import DailyCaptureRecord, DailyStore
from dichiarazioni_pubbliche.daily_store_contracts import candidate_use
from dichiarazioni_pubbliche.private_capture_rights import SourceFamilyUseGuard
from dichiarazioni_pubbliche.source_adapters import DiscoveredContent, discover_source
from dichiarazioni_pubbliche.source_watcher import FetchedBytes, MAX_DISCOVERY_RESPONSE_BYTES


@dataclass(frozen=True)
class DiscoveredItem:
    source: SourceSpec
    content: DiscoveredContent

    @property
    def published_day(self) -> str:
        value = (self.content.published_at or "").strip()
        if not value:
            raise ValueError("DAILY_ITEM_PUBLICATION_DATE_REQUIRED")
        try:
            published = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if published.tzinfo is not None:
                published = published.astimezone(ZoneInfo("Europe/Rome"))
            return published.date().isoformat()
        except ValueError:
            raise ValueError("DAILY_ITEM_PUBLICATION_DATE_REQUIRED")


def discover(
    config: DailyConfig,
    *,
    fetcher: Callable[[str], str] | None = None,
    skip_sources: Iterable[str] = (),
) -> tuple[list[DiscoveredItem], list[dict[str, str]]]:
    skipped = set(skip_sources)
    cap = config.limit("max_items_per_source", 3)
    items: list[DiscoveredItem] = []
    failures: list[dict[str, str]] = []
    for source in config.sources:
        if source.id in skipped:
            continue
        try:
            discovered = discover_source(
                source.adapter_payload(),
                limit=max(min(source.max_items, cap), 1),
                fetcher=fetcher,
            )
        except Exception as exc:  # a single broken feed never stops the run
            failures.append({"source_id": source.id, "error": type(exc).__name__})
            continue
        for content in discovered:
            items.append(DiscoveredItem(source=source, content=content))
    items.sort(key=lambda row: row.content.published_at or "", reverse=True)
    limit = config.limit("max_items_per_run", 20)
    return items[:limit], failures


def load_capture(
    daily_store: DailyStore,
    capture_store: CapturePipelineStore,
    body_store: CaptureBodyStore,
    source_use_guard: SourceFamilyUseGuard,
    *,
    content_id: str,
    item: DiscoveredItem,
    content_sha256: str,
    parser: ParserAdapter | None = None,
) -> tuple[DailyCaptureRecord, str]:
    capture = capture_store.find_capture(content_id, content_sha256)
    if (
        capture is None
        or capture["content_id"] != content_id
        or capture["final_url"] != item.content.canonical_url
        or capture["content_sha256"] != content_sha256
        or capture["status"] != "CAPTURED"
        or capture["rights_status"] != "CLEARED"
        or capture["hold_status"] != "NONE"
        or capture["retention_class"] not in {"DURABLE_PRIVATE", "DURABLE_PROVENANCE"}
        or capture["body_purged_at"] is not None
        or not capture["body_ref"]
    ):
        raise ValueError("DAILY_CAPTURE_NOT_AVAILABLE")
    url = capture["final_url"]
    media_type = capture["media_type"]
    charset = (capture.get("metadata") or {}).get("response_charset")
    parser = parser or StdlibVisibleTextParser(extract_metadata=False)
    if (
        (capture["parser_method"], capture["parser_version"])
        != (parser.parser_method, parser.parser_version)
        or (charset is not None and not isinstance(charset, str))
    ):
        raise ValueError("DAILY_CAPTURE_UNSUPPORTED_PARSER")
    source_use_guard.bind_capture(content_id=content_id, url=url)
    source_use_guard.bind_fetched(final_url=url)
    pins = {"content_sha256": content_sha256, "media_type": media_type}
    source_use_guard.require("PARSE_TEXT", **pins)
    raw = body_store.read(
        capture["body_ref"], expected_sha256=content_sha256,
        max_bytes=MAX_DISCOVERY_RESPONSE_BYTES,
    )
    result = parser.parse(FetchedBytes(raw, url, 200, media_type, charset, len(raw)))
    if result.status != "SUCCEEDED" or not result.canonical_text:
        raise ValueError("DAILY_CAPTURE_PARSE_FAILED")
    if capture != capture_store.find_capture(content_id, content_sha256):
        raise ValueError("DAILY_CAPTURE_CHANGED")
    source_use_guard.require("PARSE_TEXT", **pins)
    text = result.canonical_text
    record = DailyCaptureRecord(
        id=capture["id"], content_capture_id=capture["id"], content_id=content_id,
        source_id=item.source.id, kind="article", url=url, char_count=len(text),
        content_sha256=content_sha256, text_sha256=hashlib.sha256(text.encode()).hexdigest(),
        media_type=media_type, source_kind=item.source.kind,
    )
    if not daily_store.save_capture(record, captured_text=text, source_use_guard=source_use_guard):
        current = daily_store.read_capture_metadata(record.id)
        fields = ("content_id", "content_capture_id", "source_id", "url", "content_sha256", "text_sha256")
        if (
            any(current.get(field) != getattr(record, field) for field in fields)
            or (
                candidate_use(record.source_kind) == "PARSE_TEXT"
                and str(current.get("source_type")).lower() != record.source_kind
            )
        ):
            raise ValueError("DAILY_CAPTURE_NOT_LINKED")
    return record, text
