"""Extract exact candidate quotes into the private daily store."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Protocol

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
- quote: copia un frammento contiguo del TESTO qui sopra, parola per parola, senza aggiungere punteggiatura o virgolette. Se il TESTO non ha punteggiatura, non aggiungerla.
- speaker: nome e cognome della persona che pronuncia la frase, prese dal TESTO o dal titolo. Se nel testo non e' chiaro chi parla, scrivi "".
- speaker_role: ruolo o carica se il testo lo dice, altrimenti "".
- moment: per un video/audio il minuto nel formato mm:ss; per un articolo il numero di paragrafo, per esempio "par. 3".
- topic: 2-5 parole, il tema della dichiarazione.
- nature: "FACTUAL" se afferma un fatto controllabile; "OPINION" se e' un giudizio, un'opinione o una promessa.
- Salta saluti, conduzione, pubblicita' e frasi senza un contenuto.
"""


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
        statements.append(
            ExtractedStatement(
                quote=quote,
                speaker=bounded_text(row.get("speaker"), 120).strip(),
                speaker_role=bounded_text(row.get("speaker_role"), 160).strip(),
                moment=bounded_text(row.get("moment"), 40).strip(),
                topic=bounded_text(row.get("topic"), 120).strip(),
                nature=nature,
            )
        )
    return statements[:limit]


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
