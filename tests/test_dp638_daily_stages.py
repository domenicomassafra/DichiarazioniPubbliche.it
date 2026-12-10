import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dichiarazioni_pubbliche.capture_pipeline import (
    CaptureBodyStore,
    CapturePipelineError,
    StdlibVisibleTextParser,
)
from dichiarazioni_pubbliche.daily_capture import DiscoveredItem, load_capture
from dichiarazioni_pubbliche.daily_config import SourceSpec
from dichiarazioni_pubbliche.daily_editor_rules import provenance_acknowledged
from dichiarazioni_pubbliche.daily_model import DEFAULT_MODEL
from dichiarazioni_pubbliche.daily_statements import persist_statements
from dichiarazioni_pubbliche.daily_verdict import (
    persist_verdict,
    process_unverdict_candidates,
)
from dichiarazioni_pubbliche.evidence_runtime import EvidencePolicyError
from dichiarazioni_pubbliche.source_watcher import DiscoveredContent


class DailyStageTest(unittest.TestCase):
    def setUp(self):
        self.quote = "La città apre la nuova biblioteca."
        self.url = "https://example.org/resoconto"
        self.item = DiscoveredItem(
            SourceSpec("official", "Fonte ufficiale", "Istituzione", "official_archive", self.url),
            DiscoveredContent("official", "web", "one", "Resoconto", self.url, "2026-12-03T11:00:00Z"),
        )
        self.text = f"Ada Verdi: {self.quote}"
        self.binary = f"<article><p>{self.text}</p></article>".encode()
        self.digest = hashlib.sha256(self.binary).hexdigest()
        self.body_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.body_directory.cleanup)
        self.body_store = CaptureBodyStore(Path(self.body_directory.name))
        receipt = self.body_store.write(capture_id="capture", body=self.binary, content_sha256=self.digest)
        parser = StdlibVisibleTextParser()
        self.capture_store = Mock()
        self.capture_store.find_capture.return_value = {
            "id": "capture", "content_id": "content", "content_sha256": self.digest,
            "status": "CAPTURED", "rights_status": "CLEARED", "hold_status": "NONE",
            "retention_class": "DURABLE_PROVENANCE", "body_purged_at": None,
            "body_ref": receipt.body_ref, "final_url": self.url, "media_type": "text/html",
            "parser_method": parser.parser_method, "parser_version": parser.parser_version,
            "metadata": {"response_charset": "utf-8"},
        }
        self.store = Mock()
        self.store.read_statements.return_value = []
        self.guard = Mock()

    @staticmethod
    def cross_publisher_evidence():
        sources = (
            (
                "ministero-interno",
                "Ministero dell'Interno — Dipartimento della Pubblica Sicurezza",
                "PRIMARY_OFFICIAL_STATISTICS",
                "https://libertaciviliimmigrazione.dlci.interno.gov.it/sites/default/files/2025-05/cruscotto_statistico_giornaliero_30-11-2023.pdf",
                "italy-sea-arrivals-ministero-interno",
                "Primary Ministry of Interior statistical dashboard.",
            ),
            (
                "ministero-interno",
                "Ministero dell'Interno — Dipartimento della Pubblica Sicurezza",
                "PRIMARY_OFFICIAL_STATISTICS",
                "https://libertaciviliimmigrazione.dlci.interno.gov.it/sites/default/files/2026-11/Cruscotto%20statistico%20giornaliero%2030-11-2026.pdf",
                "italy-sea-arrivals-ministero-interno",
                "Primary Ministry of Interior statistical dashboard; same publisher and provenance group as the 2023 comparison.",
            ),
            (
                "unhcr-italy",
                "UNHCR",
                "PRIMARY_OFFICIAL_INTERNATIONAL_STATISTICS",
                "https://data.unhcr.org/en/documents/download/125090",
                "italy-sea-arrivals-unhcr-mixed-ministry-monitoring",
                "UNHCR states that figures use both Italian Ministry of Interior data and UNHCR monitoring; corroborative cross-publisher evidence, not a fully independent measurement.",
            ),
        )
        return [
            {
                "id": f"evidence:{index}",
                "source_id": source_id,
                "url": url,
                "publisher": publisher,
                "evidence_class": evidence_class,
                "authoritative": True,
                "independence_group": independence_group,
                "data_basis_note": data_basis_note,
                "content_sha256": hashlib.sha256(url.encode()).hexdigest(),
                "fetched_at": "2026-12-10T12:00:00Z",
                "excerpt": "Official statistical record.",
            }
            for index, (source_id, publisher, evidence_class, url, independence_group, data_basis_note) in enumerate(sources, start=1)
        ]

    def load(self, item=None):
        return load_capture(
            self.store, self.capture_store, self.body_store, self.guard,
            content_id="content", item=item or self.item, content_sha256=self.digest,
        )

    def test_exact_quote_and_one_authorized_verdict_on_durable_capture(self):
        capture, text = self.load()
        self.assertEqual(text, self.text)
        client = Mock()
        fabricated = {"quote": "La città apre un teatro.", "speaker": "Ada Verdi", "nature": "FACTUAL"}
        source_quote = {"quote": self.quote, "speaker": "Ada Verdi", "nature": "FACTUAL"}
        evidence = self.cross_publisher_evidence()
        verdict = {
            "claim_type": "NUMERIC_STATISTIC",
            "verdict": "MOSTLY_TRUE",
            "evidence": [row["url"] for row in evidence],
            "explanation": "I dati del Ministero mostrano la riduzione; il rapporto UNHCR è un riscontro che usa anche dati del Ministero e monitoraggio UNHCR.",
        }
        client.complete.side_effect = [
            SimpleNamespace(text=json.dumps({"statements": [fabricated, source_quote, source_quote]})),
            SimpleNamespace(
                text=json.dumps(verdict), model_id=DEFAULT_MODEL,
                receipt_id="provider-receipt:dp638:test-verdict",
            ),
        ]
        statement = {
            "quote": self.quote, "speaker_name": "Ada Verdi", "claim_nature": "FACTUAL",
            "capture_id": capture.id, "status": "CANDIDATE", "statement_date": "2026-12-03",
        }
        self.store.read_statement.return_value = statement
        candidates = persist_statements(
            self.store, client, "extractor", capture, text, self.item, self.guard, limit=8,
        )
        self.assertEqual(len(candidates), 1)
        self.store.save_statement.assert_called_once()
        statement_id = candidates[0][0]
        outcome = persist_verdict(
            self.store, client, statement_id, capture, self.guard,
            verdict_model=DEFAULT_MODEL, evidence=evidence,
        )
        self.assertEqual(outcome.status, "SAVED")
        saved = self.store.save_verdict.call_args.args[1]
        self.assertEqual((saved["verdict"], saved["model_calls"]), ("MOSTLY_TRUE", 1))
        self.assertEqual(saved["agreement"], "SINGLE_MODEL")
        self.assertIsNone(saved["check_pass"])
        self.assertEqual(saved["models"], DEFAULT_MODEL)

    def test_rss_uses_the_current_capture_without_a_second_extraction_grant(self):
        rss = replace(self.item, source=replace(self.item.source, kind="public_rss"))
        capture, text = self.load(rss)
        self.assertEqual(capture.source_kind, "public_rss")
        self.assertEqual(text, self.text)
        self.store.save_capture.assert_called_once()

    def test_held_capture_still_cannot_be_read(self):
        self.capture_store.find_capture.return_value["hold_status"] = "DISPUTE_HOLD"
        with self.assertRaisesRegex(ValueError, "CAPTURE_NOT_AVAILABLE"):
            self.load()
        self.store.save_capture.assert_not_called()

    def test_model_urls_alone_cannot_support_a_verdict(self):
        capture, text = self.load()
        self.store.read_statement.return_value = {
            "quote": self.quote, "speaker_name": "Ada Verdi", "claim_nature": "FACTUAL",
            "capture_id": capture.id, "status": "CANDIDATE", "statement_date": "2026-12-03",
        }
        client = Mock()
        evidence = self.cross_publisher_evidence()
        client.complete.return_value = SimpleNamespace(
            text=json.dumps({
                "claim_type": "NUMERIC_STATISTIC", "verdict": "TRUE",
                "evidence": ["https://example.org/inventato"],
                "explanation": (
                    "Il rapporto UNHCR è un riscontro che usa anche dati del Ministero "
                    "e monitoraggio UNHCR; non è una misura indipendente."
                ),
            }),
            model_id=DEFAULT_MODEL,
            receipt_id="provider-receipt:dp638:invalid-reference",
        )
        with self.assertRaisesRegex(ValueError, "DAILY_VERDICT_EVIDENCE_REFERENCES_INCOMPLETE"):
            persist_verdict(
                self.store, client, "statement", capture, self.guard,
                verdict_model=DEFAULT_MODEL, evidence=evidence,
            )
        self.store.save_verdict.assert_not_called()

    def test_verdict_is_held_when_explanation_omits_mixed_source_provenance(self):
        capture, _ = self.load()
        self.store.read_statement.return_value = {
            "quote": self.quote, "speaker_name": "Ada Verdi", "claim_nature": "FACTUAL",
            "capture_id": capture.id, "status": "CANDIDATE", "statement_date": "2026-12-03",
        }
        evidence = self.cross_publisher_evidence()
        client = Mock()
        client.complete.return_value = SimpleNamespace(
            text=json.dumps({
                "claim_type": "NUMERIC_STATISTIC", "verdict": "TRUE",
                "evidence": [row["url"] for row in evidence],
                "explanation": "La riduzione è confermata.",
            }),
            model_id=DEFAULT_MODEL,
            receipt_id="provider-receipt:dp638:missing-provenance-caveat",
        )
        outcome = persist_verdict(
            self.store, client, "statement", capture, self.guard,
            verdict_model=DEFAULT_MODEL, evidence=evidence,
        )
        self.assertEqual(outcome.status, "HELD")
        self.assertEqual(outcome.reason, "DP638_SOURCE_PROVENANCE_CAVEAT_OMITTED")
        self.store.save_verdict.assert_not_called()

    def test_unhcr_identity_requires_provenance_caveat_even_when_data_basis_note_is_missing(self):
        evidence = self.cross_publisher_evidence()
        evidence[-1]["data_basis_note"] = ""

        self.assertFalse(
            provenance_acknowledged("La riduzione è confermata.", evidence)
        )
        self.assertTrue(
            provenance_acknowledged(
                "Il rapporto UNHCR è un riscontro che usa anche dati del Ministero "
                "e monitoraggio UNHCR; non è una misura indipendente.",
                evidence,
            )
        )
        self.assertTrue(
            provenance_acknowledged(
                "The UNHCR report draws on Ministry data and UNHCR monitoring; "
                "it is corroborative, not an independent measurement.",
                evidence,
            )
        )

    def test_multiple_endpoints_from_one_publisher_are_not_independent(self):
        capture, _ = self.load()
        self.store.read_statement.return_value = {
            "quote": self.quote, "speaker_name": "Ada Verdi", "claim_nature": "FACTUAL",
            "capture_id": capture.id, "status": "CANDIDATE", "statement_date": "2026-12-03",
        }
        evidence = self.cross_publisher_evidence()
        for row in evidence:
            row["source_id"] = "ministero-interno"
            row["publisher"] = "Ministero dell'Interno"
            row["independence_group"] = "italy-sea-arrivals-ministero-interno"
        client = Mock()
        outcome = persist_verdict(
            self.store, client, "statement", capture, self.guard,
            verdict_model=DEFAULT_MODEL, evidence=evidence,
        )
        self.assertEqual(outcome.status, "HELD")
        self.assertEqual(outcome.reason, "DP638_OFFICIAL_EVIDENCE_PROVENANCE_INSUFFICIENT")
        client.complete.assert_not_called()
        self.store.save_verdict.assert_not_called()

    def test_capture_body_integrity_error_is_held_not_counted_as_verdict_failure(self):
        store = Mock()
        store.database_url = "postgresql://test"
        store.read_statements.return_value = [{
            "id": "statement:body-missing",
            "capture_id": "capture:body-missing",
            "content_id": "content:body-missing",
            "source_url": self.url,
            "quote": self.quote,
            "quote_offset": 0,
            "claim_nature": "FACTUAL",
            "verdict": None,
        }]
        store.read_capture_metadata.return_value = {
            "id": "capture:body-missing",
            "content_capture_id": "content-capture:body-missing",
            "content_id": "content:body-missing",
            "source_id": "source:official",
            "capture_kind": "web",
            "capture_status": "CAPTURED",
            "source_type": "public_rss",
            "url": self.url,
            "char_count": len(self.text),
            "content_sha256": self.digest,
            "text_sha256": hashlib.sha256(self.text.encode()).hexdigest(),
            "media_type": "text/html",
            "metadata": {},
        }
        rights = SimpleNamespace(
            id="rights:current",
            rights_status="CLEARED",
            version_state="CURRENT",
            permitted_uses=("RESEARCH_CAPTURE_PRIVATE",),
            policy_version="private-rights-record-v1",
        )
        with (
            patch("dichiarazioni_pubbliche.daily_verdict_batch.PrivateRightsRegistryStore") as registry,
            patch(
                "dichiarazioni_pubbliche.daily_verdict_batch._captured_text",
                side_effect=CapturePipelineError("BODY_FILE_MISSING"),
            ),
        ):
            registry.return_value.read_current.return_value = rights
            report = process_unverdict_candidates(
                store, Mock(), since="2026-12-10", verdict_model=DEFAULT_MODEL, limit=5,
            )
        self.assertEqual(report["held_statements"], 1)
        self.assertEqual(report["verdict_failures"], 0)
        self.assertEqual(report["verdict_reasons"], {"CAPTURE_BODY_FILE_MISSING": 1})
        store.set_statement_status.assert_called_once_with(
            "statement:body-missing",
            status="HELD_NO_VERDICT",
            reason="CAPTURE_BODY_FILE_MISSING",
        )

    def test_quarantined_capture_with_body_loss_event_becomes_source_unavailable(self):
        store = Mock()
        store.database_url = "postgresql://test"
        store.read_statements.return_value = [{
            "id": "statement:body-lost",
            "capture_id": "capture:body-lost",
            "claim_nature": "FACTUAL",
            "verdict": None,
        }]
        store.read_capture_metadata.return_value = {
            "capture_status": "QUARANTINED",
            "body_loss_event_id": "capture-event:body-lost",
        }
        store.hold_statement_for_source_loss.return_value = True

        report = process_unverdict_candidates(
            store, Mock(), created_since="2026-12-10",
            verdict_model=DEFAULT_MODEL, limit=5,
        )

        store.hold_statement_for_source_loss.assert_called_once_with(
            "statement:body-lost", loss_event_id="capture-event:body-lost",
        )
        store.set_statement_status.assert_not_called()
        self.assertEqual(report["held_source_unavailable"], 1)
        self.assertEqual(report["held_statements"], 1)
        self.assertEqual(report["verdict_failures"], 0)

    def test_evidence_policy_error_is_held_not_counted_as_verdict_failure(self):
        store = Mock()
        store.database_url = "postgresql://test"
        store.read_statements.return_value = [{
            "id": "statement:evidence-blocked",
            "capture_id": "capture:evidence-blocked",
            "content_id": "content:evidence-blocked",
            "source_url": self.url,
            "quote": self.quote,
            "quote_offset": len("Ada Verdi: "),
            "claim_nature": "FACTUAL",
            "verdict": None,
        }]
        store.read_capture_metadata.return_value = {
            "id": "capture:evidence-blocked",
            "content_capture_id": "content-capture:evidence-blocked",
            "content_id": "content:evidence-blocked",
            "source_id": "source:official",
            "capture_status": "CAPTURED",
            "source_type": "public_rss",
            "rights_status": "CLEARED",
            "hold_status": "NONE",
            "retention_class": "DURABLE_PROVENANCE",
            "content_sha256": self.digest,
            "text_sha256": hashlib.sha256(self.text.encode()).hexdigest(),
            "char_count": len(self.text),
            "media_type": "text/html",
            "metadata": {},
        }
        rights = SimpleNamespace(
            id="rights:current",
            rights_status="CLEARED",
            version_state="CURRENT",
            permitted_uses=("RESEARCH_CAPTURE_PRIVATE",),
            policy_version="private-rights-record-v1",
        )
        with (
            patch("dichiarazioni_pubbliche.daily_verdict_batch.PrivateRightsRegistryStore") as registry,
            patch("dichiarazioni_pubbliche.daily_verdict_batch.SourceFamilyUseGuard"),
            patch(
                "dichiarazioni_pubbliche.daily_verdict_batch._captured_text",
                return_value=(object(), self.text),
            ),
            patch(
                "dichiarazioni_pubbliche.daily_verdict_batch.evidence_for_statement",
                side_effect=EvidencePolicyError("EVIDENCE_SOURCE_UNAVAILABLE"),
            ),
            patch("dichiarazioni_pubbliche.daily_verdict_batch.persist_verdict") as persist,
        ):
            registry.return_value.read_current.return_value = rights
            report = process_unverdict_candidates(
                store, Mock(), created_since="2026-12-10",
                verdict_model=DEFAULT_MODEL, limit=5,
            )

        self.assertEqual(report["held_statements"], 1)
        self.assertEqual(report["verdict_failures"], 0)
        self.assertEqual(
            report["verdict_reasons"], {"DP638_EVIDENCE_SOURCE_UNAVAILABLE": 1},
        )
        store.set_statement_status.assert_called_once_with(
            "statement:evidence-blocked",
            status="HELD_NO_VERDICT",
            reason="DP638_EVIDENCE_SOURCE_UNAVAILABLE",
        )
        persist.assert_not_called()

    def test_verdict_batch_honors_body_root_override(self):
        store = Mock()
        store.database_url = "postgresql://test"
        store.read_statements.return_value = [{
            "id": "statement:custom-body-root",
            "capture_id": "capture:custom-body-root",
            "content_id": "content:custom-body-root",
            "source_url": self.url,
            "quote": self.quote,
            "quote_offset": len("Ada Verdi: "),
            "claim_nature": "FACTUAL",
            "verdict": None,
        }]
        store.read_capture_metadata.return_value = {
            "id": "capture:custom-body-root",
            "content_capture_id": "content-capture:custom-body-root",
            "content_id": "content:custom-body-root",
            "source_id": "source:official",
            "capture_kind": "web",
            "url": self.url,
            "capture_status": "CAPTURED",
            "source_type": "public_rss",
            "rights_status": "CLEARED",
            "hold_status": "NONE",
            "retention_class": "DURABLE_PROVENANCE",
            "content_sha256": self.digest,
            "text_sha256": hashlib.sha256(self.text.encode()).hexdigest(),
            "char_count": len(self.text),
            "media_type": "text/html",
            "metadata": {},
        }
        rights = SimpleNamespace(
            id="rights:current",
            rights_status="CLEARED",
            version_state="CURRENT",
            permitted_uses=("RESEARCH_CAPTURE_PRIVATE",),
            policy_version="private-rights-record-v1",
        )
        custom_root = Path("/tmp/[PROVA dp638-custom-body-root]")
        with (
            patch("dichiarazioni_pubbliche.daily_verdict_batch.PrivateRightsRegistryStore") as registry,
            patch("dichiarazioni_pubbliche.daily_verdict_batch.SourceFamilyUseGuard"),
            patch(
                "dichiarazioni_pubbliche.daily_verdict_batch._captured_text",
                return_value=(object(), self.text),
            ) as captured_text,
            patch(
                "dichiarazioni_pubbliche.daily_verdict_batch.evidence_for_statement",
                return_value=[{"id": "evidence:one"}],
            ),
            patch(
                "dichiarazioni_pubbliche.daily_verdict_batch.persist_verdict",
                return_value=SimpleNamespace(status="SAVED"),
            ),
        ):
            registry.return_value.read_current.return_value = rights
            report = process_unverdict_candidates(
                store, Mock(), created_since="2026-12-10",
                body_root_path=custom_root,
                verdict_model=DEFAULT_MODEL, limit=5,
            )

        self.assertEqual(captured_text.call_args.kwargs["root"], custom_root)
        self.assertEqual(report["verdicts_saved"], 1)

    def test_projection_preflight_skips_unverdict_facts_and_private_opinions(self):
        from dichiarazioni_pubbliche.daily_source_editor import project_candidates

        store = Mock()
        store.read_statements.return_value = [
            {"id": "statement:factual-pending", "claim_nature": "FACTUAL", "verdict": None},
            {
                "id": "statement:private-opinion",
                "claim_nature": "OPINION",
                "verdict": None,
                "speaker_name": "mario.rossi@example.com",
                "speaker_role": "private citizen",
                "quote": "Una frase privata.",
                "source_publisher": "Test",
            },
        ]
        with tempfile.TemporaryDirectory(prefix="[PROVA dp638-projection-preflight]-") as temporary:
            authority_root = Path(temporary)
            credentials = authority_root / "credentials"
            credentials.mkdir(mode=0o700)
            credentials.chmod(0o700)
            identity_file = credentials / "dp-auto.json"
            identity_file.write_text("{}")
            identity_file.chmod(0o600)
            with (
                patch("dichiarazioni_pubbliche.daily_source_editor.DailyStore", return_value=store),
                patch("dichiarazioni_pubbliche.daily_source_editor.LocalFileReviewerIdentityAuthority"),
                patch("dichiarazioni_pubbliche.daily_source_editor.publish_row") as publish,
            ):
                dossiers = project_candidates(
                    "postgresql://test", authority_root, days=30, skip=(), limit=2,
                )
        self.assertEqual(dossiers, [])
        publish.assert_not_called()
