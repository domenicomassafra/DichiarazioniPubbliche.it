import hashlib
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from dichiarazioni_pubbliche.daily_store import DailyStore
from dichiarazioni_pubbliche.daily_store_contracts import SOURCE_UNAVAILABLE
from tests import test_dp638_daily_store as fixtures
from tests import test_rights_registry_postgres as pg_fixture

ROOT = Path(__file__).resolve().parents[1]


class DailyStoreMigrationTests(unittest.TestCase):
    def test_migration_is_additive_and_contains_owner_verdict_and_rights_contracts(self):
        migration = (
            ROOT / "db" / "migrations" / "20261112-add-dp638-daily-machine.sql"
        ).read_text(encoding="utf-8")
        self.assertEqual(migration.count("CREATE TABLE IF NOT EXISTS daily_"), 4)
        self.assertNotIn("UPDATE processing_job", migration)
        self.assertNotIn("DROP TABLE", migration)
        self.assertIn("CONTRADICTORY_WITH_ITSELF", migration)
        self.assertIn("daily_verdict_factual_only", migration)
        self.assertIn("daily_statement_status_check", migration)
        self.assertIn("DP638_CAPTURE_SOURCE_MISMATCH", migration)
        self.assertIn("DP638_DAILY_CAPTURE_IMMUTABLE", migration)
        self.assertNotIn("DP638_RIGHTS_HOLD_PUBLIC_RSS", migration)
        self.assertIn("DP638_CAPTURE_RIGHTS_OR_RETENTION_BLOCKED", migration)
        self.assertIn(
            "content_capture_id  text NOT NULL UNIQUE REFERENCES content_capture(id)",
            migration,
        )
        self.assertIn(
            "retention_class NOT IN ('DURABLE_PRIVATE', 'DURABLE_PROVENANCE')",
            migration,
        )
        self.assertIn("BEFORE INSERT OR UPDATE ON daily_capture", migration)
        # A database with the earlier DP-638 daily_capture (no content_capture_id)
        # must not get a trigger that rejects every insert.
        self.assertIn("column_name = 'content_capture_id'", migration)
        self.assertNotIn("CREATE TRIGGER daily_capture_source_matches_content\nBEFORE", migration)
        self.assertNotIn("body            text NOT NULL", migration)
        self.assertIn(
            "FOREIGN KEY (capture_id, content_id, source_id, source_url)",
            migration,
        )
        self.assertIn("claim_nature        text NOT NULL,", migration)

    def test_single_authorized_model_migration_allows_a_null_check_pass(self):
        migration = (
            ROOT / "db" / "migrations" / "20261209-dp638-single-model-verdict.sql"
        ).read_text(encoding="utf-8")
        self.assertIn("ALTER COLUMN check_pass DROP NOT NULL", migration)
        self.assertIn("agreement = 'SINGLE_MODEL'", migration)
        self.assertIn("model_calls = 1", migration)
        self.assertIn("agreement IN ('AGREE', 'AGREED', 'DISAGREE')", migration)
        self.assertIn("check_pass IS NULL", migration)


class DailySourceHoldPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pg = pg_fixture.PrivateRightsRegistryPostgresTests
        with patch.dict(os.environ, {"LC_ALL": "C"}):
            cls.pg.setUpClass()
        cls.addClassCleanup(cls.pg.tearDownClass)
        url = cls.pg.fresh_database_url
        cls.store = DailyStore(database_url=url)
        for name in ("20261112-add-dp638-daily-machine.sql",
                     "20261207-add-daily-statement-source-hold.sql",
                     "20261209-dp638-single-model-verdict.sql"):
            cls.pg._apply_file(url, ROOT / "db/migrations" / name)
        cls.store.run("""
            INSERT INTO source(id,canonical_name,source_type,canonical_url)
            VALUES ('source-1','Fonte','PUBLIC_RSS','https://example.org/');
            INSERT INTO content_item(id,source_id,canonical_url,title)
            VALUES ('content-1','source-1','https://example.org/article','Uno'),
                   ('content-other','source-1','https://example.org/other','Due');
        """)

    def _capture(self, label, digest, text, *, observed, other=False, parser="STDLIB_VISIBLE_TEXT"):
        capture = fixtures.daily_capture_record(
            id=f"daily-{label}", content_capture_id=f"capture-{label}",
            content_id="content-other" if other else "content-1",
            url="https://example.org/other" if other else "https://example.org/article",
            content_sha256=digest * 64, char_count=len(text), source_kind="public_rss",
            text_sha256=hashlib.sha256(text.encode()).hexdigest(),
        )
        self.store.run("""
            INSERT INTO content_capture (
                id,content_id,observed_at,final_url,media_type,content_sha256,body_ref,
                retrieval_method,retrieval_version,status,rights_status,retention_class,
                parser_method,parser_version
            ) VALUES (
                :'id',:'content',:'observed',:'url','text/html',:'sha','test-body',
                'SAFE_HTTP','fixture','CAPTURED','CLEARED','DURABLE_PRIVATE',:'parser','v1'
            );
        """, id=capture.content_capture_id, content=capture.content_id,
            observed=observed, url=capture.url, sha=capture.content_sha256, parser=parser)
        self.assertTrue(self.store.save_capture(
            capture, captured_text=text, source_use_guard=fixtures.FakeSourceUseGuard(),
        ))
        return capture

    def test_change_needs_quote_absent_in_newer_capture_of_same_source(self):
        original_text, changed = fixtures.TEXT, "Un testo differente."
        old = self._capture("old", "1", original_text, observed="2026-12-01T10:00:00Z")
        new = self._capture("new", "2", changed, observed="2026-12-02T10:00:00Z")
        same = self._capture("same-quote", "3", original_text, observed="2026-12-02T10:00:00Z")
        other = self._capture("other", "4", changed, observed="2026-12-02T10:00:00Z", other=True)
        earlier = self._capture("earlier", "5", changed, observed="2026-11-30T10:00:00Z")
        excerpt = self._capture("excerpt", "6", changed, observed="2026-12-02T10:00:00Z",
                                parser="PINNED_EXCERPT")
        guard = fixtures.FakeSourceUseGuard()
        row = fixtures.statement_row(capture_id=old.id)
        self.assertTrue(self.store.save_statement(
            row, capture=old, captured_text=original_text, source_use_guard=guard,
        ))
        statement_id = row["id"]
        hold = self.store.hold_statement_for_source_change
        for capture, text in ((same, original_text), (other, changed), (earlier, changed), (excerpt, changed)):
            self.assertFalse(hold(statement_id, capture=capture, captured_text=text, source_use_guard=guard))
        with self.assertRaises(RuntimeError):
            self.store.run("UPDATE daily_statement SET status = :'status';", status=SOURCE_UNAVAILABLE)
        with self.assertRaisesRegex(ValueError, "TEXT_MISMATCH"):
            hold(statement_id, capture=new, captured_text="falso", source_use_guard=guard)
        with self.assertRaisesRegex(ValueError, "SOURCE_USE_NOT_PROVEN"):
            hold(statement_id, capture=new, captured_text=changed,
                 source_use_guard=fixtures.FakeSourceUseGuard(permitted=False))
        with self.assertRaisesRegex(ValueError, "STATUS_TRANSITION_INVALID"):
            self.store.set_statement_status(statement_id, status=SOURCE_UNAVAILABLE, reason="senza prova")
        with self.assertRaisesRegex(ValueError, "STATUS_INVALID"):
            self.store.save_statement(row | {"status": SOURCE_UNAVAILABLE}, capture=old,
                                      captured_text=original_text, source_use_guard=guard)
        self.assertFalse(self.store.hold_statement_for_source_loss(statement_id, loss_event_id="assente"))
        before = self.store.read_statement(statement_id)
        self.assertEqual(before["status"], "CANDIDATE")
        self.assertTrue(hold(statement_id, capture=new, captured_text=changed, source_use_guard=guard))
        self.assertFalse(hold(statement_id, capture=new, captured_text=changed, source_use_guard=guard))
        self.assertFalse(self.store.set_statement_status(statement_id, status="HELD_DUPLICATE", reason="altro"))
        self.pg._apply_file(self.pg.fresh_database_url, ROOT / "db/migrations" /
                            "20261207-add-daily-statement-source-hold.sql")
        self.assertEqual(self.store.read_statement(statement_id), before | {
            "status": SOURCE_UNAVAILABLE, "status_reason": "SOURCE_CHANGED:" + new.id,
        })
        self.assertEqual(self.store.read_statements(since="2026-11-01", status="CANDIDATE"), [])

    def test_single_model_verdict_persists_without_a_second_pass(self):
        capture = self._capture(
            "single-model", "7", fixtures.TEXT, observed="2026-12-03T10:00:00Z",
        )
        row = fixtures.statement_row(
            id="statement-single-model", capture_id=capture.id,
            claim_nature="FACTUAL", quote=fixtures.TEXT, quote_offset=0,
        )
        self.assertTrue(self.store.save_statement(
            row, capture=capture, captured_text=fixtures.TEXT,
            source_use_guard=fixtures.FakeSourceUseGuard(),
        ))
        evidence = [
            {
                "id": "evidence:ministero-2023",
                "source_id": "ministero-interno",
                "url": "https://libertaciviliimmigrazione.dlci.interno.gov.it/sites/default/files/2025-05/cruscotto_statistico_giornaliero_30-11-2023.pdf",
                "publisher": "Ministero dell'Interno — Dipartimento della Pubblica Sicurezza",
                "evidence_class": "PRIMARY_OFFICIAL_STATISTICS",
                "authoritative": True,
                "independence_group": "italy-sea-arrivals-ministero-interno",
                "content_sha256": "a" * 64,
                "data_basis_note": "Primary Ministry of Interior statistical dashboard.",
            },
            {
                "id": "evidence:ministero-2026",
                "source_id": "ministero-interno",
                "url": "https://libertaciviliimmigrazione.dlci.interno.gov.it/sites/default/files/2026-11/Cruscotto%20statistico%20giornaliero%2030-11-2026.pdf",
                "publisher": "Ministero dell'Interno — Dipartimento della Pubblica Sicurezza",
                "evidence_class": "PRIMARY_OFFICIAL_STATISTICS",
                "authoritative": True,
                "independence_group": "italy-sea-arrivals-ministero-interno",
                "content_sha256": "b" * 64,
                "data_basis_note": "Primary Ministry of Interior statistical dashboard; same publisher and provenance group as the 2023 comparison.",
            },
            {
                "id": "evidence:unhcr-2026",
                "source_id": "unhcr-italy",
                "url": "https://data.unhcr.org/en/documents/download/125090",
                "publisher": "UNHCR",
                "evidence_class": "PRIMARY_OFFICIAL_INTERNATIONAL_STATISTICS",
                "authoritative": True,
                "independence_group": "italy-sea-arrivals-unhcr-mixed-ministry-monitoring",
                "content_sha256": "c" * 64,
                "data_basis_note": "UNHCR states that figures use both Italian Ministry of Interior data and UNHCR monitoring; corroborative cross-publisher evidence, not a fully independent measurement.",
            },
        ]
        self.assertTrue(self.store.save_verdict(row["id"], {
            "verdict": "MOSTLY_TRUE",
            "explanation": "I dati del Ministero mostrano la riduzione; il rapporto UNHCR è un riscontro che usa anche dati del Ministero e monitoraggio UNHCR.",
            "evidence": evidence,
            "first_pass": {
                "claim_type": "NUMERIC_STATISTIC",
                "model_id": "opencode-go/deepseek-v4.1-flash",
                "model_receipt_id": "provider-receipt:dp638:fixture",
            },
            "check_pass": None,
            "agreement": "SINGLE_MODEL",
            "models": "opencode-go/deepseek-v4.1-flash",
            "model_calls": 1,
            "duration_seconds": 1.25,
        }))
        saved = self.store.read_verdict(row["id"])
        self.assertEqual(saved["agreement"], "SINGLE_MODEL")
        self.assertEqual(saved["model_calls"], 1)
        self.assertIsNone(saved["check_pass"])


if __name__ == "__main__":
    unittest.main()
