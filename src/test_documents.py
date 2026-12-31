"""What a client gets for an answer that is not a page (documents.py).

Run: PYTHONPATH=src uv run --no-project python -m unittest test_documents
"""
import base64
import unittest
from xml.etree import ElementTree

import documents


class FromFileTest(unittest.TestCase):

    def test_xml_is_returned_as_text_whatever_its_encoding_is_named_by(self):
        text = "<rss>\u00e9</rss>"
        declared = "<?xml version='1.0' encoding='iso-8859-1'?>" + text
        for data, content_type, expected in (
                (text.encode(), "application/rss+xml", text),
                (text.encode("latin-1"), "text/xml; charset=ISO-8859-1", text),
                (declared.encode("latin-1"), "application/atom+xml", declared),
                (declared.encode(), "application/xml; charset=utf-8", declared),
                (text.encode("utf-16"), "application/xml", text),
                (b"\xef\xbb\xbf" + text.encode(), "application/xml", text),
                (text.encode(), "application/xml; charset=no-such", text),
                # Python would take minutes over a large one.
                (b"<rss>a-b</rss>", "application/xml; charset=punycode", "<rss>a-b</rss>"),
                (b"<?xml version='1.0' encoding='punycode'?><a>a-b</a>", "application/xml",
                 "<?xml version='1.0' encoding='punycode'?><a>a-b</a>")):
            with self.subTest(content_type=content_type, data=data[:12]):
                self.assertEqual(documents.from_file(data, content_type), (expected, None))

    def test_any_other_file_is_base64_with_its_type(self):
        for content_type, expected in (("application/zip", "application/zip"),
                                       ("Text/CSV; header=x; charset=windows-1251",
                                        "text/csv; charset=windows-1251"),
                                       ("image/svg+xml", "image/svg+xml"),
                                       ("text/plain", "text/plain"),
                                       # A client would read these as a page.
                                       ("text/html", "application/octet-stream"),
                                       (None, "application/octet-stream"),
                                       ("no type\u0436", "application/octet-stream")):
            with self.subTest(content_type=content_type):
                self.assertEqual(documents.from_file(b"PK\xff", content_type),
                                 (base64.b64encode(b"PK\xff").decode(), expected))


class EncodeXmlTest(unittest.TestCase):

    def test_a_parser_given_only_the_bytes_reads_them_right(self):
        for declared in (" encoding='windows-1251'", ' encoding="UTF-16"', ""):
            with self.subTest(declared=declared):
                text = f"<?xml version='1.0'{declared}?><a>\u0436</a>"
                self.assertEqual(ElementTree.fromstring(documents.encode_xml(text)).text, "\u0436")


class IsXmlTest(unittest.TestCase):

    def test_plain_text_counts_only_when_it_is_xml(self):
        # Chrome says text/plain of a feed.
        for text, expected in (("<?xml version='1.0'?><a/>", True), ("\ufeff\n<RSS>", True),
                               ("<feed xmlns=''>", True), ("hello <rss>", False)):
            with self.subTest(text=text):
                self.assertEqual(documents.is_xml("text/plain", text), expected)
