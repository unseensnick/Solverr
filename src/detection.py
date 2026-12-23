"""Challenge and access-denied detection constants.

Single source of truth shared by every engine (Chrome/Selenium and
Camoufox/Playwright) so detection coverage is identical no matter which engine
solves a request. Ported from FlareSolverr's original in-line lists.
"""
import re

# A title is a block when it is one of these, or starts with one and names
# Cloudflare: "Access denied | example-site.tld used Cloudflare to restrict
# access". A bare prefix also matched a site's own page about denied access.
ACCESS_DENIED_TITLES = [
    # Cloudflare
    'Access denied',
    # Cloudflare http://bitturk.net/ Firefox
    'Attention Required! | Cloudflare'
]
ACCESS_DENIED_SELECTORS = [
    # Cloudflare
    'div.cf-error-title span.cf-code-label span',
    # Cloudflare http://bitturk.net/ Firefox
    '#cf-error-details div.cf-error-overview h1'
]
CHALLENGE_TITLES = [
    # Cloudflare
    'Just a moment...',
    # DDoS-GUARD
    'DDoS-Guard'
]
CHALLENGE_SELECTORS = [
    # Cloudflare
    '#cf-challenge-running', '.ray_id', '.attack-box', '#cf-please-wait', '#challenge-spinner', '#trk_jschal_js',
    # Not '#turnstile-wrapper', which upstream has: a site's own login form can
    # carry it, and Chrome then waited for it to go until the request timed out.
    # Language-independent Cloudflare interstitial markers. The challenge title is
    # localized (e.g. "Vent litt ..." in Norwegian), so title matching alone misses
    # it when the browser locale isn't English; these are present regardless.
    'script[src*="/cdn-cgi/challenge-platform/"]', '#challenge-form', '#challenge-stage',
    # Custom CloudFlare for EbookParadijs, Film-Paleis, MuziekFabriek and Puur-Hollands
    'td.info #js_info',
    # Fairlane / pararius.com
    'div.vc div.text-box h2'
]

# Read as a list by the Chrome engine (joined into one CSS selector) and by
# entry on the stealth engine, whose locator and its ancestor walk take a
# single selector. A second entry here therefore needs the stealth reads
# updated with it, or the two engines look at different things.
TURNSTILE_SELECTORS = [
    "input[name='cf-turnstile-response']"
]

# Markers for a full-page challenge specifically, used to tell one from a site's
# own Turnstile widget when both carry the same token input. Deliberately a tight
# subset of CHALLENGE_SELECTORS rather than the whole list: most of that list is
# either shared with an embedded widget ('#turnstile-wrapper'), generic enough for
# an ordinary page to match by accident ('div.vc div.text-box h2' is a shape), or present on solved pages (the
# challenge-platform beacon). Matching one of those on a page that only holds a
# widget would stop the filled token from ever counting as solved, which costs
# the whole maxTimeout; missing a real interstitial only costs one fast retry on
# the other engine, so this errs narrow.
INTERSTITIAL_SELECTORS = [
    # Cloudflare
    '#challenge-form', '#challenge-stage', '#cf-challenge-running', '#cf-please-wait',
    '#challenge-spinner',
    # The one the 2026 page still carries. An embedded widget and a solved page
    # load other scripts from the same directory, never this one.
    'script[src*="/orchestrate/chl_page/"]',
    # DDoS-GUARD
    '#trk_jschal_js',
]

# Markers that identify an UNSOLVED Cloudflare challenge in returned HTML. Used
# post-solve to tell whether an engine handed back a challenge page instead of
# real content, so it must be precise: matching a marker forces a fallback or
# blocks caching. Cloudflare leaves a "/cdn-cgi/challenge-platform/" beacon on
# solved pages too, so that string is deliberately NOT here (it stays in
# CHALLENGE_SELECTORS for pre-solve browser detection, where over-matching only
# costs a redundant solve attempt on an already-clear page). The challenge-form /
# challenge-stage markers keep coverage for interstitials whose title is
# localized (e.g. "Vent litt ...") and so slips past the title check.
#
# A bare "turnstile-wrapper" is deliberately NOT here either: a site's own login
# widget carries it on a perfectly solved page, and every Cloudflare gate that
# wraps a widget also carries one of the markers above, so it only cost a wasted
# fallback and an uncacheable response.
# Measured against seven live gates on 2026-09-12 (four hosts, English and
# localized): only the first and the last of these fired. Cloudflare now
# randomises the challenge element ids, so challenge-form and challenge-stage
# are legacy coverage rather than what catches a gate today. The saved samples
# still carry them, which is why html_samples/cloudflare_managed_2026_v1.html
# was added: a fixture from before the id change cannot show that.
CHALLENGE_HTML_MARKERS = (
    'window._cf_chl_opt',
    'cf-challenge-running',
    'id="challenge-form"',
    'id="challenge-stage"',
    'id="challenge-error',
)


def is_denied_title(title: str) -> bool:
    return any(title == denied or (title.startswith(denied) and "Cloudflare" in title)
               for denied in ACCESS_DENIED_TITLES)


def is_cloudflare_block_title(title: str) -> bool:
    """Whether a denied title is Cloudflare's own rather than one a site may use."""
    return is_denied_title(title) and "Cloudflare" in title


def is_challenge_title(title: str) -> bool:
    return title.lower() in [challenge.lower() for challenge in CHALLENGE_TITLES]


def looks_like_challenge_html(html: str) -> bool:
    """Whether returned HTML is itself an unsolved Cloudflare challenge page.

    Distinguishes a real interstitial (challenge title or an interstitial marker)
    from solved content that merely still carries the post-clearance beacon.
    """
    if not html:
        return False
    low = html.lower()
    match = re.search(r'<title[^>]*>(.*?)</title>', low, re.S)
    if match and is_challenge_title(match.group(1).strip()):
        return True
    return any(marker in low for marker in CHALLENGE_HTML_MARKERS)
