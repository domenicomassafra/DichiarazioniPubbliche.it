"""DP-638 stage 1 refusal proofs: ambiguous quote and unverified media stay HELD."""
import hashlib
import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "poc"))

from dichiarazioni_pubbliche import statement_first_stage1 as stage1  # noqa: E402
from dichiarazioni_pubbliche.capture_pipeline import CapturePipelineError  # noqa: E402

QUOTE = "gli sbarchi sono diminuiti del sessanta per cento rispetto al 2023"
LEAD = "Roma, 10 dicembre. Il ministro Mario Rossi ha detto alla Camera: "
TEXT = LEAD + QUOTE + ". Poi ha parlato d'altro.\n\nSecondo paragrafo senza citazioni."


def sha(value):
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def source(text=TEXT, **changes):
    base = stage1.CapturedSource(
        content_sha256=sha(text), body=text.encode(), recorded_text_sha256=sha(text), text=text,
        capture_status="CAPTURED", rights_status="CLEARED", hold_status="NONE",
        is_media=False, captured_on="2026-12-10", rights_hold=None,
    )
    return replace(base, **changes)


def row(text=TEXT, **changes):
    base = stage1.StatementRow(
        statement_id="statement:test", quote=QUOTE, quote_offset=text.find(QUOTE),
        claim_nature="FACTUAL", speaker_name="Mario Rossi", speaker_role="ministro",
        statement_date="2026-12-10", source_publisher="Agenzia Esempio",
        source_url="https://www.esempio.it/a",
    )
    return replace(base, **changes)


def decide(text=TEXT, quote=QUOTE, **changes):
    return stage1.evaluate(row(text, quote=quote, quote_offset=text.index(quote), **changes),
                           source(text))


class Stage1Tests(unittest.TestCase):
    def assertHeld(self, decision, code, need=None):
        self.assertEqual((decision.status, decision.reason_code), ("HELD", code))
        self.assertEqual(decision.coverage_need_type, need)
        # A HELD candidate carries no span: no passage, claim, verdict or finding.
        self.assertFalse(decision.verified or decision.claim_candidate_allowed)
        self.assertEqual((decision.start_char, decision.end_char), (-1, -1))
        self.assertEqual(decision.statement_text_sha256, "")

    def test_exact_factual_quote_is_verified_with_its_span(self):
        decision = stage1.evaluate(row(), source())
        start = TEXT.index(QUOTE)
        self.assertEqual(decision.status, "VERIFIED_FACTUAL")
        self.assertTrue(decision.claim_candidate_allowed)
        self.assertEqual((decision.start_char, decision.end_char), (start, start + len(QUOTE)))
        self.assertEqual(decision.statement_text_sha256, sha(QUOTE))
        self.assertEqual((decision.source_sha256, decision.date_basis),
                         (sha(TEXT), "SOURCE_PUBLICATION_DATE"))

    def test_opinion_is_verified_but_never_split_into_claims(self):
        decision = stage1.evaluate(row(claim_nature="OPINION"), source())
        self.assertEqual(decision.status, "VERIFIED_OPINION")
        self.assertFalse(decision.claim_candidate_allowed)

    # Refusal proof 2 of the design: ambiguous quote without the exact sentence.
    def test_quote_absent_or_offset_on_other_words_is_held(self):
        absent = stage1.evaluate(row(quote=QUOTE.replace("sessanta", "settanta")), source())
        self.assertHeld(absent, "QUOTE_NOT_IN_SOURCE")
        self.assertHeld(stage1.evaluate(row(quote_offset=3), source()), "QUOTE_OFFSET_MISMATCH")
        for bad in (True, -1, "12"):
            self.assertHeld(stage1.evaluate(row(quote_offset=bad), source()), "QUOTE_OFFSET_INVALID")

    def test_repeated_quote_needs_a_locator(self):
        twice = TEXT + " Mario Rossi ha ripetuto: " + QUOTE + "."
        self.assertHeld(stage1.evaluate(row(twice, quote_offset=None), source(twice)),
                        "QUOTE_AMBIGUOUS_NO_LOCATOR")
        located = stage1.evaluate(row(twice, quote_offset=twice.rindex(QUOTE)), source(twice))
        self.assertEqual((located.status, located.start_char),
                         ("VERIFIED_FACTUAL", twice.rindex(QUOTE)))

    def test_spliced_cut_or_negated_quote_is_held(self):
        spliced = "gli sbarchi sono diminuiti […] rispetto al 2023"
        self.assertHeld(stage1.evaluate(row(quote=spliced), source()), "QUOTE_NOT_CONTIGUOUS")
        self.assertHeld(stage1.evaluate(row(quote="  "), source()), "QUOTE_EMPTY")
        negated = LEAD + "Non " + QUOTE + "."
        self.assertHeld(decide(negated), "QUOTE_START_MID_SENTENCE")
        self.assertHeld(decide(quote="gli sbarchi sono diminuiti del sessanta per cento"),
                        "QUOTE_END_MID_SENTENCE")
        comma = TEXT.replace("2023.", "2023, ma soltanto in Sicilia.")
        self.assertHeld(decide(comma), "QUOTE_END_MID_SENTENCE")
        self.assertHeld(decide(TEXT.replace("2023.", "2023 per."), quote=QUOTE + " per"),
                        "QUOTE_INCOMPLETE")

    # Refusal proof 3 of the design: media without a verified transcript.
    def test_media_without_verified_transcript_is_held(self):
        for method in (None, "AUTO_CAPTION", "ASR_UNREVIEWED"):
            media = source(is_media=True, transcript_method=method, media_timecode="00:01:02")
            self.assertHeld(stage1.evaluate(row(), media),
                            "MEDIA_TRANSCRIPT_NOT_VERIFIED", "ORIGINAL_MEDIA")

    def test_media_needs_valid_timecode_and_speaker_proof(self):
        media = source(is_media=True, transcript_method="OFFICIAL_TRANSCRIPT",
                       media_speaker_verified=True)
        for code in (None, "25:99:99", "00:12:40-00:12:31", "12m"):
            self.assertHeld(stage1.evaluate(row(), replace(media, media_timecode=code)),
                            "MEDIA_TIMECODE_INVALID", "ORIGINAL_MEDIA")
        timed = replace(media, media_timecode="00:12:31-00:12:40")
        self.assertEqual(stage1.evaluate(row(), timed).status, "VERIFIED_FACTUAL")
        self.assertHeld(stage1.evaluate(row(), replace(timed, media_speaker_verified=False)),
                        "MEDIA_SPEAKER_PROOF_MISSING", "ATTRIBUTION_GAP")

    def test_source_hash_rights_and_daily_hold_are_checked_again(self):
        cases = {
            "SOURCE_HASH_MISSING_OR_INVALID": dict(content_sha256=""),
            "SOURCE_HASH_MISMATCH": dict(body=b"changed"),
            "SOURCE_TEXT_NOT_REPRODUCIBLE": dict(recorded_text_sha256=sha("other")),
            "SOURCE_RIGHTS_OR_STATE_BLOCKED": dict(capture_status="QUARANTINED"),
            "SOURCE_RIGHTS_EXPIRED": dict(rights_hold="RIGHTS_EXPIRED"),
            "SOURCE_RIGHTS_NOT_CHECKED": dict(rights_hold="RIGHTS_NOT_CHECKED"),
        }
        for code, changes in cases.items():
            self.assertHeld(stage1.evaluate(row(), source(**changes)), code)
        self.assertHeld(stage1.evaluate(row(daily_status="HELD_SOURCE_UNAVAILABLE"), source()),
                        "DAILY_HELD_SOURCE_UNAVAILABLE")

    def test_speaker_must_be_named_beside_the_quote(self):
        gap = "ATTRIBUTION_GAP"
        for name, code in (("", "SPEAKER_MISSING"), ("Rossi", "SPEAKER_NAME_INCOMPLETE"),
                           ("Luca Rossi", "SPEAKER_NOT_IN_SOURCE"),
                           ("Agenzia Esempio", "SPEAKER_IS_THE_SOURCE")):
            self.assertHeld(stage1.evaluate(row(speaker_name=name), source()), code, gap)
        other = "Roma. Mario Rossi ascolta. Anna Verdi ha detto alla Camera: " + QUOTE + "."
        self.assertHeld(decide(other), "SPEAKER_NOT_BESIDE_QUOTE", gap)
        after = "Roma. «" + QUOTE + "», ha detto il ministro Mario Rossi."
        self.assertEqual(decide(after).status, "VERIFIED_FACTUAL")
        role = "Roma. Mario Rossi era in Aula. «" + QUOTE + "», ha spiegato il ministro."
        self.assertEqual(decide(role).status, "VERIFIED_FACTUAL")
        swap = "Roma. Mario Rossi ascolta. Il ministro Anna Verdi ha detto: " + QUOTE + "."
        self.assertHeld(decide(swap), "SPEAKER_NOT_BESIDE_QUOTE", gap)
        unnamed = "Roma. Il ministro ha detto: " + QUOTE + ". Parla Mario Rossi."
        self.assertHeld(decide(unnamed), "SPEAKER_NOT_BESIDE_QUOTE", gap)
        namesake = "Il ministro Mario Rossi ascoltava. Luca Rossi ha dichiarato: " + QUOTE + "."
        self.assertHeld(decide(namesake), "SPEAKER_NOT_BESIDE_QUOTE", gap)
        self.assertHeld(stage1.evaluate(row(speaker_role="presidente del Consiglio"), source()),
                        "SPEAKER_ROLE_NOT_IN_SOURCE", gap)
        self.assertHeld(stage1.evaluate(row(speaker_role=" "), source()),
                        "SPEAKER_ROLE_MISSING", gap)

    def test_attribution_after_quote(self):
        prefix = "Il ministro Mario Rossi ascolta. «" + QUOTE + "», "
        self.assertHeld(decide(prefix + "disse Luca Rossi."), "SPEAKER_NOT_BESIDE_QUOTE", "ATTRIBUTION_GAP")
        self.assertHeld(decide(prefix + "disse Mario Rossi nel 2019."), "OCCURRENCE_DATE_UNCERTAIN")
        self.assertHeld(decide(prefix + "disse Mario Rossi il 2 gennaio."), "OCCURRENCE_DATE_UNCERTAIN")
        self.assertHeld(decide(prefix + "diceva Mario Rossi."), "SPEAKER_HISTORICAL_CITATION", "ATTRIBUTION_GAP")

    def test_dates_nature_and_opinion_words(self):
        self.assertHeld(stage1.evaluate(row(statement_date=""), source()), "STATEMENT_DATE_MISSING")
        self.assertHeld(stage1.evaluate(row(statement_date="2040-01-01"), source()),
                        "STATEMENT_DATE_AFTER_CAPTURE")
        self.assertHeld(stage1.evaluate(row(), source(captured_on=None)), "CAPTURE_DATE_MISSING")
        for lead in ("Nel 2019 il ministro", "Il 2 dicembre il ministro"):
            old = "Roma. " + lead + " Mario Rossi ha detto alla Camera: " + QUOTE + "."
            self.assertHeld(decide(old), "OCCURRENCE_DATE_UNCERTAIN")
        same_day = "Roma. Il 10 dicembre il ministro Mario Rossi ha detto: " + QUOTE + "."
        self.assertEqual(decide(same_day).status, "VERIFIED_FACTUAL")
        self.assertHeld(stage1.evaluate(row(claim_nature="PROMISE"), source()),
                        "CLAIM_NATURE_UNSUPPORTED")
        opinion = "a mio parere questo paesaggio è il più bello del mondo intero"
        text = LEAD + opinion + "."
        self.assertHeld(decide(text, quote=opinion), "FACTUAL_LABEL_ON_OPINION_WORDS")
        self.assertEqual(decide(text, quote=opinion, claim_nature="OPINION").status,
                         "VERIFIED_OPINION")


class FakeStore:
    def __init__(self, meta):
        self.meta = meta

    def read_capture_metadata(self, capture_id):
        return dict(self.meta)


class FakeCaptures:
    def find_capture(self, content_id, content_sha256):
        return {"body_ref": "captures/aa/x.body", "content_sha256": content_sha256,
                "final_url": "https://www.esempio.it/a", "media_type": "text/plain",
                "metadata": {}, "parser_method": "P", "parser_version": "1",
                "status": "CAPTURED", "rights_status": "CLEARED", "hold_status": "NONE"}


class FakeBodies:
    def __init__(self, body):
        self.body = body

    def read(self, body_ref, max_bytes=None):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


class FakeParser:
    parser_method, parser_version = "P", "1"

    def parse(self, fetched):
        return type("Parsed", (), {"status": "SUCCEEDED", "canonical_text": fetched.body.decode()})


class LiveReaderTests(unittest.TestCase):
    ROW = {"id": "statement:live", "capture_id": "c", "content_id": "k", "quote": QUOTE,
           "quote_offset": TEXT.index(QUOTE), "claim_nature": "FACTUAL", "status": "CANDIDATE",
           "speaker_name": "Mario Rossi", "speaker_role": "ministro",
           "statement_date": "2026-12-10", "source_publisher": "Agenzia Esempio",
           "source_url": "https://www.esempio.it/a"}
    META = {"content_sha256": sha(TEXT), "text_sha256": sha(TEXT), "source_type": "public_rss",
            "fetched_at": "2026-12-10T12:00:00+01:00"}

    def decide(self, body=TEXT.encode(), rights=None, **meta):
        return stage1._live_decision(self.ROW, FakeStore({**self.META, **meta}), FakeCaptures(),
                                     FakeBodies(body), FakeParser(), lambda *a: rights)

    def test_live_reader_verifies_written_rows_and_holds_youtube_captions(self):
        self.assertEqual(self.decide().status, "VERIFIED_FACTUAL")
        for kind in ("youtube_channel", "YOUTUBE_CHANNEL"):
            decision = self.decide(source_type=kind)
            self.assertEqual((decision.reason_code, decision.coverage_need_type),
                             ("MEDIA_TRANSCRIPT_NOT_VERIFIED", "ORIGINAL_MEDIA"))

    def test_live_reader_holds_unreadable_bodies_expired_rights_and_missing_capture(self):
        missing = CapturePipelineError("BODY_FILE_MISSING")
        self.assertEqual(self.decide(missing).reason_code, "SOURCE_BODY_FILE_MISSING")
        video = self.decide(missing, source_type="youtube_channel")
        self.assertEqual(video.coverage_need_type, "ORIGINAL_MEDIA")
        self.assertEqual(self.decide(PermissionError()).reason_code, "SOURCE_PERMISSIONERROR")
        self.assertEqual(self.decide(rights="RIGHTS_EXPIRED").reason_code, "SOURCE_RIGHTS_EXPIRED")
        self.assertEqual(self.decide(content_sha256="").reason_code, "SOURCE_CAPTURE_MISSING")
        broken = FakeStore({})
        broken.read_capture_metadata = lambda capture_id: (_ for _ in ()).throw(TimeoutError())
        decision = stage1._live_decision(self.ROW, broken, FakeCaptures(), FakeBodies(b""),
                                         FakeParser(), lambda *a: None)
        self.assertEqual(decision.reason_code, "SOURCE_TIMEOUTERROR")


if __name__ == "__main__":
    unittest.main()
