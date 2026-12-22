import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from dichiarazioni_pubbliche.daily_capture import DiscoveredItem
from dichiarazioni_pubbliche.daily_config import SourceSpec
from dichiarazioni_pubbliche.daily_ingest import POLICY, USES, content_identifier, ensure_rights
from dichiarazioni_pubbliche.daily_model import (
    DEFAULT_MODEL, CliProxyModelClient, ModelRouteError, require_loopback, returned_matches,
)
from dichiarazioni_pubbliche.daily_statements import (
    ExtractedStatement, _without_stored_duplicates, attribution_holds,
    extract_statements, quote_is_complete,
)
from dichiarazioni_pubbliche.daily_transcript import transcript_text
from dichiarazioni_pubbliche.rights_registry import RightsSubject
from dichiarazioni_pubbliche.source_watcher import DiscoveredContent


URL = "https://www.esempio.it/politica/intervista"


def item(title="Intervista", publisher="Esempio", external_id="one"):
    return DiscoveredItem(
        SourceSpec("esempio", "Esempio", publisher, "public_rss", "https://www.esempio.it/rss"),
        DiscoveredContent("esempio", "web", external_id, title, URL, "2026-12-04T09:00:00Z"),
    )


class DailyMachineRunTest(unittest.TestCase):
    def test_records_success_and_capture_refusal(self):
        from contextlib import ExitStack, redirect_stdout, redirect_stderr
        from io import StringIO
        from unittest.mock import patch
        from dichiarazioni_pubbliche import daily_machine as machine
        from dichiarazioni_pubbliche.daily_ingest import IngestOutcome
        store = Mock()
        store.read_run.return_value = {}
        store.captured_content_ids_today.return_value = set()
        writes = []
        store.record_run.side_effect = lambda day, report, **kw: writes.append((day, dict(report), kw))
        with ExitStack() as stack:
            for name, value in {
                "DailyStore": store, "load_config": Mock(),
                "route_from_environment": ("http://127.0.0.1:8317/v1", DEFAULT_MODEL, "test"),
                "CliProxyModelClient": Mock(), "CapturePipelineStore": Mock(),
                "CaptureBodyStore": Mock(), "PrivateRightsRegistryStore": Mock(),
                "discover": ([item(), item(external_id="two")], []),
            }.items():
                stack.enter_context(patch.object(machine, name, return_value=value))
            stack.enter_context(patch.object(machine, "process_unverdict_candidates", return_value={
                "verdicts": 0, "verdicts_saved": 0, "held_statements": 0,
                "verdict_failures": 0, "verdict_skipped": 0,
                "verdict_candidates_considered": 0, "verdict_reasons": {},
            }))
            stack.enter_context(patch.object(machine, "ingest_item", side_effect=[
                IngestOutcome("EXTRACTED", capture_id="cap", statements=[{}], held_statements=2),
                IngestOutcome("CAPTURE_REFUSED", reason="CAPTURE_FETCH_FAILED"),
            ]))
            stack.enter_context(redirect_stdout(StringIO()))
            stack.enter_context(redirect_stderr(StringIO()))
            self.assertEqual(machine.main(["--limit", "2"]), 0)
        self.assertEqual(len(writes), 2)
        self.assertFalse(writes[0][2]["finished"])
        self.assertEqual(writes[0][0], writes[1][0])
        self.assertEqual(writes[1][2]["status"], "COMPLETED")
        self.assertEqual(writes[1][1]["statuses"], {"EXTRACTED": 1, "CAPTURE_REFUSED": 1})
        self.assertEqual([writes[1][1][key] for key in ("items", "captures", "statements", "held_statements", "verdicts")], [2, 1, 1, 2, 0])

    def test_a_run_whose_model_never_answered_is_recorded_as_failed(self):
        """22 December 2026: 26 refused extractions out of 26 were stored as COMPLETED."""
        from contextlib import ExitStack, redirect_stdout, redirect_stderr
        from io import StringIO
        from unittest.mock import patch
        from dichiarazioni_pubbliche import daily_machine as machine
        from dichiarazioni_pubbliche.daily_ingest import IngestOutcome
        down = IngestOutcome("EXTRACTION_REFUSED", capture_id="cap",
                             reason="DP638_MODEL_CALL_FAILED:HTTP_429:model_cooldown")
        good = IngestOutcome("EXTRACTED", capture_id="cap", statements=[{}])
        no_quote = IngestOutcome("EXTRACTION_REFUSED", capture_id="cap", reason="QUOTE_NOT_IN_SOURCE")
        for outcomes, code, status in (
            ([down, down], 1, "FAILED"), ([good, down], 0, "COMPLETED"), ([no_quote, no_quote], 0, "COMPLETED"),
        ):
            store = Mock()
            store.read_run.return_value = {}
            store.captured_content_ids_today.return_value = set()
            with ExitStack() as stack:
                for name, value in {
                    "DailyStore": store, "load_config": Mock(),
                    "route_from_environment": ("http://127.0.0.1:8317/v1", DEFAULT_MODEL, "test"),
                    "CliProxyModelClient": Mock(), "CapturePipelineStore": Mock(),
                    "CaptureBodyStore": Mock(), "PrivateRightsRegistryStore": Mock(),
                    "discover": ([item(), item(external_id="two")], []),
                }.items():
                    stack.enter_context(patch.object(machine, name, return_value=value))
                stack.enter_context(patch.object(machine, "process_unverdict_candidates", return_value={
                    "verdicts": 0, "verdicts_saved": 0, "held_statements": 0,
                    "verdict_failures": 0, "verdict_skipped": 0,
                    "verdict_candidates_considered": 0, "verdict_reasons": {},
                }))
                stack.enter_context(patch.object(machine, "ingest_item", side_effect=outcomes))
                stack.enter_context(redirect_stdout(StringIO()))
                stack.enter_context(redirect_stderr(StringIO()))
                self.assertEqual(machine.main(["--limit", "2"]), code)
            self.assertEqual(store.record_run.call_args.kwargs["status"], status)

    def test_daily_machine_skips_content_already_captured_today(self):
        from contextlib import redirect_stdout, redirect_stderr
        from io import StringIO
        from unittest.mock import patch
        from dichiarazioni_pubbliche import daily_machine as machine
        store = Mock()
        store.read_run.return_value = {}
        store.captured_content_ids_today.return_value = {content_identifier("esempio", "one")}
        writes = []
        store.record_run.side_effect = lambda day, report, **kw: writes.append((day, dict(report), kw))
        config = Mock()
        config.limit.return_value = 30
        config.get.side_effect = lambda key, default=None: default
        with patch.object(machine, "DailyStore", return_value=store), \
             patch.object(machine, "load_config", return_value=config), \
             patch.object(machine, "route_from_environment", return_value=(
                 "http://127.0.0.1:8317/v1", DEFAULT_MODEL, "test"
             )), \
             patch.object(machine, "CliProxyModelClient", return_value=Mock()), \
             patch.object(machine, "CapturePipelineStore"), \
             patch.object(machine, "CaptureBodyStore"), \
             patch.object(machine, "PrivateRightsRegistryStore"), \
             patch.object(machine, "discover", return_value=([item()], [])), \
             patch.object(machine, "ingest_item") as ingest, \
             patch.object(machine, "process_unverdict_candidates", return_value={
                 "verdicts": 0, "verdicts_saved": 0, "held_statements": 0,
                 "verdict_failures": 0, "verdict_skipped": 0,
                 "verdict_candidates_considered": 0, "verdict_reasons": {},
             }), \
             redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(machine.main(["--database-url", "postgresql:///test"]), 0)
        ingest.assert_not_called()
        self.assertEqual(writes[-1][1]["skipped_existing_captures"], 1)

    def test_records_failure_when_route_setup_fails(self):
        from unittest.mock import patch
        from dichiarazioni_pubbliche import daily_machine as machine
        store = Mock()
        store.read_run.return_value = {}
        with patch.object(machine, "DailyStore", return_value=store), \
                patch.object(machine, "load_config", side_effect=ValueError("test failure")):
            with self.assertRaisesRegex(ValueError, "test failure"):
                machine.main([])
        self.assertEqual(store.record_run.call_count, 2)
        self.assertEqual(store.record_run.call_args.kwargs["status"], "FAILED")
        self.assertTrue(store.record_run.call_args.kwargs["finished"])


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

    def test_a_gateway_refusal_keeps_its_status_and_code_but_not_its_text(self):
        import urllib.error
        from io import BytesIO
        from unittest.mock import patch
        client = CliProxyModelClient(base_url="http://127.0.0.1:8317/v1", api_key="k")
        for body, reason in (
            (b'{"error":{"code":"model_cooldown","message":"api_key=abc"}}', "HTTP_429:model_cooldown"),
            (b"<html>busy</html>", "HTTP_429"), (b'{"error":{"code":"free text with key abc"}}', "HTTP_429"),
        ):
            error = urllib.error.HTTPError("http://127.0.0.1", 429, "Too Many", {}, BytesIO(body))
            with patch("urllib.request.urlopen", side_effect=error), self.assertRaises(ModelRouteError) as caught:
                client.complete(DEFAULT_MODEL, [{"role": "user", "content": "x"}], operation="VERDICT", max_tokens=5)
            self.assertEqual(str(caught.exception), "DP638_MODEL_CALL_FAILED:" + reason)

    def test_a_missing_key_or_operation_is_refused(self):
        with self.assertRaisesRegex(ModelRouteError, "API_KEY_MISSING"):
            CliProxyModelClient(base_url="http://127.0.0.1:8317/v1", api_key=" ")
        client = CliProxyModelClient(base_url="http://127.0.0.1:8317/v1", api_key="k")
        with self.assertRaisesRegex(ModelRouteError, "OPERATION_REQUIRED"):
            client.complete(DEFAULT_MODEL, [{"role": "user", "content": "x"}], operation=" ", max_tokens=5)
        with self.assertRaisesRegex(ModelRouteError, "MODEL_ID_NOT_AUTHORIZED"):
            client.complete("another-model", [{"role": "user", "content": "x"}], operation="VERDICT", max_tokens=5)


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

    def test_transcript_enables_existing_node_and_refuses_missing_subtitles(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from dichiarazioni_pubbliche import daily_transcript as transcript
        with TemporaryDirectory() as directory:
            binary = Path(directory) / "yt-dlp"
            node = Path(directory) / "node"
            binary.touch()
            node.touch()
            with patch.object(transcript.shutil, "which", side_effect=[str(binary), str(node)]), \
                    patch.object(transcript.subprocess, "run") as run:
                with self.assertRaisesRegex(transcript.TranscriptUnavailable, "SUBTITLES_MISSING"):
                    transcript.transcript_fetcher("https://www.youtube.com/watch?v=test")
            args = run.call_args.args[0]
            self.assertEqual(args[1:3], ["--js-runtimes", f"node:{node}"])
            self.assertIn("--skip-download", args)

    def test_stage_noise_is_not_spoken_words(self):
        payload = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n[applauso] >> lo dico io\n"
        self.assertEqual(transcript_text(payload), "lo dico io")


if __name__ == "__main__":
    unittest.main()
