import unittest
from dataclasses import replace

from dichiarazioni_pubbliche.daily_editor_rules import (
    POLICY, Candidate, assessment, dossier, rationale, verified_quote,
)
from dichiarazioni_pubbliche.public_schema import validate_dossier

QUOTE = "Dobbiamo investire di più nella scuola pubblica."
TEXT = f"Annuncio di oggi. «{QUOTE}» Lo ha detto Maria Rossi in conferenza."


def candidate(**overrides) -> Candidate:
    base = Candidate(
        statement_id="statement:test:1", content_id="content:test",
        capture_id="capture:test", source_id="ansa-politica",
        source_url="https://www.ansa.it/notizie/scuola", source_title="Scuola, il piano",
        source_publisher="ANSA", statement_date="2026-12-03", quote=QUOTE,
        offset=TEXT.index(QUOTE), speaker_name="Maria Rossi",
        speaker_role="Ministra dell'istruzione", topic="Scuola",
        claim_nature="OPINION", verdict=None, text=TEXT, source_family="public_rss",
        content_sha256="a" * 64, rights_id="rights:1",
        reviewed_at="2026-12-01T10:00:00+00:00",
    )
    return replace(base, **overrides)


class GeneralEditorRulesTest(unittest.TestCase):
    def test_exact_opinion_quote_yields_a_valid_dossier(self):
        row = candidate()
        quote_sha = verified_quote(row)
        self.assertEqual(assessment(row), "OPINION")
        published = dossier(row, quote_sha256=quote_sha, review_ids=["publication-review-event:x"])
        validate_dossier(published)
        self.assertEqual(published["finding"]["assessment"], "OPINION")
        self.assertEqual(published["finding"]["policy_version"], POLICY)
        self.assertIn(f"«{QUOTE}»", published["finding"]["rationale"])
        self.assertEqual(published["source"]["text_provenance"][0]["start_char"], row.offset)
        self.assertEqual(published["speaker"]["provenance"][0]["attribution_method"], "SOURCE_QUOTE")

    def test_altered_or_repeated_quote_is_refused(self):
        for altered in (
            replace(candidate(), offset=candidate().offset + 1),
            replace(candidate(), offset=0),
            replace(candidate(), text=TEXT + " " + QUOTE),
            replace(candidate(), quote=QUOTE + " "),
        ):
            with self.assertRaisesRegex(ValueError, "DP_AUTO_QUOTE_MISMATCH"):
                verified_quote(altered)

    def test_missing_or_unsafe_source_link_is_refused(self):
        for url in ("", "http://www.ansa.it/x", "https://user:pw@ansa.it/x",
                    "https:///senza-host"):
            with self.assertRaisesRegex(ValueError, "DP_AUTO_SOURCE_LINK_INVALID"):
                verified_quote(replace(candidate(), source_url=url))

    def test_missing_speaker_or_broken_date_is_refused(self):
        with self.assertRaisesRegex(ValueError, "DP_AUTO_SPEAKER_MISSING"):
            verified_quote(replace(candidate(), speaker_name="   "))
        with self.assertRaisesRegex(ValueError, "DP_AUTO_DATE_INVALID"):
            verified_quote(replace(candidate(), statement_date="3 dicembre"))

    def test_factual_claim_waits_for_the_verdict_lane(self):
        with self.assertRaisesRegex(ValueError, "DP_AUTO_FACTUAL_LANE_PENDING"):
            assessment(replace(candidate(), claim_nature="FACTUAL", verdict="TRUE"))
        with self.assertRaisesRegex(ValueError, "DP_AUTO_CLAIM_NATURE_INVALID"):
            assessment(replace(candidate(), claim_nature="PROMISE"))

    def test_private_contact_and_allegation_hold_the_record(self):
        from dichiarazioni_pubbliche.daily_editor_rules import refuse_unsafe

        with self.assertRaisesRegex(ValueError, "DP_AUTO_PRIVACY_HOLD"):
            refuse_unsafe(replace(candidate(), speaker_name="Maria Rossi m.rossi@example.org"))
        with self.assertRaisesRegex(ValueError, "DP_AUTO_RISK_HOLD"):
            refuse_unsafe(replace(candidate(), quote="Secondo me la manovra è sbagliata."))

    def test_version_is_stable_and_follows_the_rights_record(self):
        self.assertEqual(candidate().version, candidate().version)
        self.assertNotEqual(candidate().version, replace(candidate(), rights_id="rights:2").version)
        self.assertTrue(candidate().version.startswith(POLICY + ":"))

    def test_rationale_states_judgment_and_source(self):
        statement = rationale(candidate())
        self.assertIn("È un giudizio, non un fatto controllabile.", statement)
        self.assertIn("ANSA", statement)
        self.assertNotIn("2026-12-03", statement)


if __name__ == "__main__":
    unittest.main()
