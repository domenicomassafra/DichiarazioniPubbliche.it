# Nativo cercato: quote_binding.verify_written_quote_binding, daily_statements (quote_is_complete, attribution_holds), claim_promotion (metodi media ammessi), daily_source_editor._captured_text, coverage_need — manca: un gate unico e senza scritture che dica se una dichiarazione giornaliera diventa candidata verificata (stadio 1 di #638) o resta trattenuta, con il motivo.
"""DP-638 stage 1: a verified Statement Candidate, or a HOLD with its reason.

Statement-first cycle, stage 1 of four (docs/adr/0012-statement-first-verdict-cycle.md). The gate is pure: it
receives the bytes re-read from the durable store and the text re-parsed from
them, and it never writes. A HELD decision carries no source span, so nothing
downstream can build a passage, a claim candidate, a verdict or a finding from
it. The model that found the quote certifies nothing here: hashes, exact words,
offsets, the media transcript method and the speaker are checked again in code.

``python -m dichiarazioni_pubbliche.statement_first_stage1`` reads the private
daily rows read-only and prints counts by outcome, never quotes or bodies.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from dichiarazioni_pubbliche.daily_statements import attribution_holds, quote_is_complete
from dichiarazioni_pubbliche.quote_binding import verify_written_quote_binding

STAGE1_VERSION = "dp638-stage1-verified-candidate-v1"
# The same two methods claim_promotion accepts for a media quote.
VERIFIED_TRANSCRIPT_METHODS = frozenset({"OFFICIAL_TRANSCRIPT", "HUMAN_AUDIO_VERIFIED"})
MEDIA_SOURCE_TYPES = frozenset({"youtube_channel"})
OMISSION_MARKERS = ("[…]", "[...]", "(…)", "(...)")
DATE_BASIS = "SOURCE_PUBLICATION_DATE"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _sha(value: str | bytes) -> str:
    data = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class CapturedSource:
    """What was re-read now, next to what was recorded at capture time."""

    content_sha256: str
    body: bytes
    recorded_text_sha256: str
    text: str
    capture_status: str
    rights_status: str
    hold_status: str
    is_media: bool
    transcript_method: str | None = None
    media_timecode: str | None = None


@dataclass(frozen=True)
class StatementRow:
    statement_id: str
    quote: str
    quote_offset: object
    claim_nature: str
    speaker_name: str
    statement_date: str
    source_publisher: str = ""
    source_url: str = ""
    source_title: str = ""


@dataclass(frozen=True)
class Stage1Decision:
    statement_id: str
    status: str
    reason_code: str
    coverage_need_type: str | None = None
    start_char: int = -1
    end_char: int = -1
    statement_text_sha256: str = ""
    source_sha256: str = ""
    date_basis: str = ""
    version: str = STAGE1_VERSION

    @property
    def verified(self) -> bool:
        return self.status in {"VERIFIED_FACTUAL", "VERIFIED_OPINION"}

    @property
    def claim_candidate_allowed(self) -> bool:
        """Only a verified factual statement may be split into claim candidates."""
        return self.status == "VERIFIED_FACTUAL"


def _held(row: StatementRow, code: str, need: str | None = None) -> Stage1Decision:
    return Stage1Decision(row.statement_id, "HELD", code, need)


def _source_hold(row: StatementRow, source: CapturedSource) -> Stage1Decision | None:
    recorded = str(source.content_sha256 or "").strip().lower()
    if not _SHA256.match(recorded):
        return _held(row, "SOURCE_HASH_MISSING_OR_INVALID")
    if _sha(source.body) != recorded:
        return _held(row, "SOURCE_HASH_MISMATCH")
    text_hash = str(source.recorded_text_sha256 or "").strip().lower()
    if not _SHA256.match(text_hash) or _sha(source.text) != text_hash:
        return _held(row, "SOURCE_TEXT_NOT_REPRODUCIBLE")
    if (source.capture_status, source.rights_status, source.hold_status) != (
        "CAPTURED", "CLEARED", "NONE",
    ):
        return _held(row, "SOURCE_RIGHTS_OR_STATE_BLOCKED")
    if source.is_media:
        # Automatic captions are a guess of the words, not the words.
        if source.transcript_method not in VERIFIED_TRANSCRIPT_METHODS:
            return _held(row, "MEDIA_TRANSCRIPT_NOT_VERIFIED", "ORIGINAL_MEDIA")
        if not str(source.media_timecode or "").strip():
            return _held(row, "MEDIA_TIMECODE_MISSING", "ORIGINAL_MEDIA")
    return None


def _quote_offset(row: StatementRow, text: str) -> tuple[int | None, str]:
    quote = row.quote if isinstance(row.quote, str) else ""
    if not quote.strip():
        return None, "QUOTE_EMPTY"
    if any(marker in quote for marker in OMISSION_MARKERS):
        return None, "QUOTE_NOT_CONTIGUOUS"
    first = text.find(quote)
    if first < 0:
        return None, "QUOTE_NOT_IN_SOURCE"
    offset = row.quote_offset
    if offset is None:
        if text.find(quote, first + 1) != -1:
            return None, "QUOTE_AMBIGUOUS_NO_LOCATOR"
        return first, ""
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        return None, "QUOTE_OFFSET_INVALID"
    if text[offset:offset + len(quote)] != quote:
        return None, "QUOTE_OFFSET_MISMATCH"
    return offset, ""


def evaluate(row: StatementRow, source: CapturedSource) -> Stage1Decision:
    """Decide stage 1 for one statement; every failure is a HOLD, never a guess."""
    held = _source_hold(row, source)
    if held is not None:
        return held
    offset, code = _quote_offset(row, source.text)
    if offset is None:
        return _held(row, code)
    quote = row.quote
    if not quote_is_complete(quote, source.text, offset):
        return _held(row, "QUOTE_INCOMPLETE")
    speaker = str(row.speaker_name or "").strip()
    if not speaker:
        return _held(row, "SPEAKER_MISSING", "ATTRIBUTION_GAP")
    if not attribution_holds(
        speaker, row.source_publisher, row.source_url, row.source_title, source.text, offset,
    ):
        return _held(row, "SPEAKER_NOT_BESIDE_QUOTE", "ATTRIBUTION_GAP")
    try:
        date.fromisoformat(str(row.statement_date or "")[:10])
    except ValueError:
        return _held(row, "STATEMENT_DATE_MISSING")
    if row.claim_nature not in {"FACTUAL", "OPINION"}:
        return _held(row, "CLAIM_NATURE_UNSUPPORTED")
    quote_hash = _sha(quote)
    binding = verify_written_quote_binding(
        statement_text_sha256=quote_hash, passage_text_sha256=quote_hash,
        private_text=quote, selector_type="TEXT_POSITION", start_char=offset,
        end_char=offset + len(quote), source_sha256=source.content_sha256.strip().lower(),
    )
    if not binding.verified:
        return _held(row, f"QUOTE_{binding.reason_code}")
    return Stage1Decision(
        row.statement_id, f"VERIFIED_{row.claim_nature}", "STAGE1_VERIFIED", None,
        binding.start_char, binding.end_char, quote_hash, binding.source_sha256, DATE_BASIS,
    )


def _live_decision(row: dict, store, capture_store, body_store, parser) -> Stage1Decision:
    from dichiarazioni_pubbliche.capture_pipeline import CapturePipelineError
    from dichiarazioni_pubbliche.source_watcher import FetchedBytes, MAX_DISCOVERY_RESPONSE_BYTES

    statement = StatementRow(
        str(row.get("id") or ""), row.get("quote") or "", row.get("quote_offset"),
        str(row.get("claim_nature") or ""), str(row.get("speaker_name") or ""),
        str(row.get("statement_date") or ""), str(row.get("source_publisher") or ""),
        str(row.get("source_url") or ""), str(row.get("source_title") or ""),
    )
    meta = store.read_capture_metadata(str(row.get("capture_id") or ""))
    if not meta or not meta.get("content_sha256"):
        return _held(statement, "SOURCE_CAPTURE_MISSING")
    capture = capture_store.find_capture(row.get("content_id"), meta["content_sha256"])
    if capture is None or not capture.get("body_ref"):
        return _held(statement, "SOURCE_CAPTURE_MISSING")
    try:
        body = body_store.read(capture["body_ref"], max_bytes=MAX_DISCOVERY_RESPONSE_BYTES)
    except CapturePipelineError as error:
        return _held(statement, f"SOURCE_{error.code}")
    text = ""
    if (capture.get("parser_method"), capture.get("parser_version")) == (
        parser.parser_method, parser.parser_version,
    ):
        charset = (capture.get("metadata") or {}).get("response_charset")
        parsed = parser.parse(FetchedBytes(
            body, capture["final_url"], 200, capture["media_type"], charset, len(body),
        ))
        text = parsed.canonical_text if parsed.status == "SUCCEEDED" else ""
    source = CapturedSource(
        str(capture.get("content_sha256") or ""), body, str(meta.get("text_sha256") or ""),
        text or "", str(capture.get("status") or ""), str(capture.get("rights_status") or ""),
        str(capture.get("hold_status") or ""),
        str(meta.get("source_type") or "") in MEDIA_SOURCE_TYPES,
        # The daily capture records no transcript method: unknown is not verified.
        None, None,
    )
    return evaluate(statement, source)


def main(argv: list[str] | None = None) -> int:
    from dichiarazioni_pubbliche.capture_pipeline import (
        CaptureBodyStore, CapturePipelineStore, StdlibVisibleTextParser,
    )
    from dichiarazioni_pubbliche.daily_source_editor import body_root
    from dichiarazioni_pubbliche.daily_store import DailyStore

    parser = argparse.ArgumentParser(description="DP-638 stage 1, read-only report.")
    parser.add_argument("--database-url", default=os.environ.get("DICHIARAZIONI_PUBBLICHE_DATABASE_URL"))
    parser.add_argument("--days", type=int, default=60)
    parser.add_argument("--status", default="CANDIDATE")
    parser.add_argument("--rows", action="store_true", help="also list id, status, reason")
    args = parser.parse_args(argv)
    since = (datetime.now(timezone.utc) - timedelta(days=args.days)).date().isoformat()
    store = DailyStore(args.database_url)
    capture_store = CapturePipelineStore(args.database_url)
    body_store = CaptureBodyStore.open_existing_readonly(body_root())
    text_parser = StdlibVisibleTextParser(extract_metadata=False)
    decisions = [
        _live_decision(row, store, capture_store, body_store, text_parser)
        for row in store.read_statements(since=since, status=args.status, limit=1000)
    ]
    report = {
        "version": STAGE1_VERSION, "since": since, "status_filter": args.status,
        "rows": len(decisions),
        "outcomes": dict(Counter(f"{d.status}:{d.reason_code}" for d in decisions)),
        "coverage_needs": dict(Counter(d.coverage_need_type for d in decisions
                                       if d.coverage_need_type)),
    }
    if args.rows:
        report["decisions"] = [
            {"statement_id": d.statement_id, "status": d.status, "reason": d.reason_code}
            for d in decisions
        ]
    json.dump(report, sys.stdout, ensure_ascii=False, indent=1, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
