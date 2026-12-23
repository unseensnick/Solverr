"""Browser-free tests for the POST form both engines navigate to.

The form is markup built from what the caller sent, so each test parses it the way
the browser does and asks what it would actually submit. Reading the markup as
written instead hides a value that escapes its attribute.

Run: PYTHONPATH=src uv run --no-project python -m unittest test_postform
"""
import unittest
from html.parser import HTMLParser

from postform import FORM_PATH, build_post_html, form_url, is_form_page

URL = "https://example-site.tld/login"


class _Form(HTMLParser):
    """The form as the browser would have it, after parsing."""

    def __init__(self):
        super().__init__()
        self.action = None
        self.fields = {}
        self.scripts = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.action = attrs.get("action")
        elif tag == "input":
            self.fields[attrs.get("name")] = attrs.get("value")
        elif tag == "script":
            self.scripts += 1


def submitted(url: str, post_data: str) -> _Form:
    form = _Form()
    form.feed(build_post_html(url, post_data))
    return form


class ActionAttribute(unittest.TestCase):

    def test_an_ordinary_url_reaches_the_action_unchanged(self):
        self.assertEqual(submitted(URL, "a=1").action, URL)

    def test_a_percent_in_the_url_is_left_alone(self):
        # An already-encoded path: the target expects the %20 to reach it.
        url = "https://example-site.tld/a%20b"
        self.assertEqual(submitted(url, "a=1").action, url)

    def test_a_hash_in_the_url_leaves_the_fields_alone(self):
        self.assertEqual(submitted(URL + "#frag", "a=1").fields, {"a": "1"})

    def test_a_quote_in_the_url_cannot_close_the_attribute(self):
        form = submitted('https://example-site.tld/"><script>alert(1)</script><x y="', "a=1")

        # One script tag, the form's own submit call.
        self.assertEqual(form.scripts, 1)


class FieldEncoding(unittest.TestCase):
    """What the server receives is the value the caller sent, byte for byte."""

    def test_a_percent_sign_arrives_as_the_caller_wrote_it(self):
        # "100%25 off" is what a client sends for the value "100% off".
        self.assertEqual(submitted(URL, "pct=100%25%20off").fields["pct"], "100% off")

    def test_a_hash_arrives_whole(self):
        self.assertEqual(submitted(URL, "frag=a%23b").fields["frag"], "a#b")

    def test_an_ampersand_stays_inside_one_field(self):
        self.assertEqual(submitted(URL, "amp=x%26y").fields["amp"], "x&y")

    def test_a_quote_in_a_value_cannot_close_the_attribute(self):
        self.assertEqual(submitted(URL, 'q=a%22%20onfocus%3Dalert(1)%20x%3D%22').fields["q"],
                         'a" onfocus=alert(1) x="')

    def test_a_quote_in_a_field_name_cannot_close_the_attribute(self):
        form = submitted(URL, 'a%22%20onfocus%3Dalert(1)%20x%3D%22=1')

        self.assertEqual(list(form.fields), ['a" onfocus=alert(1) x="'])

    def test_a_plus_sign_is_a_space(self):
        self.assertEqual(submitted(URL, "q=New+York").fields["q"], "New York")

    def test_an_encoded_plus_sign_stays_one(self):
        self.assertEqual(submitted(URL, "q=1%2B1").fields["q"], "1+1")

    def test_a_plain_value_is_left_readable(self):
        self.assertEqual(submitted(URL, "plain=hello").fields["plain"], "hello")


class FormShape(unittest.TestCase):

    def test_a_field_named_submit_is_kept(self):
        self.assertEqual(submitted(URL, "a=1&submit=Go").fields["submit"], "Go")

    def test_a_field_named_submit_cannot_stop_the_form(self):
        # Such a field replaces form.submit, so the page must not call that.
        self.assertIn("HTMLFormElement.prototype.submit.call(", build_post_html(URL, "submit=Go"))

    def test_a_valueless_field_becomes_an_empty_one(self):
        self.assertEqual(submitted(URL, "flag").fields["flag"], "")


class FormAddress(unittest.TestCase):
    """The form belongs to the site it posts to, so its cookies and origin apply."""

    def test_it_is_on_the_target_s_own_origin(self):
        self.assertEqual(form_url("https://example-site.tld:8443/a/b?c=d#e"),
                         "https://example-site.tld:8443" + FORM_PATH)

    def test_it_leaves_credentials_out(self):
        self.assertEqual(form_url("https://user:pw@example-site.tld/"),
                         "https://example-site.tld" + FORM_PATH)

    def test_it_is_told_apart_from_the_site_s_own_pages(self):
        self.assertEqual([is_form_page(form_url(URL)), is_form_page(URL)], [True, False])


class TextThatHasNoBytes(unittest.TestCase):

    def test_half_a_character_does_not_stop_the_form(self):
        self.assertIn('value="?"', build_post_html(URL, "a=\ud83d"))


if __name__ == "__main__":
    unittest.main()
