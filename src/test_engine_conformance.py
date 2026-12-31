"""One suite, both engines, for every rule that must hold identically.

The engines were written against each other rather than against a shared rule,
so the same defect landed in both at once: on 2026-08-25 both read the cookie
jar before `waitInSeconds` instead of after. A rule that must hold for both is
pinned once, and this is that pin for the rules no shared kernel covers yet.

Every test runs over both engines through `engine_fakes`, and reports which one
failed. Rules genuinely specific to one engine do not belong here: those are
capabilities, and they are tested where they live.

Run: PYTHONPATH=src uv run --no-project python -m unittest test_engine_conformance
"""
import base64
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pipeline
from detection import (ACCESS_DENIED_SELECTORS, ACCESS_DENIED_TITLES,
                       CHALLENGE_SELECTORS, CHALLENGE_TITLES, TURNSTILE_SELECTORS)
from engine_fakes import HARNESSES, World
from engines import chrome_engine
from postform import form_url

STEALTH = HARNESSES[1]
FEED = b'<?xml version="1.0"?>\n<rss version="2.0"><channel><title>a &amp; b</title></channel></rss>'
FORM = form_url("https://example-site.tld/")
BLOCKED = "Access denied | example-site.tld used Cloudflare to restrict access"


class EngineConformanceTest(unittest.TestCase):

    def each(self, **fields):
        """Yield (engine name, result) for the same world and request on both."""
        world = World()
        for harness in HARNESSES:
            yield harness.name, harness.solve(world, **fields), world

    # ---- the cookie jar is read last ---------------------------------------

    def test_cookies_set_during_the_wait_are_returned(self):
        # The defect that motivated this suite, in both engines at once.
        for name, result, _ in self.each(waitInSeconds=2):
            with self.subTest(engine=name):
                self.assertIn("late", [c["name"] for c in result.cookies])

    def test_cookies_are_returned_when_only_cookies_were_asked_for(self):
        for name, result, _ in self.each(returnOnlyCookies=True):
            with self.subTest(engine=name):
                self.assertEqual([c["name"] for c in result.cookies], ["early"])

    # ---- returnOnlyCookies drops exactly two things ------------------------

    def test_only_cookies_drops_the_body(self):
        for name, result, _ in self.each(returnOnlyCookies=True):
            with self.subTest(engine=name):
                self.assertIsNone(result.response)

    def test_only_cookies_drops_the_headers(self):
        for name, result, _ in self.each(returnOnlyCookies=True):
            with self.subTest(engine=name):
                self.assertIsNone(result.headers)

    # ---- an ordinary solve -------------------------------------------------

    def test_an_ordinary_solve_returns_the_page(self):
        for name, result, world in self.each():
            with self.subTest(engine=name):
                self.assertEqual(result.response, world.html)

    def test_the_reported_url_is_the_page_that_answered(self):
        # Not the URL the caller asked for: a challenge redirects, and a client
        # that follows solution.url has to reach what was actually returned.
        world = World(final_url="https://example-site.tld/after-redirect")
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                self.assertEqual(harness.solve(world).url, world.final_url)

    def test_a_page_that_moves_after_load_is_returned_as_it_settled(self):
        # A site's own script guard checks the browser, then redirects to the
        # page it was guarding. The document there at load is the guard, which
        # is not what the caller asked for.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                # One world per engine: settling moves the world's page.
                world = World(moves_to=("https://example-site.tld/guarded", "<p>guarded</p>"))
                self.assertEqual(harness.solve(world).response, "<p>guarded</p>")

    def test_a_page_that_moves_after_load_reports_where_it_settled(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World(moves_to=("https://example-site.tld/guarded", "<p>guarded</p>"))
                self.assertEqual(harness.solve(world).url, "https://example-site.tld/guarded")

    def test_an_unreachable_host_fails_the_request(self):
        # Never "ok" with the browser's own error page as the response.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                for method in ("GET", "POST"):
                    with self.subTest(method=method), self.assertRaises(Exception):
                        harness.solve(World(unreachable=True), method=method, postData="a=b")

    def test_a_page_blocked_or_lost_during_the_wait_fails_the_request(self):
        for harness in HARNESSES:
            for turns_into in ("blocked", "error"):
                for method in ("GET", "POST"):
                    with self.subTest(engine=harness.name, turns_into=turns_into, method=method), \
                            self.assertRaises(Exception):
                        harness.solve(World(turns_into=turns_into), method=method, postData="a=1",
                                      waitInSeconds=3)

    def test_a_page_that_only_scrolls_and_then_brings_none_fails(self):
        with self.assertRaisesRegex(Exception, "without a page"):
            HARNESSES[0].solve(World(url="https://example-site.tld/#part", no_page=True))

    def test_chrome_fails_when_the_site_answers_without_a_page(self):
        # Playwright's goto raises for this by itself.
        with self.assertRaisesRegex(Exception, "without a page"):
            HARNESSES[0].solve(World(no_page=True))

    def test_a_page_that_moves_while_it_is_read_is_read_again(self):
        # The address of one page came back with the HTML of the next.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                result = harness.solve(World(
                    moves_while_read=("https://example-site.tld/next", "<p>next</p>")))
                self.assertEqual((result.url, result.response),
                                 ("https://example-site.tld/next", "<p>next</p>"))

    def test_a_widget_nobody_solves_does_not_withhold_a_page_of_the_site_s_own(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World(title="Sign in", challenged_for=10 ** 6,
                              selectors={*TURNSTILE_SELECTORS, "#turnstile-wrapper"})
                self.assertEqual(harness.solve(world, timeout=5).status, 200)

    def test_an_address_the_browser_is_already_on_is_loaded_again(self):
        # With a # in it the browser only scrolls, so a session handed back the
        # page of an earlier request, and cookies sent along were never used.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                # Without a path the browser adds a slash of its own.
                world = World(url="https://example-site.tld#part", already_there=True,
                              final_url="https://example-site.tld/#part")
                harness.solve(world)
                self.assertEqual(len(world.navigations), 1)

    def test_a_download_a_page_starts_does_not_lend_it_its_headers(self):
        for rewrites_address in (False, True):
            with self.subTest(rewrites_address=rewrites_address), \
                    patch.dict(os.environ, {"RESPONSE_HEADERS": "true"}):
                world = World(unshown_headers={"content-type": "application/pdf"},
                              rewrites_address=rewrites_address)
                result = HARNESSES[1].solve(world)
                self.assertEqual((result.content_type, result.headers),
                                 (None, world.response_headers))

    # ---- an answer that is not a page --------------------------------------

    def test_a_feed_is_returned_as_the_site_sent_it(self):
        for harness in HARNESSES:
            for kind, is_shown in (("application/rss+xml", False), ("application/xml", True)):
                with self.subTest(engine=harness.name, kind=kind):
                    result = harness.solve(World(document=(kind, FEED), is_shown=is_shown,
                                                 response_headers={"content-type": kind}))
                    self.assertEqual((result.response, result.content_type), (FEED.decode(), None))

    def test_a_file_behind_a_challenge_is_the_answer(self):
        # The challenge page stays up, because a file never replaces it.
        for title, selectors in (("Just a moment...", ()), ("Vent litt ...", ("#challenge-form",))):
            with self.subTest(title=title):
                result = STEALTH.solve(World(title=title, selectors=frozenset(selectors),
                                             challenged_for=10 ** 6,
                                             document=("application/x-bittorrent", b"d8:\xff")))
                self.assertEqual((result.content_type, base64.b64decode(result.response), result.url),
                                 ("application/x-bittorrent", b"d8:\xff",
                                  "https://example-site.tld/feed"))

    def test_only_the_cookies_of_a_file_behind_a_challenge_are_a_clearance(self):
        result = STEALTH.solve(World(title="Just a moment...", challenged_for=10 ** 6,
                                     html='<div id="challenge-form">window._cf_chl_opt',
                                     document=("application/rss+xml", FEED)),
                               returnOnlyCookies=True)
        self.assertEqual((result.is_challenged, bool(result.cookies)), (False, True))

    def test_a_file_a_page_of_the_site_starts_is_not_the_answer(self):
        # With its own widget the page reads as a challenge, and is still the site's.
        for selectors, challenged_for in (((), 0), (TURNSTILE_SELECTORS, 10 ** 6)):
            with self.subTest(selectors=selectors):
                world = World(title="Sign in", clears_to="Sign in", is_started_by_page=True,
                              selectors=frozenset(selectors), challenged_for=challenged_for, document=("application/zip", b"PK"))
                self.assertEqual(STEALTH.solve(world, timeout=5).response, world.html)

    def test_a_file_sent_before_the_caller_s_cookies_were_set_is_not_the_answer(self):
        world = World(document=("application/zip", b"PK"))
        # The browser shows a page the second time.
        result = STEALTH.solve(world, cookies=[{"name": "a", "value": "1"}])
        self.assertEqual(result.response, world.html)

    def test_a_session_is_left_on_no_page_and_with_no_file(self):
        world = World(title="Just a moment...", challenged_for=10 ** 6,
                      document=("application/zip", b"PK"))
        STEALTH.solve(world)
        self.assertEqual((world.left_page, world.deleted), (True, ["https://example-site.tld/feed"]))

    def test_a_file_over_the_limit_fails_the_request(self):
        with patch("documents.MAX_FILE_BYTES", 1), self.assertRaisesRegex(Exception, "over the limit"):
            STEALTH.solve(World(document=("application/zip", b"PK")))

    def test_a_file_that_broke_off_is_not_an_answer(self):
        with self.assertRaisesRegex(Exception, "broke off after 2 of 9000 bytes"):
            STEALTH.solve(World(document=("application/zip", b"PK"), document_length=9000))

    def test_a_post_answered_with_a_file_returns_it(self):
        world = World(document=("application/zip", b"PK"), final_url=FORM)
        result = STEALTH.solve(world, method="POST", postData="a=1")
        self.assertEqual((base64.b64decode(result.response), STEALTH.request.post_sent), (b"PK", True))

    def test_a_rewritten_address_is_not_the_answer_to_a_post(self):
        with self.assertRaises(Exception):
            HARNESSES[1].solve(World(title=BLOCKED, challenged_for=10 ** 6, unanswered=True, rewrites_address=True),
                               method="POST", postData="a=1")
        self.assertTrue(HARNESSES[1].request.post_sent)

    def test_a_challenge_is_left_before_another_engine_sends_the_form(self):
        # Cleared later, it would pass its own copy on.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World(title=BLOCKED, challenged_for=10 ** 6)
                with self.assertRaises(Exception):
                    harness.solve(world, method="POST", postData="a=1")
                self.assertEqual((world.left_page, harness.request.post_sent), (True, False))

    def test_an_ordinary_solve_reports_200(self):
        for name, result, _ in self.each():
            with self.subTest(engine=name):
                self.assertEqual(result.status, 200)

    def test_an_unchallenged_page_says_so(self):
        # The controller and the passthrough both key on this string.
        for name, result, _ in self.each():
            with self.subTest(engine=name):
                self.assertEqual(result.message, "Challenge not detected!")

    def test_html_carries_no_content_type(self):
        # Absent for HTML keeps the payload byte-identical to FlareSolverr's.
        for name, result, _ in self.each():
            with self.subTest(engine=name):
                self.assertIsNone(result.content_type)

    def test_the_user_agent_is_reported(self):
        for name, result, world in self.each():
            with self.subTest(engine=name):
                self.assertEqual(result.user_agent, world.user_agent)

    # ---- the screenshot is opt-in ------------------------------------------

    def test_no_screenshot_unless_asked(self):
        for name, result, _ in self.each():
            with self.subTest(engine=name):
                self.assertIsNone(result.screenshot)

    def test_a_screenshot_when_asked(self):
        for name, result, world in self.each(returnScreenshot=True):
            with self.subTest(engine=name):
                self.assertEqual(base64.b64decode(result.screenshot), world.screenshot)

    # ---- one cookie dialect reaches the client -----------------------------

    def test_a_returned_cookie_uses_the_selenium_expiry_key(self):
        # Playwright says "expires" as a float; a client must not be able to tell
        # which engine solved the request.
        for name, result, _ in self.each():
            with self.subTest(engine=name):
                early = [c for c in result.cookies if c["name"] == "early"][0]
                self.assertEqual(early["expiry"], 1893456000)

    def test_both_engines_report_a_token_the_page_already_carries(self):
        # A widget the site solved by itself, with no count to press it: the
        # token means the same thing whichever engine answered.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                # One world per engine: a world records how often it was looked
                # at, and the second engine would start where the first stopped.
                world = World(selectors=frozenset(TURNSTILE_SELECTORS), challenged_for=1,
                              turnstile_token="0.ALREADY-SOLVED")
                self.assertEqual(harness.solve(world).turnstile_token, "0.ALREADY-SOLVED")

    def test_both_engines_wait_for_a_widget_that_fills_its_token_by_itself(self):
        # The widget passes on its own a moment after load. Stealth waits for it
        # as a challenge; Chrome, with no count to press with, has to wait for it
        # too or the same page answers with a token on one engine only.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                # The widget stays on the page while it fills, as a real one does.
                world = World(selectors=frozenset(TURNSTILE_SELECTORS), challenged_for=6,
                              turnstile_token="0.SELF-SOLVED", token_empty_reads=3)
                self.assertEqual(harness.solve(world).turnstile_token, "0.SELF-SOLVED")

    def test_both_engines_report_that_token_on_a_post_too(self):
        # The method decides whether a checkbox can be pressed, not whether a
        # token that is already there can be read.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World(selectors=frozenset(TURNSTILE_SELECTORS), challenged_for=1,
                              turnstile_token="0.ALREADY-SOLVED")
                result = harness.solve(world, method="POST", postData="a=1")
                self.assertEqual(result.turnstile_token, "0.ALREADY-SOLVED")

    def test_a_post_with_cookies_is_submitted_once_and_after_them(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World()
                harness.solve(world, method="POST", postData="a=1",
                              cookies=[{"name": "sid", "value": "1"}])
                self.assertEqual(world.order, ["cookies", "form"])

    def test_the_form_is_served_from_the_site_s_own_origin(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World(url="https://example-site.tld/login?next=1")
                harness.solve(world, method="POST", postData="a=1")
                self.assertEqual([address for address, _markup in world.forms],
                                 [FORM])

    def test_an_answered_post_is_reported_as_sent(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                harness.solve(World(), method="POST", postData="a=1")
                self.assertTrue(harness.request.post_sent)

    def test_a_blocked_post_is_reported_as_not_sent(self):
        # Another engine may still get through, and there is nothing to repeat.
        # Also when the block comes up where a challenge was.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                for world in (World(title=BLOCKED, challenged_for=10 ** 6),
                              World(title="Just a moment...", challenged_for=8, clears_to=BLOCKED)):
                    with self.subTest(title=world.title):
                        with self.assertRaises(Exception):
                            harness.solve(world, method="POST", postData="a=1")
                        self.assertFalse(harness.request.post_sent)

    def test_a_page_of_the_site_s_own_titled_access_denied_is_its_answer(self):
        # Nothing on it says Cloudflare stopped the form, a wrong password can.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                with self.assertRaises(Exception):
                    harness.solve(World(title="Access denied"), method="POST", postData="a=1")
                self.assertTrue(harness.request.post_sent)

    def test_a_post_passed_on_to_another_address_is_reported_as_sent(self):
        # A 307 from the site, unless it only repeats the address over https.
        for harness in HARNESSES:
            for url, final_url, is_sent in (
                    ("https://example-site.tld/", "https://example-site.tld/pay", True),
                    ("http://example-site.tld/", "https://example-site.tld/", False)):
                with self.subTest(engine=harness.name, url=url):
                    world = World(title=BLOCKED, challenged_for=10 ** 6, passed_on=True, url=url, final_url=final_url)
                    with self.assertRaises(Exception):
                        harness.solve(world, method="POST", postData="a=1")
                    self.assertEqual(harness.request.post_sent, is_sent)

    def test_the_form_is_only_ever_given_out_once(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World(asks_for_form_again=True)
                harness.solve(world, method="POST", postData="a=1")
                self.assertEqual(len(world.forms), 1)

    def test_a_form_a_page_sends_by_itself_does_not_make_a_get_a_post(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                harness.solve(World(unanswered=True))
                self.assertFalse(getattr(harness.request, "post_sent", False))

    def test_a_form_that_goes_out_while_its_page_is_left_is_reported_as_sent(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                with self.assertRaises(Exception):
                    harness.solve(World(title=BLOCKED, challenged_for=10 ** 6, sends_on_leaving=True),
                                  method="POST", postData="a=1")
                self.assertTrue(harness.request.post_sent)

    def test_a_post_the_site_has_not_answered_yet_is_reported_as_sent(self):
        # The page that stood in front of the site still shows meanwhile.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                with self.assertRaises(Exception):
                    harness.solve(World(title=BLOCKED, challenged_for=10 ** 6, unanswered=True),
                                  method="POST", postData="a=1")
                self.assertTrue(harness.request.post_sent)

    def test_solving_stops_in_time_for_the_wait_that_was_asked_for(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                started = time.monotonic()
                with self.assertRaisesRegex(Exception, "Challenge still present"):
                    harness.solve(World(title="Just a moment...", challenged_for=10 ** 9),
                                  timeout=9.0, waitInSeconds=6)
                self.assertLess(time.monotonic() - started, 6)

    def test_a_page_that_is_still_arriving_after_the_wait_is_read_whole(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World(turns_into="half")
                self.assertEqual(harness.solve(world, waitInSeconds=1).response, world.html)

    def test_a_challenge_that_comes_back_is_not_taken_for_solved(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World(title="Just a moment...", challenged_for=2)
                world.on_clear = lambda: setattr(world, "challenged_for", len(world.looks) + 4)
                harness.solve(world)
                self.assertGreater(len(world.looks), world.challenged_for)

    def test_a_solve_survives_the_moment_between_two_pages(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World(title="Just a moment...", challenged_for=2, rootless_looks=1)
                self.assertEqual(harness.solve(world).message, "Challenge solved!")

    def test_a_page_behind_a_challenge_gets_time_to_finish(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World(title="Just a moment...", challenged_for=2,
                              moves_to=("https://example-site.tld/guarded", "<p>guarded</p>"))
                self.assertEqual(harness.solve(world).response, "<p>guarded</p>")

    def test_a_page_load_ends_in_time_for_the_wait_that_was_asked_for(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World()
                harness.solve(world, timeout=30.0, waitInSeconds=7)
                self.assertAlmostEqual(world.load_limits[0], 20, delta=1)

    def test_a_challenge_cleared_by_the_last_press_is_solved(self):
        # Chrome's press takes about nine seconds and can end past the deadline.
        world = World(title="Just a moment...", challenged_for=10 ** 9)
        real_sleep = time.sleep
        with patch.object(chrome_engine, "click_verify",
                          lambda _driver: (real_sleep(1.2), setattr(world, "challenged_for", 0))):
            result = HARNESSES[0].solve(world, timeout=10.0, waitInSeconds=5)
        self.assertEqual(result.message, "Challenge solved!")

    def test_the_token_is_the_one_the_page_has_when_it_is_read(self):
        class Renewed(World):
            def wait_over(self):
                self.turnstile_token = "0.RENEWED"

        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = Renewed(selectors=frozenset(TURNSTILE_SELECTORS), challenged_for=1,
                                turnstile_token="0.FIRST")
                self.assertEqual(harness.solve(world, waitInSeconds=2).turnstile_token, "0.RENEWED")

    def test_only_a_browser_that_is_gone_settles_that_a_held_form_was_not_sent(self):
        # Chrome's connection used to close first, which proves nothing.
        for is_gone in (True, False):
            with self.subTest(is_gone=is_gone):
                req = SimpleNamespace(post_sent=True)
                form = chrome_engine._FormPost(req)
                devtools = MagicMock()
                driver = MagicMock(current_window_handle="1")
                with patch.object(chrome_engine, "connect", return_value=devtools):
                    with form.follow(driver):
                        form.held_by = form.shown
                self.assertFalse(devtools.close.called)
                form._follower = MagicMock()
                form._follower.is_alive.return_value = not is_gone
                form.browser_closed()
                self.assertEqual((req.post_sent, devtools.close.called), (not is_gone, True))

    def test_a_crashed_page_cannot_send_the_form_it_held(self):
        for crashed in ("page", "browser"):
            with self.subTest(crashed=crashed):
                with self.assertRaises(Exception):
                    HARNESSES[1].solve(World(title=BLOCKED, challenged_for=10 ** 6, crashed=crashed),
                                       method="POST", postData="a=1")
                self.assertFalse(HARNESSES[1].request.post_sent)

    def test_a_post_that_never_got_a_connection_is_reported_as_not_sent(self):
        # Unless the browser had sent it before its last try was refused.
        for harness in HARNESSES:
            for was_written in (False, True):
                with self.subTest(engine=harness.name, was_written=was_written):
                    with self.assertRaisesRegex(Exception, "Navigation failed"):
                        harness.solve(World(unreachable=True, was_written=was_written),
                                      method="POST", postData="a=1")
                    self.assertEqual(harness.request.post_sent, was_written)

    def test_a_form_page_the_site_was_asked_for_leaves_a_connection_behind(self):
        # An https-only site: the first load got past the route (stealth only).
        with self.assertRaises(Exception):
            HARNESSES[1].solve(World(url="http://example-site.tld/a", https_only=True,
                                     unreachable=True), method="POST", postData="a=1")
        self.assertTrue(HARNESSES[1].request.post_sent)

    def test_a_post_redirected_to_a_block_page_is_reported_as_sent(self):
        # The site took the form; only the page it led to is blocked.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World(title=BLOCKED, challenged_for=10 ** 6, redirected=True,
                              final_url="https://example-site.tld/receipt")
                with self.assertRaises(Exception):
                    harness.solve(world, method="POST", postData="a=1")
                self.assertTrue(harness.request.post_sent)

    def test_a_form_for_an_http_page_is_sent_to_the_http_address(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World(url="http://example-site.tld/login")
                harness.solve(world, method="POST", postData="a=1")
                self.assertEqual(['action="http://example-site.tld/login"' in markup
                                  for _address, markup in world.forms], [True])

    def test_a_password_in_the_url_is_not_logged(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name), self.assertLogs(level="DEBUG") as logs:
                harness.solve(World(url="https://user:S3CRET@example-site.tld/"))
            self.assertNotIn("S3CRET", "".join(logs.output))

    def test_a_post_whose_challenge_cleared_is_reported_as_sent(self):
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                harness.solve(World(title="Just a moment...", challenged_for=8),
                              method="POST", postData="a=1")
                self.assertTrue(harness.request.post_sent)

    def test_a_post_answered_with_no_page_does_not_return_the_form(self):
        # A 204 or a download leaves the browser on the form that was submitted.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name), self.assertRaises(Exception):
                harness.solve(World(final_url=FORM),
                              method="POST", postData="a=1")

    def test_a_returned_cookie_never_carries_the_playwright_key(self):
        for name, result, _ in self.each():
            with self.subTest(engine=name):
                self.assertNotIn("expires", [k for c in result.cookies for k in c])

    def test_a_session_cookie_has_no_expiry_at_all(self):
        for name, result, _ in self.each(waitInSeconds=2):
            with self.subTest(engine=name):
                late = [c for c in result.cookies if c["name"] == "late"][0]
                self.assertNotIn("expiry", late)

    def test_another_site_s_cookies_are_never_returned(self):
        # A client adds returned cookies by name with no domain check, because
        # the Chrome engine only ever reported the page's own. A session that
        # has visited two sites must not hand one site's clearance to the other.
        world = World(foreign_cookies=[("other_site_clearance", "1", None)])
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                result = harness.solve(world)
                self.assertNotIn("other_site_clearance",
                                 [c["name"] for c in result.cookies])

    def test_after_a_redirect_to_another_host_only_its_cookies_are_returned(self):
        # Chrome reports the document it ended on. Scoping the stealth read to
        # the requested URL, or to that and the final one together, would also
        # hand back the first host's cookies.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World(final_url="https://other-site.tld/landed",
                              foreign_cookies=[("other_site_clearance", "1", None)])
                self.assertEqual([c["name"] for c in harness.solve(world).cookies],
                                 ["other_site_clearance"])

    def test_both_engines_agree_on_the_cookie_key_set(self):
        seen = {name: sorted({k for c in result.cookies for k in c})
                for name, result, _ in self.each()}
        self.assertEqual(seen["chrome"], seen["stealth"])


class DisableMediaConformanceTest(unittest.TestCase):
    """One request option, one meaning, whichever engine answers.

    It used to mean "images, CSS and fonts" on Chrome and "images, video and
    fonts" on the stealth engine, while the README promised the first on both.
    """

    def blocked(self, **fields):
        for harness in HARNESSES:
            world = World()
            harness.solve(world, **fields)
            yield harness.name, world.blocked_kinds

    def test_both_engines_block_the_same_kinds(self):
        got = dict(self.blocked(disableMedia=True))
        self.assertEqual(got["chrome"], got["stealth"])

    def test_the_kinds_are_the_ones_the_readme_promises(self):
        for name, kinds in self.blocked(disableMedia=True):
            with self.subTest(engine=name):
                self.assertEqual(kinds, {"image", "stylesheet", "font"})

    def test_a_request_that_does_not_ask_blocks_nothing(self):
        # Chrome sessions keep this setting between requests, so "nothing" has
        # to be stated rather than left to whatever the last request set.
        for name, kinds in self.blocked(disableMedia=False):
            with self.subTest(engine=name):
                self.assertEqual(kinds, set())


class ResponseHeaderConformanceTest(unittest.TestCase):
    """The first feature written once under the shared seam.

    The two engines get response headers from completely different places: the
    Chrome engine reads the browser's CDP performance log, the stealth engine
    reads the main-frame navigation response it already tracks. A client cannot
    tell which one answered, so both have to say the same thing.
    """

    HEADERS = {"content-type": "text/html", "cf-ray": "abc123"}

    def solved(self, enabled):
        env = {"RESPONSE_HEADERS": "true"} if enabled else {}
        for harness in HARNESSES:
            with patch.dict(os.environ, env, clear=True):
                yield harness.name, harness.solve(World(response_headers=dict(self.HEADERS)))

    def test_off_by_default_both_report_an_empty_map(self):
        # solution.headers has been {} since the fork; turning it on unasked
        # would change every response.
        for name, result in self.solved(enabled=False):
            with self.subTest(engine=name):
                self.assertEqual(result.headers, {})

    def test_switched_on_both_report_the_real_headers(self):
        for name, result in self.solved(enabled=True):
            with self.subTest(engine=name):
                self.assertEqual(result.headers, self.HEADERS)

    def test_both_engines_agree_exactly(self):
        got = dict(self.solved(enabled=True))
        self.assertEqual(got["chrome"].headers, got["stealth"].headers)

    def test_the_headers_describe_the_final_page(self):
        # The Chrome engine sees one entry per document, and a cleared challenge
        # leaves an earlier one behind; the last is the page the caller asked for.
        for name, result in self.solved(enabled=True):
            with self.subTest(engine=name):
                self.assertNotIn("cf-mitigated", result.headers)


class NavigationConformanceTest(unittest.TestCase):
    """Both engines load the page the same number of times, for the same reasons."""

    def navigations(self, **fields):
        for harness in HARNESSES:
            world = World()
            harness.solve(world, **fields)
            yield harness.name, len(world.navigations)

    def test_a_plain_request_loads_the_page_once(self):
        for name, count in self.navigations():
            with self.subTest(engine=name):
                self.assertEqual(count, 1)

    def test_supplied_cookies_force_a_second_load(self):
        # Cookies can only be set against an origin, so the document fetched to
        # get there was fetched without them. Skipping the reload leaves them
        # set but unused, which looks like they were ignored.
        for name, count in self.navigations(cookies=[{"name": "a", "value": "1"}]):
            with self.subTest(engine=name):
                self.assertEqual(count, 2)

    def test_a_cookie_with_no_domain_is_accepted_by_both(self):
        """The shape the README documents, and the one clients actually send.

        Playwright refuses a cookie carrying neither a url nor a domain/path
        pair, and refuses the whole batch with it, so this failed the entire
        request on the stealth engine while working on the Chrome one. Selenium
        anchors such a cookie to the page it is on; the stealth engine now does
        the same rather than handing the browser something it will reject.
        """
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World()
                harness.solve(world, cookies=[{"name": "a", "value": "1"}])
                self.assertEqual(len(world.cookies_set), 1)

    def test_a_cookie_with_a_path_and_no_domain_is_accepted_by_both(self):
        # Playwright takes a url or a domain/path pair, never a url with a path,
        # so anchoring this one to the request URL failed the whole request.
        for harness in HARNESSES:
            with self.subTest(engine=harness.name):
                world = World()
                harness.solve(world, cookies=[{"name": "a", "value": "1", "path": "/dl"}])
                self.assertEqual(len(world.cookies_set), 1)

    def test_a_cookie_with_no_path_applies_to_the_whole_site(self):
        # Selenium's default. Anchoring to the request URL scoped it to that
        # URL's directory instead, so a cookie set from /a/b was not sent to /c.
        world = World()
        HARNESSES[1].solve(world, cookies=[{"name": "a", "value": "1"}])
        self.assertEqual(world.cookies_set[0].get("path"), "/")

    def test_an_empty_cookie_list_does_not_force_one(self):
        for name, count in self.navigations(cookies=[]):
            with self.subTest(engine=name):
                self.assertEqual(count, 1)


class DetectionConformanceTest(unittest.TestCase):
    """Both engines reach the same verdict about a page from the same lists.

    The verdict rule is written once in `pipeline.py`; these pin that both
    engines still act on it, which the kernel alone cannot show.
    """

    def verdicts(self, **world):
        for harness in HARNESSES:
            try:
                yield harness.name, harness.solve(World(**world)).message
            except Exception as e:
                yield harness.name, "RAISED: " + str(e)

    def test_a_clean_page_is_not_a_challenge(self):
        for name, message in self.verdicts():
            with self.subTest(engine=name):
                self.assertEqual(message, "Challenge not detected!")

    def test_a_denied_title_is_refused(self):
        for name, message in self.verdicts(title=ACCESS_DENIED_TITLES[0], challenged_for=9):
            with self.subTest(engine=name):
                self.assertIn("Cloudflare has blocked this request", message)

    def test_both_engines_refuse_in_the_same_words(self):
        # Clients match on this text, so the two engines cannot each keep their
        # own copy of it: it is pipeline.BLOCKED_MESSAGE for both.
        for name, message in self.verdicts(title=ACCESS_DENIED_TITLES[0], challenged_for=9):
            with self.subTest(engine=name):
                self.assertIn(pipeline.BLOCKED_MESSAGE, message)

    def test_a_denied_selector_is_refused(self):
        for name, message in self.verdicts(
                selectors=frozenset({ACCESS_DENIED_SELECTORS[0]}), challenged_for=9):
            with self.subTest(engine=name):
                self.assertIn("Cloudflare has blocked this request", message)

    def test_a_challenge_title_is_solved(self):
        for name, message in self.verdicts(title=CHALLENGE_TITLES[0], challenged_for=1):
            with self.subTest(engine=name):
                self.assertEqual(message, "Challenge solved!")

    def test_a_challenge_selector_is_solved(self):
        for name, message in self.verdicts(
                selectors=frozenset({CHALLENGE_SELECTORS[0]}), challenged_for=1):
            with self.subTest(engine=name):
                self.assertEqual(message, "Challenge solved!")

    def test_only_the_stealth_engine_treats_a_bare_widget_as_a_challenge(self):
        """The one declared difference, asserted rather than left to be discovered.

        A standalone Turnstile widget is a challenge to the stealth engine,
        which can click it by coordinate, and not to the Chrome engine, which
        can only reach a checkbox through a tab count the caller has to supply
        as `tabs_till_verify`. Detecting it without that count would send Chrome
        into a wait loop it cannot win, which costs the whole budget. This is a
        capability boundary, so it is asserted here; if it ever stops being one,
        this test is what says so.
        """
        got = dict(self.verdicts(selectors=frozenset(TURNSTILE_SELECTORS), challenged_for=1))
        self.assertEqual(got["stealth"], "Challenge solved!")
        self.assertEqual(got["chrome"], "Challenge not detected!")


if __name__ == '__main__':
    unittest.main()

