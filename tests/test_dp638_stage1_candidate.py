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
TEXT = (
    "Roma, 10 dicembre. Il ministro Mario Rossi ha detto alla Camera: "
    + QUOTE + ". Poi ha parlato d'altro.\n\nSecondo paragrafo senza citazioni."
)


def sha(value):
    data = value.encode() if isinstance(value, str) else value
    return hashlib.sha256(data).hexdigest()


def source(text=TEXT, **changes):
    body = text.encode()
    base = stage1.CapturedSource(
        content_sha256=sha(body), body=body, recorded_text_sha256=sha(text), text=text,
        capture_status="CAPTURED", rights_status="CLEARED", hold_status="NONE",
        is_media=False,
    )
    return replace(base, **changes)


def row(text=TEXT, **changes):
    base = stage1.StatementRow(
        statement_id="statement:test", quote=QUOTE, quote_offset=text.index(QUOTE),
        claim_nature="FACTUAL", speaker_name="Mario Rossi", statement_date="2026-12-10",
        source_publisher="Agenzia Esempio", source_url="https://www.esempio.it/a",
        source_title="Sbarchi, parla il ministro",
    )
    return replace(base, **changes)


class Stage1Tests(unittest.TestCase):
    def assertHeld(self, decision, code, need=None):
        self.assertEqual((decision.status, decision.reason_code), ("HELD", code))
        self.assertEqual(decision.coverage_need_type, need)
        # A HELD candidate carries no span: no passage, claim, verdict or finding.
        self.assertFalse(decision.verified)
        self.assertFalse(decision.claim_candidate_allowed)
        self.assertEqual((decision.start_char, decision.end_char), (-1, -1))
        self.assertEqual(decision.statement_text_sha256, "")

    def test_exact_factual_quote_is_verified_with_its_span(self):
        decision = stage1.evaluate(row(), source())
        start = TEXT.index(QUOTE)
        self.assertEqual(decision.status, "VERIFIED_FACTUAL")
        self.assertTrue(decision.claim_candidate_allowed)
        self.assertEqual((decision.start_char, decision.end_char), (start, start + len(QUOTE)))
        self.assertEqual(decision.statement_text_sha256, sha(QUOTE))
        self.assertEqual(decision.source_sha256, sha(TEXT))
        self.assertEqual(decision.date_basis, "SOURCE_PUBLICATION_DATE")

    def test_opinion_is_verified_but_never_split_into_claims(self):
        decision = stage1.evaluate(row(claim_nature="OPINION"), source())
        self.assertEqual(decision.status, "VERIFIED_OPINION")
        self.assertFalse(decision.claim_candidate_allowed)

    # Refusal proof 2 of the design: ambiguous quote without the exact sentence.
    def test_quote_absent_from_the_source_is_held(self):
        decision = stage1.evaluate(row(quote=QUOTE.replace("sessanta", "settanta")), source())
        self.assertHeld(decision, "QUOTE_NOT_IN_SOURCE")

    def test_offset_on_other_words_is_held(self):
        self.assertHeld(stage1.evaluate(row(quote_offset=3), source()), "QUOTE_OFFSET_MISMATCH")
        self.assertHeld(stage1.evaluate(row(quote_offset=True), source()), "QUOTE_OFFSET_INVALID")
        self.assertHeld(stage1.evaluate(row(quote_offset=-1), source()), "QUOTE_OFFSET_INVALID")

    def test_repeated_quote_needs_a_locator(self):
        twice = TEXT + " Mario Rossi ha ripetuto: " + QUOTE + "."
        self.assertHeld(
            stage1.evaluate(row(twice, quote_offset=None), source(twice)),
            "QUOTE_AMBIGUOUS_NO_LOCATOR",
        )
        located = stage1.evaluate(row(twice, quote_offset=twice.rindex(QUOTE)), source(twice))
        self.assertEqual(located.status, "VERIFIED_FACTUAL")
        self.assertEqual(located.start_char, twice.rindex(QUOTE))

    def test_spliced_or_truncated_quote_is_held(self):
        spliced = "gli sbarchi sono diminuiti […] rispetto al 2023"
        self.assertHeld(stage1.evaluate(row(quote=spliced), source()), "QUOTE_NOT_CONTIGUOUS")
        cut = "gli sbarchi sono diminuiti del sessanta per"
        self.assertHeld(stage1.evaluate(row(quote=cut), source()), "QUOTE_INCOMPLETE")
        self.assertHeld(stage1.evaluate(row(quote="  "), source()), "QUOTE_EMPTY")

    # Refusal proof 3 of the design: media without a verified transcript.
    def test_media_without_verified_transcript_is_held(self):
        for method in (None, "AUTO_CAPTION", "ASR_UNREVIEWED"):
            media = source(is_media=True, transcript_method=method, media_timecode="00:01:02")
            self.assertHeld(
                stage1.evaluate(row(), media), "MEDIA_TRANSCRIPT_NOT_VERIFIED", "ORIGINAL_MEDIA",
            )

    def test_media_needs_timecode_even_with_official_transcript(self):
        media = source(is_media=True, transcript_method="OFFICIAL_TRANSCRIPT")
        self.assertHeld(stage1.evaluate(row(), media), "MEDIA_TIMECODE_MISSING", "ORIGINAL_MEDIA")
        timed = replace(media, media_timecode="00:12:31-00:12:40")
        self.assertEqual(stage1.evaluate(row(), timed).status, "VERIFIED_FACTUAL")

    def test_source_hash_and_rights_are_checked_again(self):
        self.assertHeld(stage1.evaluate(row(), source(content_sha256="")),
                        "SOURCE_HASH_MISSING_OR_INVALID")
        self.assertHeld(stage1.evaluate(row(), source(body=b"changed")), "SOURCE_HASH_MISMATCH")
        self.assertHeld(stage1.evaluate(row(), source(recorded_text_sha256=sha("other"))),
                        "SOURCE_TEXT_NOT_REPRODUCIBLE")
        self.assertHeld(stage1.evaluate(row(), source(rights_status="UNKNOWN")),
                        "SOURCE_RIGHTS_OR_STATE_BLOCKED")
        self.assertHeld(stage1.evaluate(row(), source(capture_status="QUARANTINED")),
                        "SOURCE_RIGHTS_OR_STATE_BLOCKED")

    def test_speaker_must_be_named_beside_the_quote(self):
        self.assertHeld(stage1.evaluate(row(speaker_name=""), source()),
                        "SPEAKER_MISSING", "ATTRIBUTION_GAP")
        self.assertHeld(stage1.evaluate(row(speaker_name="Luca Bianchi"), source()),
                        "SPEAKER_NOT_BESIDE_QUOTE", "ATTRIBUTION_GAP")
        self.assertHeld(stage1.evaluate(row(speaker_name="Agenzia Esempio"), source()),
                        "SPEAKER_NOT_BESIDE_QUOTE", "ATTRIBUTION_GAP")

    def test_date_and_nature_are_required(self):
        self.assertHeld(stage1.evaluate(row(statement_date=""), source()), "STATEMENT_DATE_MISSING")
        self.assertHeld(stage1.evaluate(row(claim_nature="PROMISE"), source()),
                        "CLAIM_NATURE_UNSUPPORTED")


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
    def __init__(self, body=None):
        self.body = body

    def read(self, body_ref, max_bytes=None):
        if self.body is None:
            raise CapturePipelineError("BODY_FILE_MISSING")
        return self.body


class FakeParser:
    parser_method, parser_version = "P", "1"

    def parse(self, fetched):
        return type("Parsed", (), {"status": "SUCCEEDED", "canonical_text": fetched.body.decode()})


class LiveReaderTests(unittest.TestCase):
    ROW = {"id": "statement:live", "capture_id": "c", "content_id": "k", "quote": QUOTE,
           "quote_offset": TEXT.index(QUOTE), "claim_nature": "FACTUAL",
           "speaker_name": "Mario Rossi", "statement_date": "2026-12-10",
           "source_publisher": "Agenzia Esempio", "source_url": "https://www.esempio.it/a"}

    def decide(self, meta, body):
        return stage1._live_decision(self.ROW, FakeStore(meta), FakeCaptures(),
                                     FakeBodies(body), FakeParser())

    def test_live_reader_verifies_written_rows_and_holds_youtube_captions(self):
        meta = {"content_sha256": sha(TEXT), "text_sha256": sha(TEXT), "source_type": "public_rss"}
        self.assertEqual(self.decide(meta, TEXT.encode()).status, "VERIFIED_FACTUAL")
        youtube = dict(meta, source_type="youtube_channel")
        decision = self.decide(youtube, TEXT.encode())
        self.assertEqual(decision.reason_code, "MEDIA_TRANSCRIPT_NOT_VERIFIED")
        self.assertEqual(decision.coverage_need_type, "ORIGINAL_MEDIA")

    def test_live_reader_holds_missing_body_and_missing_capture(self):
        meta = {"content_sha256": sha(TEXT), "text_sha256": sha(TEXT), "source_type": "public_rss"}
        self.assertEqual(self.decide(meta, None).reason_code, "SOURCE_BODY_FILE_MISSING")
        self.assertEqual(self.decide({}, TEXT.encode()).reason_code, "SOURCE_CAPTURE_MISSING")


if __name__ == "__main__":
    unittest.main()
