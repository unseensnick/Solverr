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

    def headers(self, *responses, shown="1"):
        entries = [{"message": json.dumps({"message": {
            "method": "Network.responseReceived",
            "params": {"type": "Document", "frameId": frame, "loaderId": document,
                       "response": {"headers": {"from": name}}}}})}
            for frame, document, name in responses]
        driver = SimpleNamespace(
            get_log=lambda _kind: entries, current_window_handle="page",
            execute_cdp_cmd=lambda *_a: {"frameTree": {"frame": {"loaderId": shown}}})
        with patch.dict(os.environ, {"RESPONSE_HEADERS": "true"}):
            return chrome_engine._response_headers(driver, [])

    def test_a_page_read_twice_still_has_the_headers_read_first(self):
        log = [[{"message": json.dumps({"message": {
            "method": "Network.responseReceived",
            "params": {"type": "Document", "frameId": "page", "loaderId": "1",
                       "response": {"headers": {"from": "page"}}}}})}], []]
        driver = SimpleNamespace(
            get_log=lambda _kind: log.pop(0), current_window_handle="page",
            execute_cdp_cmd=lambda *_a: {"frameTree": {"frame": {"loaderId": "1"}}})
        seen = []
        with patch.dict(os.environ, {"RESPONSE_HEADERS": "true"}):
            chrome_engine._response_headers(driver, seen)
            self.assertEqual(chrome_engine._response_headers(driver, seen), {"from": "page"})

    def test_a_later_download_does_not_answer_for_the_page(self):
        self.assertEqual(self.headers(("page", "1", "page"), ("page", "2", "download")),
                         {"from": "page"})

    def test_an_iframe_does_not_either_when_the_document_has_none(self):
        self.assertEqual(self.headers(("page", "1", "page"), ("frame", "2", "iframe"), shown="3"),
                         {"from": "page"})


if __name__ == "__main__":
    unittest.main()
