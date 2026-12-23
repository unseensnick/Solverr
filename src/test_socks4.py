"""Browser-free tests for the SOCKS4 relay, against a real socket on each side.

Run: PYTHONPATH=src uv run --no-project python -m unittest test_socks4
"""
import socket
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import socks4
import utils
from socks4 import Socks4Relay


class _Upstream:
    """A SOCKS4 proxy that records one request, answers it, then echoes."""

    def __init__(self, code=0x5A):
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.request = None
        self.code = code
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        try:
            conn, _ = self.listener.accept()
        except OSError:
            return
        with conn:
            self.request = conn.recv(500)
            conn.sendall(bytes([0, self.code]) + b"\0" * 6)
            self.after(conn)

    def after(self, conn):
        while data := conn.recv(500):
            conn.sendall(data.upper())


class RelayTest(unittest.TestCase):

    def through(self, destination, code=0x5A, userid=None):
        """What the relay answers and what the SOCKS4 proxy was sent."""
        upstream = _Upstream(code)
        self.addCleanup(upstream.listener.close)
        relay = Socks4Relay("socks4://127.0.0.1:%d" % upstream.listener.getsockname()[1], userid)
        self.addCleanup(relay.close)
        browser = socket.create_connection(("127.0.0.1", int(relay.url.rsplit(":", 1)[1])), 5)
        self.addCleanup(browser.close)
        browser.sendall(b"\x05\x01\x00")
        self.assertEqual(browser.recv(2), b"\x05\x00")
        browser.sendall(b"\x05\x01\x00" + destination + b"\x01\xbb")
        return browser.recv(10), upstream.request, browser

    def test_the_proxy_gets_the_name_to_look_up(self):
        answer, request, browser = self.through(b"\x03\x09site.test", userid="me")
        self.assertEqual(answer[1], 0)
        self.assertEqual(request, b"\x04\x01\x01\xbb\0\0\0\x01me\0site.test\0")
        browser.sendall(b"hello")
        self.assertEqual(browser.recv(5), b"HELLO")

    def test_an_address_is_passed_on_as_one(self):
        _answer, request, _browser = self.through(b"\x01\x01\x02\x03\x04")
        self.assertEqual(request, b"\x04\x01\x01\xbb\x01\x02\x03\x04\0")

    def test_an_ipv6_address_goes_as_a_name(self):
        _answer, request, _browser = self.through(b"\x04" + b"\0" * 15 + b"\x01")
        self.assertTrue(request.endswith(b"\0::1\0"))

    def test_a_refusal_reaches_the_browser(self):
        answer, _request, _browser = self.through(b"\x03\x09site.test", code=0x5B)
        self.assertEqual(answer[1], 1)

    def test_a_browser_that_hangs_up_leaves_no_thread_behind(self):
        # The proxy never answers the hang-up. Only Linux leaves the thread that
        # is reading from it stuck, so this proves nothing on Windows.
        with patch.object(socks4, "_DRAIN_SECONDS", 0.1), \
                patch.object(_Upstream, "after", lambda _self, conn: threading.Event().wait(5)):
            before = set(threading.enumerate())
            _answer, _request, browser = self.through(b"\x03\x09site.test")
            browser.close()
            time.sleep(1)
        left = [t for t in set(threading.enumerate()) - before if "_copy" in t.name]
        self.assertEqual(left, [])

    def test_a_burst_of_connections_is_not_kept_waiting(self):
        self.assertGreaterEqual(Socks4Relay.request_queue_size, 128)

    def test_closing_it_frees_the_port(self):
        relay = Socks4Relay("socks4://127.0.0.1:1")
        port = relay.server_address[1]
        relay.close()
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), 1)


class ChromeLaunchTest(unittest.TestCase):

    def launch(self, driver, proxy):
        self.arguments = []

        def chrome(options=None, **_kwargs):
            self.arguments = list(options.arguments)
            if isinstance(driver, Exception):
                raise driver
            return driver

        with patch.object(utils, "get_chrome_exe_path", return_value="/bin/chromium"), \
                patch.object(utils, "get_chrome_major_version", return_value="151"), \
                patch.object(utils, "start_xvfb_display"), \
                patch.object(utils, "PATCHED_DRIVER_PATH", "/app/chromedriver"), \
                patch.object(utils.geo, "browser_language", return_value="en-US"), \
                patch.object(utils, "Socks4Relay") as relay, \
                patch("undetected_chromedriver.Chrome", side_effect=chrome):
            relay.return_value.url = "socks5://127.0.0.1:5"
            try:
                utils.get_webdriver(proxy)
            except RuntimeError:
                pass
        return relay

    def test_chrome_reaches_a_socks4_proxy_through_the_relay(self):
        relay = self.launch(MagicMock(), {"url": "socks4://p:1", "username": "me"})
        relay.assert_called_once_with("socks4://p:1", "me")
        self.assertIn("--proxy-server=socks5://127.0.0.1:5", self.arguments)
        self.assertFalse([a for a in self.arguments if a.startswith("--load-extension")])

    def test_the_relay_lives_as_long_as_the_browser(self):
        driver = MagicMock()
        quit_browser = driver.quit
        relay = self.launch(driver, {"url": "socks4://p:1"}).return_value
        relay.close.assert_not_called()
        driver.quit()
        quit_browser.assert_called_once_with()
        relay.close.assert_called_once_with()

    def test_a_failed_launch_closes_the_relay(self):
        relay = self.launch(RuntimeError("no browser"), {"url": "socks4://p:1"}).return_value
        relay.close.assert_called_once_with()

    def test_other_proxies_need_no_relay(self):
        self.launch(MagicMock(), {"url": "socks5://p:1"}).assert_not_called()


if __name__ == "__main__":
    unittest.main()
