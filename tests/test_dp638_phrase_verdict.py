"""DP-638 refusal proof 4: a verdict outside the six-label scale is never stored."""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "poc"))

from dichiarazioni_pubbliche import phrase_verdict as pv  # noqa: E402

MIGRATION = ROOT / "db" / "migrations" / "20261212-dp638-finding-phrase-verdict.sql"
EVIDENCE = ["https://www.istat.it/dato", "https://www.interno.gov.it/cruscotto"]


def answer(**changes):
    base = {"verdict": "MOSTLY_TRUE", "explanation": "Il dato ufficiale è vicino.",
            "evidence": [EVIDENCE[0]]}
    base.update(changes)
    return base


class PhraseVerdictContractTests(unittest.TestCase):
    def test_scale_is_exactly_the_owner_six_labels(self):
        self.assertEqual(list(pv.PHRASE_VERDICT_LABELS.values()), [
            "Vera", "In gran parte vera", "Fuorviante", "Falsa", "Non verificabile",
            "In contraddizione con sé stesso",
        ])
        self.assertNotIn("BUGIA", pv.PHRASE_VERDICTS)

    def test_valid_answer_keeps_code_label_and_given_evidence(self):
        verdict = pv.validate_model_answer(answer(), provided_evidence=EVIDENCE)
        self.assertEqual((verdict.code, verdict.label), ("MOSTLY_TRUE", "In gran parte vera"))
        self.assertEqual(verdict.evidence_refs, (EVIDENCE[0],))
        self.assertEqual(verdict.version, "phrase-verdict-v1")

    def test_out_of_scale_label_is_refused_not_converted(self):
        for label in ("PROBABILMENTE_VERA", "BUGIA", "true", "Vera", "SUPPORTED",
                      "PARTLY_TRUE", "", None, 1, " TRUE"):
            with self.subTest(label=label), self.assertRaisesRegex(
                pv.PhraseVerdictRefused, "OUT_OF_SCALE",
            ):
                pv.validate_model_answer(answer(verdict=label), provided_evidence=EVIDENCE)

    def test_answer_shape_explanation_and_evidence_are_required(self):
        cases = {
            "NOT_AN_OBJECT": ["TRUE"],
            "EXPLANATION_MISSING": answer(explanation="  "),
            "EXPLANATION_TOO_LONG": answer(explanation="x" * 4001),
            "EVIDENCE_MISSING": answer(evidence=[]),
            "EVIDENCE_NOT_PROVIDED": answer(evidence=["https://example.org/inventata"]),
        }
        for code, payload in cases.items():
            with self.subTest(code=code), self.assertRaisesRegex(pv.PhraseVerdictRefused, code):
                pv.validate_model_answer(payload, provided_evidence=EVIDENCE)

    def test_migration_is_additive_and_lists_the_same_six_codes(self):
        sql = MIGRATION.read_text(encoding="utf-8")
        self.assertNotIn("DROP COLUMN", sql)
        self.assertNotIn("UPDATE finding", sql)
        self.assertNotIn("assessment IN", sql)
        for code in pv.PHRASE_VERDICTS:
            self.assertIn(f"'{code}'", sql)
        self.assertIn(f"phrase_verdict_version = '{pv.PHRASE_VERDICT_VERSION}'", sql)


class PhraseVerdictPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests import test_rights_registry_postgres as pg_fixture

        cls.pg = pg_fixture.PrivateRightsRegistryPostgresTests
        with patch.dict(os.environ, {"LC_ALL": "C"}):
            cls.pg.setUpClass()
        cls.addClassCleanup(cls.pg.tearDownClass)
        cls.url = cls.pg.fresh_database_url
        for _ in range(2):  # repeatable
            cls.pg._apply_file(cls.url, MIGRATION)
        cls.psql("""
            INSERT INTO content_item(id, canonical_url) VALUES ('c1', 'https://example.org/a');
            INSERT INTO atomic_claim(id, content_id, normalized_claim, claim_type)
            VALUES ('claim-1', 'c1', 'Gli sbarchi sono diminuiti', 'NUMERIC_STATISTIC');
        """)

    @classmethod
    def psql(cls, sql):
        return subprocess.run(
            ["psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1", "--dbname", cls.url],
            input=sql, text=True, capture_output=True, check=False,
        )

    def insert(self, ident, verdict, version):
        values = ", ".join("NULL" if v is None else f"'{v}'" for v in (verdict, version))
        return self.psql(
            "INSERT INTO finding(id, claim_id, assessment, rationale, publication_status,"
            " policy_version, phrase_verdict, phrase_verdict_version) VALUES"
            f" ('{ident}', 'claim-1', 'SUPPORTED', 'r', 'POLICY_HOLD', 'p', {values});"
        )

    def test_database_refuses_out_of_scale_or_unversioned_verdicts(self):
        for ident, verdict, version in (
            ("f-bugia", "BUGIA", "phrase-verdict-v1"),
            ("f-prob", "PROBABILMENTE_VERA", "phrase-verdict-v1"),
            ("f-noversion", "MOSTLY_TRUE", None),
            ("f-oldversion", "TRUE", "phrase-verdict-v0"),
            ("f-orphan-version", None, "phrase-verdict-v1"),
        ):
            with self.subTest(ident=ident):
                result = self.insert(ident, verdict, version)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("finding_phrase_verdict_check", result.stderr)
        count = self.psql("SELECT count(*) FROM finding;").stdout.strip()
        self.assertEqual(count, "0")

    def test_database_accepts_the_six_codes_and_legacy_null(self):
        for code in sorted(pv.PHRASE_VERDICTS):
            self.assertEqual(self.insert(f"f-{code}", code, "phrase-verdict-v1").returncode, 0)
        self.assertEqual(self.insert("f-legacy", None, None).returncode, 0)
        self.psql("DELETE FROM finding;")


if __name__ == "__main__":
    unittest.main()
