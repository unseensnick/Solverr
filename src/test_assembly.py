"""The order a solved response is assembled in, tested without either engine.

assembly.assembly is a generator, so the order it reads things in can be
recorded directly, with no browser, no engine and no fake driver. That is what
makes the rule cheap enough to assert exhaustively.

Run: PYTHONPATH=src uv run --no-project python -m unittest test_assembly
"""
import base64
import unittest

import assembly
from assembly import Read
from dtos import V1RequestBase

VALUES = {
    Read.DOCUMENT: "1",
    Read.URL: "https://example-site.tld/",
    Read.USER_AGENT: "UA/1.0",
    Read.TOKEN: None,
    Read.HEADERS: {"content-type": "text/html"},
    Read.WAIT: None,
    Read.CHECK: None,
    Read.BODY: ("<html/>", None),
    Read.SCREENSHOT: b"PNG",
    Read.COOKIES: [{"name": "a", "value": "1"}],
}


def drive(**fields):
    """Run the assembly, returning (result, the reads it asked for in order)."""
    order = []

    def record(step):
        def read():
            if step is not Read.DOCUMENT:
                order.append(step)
            return VALUES[step]
        return read

    req = V1RequestBase(dict({"url": VALUES[Read.URL]}, **fields))
    result = assembly.run(req, "Challenge not detected!",
                          {step: record(step) for step in Read})
    return result, order


class AssemblyOrderTest(unittest.TestCase):

    def test_the_cookie_jar_is_read_last(self):
        # The defect this kernel exists to make unwritable.
        _result, order = drive(waitInSeconds=2)
        self.assertEqual(order[-1], Read.COOKIES)

    def test_the_cookie_jar_is_read_last_even_with_a_screenshot(self):
        _result, order = drive(waitInSeconds=2, returnScreenshot=True)
        self.assertEqual(order[-1], Read.COOKIES)

    def test_the_wait_happens_before_the_body_is_read(self):
        _result, order = drive(waitInSeconds=2)
        self.assertLess(order.index(Read.WAIT), order.index(Read.BODY))

    def test_everything_describes_the_page_the_wait_ended_on(self):
        # The page can move during the wait, or turn into a block or error page.
        _result, order = drive(waitInSeconds=2, returnScreenshot=True)
        self.assertEqual(order[:2], [Read.WAIT, Read.CHECK])

    def test_the_page_is_checked_whatever_was_asked_for(self):
        for fields in ({}, {"returnOnlyCookies": True}):
            with self.subTest(**fields):
                self.assertEqual(drive(**fields)[1][0], Read.CHECK)

    def test_no_wait_is_performed_when_none_was_asked_for(self):
        _result, order = drive()
        self.assertNotIn(Read.WAIT, order)

    def test_a_zero_wait_is_not_a_wait(self):
        _result, order = drive(waitInSeconds=0)
        self.assertNotIn(Read.WAIT, order)

    def test_only_cookies_does_not_wait_either(self):
        # The wait exists to let the body settle, so it is pointless without one.
        _result, order = drive(returnOnlyCookies=True, waitInSeconds=2)
        self.assertNotIn(Read.WAIT, order)

    def test_only_cookies_still_reads_the_jar(self):
        _result, order = drive(returnOnlyCookies=True)
        self.assertIn(Read.COOKIES, order)

    def test_no_screenshot_is_taken_unless_asked(self):
        _result, order = drive()
        self.assertNotIn(Read.SCREENSHOT, order)


class PageReplacedWhileReadTest(unittest.TestCase):

    def read(self, documents):
        """Read a page that is another document at each look, None for no answer."""
        looks = iter(documents)
        shown = []

        def document():
            shown.append(next(looks))
            return shown[-1]

        reads = {step: (lambda s=step: VALUES[s]) for step in Read}
        reads.update({Read.DOCUMENT: document, Read.URL: lambda: shown[-1]})
        return assembly.run(V1RequestBase({"url": VALUES[Read.URL]}), "", reads)

    def test_the_answer_is_the_page_that_stayed(self):
        self.assertEqual(self.read(["a", "b", "b"]).url, "b")

    def test_a_page_that_never_stays_is_a_failure(self):
        with self.assertRaisesRegex(Exception, "being replaced"):
            self.read("abcdefgh")


class AssemblyResultTest(unittest.TestCase):

    def test_a_solved_page_reports_200(self):
        result, _ = drive()
        self.assertEqual(result.status, 200)

    def test_headers_come_from_the_engine(self):
        # The kernel decides when headers are included, never what they are:
        # one engine reads them off a CDP log and the other off a response.
        result, _ = drive()
        self.assertEqual(result.headers, VALUES[Read.HEADERS])

    def test_only_cookies_leaves_the_headers_unset(self):
        result, _ = drive(returnOnlyCookies=True)
        self.assertIsNone(result.headers)

    def test_only_cookies_does_not_even_read_the_headers(self):
        # Reading them costs a log drain on one engine, so it is not done when
        # the field is going to be dropped anyway.
        _result, order = drive(returnOnlyCookies=True)
        self.assertNotIn(Read.HEADERS, order)

    def test_only_cookies_leaves_the_body_unset(self):
        result, _ = drive(returnOnlyCookies=True)
        self.assertIsNone(result.response)

    def test_a_challenge_page_is_reported_even_when_only_cookies_were_asked_for(self):
        reads = {step: (lambda s=step: VALUES[s]) for step in Read}
        reads[Read.BODY] = lambda: ("<title>Just a moment...</title>", None)
        for only_cookies in (False, True):
            with self.subTest(only_cookies=only_cookies):
                req = V1RequestBase({"url": VALUES[Read.URL], "returnOnlyCookies": only_cookies})
                self.assertTrue(assembly.run(req, "", reads).is_challenged)
        self.assertFalse(drive()[0].is_challenged)

    def test_the_screenshot_is_base64_encoded_here(self):
        # Both engines hand over raw bytes so only one place decides the shape.
        result, _ = drive(returnScreenshot=True)
        self.assertEqual(base64.b64decode(result.screenshot), b"PNG")

    def test_a_content_type_from_the_body_read_reaches_the_result(self):
        order = []
        req = V1RequestBase({"url": VALUES[Read.URL]})
        reads = dict({step: (lambda s=step: VALUES[s]) for step in Read})
        reads[Read.BODY] = lambda: ("JVBERi0=", "application/pdf")
        result = assembly.run(req, "Challenge not detected!", reads)
        self.assertEqual(result.content_type, "application/pdf")

    def test_html_leaves_the_content_type_unset(self):
        result, _ = drive()
        self.assertIsNone(result.content_type)


if __name__ == '__main__':
    unittest.main()
