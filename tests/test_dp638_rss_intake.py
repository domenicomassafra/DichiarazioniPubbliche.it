import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from dichiarazioni_pubbliche.daily_capture import DiscoveredItem
from dichiarazioni_pubbliche.daily_config import SourceSpec
from dichiarazioni_pubbliche.daily_ingest import POLICY, USES, ensure_rights
from dichiarazioni_pubbliche.daily_model import (
    CliProxyModelClient, ModelRouteError, require_loopback, returned_matches,
)
from dichiarazioni_pubbliche.daily_statements import (
    ExtractedStatement, _without_stored_duplicates, attribution_holds,
    extract_statements, quote_is_complete,
)
from dichiarazioni_pubbliche.daily_transcript import transcript_text
from dichiarazioni_pubbliche.rights_registry import RightsSubject
from dichiarazioni_pubbliche.source_watcher import DiscoveredContent


URL = "https://www.esempio.it/politica/intervista"


def item(title="Intervista", publisher="Esempio"):
    return DiscoveredItem(
        SourceSpec("esempio", "Esempio", publisher, "public_rss", "https://www.esempio.it/rss"),
        DiscoveredContent("esempio", "web", "one", title, URL, "2026-12-04T09:00:00Z"),
    )


class AttributionTest(unittest.TestCase):
    def test_the_outlet_is_never_the_speaker(self):
        text = "La redazione di Esempio ha scritto: il Paese cresce."
        self.assertFalse(attribution_holds(
            "Esempio", "Esempio", URL, "Intervista", text, text.index("il Paese"),
        ))
        self.assertFalse(attribution_holds(
            "www.esempio.it", "Esempio", URL, "Intervista", text, 0,
        ))

    def test_the_name_must_sit_beside_the_quote(self):
        text = "Ada Verdi ha detto: il Paese cresce. Nessun altro parla."
        self.assertTrue(attribution_holds(
            "Ada Verdi", "Esempio", URL, "Intervista", text, text.index("il Paese"),
        ))
        far = "Ada Verdi parla qui. " + ("riempimento " * 120) + "il Paese cresce."
        self.assertFalse(attribution_holds(
            "Ada Verdi", "Esempio", URL, "Intervista", far, far.index("il Paese"),
        ))

    def test_a_historical_citation_is_not_a_statement_today(self):
        text = "Scrive Giacomo Leopardi in una lettera a sua sorella: la nostra ragione dubita."
        self.assertFalse(attribution_holds(
            "Giacomo Leopardi", "Esempio", URL, "Commento", text, text.index("la nostra"),
        ))
        dated = "Nel 1834 Ada Verdi scrisse: il Paese cresce."
        self.assertFalse(attribution_holds(
            "Ada Verdi", "Esempio", URL, "Commento", dated, dated.index("il Paese"),
        ))

    def test_a_title_alone_can_attribute_the_interview(self):
        self.assertTrue(attribution_holds(
            "Ada Verdi", "Esempio", URL, "Ada Verdi: il Paese cresce", "il Paese cresce.", 0,
        ))


class QuoteShapeTest(unittest.TestCase):
    def test_a_fragment_is_not_a_statement(self):
        text = "Ada Verdi ha detto: il Paese cresce ogni anno davvero."
        self.assertTrue(quote_is_complete("il Paese cresce ogni anno davvero", text, text.index("il Paese")))
        self.assertFalse(quote_is_complete("il Paese cresce ogni anno", text, text.index("il Paese")))
        cut = "il Paese cresce ogn"
        shifted = "x " + text
        self.assertFalse(quote_is_complete(cut, shifted, shifted.index(cut)))

    def test_a_quote_stopping_mid_word_or_on_a_filler_is_dropped(self):
        text = "Ho detto: darei una mano domani mattina, ma per l'amor di Dio siamo ecco"
        self.assertFalse(quote_is_complete(
            "darei una mano domani mattina, ma per l'amor di Dio siamo ecco", text,
            text.index("darei"),
        ))
        # exact words, but the sentence is cut mid-word
        cut = "darei una mano domani mattina, ma per"
        self.assertFalse(quote_is_complete(cut + " l", text + "una", text.index("darei")))


class DuplicateStatementTest(unittest.TestCase):
    def test_the_same_sentence_of_the_same_person_is_stored_once(self):
        store = Mock()
        store.read_statements.return_value = [{
            "speaker_name": "Ada  Verdi",
            "quote": "il Paese cresce ogni anno davvero, dice lei a tutti",
        }]
        kept = _without_stored_duplicates(store, [
            # the same sentence read again, and a shorter read of the same sentence
            ExtractedStatement("il Paese cresce ogni anno davvero, dice lei a tutti",
                               "ada verdi", "", "", "", "OPINION"),
            ExtractedStatement("il Paese cresce ogni anno davvero", "Ada Verdi", "", "", "", "OPINION"),
            ExtractedStatement("il Paese cala ogni anno invece", "Ada Verdi", "", "", "", "OPINION"),
        ], "2026-12-04")
        self.assertEqual([row.quote for row in kept], ["il Paese cala ogni anno invece"])


class ExtractionTest(unittest.TestCase):
    def test_an_outlet_as_speaker_stays_private(self):
        text = "Esempio: il Paese cresce ogni anno, dice la redazione."
        client = Mock()
        client.complete.return_value = SimpleNamespace(text=json.dumps({"statements": [{
            "quote": "il Paese cresce ogni anno, dice la redazione", "speaker": "Esempio",
            "speaker_role": "quotidiano", "moment": "par. 1", "topic": "economia",
            "nature": "OPINION",
        }]}))
        statements = extract_statements(client, "model", text, item())
        self.assertEqual([row.speaker for row in statements], [""])

    def test_a_name_beside_the_quote_is_kept(self):
        text = "Ada Verdi ha detto: il Paese cresce ogni anno, dice lei."
        client = Mock()
        client.complete.return_value = SimpleNamespace(text=json.dumps({"statements": [{
            "quote": "il Paese cresce ogni anno, dice lei", "speaker": "Ada Verdi",
            "speaker_role": "", "moment": "par. 1", "topic": "economia",
            "nature": "OPINION",
        }]}))
        statements = extract_statements(client, "model", text, item())
        self.assertEqual([row.speaker for row in statements], ["Ada Verdi"])


class ModelRouteTest(unittest.TestCase):
    def test_only_the_loopback_gateway_is_a_route(self):
        self.assertEqual(require_loopback("http://127.0.0.1:8317/v1"), "http://127.0.0.1:8317/v1")
        for base in ("https://api.example.com/v1", "http://10.0.0.2:8317/v1",
                     "http://127.0.0.1:8317/v1?key=x", "http://user@127.0.0.1:8317/v1"):
            with self.assertRaisesRegex(ModelRouteError, "NOT_LOOPBACK"):
                require_loopback(base)

    def test_the_gateway_may_drop_the_provider_prefix(self):
        self.assertTrue(returned_matches(
            "opencode-go/deepseek-v4.1-flash", "deepseek-v4.1-flash",
        ))
        self.assertTrue(returned_matches("a/b", "a/b"))
        for other in ("gpt-5", "antigravity/a/b", "", None):
            self.assertFalse(returned_matches("a/b", other))

    def test_a_missing_key_or_operation_is_refused(self):
        with self.assertRaisesRegex(ModelRouteError, "API_KEY_MISSING"):
            CliProxyModelClient(base_url="http://127.0.0.1:8317/v1", api_key=" ")
        client = CliProxyModelClient(base_url="http://127.0.0.1:8317/v1", api_key="k")
        with self.assertRaisesRegex(ModelRouteError, "OPERATION_REQUIRED"):
            client.complete("m", [{"role": "user", "content": "x"}], operation=" ", max_tokens=5)


class RightsTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 5, 10, tzinfo=timezone.utc)
        self.subject = RightsSubject("public_rss", "URL", URL, content_id="content:one")

    def test_a_current_grant_is_reused_instead_of_reissued(self):
        registry = Mock()
        current = SimpleNamespace(
            id="private-rights:one", rights_status="CLEARED", policy_version=POLICY,
            permitted_uses=USES, expires_at=(self.now + timedelta(days=10)).isoformat(),
        )
        registry.read_current.return_value = current
        self.assertIs(ensure_rights(registry, item(), "content:one", self.now), current)
        registry.record_rights.assert_not_called()

    def test_an_expired_grant_is_superseded_with_the_same_terms(self):
        registry = Mock()
        expired = SimpleNamespace(
            id="private-rights:old", rights_status="CLEARED", policy_version=POLICY,
            permitted_uses=USES, expires_at=(self.now - timedelta(days=1)).isoformat(),
        )
        registry.read_current.return_value = expired
        ensure_rights(registry, item(), "content:one", self.now)
        arguments = registry.record_rights.call_args.kwargs
        self.assertEqual(arguments["supersedes_record_id"], "private-rights:old")
        self.assertEqual(arguments["rights_status"], "CLEARED")
        self.assertIn("EXTRACT_CANDIDATES", arguments["permitted_uses"])
        self.assertEqual(arguments["subject"], self.subject)


class TranscriptTest(unittest.TestCase):
    def test_rolling_cues_collapse_into_the_spoken_words(self):
        payload = (
            "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n<v Ada>il Paese\n\n"
            "00:00:02.000 --> 00:00:03.000\n<v Ada>il Paese cresce\n\n"
            "00:00:03.000 --> 00:00:04.000\ncresce ogni anno\n"
        )
        self.assertEqual(transcript_text(payload), "il Paese cresce ogni anno")

    def test_stage_noise_is_not_spoken_words(self):
        payload = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n[applauso] >> lo dico io\n"
        self.assertEqual(transcript_text(payload), "lo dico io")


if __name__ == "__main__":
    unittest.main()
