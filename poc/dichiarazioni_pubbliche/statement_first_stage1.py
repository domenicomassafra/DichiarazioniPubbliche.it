# Nativo cercato: quote_binding.verify_written_quote_binding, daily_statements (quote_is_complete, _source_names, HISTORICAL_CITATION), daily_editor_rules.rights_current, claim_promotion (metodi media ammessi), daily_source_editor._captured_text, coverage_need — manca: un gate unico e senza scritture che dica se una dichiarazione giornaliera diventa candidata verificata (stadio 1 di #638) o resta trattenuta, con il motivo.
"""DP-638 stage 1: a verified Statement Candidate, or a HOLD with its reason.

Statement-first cycle, stage 1 of four (docs/adr/0012-statement-first-verdict-cycle.md).
The gate is pure: it receives the bytes re-read from the durable store, the text
re-parsed from them and the current rights outcome, and it never writes. A HELD
decision carries no source span, so nothing downstream can build a passage, a
claim candidate, a verdict or a finding from it. The model that found the quote
certifies nothing here; the checks are deliberately strict and fail closed, and
the editorial review before promotion stays required.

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

from dichiarazioni_pubbliche.daily_statements import (
    HISTORICAL_CITATION, _source_names, quote_is_complete,
)
from dichiarazioni_pubbliche.quote_binding import verify_written_quote_binding

STAGE1_VERSION = "dp638-stage1-verified-candidate-v2"
# The same two methods claim_promotion accepts for a media quote.
VERIFIED_TRANSCRIPT_METHODS = frozenset({"OFFICIAL_TRANSCRIPT", "HUMAN_AUDIO_VERIFIED"})
MEDIA_SOURCE_MARKERS = ("youtube", "video", "audio", "podcast", "tv", "radio")
OMISSION_MARKERS = ("[…]", "[...]", "(…)", "(...)")
DATE_BASIS = "SOURCE_PUBLICATION_DATE"
SPEAKER_WINDOW = 300
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_OPENERS = frozenset(".!?…:;«“\"'‘(—–-")
_CLOSERS = frozenset(".!?…»”\"'’)")
_BREAK = re.compile(r"[.!?…]\s+\S|\n")
_PERSON = re.compile(r"\b([A-ZÀ-Ý][a-zà-ÿ'’]+)\s+([A-ZÀ-Ý][a-zà-ÿ'’]+)\b")
_MONTHS = ("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
           "settembre", "ottobre", "novembre", "dicembre")
_DAY_MONTH = re.compile(r"\b(\d{1,2})\s+(" + "|".join(_MONTHS) + r")\b", re.IGNORECASE)
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_TIME = r"(\d{1,2}):([0-5]\d):([0-5]\d)(?:\.\d{1,3})?"
_TIMECODE = re.compile(rf"{_TIME}(?:-{_TIME})?\Z")
_OPINION = re.compile(
    r"\b(?:a mio (?:parere|avviso|giudizio)|secondo me|(?:penso|credo|ritengo|trovo|spero)"
    r" che|mi (?:sembra|pare)|sono convint[oa]|(?:il|la|i|le) più (?:bell|brutt)\w*)\b",
    re.IGNORECASE,
)


def _sha(value: str | bytes) -> str:
    data = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(data).hexdigest()


def is_media_source(source_type: str) -> bool:
    kind = str(source_type or "").casefold()
    return any(marker in kind for marker in MEDIA_SOURCE_MARKERS)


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
    captured_on: str | None
    rights_hold: str | None = "RIGHTS_NOT_CHECKED"
    transcript_method: str | None = None
    media_timecode: str | None = None
    media_speaker_verified: bool = False


@dataclass(frozen=True)
class StatementRow:
    statement_id: str
    quote: str
    quote_offset: object
    claim_nature: str
    speaker_name: str
    speaker_role: str
    statement_date: str
    source_publisher: str = ""
    source_url: str = ""
    daily_status: str = "CANDIDATE"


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


def _valid_timecode(value: str | None) -> bool:
    match = _TIMECODE.match(str(value or "").strip())
    if not match:
        return False
    parts = [int(x) for x in match.groups() if x is not None]
    start = parts[0] * 3600 + parts[1] * 60 + parts[2]
    return len(parts) == 3 or parts[3] * 3600 + parts[4] * 60 + parts[5] > start


def _source_hold(row: StatementRow, source: CapturedSource) -> Stage1Decision | None:
    media = "ORIGINAL_MEDIA" if source.is_media else None
    recorded = str(source.content_sha256 or "").strip().lower()
    if not _SHA256.match(recorded):
        return _held(row, "SOURCE_HASH_MISSING_OR_INVALID", media)
    if _sha(source.body) != recorded:
        return _held(row, "SOURCE_HASH_MISMATCH", media)
    text_hash = str(source.recorded_text_sha256 or "").strip().lower()
    if not _SHA256.match(text_hash) or _sha(source.text) != text_hash:
        return _held(row, "SOURCE_TEXT_NOT_REPRODUCIBLE", media)
    if (source.capture_status, source.rights_status, source.hold_status) != (
        "CAPTURED", "CLEARED", "NONE",
    ):
        return _held(row, "SOURCE_RIGHTS_OR_STATE_BLOCKED", media)
    if source.rights_hold:
        return _held(row, f"SOURCE_{source.rights_hold}", media)
    if source.is_media:
        # Automatic captions are a guess of the words, not the words.
        if source.transcript_method not in VERIFIED_TRANSCRIPT_METHODS:
            return _held(row, "MEDIA_TRANSCRIPT_NOT_VERIFIED", "ORIGINAL_MEDIA")
        if not _valid_timecode(source.media_timecode):
            return _held(row, "MEDIA_TIMECODE_INVALID", "ORIGINAL_MEDIA")
        if source.media_speaker_verified is not True:
            return _held(row, "MEDIA_SPEAKER_PROOF_MISSING", "ATTRIBUTION_GAP")
    return None


def _quote_span(row: StatementRow, text: str) -> tuple[int, str]:
    quote = row.quote if isinstance(row.quote, str) else ""
    if not quote.strip():
        return -1, "QUOTE_EMPTY"
    if any(marker in quote for marker in OMISSION_MARKERS):
        return -1, "QUOTE_NOT_CONTIGUOUS"
    first = text.find(quote)
    if first < 0:
        return -1, "QUOTE_NOT_IN_SOURCE"
    offset = row.quote_offset
    if offset is None:
        if text.find(quote, first + 1) != -1:
            return -1, "QUOTE_AMBIGUOUS_NO_LOCATOR"
        offset = first
    elif isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        return -1, "QUOTE_OFFSET_INVALID"
    elif text[offset:offset + len(quote)] != quote:
        return -1, "QUOTE_OFFSET_MISMATCH"
    before = text[:offset].rstrip()
    if before and before[-1] not in _OPENERS and quote[0] not in "«“\"":
        return -1, "QUOTE_START_MID_SENTENCE"
    after = text[offset + len(quote):].lstrip()
    if after and after[0] not in _CLOSERS and quote.rstrip()[-1] not in _CLOSERS:
        return -1, "QUOTE_END_MID_SENTENCE"
    if not quote_is_complete(quote, text, offset):
        return -1, "QUOTE_INCOMPLETE"
    return offset, ""


def _speaker_hold(row: StatementRow, text: str, start: int, end: int) -> str:
    """The full name is in the source, and the speaker is named beside the words."""
    tokens = [t for t in str(row.speaker_name or "").split() if len(t) > 1]
    if not tokens:
        return "SPEAKER_MISSING"
    if len(tokens) < 2:
        return "SPEAKER_NAME_INCOMPLETE"
    if " ".join(tokens).casefold() in _source_names(row.source_publisher, row.source_url):
        return "SPEAKER_IS_THE_SOURCE"
    full = re.compile(r"\b" + r"\s+".join(map(re.escape, tokens)) + r"\b", re.IGNORECASE)
    if not full.search(text):
        return "SPEAKER_NOT_IN_SOURCE"
    # Beside the words: the surname, or the role noun once the full name came first.
    marks = [re.compile(r"\b" + re.escape(tokens[-1]) + r"\b", re.IGNORECASE)]
    named_before = full.search(text[:start])
    role = [t for t in re.findall(r"\w+", str(row.speaker_role or "")) if len(t) > 3]
    if role and named_before:
        marks.append(re.compile(r"\b" + re.escape(role[0]) + r"\b", re.IGNORECASE))
    window = text[max(0, start - SPEAKER_WINDOW):start]
    following = _BREAK.split(text[end:end + SPEAKER_WINDOW], maxsplit=1)[0]
    for mark in marks:
        named = [m for m in mark.finditer(window) if not _other_name(window[:m.end()][-60:], tokens,
                                                                      tail=True)]
        gap = window[named[-1].end():] if named else ""
        if named and not _BREAK.search(gap.rstrip()) and not _other_name(gap, tokens):
            if HISTORICAL_CITATION.search(window[max(0, named[-1].start() - 120):]):
                return "SPEAKER_HISTORICAL_CITATION"
            return ""
        match = mark.search(following)
        gap = following[:match.start()] if match else ""
        if match and not _other_name(gap, tokens) and not _other_name(
            following[:match.end()][-60:], tokens, tail=True
        ):
            if HISTORICAL_CITATION.search(following):
                return "SPEAKER_HISTORICAL_CITATION"
            return ""
    return "SPEAKER_NOT_BESIDE_QUOTE"


def _other_name(gap: str, tokens: list[str], *, tail: bool = False) -> bool:
    """Another "First Last" between attribution and words (or ending the mark) breaks it."""
    own = {t.casefold() for t in tokens}
    pairs = _PERSON.findall(gap)
    if tail:  # "Luca Rossi" is not "Mario Rossi": check the name the mark closes
        last = list(_PERSON.finditer(gap))
        pairs = [last[-1].groups()] if last and last[-1].end() == len(gap) else []
    return any({a.casefold(), b.casefold()} - own for a, b in pairs)


def _date_hold(row: StatementRow, source: CapturedSource, text: str, start: int) -> str:
    try:
        said = date.fromisoformat(str(row.statement_date or "")[:10])
    except ValueError:
        return "STATEMENT_DATE_MISSING"
    try:
        captured = date.fromisoformat(str(source.captured_on or "")[:10])
    except ValueError:
        return "CAPTURE_DATE_MISSING"
    if said > captured:
        return "STATEMENT_DATE_AFTER_CAPTURE"
    lead = text[max(0, start - SPEAKER_WINDOW):start]
    breaks = list(_BREAK.finditer(lead))
    sentence = lead[breaks[-1].end() - 1:] if breaks else lead
    end = start + len(row.quote)
    sentence += " " + _BREAK.split(text[end:end + SPEAKER_WINDOW], maxsplit=1)[0]
    if any(int(year) != said.year for year in _YEAR.findall(sentence)) or any(
        (int(day), _MONTHS.index(month.casefold()) + 1) != (said.day, said.month)
        for day, month in _DAY_MONTH.findall(sentence)
    ):
        # "Nel 2019 X ha dichiarato", "il 2 gennaio": not the article date.
        return "OCCURRENCE_DATE_UNCERTAIN"
    return ""


def evaluate(row: StatementRow, source: CapturedSource) -> Stage1Decision:
    """Decide stage 1 for one statement; every failure is a HOLD, never a guess."""
    if row.daily_status != "CANDIDATE":
        return _held(row, f"DAILY_{row.daily_status or 'STATUS_MISSING'}")
    held = _source_hold(row, source)
    if held is not None:
        return held
    offset, code = _quote_span(row, source.text)
    if code:
        return _held(row, code)
    quote = row.quote
    end = offset + len(quote)
    code = _speaker_hold(row, source.text, offset, end)
    if code:
        return _held(row, code, "ATTRIBUTION_GAP")
    role = [t for t in re.findall(r"\w+", str(row.speaker_role or "")) if len(t) > 3]
    if not role:
        return _held(row, "SPEAKER_ROLE_MISSING", "ATTRIBUTION_GAP")
    if not re.search(r"\b" + re.escape(role[0]) + r"\b", source.text, re.IGNORECASE):
        return _held(row, "SPEAKER_ROLE_NOT_IN_SOURCE", "ATTRIBUTION_GAP")
    code = _date_hold(row, source, source.text, offset)
    if code:
        return _held(row, code)
    if row.claim_nature not in {"FACTUAL", "OPINION"}:
        return _held(row, "CLAIM_NATURE_UNSUPPORTED")
    if row.claim_nature == "FACTUAL" and _OPINION.search(quote):
        return _held(row, "FACTUAL_LABEL_ON_OPINION_WORDS")
    quote_hash = _sha(quote)
    binding = verify_written_quote_binding(
        statement_text_sha256=quote_hash, passage_text_sha256=quote_hash,
        private_text=quote, selector_type="TEXT_POSITION", start_char=offset,
        end_char=end, source_sha256=source.content_sha256.strip().lower(),
    )
    if not binding.verified:
        return _held(row, f"QUOTE_{binding.reason_code}")
    return Stage1Decision(
        row.statement_id, f"VERIFIED_{row.claim_nature}", "STAGE1_VERIFIED", None,
        binding.start_char, binding.end_char, quote_hash, binding.source_sha256, DATE_BASIS,
    )


def _rights_hold(meta: dict, row: dict, now: datetime) -> str | None:
    from dichiarazioni_pubbliche.daily_editor_rules import rights_current
    from dichiarazioni_pubbliche.rights_registry import PrivateRightsRegistryStore, RightsSubject

    try:
        subject = RightsSubject(str(meta.get("source_type") or ""), "URL",
                                str(row.get("source_url") or ""), content_id=row.get("content_id"))
        record = PrivateRightsRegistryStore(meta.get("_database_url")).read_current(subject)
        if record is None:
            return "RIGHTS_NOT_CURRENT"
        rights_current(record, now=now, rights_id=record.id)
        if "PARSE_TEXT" not in record.permitted_uses:
            return "RIGHTS_USE_NOT_PERMITTED"
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        reason = str(error)
        return reason[len("DP_AUTO_"):] if reason.startswith("DP_AUTO_") else "RIGHTS_UNREADABLE"
    return None


def _live_decision(row: dict, store, capture_store, body_store, parser,
                   rights=_rights_hold) -> Stage1Decision:
    from dichiarazioni_pubbliche.source_watcher import FetchedBytes, MAX_DISCOVERY_RESPONSE_BYTES

    statement = StatementRow(
        str(row.get("id") or ""), row.get("quote") or "", row.get("quote_offset"),
        str(row.get("claim_nature") or ""), str(row.get("speaker_name") or ""),
        str(row.get("speaker_role") or ""), str(row.get("statement_date") or ""),
        str(row.get("source_publisher") or ""), str(row.get("source_url") or ""),
        str(row.get("status") or ""),
    )
    if statement.daily_status != "CANDIDATE":
        return _held(statement, f"DAILY_{statement.daily_status or 'STATUS_MISSING'}")
    try:
        meta = store.read_capture_metadata(str(row.get("capture_id") or ""))
    except Exception as error:  # one unreadable row never stops the report
        return _held(statement, f"SOURCE_{type(error).__name__.upper()}")
    media = is_media_source(str((meta or {}).get("source_type") or ""))
    need = "ORIGINAL_MEDIA" if media else None
    if not meta or not meta.get("content_sha256"):
        return _held(statement, "SOURCE_CAPTURE_MISSING", need)
    try:
        capture = capture_store.find_capture(row.get("content_id"), meta["content_sha256"])
        if capture is None or not capture.get("body_ref"):
            return _held(statement, "SOURCE_CAPTURE_MISSING", need)
        body = body_store.read(capture["body_ref"], max_bytes=MAX_DISCOVERY_RESPONSE_BYTES)
        text = ""
        if (capture.get("parser_method"), capture.get("parser_version")) == (
            parser.parser_method, parser.parser_version,
        ):
            charset = (capture.get("metadata") or {}).get("response_charset")
            parsed = parser.parse(FetchedBytes(
                body, capture["final_url"], 200, capture["media_type"], charset, len(body),
            ))
            text = parsed.canonical_text if parsed.status == "SUCCEEDED" else ""
    except Exception as error:  # one unreadable body never stops the report
        code = getattr(error, "code", None) or type(error).__name__.upper()
        return _held(statement, f"SOURCE_{code}", need)
    source = CapturedSource(
        str(capture.get("content_sha256") or ""), body, str(meta.get("text_sha256") or ""),
        text or "", str(capture.get("status") or ""), str(capture.get("rights_status") or ""),
        str(capture.get("hold_status") or ""), media, str(meta.get("fetched_at") or "")[:10],
        rights(meta, row, datetime.now(timezone.utc)),
        # The daily capture records no transcript method: unknown is not verified.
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
    parser.add_argument("--rows", action="store_true", help="also list id, status, reason, need")
    args = parser.parse_args(argv)
    since = (datetime.now(timezone.utc) - timedelta(days=args.days)).date().isoformat()
    store = DailyStore(args.database_url)
    capture_store = CapturePipelineStore(args.database_url)
    body_store = CaptureBodyStore.open_existing_readonly(body_root())
    text_parser = StdlibVisibleTextParser(extract_metadata=False)

    def rights(meta, row, now):
        return _rights_hold({**meta, "_database_url": args.database_url}, row, now)

    decisions = [
        _live_decision(row, store, capture_store, body_store, text_parser, rights)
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
            {"statement_id": d.statement_id, "status": d.status, "reason": d.reason_code,
             "coverage_need": d.coverage_need_type}
            for d in decisions
        ]
    json.dump(report, sys.stdout, ensure_ascii=False, indent=1, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
