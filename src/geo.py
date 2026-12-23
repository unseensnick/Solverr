"""Where the browser claims to be: timezone and language, for both engines.

The stealth stack works both out from the egress IP itself, on every browser
launch, inside the library where the answers cannot be reused. That costs an
IP-echo round trip under a 15 second budget per launch, and behind a proxy a
discovery failure raises instead of degrading, which kills the launch outright
(`prepare_session_geo` in `invisible_core/_geo.py`). Chrome meanwhile derived
neither, reporting the container's timezone and its own build's language, so
the same request answered by the other engine changed both.

Solverr resolves them here instead: once per proxy, cached, never fatal, and the
same pair goes to both engines. They travel together because the pairing is what
a site checks, and the library says so itself: a language falling back to en-US
while the timezone still resolves is the cross-field inconsistency the timezone
check exists to catch. Handing the library concrete values also means a launch
no longer fails because no IP-echo endpoint answered.

That costs one exit lookup, which answers both halves, and the answer is cached
here afterwards, so it is one lookup per exit rather than per request.
"""
import hashlib
import importlib
import logging
import os
import re
import threading
import time
import zoneinfo
from collections import OrderedDict
from typing import Optional
from urllib.parse import unquote, urlsplit

import config
import redact

# A resolved zone outlives a browser: a session keeps its launch-time timezone
# for as long as it lives, so caching for the session TTL is no staler than
# what the engines already do. The floor keeps SESSION_TTL_MINUTES=0 (reaping
# disabled) from meaning "resolve on every launch".
_MIN_CACHE_SECONDS = 300

# How long a failed lookup is remembered. Short, because the fallback pair is a
# guess: caching it for the session TTL meant one unreachable moment pinned a
# wrong timezone and language for the rest of the window. Long enough that a
# burst of requests shares one failure instead of each paying for it again: a
# failing lookup spends up to 15 seconds before it gives up.
_FAILURE_CACHE_SECONDS = 60

# What the language falls back to when nothing can be resolved. Matches what
# invisible_core itself falls back to, so the two never disagree.
_DEFAULT_LANGUAGE = "en-US"

# The majority language of each exit country, for a language worked out from the
# IP address. From invisible_core 20.15.0 (MIT, see NOTICE), which dropped it.
_COUNTRY_LANGUAGES = {
    "US": "en-US", "GB": "en-GB", "CA": "en-CA", "AU": "en-AU", "NZ": "en-NZ", "IE": "en-IE",
    "ZA": "en-ZA", "IN": "en-IN", "SG": "en-SG", "PH": "en-PH",
    "FR": "fr-FR", "BE": "fr-BE", "LU": "fr-LU",
    "DE": "de-DE", "AT": "de-AT", "CH": "de-CH",
    "IT": "it-IT", "ES": "es-ES", "PT": "pt-PT", "NL": "nl-NL",
    "SE": "sv-SE", "NO": "nb-NO", "DK": "da-DK", "FI": "fi-FI", "IS": "is-IS",
    "PL": "pl-PL", "CZ": "cs-CZ", "SK": "sk-SK", "HU": "hu-HU", "RO": "ro-RO",
    "GR": "el-GR", "BG": "bg-BG", "HR": "hr-HR", "RS": "sr-RS", "SI": "sl-SI",
    "RU": "ru-RU", "UA": "uk-UA", "TR": "tr-TR", "IL": "he-IL",
    "BR": "pt-BR", "MX": "es-MX", "AR": "es-AR", "CL": "es-CL", "CO": "es-CO", "PE": "es-PE",
    "JP": "ja-JP", "KR": "ko-KR", "CN": "zh-CN", "TW": "zh-TW", "HK": "zh-HK",
    "ID": "id-ID", "TH": "th-TH", "VN": "vi-VN", "MY": "ms-MY",
    "SA": "ar-SA", "AE": "ar-AE", "EG": "ar-EG",
}

# zone1970.tab is the maintained one; zone.tab is its single-country-per-row
# predecessor, kept as a fallback for systems that still ship only that.
_ZONE_TAB_PATHS = ("/usr/share/zoneinfo/zone1970.tab", "/usr/share/zoneinfo/zone.tab")

_lock = threading.Lock()
# exit identity -> (expires_monotonic, zone, language, complete). Bounded
# because the identity comes from the request's own proxy field: a client that
# sends a different proxy every time would otherwise grow this for ever. The
# oldest entry goes first, and losing one costs a lookup, not correctness.
_cache = OrderedDict()
_MAX_CACHED_EXITS = 512
_geo_zones = {}  # BROWSER_GEO tag -> zone or None
_zone_table_cache = None
_known_zones_cache = None
_linked_zones_cache = None


_PROXY_SCHEMES = {"http": "http", "https": "https", "socks4": "socks4", "socks5": "socks5",
                  "socks": "socks5", "socks5h": "socks5", "socks4a": "socks4"}


def proxy_to_config(proxy: Optional[dict]) -> Optional[dict]:
    """A FlareSolverr proxy dict ({url, username, password}) as the Playwright,
    Camoufox and invisible_core shape ({server, username, password}).

    Raises on a value that cannot be a proxy rather than reporting "no proxy".
    `'url' not in proxy` does substring matching when handed a string, so a
    proxy sent as "socks5://host:port" read as having no url and the request
    went out unproxied, on the server's own address, while still reporting
    success. Failing closed is the only safe direction here: the caller asked
    for a proxy, and reliability and egress identity both depend on getting one.

    Every path that reaches a browser funnels through here, get_webdriver
    included. So the login is taken out of the URL here too: Chrome cannot use
    one there, and a server without one is safe to log. The refusal never quotes
    the value, because the usual mistake is "host:port:user:password".
    """
    if proxy is None:
        return None
    if not isinstance(proxy, dict):
        raise Exception("Request parameter 'proxy' must be an object with a 'url' field.")
    if not proxy:
        return None
    if not isinstance(proxy.get('url'), str) or not proxy['url'].strip():
        raise Exception("Request parameter 'proxy' must have a 'url' field naming the proxy server.")
    address = proxy['url'].strip()
    try:
        parts = urlsplit(address if "://" in address else "http://" + address)
        usable = (parts.scheme in _PROXY_SCHEMES and parts.hostname and parts.port != 0
                  and not (parts.path.strip("/") or parts.query or parts.fragment)
                  and not re.search(r"[\s,;=]", parts.hostname))
    except ValueError:
        usable = False
    if not usable:
        raise Exception("The proxy URL must look like http://host:port, with http, https, socks4 or "
                        "socks5, and any username and password in their own fields.")
    cfg = {"server": "%s://%s" % (_PROXY_SCHEMES[parts.scheme], parts.netloc.rpartition("@")[2])}
    username = proxy.get('username') or unquote(parts.username or "")
    password = proxy.get('password') or unquote(parts.password or "")
    if username:
        cfg['username'] = username
    if password:
        cfg['password'] = password
    return cfg


def browser_timezone(proxy_config: Optional[dict] = None) -> str:
    """The IANA zone both engines should run in. Never raises.

    Takes the {server, ...} shape from ``proxy_to_config``, which is what the
    stealth engine already holds; the Chrome engine converts at the call site.

    An explicit BROWSER_TIMEZONE wins and costs nothing. Otherwise the zone
    comes from the egress IP, cached per proxy, falling back to the container's
    own timezone when that cannot be reached.

    Can block for as long as the egress lookup takes, so call it off the stealth
    event loop.
    """
    # The language is passed as a hint, not read: when it is pinned there is
    # nothing for the lookup to derive, and skipping it saves an exit-IP
    # discovery that spends up to 15 seconds failing on a host with no egress.
    return _pinned_zone() or _resolved(proxy_config, None, config.browser_locale())[0]


def browser_language(proxy_config: Optional[dict] = None) -> str:
    """The language tag both engines should browse in. Never raises.

    Left to themselves the engines disagree: Chrome sends its own build default
    while Camoufox derives a language from the exit country, so the same request
    answered by the other engine changed language, and a fallback mid-session
    changed it under the site's feet. Neither value was wrong; disagreeing was.

    LANG and BROWSER_GEO win, in that order. Otherwise it comes from the same
    exit IP the timezone does, so the two cannot contradict each other.

    A pinned BROWSER_TIMEZONE is passed to the lookup rather than resolved
    again, so pinning the zone leaves at most the one round trip the language
    itself needs.
    """
    return config.browser_locale() or _resolved(proxy_config, _pinned_zone(), None)[1]


def browser_identity(proxy_config: Optional[dict] = None) -> tuple:
    """(timezone, language) together, for a caller that wants one thread hop."""
    return browser_timezone(proxy_config), browser_language(proxy_config)


def accept_language(tag: str) -> str:
    """A language tag as the "tag, base" pair a desktop browser sends.

    Camoufox builds its own list from `locale=`, the one Firefox ships for that
    language, which starts with the same pair. Chrome takes whatever --accept-lang says verbatim and was
    reporting a single-element list, which no ordinary desktop browser does.
    """
    base = tag.split('-')[0]
    return f"{tag}, {base}" if base != tag else tag


def _pinned_zone() -> Optional[str]:
    """The zone configuration fixes, or None when it comes from the exit IP."""
    configured = config.browser_timezone()
    if configured:
        # An explicit BROWSER_TIMEZONE=auto asks for the exit IP, so it overrides
        # BROWSER_GEO. Only an unset one lets BROWSER_GEO supply the zone.
        return None if configured.lower() == 'auto' else configured
    return _zone_from_geo()


def _resolved(proxy_config: Optional[dict], pinned_zone: Optional[str],
              pinned_language: Optional[str]) -> tuple:
    """(timezone, language) for the exit IP, resolved once per exit and cached.

    Both are derived from the same exit IP so they cannot disagree about the
    country, which is the pairing that matters: the library's own comment notes
    that a language falling back to en-US while the timezone resolves is exactly
    the cross-field inconsistency the timezone check exists to catch.
    """
    key = _cache_key(proxy_config)

    with _lock:
        cached = _cache.get(key)
        if cached is not None and cached[0] > time.monotonic():
            return cached[1], cached[2]

    zone, language = _from_egress(proxy_config, pinned_zone, pinned_language)
    complete = bool(zone) and bool(language)
    zone = zone or container_timezone()
    language = language or _DEFAULT_LANGUAGE

    with _lock:
        cached = _cache.get(key)
        if not complete and cached is not None and cached[3] and cached[0] > time.monotonic():
            # The lookup runs outside the lock, so a slow failing one can land
            # after a fast successful one. Letting the last writer win would put
            # the fallback pair in place of an answer already known to be right.
            return cached[1], cached[2]
        ttl = _cache_seconds() if complete else _FAILURE_CACHE_SECONDS
        _cache.pop(key, None)
        _cache[key] = (time.monotonic() + ttl, zone, language, complete)
        while len(_cache) > _MAX_CACHED_EXITS:
            _cache.popitem(last=False)
    return zone, language


def _cache_key(proxy_config: Optional[dict]) -> str:
    """Which exit a lookup goes through, as a cache key.

    The credentials are part of the identity: residential providers pick the
    exit country through the username, so two configs that differ only there
    leave from two different countries and cannot share a resolved zone. Hashed
    rather than kept whole, so the key cannot carry the proxy password into a
    log line or a debugger view of the cache.
    """
    cfg = proxy_config or {}
    parts = (cfg.get("server") or "", cfg.get("username") or "", cfg.get("password") or "")
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()


def _zone_from_geo() -> Optional[str]:
    """The zone BROWSER_GEO implies, or None to fall through to the exit IP."""
    tag = config.browser_geo()
    if not tag:
        return None
    with _lock:
        if tag in _geo_zones:
            return _geo_zones[tag]

    region = _region_of(tag)
    zone = _zone_for_region(region) if region else None
    if zone:
        # Announced, not silent: for a country with several zones this is the
        # most populous one rather than a fact, and the reader needs to know
        # which knob corrects it.
        logging.info("BROWSER_GEO=%s puts the browser in %s; set BROWSER_TIMEZONE to override",
                     tag, zone)
    elif region:
        logging.warning("BROWSER_GEO=%s names no country this system has a timezone for; "
                        "deriving the timezone from the exit IP instead", tag)
    else:
        logging.warning("BROWSER_GEO=%s has no country in it, so it cannot set a timezone; "
                        "deriving it from the exit IP instead. Use a tag like 'de-DE'.", tag)
    with _lock:
        _geo_zones[tag] = zone
    return zone


def _region_of(tag: str) -> Optional[str]:
    """The ISO 3166 country in a language tag, or None if it carries none.

    A numeric region ('es-419' for Latin America) is deliberately not one: it
    names a continent-sized area with many zones, so there is nothing to pick.
    """
    parts = tag.split('-')
    if len(parts) < 2:
        return None
    last = parts[-1]
    return last.upper() if len(last) == 2 and last.isalpha() else None


# tzdata orders a country's zones east to west, so a country wide enough to have
# several leads with its eastern edge rather than with its population. That is
# harmless for twenty of the twenty-four multi-zone countries (the US rows lead
# with America/New_York, Mexico with America/Mexico_City), and wrong for these
# four, where the leading zone is a small island or a far-western city on a
# different UTC offset from where nearly everyone lives. Measured against
# zone1970.tab on 2026-08-13; BROWSER_TIMEZONE overrides all of it.
_POPULATION_ZONES = {
    "AU": "Australia/Sydney",   # leads with Lord Howe Island, population ~400
    "BR": "America/Sao_Paulo",  # leads with Fernando de Noronha, population ~3000
    "CA": "America/Toronto",    # leads with St John's, Newfoundland
    "RU": "Europe/Moscow",      # leads with Kaliningrad, the western exclave
}


def _zone_for_region(region: str) -> Optional[str]:
    """A country's principal timezone, from the system's own tzdata table.

    An override only applies when the system agrees the zone exists, so a typo
    here degrades to tzdata's own pick rather than to a zone no browser knows.
    """
    table = _zone_table()
    override = _POPULATION_ZONES.get(region)
    if override and override in _known_zones():
        return override
    return table.get(region)


def _zone_table() -> dict:
    """Country to timezone, parsed once from zone1970.tab.

    Read from tzdata rather than kept as a table here, because a hand-written
    country list is how upstream Camoufox ended up returning wrong zones.
    Column 1 is a comma-separated country list, column 3 the zone name.

    The header promises rows are ordered to put "the most populous timezones
    first, where that does not contradict" geographical sense. Measured, the
    geography half wins for the four countries in _POPULATION_ZONES, so the
    first row is the right pick everywhere except there.
    """
    global _zone_table_cache, _known_zones_cache
    if _zone_table_cache is not None:
        return _zone_table_cache

    table = {}
    for path in _ZONE_TAB_PATHS:
        own, shared = {}, {}
        try:
            with open(path, encoding='utf-8') as handle:
                for line in handle:
                    if line.startswith('#'):
                        continue
                    columns = line.rstrip('\n').split('\t')
                    if len(columns) < 3:
                        continue
                    countries = [c.strip().upper() for c in columns[0].split(',') if c.strip()]
                    if not countries:
                        continue
                    zone = columns[2].strip()
                    # The row's FIRST country is the one it speaks for: the file
                    # header says a shared zone is named after its most populous
                    # city and that country is listed first. Crediting every
                    # country on the row instead put Germany in Europe/Zurich,
                    # because the CH row sorts ahead of the DE one.
                    own.setdefault(countries[0], zone)
                    for code in countries:
                        shared.setdefault(code, zone)
        except OSError:
            continue
        if own or shared:
            table = {**shared, **own}
            break

    if not table:
        logging.warning("no timezone table at %s, so BROWSER_GEO cannot set a timezone",
                        " or ".join(_ZONE_TAB_PATHS))
    _zone_table_cache = table
    return table


def is_known_zone(name: str) -> bool:
    """Whether the system's tzdata knows this zone, by its table or by loading it.

    Public because config validates BROWSER_TIMEZONE with it. An empty table
    (no tzdata on the host) says nothing, so it accepts anything rather than
    rejecting every zone. The table lists only canonical zones, so a name
    tzdata keeps as a link (Europe/Oslo, UTC, US/Eastern) is accepted from the
    system's own zone list, which both browsers accept too.
    """
    zones = _known_zones()
    return not zones or name in zones or name in _linked_zones()


def _linked_zones() -> set:
    """Every zone name tzdata ships, links included.

    available_timezones() rather than trying ZoneInfo(name): that also loads
    the posix/ and right/ copies and posixrules, which no browser accepts.
    localtime and Factory are files there but not places.
    """
    global _linked_zones_cache
    if _linked_zones_cache is None:
        _linked_zones_cache = zoneinfo.available_timezones() - {'localtime', 'Factory'}
    return _linked_zones_cache


def _known_zones() -> set:
    """Every zone name the system's table lists, for validating an override.

    Every row, not the per-country pick: the pick is one of the rows, so
    unioning the two added nothing.
    """
    global _known_zones_cache
    if _known_zones_cache is None:
        _known_zones_cache = _all_zone_names()
    return _known_zones_cache


def _all_zone_names() -> set:
    """Zone names from every row, not just the one picked per country.

    A population override names a zone that is rarely any country's first row,
    so the per-country table alone would reject all four of them.
    """
    names = set()
    for path in _ZONE_TAB_PATHS:
        try:
            with open(path, encoding='utf-8') as handle:
                for line in handle:
                    if line.startswith('#'):
                        continue
                    columns = line.rstrip('\n').split('\t')
                    if len(columns) >= 3:
                        names.add(columns[2].strip())
        except OSError:
            continue
        if names:
            break
    return names


def container_timezone() -> str:
    """The container's own timezone, which is what a browser gets when nothing
    resolves. FlareSolverr documents TZ as the browser's timezone too, so this
    is the behavior a deployer already expects when there is nothing to derive
    a zone from.

    TZ can be a POSIX rule (UTC0, CET-1CEST,...) or a file path, which the C
    library reads but neither browser accepts as a zone name, so anything the
    zone check refuses becomes UTC rather than a launch Playwright rejects."""
    raw = (os.environ.get('TZ', '') or '').strip()
    if not raw:
        return 'UTC'
    if is_known_zone(raw):
        return raw
    if raw not in _rejected_tz:
        _rejected_tz.add(raw)
        logging.warning("TZ=%r is not a timezone name the browsers accept; they use UTC "
                        "when no timezone can be worked out. Use a name like Europe/London.", raw)
    return 'UTC'


# Warn once per bad value: this is read whenever a lookup fails.
_rejected_tz = set()


def _cache_seconds() -> int:
    return max(_MIN_CACHE_SECONDS, config.session_ttl_minutes() * 60)


def extend_lookup_urls() -> None:
    """Put GEO_IP_LOOKUP_URLS in front of invisible_core's own IP-echo services.

    Call once at startup, before the first lookup. The library has no setting
    for this: the lists are a private table, `_NAME_ECHOES` in
    `invisible_core/_geo.py`, one per address family and read at call time, so
    replacing them there reaches Solverr's own lookup and the one the library
    makes on every stealth launch.

    Direct connections only. Behind a proxy the library asks addresses rather
    than names (`_LITERAL_ECHOES`), to see whether the proxy will tunnel to one
    as the browser needs, and a service configured by name cannot answer that.
    """
    urls = config.geo_ip_lookup_urls()
    if not urls:
        return
    try:
        library = importlib.import_module("invisible_core._geo")
        builtin = library._NAME_ECHOES
    except Exception:
        builtin = None
    if not isinstance(builtin, dict):
        # Loud rather than silent: a deployer who set this to keep a service
        # out of the path would otherwise believe it was in effect.
        logging.warning("GEO_IP_LOOKUP_URLS has no effect: this invisible-core has no "
                        "IP-echo list to extend, so its built-in services are used")
        return
    for family, services in builtin.items():
        builtin[family] = tuple(dict.fromkeys(urls + list(services)))
    # Hosts only: a service's URL can carry a token in its path or query.
    logging.info("IP lookup services tried first on a direct connection: %s",
                 ", ".join(urlsplit(u).hostname or "?" for u in urls))


def _load_resolver():
    """A function from a proxy config to its exit's (zone, country), or None if
    the library is unavailable.

    The boundary to the library, kept in one place so a Chrome-only runtime
    missing the stealth stack degrades instead of failing. Not its
    `prepare_session_geo`, which also refuses exits only its own browser cannot
    use, and whose "auto" language is drawn per address from what people in the
    country run, so two addresses in Sweden could answer Swedish and Russian.
    """
    try:
        from invisible_core import measure_exit
        from invisible_core._geo import ip_to_country, ip_to_timezone
        from invisible_core._geoip_db import ensure_geoip_mmdb
    except ModuleNotFoundError as e:
        if e.name == "invisible_core":
            logging.debug("geo resolution unavailable, using the container defaults", exc_info=True)
            return None
        _warn_reshaped()
        return None
    except Exception:
        _warn_reshaped()
        return None

    def look_up(proxy_config):
        # No STUN servers: the UDP answer is only for the stealth browser's
        # WebRTC, and a SOCKS5 relay that drops it costs 11 seconds.
        found = measure_exit(proxy_config, ())
        if not found.seen:
            raise found.seen_error
        database = ensure_geoip_mmdb()
        return ip_to_timezone(found.seen, database), ip_to_country(found.seen, database)
    return look_up


def _warn_reshaped() -> None:
    # Installed but reshaped, which its private layout has been before. Quiet
    # here would put every browser on the container's timezone and en-US with
    # nothing in the log to say why.
    logging.warning("the installed invisible_core has no usable geo resolver, so both "
                    "browsers use TZ and en-US", exc_info=True)


def _from_egress(proxy_config: Optional[dict], pinned_zone: Optional[str] = None,
                 pinned_language: Optional[str] = None) -> tuple:
    """(zone, language) for the egress IP; either is None if it wasn't found.
    A pinned half is handed back as it is, even when the lookup fails.

    Swallows everything on purpose: this is the difference between a browser
    that launches with a slightly wrong timezone and no browser at all. A lookup
    no service answered raises, and a proxy endpoint without a port raises
    before any request is made.
    """
    look_up = _load_resolver()
    if look_up is None:
        return pinned_zone, pinned_language

    try:
        zone, country = look_up(proxy_config)
    except Exception as e:
        # Server only, never the dict, and redacted: a proxy URL can carry its
        # own password in the userinfo, and the library's message quotes back
        # the URL it built from the username and password it was given.
        server = (proxy_config or {}).get("server")
        logging.warning("could not resolve a timezone for %s (%s); using %s",
                        redact.proxy_url(server) if server else "the direct connection",
                        redact.library_error(e, proxy_config),
                        pinned_zone or container_timezone())
        return pinned_zone, pinned_language

    return (pinned_zone or zone or None,
            pinned_language or _COUNTRY_LANGUAGES.get(country, _DEFAULT_LANGUAGE))


def reset_cache() -> None:
    """Drop resolved zones and the parsed timezone table. For tests."""
    global _zone_table_cache, _known_zones_cache, _linked_zones_cache
    with _lock:
        _cache.clear()
        _geo_zones.clear()
        _rejected_tz.clear()
        _zone_table_cache = None
        _known_zones_cache = None
        _linked_zones_cache = None
