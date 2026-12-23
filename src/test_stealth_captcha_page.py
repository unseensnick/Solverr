"""The paid escalation must recognize the page the stealth browser hands it.

playwright-captcha checks the page's class before it reads a challenge, and
invisible-playwright drives a vendored Playwright whose classes are not the ones
it imports. An unrecognized page is not an error there: it reports no sitekey.
"""
import asyncio
import importlib
import unittest
from unittest.mock import AsyncMock, create_autospec

import engines.stealth_engine  # noqa: F401  (registers the vendored page class)
from invisible_playwright._pw.async_api import Page

_PARAMS = {'sitekey': '0xKEY', 'pageurl': 'https://example-site.tld/'}


def _page():
    page = create_autospec(Page, instance=True)
    page.evaluate = AsyncMock(return_value=_PARAMS)
    page.wait_for_timeout = AsyncMock()
    page.locator.return_value.count = AsyncMock(return_value=0)
    return page


def _detect(kind, function):
    module = importlib.import_module(
        'playwright_captcha.captchas.%s.detect_data' % kind)
    return asyncio.run(getattr(module, function)(_page()))


class VendoredPageTest(unittest.TestCase):

    def test_an_interstitial_is_read(self):
        data = _detect('cloudflare_interstitial', 'detect_interstitial_data')
        self.assertEqual(data.get('site_key'), '0xKEY')

    def test_a_rendered_turnstile_is_read(self):
        data = _detect('cloudflare_turnstile', 'detect_turnstile_data')
        self.assertEqual(data.get('site_key'), '0xKEY')


if __name__ == '__main__':
    unittest.main()
