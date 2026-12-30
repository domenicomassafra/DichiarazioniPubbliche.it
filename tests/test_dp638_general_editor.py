import unittest
from dataclasses import replace

from dichiarazioni_pubbliche.daily_editor_rules import (
    DAILY_FACTUAL_CLAIM_TYPES, FACT_POLICY, POLICY, Candidate, assessment, dossier,
    rationale, valid_cross_publisher_official_evidence, verified_quote,
)
from dichiarazioni_pubbliche.daily_model import DEFAULT_MODEL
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
    return tuple({
        "id": f"evidence:{index}",
        "source_id": source_id,
        "url": url,
        "publisher": publisher,
        "evidence_class": evidence_class,
        "authoritative": True,
        "content_sha256": f"{index:064x}",
        "fetched_at": "2026-12-10T12:00:00Z",
        "independence_group": independence_group,
        "data_basis_note": data_basis_note,
        "excerpt": "Official statistical record.",
    } for index, (source_id, publisher, evidence_class, url, independence_group, data_basis_note) in enumerate(sources, start=1))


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

    def test_factual_claim_requires_single_model_receipt_and_official_evidence(self):
        evidence = cross_publisher_evidence()
        fact = replace(
            candidate(), claim_nature="FACTUAL", verdict="MOSTLY_TRUE",
            claim_type="NUMERIC_STATISTIC",
            verdict_explanation="I dati del Ministero mostrano la riduzione; il rapporto UNHCR è un riscontro che usa anche dati del Ministero e monitoraggio UNHCR.",
            verdict_evidence=evidence, model_id=DEFAULT_MODEL,
            verdict_receipt_id="provider-receipt:dp638:test", verdict_receipt_verified=True,
            agreement="SINGLE_MODEL", models=DEFAULT_MODEL, model_calls=1, check_pass=None,
        )
        self.assertEqual(assessment(fact), "PARTLY_TRUE")
        published = dossier(
            fact, quote_sha256=verified_quote(fact),
            review_ids=["publication-review-event:factual"],
        )
        validate_dossier(published)
        with self.assertRaisesRegex(ValueError, "FACTUAL_VERDICT_UNCERTAIN"):
            assessment(replace(fact, verdict="MISLEADING"))
        self.assertIsNone(published["evidence"][1]["publication_date"])
        contrary = dossier(replace(fact, verdict="FALSE"), quote_sha256=verified_quote(fact),
                           review_ids=["publication-review-event:factual"])
        self.assertTrue(all(item["relation"] == "CONTRADICT" for item in contrary["evidence"][1:]))
        self.assertEqual(published["finding"]["policy_version"], FACT_POLICY)
        self.assertEqual(published["claim_type"], "NUMERIC_STATISTIC")
        self.assertTrue(published["claim_contract"]["check_worthy"])
        self.assertEqual(len(published["evidence"]), 4)
        with self.assertRaisesRegex(ValueError, "FACTUAL_PROVENANCE_CAVEAT_OMITTED"):
            assessment(replace(fact, verdict_explanation="La riduzione è confermata."))
        with self.assertRaisesRegex(ValueError, "FACTUAL_VERDICT_RECEIPT_INVALID"):
            assessment(replace(fact, verdict_receipt_verified=False))
        with self.assertRaisesRegex(ValueError, "FACTUAL_VERDICT_UNCERTAIN"):
            assessment(replace(fact, verdict="NOT_VERIFIABLE"))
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
        fact = replace(
            candidate(), claim_nature="FACTUAL", verdict="TRUE",
            claim_type="NUMERIC_STATISTIC", verdict_explanation="Verificato.",
            verdict_evidence=cross_publisher_evidence(),
            model_id=DEFAULT_MODEL, verdict_receipt_id="receipt:1",
            verdict_receipt_verified=True, agreement="SINGLE_MODEL",
            models=DEFAULT_MODEL, model_calls=1,
        )
        self.assertTrue(fact.version.startswith(FACT_POLICY + ":"))
        self.assertNotEqual(
            fact.version,
            replace(
                fact,
                verdict_evidence=tuple(
                    {**row, "content_sha256": "f" * 64} if index == 0 else row
                    for index, row in enumerate(cross_publisher_evidence())
                ),
            ).version,
        )

    def test_factual_lane_allows_canonical_facts_but_excludes_non_facts_and_motives(self):
        self.assertIn("NUMERIC_STATISTIC", DAILY_FACTUAL_CLAIM_TYPES)
        self.assertIn("HISTORICAL_CLAIM", DAILY_FACTUAL_CLAIM_TYPES)
        self.assertIn("POLITICAL_ATTRIBUTION", DAILY_FACTUAL_CLAIM_TYPES)
        for excluded in (
            "ELECTION_PREDICTION", "GROUP_MOTIVE", "MOTIVE_ATTRIBUTION",
            "VALUE_JUDGMENT", "RHETORICAL_GENERALIZATION",
        ):
            self.assertNotIn(excluded, DAILY_FACTUAL_CLAIM_TYPES)

    def test_several_official_urls_from_one_publisher_are_not_independent(self):
        evidence = list(cross_publisher_evidence())
        for row in evidence:
            row["source_id"] = "ministero-interno"
            row["publisher"] = "Ministero dell'Interno"
        self.assertFalse(valid_cross_publisher_official_evidence(evidence))

    def test_same_document_mirrored_by_two_publishers_is_not_independent(self):
        evidence = list(cross_publisher_evidence())
        evidence[2]["content_sha256"] = evidence[0]["content_sha256"]
        self.assertFalse(valid_cross_publisher_official_evidence(evidence))

    def test_rationale_states_judgment_and_source(self):
        statement = rationale(candidate())
        self.assertIn("È un giudizio, non un fatto controllabile.", statement)
        self.assertIn("ANSA", statement)
        self.assertNotIn("2026-12-03", statement)


if __name__ == "__main__":
    unittest.main()
