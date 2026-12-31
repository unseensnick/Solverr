"""Stealth engine: Camoufox (via invisible_playwright) + playwright-captcha.

Mirrors Byparr's proven solving stack and adds FlareSolverr feature parity
(sessions, POST, cookie injection, screenshot, returnOnlyCookies, proxy) plus the
shared broad challenge detection so it is not a reduced subset of the Chrome
engine. All Playwright work runs on the shared background event loop
(async_runtime); persistent per-session contexts live there so cookies survive
across requests.
"""
import asyncio
import base64
import importlib
import logging
import math
import os
import threading
import time
from concurrent.futures import TimeoutError as FuturesTimeout
from datetime import timedelta
from urllib.parse import urldefrag, urlsplit
from typing import List, Optional, Tuple

from invisible_playwright._pw.async_api import Page as VendoredPage
from invisible_playwright.async_api import InvisiblePlaywright
from invisible_playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright_captcha import CaptchaType, ClickSolver, FrameworkType, TwoCaptchaSolver

import assembly
import budget
import config
import documents
import geo
import paid_captcha
import pipeline
import redact
import utils
from async_runtime import get_runtime
from detection import INTERSTITIAL_SELECTORS, TURNSTILE_SELECTORS
from dtos import V1RequestBase
from engines.base import Engine, SolveResult
from postform import (FORM_CONTENT_TYPE, build_post_html, data_form_url, form_url,
                      is_form_page, is_https_upgrade, require_an_answer)
from sessions import SessionStore

# Best-effort settle waits are bounded; the hard navigation cap comes from the
# request's maxTimeout via asyncio.wait_for in _do_solve.
_NETWORKIDLE_MS = 5000

# The form page is built here and loads in under a tenth of a second. In a
# session's reused tab, a repeated POST to a hostname that does not exist left it
# loading for good, so it does not get the whole maxTimeout.
_FORM_LOAD_MS = 10000

# How long a page may still take to appear once the browser has dropped the
# submitted request. One that is only being replaced appears at once.
_NO_PAGE_SECONDS = 2.0

# What disableMedia blocks. Playwright names resource types, Chrome matches URL
# patterns (_MEDIA_BLOCK_URLS there), and both spell out the same three kinds:
# one request option cannot mean different things on the two engines.
_BLOCKED_RESOURCE_TYPES = ("image", "stylesheet", "font")

# The Turnstile widget renders in an iframe served from this host, and its
# checkbox sits at the left edge, vertically centered, in the standard 300x65
# layout. Measured against the live widget: a click there flips it to "Success!".
# The same inset serves either rect: measured against the live widget, its
# container shares the iframe's x and width and is 7px taller.
_TURNSTILE_FRAME_HOST = "challenges.cloudflare.com"
_TURNSTILE_CHECKBOX_X = 30

# Ancestors of the Turnstile input to try when the widget's own iframe cannot be
# measured, nearest first, with the box guards that tell a checkbox row from a
# full-page wrapper. Ported from Byparr (ThePhaseless/Byparr#400), which measured
# these depths against live interstitials.
_WIDGET_ANCESTOR_DEPTHS = (1, 2, 3, 4)
_WIDGET_MIN_WIDTH = 40
_WIDGET_MIN_HEIGHT = 20
_WIDGET_MAX_HEIGHT = 120

# Reads against a challenge page are bounded well under the request budget:
# Playwright's own default is 30 seconds, which would spend the whole solve
# waiting for one element that a later pass would have found anyway.
_ELEMENT_READ_MS = 1000
_WIDGET_READ_SECONDS = 5

# Verifying takes a few seconds after a press, and pressing again over the top
# of it restarts the verification, so a landed press earns a cooldown while a
# press that found nothing to hit may retry on the next pass.
_CLICK_COOLDOWN_SECONDS = 4

# What the paid CAPTCHA escalation is allowed, kept back from the solve deadline
# when one is configured. It is a round trip to the provider and back, and a
# 2captcha Turnstile answer takes tens of seconds; without the reservation it
# began with only the response margin left and never finished.
_API_SOLVE_SECONDS = 30

# How long leaving a challenged page may take. It is a blank page being opened.
_LEAVE_SECONDS = 3.0

# How long a browser gets to shut down. Generous because cutting the teardown
# short is worse than waiting: the step that reaps the browser process runs last.
_CLOSE_TIMEOUT_SECONDS = 60
# How long an answer waits for its browser to close. Most take well under a
# second, but now and then Firefox ignores being told to, and the library gives
# it half a minute before ending it: measured with the page long since read.
_CLOSE_WAIT_SECONDS = 3

# How long a session's browser gets to say it is still there.
_ALIVE_SECONDS = 5
_POLL_SECONDS = 1.5

# Cloudflare drops the challenge markup while it issues the next round, so a
# single clear reading does not mean the challenge is over. Look again after
# this long before believing it.
_CHALLENGE_CONFIRM_SECONDS = 1.0

# How long a full-page challenge gets before the page is loaded again. Some are
# served with a checkbox no press can tick, and a fresh load usually clears
# (measured 2026-12-23: about 1 in 12 stuck, 4 of 5 of those cleared on reload).
# Ordinary solves took up to 12 seconds, launch included, and a later start would
# not fit the share a 60 second request gives each engine. Doubled after each
# reload, so a site that is merely slow is not cut off at the same point every time.
_STUCK_SECONDS = 12
# What has to be left of the budget for a reload to be worth starting.
_RELOAD_ROOM_SECONDS = 8

# How a goto fails when the page it was leaving navigates by itself: the first
# when the other document lands first, the second when this one is cancelled.
# Errors that mean no connection was made, so nothing was sent on one.
_NEVER_CONNECTED = ("NS_ERROR_CONNECTION_REFUSED", "NS_ERROR_UNKNOWN_HOST",
                    "NS_ERROR_PROXY_CONNECTION_REFUSED", "NS_ERROR_UNKNOWN_PROXY_HOST")
_INTERRUPTED = ("interrupted by another navigation", "NS_BINDING_ABORTED")
# How a goto fails when the answer is one the browser saves instead of showing.
_SAVED_AS_FILE = "Download is starting"

# Only Firefox's own network error page links this stylesheet.
_ERROR_PAGE_SELECTOR = 'link[href="chrome://global/skin/aboutNetError.css"]'

# playwright-captcha logs each failed click attempt at ERROR, which is expected
# and harmless for non-interactive interstitials (no checkbox to click). We handle
# the solve outcome ourselves, so quiet its internal noise to keep logs readable.
logging.getLogger("playwright_captcha").setLevel(logging.CRITICAL)

# invisible-playwright drives a vendored copy of Playwright, so its pages are not
# instances of the class playwright-captcha checks for, and both Cloudflare
# readers would report no sitekey. They accept a second page class, meant for
# patchright, which is not installed here.
for _kind in ("cloudflare_interstitial", "cloudflare_turnstile"):
    importlib.import_module(
        "playwright_captcha.captchas.%s.detect_data" % _kind).PatchrightPage = VendoredPage


# Keys Playwright's add_cookies accepts. Anything else (notably Selenium's
# 'expiry', which is what the Chrome engine returns) is rejected by its schema.
_PLAYWRIGHT_COOKIE_KEYS = ("name", "value", "url", "domain", "path", "expires",
                           "httpOnly", "secure", "sameSite")


def _is_pdf(response) -> bool:
    return documents.media_type(response.headers.get("content-type")) == "application/pdf"


def _to_client_cookies(cookies: list) -> list:
    """Playwright cookies to the shape FlareSolverr clients expect.

    Upstream returns Selenium's cookies, so a client sees 'expiry' as an int and
    no key at all for a session cookie. Playwright says 'expires' as a float and
    -1 for session cookies; translating here keeps a solve indistinguishable
    whichever engine handled it.
    """
    converted = []
    for cookie in cookies:
        cookie = dict(cookie)
        expires = cookie.pop("expires", None)
        if expires is not None and expires > 0:
            cookie["expiry"] = int(expires)
        converted.append(cookie)
    return converted


# The longest a browser keeps a cookie: 400 days.
_MAX_COOKIE_SECONDS = 400 * 24 * 3600


def _to_playwright_cookies(cookies: list, url: str) -> list:
    """Client-supplied cookies to Playwright's shape, accepting either dialect.

    Playwright refuses a cookie carrying neither a url nor a domain/path pair,
    and refuses the whole batch with it, so `{"name": "a", "value": "1"}` (the
    shape the README documents and the one FlareSolverr clients send) failed the
    entire request on this engine while working on the Chrome one.

    A cookie that does not say where it belongs is filled in from the request
    URL: its host as the domain and "/" as the path, which is what Selenium's
    add_cookie does with the same cookie. Not `url`, even though Playwright
    accepts one: `url` and `path` are mutually exclusive there, so a cookie that
    named a path and no domain still failed the whole request, and `url` alone
    scopes the cookie to that URL's directory rather than to the whole site.
    """
    host = urlsplit(url).hostname or ""
    converted = []
    for cookie in cookies:
        translated = {k: v for k, v in cookie.items() if k in _PLAYWRIGHT_COOKIE_KEYS}
        if cookie.get("expiry") is not None:
            translated["expires"] = float(cookie["expiry"])
        if not translated.get("url"):
            if not translated.get("domain"):
                translated["domain"] = host
            translated.setdefault("path", "/")
        if "expires" in translated:
            # Firefox refuses a later date, where Chrome shortens it.
            translated["expires"] = min(translated["expires"], time.time() + _MAX_COOKIE_SECONDS)
        converted.append(translated)
    return converted


async def _present(page, selector) -> bool:
    """Whether a selector matches, as the shared verdict rule expects it."""
    return await page.query_selector(selector) is not None


def _looks(page) -> dict:
    """How the shared page rules (pipeline.py) read `page`."""
    return {pipeline.Look.TITLE: lambda _arg: page.title(),
            pipeline.Look.SELECTOR: lambda selector: _present(page, selector)}


async def _value(value):
    """A plain value as something awaitable, so every assembly read looks alike."""
    return value


def _user_agent_from(main_response) -> str:
    """The user agent the site was actually sent, or "" if it can't be read.

    The context caches its user agent once at start via page.evaluate, which
    Firefox blocks under a strict CSP, and a failure there would otherwise leave
    every response from that context reporting no user agent at all. The
    navigation request's headers are what the server saw and need no eval.
    """
    if main_response is None:
        return ""
    try:
        return main_response.request.headers.get("user-agent", "") or ""
    except Exception:
        logging.debug("could not read the user agent off the navigation request", exc_info=True)
        return ""


async def _xml_source(response) -> Optional[str]:
    """The XML document a page shows, as the site sent it, or None for any other.

    Read off the page, a feed has lost its root element and its declaration.
    """
    if response is None:
        return None
    try:
        content_type = response.headers.get("content-type")
        if not documents.may_be_xml(content_type):
            return None
        text = documents.decode(await response.body(), content_type)
        return text if documents.is_xml(content_type, text) else None
    except Exception:
        logging.debug("could not read the document's source", exc_info=True)
        return None


async def _delete(downloads: list) -> None:
    """Delete what the browser saved, which a session would otherwise keep."""
    try:
        async with asyncio.timeout(_LEAVE_SECONDS):
            for download in downloads:
                await download.delete()
    except Exception:
        logging.debug("could not delete a saved file", exc_info=True)


class StealthContext:
    """A live Camoufox browser + context + page + click-solver.

    Owned by and only ever touched from the background event loop. Reused across
    requests when attached to a session; created and torn down per-request
    otherwise.
    """

    def __init__(self, proxy_config: Optional[dict]):
        self.proxy_config = proxy_config
        self.lock = asyncio.Lock()
        self._ip = None
        self.browser = None
        self.context = None
        self.page = None
        self.user_agent = ""
        # No request has used it yet, so it holds no open connection to a site.
        self.is_unused = True

    async def start(self):
        # Resolved here, not left to the library: handing it a concrete zone
        # returns before its own auto-resolution, which behind a proxy raises on
        # a failed egress lookup and takes the whole launch down with it. Off the
        # loop because a cold lookup blocks for seconds.
        timezone, language = await asyncio.to_thread(geo.browser_identity, self.proxy_config)
        self._ip = InvisiblePlaywright(
            headless=config.stealth_headless(),
            proxy=self.proxy_config,
            humanize=True,
            timezone=timezone,
            # Concrete rather than "auto" so this browser and Chrome get the
            # same country, and so the library resolves no language of its own.
            # It still looks up the exit IP on every launch, and a service that
            # does not answer is non-fatal there.
            locale=language,
            # Firefox renders application/json in a built-in viewer, so
            # page.content() would hand back the viewer's markup instead of the
            # payload. With it off, JSON renders as text in a <pre>, which is
            # what the Chrome engine already returns for the same URL.
            # HTTPS-First upgrades an http:// navigation, meets the challenge's
            # 403, and retries over http as a second navigation, which aborts
            # goto() with "interrupted by another navigation" before any solving
            # starts. Chrome loads the same http:// URL and solves it.
            extra_prefs={"devtools.jsonview.enabled": False,
                         "dom.security.https_first": False,
                         # The library turned site isolation on after 0.7.2.
                         # With it, a widget on a 3D-transformed page is never
                         # drawn, so no press can solve it.
                         "fission.autostart": False,
                         "fission.webContentIsolationStrategy": 0,
                         # WebRTC otherwise sends UDP straight to any server a
                         # page names, which shows that server the real address.
                         "media.peerconnection.ice.proxy_only": self.proxy_config is not None},
        )
        # The library re-measures the exit before the first context, and every
        # two minutes after, and refuses to go on if the address changed. A
        # proxy that rotates per connection changes it every time, and the zone
        # and language here follow the country, not the address.
        self._ip._ultimo_controllo_uscita = math.inf
        try:
            self.browser = await self._ip.__aenter__()
        except TimeoutError:
            raise
        except Exception as e:
            # Its messages quote the proxy and the lookup services in full.
            raise Exception(redact.library_error(e, self.proxy_config)) from None
        self.context = await self.browser.new_context()
        self.page = await self.context.new_page()
        # Capture the UA now, on the blank page: challenge pages set a strict CSP
        # that blocks eval(), which page.evaluate() relies on in Firefox/Camoufox.
        try:
            self.user_agent = await self.page.evaluate("() => navigator.userAgent")
        except Exception:
            logging.debug("could not capture stealth user agent", exc_info=True)

    async def close(self):
        if self._ip is not None:
            try:
                await self._ip.__aexit__(None, None, None)
            except Exception:
                logging.debug("stealth browser teardown failed", exc_info=True)


def _make_graphics_folder() -> None:
    """Create the folder Firefox's graphics library keeps its shared memory in.

    Each browser creates it when it is missing, and crashes when another one got
    there first: measured as two of the three started at once in a new container.
    The browser library drops XDG_RUNTIME_DIR, which would name another folder.
    """
    if not hasattr(os, "getuid"):
        return
    try:
        os.makedirs(f"/tmp/xdg-runtime-mesa-{os.getuid()}", mode=0o700, exist_ok=True)
    except OSError:
        logging.warning("Could not create the stealth browser's graphics folder", exc_info=True)


class StealthEngine(Engine):
    name = "stealth"
    # Clicks the checkbox by coordinate, so it needs no tab count to reach one.
    presses_checkbox_unaided = True

    def __init__(self):
        self._runtime = get_runtime()
        self._sessions = SessionStore(build=self._start_context,
                                      teardown=self._close_context,
                                      is_alive=self._is_context_alive)
        # How long the request on this thread may spend launching a browser.
        # A session's browser is launched from inside SessionStore.get, which
        # fixes the signature, so the share reaches _start_context this way.
        self._launch_budget = threading.local()
        _make_graphics_folder()

    # ---- session registry (controller-facing) -------------------------------
    #
    # Every rule below lives in sessions.SessionStore, shared with the Chrome
    # engine: idempotent creation, the in-use mark that keeps the reaper off a
    # live browser, TTL expiry, idle reaping and the cap. This engine supplies
    # only how to start, check and close what a session holds.

    def _start_context(self, proxy: Optional[dict]) -> "StealthContext":
        ctx = StealthContext(geo.proxy_to_config(proxy))
        time_left = getattr(self._launch_budget, "time_left", None)
        allowed = config.stealth_start_timeout()
        if time_left is not None:
            allowed = min(allowed, time_left())
        try:
            self._runtime.run(ctx.start(), timeout=allowed)
        except Exception:
            # start() may already have launched the browser before failing.
            self._close_context(ctx)
            raise
        return ctx

    def _is_context_alive(self, ctx: "StealthContext") -> bool:
        async def answers():
            # browser.is_connected() stays true for a killed browser (measured).
            await ctx.context.cookies()
            return not ctx.page.is_closed()

        try:
            return self._runtime.run(answers(), timeout=_ALIVE_SECONDS)
        except Exception:
            return False

    def _close_context(self, ctx: "StealthContext") -> None:
        """Close a browser, waiting for it only as long as that usually takes."""
        closing = threading.Thread(target=self._close_bounded, args=(ctx,), name="stealth-close",
                                   daemon=True)
        closing.start()
        closing.join(_CLOSE_WAIT_SECONDS)

    def _close_bounded(self, ctx: "StealthContext") -> None:
        """Close a context, and say so when the cap cuts the teardown short.

        The library closes the browser and then stops the driver, and only the
        second step reaps the browser process, so a teardown cancelled between
        them leaves one behind. Nothing here can finish that job, so the cap is
        generous and a request to look is louder than debug.
        """
        try:
            self._runtime.run(ctx.close(), timeout=_CLOSE_TIMEOUT_SECONDS)
        except FuturesTimeout:
            logging.warning("stealth browser did not shut down within %ss; a browser process "
                            "may be left behind", _CLOSE_TIMEOUT_SECONDS)
        except Exception:
            logging.debug("stealth ctx teardown failed", exc_info=True)

    def session_ids(self) -> List[str]:
        return self._sessions.session_ids()

    def exists(self, session_id: str) -> bool:
        return self._sessions.exists(session_id)

    def create_session(self, session_id: Optional[str] = None,
                       proxy: Optional[dict] = None) -> Tuple[str, bool]:
        session, fresh = self._sessions.create(session_id, proxy)
        return session.session_id, fresh

    @property
    def session_store(self) -> SessionStore:
        return self._sessions

    def reap_idle(self, ttl: timedelta) -> List[str]:
        return self._sessions.reap_idle(ttl)

    def enforce_cap(self, max_sessions: int) -> List[str]:
        return self._sessions.enforce_cap(max_sessions)

    # ---- solving ------------------------------------------------------------

    def solve(self, req: V1RequestBase, method: str, timeout: float) -> SolveResult:
        # The share starts here, not once the browser is up. Launching Camoufox
        # takes seconds, and they used to be spent outside the budget: a session
        # launch was bounded only by STEALTH_START_TIMEOUT, and a per-request one
        # could take a full share of its own before the solve clock started.
        started = time.monotonic()
        self._launch_budget.time_left = lambda: budget.remaining_share(started, timeout)
        own_ctx = False
        # The session this request holds, given back in the finally below.
        session = None
        ctx = None
        # Inside the try, exactly as the Chrome engine does it: a session whose
        # browser fails to launch used to escape unwrapped, so the client got a
        # bare message (an empty one on a launch timeout) instead of the
        # "Error solving the challenge." the other engine reports.
        try:
            if req.session:
                ttl = timedelta(minutes=req.session_ttl_minutes) if req.session_ttl_minutes else None
                # One request at a time on a session's browser, taken before the
                # context's own lock so the wait happens on the request thread
                # and counts against the share rather than queueing up on the
                # event loop.
                session, _ = self._sessions.borrow(
                    req.session, ttl, req.proxy, lambda: budget.remaining_share(started, timeout))
                # For the engine that may take over, as in the Chrome engine.
                req.proxy = session.proxy
                ctx = session.payload
            else:
                ctx = StealthContext(geo.proxy_to_config(req.proxy))
                # Owned before start(): a launch that fails or times out has
                # usually already spawned the browser, and only the finally
                # below closes it.
                own_ctx = True
            if own_ctx:
                self._runtime.run(ctx.start(),
                                  timeout=min(budget.remaining_share(started, timeout),
                                              config.stealth_start_timeout()))
            left = budget.remaining_share(started, timeout)
            return self._runtime.run(self._do_solve(req, ctx, method, left), timeout=left + 5)
        except FuturesTimeout:
            raise Exception(f'Error solving the challenge. Timeout after {timeout} seconds.')
        except Exception as e:
            raise Exception('Error solving the challenge. ' + str(e).replace('\n', '\\n'))
        finally:
            self._launch_budget.time_left = None
            if session is not None:
                self._sessions.give_back(session)
            if own_ctx and ctx is not None:
                self._close_context(ctx)

    async def _do_solve(self, req: V1RequestBase, ctx: StealthContext, method: str,
                        timeout: float) -> SolveResult:
        # The timeout covers the wait for the context as well as the solve. It
        # used to start only once the lock was taken, while the caller's hard cap
        # had been running since the request was submitted, so a queued request
        # was killed by the outer one with no verdict to hand back.
        return await asyncio.wait_for(self._locked_solve(req, ctx, method, timeout),
                                      timeout=timeout)

    async def _locked_solve(self, req: V1RequestBase, ctx: StealthContext, method: str,
                            timeout: float) -> SolveResult:
        loop = asyncio.get_running_loop()
        queued_at = loop.time()
        async with ctx.lock:
            left = max(1.0, timeout - (loop.time() - queued_at))
            return await self._navigate_and_solve(req, ctx, method, left)

    async def _navigate_and_solve(self, req: V1RequestBase, ctx: StealthContext,
                                  method: str, timeout: float) -> SolveResult:
        page = ctx.page
        started = asyncio.get_running_loop().time()
        is_first_use, ctx.is_unused = ctx.is_unused, False

        disable_media = utils.get_config_disable_media()
        if req.disableMedia is not None:
            disable_media = req.disableMedia

        # Last main-frame document response, whichever page we end up on. A
        # page.goto() return value is not enough: after a solved challenge the real
        # document arrives in a later navigation.
        main_response = None
        # The last one to arrive. A 204 or a download never becomes the page.
        arrived = None
        # How many pages have been shown.
        shown = 0
        # The browser saves some answers, a feed or an archive, instead of
        # showing them, and the page before stays up. The last one saved, as
        # (download, its response, how many pages had been shown by then).
        saved = None
        # That, once it is known to be the site's answer and not something a
        # page of the site's own started.
        file = None
        # Everything saved, to be deleted.
        downloads = []
        # The form's request, while the browser has not shown an answer to it.
        unanswered = None
        # The form's own request, and why the browser could not even connect.
        form_request = None
        no_connection = None
        # The shown page last seen standing in front of the site, form in hand.
        held_by = None
        times_sent = 0
        # The site itself answered the form with a redirect.
        was_passed_on = False
        crashed = set()
        instrumented = []

        async def instrument(target):
            block_handler = None
            if disable_media:
                async def block_handler(route):
                    # The same three kinds the Chrome engine blocks and the
                    # README promises. Byparr blocks media here instead of
                    # stylesheets, which made one option mean two things.
                    if route.request.resource_type in _BLOCKED_RESOURCE_TYPES:
                        await route.abort()
                    else:
                        await route.continue_()
                await target.route("**/*", block_handler)

            def remember_main_response(response):
                nonlocal arrived
                try:
                    # is_navigation_request() first: reading .frame raises for a
                    # request issued before its frame exists (a Turnstile iframe
                    # does this), and an exception here surfaces on an unrelated
                    # later call.
                    if response.request.is_navigation_request() and response.frame is target.main_frame \
                            and not is_form_page(response.url):
                        arrived = response
                except Exception:
                    logging.debug("could not classify a response", exc_info=True)

            def follow_form(request):
                """Note a form on its way: a cleared challenge sends it on by itself."""
                nonlocal unanswered, form_request, was_passed_on, times_sent
                try:
                    if not request.is_navigation_request() or request.frame is not target.main_frame:
                        return
                    source = request.redirected_from
                    if source is not None and source.method == "POST" \
                            and not is_https_upgrade(source.url, request.url):
                        was_passed_on = True
                    if request.method == "POST" and method == "POST":
                        unanswered = request
                        times_sent += 1
                        form_request = form_request or request
                        req.post_sent = True
                except Exception:
                    logging.debug("could not classify a request", exc_info=True)

            def note_failure(request):
                """Tell a form that never left from one that may have arrived.

                Only for a browser's first request: Firefox sends a form again
                when a connection it kept open breaks, and reports the last try,
                "connection refused" for one the site did get.
                """
                nonlocal no_connection
                if is_first_use and request is form_request and request.failure in _NEVER_CONNECTED:
                    no_connection = request.failure

            def note_crash(_page):
                crashed.add(target)

            def note_shown(frame):
                """The answer replaced the page. Its headers alone do not: the
                challenge is still what a look at the page finds."""
                nonlocal main_response, shown, unanswered
                # The event also comes when a script only rewrites the address,
                # so it has to match a response that was not shown yet.
                if frame is target.main_frame and arrived is not main_response \
                        and not (saved and arrived is saved[1]) \
                        and urldefrag(target.url).url == urldefrag(arrived.url).url:
                    main_response, unanswered = arrived, None
                    shown += 1

            def note_download(download):
                nonlocal saved
                downloads.append(download)
                if arrived is not None \
                        and urldefrag(download.url).url == urldefrag(arrived.url).url:
                    saved = (download, arrived, shown)

            handlers = {"response": remember_main_response, "request": follow_form,
                        "download": note_download,
                        "framenavigated": note_shown, "requestfailed": note_failure,
                        "crash": note_crash}
            for event, handler in handlers.items():
                target.on(event, handler)
            instrumented.append((target, block_handler, handlers))

        async def load_form(target, address):
            try:
                await target.goto(address, wait_until="domcontentloaded", timeout=_FORM_LOAD_MS)
            except Exception as e:
                # The answer may arrive before the form page has finished loading.
                if any(sign in str(e) for sign in (*_INTERRUPTED, _SAVED_AS_FILE)):
                    return
                if not address.startswith("data:"):
                    raise
                # The message quotes the form, field values included, and is logged.
                raise Exception(
                    f"The POST form could not be submitted: {type(e).__name__}") from None

        async def submit_form(target):
            """Submit the POST and wait for the site's answer to replace the form.

            An answer with no page in it, a 204 or a download, never does, and
            this library then waits on without an error. What it does report is
            the request being dropped, or the download.
            """
            def give_up(request=None):
                try:
                    ours = request is None or (request.is_navigation_request()
                                               and request.frame is target.main_frame)
                    if ours and is_form_page(target.url):
                        limit.reschedule(asyncio.get_running_loop().time() + _NO_PAGE_SECONDS)
                except Exception:
                    logging.debug("could not classify a dropped request", exc_info=True)

            def downloaded(_download):
                give_up()

            nonlocal is_first_use, saved, file
            served = False
            shown_before, saved, file = shown, None, None

            async def serve_form(route):
                nonlocal served
                if served:
                    await route.continue_()  # this one is for the site
                    return
                action, shown = urlsplit(req.url), urlsplit(route.request.url)
                if action.scheme != shown.scheme:
                    # An https page may not post to http without a warning.
                    action = action._replace(scheme=shown.scheme, netloc=shown.netloc)
                markup = build_post_html(action.geturl(), req.postData)
                served = req.post_sent = True
                await route.fulfill(content_type=FORM_CONTENT_TYPE, body=markup)

            # Matched by path: the browser rewrites the rest of the address, case,
            # port and an upgrade to https included.
            await target.route(is_form_page, serve_form)
            try:
                async with asyncio.timeout(None) as limit:
                    # Before the form loads, because it submits itself at once.
                    target.on("requestfailed", give_up)
                    target.on("download", downloaded)
                    form = form_url(req.url)
                    await load_form(target, form)
                    # Not served, it went to the site and may have left a
                    # connection open, which note_failure rules out.
                    is_first_use = is_first_use and served
                    if not served and urlsplit(target.url).scheme != urlsplit(form).scheme:
                        # A site known to be https-only: the browser redirects
                        # itself there, past the route.
                        await load_form(target, form.replace("http:", "https:", 1))
                    if not served:
                        # The site's own service worker answered for the address,
                        # which this browser offers no way around.
                        logging.debug("the POST form was not served; using a data: page")
                        req.post_sent = True
                        await load_form(target, data_form_url(req.url, req.postData))
                    # The form page is a loaded document too, so a load state alone is
                    # met before the submit has gone anywhere and a slow answer left
                    # the form itself to be returned as the page.
                    await target.wait_for_url(lambda url: not is_form_page(url),
                                              wait_until="commit", timeout=0)
            except TimeoutError:
                if saved and saved[2] == shown_before:
                    file = saved
                else:
                    require_an_answer(method, target.url)
            finally:
                if no_connection:
                    req.post_sent = False
                await target.unroute(is_form_page, serve_form)
                target.remove_listener("requestfailed", give_up)
                target.remove_listener("download", downloaded)
            if no_connection:
                raise Exception(f"Navigation failed: {no_connection}")

        async def has_arrived(target, address, **wait):
            """Go to `address`. False when that loaded nothing."""
            nonlocal saved, file
            shown_before, saved, file = shown, None, None
            try:
                return await target.goto(address, **wait) is not None
            except Exception as e:
                if _SAVED_AS_FILE not in str(e) or saved is None:
                    raise
            # A page that came first may have started it: that page is looked at.
            if saved[2] == shown_before:
                file = saved
            return True

        async def is_file():
            """Whether what stood behind the challenge was a file.

            Nothing on the page says so: a challenge that let the browser through
            to one stays up as if it had not cleared.
            """
            nonlocal file
            candidate = saved
            if file is None and candidate and candidate[2] == shown \
                    and await self._past_navigation(lambda: pipeline.run_async(
                        _looks(page), kernel=pipeline.stands_in_front)) \
                    and candidate[2] == shown:
                file = candidate
            return file is not None

        async def get(target, address, **wait):
            # timeout=0 defers to the outer asyncio.wait_for(maxTimeout) hard cap,
            # except that a site that never loads must not use up waitInSeconds.
            left = budget.solve_deadline(started, timeout, budget.wait_seconds(req)) \
                - asyncio.get_running_loop().time()
            wait["timeout"] = max(1000, left * 1000) if budget.wait_seconds(req) else 0
            if not await has_arrived(target, address, **wait) and "#" in address:
                # Already on this address, so the browser only scrolled. Not a
                # reload: that repeats the POST an earlier request left there.
                await target.goto("about:blank")
                await has_arrived(target, address, **wait)

        async def navigate(target, wait_until="domcontentloaded"):
            # wait_until="domcontentloaded" avoids hanging on the full "load" event,
            # which a Cloudflare-gated API endpoint can hold open past the timeout.
            if method == "POST":
                await submit_form(target)
                try:
                    await target.wait_for_load_state("domcontentloaded", timeout=_NETWORKIDLE_MS)
                except PlaywrightTimeoutError:
                    logging.debug("post-submit load wait timed out")
            else:
                try:
                    await get(target, req.url, wait_until=wait_until)
                except Exception as e:
                    # An earlier POST's data: form still loading in this session
                    # is quoted here, field values included.
                    if '"data:' not in str(e):
                        raise Exception(redact.browser_error(e)) from None
                    raise Exception(f"Navigation failed: {_INTERRUPTED[0]}") from None

        async def set_cookies(cookies):
            try:
                await ctx.context.add_cookies(_to_playwright_cookies(cookies, req.url))
            except Exception as e:
                # What follows the brace is every cookie, value included.
                raise Exception("The browser refused the cookies: " + str(e).split("{", 1)[0]) from None

        def was_redirected():
            """Whether the page shown was asked for without the form."""
            return main_response is not None and main_response.request.method != "POST"

        def is_held():
            """Whether a page in front of the site has the form and can still send it."""
            return held_by == shown and unanswered is None

        async def note_delivery(seen):
            """Record whether the form got past Cloudflare to the site."""
            nonlocal held_by
            if method == "POST":
                async def redirected(_arg):
                    return was_passed_on or was_redirected()

                looked_at = None
                # Again when the page changed meanwhile: the look was at the old one.
                while looked_at != shown:
                    looked_at = shown
                    delivered = await self._past_navigation(lambda: pipeline.run_async(
                        {**_looks(page), pipeline.Look.REDIRECTED: redirected},
                        kernel=pipeline.post_delivered, found=seen))
                held_by = None if delivered else looked_at

        def may_load_again():
            """Whether the page can be asked for again without a second order."""
            return method != "POST" or was_redirected() or is_held()

        async def has_browser():
            try:
                await ctx.context.cookies()
                return True
            except Exception:
                logging.debug("the browser is gone", exc_info=True)
                return False

        async def abandon(target):
            """Leave a page that still holds the form, so it cannot send it later.

            A challenge that clears passes the form on, and by then another
            engine or tab may have submitted it too. False when it may have.
            """
            sent_before = times_sent
            try:
                async with asyncio.timeout(_LEAVE_SECONDS):
                    # A page that crashed, or whose browser did, sends nothing more.
                    while not target.is_closed() and target not in crashed \
                            and await has_browser():
                        try:
                            await target.goto("about:blank")
                            break
                        except Exception:
                            # The page went somewhere itself; try again from there.
                            logging.debug("could not leave a challenged page", exc_info=True)
                            await asyncio.sleep(0.1)
            except TimeoutError:
                return False
            return times_sent == sent_before

        async def load_again(target, address, **wait):
            """Load `address`, the page being shown, once `may_load_again` allows it."""
            if method == "POST" and was_redirected():
                await get(target, address, **wait)
            else:
                await navigate(target, **wait)

        async def reload(deadline):
            """Load the challenged page again, giving up quietly at the deadline."""
            await note_delivery(pipeline.Verdict.CHALLENGE)
            if not may_load_again():
                return

            async def load():
                try:
                    # "commit", because a challenge page was measured holding
                    # domcontentloaded back for as long as it stayed unsolved.
                    if is_held():
                        # Left first: the challenge may clear at any moment and
                        # send its own copy of the form.
                        if not await abandon(page):
                            raise Exception("The challenge let the form through on its own")
                        await navigate(page, wait_until="commit")
                    else:
                        await load_again(page, page.url, wait_until="commit")
                except Exception as e:
                    # The old page cleared just as it was being replaced.
                    if not any(sign in str(e) for sign in _INTERRUPTED):
                        raise
                if file is not None:
                    return
                # A document with nothing in it yet reads as a cleared challenge.
                while not await self._is_interstitial(page):
                    try:
                        await page.wait_for_load_state("domcontentloaded", timeout=_ELEMENT_READ_MS)
                        return
                    except PlaywrightTimeoutError:
                        logging.debug("the reloaded page is not ready yet")

            try:
                await asyncio.wait_for(load(), deadline - asyncio.get_running_loop().time())
            except TimeoutError:
                logging.debug("the reload did not answer before the deadline")

        click = None

        async def open_click_page():
            """Move onto a throwaway page that carries the solver's patches.

            Preparing a solver injects init scripts (notably one that rewrites
            Element.prototype.attachShadow) which are what let it see into a
            Turnstile's closed shadow root. Cloudflare's non-interactive
            interstitial refuses to clear while they are present, and Playwright
            cannot remove an init script once added, so they stay on a page we
            throw away: the context's own page keeps solving interstitials.
            """
            nonlocal click, page
            if click is None:
                target = await ctx.context.new_page()
                address = page.url
                # Registered before the solver is prepared: preparing it can
                # raise or be cancelled, and the teardown below only closes what
                # is registered, so the page stayed open in a session's context.
                click = (target, None, None)
                solver_cm = ClickSolver(framework=FrameworkType.PLAYWRIGHT, page=target,
                                        max_attempts=config.stealth_max_attempts(),
                                        attempt_delay=1)
                click = (target, solver_cm, await solver_cm.__aenter__())
                await instrument(target)
                if method == "POST":
                    if not may_load_again() or not await abandon(page):
                        raise Exception("The challenge let the form through on its own")
                page = target
                await load_again(target, address, wait_until="domcontentloaded")
            return click[2]

        try:
            await instrument(page)
            logging.debug("Navigating to... %s", redact.url(req.url))

            # The navigate-then-cookies-then-navigate order is shared with the
            # Chrome engine (pipeline.py); only the two steps below are this
            # engine's.
            await pipeline.run_async(
                {pipeline.Step.NAVIGATE: lambda _arg: navigate(page),
                 pipeline.Step.SET_COOKIES: set_cookies},
                kernel=pipeline.approach, req=req, method=method)

            if utils.get_config_log_html():
                logging.debug(f"Response HTML:\n{await page.content()}")

            kind, is_turnstile = "none", False
            if file is None:
                kind, is_turnstile = await self._detect_settled(
                    page, kernel=pipeline.settled_verdict)

            await note_delivery({"denied": pipeline.Verdict.DENIED,
                                 "challenge": pipeline.Verdict.CHALLENGE,
                                 "none": pipeline.Verdict.NONE}[kind])
            if kind == "denied":
                raise pipeline.Blocked()

            if kind == "challenge":
                captcha_type = (CaptchaType.CLOUDFLARE_TURNSTILE if is_turnstile
                                else CaptchaType.CLOUDFLARE_INTERSTITIAL)
                logging.info("Challenge detected. Solving with stealth engine (%s)...",
                             captcha_type.name)
                # Budget what is left of maxTimeout, not the whole of it: navigation
                # and detection already spent some. Overrunning it would let the
                # outer wait_for fire first and turn a clean "still challenged"
                # verdict (which the controller can retry on the other engine) into
                # a timeout error.
                deadline = budget.solve_deadline(started, timeout, budget.wait_seconds(req))
                if config.api_solver_enabled():
                    # Leave the escalation room to work, but only when there is
                    # room for both. It is a network round trip to the provider
                    # and back, so starting it after the solve deadline left it
                    # whatever the response margin was and it never finished.
                    # Taking the reserve out of a share that cannot fit both is
                    # worse than not escalating: it cancels the free solve for a
                    # paid one that cannot finish either.
                    room = deadline - asyncio.get_running_loop().time()
                    if room > 2 * _API_SOLVE_SECONDS:
                        deadline -= _API_SOLVE_SECONDS
                # Both kinds are handled on the context's own page: an interstitial
                # clears itself, and a widget is clicked by coordinate, so neither
                # needs the solver's init scripts. Only the paid escalation below
                # does, and it moves to the throwaway page for them.
                try:
                    solved = await self._wait_until_cleared(
                        page, deadline, reload, is_file)
                except pipeline.Blocked:
                    # It stands where the challenge did, in front of the site.
                    await note_delivery(pipeline.Verdict.DENIED)
                    raise
                await note_delivery(pipeline.Verdict.NONE if solved
                                    else pipeline.Verdict.CHALLENGE)

                # Escalate to the paid CAPTCHA API only if configured and still
                # stuck. The budget for it was kept back above.
                if not solved and config.api_solver_enabled() and may_load_again():
                    logging.info("Escalating to paid CAPTCHA API solver (%s)...",
                                 config.captcha_provider())
                    await open_click_page()
                    if file is None:
                        await self._api_solve(page, captcha_type, ctx.proxy_config)
                    solved = await is_file() \
                        or (await self._detect_settled(page))[0] != "challenge"
                    await note_delivery(pipeline.Verdict.NONE if solved
                                    else pipeline.Verdict.CHALLENGE)

                # A widget nobody could solve on a page of the site's own is no
                # reason to withhold the page: Chrome returns it too.
                if not solved and (await pipeline.run_async(
                        _looks(page), kernel=pipeline.verdict,
                        turnstile_is_a_challenge=False))[0] is pipeline.Verdict.CHALLENGE:
                    raise Exception("Challenge still present after solving attempts")
                # Let the post-challenge navigation to the real page settle before
                # we read the content. Both states, because the destination is a
                # separate document that the interstitial only submits for once its
                # markup is gone: waiting for domcontentloaded alone returns at once
                # whenever the challenge page itself is still the current document.
                # Bounded by the same deadline the solve was, not a fixed
                # 5s per state: two of those on top of a solve that ran to its
                # deadline overran the share and turned a late clear into a
                # timeout error instead of the page it had just reached.
                loop = asyncio.get_running_loop()
                for state in ("domcontentloaded", "networkidle") if file is None else ():
                    left_ms = int((deadline - loop.time()) * 1000)
                    if left_ms <= 0:
                        logging.debug("no budget left to let the %s state settle", state)
                        break
                    try:
                        await page.wait_for_load_state(state, timeout=min(_NETWORKIDLE_MS, left_ms))
                    except Exception:
                        logging.debug("post-solve %s wait timed out", state)
                message = "Challenge solved!" if solved else "The Turnstile widget was not solved"
                logging.info(message)
            else:
                if method == "POST" and file is None:
                    # navigate() stops waiting early because a challenge page can
                    # hold this state back; the site's own page is waited for.
                    await page.wait_for_load_state("domcontentloaded", timeout=0)
                logging.info("Challenge not detected!")
                message = "Challenge not detected!"

            content = None
            if file is not None:
                download, main_response, _ = file
                # What the site was asked for has been answered, by this.
                unanswered = held_by = None
                if not req.returnOnlyCookies:
                    left = budget.solve_deadline(started, timeout, budget.wait_seconds(req)) \
                        - asyncio.get_running_loop().time()
                    content = await self._read_file(download, main_response, left)
                # The challenge is still up, and would go on working in a session.
                await abandon(page)

            def address():
                return page.url if file is None else main_response.url

            async def check():
                if file is not None:
                    return
                await self._raise_on_error_page(page)
                require_an_answer(method, page.url)
                await self._past_navigation(
                    lambda: pipeline.run_async(_looks(page), kernel=pipeline.still_allowed))

            async def document():
                # A page that moved on during `waitInSeconds` may be half here.
                # chromedriver holds its reads back until a page is parsed.
                left = budget.solve_deadline(started, timeout) - asyncio.get_running_loop().time()
                try:
                    # Never 0, which would mean no limit.
                    await page.wait_for_load_state(
                        "domcontentloaded", timeout=max(1, min(_NETWORKIDLE_MS, int(left * 1000))))
                except Exception:
                    logging.debug("the page was read before it was parsed", exc_info=True)
                return shown

            async def user_agent():
                if not ctx.user_agent:
                    # Backfill the context so a session that started without one
                    # recovers for its later requests too, not just this response.
                    ctx.user_agent = _user_agent_from(main_response)
                return ctx.user_agent

            async def token():
                # Parity with the Chrome engine: return the Turnstile token when
                # a standalone widget is present.
                return await self._turnstile_token(page) if is_turnstile and file is None else None

            async def body():
                if file is not None:
                    return content or ("", None)
                # Firefox opens a PDF in its viewer, so page.content() would hand
                # back the viewer rather than the file. This is the one read where
                # the two engines genuinely differ in what they can produce.
                pdf = None if req.returnOnlyCookies else await self._pdf_body(page, main_response)
                if pdf is not None:
                    return pdf, "application/pdf"
                return await _xml_source(main_response) or await page.content(), None

            async def cookies():
                # Scoped to the page, not the whole context. A context outlives
                # the request when it is a session, so an unscoped read hands
                # back every host the session has ever visited, and clients add
                # returned cookies by name with no domain check. The Chrome
                # engine reports the active document's cookies only, which is
                # what this matches.
                return _to_client_cookies(await ctx.context.cookies(address()))

            async def headers():
                # Already tracked for PDF detection, so this costs nothing extra
                # here. Gated on the same setting as the Chrome engine so a
                # client cannot tell the two apart by what it gets back.
                if not config.response_headers() or main_response is None:
                    return {}
                try:
                    # Playwright's headers are already lower-cased and joined on
                    # ", " for repeats, which is the shape Chrome's CDP map has,
                    # so both engines hand back the same keys for one page.
                    return dict(main_response.headers)
                except Exception:
                    logging.debug("could not read the response headers", exc_info=True)
                    return {}

            # Order and field rules live in assembly.py, shared with the Chrome
            # engine. Only the reads below are this engine's.
            return await assembly.run_async(req, message, {
                assembly.Read.URL: lambda: _value(address()),
                assembly.Read.USER_AGENT: user_agent,
                assembly.Read.TOKEN: token,
                assembly.Read.HEADERS: headers,
                assembly.Read.DOCUMENT: document,
                assembly.Read.WAIT: lambda: asyncio.sleep(req.waitInSeconds),
                assembly.Read.CHECK: check,
                assembly.Read.BODY: body,
                assembly.Read.SCREENSHOT: page.screenshot,
                assembly.Read.COOKIES: cookies,
            })
        finally:
            try:
                # Until here no other engine may send the form, so that one cut
                # off before it is done cannot let two of them do it.
                if method == "POST" and is_held() and await abandon(page):
                    req.post_sent = False
            finally:
                for target, block_handler, handlers in instrumented:
                    for event, handler in handlers.items():
                        target.remove_listener(event, handler)
                    if block_handler is not None:
                        try:
                            await target.unroute("**/*", block_handler)
                        except Exception:
                            logging.debug("unroute failed", exc_info=True)
                await _delete(downloads)
                if click is not None:
                    try:
                        if click[1] is not None:
                            await click[1].__aexit__(None, None, None)
                    except Exception:
                        logging.debug("click solver teardown failed", exc_info=True)
                    try:
                        await click[0].close()
                    except Exception:
                        logging.debug("click page teardown failed", exc_info=True)

    async def _pdf_body(self, page, main_response) -> Optional[str]:
        """Base64 of the raw PDF when the page is a PDF document, else None.

        Firefox opens PDFs in its built-in viewer, so page.content() would hand
        back the viewer's HTML instead of the file. The browser already
        downloaded the bytes, so take them from the response it received.
        """
        if main_response is None:
            return None
        if not _is_pdf(main_response):
            return None
        try:
            data = await main_response.body()
        except Exception:
            if main_response.request.method != "GET":
                # Asking again would be another request, with another answer.
                raise Exception("The PDF the site answered with is no longer available") from None
            logging.debug("PDF body no longer buffered, refetching", exc_info=True)
            data = await self._refetch_pdf(page, main_response)
        if data is None:
            return None
        if len(data) > documents.MAX_FILE_BYTES:
            logging.warning("PDF is %d bytes, past the %d byte cap; returning the viewer page instead",
                            len(data), documents.MAX_FILE_BYTES)
            return None
        return base64.b64encode(data).decode("ascii")

    async def _read_file(self, download, response, seconds) -> Tuple[str, Optional[str]]:
        """What the browser saved, as (response, contentType).

        Read from the browser's own copy: the response lets go of a body over
        10 MB (measured), and this library cannot ask for one again.
        """
        def refuse_over_limit(size):
            if size > documents.MAX_FILE_BYTES:
                raise Exception(f"The site answered with a file of {size} bytes, "
                                f"over the limit of {documents.MAX_FILE_BYTES}")

        promised = response.headers.get("content-length", "")
        promised = int(promised) if promised.isdigit() else None
        refuse_over_limit(promised or 0)
        try:
            path = await asyncio.wait_for(download.path(), max(1.0, seconds))
        except TimeoutError:
            raise Exception("The file the site answered with did not finish downloading") from None

        def read():
            size = os.path.getsize(path)
            refuse_over_limit(size)
            if promised not in (None, size) and "content-encoding" not in response.headers:
                # Firefox reports a transfer that broke off as finished.
                raise Exception(f"The file the site answered with broke off after {size} "
                                f"of {promised} bytes")
            with open(path, "rb") as saved_copy:
                return documents.from_file(saved_copy.read(), response.headers.get("content-type"))

        return await asyncio.to_thread(read)

    async def _refetch_pdf(self, page, main_response) -> Optional[bytes]:
        """Re-download the PDF through the page's request context, or None.

        This request is not the browser's, so Cloudflare can answer it with a
        challenge page instead of the file. Only take the bytes when the second
        response agrees it is a PDF, otherwise the caller would label an error
        page 'application/pdf'.
        """
        try:
            fetched = await page.request.fetch(main_response.url)
            if fetched.ok and _is_pdf(fetched):
                return await fetched.body()
            logging.warning("PDF refetch answered %s (%s); returning the viewer page instead",
                            fetched.status, fetched.headers.get("content-type", "unknown"))
        except Exception as e:
            # Message only, never exc_info: Playwright's call log repeats the
            # request headers, which carry the solved cf_clearance cookie.
            logging.warning("Could not refetch the PDF (%s); returning the viewer page instead",
                            str(e).split("\nCall log:")[0].strip())
        return None

    async def _wait_until_cleared(self, page, deadline, reload=None, is_file=None) -> bool:
        """Wait for the Cloudflare challenge to clear, up to ``deadline``.

        Non-interactive interstitials solve themselves after a few seconds of JS,
        so for those this just polls for the challenge to disappear. An interactive
        Turnstile needs a click, so its checkbox is clicked and re-clicked while it
        stays unsolved. A full-page challenge that does neither is loaded again
        through ``reload``, which takes the deadline. One whose site answers with
        a file stays up, which is what ``is_file`` tells. The paid escalation does not
        come through here: it runs playwright-captcha on its own throwaway page.
        """
        loop = asyncio.get_running_loop()
        last_click = 0.0
        patience = _STUCK_SECONDS
        reload_at = loop.time() + patience
        while True:
            if is_file is not None and await is_file():
                return True
            # Both readings, every pass. A checkbox Cloudflare injects after the
            # first look used to go unclicked for the whole wait, because whether
            # there was one to click was decided once, before this loop began.
            kind, has_widget = await self._detect_settled(page)
            token = None
            if kind == "denied":
                raise pipeline.Blocked()
            if kind == "challenge":
                if logging.getLogger().isEnabledFor(logging.DEBUG):
                    logging.debug("challenge still present (title=%r, url=%s)",
                                  await page.title(), redact.url(page.url))
                if has_widget:
                    token = await self._turnstile_token(page)
                    # A standalone Turnstile widget stays in the DOM after solving,
                    # so _detect keeps seeing it and only the filled token says it
                    # cleared. An interstitial carries the same input but still has
                    # to submit it and navigate, so there the token means the
                    # challenge is progressing and the markup going is what ends it.
                    if token and not await self._is_interstitial(page):
                        return True
                    # Never press over a box that already carries a token: that
                    # restarts Cloudflare's verification instead of completing it.
                    if not token and loop.time() - last_click >= _CLICK_COOLDOWN_SECONDS:
                        if await self._click_turnstile(page):
                            last_click = loop.time()
                if (reload is not None and not token and loop.time() >= reload_at
                        and deadline - loop.time() >= _RELOAD_ROOM_SECONDS
                        and await self._is_interstitial(page)):
                    logging.info("The challenge is not clearing. Loading the page again...")
                    await reload(deadline)
                    last_click = 0.0
                    patience *= 2
                    reload_at = loop.time() + patience
            elif await self._challenge_stays_gone(page):
                return True

            if loop.time() >= deadline:
                return False
            await asyncio.sleep(_POLL_SECONDS)

    async def _challenge_stays_gone(self, page) -> bool:
        """Whether a clear reading holds up when the page is looked at again.

        Cloudflare drops the challenge markup while it issues the next round, so
        a single clear reading is not the end of the challenge: one request here
        logged four distinct __cf_chl_tk tokens. Believing the first one hands
        back an intermediate challenge page as if it were the destination.
        """
        await asyncio.sleep(_CHALLENGE_CONFIRM_SECONDS)
        return (await self._detect_settled(page))[0] != "challenge"

    async def _raise_on_error_page(self, page) -> None:
        """Fail when Firefox is showing its own error page instead of the site's.

        Some failed loads raise nothing: measured, a response whose encoding is
        corrupt, and a POST to a port Firefox refuses to open. This library
        version also ends the wait for any failed POST quietly on that page.
        """
        try:
            failed = await page.query_selector(_ERROR_PAGE_SELECTOR)
        except Exception:
            logging.debug("could not check for an error page", exc_info=True)
            return
        if failed:
            raise Exception("Navigation failed: Firefox error page")

    async def _is_interstitial(self, page) -> bool:
        """Whether a full-page challenge's own markup is on the page.

        Distinguishes it from a site's standalone Turnstile widget, which shares
        the token input but nothing else. Uses the narrow INTERSTITIAL_SELECTORS
        rather than the full challenge list, which carries markers an embedded
        widget shares and shapes an ordinary page can match by accident.

        Read past a navigation, because this is asked exactly when the token has
        just filled, which is the moment an interstitial submits it and leaves.
        """
        async def read():
            for sel in INTERSTITIAL_SELECTORS:
                if await page.query_selector(sel):
                    return True
            return False

        return await self._past_navigation(read)

    async def _click_turnstile(self, page) -> bool:
        """Click the Turnstile checkbox, without touching main-world JS.

        A coordinate click is dispatched by the browser rather than by page JS, so
        neither the widget's closed shadow root nor the iframe's CSP is in the way.
        Measuring it with page.evaluate would be, and worse: Byparr measured that
        running page scripts against a live challenge makes Cloudflare reissue it.
        """
        box = await self._widget_box(page)
        if box is None:
            return False
        try:
            await page.mouse.click(box["x"] + _TURNSTILE_CHECKBOX_X,
                                   box["y"] + box["height"] / 2)
        except Exception as e:
            # A page that clears while it is being pressed never answers the press.
            # Whether it cleared is for the next look to say.
            logging.debug("the checkbox press was not answered: %s", e)
        return True

    async def _widget_box(self, page):
        """The Turnstile widget's rect, from its iframe or from its container.

        The iframe is the exact rect and is what a site's standalone widget
        exposes, so it is tried first. Cloudflare's own interstitial builds the
        widget itself and its challenge frame reports an empty URL to the parent,
        which is what makes the frame tree unusable there (measured by Byparr,
        ThePhaseless/Byparr#400, and the same reason playwright-captcha's
        page.frames fallback cannot find it either). The container around the
        token input is in the page's light DOM either way.
        """
        try:
            box = await asyncio.wait_for(self._frame_box(page), _WIDGET_READ_SECONDS)
        except Exception:
            logging.debug("turnstile frame read did not answer", exc_info=True)
            box = None
        return box if box is not None else await self._container_box(page)

    async def _frame_box(self, page):
        """The widget iframe's rect, or None when no frame owns up to being one."""
        for frame in page.frames:
            if _TURNSTILE_FRAME_HOST not in (frame.url or ""):
                continue
            try:
                box = await (await frame.frame_element()).bounding_box()
            except Exception:
                logging.debug("turnstile frame read raced a navigation", exc_info=True)
                continue
            # A widget that has not laid out yet reports no box; a later pass gets it.
            if box:
                return box
        return None

    async def _container_box(self, page):
        """The rect of the nearest ancestor of the token input that is a widget.

        Walks out from the input because the input itself is hidden and has no
        rect. The size guards are what keep a full-page wrapper from passing for
        a checkbox row: without them a click lands on blank space while every
        read still reports success.
        """
        for depth in _WIDGET_ANCESTOR_DEPTHS:
            container = page.locator(f"{TURNSTILE_SELECTORS[0]} >> xpath=ancestor::div[{depth}]")
            try:
                if await container.count() == 0:
                    continue
                box = await container.first.bounding_box(timeout=_ELEMENT_READ_MS)
            except Exception:
                logging.debug("turnstile container read raced a navigation", exc_info=True)
                continue
            if (box and box["width"] > _WIDGET_MIN_WIDTH
                    and _WIDGET_MIN_HEIGHT < box["height"] < _WIDGET_MAX_HEIGHT):
                return box
        return None

    async def _turnstile_token(self, page) -> Optional[str]:
        """Value of a Turnstile input (the solved token), or None.

        Reads the value property, not the `value` attribute. Cloudflare's own
        widget happens to write both, measured against the live widget, so the
        attribute read this replaces was not wrong there. It is wrong for a token
        that playwright-captcha injects for the paid escalation, which assigns
        `input.value` only (`appliers/applyCloudflareTurnstile.js`), and assigning
        a value never updates the attribute. The property is the element's current
        value either way, which is also what Selenium hands the Chrome engine.

        A read that races a navigation reports None, which only ever means "not
        solved yet" to the caller, so the wait loop simply looks again.
        """
        try:
            token = page.locator(TURNSTILE_SELECTORS[0])
            if await token.count() == 0:
                return None
            return await token.first.input_value(timeout=_ELEMENT_READ_MS) or None
        except Exception:
            logging.debug("turnstile token read raced a navigation", exc_info=True)
            return None

    async def _api_solve(self, page, captcha_type, proxy_config) -> None:
        """Solve via a paid 2captcha-compatible service (2captcha / CapSolver / ...).

        Only reached when CAPTCHA_SOLVER + CAPTCHA_API_KEY are set and free
        click-solving didn't clear the page. The service extracts the sitekey,
        solves remotely, and playwright-captcha injects the token. Always runs on
        the throwaway click page, since preparing this solver also injects init
        scripts that must not outlive the request.
        """
        client = paid_captcha.client(config.captcha_api_key(), config.captcha_api_server(), proxy_config)
        async with TwoCaptchaSolver(
            framework=FrameworkType.PLAYWRIGHT,
            page=page,
            async_two_captcha_client=client,
            max_attempts=config.captcha_api_max_attempts(),
            attempt_delay=5,
        ) as solver:
            await solver.solve_captcha(captcha_container=page, captcha_type=captcha_type)

    async def _detect_settled(self, page, kernel=pipeline.verdict) -> Tuple[str, bool]:
        """``_detect``, retried once when the page moves under it."""
        return await self._past_navigation(lambda: self._detect(page, kernel))

    async def _past_navigation(self, read):
        """Run a page read, looking again once if the page moved under it.

        A challenge navigates to the real page the moment it clears, and any
        title or selector read in flight then dies with "Execution context was
        destroyed". That is the challenge succeeding, not the request failing, so
        look again once the new document is in place before giving up.
        """
        for attempt in (0, 1):
            try:
                return await read()
            except Exception as e:
                if attempt:
                    raise
                logging.debug("a page read raced a navigation, retrying: %s", e)
                await asyncio.sleep(0.5)

    async def _detect(self, page, kernel=pipeline.verdict) -> Tuple[str, bool]:
        """Return (kind, is_turnstile) where kind is 'denied' | 'challenge' | 'none'.

        The verdict rule is shared with the Chrome engine (pipeline.py); only the
        looks and the settle below are this engine's. turnstile_is_a_challenge is
        True here because a bare widget is reachable: the checkbox is clicked by
        coordinate and needs no tab count from the caller.
        """
        async def settle(_arg):
            try:
                await page.wait_for_load_state("networkidle", timeout=_NETWORKIDLE_MS)
            except Exception:
                logging.debug("networkidle wait timed out")

        found, is_turnstile, _reason = await pipeline.run_async({
            **_looks(page), pipeline.Step.SETTLE: settle,
        }, kernel=kernel, turnstile_is_a_challenge=self.presses_checkbox_unaided)
        if found is pipeline.Verdict.DENIED:
            return "denied", False
        return ("challenge" if found is pipeline.Verdict.CHALLENGE else "none"), is_turnstile
