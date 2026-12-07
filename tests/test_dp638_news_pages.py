"""Real news pages and feeds that the 29-source daily run refused (4 Dec 2026)."""
import unittest

from dichiarazioni_pubbliche.capture_pipeline import FetchedBytes, StdlibVisibleTextParser
from dichiarazioni_pubbliche.feed_parsing import parse_feed

RSS = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>t</title>
<item><title>Uno</title><link>https://askanews.it/2026/12/04/uno/</link><guid>https://askanews.it/?p=1</guid>
<pubDate>Fri, 04 Dec 2026 20:00:00 +0000</pubDate></item></channel></rss>"""


class NewsPagesTests(unittest.TestCase):
    def test_feed_with_whitespace_before_xml_declaration_parses(self):
        rows = parse_feed("\n" + RSS, "public")
        self.assertEqual([row.link for row in rows], ["https://askanews.it/2026/12/04/uno/"])

    def test_dtd_after_leading_whitespace_is_still_refused(self):
        with self.assertRaises(ValueError):
            parse_feed('\n<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><rss/>', "public")

    def test_page_with_many_menu_blocks_parses(self):
        menu = "".join(f"<p>voce {i}</p>" for i in range(1207))
        body = f"<html><body>{menu}<p>Meloni: \u00abdichiarazione\u00bb</p></body></html>".encode()
        result = StdlibVisibleTextParser().parse(
            FetchedBytes(body, "https://www.ansa.it/a.html", 200, "text/html", "utf-8", len(body)))
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertIn("dichiarazione", result.canonical_text)
        self.assertEqual(len(result.spans), 1208)
        for span in result.spans:
            self.assertEqual(result.canonical_text[span.start_char:span.end_char], span.text)

    def test_page_over_the_passage_limit_is_still_refused(self):
        body = ("<html><body>" + "<p>x</p>" * 3000 + "</body></html>").encode()
        result = StdlibVisibleTextParser().parse(
            FetchedBytes(body, "https://www.ansa.it/a.html", 200, "text/html", "utf-8", len(body)))
        self.assertEqual((result.status, result.error_category), ("FAILED", "PARSER_PASSAGE_LIMIT"))


if __name__ == "__main__":
    unittest.main()
