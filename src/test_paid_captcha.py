"""Browser-free tests that paid CAPTCHA calls use the request's proxy.

Run: PYTHONPATH=src uv run --no-project python -m unittest test_paid_captcha
"""
import asyncio
import unittest
from unittest.mock import MagicMock, patch

import requests
from twocaptcha.async_api import ApiException, AsyncApiClient, NetworkException

import paid_captcha

PROXY = {"server": "socks5://p:1", "username": "us@er", "password": "p/w"}


class PaidCaptchaProxyTest(unittest.TestCase):

    def call(self, name="res", answer="OK|1", status=200, error=None, proxy=PROXY, **fields):
        """The keyword arguments the HTTP library got, and the client's answer."""
        api = paid_captcha.client("KEY", "2captcha.com", proxy).api_client
        response = MagicMock(status_code=status, text=answer)
        self.sessions = []

        def send(session, *args, **kwargs):
            self.sessions.append((session.trust_env, args, kwargs))
            if error:
                raise error
            return response

        with patch.object(requests.Session, "request", send):
            return asyncio.run(getattr(api, name)(**fields))

    def test_both_calls_go_through_the_proxy_with_its_login(self):
        for name, method, page in (("in_", "post", "in.php"), ("res", "get", "res.php")):
            with self.subTest(name=name):
                self.assertEqual(self.call(name, key="KEY"), "OK|1")
                trust_env, args, kwargs = self.sessions[0]
                self.assertEqual(args, (method, "https://2captcha.com/" + page))
                self.assertEqual(kwargs["proxies"]["https"], "socks5h://us%40er:p%2Fw@p:1")
                self.assertEqual(kwargs["data" if name == "in_" else "params"], {"key": "KEY"})
                self.assertFalse(trust_env)
                # The library does not follow one either: it would carry the key along.
                self.assertFalse(kwargs["allow_redirects"])

    def test_the_proxy_looks_the_name_up(self):
        for given, used in (("socks4", "socks4a"), ("socks5", "socks5h"), ("http", "http")):
            with self.subTest(scheme=given):
                self.call(proxy={"server": given + "://p:1"})
                self.assertEqual(self.sessions[0][2]["proxies"]["https"], used + "://p:1")

    def test_a_failure_does_not_quote_the_key(self):
        with self.assertRaises(NetworkException) as caught:
            self.call(error=requests.ConnectionError("https://2captcha.com/res.php?key=KEY"))
        self.assertNotIn("KEY", str(caught.exception))

    def test_the_answers_mean_what_they_mean_in_the_library(self):
        with self.assertRaises(ApiException):
            self.call(answer="ERROR_ZERO_BALANCE")
        with self.assertRaises(NetworkException):
            self.call(status=502)

    def test_without_a_proxy_the_library_connects_itself(self):
        self.assertIs(type(paid_captcha.client("KEY", "2captcha.com", None).api_client), AsyncApiClient)


if __name__ == "__main__":
    unittest.main()
