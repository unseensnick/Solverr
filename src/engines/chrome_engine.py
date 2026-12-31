"""Chrome engine: Selenium + vendored undetected_chromedriver.

FlareSolverr's original solving path, behind the Engine interface. It stays the
default engine because it empirically clears the hardest sites and already
supports sessions, POST, cookie injection and screenshots.

The clearing core below (`_evil_logic` and the Turnstile helpers) is still
upstream's and still syncs from it. What wraps it is ours: the session handover
and its lock, the browser identity, response headers, the shared spine calls,
and the share of `maxTimeout` this engine gets. Those have diverged from
upstream deliberately, and each divergence is recorded in
docs/dev/upstream-sync.md.
"""
import base64
import itertools
import json
import logging
import re
import threading
import time
from contextlib import contextmanager
from datetime import timedelta
from random import uniform
from typing import Optional
from urllib.parse import urlsplit

from func_timeout import FunctionTimedOut, func_timeout
from selenium.common import (NoSuchElementException, StaleElementReferenceException,
                             TimeoutException)
from selenium.webdriver.chrome.webdriver import WebDriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.expected_conditions import (
    presence_of_element_located, staleness_of, title_is)
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.support.wait import WebDriverWait
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

import assembly
import budget
import config
import documents
import geo
import pipeline
import redact
import utils
from detection import CHALLENGE_TITLES, CHALLENGE_SELECTORS, TURNSTILE_SELECTORS
from dtos import V1RequestBase
from engines.base import Engine, SolveResult
from postform import (FORM_CONTENT_TYPE, FORM_PATH, build_post_html, form_url, is_form_page,
                      is_https_upgrade,
                      require_an_answer)

# One CSS list rather than a selector-by-selector sweep, so the wait below is
# bounded once no matter how long TURNSTILE_SELECTORS grows.
_TURNSTILE_SELECTOR = ", ".join(TURNSTILE_SELECTORS)

# How long to let a Turnstile widget appear before deciding the page has none.
# driver.get() returns once the document is parsed, but a widget injected by
# Cloudflare's api.js lands after that: measured 2026-08-25 over four samples,
# the token input showed up 0.01s to 0.92s after the page had loaded. Five seconds is
# the same grace the stealth engine gives it through its networkidle settle
# (_NETWORKIDLE_MS), and only a request that asked for tabs_till_verify can wait
# it out on a page that turns out to have no widget at all.
_WIDGET_RENDER_SECONDS = 5

# The settle after a clean look. Chrome has no networkidle, so a page
# counts as settled once the same state reads back on _SETTLE_QUIET_POLLS polls
# in a row: 0.5s, Playwright's own networkidle window. The cap is the stealth
# engine's _NETWORKIDLE_MS. Counted in polls rather than clock time so a
# patched sleep cannot turn the wait into a busy loop.
_SETTLE_POLL_SECONDS = 0.1
_SETTLE_QUIET_POLLS = 5
_SETTLE_MAX_POLLS = 50
# timeOrigin changes with every new document, so a script that reloads the
# same URL still reads as a move. The resource count stands in for network
# activity, which Selenium cannot see without the performance log.
_PAGE_STATE_SCRIPT = ("return [location.href, document.readyState, performance.timeOrigin, "
                      "performance.getEntriesByType('resource').length]")

# How long the POST form may take to load, which needs no network.
_FORM_LOAD_SECONDS = 10.0
# How long a POST that was answered without a page may still turn into one.
_NO_PAGE_SECONDS = 2.0
# How long there may be no page at all while one replaces another.
_BETWEEN_PAGES_SECONDS = 2.0
# How long to wait for the last of what a page did before it was left.
_CATCH_UP_SECONDS = 2.0
# WebDriver's own limit on a page load, for a request that needs no shorter one.
_PAGE_LOAD_SECONDS = 300

# What disableMedia blocks: images, stylesheets and fonts, which is what the
# README promises and what the stealth engine blocks by resource type. Chrome
# has no resource-type filter, so the same rule is spelled as URL patterns.
_MEDIA_BLOCK_URLS = [
    # Images
    "*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp", "*.bmp", "*.svg", "*.ico",
    "*.PNG", "*.JPG", "*.JPEG", "*.GIF", "*.WEBP", "*.BMP", "*.SVG", "*.ICO",
    "*.tiff", "*.tif", "*.jpe", "*.apng", "*.avif", "*.heic", "*.heif",
    "*.TIFF", "*.TIF", "*.JPE", "*.APNG", "*.AVIF", "*.HEIC", "*.HEIF",
    # Stylesheets
    "*.css",
    "*.CSS",
    # Fonts
    "*.woff", "*.woff2", "*.ttf", "*.otf", "*.eot",
    "*.WOFF", "*.WOFF2", "*.TTF", "*.OTF", "*.EOT"
]

class ChromeEngine(Engine):
    """Solve challenges with a real Chromium driven by undetected_chromedriver."""

    name = "chrome"
    # A checkbox lives in a closed shadow root, so the only way in is the tab
    # order, and only the caller knows how many stops away it is.
    presses_checkbox_unaided = False

    def __init__(self, sessions):
        # Shared SessionStore; a Chrome session's payload is a live WebDriver.
        self._sessions = sessions

    def solve(self, req: V1RequestBase, method: str, timeout: float) -> SolveResult:
        # The share starts here, not once the browser is up: launching one takes
        # seconds, and they used to be spent outside the budget entirely.
        started = time.monotonic()
        driver = None
        # The session this request holds, given back in the finally below, which
        # runs in this thread and so survives func_timeout stopping the worker.
        session = None
        form = _FormPost(req) if method == "POST" else None
        # The proxy this browser actually exits through. For a session that is
        # the proxy it was built with, not the one on this request: the /v1
        # contract ignores a request proxy when a session is named, so taking it
        # from the request would pin the timezone to an exit the traffic never
        # uses, and say a different country than the browser's own language.
        browser_proxy = req.proxy
        try:
            if req.session:
                session_id = req.session
                ttl = timedelta(minutes=req.session_ttl_minutes) if req.session_ttl_minutes else None
                # One request at a time on a session's browser.
                session, fresh = self._sessions.borrow(
                    session_id, ttl, req.proxy, lambda: budget.remaining_share(started, timeout))
                browser_proxy = session.proxy
                # For the engine that may take over: by then the session can have
                # been destroyed, and its proxy forgotten.
                req.proxy = session.proxy

                if fresh:
                    logging.debug(f"new session created to perform the request (session_id={session_id})")
                else:
                    logging.debug(f"existing session is used to perform the request (session_id={session_id}, "
                                  f"lifetime={str(session.lifetime())}, ttl={str(ttl)})")

                driver = session.payload
            else:
                driver = utils.get_webdriver(req.proxy)
                logging.debug('New instance of webdriver has been created to perform the request')
            left = budget.remaining_share(started, timeout)
            if left > budget.SOLVE_MARGIN_SECONDS:
                # Skipped when the launch has already spent the share: the zone
                # comes from a lookup that is cold for a proxy nobody has
                # resolved yet, and paying for it here would leave the solve the
                # one-second floor and an instant timeout. A browser in the
                # container's timezone still solves.
                _apply_timezone(driver, browser_proxy)
                left = budget.remaining_share(started, timeout)
            else:
                logging.debug("no budget left to set the browser timezone")
            return func_timeout(left, self._solve_page, (req, driver, method, left, form))
        except FunctionTimedOut:
            # func_timeout stops the worker thread asynchronously, so the driver
            # command it was in the middle of can still be running when we get
            # here. Handing the session to the next request would put two
            # requests on one browser, which is what the lock exists to stop, so
            # the browser goes instead: the next request on this id builds a
            # fresh one, on the same proxy. Sessionless drivers are quit below.
            if session is not None:
                self._sessions.discard(session)
                if form is not None:
                    form.browser_closed()
            raise Exception(f'Error solving the challenge. Timeout after {timeout} seconds.')
        except Exception as e:
            if session is not None and form is not None and form.is_held():
                # The page could not be left, so only its browser can be closed.
                self._sessions.discard(session)
                form.browser_closed()
            raise Exception('Error solving the challenge. ' + str(e).replace('\n', '\\n'))
        finally:
            if driver is not None and req.session and config.response_headers():
                # A session's browser keeps its network log between requests and
                # only a read empties it. The read that reports the headers is
                # skipped under returnOnlyCookies and never reached when a solve
                # fails, so without this the log grows for the session's life.
                _drain_performance_log(driver)
            if session is not None:
                self._sessions.give_back(session)
            if not req.session and driver is not None:
                try:
                    utils.quit_driver(driver)
                    logging.debug('A used instance of webdriver has been destroyed')
                except Exception:
                    # Raised from here it would replace the answer already in hand.
                    logging.warning("Could not close a used browser", exc_info=True)
                if form is not None:
                    form.browser_closed()

    def _solve_page(self, req: V1RequestBase, driver: WebDriver, method: str,
                    timeout: float, form: Optional["_FormPost"] = None) -> SolveResult:
        if form is None:
            return self._evil_logic(req, driver, method, timeout)
        with form.follow(driver):
            try:
                return self._evil_logic(req, driver, method, timeout, form)
            except Exception:
                form.leave()
                raise

    def _evil_logic(self, req: V1RequestBase, driver: WebDriver, method: str,
                    timeout: float, form: Optional["_FormPost"] = None) -> SolveResult:
        message = ""
        wait = budget.wait_seconds(req)
        solve_deadline = budget.solve_deadline(time.monotonic(), timeout, wait)

        # optionally block resources like images/css/fonts using CDP
        disable_media = utils.get_config_disable_media()
        if req.disableMedia is not None:
            disable_media = req.disableMedia
        # Sent on every request, with an empty list when nothing is to be
        # blocked: a session's driver keeps this CDP state, so a block set once
        # went on blocking for every later request on that session, including
        # ones that asked for media. The stealth engine drops its own routing at
        # the end of each request for the same reason.
        block_urls = _MEDIA_BLOCK_URLS if disable_media else []
        try:
            logging.debug("Network.setBlockedURLs: %s", block_urls)
            driver.execute_cdp_cmd("Network.enable", {})
            driver.execute_cdp_cmd("Network.setBlockedURLs", {"urls": block_urls})
        except Exception:
            # if CDP commands are not available or fail, ignore and continue
            logging.debug("Network.setBlockedURLs failed or unsupported on this webdriver")

        # navigate to the page
        logging.debug("Navigating to... %s", redact.url(req.url))
        turnstile_token = None

        def navigate(_arg):
            if method == "POST":
                form.submit()
            else:
                _load(driver, req.url)

        def set_cookies(cookies):
            for cookie in cookies:
                if method == "POST":
                    _set_cookie_before_load(driver, cookie, req.url)
                else:
                    driver.delete_cookie(cookie['name'])
                    driver.add_cookie(cookie)

        # The navigate-then-cookies-then-navigate order is shared with the
        # stealth engine (pipeline.py); only the two steps above are Chrome's.
        # Set on every request, because a session's driver keeps it: a site that
        # never finishes loading must not use up `waitInSeconds`.
        driver.set_page_load_timeout(max(1.0, solve_deadline - time.monotonic()) if wait
                                     else _PAGE_LOAD_SECONDS)
        pipeline.run({pipeline.Step.NAVIGATE: navigate,
                      pipeline.Step.SET_COOKIES: set_cookies},
                     kernel=pipeline.approach, req=req, method=method)
        if wait:
            driver.set_page_load_timeout(_PAGE_LOAD_SECONDS)
        _raise_on_error_page(driver)
        require_an_answer(method, driver.current_url)

        # After the cookie reload, not before it: the reload replaces the document,
        # so a token resolved first described a page that no longer exists by the
        # time it was returned. POST is left out, as it was before.
        presses = method != "POST" and req.tabs_till_verify is not None
        if presses:
            turnstile_token = _resolve_turnstile_captcha(driver, req.tabs_till_verify, solve_deadline)

        # wait for the page
        if utils.get_config_log_html():
            logging.debug(f"Response HTML:\n{driver.page_source}")

        # The verdict rule is shared with the stealth engine (pipeline.py); only
        # the looks and the settle below are Chrome's. Whether a bare widget
        # counts as a challenge is the same fact as whether this engine can press
        # one, so it is read off the capability rather than written out a second
        # time: without a tabs_till_verify count there is no way to reach the
        # checkbox, and treating the widget as a challenge would spend the whole
        # budget in a wait loop that cannot win.
        looks = {
            pipeline.Look.TITLE: lambda _arg: driver.title,
            pipeline.Look.SELECTOR: lambda selector: bool(
                driver.find_elements(By.CSS_SELECTOR, selector)),
            pipeline.Look.REDIRECTED: lambda _arg: form.was_redirected(),
            pipeline.Step.SETTLE: lambda _arg: _settle(
                driver, solve_deadline),
        }
        found, _is_turnstile, reason = pipeline.run(
            looks, kernel=pipeline.settled_verdict,
            turnstile_is_a_challenge=self.presses_checkbox_unaided)

        def note_delivery(seen):
            if method == "POST":
                looked_at = None
                # Again when the page changed meanwhile: the look was at the old one.
                while looked_at != form.shown:
                    looked_at = form.shown
                    delivered = pipeline.run(looks, kernel=pipeline.post_delivered, found=seen)
                form.held_by = None if delivered else looked_at

        note_delivery(found)
        if found is pipeline.Verdict.DENIED:
            raise pipeline.Blocked()
        challenge_found = found is pipeline.Verdict.CHALLENGE
        if challenge_found:
            logging.info("Challenge detected. Found: " + str(reason))
            # The redirect wait below watches this element go stale.
            html_element = _root_element(driver)

        # Read once per request rather than per wait: the whole solve runs under
        # func_timeout(maxTimeout), so a larger value only slows the retry
        # cadence, it cannot outrun the request's share of the budget.
        wait_timeout = config.browser_wait_timeout()
        attempt = 0
        if challenge_found:
            while True:
                try:
                    attempt = attempt + 1
                    # wait until the title changes
                    for title in CHALLENGE_TITLES:
                        logging.debug("Waiting for title (attempt " + str(attempt) + "): " + title)
                        WebDriverWait(driver, wait_timeout).until_not(title_is(title))

                    # then wait until all the selectors disappear
                    for selector in CHALLENGE_SELECTORS:
                        logging.debug("Waiting for selector (attempt " + str(attempt) + "): " + selector)
                        WebDriverWait(driver, wait_timeout).until_not(
                            presence_of_element_located((By.CSS_SELECTOR, selector)))

                    # all elements not found
                    # Looked at again once the page has settled, as the stealth
                    # engine does: between two rounds of a challenge there is
                    # neither title nor markup.
                    _settle(driver, solve_deadline)
                    if pipeline.run(looks, kernel=pipeline.verdict,
                                    turnstile_is_a_challenge=self.presses_checkbox_unaided
                                    )[0] is pipeline.Verdict.CHALLENGE:
                        raise TimeoutException("the challenge came back")
                    # Cloudflare passes a held POST on once its challenge clears.
                    note_delivery(pipeline.Verdict.NONE)
                    break

                except TimeoutException:
                    logging.debug("Timeout waiting for selector")
                    # The site's own page may be up, still matching a selector.
                    note_delivery(pipeline.Verdict.CHALLENGE)

                    if wait and time.monotonic() > solve_deadline:
                        # What is left is for the wait, or for the other engine.
                        # Before the press: what one does is only seen after it.
                        raise Exception("Challenge still present after solving attempts")

                    click_verify(driver)

                    # update the html (cloudflare reloads the page every 5 s)
                    html_element = _root_element(driver)

            # waits until cloudflare redirection ends
            logging.debug("Waiting for redirect")
            # noinspection PyBroadException
            try:
                WebDriverWait(driver, wait_timeout).until(staleness_of(html_element))
            except Exception:
                logging.debug("Timeout waiting for redirect")

            try:
                pipeline.run(looks, kernel=pipeline.still_allowed)
            except pipeline.Blocked:
                # It stands where the challenge did, in front of the site.
                note_delivery(pipeline.Verdict.DENIED)
                raise

            logging.info("Challenge solved!")
            message = "Challenge solved!"
        else:
            logging.info("Challenge not detected!")
            message = "Challenge not detected!"

        if not presses:
            # No count, so there is no way to press the checkbox, but a widget
            # the page solves by itself fills its token a moment after load, and
            # the stealth engine waits for it and reports it. Read-only, after the
            # settle so a late widget is in the DOM. POST is not excluded here the
            # way pressing is: the stealth engine reads it either way, so
            # excluding it would make the field mean two things again.
            _await_turnstile_token(driver, solve_deadline)

        def check():
            _raise_on_error_page(driver)
            require_an_answer(method, driver.current_url)
            pipeline.run(looks, kernel=pipeline.still_allowed)

        # Reading the log empties it, and a page read twice needs all of it.
        network_log = []

        # Order and field rules live in assembly.py, shared with the stealth
        # engine. Only the reads below are Chrome's, and none of them is a rule.
        return assembly.run(req, message, {
            assembly.Read.URL: lambda: driver.current_url,
            assembly.Read.USER_AGENT: lambda: utils.get_user_agent(driver),
            # A press earned its token, whatever the page did with it since.
            assembly.Read.TOKEN: lambda: (turnstile_token if presses
                                          else _await_turnstile_token(driver, deadline=0)),
            assembly.Read.HEADERS: lambda: _response_headers(driver, network_log),
            assembly.Read.DOCUMENT: lambda: _document_id(driver),
            assembly.Read.WAIT: lambda: time.sleep(req.waitInSeconds),
            assembly.Read.CHECK: check,
            assembly.Read.BODY: lambda: (_xml_source(driver) or driver.page_source, None),
            assembly.Read.SCREENSHOT: lambda: driver.get_screenshot_as_png(),
            assembly.Read.COOKIES: lambda: driver.get_cookies(),
        })


def _load(driver: WebDriver, url: str) -> None:
    """Load `url`, and fail when the site answered without a page.

    driver.get() returns normally after a 204 or a download, with the page that
    was there before still in place: a session's previous one, or the browser's
    start page.
    """
    before = _document_id(driver)
    driver.get(url)
    if _document_id(driver) != before:
        return
    if "#" in url:
        # Perhaps already on this address, so that the browser only scrolled. Not
        # told by comparing the two: the browser spells an address its own way.
        # Not a refresh: that repeats the POST an earlier request left there.
        driver.get("about:blank")
        before = _document_id(driver)
        driver.get(url)
        if _document_id(driver) != before:
            return
    raise Exception("The site answered without a page, for example with a 204 or a download")


def _document_id(driver: WebDriver) -> str:
    """Names the document being shown; another one is given a new id.

    Raises when Chrome does not say, because without it a page left over from an
    earlier request cannot be told from the site's answer.
    """
    return driver.execute_cdp_cmd("Page.getFrameTree", {})["frameTree"]["frame"]["loaderId"]


def _xml_source(driver: WebDriver) -> Optional[str]:
    """The XML document being shown, as the site sent it, or None for any other.

    Chrome shows one inside a page of its own, so page_source is that page: the
    XML escaped in a <pre>, or a viewer with the document somewhere in it.
    """
    try:
        frame = driver.execute_cdp_cmd("Page.getFrameTree", {})["frameTree"]["frame"]
        kind = frame.get("mimeType")
        if not documents.may_be_xml(kind):
            return None
        source = driver.execute_cdp_cmd("Page.getResourceContent",
                                        {"frameId": frame["id"], "url": frame["url"]})
        if source["base64Encoded"] or not documents.is_xml(kind, source["content"]):
            return None
        return source["content"]
    except Exception:
        logging.debug("could not read the document's source", exc_info=True)
        return None


def _raise_on_error_page(driver: WebDriver) -> None:
    """Fail the way a failed driver.get() does when Chrome showed its own error page.

    Usually driver.get() raises net::ERR_..., but measured against an unresolvable
    host it returned normally 4 times in 12, with Chrome's neterror page in place,
    and that page was answered as "ok". Playwright's goto() always raises, so the
    stealth engine never did this. driver.current_url still names the requested
    URL there; only the document's own location says chrome-error://.
    """
    try:
        location = driver.execute_script("return location.href") or ""
    except Exception:
        logging.debug("could not check for an error page", exc_info=True)
        return
    if location.startswith("chrome-error://"):
        # The page's script names other codes too, so only the one it shows counts.
        code = re.search(r"errorCode\W+(ERR_[A-Z_]+)", driver.page_source or "")
        raise Exception(f"Navigation failed: {'net::' + code.group(1) if code else 'Chrome error page'}")


def _root_element(driver: WebDriver):
    """The page's html element, waited for: there is none between two pages."""
    return WebDriverWait(driver, _BETWEEN_PAGES_SECONDS).until(
        presence_of_element_located((By.TAG_NAME, "html")))


def _settle(driver: WebDriver, deadline: float) -> None:
    """Wait until the page stops loading and moving, or the cap or deadline.

    A read that fails is a document being replaced, so it never counts as quiet.
    """
    last, quiet = None, 0
    for _ in range(_SETTLE_MAX_POLLS):
        if time.monotonic() >= deadline:
            return
        try:
            state = driver.execute_script(_PAGE_STATE_SCRIPT)
        except Exception:
            state = None
        if state is not None and state == last and state[1] == "complete":
            quiet += 1
            if quiet >= _SETTLE_QUIET_POLLS:
                return
        else:
            quiet = 0
        last = state
        time.sleep(_SETTLE_POLL_SECONDS)
    logging.debug("page still moving after the settle cap")


def _response_headers(driver: WebDriver, entries: list) -> dict:
    """The returned page's response headers, or {} when the feature is off.

    Selenium has no API for these, so the browser is asked at launch to log
    network events (see get_webdriver) and the document responses are picked out
    of that log here. An iframe is a Document too, and a Cloudflare challenge
    leaves one behind, so only the main frame's count, whose id is the window
    handle. The stealth engine reports its main-frame navigation response for the
    same reason.

    Of those, the one that became the document being shown, or else the last. Not
    the one with the page's address: a script can change that, and a download the
    page starts is a main-frame document in the log as well.

    `entries` is what was read from the log before, and gets what is new.
    """
    if not config.response_headers():
        return {}
    entries += _drain_performance_log(driver) or []

    page, last, shown = {}, {}, _document_id(driver)
    main_frame = driver.current_window_handle
    for entry in entries:
        try:
            message = json.loads(entry['message'])['message']
            if message.get('method') != 'Network.responseReceived':
                continue
            params = message.get('params') or {}
            if params.get('type') != 'Document' or params.get('frameId') != main_frame:
                continue
            response = params.get('response') or {}
            headers = response.get('headers') or {}
            if not headers:
                continue
            last = headers
            if params.get('loaderId') == shown:
                page = headers
        except Exception:
            logging.debug("could not read a performance log entry", exc_info=True)
    return page or last


def _drain_performance_log(driver: WebDriver):
    """Read and so empty the browser's network log, or None when it has none.

    Reading is what empties it, and a session's driver lives across requests, so
    every request has to read it even when its headers are not going to be
    reported: under returnOnlyCookies, or after a solve that failed, the entries
    used to pile up in the browser for the life of the session.
    """
    try:
        return driver.get_log('performance')
    except Exception:
        logging.debug("performance log unavailable, reporting no response headers", exc_info=True)
        return None


def _apply_timezone(driver: WebDriver, proxy: dict = None) -> None:
    """Put Chrome in the same timezone the stealth engine would use.

    Chrome otherwise reports the container's timezone whatever the traffic exits
    through, so the same request answered by the two engines disagreed about
    where the browser was. Emulation.setTimezoneOverride changes the browser's
    own ICU clock rather than patching Intl in the page, so nothing in the
    document looks rewritten.

    Best-effort by design: a browser in the wrong timezone still solves, and this
    must never be the reason a request fails.
    """
    zone = geo.browser_timezone(geo.proxy_to_config(proxy))
    try:
        driver.execute_cdp_cmd("Emulation.setTimezoneOverride", {"timezoneId": zone})
    except Exception:
        logging.debug("could not set the browser timezone to %s", zone, exc_info=True)


def click_verify(driver: WebDriver, num_tabs: int = 1):
    try:
        logging.debug("Try to find the Cloudflare verify checkbox...")
        actions = ActionChains(driver)
        actions.pause(5 + uniform(0.1, 0.5))
        for _ in range(num_tabs):
            actions.send_keys(Keys.TAB).pause(0.1 + uniform(0.02, 0.1))
        actions.pause(1 + uniform(0.1, 0.5))
        actions.send_keys(Keys.SPACE).perform()

        logging.debug(f"Cloudflare verify checkbox clicked after {num_tabs} tabs!")
    except Exception:
        logging.debug("Cloudflare verify checkbox not found on the page.")
    finally:
        driver.switch_to.default_content()

    try:
        logging.debug("Try to find the Cloudflare 'Verify you are human' button...")
        button = driver.find_element(
            by=By.XPATH,
            value="//input[@type='button' and @value='Verify you are human']",
        )
        if button:
            actions = ActionChains(driver)
            actions.move_to_element_with_offset(button, 5, 7)
            actions.click(button)
            actions.perform()
            logging.debug("The Cloudflare 'Verify you are human' button found and clicked!")
    except Exception:
        logging.debug("The Cloudflare 'Verify you are human' button not found on the page.")

    time.sleep(2)


def _has_turnstile_widget(driver: WebDriver) -> bool:
    """Whether a Turnstile widget is on the page, waiting briefly for a late one.

    The read used to happen the instant driver.get() returned, which is before
    Cloudflare's api.js has injected the token input, so a widget that renders
    asynchronously was reported as no widget at all and the request answered
    "Challenge not detected!" with an empty token. WebDriverWait evaluates once
    before it sleeps, so a widget already in the DOM costs nothing here.
    """
    try:
        WebDriverWait(driver, _WIDGET_RENDER_SECONDS).until(
            presence_of_element_located((By.CSS_SELECTOR, _TURNSTILE_SELECTOR)))
        return True
    except TimeoutException:
        return False


def _turnstile_token_value(driver: WebDriver) -> Optional[str]:
    """Current value of the Turnstile token input, or None if it cannot be read.

    Located fresh on every call. Holding the element across the retry loop let a
    re-render raise StaleElementReferenceException out of the whole request,
    where a read that raced one only ever means "not solved yet" to the caller.
    """
    try:
        element = driver.find_element(By.CSS_SELECTOR, _TURNSTILE_SELECTOR)
        return element.get_attribute("value") or None
    except (NoSuchElementException, StaleElementReferenceException):
        logging.debug("turnstile token read raced a navigation", exc_info=True)
        return None


def _await_turnstile_token(driver: WebDriver, deadline: float) -> Optional[str]:
    """The token a widget on the page fills by itself, waiting up to
    _WIDGET_RENDER_SECONDS for it, or None at once when there is no widget.

    A widget that needs a press never fills, so that is what the wait costs on
    one. Counted in polls for the same reason as `_settle`.
    """
    if not driver.find_elements(By.CSS_SELECTOR, _TURNSTILE_SELECTOR):
        return None
    for _ in range(int(_WIDGET_RENDER_SECONDS / _SETTLE_POLL_SECONDS)):
        token = _turnstile_token_value(driver)
        if token or time.monotonic() >= deadline:
            return token
        time.sleep(_SETTLE_POLL_SECONDS)
    return _turnstile_token_value(driver)


def _get_turnstile_token(driver: WebDriver, tabs: int, deadline: float) -> Optional[str]:
    """Press the checkbox until the token changes, or the budget runs out.

    Returns None on the deadline rather than raising: an unsolved widget is a
    result the controller can retry on the other engine, while an exception here
    becomes a generic solve error. The loop was previously unbounded, which only
    stayed survivable because a widget that rendered late was never found at all.

    A pass is only started when the previous one's duration still fits, because
    one costs about nine seconds (click_verify's own pauses) and checking only at
    the top overran the deadline by a full pass. Measured against a live widget:
    that overrun was enough to trip func_timeout and turn "no token" into a
    timeout error. The first pass always runs, so a tiny budget still tries once.
    """
    current_value = _turnstile_token_value(driver)
    pass_seconds = 0.0
    while time.monotonic() + pass_seconds < deadline:
        pass_started = time.monotonic()
        click_verify(driver, num_tabs=tabs)
        turnstile_token = _turnstile_token_value(driver)
        if turnstile_token:
            if turnstile_token != current_value:
                logging.info("Turnstile token received")
                return turnstile_token
        logging.debug(f"Failed to extract token possibly click failed")

        # Reset focus. Reuses one id and removes the previous helper first:
        # prepending a fresh button per failed attempt stacked them up, and each
        # one is another stop in the tab order, so tabs_till_verify stopped
        # reaching the checkbox after the first retry. Kept nearly transparent
        # and click-through so it cannot cover the page it sits on top of.
        driver.execute_script("""
            let old = document.getElementById('__focus_helper');
            if (old) old.remove();

            let el = document.createElement('button');
            el.id = '__focus_helper';
            el.style.position = 'fixed';
            el.style.top = '0';
            el.style.left = '0';
            el.style.opacity = '0.01';
            el.style.pointerEvents = 'none';
            document.body.prepend(el);
            el.focus();
        """)
        time.sleep(1)
        pass_seconds = time.monotonic() - pass_started
    logging.warning("Turnstile checkbox did not produce a token within the request budget")
    return None


def _resolve_turnstile_captcha(driver: WebDriver, tabs: int, deadline: float) -> Optional[str]:
    """The Turnstile token for a page that carries a widget, or None."""
    if not _has_turnstile_widget(driver):
        logging.debug('Turnstile challenge not found')
        return None
    logging.info("Turnstile challenge detected. Selector found: " + _TURNSTILE_SELECTOR)
    return _get_turnstile_token(driver=driver, tabs=tabs, deadline=deadline)


def _set_cookie_before_load(driver: WebDriver, cookie: dict, url: str) -> None:
    """Set a caller's cookie for `url` while the browser is still elsewhere.

    Selenium's add_cookie only takes one for the page being shown.
    """
    params = {key: cookie[key] for key in ("name", "value", "domain", "path", "secure",
                                           "httpOnly", "sameSite") if key in cookie}
    if "expiry" in cookie:
        params["expires"] = cookie["expiry"]
    driver.execute_cdp_cmd("Network.deleteCookies", {"name": cookie["name"], "url": url})
    if not driver.execute_cdp_cmd("Network.setCookie", {**params, "url": url}).get("success"):
        raise Exception("Chrome refused the cookie '%s'" % cookie["name"])


class _FormPost:
    """Submits a POST from a form on the site's own origin, and follows it.

    Over a DevTools connection of its own: chromedriver holds every command back
    while a page load is paused, the one that would answer it included. The
    connection stays open for the solve, because a cleared challenge sends the
    form on by itself and chromedriver answers nothing until the site has.
    """

    def __init__(self, req: V1RequestBase):
        self._req = req
        self._driver = None
        self._ids = itertools.count(1)
        self._frame = None
        self._method = None
        # The form's own request, the one it failed as, and every request whose
        # headers Chrome has put on a connection.
        self._form_request = None
        self._failed = None
        self._written = set()
        # The browser has sent the form and does not show an answer yet.
        self.is_unanswered = False
        # How many pages have been shown, and the one of them last seen standing
        # in front of the site, form in hand.
        self.shown = 0
        self.held_by = None
        # The site passed the form itself on, with a 307 or 308.
        self._was_passed_on = False
        self._times_sent = 0
        # The last command of `leave`, and whether Chrome has answered it.
        self._last_command = None
        self._caught_up = threading.Event()

    @contextmanager
    def follow(self, driver: WebDriver):
        self._driver = driver
        address = driver.capabilities["goog:chromeOptions"]["debuggerAddress"]
        self._devtools = connect(
            f"ws://{address}/devtools/page/{driver.current_window_handle}",
            max_size=None, proxy=None, close_timeout=1)
        try:
            yield
        finally:
            # A page that still holds the form is watched until its browser is
            # gone: `browser_closed` ends this then.
            if not self.is_held():
                self._devtools.close()

    def was_redirected(self) -> bool:
        """Whether the site took the form and sent the browser on."""
        return self._was_passed_on or (self._method is not None and self._method != "POST")

    def is_held(self) -> bool:
        """Whether a page in front of the site has the form and can still send it."""
        return self.held_by == self.shown and not self.is_unanswered

    def leave(self):
        """Leave a page that still holds the form, so it cannot send it later.

        Only then may another engine send it: a challenge that clears passes its
        own copy on.
        """
        times_sent = self._times_sent
        if not self.is_held():
            return
        try:
            self._driver.get("about:blank")
            # What the page did before it went may still be on its way here.
            self._last_command = next(self._ids)
            self._devtools.send(json.dumps({"id": self._last_command, "method": "Page.enable"}))
        except Exception:
            logging.debug("could not leave a challenged page", exc_info=True)
            return
        if self._caught_up.wait(_CATCH_UP_SECONDS) and self._times_sent == times_sent:
            self._req.post_sent = False

    def browser_closed(self):
        """The browser is gone, and with it a form a page still held."""
        if self.held_by is None:
            return
        # What the page did before it went may not have been read yet. A follower
        # that does not end has a browser that is still there.
        self._follower.join(_CATCH_UP_SECONDS)
        if self.is_held() and not self._follower.is_alive():
            self._req.post_sent = False
        self._devtools.close()

    def submit(self):
        """Submit the form and wait for the answer to replace it."""
        self._send("Page.enable")
        self._send("Network.enable")
        # A site's service worker would answer the form's address in its place.
        self._send("Network.setBypassServiceWorker", bypass=True)
        # Matched by path: Chrome rewrites the rest of the address, case, port and
        # an upgrade to https included.
        self._send("Fetch.enable", patterns=[{"urlPattern": "*" + FORM_PATH}])
        self._send("Page.navigate", url=form_url(self._req.url))

        give_up_at = time.monotonic() + _FORM_LOAD_SECONDS
        while give_up_at is None or time.monotonic() < give_up_at:
            try:
                # Short, because func_timeout cannot interrupt a wait.
                event = json.loads(self._devtools.recv(timeout=0.5))
            except TimeoutError:
                continue
            self._follow(event)
            name, params = event.get("method"), event.get("params")
            if name == "Fetch.requestPaused":
                if self._serve(params):
                    give_up_at = None
            elif name == "Page.frameNavigated" and self._frame is not None:
                frame = params["frame"]
                if "parentId" not in frame and not is_form_page(frame["url"]):
                    break
            elif name == "Network.loadingFailed" and params.get("type") == "Document" \
                    and self._frame is not None:
                # A 204 or a download, or the browser's error page about to show.
                give_up_at = time.monotonic() + _NO_PAGE_SECONDS
        if self._frame is None:
            raise Exception("The POST form could not be loaded")
        self._send("Fetch.disable")
        self._send("Network.setBypassServiceWorker", bypass=False)
        self._follower = threading.Thread(target=self._keep_following, daemon=True)
        self._follower.start()

    def _send(self, command, **params):
        self._devtools.send(json.dumps({"id": next(self._ids), "method": command, "params": params}))

    def _serve(self, paused) -> bool:
        """Answer a request for the form's address; False when it was refused."""
        if self._frame is not None:
            # Served already: this one is for the site.
            self._send("Fetch.continueRequest", requestId=paused["requestId"])
            return True
        if urlsplit(paused["request"]["url"]).scheme != urlsplit(self._req.url).scheme:
            # Chrome tries https first for an http page, and warns before an https
            # form is sent to an http address. Refused, it loads the address that
            # was asked for.
            self._send("Fetch.failRequest", requestId=paused["requestId"],
                       errorReason="ConnectionFailed")
            return False
        markup = build_post_html(self._req.url, self._req.postData)
        self._frame = paused["frameId"]
        self._req.post_sent = True
        self._send("Fetch.fulfillRequest", requestId=paused["requestId"], responseCode=200,
                   responseHeaders=[{"name": "Content-Type", "value": FORM_CONTENT_TYPE}],
                   body=base64.b64encode(markup.encode()).decode())
        return True

    def _follow(self, event):
        """Keep up with the page's own requests, the form on its way included."""
        name, params = event.get("method"), event.get("params")
        if name == "Network.requestWillBeSentExtraInfo":
            self._written.add(params["requestId"])
        elif name == "Network.loadingFailed":
            self._failed = params["requestId"]
        elif name == "Page.frameNavigated":
            # Not the headers, which arrive while the challenge is still shown.
            if params["frame"]["id"] == self._frame and not is_form_page(params["frame"]["url"]):
                self.is_unanswered = False
                self.shown += 1
                if self._form_request is not None and self._failed == self._form_request \
                        and self._failed not in self._written:
                    # Its error page is up and Chrome never had a connection to
                    # write it to. The error alone does not say that: Chrome sends
                    # a form again when a connection breaks, and reports the last
                    # try, "connection refused" for one the site did get.
                    self._req.post_sent = False
        elif name == "Network.requestWillBeSent" and params.get("type") == "Document" \
                and params.get("frameId") == self._frame \
                and not is_form_page(params["request"]["url"]):
            if self._method == "POST" and "redirectResponse" in params and not is_https_upgrade(
                    params["redirectResponse"]["url"], params["request"]["url"]):
                self._was_passed_on = True
            self._method = params["request"]["method"]
            self.is_unanswered = self._method == "POST"
            if self.is_unanswered:
                self._times_sent += 1
                self._form_request = self._form_request or params["requestId"]
                self._req.post_sent = True

    def _keep_following(self):
        try:
            for message in self._devtools:
                event = json.loads(message)
                self._follow(event)
                if self._last_command is not None and event.get("id") == self._last_command:
                    self._caught_up.set()
        except ConnectionClosed:
            logging.debug("the DevTools connection of a POST ended")
