"""Browser-free tests for how a stealth browser is launched, against the installed library.

Run: PYTHONPATH=src uv run --no-project python -m unittest test_stealth_launch
"""
import asyncio
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

import geo
from engines import stealth_engine
from invisible_playwright import _session
from invisible_playwright.async_api import InvisiblePlaywright

PROXY = {"server": "http://proxy.tld:8080", "username": "me", "password": "s3cr3t-pass"}


def _launch(enter, proxy=None):
    """StealthContext.start() with the real library object, whose launch is `enter`."""
    ctx = stealth_engine.StealthContext(proxy)
    with patch.object(geo, "browser_identity", return_value=("Europe/Berlin", "de-DE")), \
         patch.object(InvisiblePlaywright, "__aenter__", enter):
        asyncio.run(ctx.start())
    return ctx


class RotatingProxyTest(unittest.TestCase):

    def test_an_exit_that_changed_does_not_stop_the_launch(self):
        # A proxy that rotates per connection answers every measurement with a
        # different address, and the library refuses the first context for it.
        async def enter(ip):
            ip._exit = types.SimpleNamespace(seen="198.51.100.9")

            async def new_context():
                await ip._assert_uscita_invariata()
                return Mock(new_page=AsyncMock())
            return Mock(new_context=new_context)

        with patch.object(_session, "exit_changes", return_value=["another exit"]), \
             patch.object(_session, "egress_ancora_valido",
                          return_value=(_session.USCITA_DERIVATA, None)):
            _launch(enter, PROXY)


class SiteIsolationTest(unittest.TestCase):

    def test_a_cross_site_frame_shares_the_page_process(self):
        # In its own process, a Turnstile widget on a 3D-transformed page is
        # never drawn and no press reaches it.
        async def enter(ip):
            self.prefs = ip._extra_prefs
            return Mock(new_context=AsyncMock(return_value=Mock(new_page=AsyncMock())))
        _launch(enter)
        self.assertIs(self.prefs.get("fission.autostart"), False)
        self.assertEqual(self.prefs.get("fission.webContentIsolationStrategy"), 0)


class LaunchErrorTest(unittest.TestCase):

    def _message(self, text, proxy=None):
        async def enter(_ip):
            raise RuntimeError(text)
        with self.assertRaises(Exception) as caught:
            _launch(enter, proxy)
        self.assertIsNone(caught.exception.__cause__)
        return str(caught.exception)

    def test_it_names_a_lookup_service_without_its_token(self):
        message = self._message("https://echo.tld/ip?token=t0k3n timed out")
        self.assertIn("echo.tld", message)
        self.assertNotIn("t0k3n", message)

    def test_it_carries_no_proxy_password(self):
        self.assertNotIn("s3cr3t-pass", self._message(
            "bad proxy 'socks5h://me:s3cr3t-pass@proxy.tld:8080'", PROXY))

    def test_a_timeout_stays_a_timeout(self):
        async def enter(_ip):
            raise TimeoutError()
        with self.assertRaises(TimeoutError):
            _launch(enter)


if __name__ == "__main__":
    unittest.main()
