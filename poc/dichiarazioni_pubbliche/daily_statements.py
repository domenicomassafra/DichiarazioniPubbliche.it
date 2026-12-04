"""Extract exact candidate quotes into the private daily store."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol
from urllib.parse import urlsplit

from dichiarazioni_pubbliche.daily_capture import DiscoveredItem
from dichiarazioni_pubbliche.daily_store import DailyCaptureRecord, DailyStore
from dichiarazioni_pubbliche.daily_store_contracts import candidate_use
from dichiarazioni_pubbliche.private_capture_rights import SourceFamilyUseGuard


class ModelReply(Protocol):
    @property
    def text(self) -> str: ...


class ModelClient(Protocol):
    def complete(
        self, model: str, messages: list[dict[str, str]], *,
        operation: str, max_tokens: int,
    ) -> ModelReply: ...


def bounded_text(value: object, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


def parse_model_json(value: str) -> dict:
    payload = json.loads(value)
    if not isinstance(payload, dict) or not payload:
        raise ValueError("DAILY_MODEL_RESPONSE_INVALID")
    return payload


STATEMENT_SYSTEM_PROMPT = (
    "Sei un estrattore di dichiarazioni pubbliche. Riporti solo frasi che una "
    "persona identificabile ha effettivamente pronunciato o scritto nel testo "
    "fornito. Non parafrasi, non completi, non correggi, non inventi. "
    "Rispondi esclusivamente con JSON valido."
)

STATEMENT_USER_TEMPLATE = """FONTE: {publisher} - {title}
URL: {url}
DATA: {published}

TESTO:
\"\"\"
{text}
\"\"\"

Estrai al massimo {limit} dichiarazioni. Rispondi con questo JSON:
{{"statements":[{{"quote":"...","speaker":"...","speaker_role":"...","moment":"...","topic":"...","nature":"FACTUAL"}}]}}

Regole vincolanti:
- quote: copia un frammento contiguo del TESTO qui sopra, parola per parola, senza aggiungere punteggiatura o virgolette. Se il TESTO non ha punteggiatura, non aggiungerla. Al massimo 400 caratteri.
- speaker: nome e cognome della persona che pronuncia la frase, prese dal TESTO o dal titolo. Se nel testo non e' chiaro chi parla, scrivi "".
- speaker_role: ruolo o carica se il testo lo dice, altrimenti "".
- moment: per un video/audio il minuto nel formato mm:ss; per un articolo il numero di paragrafo, per esempio "par. 3".
- topic: 2-5 parole, il tema della dichiarazione.
- nature: "FACTUAL" se afferma un fatto controllabile; "OPINION" se e' un giudizio, un'opinione o una promessa.
- Salta saluti, conduzione, pubblicita' e frasi senza un contenuto.
- Non citare la redazione, l'editore, l'agenzia o il giornalista come persona che dichiara, se il testo non gli attribuisce un'affermazione tra virgolette.
"""


PUBLISHER_FREE_LABELS = frozenset({"www", "com", "it", "net", "org", "eu"})
ATTRIBUTION_WINDOW = 900
PUBLIC_SUFFIX = (".it", ".com", ".net", ".org", ".eu", ".news", ".info", ".tv")
# A letter, a book or a dead author is not a statement made today.
HISTORICAL_CITATION = re.compile(
    r"\b(?:scrive(?:va)?|cit(?:a|o|ava|ato)|diceva|sosteneva|aveva (?:detto|scritto)"
    r"|nel (?:suo|loro) (?:libro|saggio|volume)|nell['’]?(?:opera|lettera|saggio)"
    r"|in una lettera)\b"
)
HISTORICAL_YEAR = re.compile(r"\b(?:1\d{3}|19[0-8]\d)\b")
# A fragment that stops mid-word or on a spoken filler is not a statement.
FILLER_ENDINGS = frozenset({
    "ecco", "cioè", "cioe", "allora", "quindi", "praticamente", "insomma",
    "vabbè", "vabbe", "beh", "mah", "appunto", "ok", "no", "sì", "si",
    # a quote that stops on one of these was cut mid-sentence
    "per", "di", "a", "con", "su", "tra", "fra", "che", "e", "o", "ma", "se",
    "il", "lo", "la", "i", "gli", "le", "un", "uno", "una", "del", "della",
    "dei", "delle", "al", "alla", "nel", "nella", "come", "perché", "perche",
})
MIN_QUOTE_WORDS = 6


def _normalized(value: object) -> str:
    return " ".join(value.split()).casefold() if isinstance(value, str) else ""


def _source_names(publisher: str, url: str) -> set[str]:
    """The outlet itself is never the person who speaks."""
    names = {_normalized(publisher)}
    host = urlsplit(url).hostname or ""
    if host.startswith("www."):
        host = host[4:]
    for suffix in PUBLIC_SUFFIX:
        if host.endswith(suffix):
            host = host[: -len(suffix)]
            break
    names.update(_normalized(label) for label in host.split("."))
    return {name for name in names if name and name not in PUBLISHER_FREE_LABELS}


def quote_is_complete(quote: str, text: str, offset: int) -> bool:
    if len(quote.split()) < MIN_QUOTE_WORDS:
        return False
    following = text[offset + len(quote): offset + len(quote) + 1]
    if following and (following.isalnum() or following in "'’"):
        return False
    last = quote.split()[-1].strip(".,;:!?»”\"'’").casefold()
    return last not in FILLER_ENDINGS


def attribution_holds(
    speaker: str, publisher: str, url: str, title: str, text: str, offset: int,
) -> bool:
    """A deterministic check that the named person is in the text near the quote.

    A quote whose speaker is the outlet, or whose surname never appears beside
    the words, keeps the words but loses the name: it stays private.
    """
    name = _normalized(speaker)
    if not name or name in _source_names(publisher, url):
        return False
    tokens = [token for token in name.split() if len(token) > 2]
    if not tokens:
        return False
    window = _normalized(text[max(0, offset - ATTRIBUTION_WINDOW): offset]).replace("’", "'")
    surname = tokens[-1]
    position = window.rfind(surname)
    if position < 0:
        return surname in _normalized(title)
    lead_in = window[max(0, position - 120):position]
    if HISTORICAL_CITATION.search(lead_in) or HISTORICAL_YEAR.search(lead_in):
        return False
    return True


@dataclass(frozen=True)
class ExtractedStatement:
    quote: str
    speaker: str
    speaker_role: str
    moment: str
    topic: str
    nature: str


def extract_statements(
    client: ModelClient,
    model: str,
    captured_text: str,
    item: DiscoveredItem,
    *,
    limit: int = 8,
    max_chars: int = 24000,
) -> list[ExtractedStatement]:
    text = captured_text[:max_chars]
    messages = [
        {"role": "system", "content": STATEMENT_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": STATEMENT_USER_TEMPLATE.format(
                publisher=item.source.publisher,
                title=item.content.title,
                url=item.content.canonical_url,
                published=item.content.published_at or item.published_day,
                text=text,
                limit=limit,
            ),
        },
    ]
    reply = client.complete(model, messages, operation="STATEMENT_EXTRACTION", max_tokens=6000)
    payload = parse_model_json(reply.text)
    rows = payload.get("statements") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    statements: list[ExtractedStatement] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        quote = row.get("quote")
        nature = row.get("nature")
        if (
            not isinstance(quote, str) or not quote or len(quote) > 1200
            or quote not in text or nature not in {"FACTUAL", "OPINION"}
        ):
            continue
        offset = text.index(quote)
        if not quote_is_complete(quote, text, offset):
            continue
        speaker = bounded_text(row.get("speaker"), 120).strip()
        if speaker and not attribution_holds(
            speaker, item.source.publisher, item.content.canonical_url,
            item.content.title, text, offset,
        ):
            speaker = ""
        statements.append(
            ExtractedStatement(
                quote=quote,
                speaker=speaker,
                speaker_role=bounded_text(row.get("speaker_role"), 160).strip(),
                moment=bounded_text(row.get("moment"), 40).strip(),
                topic=bounded_text(row.get("topic"), 120).strip(),
                nature=nature,
            )
        )
    return statements[:limit]


def _without_stored_duplicates(
    store: DailyStore, statements: list[ExtractedStatement], day: str,
) -> list[ExtractedStatement]:
    """The same sentence of the same person is one statement, on any day."""
    try:
        since = (date.fromisoformat(day) - timedelta(days=60)).isoformat()
        stored = store.read_statements(since=since, limit=1000)
    except (OSError, RuntimeError, ValueError):
        return statements
    if not isinstance(stored, list):
        return statements
    seen: dict[str, list[str]] = {}
    for row in stored:
        seen.setdefault(
            " ".join(row.get("speaker_name", "").split()).casefold(), []
        ).append(" ".join(row.get("quote", "").split()))
    fresh: list[ExtractedStatement] = []
    for statement in statements:
        speaker = " ".join(statement.speaker.split()).casefold()
        quote = " ".join(statement.quote.split())
        # The same sentence read twice at two offsets is still one statement.
        if any(quote in known or known in quote for known in seen.get(speaker, [])):
            continue
        fresh.append(statement)
        seen.setdefault(speaker, []).append(quote)
    return fresh


def persist_statements(
    store: DailyStore,
    client: ModelClient,
    model: str,
    capture: DailyCaptureRecord,
    captured_text: str,
    item: DiscoveredItem,
    source_use_guard: SourceFamilyUseGuard,
    *,
    limit: int,
) -> list[tuple[str, ExtractedStatement]]:
    if (
        item.source.id != capture.source_id or item.content.canonical_url != capture.url
        or hashlib.sha256(captured_text.encode()).hexdigest() != capture.text_sha256
    ):
        raise ValueError("DAILY_STATEMENT_SOURCE_MISMATCH")
    day = item.published_day
    source_use_guard.bind_capture(content_id=capture.content_id, url=capture.url)
    source_use_guard.require(
        candidate_use(capture.source_kind), content_sha256=capture.content_sha256,
        media_type=capture.media_type,
    )
    statements = extract_statements(client, model, captured_text, item, limit=limit)
    statements = _without_stored_duplicates(store, statements, day)
    factual_candidates = []
    seen_ids = set()
    for statement in statements:
        offset = captured_text.index(statement.quote)
        if captured_text.find(statement.quote, offset + 1) != -1:
            continue
        identity = "\0".join((capture.id, str(offset), statement.quote))
        statement_id = "statement:" + hashlib.sha256(identity.encode()).hexdigest()[:32]
        if statement_id in seen_ids:
            continue
        seen_ids.add(statement_id)
        paragraph = captured_text[:offset].count("\n\n") + 1
        status = "CANDIDATE" if statement.speaker else "HELD_NO_SPEAKER"
        store.save_statement(
            {
                "id": statement_id, "capture_id": capture.id, "content_id": capture.content_id,
                "source_id": capture.source_id, "source_url": capture.url,
                "source_title": item.content.title, "source_publisher": item.source.publisher,
                "source_published_at": item.content.published_at, "statement_date": day,
                "quote": statement.quote, "quote_offset": offset,
                "moment_label": f"par. {paragraph}",
                "speaker_name": statement.speaker, "speaker_role": statement.speaker_role,
                "claim_nature": statement.nature, "status": status,
                "status_reason": "" if statement.speaker else "SPEAKER_MISSING",
                "extraction_model": model, "topic": statement.topic,
            },
            capture=capture, captured_text=captured_text, source_use_guard=source_use_guard,
        )
        current = store.read_statement(statement_id)
        if (
            current.get("status") == "CANDIDATE" and current.get("claim_nature") == "FACTUAL"
            and current.get("speaker_name") == statement.speaker and current.get("verdict") is None
        ):
            factual_candidates.append((statement_id, statement))
    return factual_candidates
