"""DP-638 release fix: search terms are trimmed exactly like JavaScript trim()."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "poc"))

from dichiarazioni_pubbliche.correction_propagation import _search_terms  # noqa: E402


class SearchTermTrimTests(unittest.TestCase):
    def test_byte_order_mark_is_trimmed_like_the_web_build(self):
        # Real 12/12 title: the web build dropped U+FEFF, the parity check did not.
        title = "Il merito nello Stato al centro della direzione nazionale\ufeff"
        self.assertEqual(_search_terms([title]), [title[:-1]])
        self.assertEqual(_search_terms(["\ufeff a\u3000", "a", None, " "]), ["a"])

    def test_characters_javascript_keeps_are_kept(self):
        # str.strip() removes these, String.prototype.trim() does not.
        for char in ("\x1c", "\x1d", "\x1e", "\x1f", "\x85", "\u200b"):
            self.assertEqual(_search_terms([char + "x" + char]), [char + "x" + char])


if __name__ == "__main__":
    unittest.main()
