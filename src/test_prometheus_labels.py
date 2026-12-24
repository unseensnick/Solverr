"""The metric domain label is bounded.

Prometheus keeps one time series per distinct label value for the life of the
process and nothing evicts, so labelling by request hostname made the registry
grow with the number of hosts a client asked for.

Run: PYTHONPATH=src uv run --no-project python -m unittest test_prometheus_labels
"""
import io
import socket
import unittest
from unittest.mock import patch

from bottle import request

import flaresolverr
from metrics import REQUEST_COUNTER, start_metrics_http_server
from bottle_plugins import prometheus_plugin
from bottle_plugins.prometheus_plugin import parse_domain_url, reset_domain_labels


class DomainLabelTest(unittest.TestCase):

    def setUp(self):
        reset_domain_labels()
        self.original_cap = prometheus_plugin._MAX_DOMAIN_LABELS
        prometheus_plugin._MAX_DOMAIN_LABELS = 3

    def tearDown(self):
        prometheus_plugin._MAX_DOMAIN_LABELS = self.original_cap
        reset_domain_labels()

    def fill_to_cap(self):
        parse_domain_url("https://one.tld/a")
        parse_domain_url("https://two.tld/a")
        parse_domain_url("https://three.tld/a")

    def test_a_hostname_under_the_cap_is_reported_as_itself(self):
        self.assertEqual(parse_domain_url("https://example.tld/path"), "example.tld")

    def test_a_hostname_past_the_cap_becomes_other(self):
        self.fill_to_cap()
        self.assertEqual(parse_domain_url("https://fourth.tld/a"), "other")

    def test_a_known_hostname_still_reports_itself_once_the_cap_is_reached(self):
        self.fill_to_cap()
        parse_domain_url("https://fourth.tld/a")
        self.assertEqual(parse_domain_url("https://two.tld/b"), "two.tld")

    def test_repeating_one_hostname_does_not_consume_the_cap(self):
        parse_domain_url("https://same.tld/a")
        parse_domain_url("https://same.tld/b")
        parse_domain_url("https://same.tld/c")
        self.assertEqual(parse_domain_url("https://other-host.tld/a"), "other-host.tld")

    def test_a_url_without_a_hostname_is_unknown(self):
        self.assertEqual(parse_domain_url("not-a-url"), "unknown")

    def test_a_missing_url_is_unknown(self):
        self.assertEqual(parse_domain_url(None), "unknown")

    def test_every_hostname_past_the_cap_becomes_other(self):
        # The second one, not just the first: the sentinel takes no slot of its
        # own, so the cap keeps applying however many hosts arrive past it.
        self.fill_to_cap()
        parse_domain_url("https://fourth.tld/a")
        self.assertEqual(parse_domain_url("https://fifth.tld/a"), "other")

    def test_reset_clears_the_seen_set(self):
        self.fill_to_cap()
        reset_domain_labels()
        self.assertEqual(parse_domain_url("https://fourth.tld/a"), "fourth.tld")

    def test_a_url_nobody_can_parse_is_unknown(self):
        for url in ("http://[bad", 5, ["x"], {"a": 1}):
            with self.subTest(url=url):
                self.assertEqual(parse_domain_url(url), "unknown")


class WhatIsCounted(unittest.TestCase):
    """Requests to websites, through the real route and plugin."""

    def total_after(self, body: bytes):
        reset_domain_labels()
        def total():
            return sum(sample.value for metric in REQUEST_COUNTER.collect()
                       for sample in metric.samples if sample.name.endswith("_total"))
        before = total()
        environ = {"REQUEST_METHOD": "POST", "PATH_INFO": "/v1", "CONTENT_TYPE": "application/json",
                   "CONTENT_LENGTH": str(len(body)), "wsgi.input": io.BytesIO(body)}
        request.bind(environ)
        with patch.object(prometheus_plugin, "PROMETHEUS_ENABLED", True):
            prometheus_plugin.prometheus_plugin(flaresolverr.controller_v1)()
        return total() - before

    def test_session_commands_are_not_website_requests(self):
        self.assertEqual(self.total_after(b'{"cmd": "sessions.list"}'), 0)

    def test_a_refused_request_still_counts(self):
        for body in (b'{"cmd": "request.get"}', b'["x"]', b'{broken',
                     b'{"cmd": "request.get", "url": "http://[bad"}'):
            with self.subTest(body=body):
                self.assertEqual(self.total_after(body), 1)

    def test_a_taken_port_is_reported_and_solverr_carries_on(self):
        with socket.socket() as taken:
            taken.bind(("0.0.0.0", 0))
            taken.listen()
            with self.assertLogs(level="INFO") as logs:
                start_metrics_http_server(taken.getsockname()[1])
        self.assertEqual([record.levelname for record in logs.records], ["ERROR"])


if __name__ == '__main__':
    unittest.main()
