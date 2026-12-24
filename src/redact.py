"""Keep credentials out of the logs.

The controller logs whole /v1 requests and responses, a habit inherited from FlareSolverr, and
the Chrome launch logs the proxy URL. These helpers keep those lines useful (the command, the URL,
which cookies, headers and form fields there were) while replacing the values that work as
credentials: a proxy password, cookie values, Cookie and Set-Cookie headers, form field values,
and the Turnstile token.
"""
import logging
import re
from urllib.parse import quote, urlsplit, urlunsplit

REDACTED = "<redacted>"

_URL_IN_TEXT = re.compile(r"(https?://)(?:[^/\s?#@]*@)?([^/\s?#]+)\S*")
_LOGIN_IN_TEXT = re.compile(r"(https?://)[^/\s?#@]*@")
_PATH_IN_TEXT = re.compile(r"(with url: )\S+")

_SECRET_KEYS = {"password", "turnstile_token"}
_SECRET_HEADER = re.compile("auth|cookie|jwt|key|password|secret|session|token", re.IGNORECASE)
# What a cookie says about itself, besides its value.
_COOKIE_ATTRIBUTES = {"name", "domain", "path", "url", "expires", "expiry", "secure", "httpOnly",
                      "sameSite", "size", "session"}
_FIELD_NAME = re.compile(r"[\w.\-\[\]%+$:]*")


def silence_libraries():
    """Stop the libraries that log credentials whatever the log level is.

    httpx writes the whole URL at INFO, where a paid CAPTCHA service takes its
    key, and websockets writes every DevTools message at DEBUG, a POST's form
    included.
    """
    for name in ("httpx", "httpcore", "websockets"):
        logging.getLogger(name).setLevel(logging.WARNING)


def url(value):
    """`value` with the login in it replaced, down to the username when that has a password."""
    if not isinstance(value, str):
        return REDACTED if value else value
    try:
        parts = urlsplit(value)
        # A password with a "/" in it leaves the part before that as the port,
        # and reading a port that is not a number raises.
        _ = parts.port
    except ValueError:
        # A URL that will not parse may still carry a password, so it is the one
        # case where the whole value has to go rather than come back as it was.
        return REDACTED
    if "@" not in parts.netloc:
        return value
    userinfo, _, hostport = parts.netloc.rpartition("@")
    # Alone, a username is the credential: a token, or a proxy provider's key.
    login = "%s:%s" % (userinfo.split(":", 1)[0], REDACTED) if parts.password else REDACTED
    return urlunsplit(parts._replace(netloc="%s@%s" % (login, hostport)))


def browser_error(error):
    """A Playwright exception's message, without its call log or the login of a URL it quotes."""
    return _LOGIN_IN_TEXT.sub(r"\1", str(error).split("\nCall log:", 1)[0])


def proxy_url(value):
    """A proxy URL for a log line, with anything credential-shaped gone.

    Stricter than `url`, because this field's userinfo is the credential. A
    password carrying a "/", "?" or "#" ends urlsplit's authority early and a
    URL with no scheme has no authority at all, so the parse reports no password
    where there plainly is one, and `url` then hands the value back whole.
    Anything still shaped like userinfo after that goes whole rather than partly.
    """
    if not isinstance(value, str) or not value:
        return value
    replaced = url(value)
    if replaced != value:
        return replaced
    try:
        parts = urlsplit(value if "://" in value else "//" + value)
        # Reading the port raises for "host:port:user:password".
        _ = parts.port
    except ValueError:
        return REDACTED
    extra = "@" in value or parts.path.strip("/") or parts.query or parts.fragment
    return REDACTED if extra else value


def _proxy(value):
    """The `proxy` field, whatever shape it arrived in.

    The one field whose whole purpose is to carry a credential, so a shape this
    does not recognise is replaced rather than walked: the request is logged
    before anything type-checks it, and a URL inside a list or a nested object
    reached the log intact.
    """
    if isinstance(value, str):
        return proxy_url(value)
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key == "url" and isinstance(item, str):
                out[key] = proxy_url(item)
            elif key == "username" and isinstance(item, str) and value.get("password"):
                out[key] = item
            else:
                out[key] = REDACTED if item else item
        return out
    if value in (None, "", [], {}):
        return value
    return REDACTED


def proxy_text(value, proxy_config):
    """Text we did not write (a library's exception message) with a proxy's
    credentials taken out.

    An egress lookup that fails quotes back the URL it built, which is the
    configured server with the username and password spliced in, so the message
    carries both even when the configured server does not.
    """
    if not isinstance(value, str) or not proxy_config:
        return value
    server = proxy_config.get("server")
    password = proxy_config.get("password")
    secrets = [password, _password_in(server)]
    if isinstance(password, str) and password:
        # invisible_core builds its URL with quote(password, safe=''), so the
        # message carries the encoded form, which a literal replace would miss.
        secrets += [quote(password, safe=""), quote(password)]
    for secret in secrets:
        if secret:
            value = value.replace(secret, REDACTED)
    if isinstance(server, str) and server:
        value = value.replace(server, url(server))
    return value


def service_urls(value):
    """Text naming lookup services, with each URL cut down to its host.

    A GEO_IP_LOOKUP_URLS entry can carry a token in its userinfo, path or query,
    and a failed lookup lists every service it tried in full. requests also
    quotes the path alone ("with url: /ip?token=...").
    """
    return _PATH_IN_TEXT.sub(r"\1" + REDACTED, _URL_IN_TEXT.sub(r"\1\2", value))


def library_error(error, proxy_config):
    """An invisible_core exception's message, safe for a log line or a /v1 reply."""
    return service_urls(proxy_text(str(error), proxy_config))


def _password_in(value):
    """The password in a URL's userinfo, or None."""
    if not isinstance(value, str):
        return None
    try:
        return urlsplit(value).password
    except ValueError:
        return None


def form(value):
    """A urlencoded body with every field name kept and every value replaced; anything else goes whole."""
    if not isinstance(value, str) or not value:
        return value
    names = [pair.partition("=") for pair in value.split("&")]
    if not all(separator and _FIELD_NAME.fullmatch(name) for name, separator, _value in names):
        # Not a form, JSON say, so a value can sit anywhere in it.
        return REDACTED
    if len(names) == 1 and not names[0][2].strip("="):
        # Padded base64 reads as a field with no value.
        return REDACTED
    return "&".join(name + "=" + REDACTED for name, _separator, _value in names)


def _describes_cookie(key, value):
    # "session" is a flag here, and also what many sites call their login cookie.
    return key in _COOKIE_ATTRIBUTES and not isinstance(value, (dict, list)) and (
        key != "session" or isinstance(value, bool))


def _cookies(value):
    """Cookie values gone, whatever shape the client sent them in."""
    if isinstance(value, list):
        return [{k: v if _describes_cookie(k, v) else REDACTED for k, v in c.items()}
                if isinstance(c, dict) else REDACTED for c in value]
    if isinstance(value, dict):
        return {k: REDACTED for k in value}
    if isinstance(value, str):
        return REDACTED
    return value


def _headers(value):
    """Header values that work as credentials gone; an unknown shape goes whole.

    The field is deprecated and never read, so there is nothing to lose by
    replacing an unexpected shape outright, and an Authorization value can sit
    anywhere inside one.
    """
    if isinstance(value, dict):
        return {k: REDACTED if _SECRET_HEADER.search(str(k)) else v
                for k, v in value.items()}
    if value in (None, "", [], {}):
        return value
    return REDACTED


def _post_data(value):
    """Form values gone, whether the body came as a string or as an object."""
    if isinstance(value, str):
        return form(value)
    if isinstance(value, dict):
        return {k: REDACTED for k in value}
    if isinstance(value, list):
        return REDACTED
    return value


def body(obj):
    """A copy of a logged /v1 request or response dict, credential values replaced.

    This runs before the request boundary has type-checked anything, so every
    field can arrive in a shape the validator is about to refuse. Each rule below
    therefore says what to do with the shapes it does not expect, rather than
    letting them through: the value is logged either way, and only then refused.
    """
    if isinstance(obj, list):
        return [body(item) for item in obj]
    if not isinstance(obj, dict):
        return obj
    out = {}
    for key, value in obj.items():
        if key in _SECRET_KEYS and value:
            out[key] = REDACTED
        elif key == "cookies":
            out[key] = _cookies(value)
        elif key == "headers":
            out[key] = _headers(value)
        elif key == "postData":
            out[key] = _post_data(value)
        elif key == "proxy":
            out[key] = _proxy(value)
        elif key == "url":
            out[key] = url(value)
        else:
            out[key] = body(value)
    return out


def request(obj, known):
    """`body` for a request: a parameter not in `known` shows its name only, since a
    misspelled one (`cookie`, `proxyUrl`) carries what the real one would."""
    return body({key: value if key in known else REDACTED for key, value in obj.items()})


def response(obj, keep_page):
    """`body` for a response, with the screenshot cut down to its size, and the page
    too unless `keep_page` (LOG_HTML): a debug log gets shared, and a page can be
    one somebody was logged in to."""
    solution = obj.get("solution")
    if isinstance(solution, dict):
        drop = {"screenshot"} if keep_page else {"screenshot", "response"}
        solution = {k: "<%d characters>" % len(v) if k in drop and isinstance(v, str) else v
                    for k, v in solution.items()}
        obj = {**obj, "solution": solution}
    return body(obj)
