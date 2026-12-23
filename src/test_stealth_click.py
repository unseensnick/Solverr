"""Browser-free tests for the stealth engine's challenge wait and widget click.

Covers the things a live check cannot pin down cheaply: which rect the checkbox
click is aimed at, that a clear reading is confirmed before the challenge is
called solved, and that an already-answered widget is left alone.

Run: PYTHONPATH=src uv run --no-project python -m unittest test_stealth_click
"""
import asyncio
import threading
import time
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pipeline
from detection import ACCESS_DENIED_TITLES, INTERSTITIAL_SELECTORS, TURNSTILE_SELECTORS
import engine_fakes
from engine_fakes import StealthHarness, World
from engines import stealth_engine
from engines.stealth_engine import StealthEngine
from postform import form_url, is_form_page

TOKEN_INPUT = TURNSTILE_SELECTORS[0]

# A round is (page title, selectors present). The engine reads page.title() once
# at the top of every detection pass, so one round is consumed per pass.
CHALLENGED = ("Just a moment...", frozenset({"#challenge-form"}))
CLEARED = ("Example Domain", frozenset())
# The page Cloudflare serves when the address itself is refused.
DENIED = (ACCESS_DENIED_TITLES[0], frozenset())
# A site's own widget: the token input with none of Cloudflare's page markup.
WIDGET = ("Sign in", frozenset({TOKEN_INPUT}))
# The same, on a site that happens to name its container the way Cloudflare's
# interstitial names one. Still a widget, not a full-page challenge.
WIDGET_IN_NAMED_WRAPPER = ("Sign in", frozenset({TOKEN_INPUT, "#turnstile-wrapper"}))
# Cloudflare's interstitial, which carries the same input inside its own page.
INTERSTITIAL = ("Just a moment...", frozenset({"#challenge-form", TOKEN_INPUT}))

CHECKBOX_ROW = {"x": 100.0, "y": 200.0, "width": 300.0, "height": 65.0}
FULL_PAGE = {"x": 0.0, "y": 0.0, "width": 1280.0, "height": 800.0}
# An inline wrapper the page collapsed around the hidden input: too narrow, and
# too short, to be the checkbox row a click has to land on.
NARROW_BOX = {"x": 100.0, "y": 200.0, "width": 24.0, "height": 65.0}
FLAT_BOX = {"x": 100.0, "y": 200.0, "width": 300.0, "height": 4.0}
IFRAME_RECT = {"x": 400.0, "y": 500.0, "width": 300.0, "height": 65.0}


class FakeMouse:
    def __init__(self):
        self.clicks = []

    async def click(self, x, y):
        self.clicks.append((x, y))


class FakeLocator:
    def __init__(self, count, box=None, value=""):
        self._count = count
        self._box = box
        self._value = value

    @property
    def first(self):
        return self

    async def count(self):
        return self._count

    async def bounding_box(self, timeout=None):
        return self._box

    async def input_value(self, timeout=None):
        return self._value


class FakeElement:
    def __init__(self, box):
        self._box = box

    async def bounding_box(self):
        return self._box


class FakeFrame:
    def __init__(self, url, box):
        self.url = url
        self._box = box

    async def frame_element(self):
        return FakeElement(self._box)


class FakePage:
    """Answers exactly the reads the detection and click paths make.

    ``rounds`` scripts what the page looks like over time; the last entry repeats
    once the script runs out. ``token`` is the value property of the Turnstile
    input, which is the only place a real token ever appears: the widget assigns
    it, and an assignment leaves the content attribute empty.
    """

    url = "https://example.tld/"

    def __init__(self, rounds, *, token="", container_box=None, frames=(),
                 selector_raises_once=False):
        self._rounds = list(rounds)
        self._title, self._present = self._rounds[0]
        self.token = token
        self.container_box = container_box
        self.frames = list(frames)
        self.mouse = FakeMouse()
        # What a live page does when it navigates under a read in flight.
        self._selector_raises_once = selector_raises_once

    async def title(self):
        if len(self._rounds) > 1:
            self._rounds.pop(0)
        self._title, self._present = self._rounds[0]
        return self._title

    async def query_selector(self, selector):
        if self._selector_raises_once:
            self._selector_raises_once = False
            raise Exception("Execution context was destroyed, most likely because of a navigation")
        return object() if selector in self._present else None

    def locator(self, selector):
        if selector == TOKEN_INPUT:
            return FakeLocator(1 if TOKEN_INPUT in self._present else 0, value=self.token)
        if TOKEN_INPUT in self._present and selector.endswith("ancestor::div[1]"):
            return FakeLocator(1, box=self.container_box)
        return FakeLocator(0)

    async def wait_for_load_state(self, state, timeout=None):
        return None


def engine() -> StealthEngine:
    """A StealthEngine with no background event loop: these coroutines run here."""
    return StealthEngine.__new__(StealthEngine)


async def wait_until_cleared(page, budget=6.0) -> bool:
    deadline = asyncio.get_running_loop().time() + budget
    return await engine()._wait_until_cleared(page, deadline)


# The confirm delay and the poll interval are the clock, and waiting them out
# would make every test below take seconds for no added coverage.
fast_clock = patch.multiple("engines.stealth_engine",
                            _CHALLENGE_CONFIRM_SECONDS=0.01, _POLL_SECONDS=0.01)


class WidgetMeasurement(unittest.IsolatedAsyncioTestCase):

    async def test_the_container_is_clicked_when_no_frame_exposes_the_widget(self):
        page = FakePage([INTERSTITIAL], container_box=CHECKBOX_ROW)

        await engine()._click_turnstile(page)

        self.assertEqual(page.mouse.clicks, [(130.0, 232.5)])

    async def test_the_widget_iframe_wins_over_its_container(self):
        page = FakePage([INTERSTITIAL], container_box=CHECKBOX_ROW,
                        frames=[FakeFrame("https://challenges.cloudflare.com/x", IFRAME_RECT)])

        await engine()._click_turnstile(page)

        self.assertEqual(page.mouse.clicks, [(430.0, 532.5)])

    async def test_a_frame_with_no_url_falls_through_to_the_container(self):
        page = FakePage([INTERSTITIAL], container_box=CHECKBOX_ROW,
                        frames=[FakeFrame("", IFRAME_RECT)])

        await engine()._click_turnstile(page)

        self.assertEqual(page.mouse.clicks, [(130.0, 232.5)])

    async def test_a_page_sized_container_is_not_taken_for_a_widget(self):
        page = FakePage([INTERSTITIAL], container_box=FULL_PAGE)

        self.assertIsNone(await engine()._widget_box(page))

    async def test_a_container_narrower_than_a_checkbox_row_is_not_a_widget(self):
        page = FakePage([INTERSTITIAL], container_box=NARROW_BOX)

        self.assertIsNone(await engine()._widget_box(page))

    async def test_a_container_flatter_than_a_checkbox_row_is_not_a_widget(self):
        page = FakePage([INTERSTITIAL], container_box=FLAT_BOX)

        self.assertIsNone(await engine()._widget_box(page))

    async def test_nothing_is_clicked_when_the_widget_cannot_be_measured(self):
        page = FakePage([INTERSTITIAL], container_box=None)

        self.assertFalse(await engine()._click_turnstile(page))


class TokenRead(unittest.IsolatedAsyncioTestCase):

    async def test_the_token_comes_from_the_value_property(self):
        page = FakePage([WIDGET], token="cf-token-value")

        self.assertEqual(await engine()._turnstile_token(page), "cf-token-value")

    async def test_an_unanswered_widget_reports_no_token(self):
        page = FakePage([WIDGET], token="")

        self.assertIsNone(await engine()._turnstile_token(page))


class InterstitialRead(unittest.IsolatedAsyncioTestCase):
    """Asked exactly when the token fills, which is when the page navigates."""

    async def test_a_read_that_races_the_clearing_navigation_is_not_fatal(self):
        # The filled token is what makes an interstitial submit and leave, so
        # this read is the most likely one to find the document gone.
        page = FakePage([WIDGET], selector_raises_once=True)

        self.assertFalse(await engine()._is_interstitial(page))


class ChallengeWait(unittest.IsolatedAsyncioTestCase):

    @fast_clock
    async def test_a_challenge_that_clears_and_stays_clear_is_solved(self):
        page = FakePage([CHALLENGED, CLEARED, CLEARED])

        self.assertTrue(await wait_until_cleared(page))

    @fast_clock
    async def test_a_page_that_clears_under_the_click_is_solved(self):
        # The page leaves while the press is still being delivered.
        page = FakePage([INTERSTITIAL], container_box=CHECKBOX_ROW)

        async def click(_x, _y):
            page._rounds = [CLEARED]
            raise Exception("Mouse.click: the page did not handle mouse event 40 within 5 s")

        page.mouse.click = click

        self.assertTrue(await wait_until_cleared(page))

    @fast_clock
    async def test_a_marker_vanishing_between_rounds_is_not_a_solved_challenge(self):
        page = FakePage([CHALLENGED, CLEARED, CHALLENGED])

        self.assertFalse(await wait_until_cleared(page, budget=0.2))

    @fast_clock
    async def test_a_challenge_that_never_clears_gives_up_at_the_deadline(self):
        page = FakePage([CHALLENGED])

        self.assertFalse(await wait_until_cleared(page, budget=0.2))

    @fast_clock
    async def test_an_answered_interstitial_widget_is_not_pressed_again(self):
        page = FakePage([INTERSTITIAL], token="already-answered",
                        container_box=CHECKBOX_ROW)

        await wait_until_cleared(page, budget=0.2)

        self.assertEqual(page.mouse.clicks, [])

    @fast_clock
    async def test_a_checkbox_that_appears_later_is_still_clicked(self):
        # Cloudflare injects the widget after the interstitial's first render, so
        # what the page carried at the first look does not decide the whole wait.
        page = FakePage([CHALLENGED, INTERSTITIAL], container_box=CHECKBOX_ROW)

        await wait_until_cleared(page, budget=0.3)

        self.assertNotEqual(page.mouse.clicks, [])

    @fast_clock
    async def test_a_page_that_turns_denied_mid_wait_is_refused_in_the_shared_words(self):
        page = FakePage([CHALLENGED, DENIED])

        with self.assertRaises(Exception) as caught:
            await wait_until_cleared(page, budget=0.3)

        self.assertEqual(str(caught.exception), pipeline.BLOCKED_MESSAGE)

    @fast_clock
    async def test_an_answered_standalone_widget_is_solved(self):
        page = FakePage([WIDGET], token="cf-token-value")

        self.assertTrue(await wait_until_cleared(page))

    @fast_clock
    async def test_a_widget_in_a_cloudflare_named_wrapper_still_counts_as_solved(self):
        page = FakePage([WIDGET_IN_NAMED_WRAPPER], token="cf-token-value")

        self.assertTrue(await wait_until_cleared(page))

    @fast_clock
    async def test_an_answered_interstitial_is_not_solved_until_its_markup_goes(self):
        page = FakePage([INTERSTITIAL], token="cf-token-value")

        self.assertFalse(await wait_until_cleared(page, budget=0.2))


if __name__ == "__main__":
    unittest.main()


class StuckInterstitial(unittest.IsolatedAsyncioTestCase):
    """Cloudflare sometimes serves a checkbox no press can tick; loading the page
    again is what clears it."""

    def setUp(self):
        clock = patch.multiple("engines.stealth_engine", _CHALLENGE_CONFIRM_SECONDS=0.01,
                               _POLL_SECONDS=0.01, _STUCK_SECONDS=0.1, _RELOAD_ROOM_SECONDS=0.05)
        clock.start()
        self.addCleanup(clock.stop)
        self.reloads = []

    async def wait(self, page, budget, reload=None):
        loop = asyncio.get_running_loop()
        started = loop.time()

        async def counted(_deadline):
            self.reloads.append(loop.time() - started)
            if reload is not None:
                await reload()
        return await engine()._wait_until_cleared(page, started + budget, counted)

    async def test_a_page_that_never_clears_is_loaded_again(self):
        page = FakePage([INTERSTITIAL], container_box=CHECKBOX_ROW)

        async def clears():
            page._rounds = [CLEARED]

        self.assertTrue(await self.wait(page, 5, clears))
        self.assertEqual(len(self.reloads), 1)

    async def test_the_new_page_is_pressed_without_waiting_out_the_old_cooldown(self):
        page = FakePage([INTERSTITIAL], container_box=CHECKBOX_ROW)

        await self.wait(page, 0.25)

        self.assertEqual(len(page.mouse.clicks), 2)

    async def test_each_page_gets_twice_as_long_as_the_one_before(self):
        # A slow site must not be cut off at the same point every time.
        page = FakePage([INTERSTITIAL])

        await self.wait(page, 0.65)

        self.assertEqual(len(self.reloads), 2)
        self.assertGreaterEqual(self.reloads[1] - self.reloads[0], 0.2)

    async def test_an_answered_challenge_is_left_to_submit(self):
        # The token is on its way to the site; a reload would throw it away.
        page = FakePage([INTERSTITIAL], token="answered")

        self.assertFalse(await self.wait(page, 0.3))
        self.assertEqual(self.reloads, [])

    async def test_a_page_is_not_reloaded_without_time_left_to_solve_it(self):
        page = FakePage([INTERSTITIAL])

        self.assertFalse(await self.wait(page, 0.13))
        self.assertEqual(self.reloads, [])

    async def test_a_sites_own_widget_is_never_reloaded(self):
        page = FakePage([WIDGET], container_box=CHECKBOX_ROW)

        self.assertFalse(await self.wait(page, 0.3))
        self.assertEqual(self.reloads, [])


class ReloadingThePage(unittest.TestCase):
    """The reload the solve hands to the wait, through the whole stealth solve."""

    def solve(self, method="GET", world=None, fails=True, **page):
        world = world or World(title="Vent litt ...", challenged_for=10 ** 6,
                               selectors={INTERSTITIAL_SELECTORS[0]})
        for name, replacement in page.items():
            patcher = patch.object(engine_fakes._PlaywrightPage, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)
        with patch.multiple(stealth_engine, _POLL_SECONDS=0.01, _CHALLENGE_CONFIRM_SECONDS=0.01,
                            _STUCK_SECONDS=0.1, _RELOAD_ROOM_SECONDS=0.05), \
                self.assertRaises(Exception) if fails else nullcontext() as caught:
            StealthHarness().solve(world, timeout=1.0, method=method, postData="a=b")
        return world, str(caught.exception) if fails else None

    def test_a_site_that_answers_before_the_form_settles_is_not_an_error(self):
        async def goto(page, url, **_kwargs):
            raise Exception("Page.goto: Navigation is interrupted by another navigation")

        with patch.object(engine_fakes._PlaywrightPage, "goto", goto):
            result = StealthHarness().solve(World(), method="POST", postData="a=b")
        self.assertEqual(result.status, 200)

    def test_the_browsers_own_error_page_is_not_a_result(self):
        for method in ("GET", "POST"):
            with self.subTest(method=method), self.assertRaises(Exception) as caught:
                StealthHarness().solve(World(error_page=True), method=method, postData="a=b")
            self.assertIn("Navigation failed", str(caught.exception))

    def test_a_post_answered_with_no_page_does_not_use_up_the_time_limit(self):
        # The library leaves the wait for the next page running after a 204 or a
        # download, and only reports what became of the request.
        submit = SimpleNamespace(is_navigation_request=lambda: True)
        for event, about in (("requestfailed", submit), ("download", object())):
            handlers = {}

            async def goto(page, _url, **_kwargs):
                submit.frame = page.main_frame
                page.world.final_url = form_url("https://example-site.tld/")
                handlers[event](about)

            async def wait_for_url(_page, _matches, **_kwargs):
                await asyncio.sleep(30)

            def on(_page, name, handler):
                handlers[name] = handler

            with self.subTest(event=event), \
                    patch.multiple(engine_fakes._PlaywrightPage, goto=goto, wait_for_url=wait_for_url, on=on), \
                    patch.object(stealth_engine, "_NO_PAGE_SECONDS", 0.01, create=True), \
                    self.assertRaises(Exception) as caught:
                StealthHarness().solve(World(), timeout=2.0, method="POST", postData="a=b")
            self.assertIn("without a page", str(caught.exception))

    def test_a_form_for_an_https_only_site_is_sent_over_https(self):
        world = World(url="http://example-site.tld/login", https_only=True)
        StealthHarness().solve(world, method="POST", postData="a=b")
        self.assertEqual(['action="https://example-site.tld/login"' in markup
                          for _address, markup in world.forms], [True])

    def test_a_service_worker_cannot_keep_the_form_from_being_sent(self):
        world = World(service_worker=True)
        StealthHarness().solve(world, method="POST", postData="a=100%25+b")
        self.assertEqual(['value="100% b"' in markup for _address, markup in world.forms], [True])

    def test_an_error_never_quotes_a_form_left_by_an_earlier_request(self):
        async def goto(_page, _url, **_kwargs):
            raise Exception('Page.goto: interrupted by another navigation to "data:text/html,<input value=hunter2>"')

        with patch.object(engine_fakes._PlaywrightPage, "goto", goto), \
                self.assertRaises(Exception) as caught:
            StealthHarness().solve(World())
        self.assertNotIn("hunter2", str(caught.exception))

    def test_a_form_that_cannot_load_fails_without_quoting_its_fields(self):
        async def goto(_page, url, **_kwargs):
            if url.startswith("data:"):
                raise Exception(f'Page.goto: refused "{url}"')

        with patch.object(engine_fakes._PlaywrightPage, "goto", goto), \
                self.assertRaises(Exception) as caught:
            StealthHarness().solve(World(), method="POST", postData="pw=hunter2")
        self.assertNotIn("hunter2", str(caught.exception))

    def test_a_form_that_never_loads_does_not_use_up_the_time_limit(self):
        limits = []

        async def goto(_page, _url, timeout=0, **_kwargs):
            limits.append(timeout)
            raise stealth_engine.PlaywrightTimeoutError("Page.goto: Timeout")

        with patch.object(engine_fakes._PlaywrightPage, "goto", goto), self.assertRaises(Exception):
            StealthHarness().solve(World(), timeout=60.0, method="POST", postData="a=b")
        self.assertEqual(limits, [stealth_engine._FORM_LOAD_MS])

    def test_a_stuck_solve_navigates_again(self):
        for method in ("GET", "POST"):
            with self.subTest(method=method):
                world, message = self.solve(method)
                self.assertGreater(len(world.navigations), 1)
                # Read before the submit lands, the form page passes for a solve.
                self.assertEqual(world.left_form, len(world.navigations) if method == "POST" else 0)
                self.assertIn("Challenge still present", message)

    def test_a_form_still_on_its_way_to_the_site_is_not_sent_again(self):
        world = World(title="Vent litt ...", challenged_for=10 ** 6, unanswered=True,
                      selectors={INTERSTITIAL_SELECTORS[0]})
        self.solve("POST", world)
        self.assertEqual(len(world.forms), 1)

    def test_a_challenge_that_sends_the_form_as_it_is_reloaded_ends_the_solve(self):
        world = World(title="Vent litt ...", challenged_for=10 ** 6, sends_on_leaving=True,
                      selectors={INTERSTITIAL_SELECTORS[0]})
        self.solve("POST", world)
        self.assertEqual(len(world.forms), 1)

    def test_an_answer_does_not_wait_for_a_browser_that_will_not_close(self):
        stuck = threading.Event()
        self.addCleanup(stuck.set)
        eng = StealthEngine.__new__(StealthEngine)
        eng._runtime = SimpleNamespace(run=lambda *_a, **_k: stuck.wait(5))
        started = time.monotonic()
        with patch.object(stealth_engine, "_CLOSE_WAIT_SECONDS", 0.05):
            eng._close_context(SimpleNamespace(close=lambda: None))
        self.assertLess(time.monotonic() - started, 2)

    def test_the_paid_solver_is_reached_through_the_browser_proxy(self):
        proxy = {"server": "http://p:1"}
        with patch.object(stealth_engine.paid_captcha, "client", side_effect=RuntimeError) as client, \
                self.assertRaises(RuntimeError):
            asyncio.run(StealthEngine.__new__(StealthEngine)._api_solve(None, None, proxy))
        self.assertEqual(client.call_args.args[2], proxy)

    def test_a_failed_navigation_does_not_quote_the_url_login(self):
        async def fail(_page, _url, **_k):
            raise Exception('Page.goto: Navigation to "https://user:S3CRET@example-site.tld/" is '
                            'interrupted\nCall log:\n  - navigating to "https://user:S3CRET@h/"')

        with patch.object(engine_fakes._PlaywrightPage, "goto", fail), \
                self.assertRaises(Exception) as caught:
            StealthHarness().solve(World(url="https://user:S3CRET@example-site.tld/"))
        self.assertIn("is interrupted", str(caught.exception))
        self.assertNotIn("S3CRET", str(caught.exception))

    def test_a_refused_cookie_does_not_quote_the_others(self):
        async def refuse(_context, _cookies):
            raise Exception('Browser.setCookies: failed with parameters { "value": "S3CRET" }')

        with patch.object(engine_fakes._PlaywrightContext, "add_cookies", refuse), \
                self.assertRaises(Exception) as caught:
            StealthHarness().solve(World(), cookies=[{"name": "a", "value": "S3CRET"}])
        self.assertIn("refused the cookies", str(caught.exception))
        self.assertNotIn("S3CRET", str(caught.exception))

    def test_the_paid_solver_does_not_send_an_answered_form_again(self):
        # The site's own answer, carrying a widget nobody has solved.
        world = World(title="Sign in", challenged_for=10 ** 6, selectors=set(TURNSTILE_SELECTORS))
        with patch.object(stealth_engine.config, "api_solver_enabled", lambda: True), \
                patch.object(stealth_engine, "ClickSolver") as solver:
            self.solve("POST", world, fails=False)
        self.assertEqual((len(world.forms), solver.called), (1, False))

    def test_the_paid_solver_loads_the_page_a_redirect_led_to(self):
        world = World(title="Sign in", challenged_for=10 ** 6, selectors=set(TURNSTILE_SELECTORS),
                      redirected=True, final_url="https://example-site.tld/receipt")
        solver = MagicMock()
        solver.return_value.__aenter__ = AsyncMock()
        solver.return_value.__aexit__ = AsyncMock(return_value=False)
        with patch.object(stealth_engine.config, "api_solver_enabled", lambda: True), \
                patch.object(StealthEngine, "_api_solve", AsyncMock()) as paid, \
                patch.object(stealth_engine, "ClickSolver", solver):
            self.solve("POST", world, fails=False)
        self.assertEqual((len(world.forms), solver.called), (1, True))
        # Its calls take the proxy this browser is on.
        self.assertEqual(paid.call_args.args[2], {"server": "http://p:1"})

    def test_a_reload_cut_off_while_its_form_is_out_does_not_reach_the_paid_solver(self):
        world = World(title="Vent litt ...", challenged_for=10 ** 6,
                      selectors={INTERSTITIAL_SELECTORS[0]})
        real = engine_fakes._PlaywrightPage.goto

        async def goto(page, url, **kwargs):
            if not world.forms:
                return await real(page, url, **kwargs)
            await page._serve_form(engine_fakes._Route("document", url))
            shown = engine_fakes._Response(page)
            shown.url, shown.request.method = url, "GET"
            for handler in page._response_handlers:
                handler(shown)
            for handler in page._request_handlers:
                handler(engine_fakes._Response(page).request)
            await asyncio.Event().wait()

        with patch.object(stealth_engine.config, "api_solver_enabled", lambda: True), \
                patch.object(stealth_engine, "ClickSolver") as solver:
            self.solve("POST", world, goto=goto)
        self.assertFalse(solver.called)

    def test_a_form_the_site_already_accepted_is_not_sent_again(self):
        # The POST was answered with a redirect, and only the page it led to is
        # challenged. The last document was asked for with a GET.
        loaded = []
        real = engine_fakes._PlaywrightPage.goto

        async def goto(page, url, **kwargs):
            if url != "about:blank":
                loaded.append(url)
            await real(page, url, **kwargs)

        self.solve(method="POST", goto=goto)
        self.assertEqual([is_form_page(u) for u in loaded[:2]], [True, True])
        loaded.clear()
        self.solve("POST", World(title="Vent litt ...", challenged_for=10 ** 6, redirected=True,
                                 selectors={INTERSTITIAL_SELECTORS[0]}), goto=goto)
        self.assertGreater(len(loaded), 1)
        self.assertEqual({is_form_page(u) for u in loaded[1:]}, {False})

    def test_a_challenge_that_clears_during_the_reload_is_not_an_error(self):
        real = engine_fakes._PlaywrightPage.goto
        for error in ('Navigation to "x" is interrupted by another navigation to "x"',
                      "NS_BINDING_ABORTED"):
            async def goto(page, *args, **kwargs):
                again = bool(page.world.navigations)
                await real(page, *args, **kwargs)
                if again:
                    raise Exception("Page.goto: " + error)

            with self.subTest(error=error):
                self.assertIn("Challenge still present", self.solve(goto=goto)[1])

    def test_a_resubmitted_form_answered_with_no_page_is_not_a_result(self):
        async def wait_for_url(page, _matches, **_kwargs):
            if len(page.world.navigations) > 1:
                page.world.final_url = form_url("https://example-site.tld/")
                page.world.challenged_for = 0
                raise Exception("NS_BINDING_ABORTED")

        self.assertIn("without a page", self.solve(method="POST", wait_for_url=wait_for_url)[1])

    def test_a_posts_answer_is_read_only_once_it_has_all_arrived(self):
        waits = []

        async def wait_for_load_state(_page, state=None, timeout=None):
            waits.append((state, timeout))
            if timeout:
                raise stealth_engine.PlaywrightTimeoutError("still arriving")

        with patch.object(engine_fakes._PlaywrightPage, "wait_for_load_state", wait_for_load_state):
            StealthHarness().solve(World(), method="POST", postData="a=b")
        self.assertEqual(waits[-1], ("domcontentloaded", 0))

    def test_a_reload_that_fails_is_reported(self):
        # Waiting on would read the browser's own error page as a cleared challenge.
        real = engine_fakes._PlaywrightPage.goto

        async def goto(page, *args, **kwargs):
            if page.world.navigations:
                raise Exception("Page.goto: NS_ERROR_NET_RESET")
            await real(page, *args, **kwargs)

        self.assertIn("NS_ERROR_NET_RESET", self.solve(goto=goto)[1])

    def test_a_reload_that_never_answers_ends_at_the_deadline(self):
        real = engine_fakes._PlaywrightPage.goto

        async def goto(page, *args, **kwargs):
            if page.world.navigations:
                await asyncio.Event().wait()
            await real(page, *args, **kwargs)

        started = time.monotonic()
        self.assertIn("Challenge still present", self.solve(goto=goto)[1])
        self.assertLess(time.monotonic() - started, 5)


class QueuedOnTheContext(unittest.IsolatedAsyncioTestCase):
    """Waiting for the context to be free is spent from the same budget."""

    async def test_the_wait_for_the_context_comes_out_of_the_budget(self):
        from dtos import V1RequestBase
        eng = engine()
        ctx = SimpleNamespace(lock=asyncio.Lock(), page=None)
        granted = []

        async def fake_solve(_req, _ctx, _method, timeout):
            granted.append(timeout)
            return "solved"

        eng._navigate_and_solve = fake_solve
        await ctx.lock.acquire()

        async def release_soon():
            await asyncio.sleep(0.2)
            ctx.lock.release()

        asyncio.create_task(release_soon())
        await eng._do_solve(V1RequestBase({"url": "https://example.tld/"}), ctx, "GET", 5.0)

        self.assertLess(granted[0], 5.0)


class ThrowawayClickPage(unittest.IsolatedAsyncioTestCase):
    """The page the paid solver runs on is closed even when it never starts."""

    def test_a_solver_that_fails_to_start_leaves_no_page_open(self):
        from engine_fakes import StealthHarness, World

        class _Failing:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                raise Exception("solver could not be prepared")

            async def __aexit__(self, *_exc):
                return False

        # Challenged for longer than the window can poll: the escalation is
        # only reached by a challenge that never clears on its own.
        world = World(title="Just a moment...", challenged_for=10 ** 6)
        with patch.object(stealth_engine.config, "api_solver_enabled", lambda: True), \
                patch.object(stealth_engine, "ClickSolver", _Failing), \
                patch.multiple(stealth_engine, _POLL_SECONDS=0.01,
                               _CHALLENGE_CONFIRM_SECONDS=0.01):
            try:
                StealthHarness().solve(world, timeout=1.0)
            except Exception:
                pass

        self.assertEqual([page.closed for page in world.extra_pages], [True])
