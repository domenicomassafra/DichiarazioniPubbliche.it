import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from dichiarazioni_pubbliche.capture_pipeline import CaptureBodyStore, StdlibVisibleTextParser
from dichiarazioni_pubbliche.daily_capture import DiscoveredItem, load_capture
from dichiarazioni_pubbliche.daily_config import SourceSpec
from dichiarazioni_pubbliche.daily_statements import persist_statements
from dichiarazioni_pubbliche.daily_verdict import persist_verdict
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

    def load(self, item=None):
        return load_capture(
            self.store, self.capture_store, self.body_store, self.guard,
            content_id="content", item=item or self.item, content_sha256=self.digest,
        )

    def test_exact_quote_and_two_passes_on_durable_capture(self):
        capture, text = self.load()
        self.assertEqual(text, self.text)
        client = Mock()
        fabricated = {"quote": "La città apre un teatro.", "speaker": "Ada Verdi", "nature": "FACTUAL"}
        source_quote = {"quote": self.quote, "speaker": "Ada Verdi", "nature": "FACTUAL"}
        evidence_url = "https://example.net/calendario"
        verdict = {"verdict": "MOSTLY_TRUE", "evidence": [evidence_url], "explanation": "Apertura parziale."}
        client.complete.side_effect = [
            SimpleNamespace(text=json.dumps({"statements": [fabricated, source_quote, source_quote]})),
            SimpleNamespace(text=json.dumps(verdict)),
            SimpleNamespace(text=json.dumps(verdict)),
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
        self.assertTrue(persist_verdict(
            self.store, client, statement_id, capture, self.guard,
            verdict_model="verifier", check_model="reviewer",
            evidence=[{"url": evidence_url, "publisher": "Comune", "excerpt": "Apre la sala lettura."}],
        ))
        saved = self.store.save_verdict.call_args.args[1]
        self.assertEqual((saved["verdict"], saved["model_calls"]), ("MOSTLY_TRUE", 2))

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
        client.complete.return_value = SimpleNamespace(
            text=json.dumps({"verdict": "TRUE", "evidence": ["https://example.org/inventato"]}),
        )
        persist_verdict(
            self.store, client, "statement", capture, self.guard,
            verdict_model="first", check_model="second", evidence=[],
        )
        saved = self.store.save_verdict.call_args.args[1]
        self.assertEqual((saved["verdict"], saved["evidence"]), ("NOT_VERIFIABLE", []))
