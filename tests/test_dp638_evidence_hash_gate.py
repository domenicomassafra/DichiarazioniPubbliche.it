"""DP-638 refusal proof 1: primary evidence with a missing or wrong hash cannot count."""
import hashlib
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "poc"))

from dichiarazioni_pubbliche.evidence_hash_gate import (  # noqa: E402
    HASH_NEED_REASON, HASH_VERIFIED_MARK, CapturedEvidence, captured_from_cache, assess_with_verified_hashes, hash_rejection,
)
from dichiarazioni_pubbliche.source_intelligence import (  # noqa: E402
    evidence_item_from_row, load_source_intelligence_contract,
)

BODY = b"ISTAT, tasso di occupazione luglio 2026: 63,2%"


class EvidenceHashGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = load_source_intelligence_contract()

    def item(self, evidence_id="e:1", source_id="istat-sdmx"):
        return evidence_item_from_row({
            "evidence_id": evidence_id, "source_id": source_id,
            "publication_date": "2026-09-01", "reference_period": "2026-07",
            "metric": "employment_rate_pct", "unit": "percent",
            "dimensions": {"population": "ALL", "geography": "IT"},
            "value_numeric": 63.2, "independence_group": source_id,
            "rights_status": "UNKNOWN", "status": "APPROVED",
            "metadata": {"evidence_source_id": source_id},
        }, self.contract)

    def assess(self, items, captured):
        return assess_with_verified_hashes(
            evidence=items, captured=captured, target_type="ATOMIC_CLAIM",
            target_id="claim:test", claim_type="NUMERIC_STATISTIC",
            statement_date="2026-09-04", contract=self.contract,
            claim_requirements={
                "metric": "employment_rate_pct", "unit": "percent", "population": "ALL",
                "geography": "IT", "reference_period": "2026-07",
            },
        )

    def captured(self, sha, body=BODY, evidence_id="e:1"):
        return {evidence_id: CapturedEvidence(evidence_id, sha, body)}

    def assertRefused(self, result, reason):
        self.assertNotEqual(result.status, "SUFFICIENT_FOR_RULE")
        self.assertEqual(result.qualifying_evidence_ids, ())
        self.assertIn({"evidence_id": "e:1", "reason": reason}, result.rejected_evidence)
        self.assertIn(HASH_NEED_REASON, [n.reason for n in result.coverage_need_candidates])
        self.assertIn(HASH_NEED_REASON, result.rationale_codes)

    def test_verified_official_evidence_is_sufficient(self):
        result = self.assess([self.item()], self.captured(hashlib.sha256(BODY).hexdigest()))
        self.assertEqual(result.status, "SUFFICIENT_FOR_RULE")
        self.assertEqual(result.qualifying_evidence_ids, ("e:1",))
        self.assertNotIn(HASH_NEED_REASON, result.rationale_codes)

    def test_null_hash_is_never_sufficient(self):
        self.assertRefused(self.assess([self.item()], self.captured(None)), "EVIDENCE_HASH_MISSING")

    def test_hash_of_other_bytes_is_never_sufficient(self):
        wrong = hashlib.sha256(b"un altro documento").hexdigest()
        self.assertRefused(self.assess([self.item()], self.captured(wrong)), "EVIDENCE_HASH_MISMATCH")

    def test_malformed_hash_and_missing_body_are_refused(self):
        self.assertRefused(self.assess([self.item()], self.captured("ABC")), "EVIDENCE_HASH_INVALID")
        good = hashlib.sha256(BODY).hexdigest()
        self.assertRefused(self.assess([self.item()], self.captured(good, body=None)),
                           "EVIDENCE_BODY_MISSING")

    def test_cited_but_never_captured_url_is_refused(self):
        self.assertRefused(self.assess([self.item()], {}), "EVIDENCE_NOT_CAPTURED")

    def test_one_bad_item_does_not_poison_a_verified_one(self):
        good = hashlib.sha256(BODY).hexdigest()
        captured = {**self.captured(good), **self.captured(None, evidence_id="e:2")}
        result = self.assess([self.item(), self.item("e:2")], captured)
        self.assertEqual(result.status, "SUFFICIENT_FOR_RULE")
        self.assertEqual(result.qualifying_evidence_ids, ("e:1",))
        self.assertIn({"evidence_id": "e:2", "reason": "EVIDENCE_HASH_MISSING"},
                      result.rejected_evidence)
        self.assertNotIn(HASH_NEED_REASON, [n.reason for n in result.coverage_need_candidates])

    def test_another_items_capture_cannot_vouch(self):
        # Codex review: e:1 mapped to e:other's consistent bytes must not count.
        good = hashlib.sha256(BODY).hexdigest()
        captured = {"e:1": CapturedEvidence("e:other", good, BODY)}
        self.assertRefused(self.assess([self.item()], captured), "EVIDENCE_CAPTURE_MISMATCH")

    def test_checked_assessment_has_its_own_identity_and_mark(self):
        # Codex review: the database dedups by ID, so a checked set must not reuse it.
        from dichiarazioni_pubbliche.source_intelligence import assess_evidence_set
        good = hashlib.sha256(BODY).hexdigest()
        checked = self.assess([self.item()], self.captured(good))
        missing = self.assess([self.item()], self.captured(None))
        wrong = self.assess([self.item()], self.captured("0" * 64))
        plain = assess_evidence_set(
            evidence=[self.item()], target_type="ATOMIC_CLAIM", target_id="claim:test",
            claim_type="NUMERIC_STATISTIC", statement_date="2026-09-04",
            contract=self.contract, claim_requirements={
                "metric": "employment_rate_pct", "unit": "percent", "population": "ALL",
                "geography": "IT", "reference_period": "2026-07"})
        self.assertEqual(len({plain.id, checked.id, missing.id, wrong.id}), 4)
        self.assertNotEqual(plain.input_fingerprint, checked.input_fingerprint)
        self.assertIn(HASH_VERIFIED_MARK, checked.rationale_codes)

    def test_cache_reader_pairs_recorded_hash_with_cached_bytes(self):
        good = hashlib.sha256(BODY).hexdigest()
        store = SimpleNamespace(run=lambda sql, ids: json.dumps(
            {"e:1": good, "e:2": None, "e:3": "0" * 64}))
        files = {good: BODY}
        def read(sha):
            if sha not in files:
                raise FileNotFoundError(sha)  # also the race: removed after the lookup
            return files[sha]
        cache = SimpleNamespace(body_path=lambda sha: SimpleNamespace(read_bytes=lambda: read(sha)))
        got = captured_from_cache(store, cache, ["e:3", "e:1", "e:2", "e:4"])
        self.assertIsNone(hash_rejection(got["e:1"], "e:1"))
        self.assertEqual(hash_rejection(got["e:2"], "e:2"), "EVIDENCE_HASH_MISSING")
        self.assertEqual(hash_rejection(got["e:3"], "e:3"), "EVIDENCE_BODY_MISSING")
        self.assertEqual(hash_rejection(got["e:4"], "e:4"), "EVIDENCE_HASH_MISSING")
        # Refusal: without an evidence cache nothing can be verified.
        none = captured_from_cache(store, None, ["e:1"])
        self.assertEqual(hash_rejection(none["e:1"], "e:1"), "EVIDENCE_BODY_MISSING")
        self.assertEqual(captured_from_cache(store, cache, []), {})

    def test_hash_rejection_reasons(self):
        good = hashlib.sha256(BODY).hexdigest()
        self.assertIsNone(hash_rejection(CapturedEvidence("e", good, BODY)))
        self.assertEqual(hash_rejection(CapturedEvidence("e", " " + good + " ", BODY)),
                         "EVIDENCE_HASH_INVALID")  # Codex review: never cleaned before the check
        self.assertEqual(hash_rejection(CapturedEvidence("e", good.upper(), BODY)),
                         "EVIDENCE_HASH_INVALID")


if __name__ == "__main__":
    unittest.main()
