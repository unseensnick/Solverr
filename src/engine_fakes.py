"""Browser-free fakes for driving either engine through the same assertions.

Not a test module (unittest discovers `test_*.py`), so it is imported rather
than collected. It exists because a rule that must hold for both engines is
pinned once, and the only way to pin one over both is to drive both.

Each harness takes the same `World`, a neutral description of what the browser
would find, and renders it in its own browser's dialect: Selenium cookies for
Chrome, Playwright cookies for stealth. That difference is deliberate, because
agreeing on the returned dialect is one of the rules being pinned.
"""
import asyncio
import base64
import fnmatch
import json
import tempfile
import threading
from dataclasses import dataclass, field
from unittest.mock import patch
from urllib.parse import unquote, urlparse

from selenium.common import NoSuchElementException, StaleElementReferenceException
from selenium.webdriver.common.by import By
from websockets.exceptions import ConnectionClosedOK

from detection import TURNSTILE_SELECTORS
from dtos import V1RequestBase
from engines.chrome_engine import _PAGE_STATE_SCRIPT, _SETTLE_POLL_SECONDS, ChromeEngine, _FormPost
from engines.stealth_engine import StealthEngine
from postform import form_url, is_form_page

# A cookie as the site would set it, before either browser's dialect is applied.
Cookie = tuple  # (name, value, expiry_epoch_or_None)

# One sample per resource kind. Chrome blocks by URL pattern and Playwright by
# resource type, so a kind is "blocked" when the engine would stop this fetch.
SAMPLE_RESOURCES = {"image": "https://example-site.tld/a.png",
                    "stylesheet": "https://example-site.tld/a.css",
                    "font": "https://example-site.tld/a.woff2",
                    "media": "https://example-site.tld/a.mp4",
                    "script": "https://example-site.tld/a.js",
                    "document": "https://example-site.tld/"}

# The host `foreign_cookies` belong to.
FOREIGN_HOST = "other-site.tld"

LOADED = [("early", "1", 1893456000)]
AFTER_WAIT = LOADED + [("late", "1", None)]


@dataclass
class World:
    """What the browser would find, described once for both engines.

    `selectors` are the CSS selectors present on the page, and `challenged_for`
    is how many title reads they survive: 1 means the page looks challenged on
    the first look and clean on the next, which is a challenge that clears. 0
    means they are never there, whatever `selectors` says.
    """
    title: str = "Example"
    html: str = "<html><body>ok</body></html>"
    url: str = "https://example-site.tld/"
    # Where the browser ended up, when a challenge sent it somewhere else. The
    # request still asks for `url`, so a result that reports the requested URL
    # rather than the answering one is visible.
    final_url: str = ""
    user_agent: str = "UA/1.0"
    screenshot: bytes = b"\x89PNG-bytes"
    cookies_at_load: list = field(default_factory=lambda: list(LOADED))
    cookies_after_wait: list = field(default_factory=lambda: list(AFTER_WAIT))
    # Cookies belonging to some other host. A live browser holds these once a
    # session has visited more than one site, and no browser hands them to a
    # page they do not belong to, so neither engine may return them.
    foreign_cookies: list = field(default_factory=list)
    response_headers: dict = field(default_factory=lambda: {"content-type": "text/html"})
    selectors: frozenset = frozenset()
    # The value in the page's Turnstile input, if it has one. A widget the site
    # solved by itself carries one without anybody pressing anything.
    turnstile_token: str = ""
    # How many reads of that input come back empty first: a widget that passes
    # by itself fills its token a moment after the page loads.
    token_empty_reads: int = 0
    challenged_for: int = 0
    # Title reads so far, shared by both fakes so "challenged_for" means the
    # same number of looks on either engine.
    looks: list = field(default_factory=list)
    # One entry per navigation, so the cookie-reload rule is observable.
    navigations: list = field(default_factory=list)
    # Looks for the root element that find none: the moment between two pages
    # (Chrome only).
    rootless_looks: int = 0
    # The time limit of each page load, in seconds.
    load_limits: list = field(default_factory=list)
    # (state, timeout_ms) per post-solve settle wait, so a wait that ignores
    # what is left of the share is observable.
    settle_waits: list = field(default_factory=list)
    # Resource kinds the engine stopped the browser fetching, so disableMedia
    # meaning two different things is observable.
    blocked_kinds: set = field(default_factory=set)
    # Whether the engine took its routing back off at the end of the request.
    unrouted: bool = False
    # Extra pages the engine opened (the throwaway solver page), and whether it
    # closed them again: one left open leaks into a session's context.
    extra_pages: list = field(default_factory=list)
    # What the site saw, in order: "cookies" set, or a "form" submitted.
    order: list = field(default_factory=list)
    # What the engine actually handed its browser, so a refused cookie shows up.
    cookies_set: list = field(default_factory=list)
    # (url, html) a site's own script guard moves to once the page has had time
    # to run its scripts, which is what an engine's settle gives it.
    moves_to: tuple = None
    # What the page is once `waitInSeconds` is over: "blocked", "error", or
    # "half" of the next page, until it is waited for (stealth only:
    # chromedriver does that waiting itself).
    turns_into: str = ""
    # The site answers with no page: a 204 or a download.
    no_page: bool = False
    # (content type, bytes) of a document that is not a page. Playwright's browser
    # saves it as a file unless `is_shown`; Chrome shows it in a page of its own.
    document: tuple = None
    is_shown: bool = False
    # How long the site said a saved one is, when that is not how much it sent.
    document_length: int = 0
    # A page of the site's own starts it, so it is not the answer (stealth only).
    is_started_by_page: bool = False
    # Which saved files were deleted (stealth only).
    deleted: list = field(default_factory=list)
    # Headers of a later navigation that never becomes the page (stealth only).
    unshown_headers: dict = None
    # A script on the page then changes the address without loading anything
    # (stealth only: Chrome reports that as an event of its own).
    rewrites_address: bool = False
    # The browser was sent to a blank page (stealth only).
    left_page: bool = False
    # The challenged "page" crashed, or its "browser", so it can go nowhere
    # (stealth only).
    crashed: str = ""
    # The browser already shows this address, so a `#` in it loads nothing.
    already_there: bool = False
    # The host cannot be reached. Playwright's goto raises for that; Chrome at
    # times shows its own error page instead and lets driver.get return.
    unreachable: bool = False
    # The browser had already sent the form when its last try was refused.
    was_written: bool = False
    # The navigation settles without an error, on the browser's own error page.
    error_page: bool = False
    # Each POST form the browser was served, as (address, markup).
    forms: list = field(default_factory=list)
    # The site answered the POST with a redirect, followed with a GET.
    redirected: bool = False
    # The same with a 307, which sends the form on to `final_url`.
    passed_on: bool = False
    # A page still holding the form sends it when the engine leaves the page.
    sends_on_leaving: bool = False
    # The form's address is asked for a second time, by a redirect to it.
    asks_for_form_again: bool = False
    # Told once the challenge is over: what comes then is another document.
    on_clear: object = None
    # What the page is titled once its challenge is over.
    clears_to: str = "Example"
    # A cleared challenge sent the form on, and the site has not answered yet.
    unanswered: bool = False
    followed: object = None
    # Another document, as (address, html), that takes over once this was read.
    moves_while_read: object = None
    devtools: object = None
    # The browser knows the site to be https-only and redirects itself there,
    # where a route on the first address is never asked (stealth only).
    https_only: bool = False
    # The site's service worker answers for the form's address (stealth only).
    service_worker: bool = False
    # Times the stealth engine waited for a POST's form page to be left behind.
    left_form: int = 0

    def settle(self):
        """The page has had its time: a guard that redirects has done so."""
        if self.moves_to:
            self.final_url, self.html = self.moves_to
            self.moves_to = None

    def read_html(self, on_move):
        html = self.html
        if self.moves_while_read:
            self.final_url, self.html = self.moves_while_read
            self.moves_while_read = None
            on_move()
        return html

    def wait_over(self):
        if self.turns_into == "half":
            self.turns_into = "parsing"
        if self.turns_into == "blocked":
            self.title, self.looks, self.challenged_for = "Access denied", [], 10 ** 6
        elif self.turns_into == "error":
            self.unreachable = self.error_page = True

    def read_title(self) -> str:
        self.looks.append(1)
        if self.unanswered and self.followed is not None:
            self.followed.wait(1)  # Chrome's form is followed on its own thread
        if len(self.looks) <= max(1, self.challenged_for):
            return self.title
        if self.on_clear is not None:
            on_clear, self.on_clear = self.on_clear, None
            on_clear()
        return self.clears_to

    def has(self, selector: str) -> bool:
        return selector in self.selectors and len(self.looks) <= self.challenged_for

    def read_token(self) -> str:
        if self.token_empty_reads > 0:
            self.token_empty_reads -= 1
            return ""
        return self.turnstile_token

    def carries_token(self, selector: str) -> bool:
        """Whether `selector` names a Turnstile input this page still has.

        `has` models challenge markup going away once the page clears. A site's
        own Turnstile input does not go away: it stays, holding its token, which
        is what both engines read after the solve. Only the token selectors are
        exempt from the countdown; everything else disappears with the challenge.
        """
        names_token = any(sel in selector for sel in TURNSTILE_SELECTORS)
        return names_token and bool(self.selectors & set(TURNSTILE_SELECTORS))


# ---- Chrome ----------------------------------------------------------------

class _SwitchTo:
    def default_content(self):
        pass


class _HtmlElement:
    """The <html> element the Chrome engine holds to wait for staleness.

    is_enabled raises stale, which is what a real one does once the cleared
    challenge navigates to the page it was hiding. Returning True instead would
    make every challenged test wait out the redirect timeout for nothing.
    """

    def is_enabled(self):
        raise StaleElementReferenceException("the challenge navigated away")


class _InputElement:
    """An element whose value a read can ask for, like a token input."""

    def __init__(self, value):
        self._value = value

    def get_attribute(self, name):
        return self._value if name == "value" else None


class _SeleniumDriver:
    """The slice of the Selenium API a solve touches, challenged or not."""

    def __init__(self, world: World):
        self._world = world
        self.waited = False
        self.switch_to = _SwitchTo()

    @property
    def current_url(self):
        return self._world.final_url or self._world.url

    @property
    def page_source(self):
        return self._world.read_html(lambda: self._world.navigations.append(1))

    @property
    def title(self):
        return self._world.read_title()

    def get(self, url):
        if url == "about:blank":
            self._world.already_there = False
            self._world.left_page = True
            if self._world.sends_on_leaving:
                self._world.devtools.send_form("https://example-site.tld/")
        elif not self._world.no_page and not self._world.already_there:
            self._world.navigations.append(1)

    def set_page_load_timeout(self, seconds):
        self._world.load_limits.append(seconds)

    def delete_cookie(self, _name):
        pass

    def add_cookie(self, cookie):
        # Selenium accepts a bare cookie and anchors it to the current page.
        self._world.cookies_set.append(cookie)
        self._world.order.append("cookies")

    capabilities = {"goog:chromeOptions": {"debuggerAddress": "127.0.0.1:1"}}
    current_window_handle = "page"

    def execute_script(self, script):
        if script == _PAGE_STATE_SCRIPT:
            # Polling the page is what gives its scripts time to run.
            self._world.settle()
            return [self.current_url, "complete", len(self._world.navigations), 0]
        if script == "return location.href":
            return "chrome-error://chromewebdata/" if self._world.unreachable else self.current_url
        return None

    def execute_cdp_cmd(self, cmd, params):
        if cmd == "Page.getFrameTree":
            shown_as = self._world.document[0] if self._world.document else "text/html"
            if shown_as == "application/rss+xml":
                shown_as = "text/plain"
            return {"frameTree": {"frame": {"loaderId": str(len(self._world.navigations)),
                                            "id": "main", "url": self.current_url,
                                            "mimeType": shown_as}}}
        if cmd == "Page.getResourceContent":
            return {"base64Encoded": False, "content": self._world.document[1].decode()}
        if cmd == "Network.setCookie":
            self._world.cookies_set.append(params)
            self._world.order.append("cookies")
            return {"success": True}
        if cmd == "Network.setBlockedURLs":
            patterns = params.get("urls") or []
            self._world.blocked_kinds = {
                kind for kind, url in SAMPLE_RESOURCES.items()
                if any(fnmatch.fnmatch(url, pattern) for pattern in patterns)}

    def find_element(self, by, value):
        # Selenium's presence_of_element_located calls this, not find_elements,
        # and signals absence by raising rather than returning nothing.
        if by == By.TAG_NAME and value == "html":
            if self._world.rootless_looks:
                self._world.rootless_looks -= 1
                raise NoSuchElementException(value)
            return _HtmlElement()
        if by == By.CSS_SELECTOR and self._world.carries_token(value):
            return _InputElement(self._world.read_token())
        if by == By.CSS_SELECTOR and self._world.has(value):
            return object()
        raise NoSuchElementException(value)

    def find_elements(self, _by, selector):
        # The token input outlasts the challenge markup, as in find_element.
        found = self._world.has(selector) or self._world.carries_token(selector)
        return [object()] if found else []

    def get_log(self, _kind):
        # The shape Chrome actually writes: a JSON string per entry, wrapping a
        # CDP message. An earlier Document response is included on purpose, so a
        # reader that takes the first one instead of the last is caught.
        document = str(len(self._world.navigations))

        def entry(url, headers, frame="page", document="earlier"):
            return {"message": json.dumps({"message": {
                "method": "Network.responseReceived",
                "params": {"type": "Document", "frameId": frame, "loaderId": document,
                           "response": {"url": url, "headers": headers}}}})}
        return [entry("https://example-site.tld/challenge", {"cf-mitigated": "challenge"}),
                entry(self._world.url, self._world.response_headers, document=document),
                # An iframe is a Document too, and a cleared Cloudflare page
                # leaves one behind, after the page's own response.
                entry("https://challenges.cloudflare.com/turnstile",
                      {"content-type": "text/html", "cf-ray": "iframe"}, frame="iframe")]

    def get_screenshot_as_png(self):
        # Raw bytes, like Selenium's own: the base64 encoding is the kernel's job
        # so both engines hand over the same currency.
        return self._world.screenshot

    def get_cookies(self):
        # WebDriver reports the active document's cookies only: the world's own
        # while the page is on its own host, the foreign ones once it has been
        # sent to theirs, never both.
        if urlparse(self.current_url).hostname == FOREIGN_HOST:
            source, domain = self._world.foreign_cookies, "." + FOREIGN_HOST
        else:
            source = self._world.cookies_after_wait if self.waited else self._world.cookies_at_load
            domain = ".example-site.tld"
        out = []
        for name, value, expiry in source:
            cookie = {"name": name, "value": value, "domain": domain,
                      "path": "/", "httpOnly": False, "secure": True}
            if expiry is not None:
                cookie["expiry"] = expiry
            out.append(cookie)
        return out


class _DevTools:
    """Chrome's DevTools connection, as a POST uses it: serve a form, see it leave."""

    def __init__(self, world: World):
        self._world = world
        world.devtools = self
        self._events = []
        self._closed = threading.Event()

    def _emit(self, method, **params):
        self._events.append(json.dumps({"method": method, "params": params}))

    def _pause(self, url):
        self._emit("Fetch.requestPaused", requestId="1", frameId="main", request={"url": url})

    def send_form(self, url, **extra):
        self._emit("Network.requestWillBeSent", type="Document", frameId="main",
                   requestId="again", request={"url": url, "method": "POST"}, **extra)

    def send(self, message):
        command = json.loads(message)
        params = command.get("params")
        if params is None:
            self._events.append(json.dumps({"id": command["id"], "result": {}}))
        elif command["method"] == "Page.navigate":
            self._address = params["url"]
            # Chrome tries https first for an http page.
            self._pause(self._address.replace("http://", "https://"))
        elif command["method"] == "Fetch.failRequest":
            self._pause(self._address)
        elif command["method"] == "Fetch.fulfillRequest":
            self._world.forms.append((self._address, base64.b64decode(params["body"]).decode()))
            self._world.order.append("form")
            self._world.navigations.append(1)
            if self._world.asks_for_form_again and len(self._world.forms) == 1:
                self._pause(self._address)
            self._emit("Page.frameNavigated", frame={"id": "main", "url": self._address})
            self._emit("Network.requestWillBeSent", type="Document", frameId="main",
                       requestId="form", request={"url": self._world.url, "method": "POST"})
            if self._world.was_written or not self._world.unreachable:
                self._emit("Network.requestWillBeSentExtraInfo", requestId="form")
            if self._world.unreachable:
                self._emit("Network.loadingFailed", type="Document", requestId="form")
                self._emit("Page.frameNavigated",
                           frame={"id": "main", "url": "chrome-error://chromewebdata/"})
                return
            if self._world.redirected:
                self._emit("Network.requestWillBeSent", type="Document", frameId="main",
                           requestId="form",
                           request={"url": self._world.final_url, "method": "GET"})
            if self._world.passed_on:
                self.send_form(self._world.final_url,
                               redirectResponse={"url": self._world.url, "status": 307})
            answer = self._world.final_url or self._world.url
            if not is_form_page(answer) and not self._world.unanswered:
                self._emit("Network.responseReceived", type="Document", frameId="main")
            if is_form_page(answer):
                self._emit("Network.loadingFailed", type="Document", requestId="form")
            else:
                self._emit("Page.frameNavigated", frame={"id": "main", "url": answer})
                if self._world.unanswered:
                    self._world.followed = threading.Event()
                    self._emit("Network.requestWillBeSent", type="Document", frameId="main",
                               requestId="again", request={"url": answer, "method": "POST"})
                    # Its headers are in, but the page is still the old one.
                    self._emit("Network.responseReceived", type="Document", frameId="main")

    def recv(self, timeout=None):
        if not self._events:
            raise TimeoutError
        return self._events.pop(0)

    def __iter__(self):
        while not self._closed.is_set():
            while self._events:
                yield self._events.pop(0)
            if self._world.followed is not None:
                self._world.followed.set()
            self._closed.wait(0.001)
        raise ConnectionClosedOK(None, None)

    def close(self):
        self._closed.set()


class ChromeHarness:
    name = "chrome"

    def solve(self, world: World, timeout: float = 60.0, method: str = "GET", **fields):
        driver = _SeleniumDriver(world)
        req = V1RequestBase(dict({"url": world.url, "disableMedia": False}, **fields))

        def _slept(seconds):
            # Only a real wait counts, as on the stealth side: counting sleep(0)
            # made "the cookies were read after the wait" true for free. The
            # settle's own polling is not the caller's wait either, as the
            # stealth settle (a load-state wait) is not.
            if seconds and seconds != _SETTLE_POLL_SECONDS:
                driver.waited = True
                if seconds == fields.get("waitInSeconds"):
                    world.wait_over()

        import utils
        self.request = req
        with patch('engines.chrome_engine.time.sleep', side_effect=_slept), \
                patch('engines.chrome_engine.connect', lambda *_a, **_k: _DevTools(world)), \
                patch('engines.chrome_engine._NO_PAGE_SECONDS', 0), \
                patch.object(utils, 'get_user_agent', return_value=world.user_agent):
            return ChromeEngine(sessions=None)._solve_page(
                req, driver, method, timeout, _FormPost(req) if method == "POST" else None)


# ---- Stealth ---------------------------------------------------------------

class _PlaywrightContext:
    def __init__(self, page):
        self._page = page

    @staticmethod
    def _cookie(name, value, expiry, domain):
        return {"name": name, "value": value, "domain": domain,
                "path": "/", "httpOnly": False, "secure": True,
                # Playwright reports -1 for a session cookie, not a missing key.
                "expires": float(expiry) if expiry is not None else -1}

    async def cookies(self, urls=None):
        if self._page.world.crashed == "browser":
            raise Exception("BrowserContext.cookies: the pipe is closed")
        # Playwright's own rule: with no url the whole context comes back, every
        # domain it has collected; with urls, only the cookies those urls would
        # be sent. The context outlives a request here, so the difference is the
        # difference between one site's jar and every site the session visited.
        source = (self._page.world.cookies_after_wait if self._page.waited
                  else self._page.world.cookies_at_load)
        jar = ([self._cookie(*c, ".example-site.tld") for c in source]
               + [self._cookie(*c, "." + FOREIGN_HOST) for c in self._page.world.foreign_cookies])
        if urls is None:
            return jar
        hosts = {urlparse(u).hostname for u in ([urls] if isinstance(urls, str) else urls)}
        return [c for c in jar if c["domain"].lstrip(".") in hosts]

    async def new_page(self):
        page = _PlaywrightPage(self._page.world)
        self._page.world.extra_pages.append(page)
        return page

    async def add_cookies(self, cookies):
        for cookie in cookies:
            # Playwright's own rule, and it refuses the whole batch on one bad
            # entry, which is what failed the request rather than the cookie.
            if not cookie.get("url") and not (cookie.get("domain") and cookie.get("path")):
                raise ValueError("Cookie should have a url or a domain/path pair")
            if cookie.get("url") and cookie.get("path"):
                # Playwright's other half of the same rule: a url carries its
                # own path, so passing both is refused, batch and all.
                raise ValueError("Cookie should have either url or domain/path")
            self._page.world.cookies_set.append(cookie)
            self._page.world.order.append("cookies")


class _PlaywrightPage:
    def __init__(self, world: World):
        self.world = world
        self.waited = False
        self.closed = False
        self.error_page = False
        self.context = _PlaywrightContext(self)
        self.main_frame = object()
        self._response_handlers = []
        self._request_handlers = []
        self._failure_handlers = []
        self._shown_handlers = []
        self._download_handlers = []
        self._saved = False
        self.world.on_clear = self._show_another_document
        self._serve_form = None

    @property
    def url(self):
        return self.world.final_url or self.world.url

    async def title(self):
        title = self.world.read_title()
        if len(self.world.looks) == 3 and self.world.challenged_for:
            self._save_document()
        return title

    def _save_document(self):
        """The browser saves the site's answer, and the page stays as it is."""
        if self.world.document is None or self.world.is_shown or self._saved:
            return False
        self._saved = True
        answer = _Response(self, url="https://example-site.tld/feed",
                           headers={"content-type": self.world.document[0],
                                    "content-length": str(self.world.document_length
                                                          or len(self.world.document[1]))})
        for handler in self._response_handlers:
            handler(answer)
        for handler in self._download_handlers:
            handler(_Download(self.world, answer.url))
        return True

    async def content(self):
        if self.world.turns_into == "parsing":
            return "<html><body>o"
        return self.world.read_html(self._show_another_document)

    def _show_another_document(self):
        for handler in self._response_handlers:
            handler(_Response(self))
        for shown in self._shown_handlers:
            shown(self.main_frame)

    async def query_selector(self, selector):
        if "aboutNetError" in selector:
            return object() if self.world.error_page or self.error_page else None
        return object() if self.world.has(selector) else None

    def locator(self, selector):
        return _PlaywrightLocator(self.world, selector)

    def is_closed(self):
        return self.closed

    async def goto(self, url, timeout=0, **_k):
        self.world.load_limits.append(timeout / 1000)
        if url == "about:blank" and self.world.crashed:
            raise Exception("Page.goto: Page crashed")
        if url == "about:blank":
            self.world.already_there = False
            self.world.left_page = True
            if self.world.sends_on_leaving:
                for follow in self._request_handlers:
                    follow(_Request(self))
        if url == "about:blank" or self.world.already_there:
            return None
        self.world.navigations.append(1)
        if is_form_page(url) and self.world.service_worker:
            if url.startswith("data:"):
                self.world.forms.append((url, unquote(url)))
        elif self.world.https_only and url.startswith("http://"):
            self.world.final_url = "https://example-site.tld/elsewhere"
            return
        elif is_form_page(url):
            route = _Route("document", url)
            await self._serve_form(route)
            self.world.forms.append((url, route.body))
            if self.world.asks_for_form_again:
                again = _Route("document", url)
                await self._serve_form(again)
                if again.body is not None:
                    self.world.forms.append((url, again.body))
            self.world.order.append("form")
            if self.world.https_only:
                self.world.final_url = None
        if self.world.unreachable:
            if is_form_page(url):
                # The form page loads; it is the submit after it that fails.
                sent = _Request(self, failure="NS_ERROR_CONNECTION_REFUSED")
                for handler in self._request_handlers + self._failure_handlers:
                    handler(sent)
                return
            raise Exception("Page.goto: NS_ERROR_UNKNOWN_HOST")
        if self.world.passed_on:
            for follow in self._request_handlers:
                follow(_Request(self, redirected_from=_Request(self)))
        if not self.world.challenged_for and not self.world.is_started_by_page:
            if self._save_document():
                raise Exception("Page.goto: Download is starting")
        for handler in self._response_handlers:
            handler(_Response(self))
            # A subresource on the same page: another response, from a frame
            # that is not the main one, so an engine that keeps the last
            # response it saw reports this instead of the page.
            handler(_Response(self, frame=object(), navigation=False,
                              headers={"content-type": "text/html", "cf-ray": "iframe"}))
        for shown in self._shown_handlers:
            shown(self.main_frame)
        if self.world.is_started_by_page:
            self._save_document()
        if self.world.unanswered:
            for follow in self._request_handlers:
                follow(_Request(self))
            if not self.world.rewrites_address:
                # Its headers are in, but the page is still the old one.
                for handler in self._response_handlers:
                    handler(_Response(self))
        if self.world.unshown_headers:
            # A script on the page starts a download, or asks for a 204.
            for handler in self._response_handlers:
                handler(_Response(self, headers=self.world.unshown_headers,
                                  url="https://example-site.tld/download"))
        if self.world.rewrites_address:
            for shown in self._shown_handlers:
                shown(self.main_frame)

    async def wait_for_url(self, matches, **_k):
        """The auto-submitting form leaves its own page for the target."""
        assert not matches(form_url(self.world.url))
        if self._saved:
            raise TimeoutError  # what the engine's own limit on this wait does
        if not matches(self.url):
            raise Exception("NS_BINDING_ABORTED")  # answered with nothing to show
        self.world.left_form += 1
        if self.world.unreachable:
            # Nothing is raised: the browser's error page is all there is to see.
            self.error_page = True

    async def wait_for_load_state(self, state=None, timeout=None):
        self.world.settle_waits.append((state, timeout))
        if self.world.turns_into == "parsing":
            self.world.turns_into = ""
        if state == "networkidle":
            self.world.settle()

    async def screenshot(self):
        return self.world.screenshot

    async def close(self):
        self.closed = True

    async def route(self, pattern, handler):
        if pattern is is_form_page:
            self._serve_form = handler
            return
        # Ask the engine's own handler about one fetch of each kind, which is
        # what the browser would do.
        for kind, url in SAMPLE_RESOURCES.items():
            route = _Route(kind, url)
            await handler(route)
            if route.aborted:
                self.world.blocked_kinds.add(kind)

    async def unroute(self, *_a, **_k):
        # The record of what this request blocked stays: dropping the routing at
        # the end is what stops it reaching the next request, and the next
        # request gets its own world.
        self.world.unrouted = True

    def on(self, event, handler):
        vars(handler)  # the library keeps its own note on it, so a builtin fails
        if event == "response":
            self._response_handlers.append(handler)
        elif event == "request":
            self._request_handlers.append(handler)
        elif event == "crash" and self.world.crashed == "page":
            handler(self)
        elif event == "requestfailed":
            self._failure_handlers.append(handler)
        elif event == "framenavigated":
            self._shown_handlers.append(handler)
        elif event == "download":
            self._download_handlers.append(handler)

    def remove_listener(self, _event, handler):
        if handler in self._response_handlers:
            self._response_handlers.remove(handler)


class _PlaywrightLocator:
    """The slice of Playwright's locator a token read touches."""

    def __init__(self, world, selector):
        self._world = world
        self._selector = selector

    async def count(self):
        return 1 if self._world.carries_token(self._selector) else 0

    @property
    def first(self):
        return self

    async def input_value(self, timeout=None):
        return self._world.read_token()


class _Route:
    """One fetch the page's route handler decides about."""

    def __init__(self, kind, url):
        self.request = _RouteRequest(kind, url)
        self.aborted = False
        self.body = None

    async def abort(self):
        self.aborted = True

    async def continue_(self):
        pass

    async def fulfill(self, body=None, **_k):
        self.body = body


class _RouteRequest:
    def __init__(self, kind, url):
        self.resource_type = kind
        self.url = url


class _Request:
    def __init__(self, page, navigation=True, failure=None, redirected_from=None):
        self.failure = failure
        self.url = page.world.url if redirected_from is None else page.url
        self.redirected_from = redirected_from
        self.headers = {"user-agent": page.world.user_agent}
        self.frame = page.main_frame
        # The last document of a POST solve, unless a redirect turned it into a GET.
        self.method = "GET" if page.world.redirected else "POST"
        self._navigation = navigation

    def is_navigation_request(self):
        return self._navigation


class _Response:
    """A response the page saw: the main-frame navigation, or a subresource."""

    def __init__(self, page, frame=None, navigation=True, headers=None, url=None):
        self.request = _Request(page, navigation)
        self.frame = page.main_frame if frame is None else frame
        self.url = url or page.url
        self.headers = dict(page.world.response_headers if headers is None else headers)
        self._document = page.world.document

    async def body(self):
        return self._document[1]


class _Download:
    def __init__(self, world, url):
        self.url = url
        self._world = world

    async def path(self):
        with tempfile.NamedTemporaryFile(delete=False) as saved:
            saved.write(self._world.document[1])
        return saved.name

    async def delete(self):
        self._world.deleted.append(self.url)


class _StealthCtx:
    def __init__(self, world: World):
        self.proxy_config = {"server": "http://p:1"}
        self.page = _PlaywrightPage(world)
        self.context = self.page.context
        self.user_agent = world.user_agent
        # A form can only be sent twice on a connection from an earlier request.
        self.is_unused = not world.was_written
        self.lock = asyncio.Lock()


class StealthHarness:
    name = "stealth"

    def solve(self, world: World, timeout: float = 60.0, method: str = "GET", **fields):
        ctx = _StealthCtx(world)
        req = V1RequestBase(dict({"url": world.url, "disableMedia": False}, **fields))
        self.request = req
        # __new__ rather than __init__: the constructor starts the background
        # event loop thread, and nothing on this path touches it.
        engine = StealthEngine.__new__(StealthEngine)
        real_sleep = asyncio.sleep

        async def _slept(seconds, *a, **k):
            if seconds:
                ctx.page.waited = True
                if seconds == fields.get("waitInSeconds"):
                    world.wait_over()
            return await real_sleep(0)

        async def run():
            with patch('asyncio.sleep', _slept):
                return await engine._navigate_and_solve(req, ctx, method, timeout)

        return asyncio.run(run())


HARNESSES = (ChromeHarness(), StealthHarness())
