"""The verdict about a page, decided once for both engines.

Both engines scanned the same four lists from `detection.py` in the same order
and reached the same verdict, in code written twice. The lists were shared; the
rule that reads them was not, which is the shape that lets two engines drift
while looking like they agree.

Like `assembly.py`, and for the same reason (one engine is synchronous and the
other asynchronous), the rule is a generator: it says what to look at and in
what order, and each engine supplies only how to look. Short-circuiting matters
here and is preserved: the stealth engine re-runs this every poll while a
challenge is up, and each selector costs a round trip to the browser.

The one difference between the engines is a parameter rather than a fork.
`turnstile_is_a_challenge` is false for the Chrome engine, which can only reach
a checkbox through a tab count the caller supplies as `tabs_till_verify`, so
treating a bare widget as a challenge would send it into a wait loop it cannot
win and cost the whole budget. The stealth engine clicks by coordinate and needs
no such help. That is a capability boundary, pinned by
`test_engine_conformance.DetectionConformanceTest`.
"""
import logging
from enum import Enum, auto

from detection import (ACCESS_DENIED_SELECTORS, CHALLENGE_SELECTORS,
                       INTERSTITIAL_SELECTORS, TURNSTILE_SELECTORS,
                       is_challenge_title, is_cloudflare_block_title, is_denied_title)

BLOCKED_MESSAGE = ('Cloudflare has blocked this request. '
                   'Probably your IP is banned for this site, check in your web browser.')


class Blocked(Exception):
    """The page being shown is a block."""

    def __init__(self):
        super().__init__(BLOCKED_MESSAGE)


class Step(Enum):
    """Something only the engine can do. The order they appear in is the rule."""
    NAVIGATE = auto()
    SET_COOKIES = auto()   # carries the cookies the caller supplied
    SETTLE = auto()        # wait, bounded, for the page to stop loading and moving


class Look(Enum):
    """Something only the engine can see. The order they appear in is the rule."""
    TITLE = auto()
    SELECTOR = auto()   # carries the selector to test, answers True or False
    REDIRECTED = auto()  # whether the site answered the submitted form with a redirect


class Verdict(Enum):
    DENIED = auto()
    CHALLENGE = auto()
    NONE = auto()


def approach(req, method: str):
    """Load the page, with any cookies the caller supplied applied to it.

    Cookies force a second navigation. They can only be set against an origin,
    so the browser has to be on the page before they can go in, and the document
    it fetched to get there was fetched without them. Skipping the reload leaves
    the caller's cookies set but unused, which looks like they were ignored.

    A POST is the exception: every navigation submits the form, so its cookies
    go in first and it loads once.

    Driven by `run` or `run_async` below rather than called directly.
    """
    if req.cookies and method == "POST":
        yield Step.SET_COOKIES, req.cookies
        yield Step.NAVIGATE, None
        return
    yield Step.NAVIGATE, None
    if req.cookies:
        logging.debug("Setting cookies...")
        yield Step.SET_COOKIES, req.cookies
        yield Step.NAVIGATE, None


def _denied_by(title: str):
    if is_denied_title(title):
        return title
    for selector in ACCESS_DENIED_SELECTORS:
        if (yield Look.SELECTOR, selector):
            return selector
    return None


def still_allowed():
    """Raise when the page about to be returned is a block.

    The verdict was taken earlier: a cleared challenge can lead to a block, and
    a page can turn into one during `waitInSeconds`.

    Driven by `run` or `run_async` below rather than called directly.
    """
    title = yield Look.TITLE, None
    if (yield from _denied_by(title)):
        raise Blocked()


def verdict(*, turnstile_is_a_challenge: bool):
    """Yield each look in the order it must happen, and decide from the answers.

    Returns (verdict, is_turnstile, reason), where reason names the title or
    selector that decided it, for the log line.

    Driven by `run` or `run_async` below rather than called directly.
    """
    title = yield Look.TITLE, None

    denied = yield from _denied_by(title)
    if denied:
        return Verdict.DENIED, False, denied

    # Only looked for by an engine that could act on one. Chrome cannot reach a
    # checkbox without a tab count from the caller, so asking would cost a round
    # trip per detection for an answer it has no use for.
    is_turnstile = False
    if turnstile_is_a_challenge:
        for selector in TURNSTILE_SELECTORS:
            if (yield Look.SELECTOR, selector):
                return Verdict.CHALLENGE, True, selector

    if is_challenge_title(title):
        return Verdict.CHALLENGE, is_turnstile, title
    for selector in CHALLENGE_SELECTORS:
        if (yield Look.SELECTOR, selector):
            return Verdict.CHALLENGE, is_turnstile, selector

    return Verdict.NONE, is_turnstile, None


def settled_verdict(*, turnstile_is_a_challenge: bool):
    """`verdict`, taken a second time after the page settles if the first finds
    nothing.

    A clean first look is not yet the page the client should get. A challenge
    or widget injected after load is not in the DOM yet, and a site's own
    script guard redirects once its check runs, so the document read at load
    is the guard and not the page it was guarding. Only a clean look waits:
    a challenge is already being acted on.

    Driven by `run` or `run_async` below rather than called directly.
    """
    found = yield from verdict(turnstile_is_a_challenge=turnstile_is_a_challenge)
    if found[0] is Verdict.NONE:
        yield Step.SETTLE, None
        found = yield from verdict(turnstile_is_a_challenge=turnstile_is_a_challenge)
    return found


def stands_in_front():
    """Whether the page is one Cloudflare or DDoS-GUARD put in front of the site.

    Narrower than `verdict`, which also counts a site's own page that merely
    looks like a challenge or carries a widget.

    Driven by `run` or `run_async` below rather than called directly.
    """
    if is_challenge_title((yield Look.TITLE, None)):
        return True
    for selector in INTERSTITIAL_SELECTORS:
        if (yield Look.SELECTOR, selector):
            return True
    return False


def post_delivered(*, found: Verdict):
    """Whether the site itself may have acted on a POST, given the page's verdict.

    Only a page Cloudflare or DDoS-GUARD put in the way of the POST says it did
    not. A challenge reached through a redirect stands behind an accepted form,
    and a page that merely looks like one, or carries its own widget, or is titled
    "Access denied" without naming Cloudflare, is the site's answer. Sending the form again in those cases places an order twice.

    Driven by `run` or `run_async` below rather than called directly.
    """
    if found is Verdict.NONE or (yield Look.REDIRECTED, None):
        return True
    if found is Verdict.DENIED:
        return not is_cloudflare_block_title((yield Look.TITLE, None))
    return not (yield from stands_in_front())


def run(handlers: dict, kernel=None, **kwargs):
    """Drive a kernel where every step is synchronous."""
    generator = (kernel or verdict)(**kwargs)
    try:
        step, arg = next(generator)
        while True:
            step, arg = generator.send(handlers[step](arg))
    except StopIteration as done:
        return done.value


async def run_async(handlers: dict, kernel=None, **kwargs):
    """Drive the same kernel where every step is awaitable."""
    generator = (kernel or verdict)(**kwargs)
    try:
        step, arg = next(generator)
        while True:
            step, arg = generator.send(await handlers[step](arg))
    except StopIteration as done:
        return done.value
