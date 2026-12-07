import hashlib
import json
import shutil
import socket
import subprocess
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import Mock

from dichiarazioni_pubbliche.capture_body_loss import record_body_loss
from dichiarazioni_pubbliche.capture_pipeline import CaptureBodyStore, CapturePipelineError, CapturePipelineStore

ROOT = Path(__file__).resolve().parents[1]


class CaptureBodyLossTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.body_store = CaptureBodyStore(Path(self.tmp.name))
        self.sha = hashlib.sha256(b"original").hexdigest()
        self.ref = self.body_store._relative_ref("capture:original")
        self.store = Mock()
        self.store.find_capture.return_value = {
            "id": "capture:original", "body_ref": self.ref,
            "body_purged_at": None, "status": "CAPTURED", "observed_at": "2020-01-01T00:00:00Z",
        }
        self.store.run.return_value = "QUARANTINED"
        self.args = dict(capture_id="capture:original", content_id="content:original",
                         sha256=self.sha, incident_date=date.today() - timedelta(days=1), evidence_ref="incident:loss")

    def test_missing_body_records_loss_without_purge_or_rewriting_identity(self):
        self.assertEqual(record_body_loss(self.store, self.body_store, **self.args), "QUARANTINED")
        sql, = self.store.run.call_args.args
        self.assertIn("UPDATE content_capture SET status='QUARANTINED'", sql)
        self.assertNotIn("SET body_ref", sql)
        self.assertNotIn("SET observed_at", sql)
        receipt = json.loads(self.store.run.call_args.kwargs["receipt"])
        self.assertEqual(receipt["incident_date"], self.args["incident_date"].isoformat())
        self.assertEqual(receipt["content_sha256"], self.sha)

    def test_present_or_corrupt_body_is_not_recorded_as_lost(self):
        self.body_store.write(capture_id="capture:original", body=b"original", content_sha256=self.sha)
        with self.assertRaisesRegex(ValueError, "BODY_LOSS_BODY_PRESENT"):
            record_body_loss(self.store, self.body_store, **self.args)
        self.body_store.path(self.ref).write_bytes(b"corrupt")
        with self.assertRaisesRegex(CapturePipelineError, "BODY_FILE_HASH_MISMATCH"):
            record_body_loss(self.store, self.body_store, **self.args)
        self.store.run.assert_not_called()

    def test_purged_capture_and_database_conflict_are_refused(self):
        self.store.find_capture.return_value["body_purged_at"] = "2026-12-06T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "BODY_LOSS_CAPTURE_NOT_ELIGIBLE"):
            record_body_loss(self.store, self.body_store, **self.args)
        self.store.run.assert_not_called()
        self.store.find_capture.return_value["body_purged_at"] = None
        self.store.run.return_value = "CONFLICT"
        with self.assertRaisesRegex(ValueError, "BODY_LOSS_RECORD_CONFLICT"):
            record_body_loss(self.store, self.body_store, **self.args)

    def test_loss_before_capture_is_refused(self):
        with self.assertRaisesRegex(ValueError, "BODY_LOSS_INCIDENT_BEFORE_CAPTURE"):
            record_body_loss(self.store, self.body_store, **{**self.args, "incident_date": date(2019, 1, 1)})
        self.store.run.assert_not_called()

    def test_invalid_body_path_is_not_a_loss(self):
        target = self.body_store.path(self.ref)
        target.mkdir(parents=True)
        with self.assertRaises(CapturePipelineError):
            record_body_loss(self.store, self.body_store, **self.args)
        target.rmdir()
        target.symlink_to(target.parent / "missing")
        with self.assertRaises(CapturePipelineError):
            record_body_loss(self.store, self.body_store, **self.args)
        self.store.run.assert_not_called()

    def test_disappeared_storage_root_is_not_a_loss(self):
        self.body_store.root.rmdir()
        with self.assertRaises(CapturePipelineError):
            record_body_loss(self.store, self.body_store, **self.args)
        self.store.run.assert_not_called()

    def test_blank_evidence_and_future_incident_are_refused(self):
        for override in ({"evidence_ref": " "}, {"incident_date": date.today() + timedelta(days=2)}):
            with self.subTest(override=override), self.assertRaisesRegex(ValueError, "BODY_LOSS_EVIDENCE_OR_DATE_INVALID"):
                record_body_loss(self.store, self.body_store, **{**self.args, **override})
        self.store.run.assert_not_called()

    def test_incident_date_uses_rome_timezone(self):
        self.store.find_capture.return_value["observed_at"] = "2020-01-01T23:30:00Z"
        with self.assertRaisesRegex(ValueError, "BODY_LOSS_INCIDENT_BEFORE_CAPTURE"):
            record_body_loss(self.store, self.body_store, **{**self.args, "incident_date": date(2020, 1, 1)})
        self.store.run.assert_not_called()


@unittest.skipUnless(all(shutil.which(x) for x in ("initdb", "pg_ctl", "psql")), "PostgreSQL unavailable")
class PersistedBodyLossTests(unittest.TestCase):
    def test_loss_event_and_quarantine_are_atomic_and_idempotent(self):
        with tempfile.TemporaryDirectory(prefix="dp-loss-", dir="/tmp") as tmp:
            root = Path(tmp)
            data = root / "data"
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            def command(*args):
                subprocess.run(args, check=True, capture_output=True, text=True)
            command("initdb", "-D", str(data), "--username=postgres", "--auth=trust", "--no-locale")
            command("pg_ctl", "-D", str(data), "-l", str(root / "pg.log"), "-o",
                    f"-F -p {port} -h 127.0.0.1 -k {tmp}", "-w", "start")
            try:
                store = CapturePipelineStore(f"postgresql://postgres@127.0.0.1:{port}/postgres")
                store.run((ROOT / "db/schema.v1.sql").read_text())
                store.run((ROOT / "db/migrations/20261207-add-capture-body-loss-event.sql").read_text())
                body = CaptureBodyStore(root / "bodies")
                sha = hashlib.sha256(b"original").hexdigest()
                ref = body._relative_ref("capture:original")
                store.run("""
                    INSERT INTO content_item (id, canonical_url, title)
                    VALUES ('content:original','https://example.org','Original');
                    INSERT INTO content_capture
                    (id,content_id,observed_at,final_url,content_sha256,body_ref,retrieval_method,retrieval_version)
                    VALUES ('capture:original','content:original','2020-01-01T00:00:00Z',
                            'https://example.org',:'sha',:'ref','fixture','1');
                """, sha=sha, ref=ref)
                before = store.find_capture("content:original", sha)
                args = dict(capture_id="capture:original", content_id="content:original",
                            sha256=sha, incident_date=date(2020, 1, 2), evidence_ref="test:incident")
                self.assertEqual(record_body_loss(store, body, **args), "QUARANTINED")
                self.assertEqual(record_body_loss(store, body, **args), "QUARANTINED")
                after = store.find_capture("content:original", sha)
                self.assertEqual(after, {**before, "status": "QUARANTINED"})
                event = json.loads(store.run("""
                    SELECT json_agg(json_build_object('type',event_type,'receipt',receipt,
                    'created_after_incident',created_at > '2020-01-02T00:00:00Z'))::text
                    FROM capture_lifecycle_event;
                """))
                self.assertEqual(len(event), 1)
                self.assertEqual(event[0]["type"], "BODY_LOST")
                self.assertEqual(event[0]["receipt"]["incident_date"], "2020-01-02")
                self.assertTrue(event[0]["created_after_incident"])
            finally:
                command("pg_ctl", "-D", str(data), "-m", "fast", "-w", "stop")
