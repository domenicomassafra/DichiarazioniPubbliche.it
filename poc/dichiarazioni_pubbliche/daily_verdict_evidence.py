"""Acquire bounded official evidence for the factual claims with a known plan."""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from dichiarazioni_pubbliche.daily_editor_rules import valid_cross_publisher_official_evidence
from dichiarazioni_pubbliche.daily_statements import bounded_text
from dichiarazioni_pubbliche.evidence_query import compile_official_query_bundle
from dichiarazioni_pubbliche.evidence_runtime import SafeEvidenceFetcher

_ITALY_SEA_ARRIVALS_MARKERS = ("sbarchi", "80 per cento", "2023")
_ITALY_SEA_ARRIVALS_DATE_START = "2026-12-01"
_ITALY_SEA_ARRIVALS_DATE_END = "2026-12-31"


def _compact_evidence(
    request: Any,
    result: Any,
    excerpt: Mapping[str, Any],
    *,
    independence_group: str,
) -> dict[str, Any]:
    receipt = result.receipt
    digest = str(receipt.content_sha256 or "")
    if not receipt.authoritative or not digest or not receipt.final_url:
        raise ValueError("DP638_OFFICIAL_EVIDENCE_NOT_AUTHORITATIVE")
    return {
        "id": "evidence:" + hashlib.sha256(
            f"{receipt.final_url}|{digest}".encode("utf-8")
        ).hexdigest()[:32],
        "source_id": receipt.source_id,
        "url": receipt.final_url,
        "publisher": receipt.publisher,
        "evidence_class": receipt.evidence_class,
        "authoritative": bool(receipt.authoritative),
        "independence_group": independence_group,
        "data_basis_note": str(excerpt.get("data_basis_note") or ""),
        "content_sha256": digest,
        "fetched_at": receipt.fetched_at,
        "http_status": receipt.http_status,
        "content_type": receipt.content_type,
        "retrieval_method": request.retrieval_method,
        "excerpt": json.dumps(excerpt, ensure_ascii=False, sort_keys=True),
    }


def _pdf_page_text(result: Any, *, page: int = 1, max_bytes: int = 1_000_000) -> str:
    """Extract one bounded public-evidence PDF page without shell interpolation."""
    body = result.body_path.read_bytes()
    if len(body) > max_bytes or not body.startswith(b"%PDF-"):
        raise ValueError("DP638_EVIDENCE_PDF_INVALID")
    try:
        completed = subprocess.run(
            ["pdftotext", "-layout", "-f", str(page), "-l", str(page), "-", "-"],
            input=body,
            capture_output=True,
            timeout=12,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as error:
        raise ValueError("DP638_EVIDENCE_PDF_TEXT_UNAVAILABLE") from error
    if completed.returncode != 0 or not completed.stdout:
        raise ValueError("DP638_EVIDENCE_PDF_TEXT_FAILED")
    text = completed.stdout.decode("utf-8", errors="replace")
    if not text.strip() or len(text) > 40_000:
        raise ValueError("DP638_EVIDENCE_PDF_TEXT_INVALID")
    return text


def _required_pdf_excerpt(text: str, markers: Sequence[str]) -> str:
    lines = [line.rstrip() for line in text.splitlines()]
    selected: list[str] = []
    for marker in markers:
        match = next(
            (index for index, line in enumerate(lines) if marker.casefold() in line.casefold()),
            None,
        )
        if match is None:
            raise ValueError("DP638_EVIDENCE_EXPECTED_VALUE_MISSING")
        selected.extend(lines[max(0, match - 2):min(len(lines), match + 3)])
    excerpt = "\n".join(dict.fromkeys(line.strip() for line in selected if line.strip()))
    if not excerpt:
        raise ValueError("DP638_EVIDENCE_EXCERPT_EMPTY")
    return bounded_text(excerpt, 1800)


def _italy_sea_arrivals_evidence(statement_date: str) -> list[dict[str, Any]]:
    try:
        parsed_date = date.fromisoformat(statement_date)
    except ValueError as error:
        raise ValueError("DP638_STATEMENT_DATE_INVALID") from error
    if not _ITALY_SEA_ARRIVALS_DATE_START <= parsed_date.isoformat() <= _ITALY_SEA_ARRIVALS_DATE_END:
        raise ValueError("DP638_ITALY_SEA_ARRIVALS_TEMPLATE_OUT_OF_DATE")

    fetcher = SafeEvidenceFetcher()
    requests = compile_official_query_bundle(
        "ministero-interno",
        "ITALY_SEA_ARRIVALS_2026",
        {"statement_date": parsed_date.isoformat()},
    )
    evidence: list[dict[str, Any]] = []
    expected = {
        "MINISTERO_ITALY_ARRIVALS_2023_NOVEMBER": {
            "markers": ("152.272", "30 novembre 2023"),
            "document": "Ministero dell'Interno — Cruscotto statistico al 30 novembre 2023",
            "period": "2023-01-01/2023-11-30",
            "arrivals": 152272,
            "independence_group": "italy-sea-arrivals-ministero-interno",
            "data_basis_note": "Primary Ministry of Interior statistical dashboard.",
        },
        "MINISTERO_ITALY_ARRIVALS_2026_NOVEMBER": {
            "markers": ("29.170", "30 novembre 2026"),
            "document": "Ministero dell'Interno — Cruscotto statistico al 30 novembre 2026",
            "period": "2026-01-01/2026-11-30",
            "arrivals": 29170,
            "independence_group": "italy-sea-arrivals-ministero-interno",
            "data_basis_note": "Primary Ministry of Interior statistical dashboard; same publisher and provenance group as the 2023 comparison.",
        },
        "UNHCR_ITALY_ARRIVALS_2026_OCTOBER": {
            "markers": ("26,808", "Jan-Oct 2026"),
            "document": "UNHCR — Italy monthly sea arrivals update, October 2026",
            "period": "2026-01-01/2026-10-31",
            "arrivals": 26808,
            "independence_group": "italy-sea-arrivals-unhcr-mixed-ministry-monitoring",
            "data_basis_note": "UNHCR states that figures use both Italian Ministry of Interior data and UNHCR monitoring; corroborative cross-publisher evidence, not a fully independent measurement.",
        },
    }
    for request in requests:
        specification = expected.get(request.retrieval_method)
        if specification is None:
            raise ValueError("DP638_ITALY_SEA_ARRIVALS_TEMPLATE_INVALID")
        result = fetcher.fetch(request.source_id, request.url)
        page_text = _pdf_page_text(result, page=1)
        excerpt = _required_pdf_excerpt(page_text, specification["markers"])
        evidence.append(_compact_evidence(
            request,
            result,
            {
                "document": specification["document"],
                "page": 1,
                "period": specification["period"],
                "arrivals": specification["arrivals"],
                "unit": "people arriving by sea in Italy",
                "parser": "pdftotext -layout, page 1",
                "data_basis_note": specification["data_basis_note"],
                "text_excerpt": excerpt,
            },
            independence_group=specification["independence_group"],
        ))
    if len(evidence) != 3 or not valid_cross_publisher_official_evidence(evidence):
        raise ValueError("DP638_ITALY_SEA_ARRIVALS_EVIDENCE_CROSS_PUBLISHER_INVALID")
    return evidence


def evidence_for_statement(statement: Mapping[str, Any]) -> list[dict[str, Any]]:
    quote = " ".join(str(statement.get("quote") or "").casefold().split())
    speaker = " ".join(str(statement.get("speaker_name") or "").casefold().split())
    if speaker == "giorgia meloni" and all(marker in quote for marker in _ITALY_SEA_ARRIVALS_MARKERS):
        return _italy_sea_arrivals_evidence(str(statement.get("statement_date") or ""))
    return []
