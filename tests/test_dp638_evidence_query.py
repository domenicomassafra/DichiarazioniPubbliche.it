# Nativo cercato: evidence_query.py, SafeEvidenceFetcher, DP638 contract and live Ministero/UNHCR PDFs — manca: a bounded cross-publisher template test for December 2026.
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from dichiarazioni_pubbliche.evidence_query import (
    compile_official_query,
    compile_official_query_bundle,
)
from dichiarazioni_pubbliche.daily_editor_rules import valid_cross_publisher_official_evidence
from dichiarazioni_pubbliche.daily_verdict import evidence_for_statement


class EvidenceQueryTest(unittest.TestCase):
    def test_corporate_body_ids_are_numeric_and_bounded(self):
        request = compile_official_query(
            "europarl-open-data", "CORPORATE_BODY", {"body_id": "6831"},
        )
        self.assertEqual(
            request.url,
            "https://data.europarl.europa.eu/api/v2/corporate-bodies/6831?format=application%2Fld%2Bjson",
        )
        for invalid in ("../../etc/passwd", "https://example.org", "", "123456789"):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "EUROPARL_CORPORATE_BODY_ID"):
                    compile_official_query(
                        "europarl-open-data", "CORPORATE_BODY", {"body_id": invalid},
                    )

    def test_unrecognized_evidence_templates_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "OFFICIAL_QUERY_TEMPLATE_NOT_ALLOWED"):
            compile_official_query_bundle(
                "europarl-open-data", "ARBITRARY_URL", {"url": "https://example.org"},
            )

    def test_italy_sea_arrivals_template_is_bounded_and_uses_two_publishers(self):
        requests = compile_official_query_bundle(
            "ministero-interno",
            "ITALY_SEA_ARRIVALS_2026",
            {"statement_date": "2026-12-10"},
        )
        self.assertEqual(len(requests), 3)
        self.assertEqual(
            [request.retrieval_method for request in requests],
            [
                "MINISTERO_ITALY_ARRIVALS_2023_NOVEMBER",
                "MINISTERO_ITALY_ARRIVALS_2026_NOVEMBER",
                "UNHCR_ITALY_ARRIVALS_2026_OCTOBER",
            ],
        )
        self.assertEqual(
            [request.source_id for request in requests],
            ["ministero-interno", "ministero-interno", "unhcr-italy"],
        )
        self.assertTrue(all(request.method == "GET" for request in requests))
        with self.assertRaisesRegex(ValueError, "ITALY_SEA_ARRIVALS_TEMPLATE_OUT_OF_DATE"):
            compile_official_query_bundle(
                "ministero-interno",
                "ITALY_SEA_ARRIVALS_2026",
                {"statement_date": "2027-01-01"},
            )

    def test_italy_sea_arrivals_evidence_is_extracted_with_declared_cross_publisher_provenance(self):
        from dichiarazioni_pubbliche.daily_verdict_evidence import _italy_sea_arrivals_evidence

        with tempfile.TemporaryDirectory(prefix="[PROVA dp638-pdf-evidence-unit]-") as directory:
            class FakeFetcher:
                def fetch(self, source_id, url):
                    request = next(
                        item for item in compile_official_query_bundle(
                            "ministero-interno", "ITALY_SEA_ARRIVALS_2026",
                            {"statement_date": "2026-12-10"},
                        ) if item.url == url
                    )
                    raw = b"%PDF-" + request.retrieval_method.encode("ascii")
                    path = Path(directory) / (hashlib.sha256(url.encode()).hexdigest() + ".pdf")
                    path.write_bytes(raw)
                    publisher = (
                        "UNHCR" if source_id == "unhcr-italy"
                        else "Ministero dell'Interno — Dipartimento della Pubblica Sicurezza"
                    )
                    evidence_class = (
                        "PRIMARY_OFFICIAL_INTERNATIONAL_STATISTICS" if source_id == "unhcr-italy"
                        else "PRIMARY_OFFICIAL_STATISTICS"
                    )
                    receipt = SimpleNamespace(
                        authoritative=True,
                        content_sha256=hashlib.sha256(raw).hexdigest(),
                        final_url=url,
                        source_id=source_id,
                        publisher=publisher,
                        evidence_class=evidence_class,
                        fetched_at="2026-12-10T12:00:00Z",
                        http_status=200,
                        content_type="application/pdf" if source_id == "ministero-interno" else "text/plain",
                    )
                    return SimpleNamespace(receipt=receipt, body_path=path)

            def fake_pdftotext(_args, *, input, **_kwargs):
                if b"2023_NOVEMBER" in input:
                    text = "Periodo dal 1 gennaio 2023 al 30 novembre 2023\\nTOTALE 152.272"
                elif b"2026_NOVEMBER" in input:
                    text = "Periodo dal 1 gennaio 2026 al 30 novembre 2026\\nTOTALE 29.170"
                else:
                    text = "26,808 sea arrivals in Jan-Oct 2026"
                return SimpleNamespace(returncode=0, stdout=text.encode("utf-8"))

            with (
                patch("dichiarazioni_pubbliche.daily_verdict_evidence.SafeEvidenceFetcher", return_value=FakeFetcher()),
                patch("dichiarazioni_pubbliche.daily_verdict_evidence.subprocess.run", side_effect=fake_pdftotext),
            ):
                evidence = _italy_sea_arrivals_evidence("2026-12-10")

        self.assertEqual(len(evidence), 3)
        self.assertTrue(valid_cross_publisher_official_evidence(evidence))
        self.assertIn("not a fully independent measurement", evidence[2]["data_basis_note"])
        self.assertEqual({row["publisher"] for row in evidence}, {
            "Ministero dell'Interno — Dipartimento della Pubblica Sicurezza", "UNHCR",
        })

    def test_italy_sea_arrivals_route_is_bound_to_speaker_and_quote(self):
        with patch(
            "dichiarazioni_pubbliche.daily_verdict_evidence._italy_sea_arrivals_evidence",
            return_value=[{"id": "evidence:arrivals"}],
        ) as plan:
            evidence = evidence_for_statement({
                "statement_date": "2026-12-10",
                "speaker_name": "Giorgia Meloni",
                "quote": "Gli sbarchi sono diminuiti circa dell’80 per cento dal 2023.",
            })
        self.assertEqual(evidence, [{"id": "evidence:arrivals"}])
        plan.assert_called_once_with("2026-12-10")

    def test_non_matching_statement_has_no_implicit_evidence_plan(self):
        self.assertEqual(evidence_for_statement({
            "statement_date": "2026-12-09",
            "quote": "La città ha inaugurato una nuova biblioteca.",
        }), [])


if __name__ == "__main__":
    unittest.main()
