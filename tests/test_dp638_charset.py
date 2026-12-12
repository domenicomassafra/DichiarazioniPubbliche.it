import unittest

from dichiarazioni_pubbliche.capture_pipeline import StdlibVisibleTextParser, _decode
from dichiarazioni_pubbliche.source_watcher import FetchedBytes

# A cp1252 page with UTF-8 fragments, as captured from askanews (DP-638).
MIXED = "Perché ".encode("cp1252") + "l’Italia è".encode("utf-8") + b" \x92ok\x81"


class DP638CharsetTests(unittest.TestCase):
    def test_all_utf8_body_is_unchanged(self):
        text = "città è l’Italia — “sì”"
        for charset in ("utf-8", None, "", "bogus-charset"):
            self.assertEqual(_decode(text.encode("utf-8"), charset), text)

    def test_all_latin1_body_is_unchanged(self):
        text = "Perché la città è così"
        self.assertEqual(_decode(text.encode("latin-1"), "utf-8"), text)
        self.assertEqual(_decode(text.encode("latin-1"), "iso-8859-1"), text)

    def test_mixed_body_keeps_utf8_and_reads_the_rest_as_cp1252(self):
        self.assertEqual(_decode(MIXED, "utf-8"), "Perché l’Italia è ’ok\x81")

    def test_refuses_mojibake_in_parsed_html(self):
        body = b"<html><body><p>" + MIXED + b"</p></body></html>"
        parsed = StdlibVisibleTextParser(extract_metadata=False).parse(
            FetchedBytes(body, "https://example.org/a", 200, "text/html", "utf-8", len(body)))
        self.assertEqual(parsed.status, "SUCCEEDED")
        self.assertNotIn("Ã", parsed.canonical_text)
        self.assertNotIn("â€", parsed.canonical_text)
        self.assertIn("Perché l’Italia è", parsed.canonical_text)


if __name__ == "__main__":
    unittest.main()
