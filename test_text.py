import unittest
from datetime import date
from calendar_bot import (decode_calendar, html_to_text, split_at_lines,
                          separate_hymns, build_payloads, DESCRIPTION_LIMIT)


class TextTests(unittest.TestCase):
    def test_utf8(self):
        text = "St. John’s — ἅγιος"
        self.assertEqual(decode_calendar(text.encode("utf-8")), text)

    def test_documented_cp1251(self):
        text = "Святитель — St. John’s"
        self.assertEqual(decode_calendar(text.encode("cp1251")), text)

    def test_declared_cp1252(self):
        text = "Café — St. John’s"
        self.assertEqual(decode_calendar(text.encode("cp1252"), "text/html; charset=windows-1252"), text)

    def test_mojibake_and_inline_markup(self):
        text = "St. John’s — Saint"
        broken = text.encode("utf-8").decode("cp1252")
        self.assertEqual(html_to_text("<p>" + broken + "</p>"), text)
        self.assertEqual(html_to_text("<p><b>St</b>. John&nbsp;the <i>Baptist</i>,<br>Next</p>"),
                         "St. John the Baptist,\nNext")

    def test_html_indentation_is_not_a_visible_line_break(self):
        self.assertEqual(
            html_to_text("<p>St. \n    John <b>the Baptist</b><br>Next</p><!-- hidden -->"),
            "St. John the Baptist\nNext",
        )

    def test_preserves_greek_and_cyrillic(self):
        text = "Ἅγιος · Святитель · Noël"
        self.assertEqual(html_to_text("<p>" + text + "</p>"), text)

    def test_html_entities_and_controls(self):
        self.assertEqual(html_to_text("<p>Saint &amp; martyr&#160;John\u200b</p>"), "Saint & martyr John")

    def test_separates_hymns(self):
        groups = separate_hymns("Troparion, Tone 4\nFirst\nKontakion, Tone 2\nSecond")
        self.assertEqual(len(groups), 2)
        self.assertIn("Troparion", groups[0][0])
        self.assertIn("Kontakion", groups[1][0])

    def test_embed_length(self):
        payloads = build_payloads(date(2026, 11, 29), "a" * 10000, "Luke 1:1", "Troparion")
        for payload in payloads:
            self.assertLessEqual(len(payload["embeds"][0]["description"]), DESCRIPTION_LIMIT)


if __name__ == "__main__":
    unittest.main()
