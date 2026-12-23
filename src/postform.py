"""The auto-submitting form that turns a `request.post` into a page load.

Shared by both engines so a `request.post` behaves identically whether solved by
Chrome/Selenium or Camoufox/Playwright. Ported from FlareSolverr's original
`_post_request`, which loaded the form from a `data:` URL.

**The browser is given the form as a page of the site it posts to.** Each engine
answers the request for `form_url` itself rather than fetching it from the site.
A form on a `data:` page belongs to no site: it sent `Origin: null` and left out
every SameSite cookie, the login a session holds among them.
"""
import secrets
from html import escape
from urllib.parse import parse_qsl, quote, urlsplit

FORM_CONTENT_TYPE = "text/html; charset=utf-8"
# Not guessable, so that no site has a page there or redirects to it: the browser
# would be given the form again, and submit it again.
FORM_PATH = "/solverr-form-" + secrets.token_hex(8)


def form_url(url: str) -> str:
    """The address the form for `url` is served from, on the same origin."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}{FORM_PATH}"


def is_form_page(url: str) -> bool:
    """Whether `url` is the form itself rather than anything the site served."""
    return url.startswith("data:") or urlsplit(url).path == FORM_PATH


def is_https_upgrade(source: str, target: str) -> bool:
    """Whether a redirect only repeats the address over https."""
    return source.startswith("http://") and target == "https://" + source[len("http://"):]


def data_form_url(url: str, post_data: str) -> str:
    """The form as a page of its own, for a browser that cannot be given one."""
    return "data:text/html;charset=utf-8," + quote(build_post_html(url, post_data))


def require_an_answer(method: str, url: str) -> None:
    """Fail when a submitted form is still the page being shown.

    A 204 or a download answers without a page, which leaves the browser on the
    form, and the form would be returned as the site's page.
    """
    if method == "POST" and is_form_page(url):
        raise Exception("The site answered the POST without a page")


def build_post_html(url: str, post_data: str) -> str:
    # JSON can carry half a surrogate pair, which has no UTF-8 form to send.
    post_data = (post_data or "").encode("utf-8", "replace").decode("utf-8")
    # Hidden rather than text: a text input drops the line breaks in its value.
    fields = "".join(
        f'<input type="hidden" name="{escape(name)}" value="{escape(value)}">'
        for name, value in parse_qsl(post_data.removeprefix("?"), keep_blank_values=True))
    # The referrer policy keeps the made-up path out of the Referer. submit() is
    # taken from the prototype because a field named "submit" replaces the form's.
    return f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><meta name="referrer" content="strict-origin"></head>
<body>
<form id="hackForm" action="{escape(url)}" method="POST">{fields}</form>
<script>HTMLFormElement.prototype.submit.call(document.getElementById('hackForm'));</script>
</body>
</html>"""
