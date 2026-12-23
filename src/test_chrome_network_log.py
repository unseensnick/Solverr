"""Browser-free tests that a Chrome session's network log does not pile up.

With RESPONSE_HEADERS on, the browser is launched logging network events, and
reading that log is what empties it. A session's browser lives across requests,
so a request that never reads it (returnOnlyCookies skips the header read, and a
failed solve never reaches it) used to leave its entries in the browser for the
life of the session.

Run: PYTHONPATH=src uv run --no-project python -m unittest test_chrome_network_log
"""
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from dtos import V1RequestBase
from engines import chrome_engine
from engines.chrome_engine import ChromeEngine
from sessions import SessionStore


class _Driver:
    def __init__(self):
        self.log_reads = 0

    def get_log(self, _kind):
        self.log_reads += 1
        return []


def solve(driver, evil_logic, **fields):
    store = SessionStore(build=lambda proxy=None: driver, teardown=lambda d: None)
    store.create("s")
    req = V1RequestBase(dict({"url": "https://example-site.tld/", "session": "s"}, **fields))
    with patch.dict(os.environ, {"RESPONSE_HEADERS": "true"}), \
            patch.object(chrome_engine, "_apply_timezone", lambda *_a: None), \
            patch.object(ChromeEngine, "_evil_logic", evil_logic):
        try:
            ChromeEngine(sessions=store).solve(req, "GET", 30.0)
        except Exception:
            pass


class DrainedOnEveryRequest(unittest.TestCase):

    def test_a_request_that_reports_no_headers_still_empties_it(self):
        driver = _Driver()

        solve(driver, lambda *_a: "solved", returnOnlyCookies=True)

        self.assertEqual(driver.log_reads, 1)

    def test_a_failed_solve_still_empties_it(self):
        driver = _Driver()

        def boom(*_args):
            raise Exception("Cloudflare has blocked this request.")

        solve(driver, boom)

        self.assertEqual(driver.log_reads, 1)


class HeadersOfThePage(unittest.TestCase):

    def headers(self, *responses, url):
        entries = [{"message": json.dumps({"message": {
            "method": "Network.responseReceived",
            "params": {"type": "Document", "frameId": frame,
                       "response": {"url": at, "headers": {"from": name}}}}})}
            for frame, at, name in responses]
        driver = SimpleNamespace(get_log=lambda _kind: entries, current_window_handle="page")
        with patch.dict(os.environ, {"RESPONSE_HEADERS": "true"}):
            return chrome_engine._response_headers(driver, url)

    def test_an_iframe_never_answers_for_a_page_that_renamed_itself(self):
        # history.pushState changes the address without another response.
        self.assertEqual(self.headers(("page", "https://a.tld/", "page"),
                                      ("frame", "https://a.tld/frame", "iframe"),
                                      url="https://a.tld/renamed"), {"from": "page"})

    def test_a_later_download_does_not_answer_for_the_page(self):
        self.assertEqual(self.headers(("page", "https://a.tld/", "page"),
                                      ("page", "https://a.tld/file.zip", "download"),
                                      url="https://a.tld/#part"), {"from": "page"})

    def test_an_iframe_of_the_same_address_does_not_either(self):
        self.assertEqual(self.headers(("page", "https://a.tld/", "page"),
                                      ("frame", "https://a.tld/", "iframe"),
                                      url="https://a.tld/"), {"from": "page"})


if __name__ == "__main__":
    unittest.main()
