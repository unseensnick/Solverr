"""Browser-free tests that the /v1 request and response logs carry no credentials.

The controller logs the whole request at INFO and the whole response at DEBUG. The request holds
the proxy password (copied in from PROXY_PASSWORD whenever the client sends no proxy), cookie
values and form fields; the response holds the solved cookies and the Turnstile token. Each test
drives `controller_v1_endpoint` with the solve stubbed out and reads what reached the log.

Run: PYTHONPATH=src uv run --no-project python -m unittest test_log_redaction
"""
import logging
import unittest
from unittest.mock import patch

import flaresolverr_service
import redact
from dtos import V1RequestBase, V1ResponseBase

SECRET = "s3cret-value"


def _logged(test, req, res):
    with patch.object(flaresolverr_service, "_controller_v1_handler", return_value=res), \
            test.assertLogs(level="DEBUG") as logs:
        flaresolverr_service.controller_v1_endpoint(req)
    return "\n".join(logs.output)


class RequestLogTest(unittest.TestCase):

    def logged(self, **fields):
        req = V1RequestBase(dict({"cmd": "request.get", "url": "https://example-site.tld/"}, **fields))
        return _logged(self, req, V1ResponseBase({}))

    def test_the_proxy_password_is_not_logged(self):
        proxy = {"url": "http://proxy.example-site.tld:8080", "username": "me", "password": SECRET}
        self.assertNotIn(SECRET, self.logged(proxy=proxy))

    def test_a_password_inside_the_proxy_url_is_not_logged(self):
        self.assertNotIn(SECRET, self.logged(proxy={"url": "http://me:%s@proxy.example-site.tld:8080" % SECRET}))

    def test_a_cookie_value_is_not_logged(self):
        self.assertNotIn(SECRET, self.logged(cookies=[{"name": "session", "value": SECRET}]))

    def test_a_form_field_value_is_not_logged(self):
        self.assertNotIn(SECRET, self.logged(cmd="request.post", postData="user=me&password=%s" % SECRET))

    def test_the_request_url_is_still_logged(self):
        self.assertIn("https://example-site.tld/", self.logged(cookies=[{"name": "session", "value": SECRET}]))

    def test_the_form_field_names_are_still_logged(self):
        self.assertIn("password=", self.logged(cmd="request.post", postData="user=me&password=%s" % SECRET))


class MalformedRequestLogTest(unittest.TestCase):
    """The request is logged before anything checks its types.

    Every field below is one the boundary is about to refuse by name, but the log
    line has already been written by then, so redaction cannot assume the shape
    it expects.
    """

    def logged(self, **fields):
        req = V1RequestBase(dict({"cmd": "request.get", "url": "https://example-site.tld/"}, **fields))
        return _logged(self, req, V1ResponseBase({}))

    def test_a_proxy_sent_as_a_string_keeps_its_password_out(self):
        self.assertNotIn(SECRET, self.logged(proxy="http://me:%s@proxy.example-site.tld:8080" % SECRET))

    def test_cookies_sent_as_an_object_keep_their_values_out(self):
        self.assertNotIn(SECRET, self.logged(cookies={"session": SECRET}))

    def test_cookies_sent_as_a_string_are_kept_out(self):
        self.assertNotIn(SECRET, self.logged(cookies="session=%s" % SECRET))

    def test_a_cookie_item_that_is_not_an_object_is_kept_out(self):
        self.assertNotIn(SECRET, self.logged(cookies=["session=%s" % SECRET]))

    def test_post_data_sent_as_an_object_keeps_its_values_out(self):
        self.assertNotIn(SECRET, self.logged(cmd="request.post", postData={"password": SECRET}))

    def test_headers_sent_as_a_list_are_kept_out(self):
        self.assertNotIn(SECRET, self.logged(headers=[{"name": "Cookie", "value": SECRET}]))

    def test_an_authorization_header_is_kept_out(self):
        self.assertNotIn(SECRET, self.logged(headers={"Authorization": "Bearer %s" % SECRET}))

    def test_a_proxy_written_with_colons_is_kept_out(self):
        for url in ("p.tld:8080:user:" + SECRET, "http://p.tld:8080:user:" + SECRET):
            with self.subTest(url=url):
                self.assertNotIn(SECRET, self.logged(proxy={"url": url}))

    def test_a_proxy_password_under_another_name_is_kept_out(self):
        self.assertNotIn(SECRET, self.logged(proxy={"url": "http://p:1", "pass": SECRET}))

    def test_post_data_that_is_not_a_form_is_kept_out(self):
        for body in ('{"password": "%s"}', '{"a": "%s=="}', '{"a": "x&%s=1"}', "%s", "%s=="):
            with self.subTest(body=body):
                self.assertNotIn(SECRET, self.logged(postData=body % SECRET))

    def test_a_cookie_keyed_by_its_name_is_kept_out(self):
        for cookie in ({"cf_clearance": SECRET}, {"session": SECRET},
                       {"name": "a", "domain": {"value": SECRET}}):
            with self.subTest(cookie=cookie):
                self.assertNotIn(SECRET, self.logged(cookies=[cookie]))

    def test_an_unknown_parameter_shows_its_name_only(self):
        for name in ("proxyUrl", "cookie", "postdata", "apiKey"):
            with self.subTest(name=name):
                logged = self.logged(**{name: "x=" + SECRET})
                self.assertNotIn(SECRET, logged)
                self.assertIn(name, logged)

    def test_a_login_in_the_url_is_kept_out_however_it_is_spelled(self):
        for url in ("https://u:a/%s@h.tld/", "https://%s@h.tld/", "https://%s:@h.tld/",
                    ["https://u:%s@h.tld/"]):
            value = [url[0] % SECRET] if isinstance(url, list) else url % SECRET
            with self.subTest(url=url):
                self.assertNotIn(SECRET, self.logged(url=value))

    def test_a_proxy_key_sent_as_the_username_alone_is_kept_out(self):
        for proxy in ({"url": "http://%s:@p:1" % SECRET}, {"url": "http://p:1", "username": SECRET}):
            with self.subTest(proxy=proxy):
                self.assertNotIn(SECRET, self.logged(proxy=proxy))

    def test_an_api_key_header_is_kept_out(self):
        for name in ("X-Api-Key", "X-Auth-Token", "Cookie", "Cf-Access-Jwt-Assertion"):
            with self.subTest(name=name):
                self.assertNotIn(SECRET, self.logged(headers={name: SECRET}))

    def test_an_unparseable_proxy_url_is_kept_out(self):
        # A URL urlsplit refuses outright, here an unclosed IPv6 host.
        self.assertNotIn(SECRET, self.logged(proxy={"url": "http://u:%s@[::1" % SECRET}))


class PageInTheLogTest(unittest.TestCase):

    def logged(self, level="DEBUG", **env):
        res = V1ResponseBase({"status": "ok", "solution": {
            "url": "https://example-site.tld/", "response": "<p>%s</p>" % SECRET, "screenshot": SECRET}})
        with patch.dict("os.environ", env), \
                patch.object(flaresolverr_service, "_controller_v1_handler", return_value=res), \
                self.assertLogs(level=level) as logs:
            self.answer = flaresolverr_service.controller_v1_endpoint(V1RequestBase({}))
        return "\n".join(logs.output)

    def test_a_debug_log_names_the_size_of_the_page_only(self):
        logged = self.logged(LOG_HTML="false")
        self.assertNotIn(SECRET, logged)
        self.assertIn("<%d characters>" % len("<p>%s</p>" % SECRET), logged)
        self.assertIn(SECRET, self.answer.solution.response)

    def test_log_html_still_writes_the_page(self):
        logged = self.logged(LOG_HTML=" True ")
        self.assertIn("<p>%s</p>" % SECRET, logged)

    def test_nothing_is_prepared_for_a_line_nobody_sees(self):
        with patch.object(redact, "response") as prepare:
            self.logged(level="INFO")
        prepare.assert_not_called()


class ResponseLogTest(unittest.TestCase):

    def logged(self, **solution):
        req = V1RequestBase({"cmd": "request.get", "url": "https://example-site.tld/"})
        res = V1ResponseBase({"status": "ok", "message": "",
                              "solution": dict({"url": "https://example-site.tld/", "status": 200}, **solution)})
        return _logged(self, req, res)

    def test_a_solved_cookie_value_is_not_logged(self):
        self.assertNotIn(SECRET, self.logged(cookies=[{"name": "cf_clearance", "value": SECRET}]))

    def test_a_set_cookie_header_is_not_logged(self):
        self.assertNotIn(SECRET, self.logged(headers={"Set-Cookie": "cf_clearance=%s; Path=/" % SECRET}))

    def test_the_turnstile_token_is_not_logged(self):
        self.assertNotIn(SECRET, self.logged(turnstile_token=SECRET))

    def test_the_cookie_names_are_still_logged(self):
        self.assertIn("cf_clearance", self.logged(cookies=[{"name": "cf_clearance", "value": SECRET}]))


class LibraryLogTest(unittest.TestCase):

    def test_libraries_that_quote_credentials_stay_quiet_at_any_level(self):
        root = logging.getLogger()
        before = root.level
        self.addCleanup(root.setLevel, before)
        root.setLevel(logging.DEBUG)
        redact.silence_libraries()
        for name in ("httpx", "httpcore.http11", "websockets.client"):
            with self.subTest(name=name):
                self.assertFalse(logging.getLogger(name).isEnabledFor(logging.INFO))


class ProxyUrlTest(unittest.TestCase):
    """The Chrome launch logs the proxy URL it hands to --proxy-server."""

    def test_a_password_in_the_userinfo_is_replaced(self):
        self.assertNotIn(SECRET, redact.url("http://me:%s@proxy.example-site.tld:8080" % SECRET))

    def test_the_rest_of_the_url_is_kept(self):
        self.assertEqual(redact.url("http://me:%s@proxy.example-site.tld:8080" % SECRET),
                         "http://me:<redacted>@proxy.example-site.tld:8080")

    def test_a_url_without_a_password_is_untouched(self):
        self.assertEqual(redact.url("socks5://proxy.example-site.tld:1080"), "socks5://proxy.example-site.tld:1080")


if __name__ == '__main__':
    unittest.main()


class ProxyUrlShapeTest(unittest.TestCase):
    """Every shape a proxy URL can arrive in, including the unparseable ones.

    urlsplit ends the authority at the first "/", "?" or "#", so a password
    carrying one of those reads as no password at all, and a URL with no scheme
    has no authority for it to find. This field's userinfo is the credential, so
    a shape that cannot be parsed goes whole rather than partly.
    """

    def test_a_password_containing_a_slash_is_not_logged(self):
        self.assertEqual(redact.proxy_url("http://acct:Xk9/%s@proxy:8080" % SECRET), redact.REDACTED)

    def test_a_password_containing_a_question_mark_is_not_logged(self):
        self.assertEqual(redact.proxy_url("http://acct:%s?x@proxy:8080" % SECRET), redact.REDACTED)

    def test_a_password_containing_a_hash_is_not_logged(self):
        self.assertEqual(redact.proxy_url("http://acct:%s#x@proxy:8080" % SECRET), redact.REDACTED)

    def test_a_url_with_no_scheme_is_not_logged(self):
        self.assertEqual(redact.proxy_url("acct:%s@proxy:8080" % SECRET), redact.REDACTED)

    def test_an_ordinary_credentialed_url_keeps_its_shape(self):
        self.assertEqual(redact.proxy_url("http://acct:%s@proxy:8080" % SECRET),
                         "http://acct:<redacted>@proxy:8080")

    def test_a_url_without_credentials_is_left_alone(self):
        self.assertEqual(redact.proxy_url("http://proxy.tld:8080"), "http://proxy.tld:8080")


class ProxyFieldShapeTest(unittest.TestCase):
    """The proxy field is logged before anything checks its type."""

    def logged(self, proxy):
        req = V1RequestBase({"cmd": "request.get", "url": "https://example-site.tld/",
                             "proxy": proxy})
        return _logged(self, req, V1ResponseBase({}))

    def test_a_proxy_inside_a_list_is_not_logged(self):
        self.assertNotIn(SECRET, self.logged([{"url": "http://u:%s@p:8080" % SECRET}]))

    def test_a_url_inside_a_list_is_not_logged(self):
        self.assertNotIn(SECRET, self.logged({"url": ["http://u:%s@p:8080" % SECRET]}))

    def test_a_url_inside_an_object_is_not_logged(self):
        self.assertNotIn(SECRET, self.logged({"url": {"inner": "http://u:%s@p:8080" % SECRET}}))

    def test_a_well_formed_proxy_still_shows_its_server(self):
        self.assertIn("proxy.tld", self.logged({"url": "http://proxy.tld:8080"}))
