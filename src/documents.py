"""What a client gets when the site answers with something that is not a page.

A browser does not hand such an answer back as it was sent. It saves it as a
file, or shows it inside a page of its own making, and that page is what a read
of the screen returns. Which of the two happens differs between the browsers, so
what a client gets is decided here from the document, for both engines:

- An XML document, a feed above all, is returned as its own text. It is text
  already, and Base64 would be one more thing for a feed reader to undo.
- Any other file the browser saved is returned as Base64 with its content type.

JSON and plain text stay inside the page the browser shows them in, because that
is what FlareSolverr returns and its clients unwrap it.
"""
import base64
import codecs
import re
from typing import Optional, Tuple

# A file is Base64-encoded on top of the raw bytes and copied again by the JSON
# response, so cap what is pulled into memory.
MAX_FILE_BYTES = 32 * 1024 * 1024

# Pages and pictures written in XML. Browsers show these as what they are.
_SHOWN_XML = ("application/xhtml+xml", "image/svg+xml")
_XML_STARTS = ("<?xml", "<rss", "<feed", "<rdf:rdf")
_DECLARED_ENCODING = re.compile(r"\A(\s*<\?xml[^>]{0,200}?encoding\s*=\s*[\"'])([\w.:-]+)", re.A)
# The encodings the web uses. The name comes from the site, and Python has others
# that take minutes over a few megabytes (punycode, measured).
_ENCODINGS = re.compile(r"(us-)?ascii|utf-?8|utf-?16([bl]e)?|iso-?8859-\d+|latin-?1"
                        r"|windows-(125\d|874)|cp125\d|koi8-[ru]|shift[_-]jis|euc-(jp|kr)"
                        r"|iso-2022-jp|gb2312|gbk|gb18030|big5", re.I | re.A)
_MEDIA_TYPE = re.compile(r"[\w.+-]+/[\w.+-]+", re.A)
_BOMS = ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"),
         (codecs.BOM_UTF16_BE, "utf-16"))


def media_type(content_type: Optional[str]) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def may_be_xml(content_type: Optional[str]) -> bool:
    """Whether the document is worth reading to tell if it is XML.

    Chrome reports a feed as text/plain, whatever type the site gave it.
    """
    kind = media_type(content_type)
    return kind == "text/plain" or kind.endswith(("/xml", "+xml")) and kind not in _SHOWN_XML


def is_xml(content_type: Optional[str], text: str) -> bool:
    if not may_be_xml(content_type):
        return False
    return media_type(content_type) != "text/plain" \
        or text.lstrip("\ufeff \t\r\n")[:8].lower().startswith(_XML_STARTS)


def _charset(content_type: Optional[str]) -> Optional[str]:
    named = re.search(r"charset\s*=\s*[\"']?([\w.:-]+)", content_type or "", re.I | re.A)
    return named.group(1) if named and _ENCODINGS.fullmatch(named.group(1)) else None


def decode(data: bytes, content_type: Optional[str]) -> str:
    """The text of an XML document, in the encoding it says it is in."""
    declared = _DECLARED_ENCODING.match(data[:200].decode("latin-1"))
    encoding = _charset(content_type) or "utf-8"
    if not _charset(content_type) and declared and _ENCODINGS.fullmatch(declared.group(2)):
        encoding = declared.group(2)
    for bom, its_encoding in _BOMS:
        if data.startswith(bom):
            encoding = its_encoding
    try:
        return data.decode(encoding, "replace")
    except LookupError:
        return data.decode("utf-8", "replace")


def encode_xml(text: str) -> bytes:
    """An XML document as UTF-8, saying so: a parser believes what it declares."""
    return _DECLARED_ENCODING.sub(r"\1utf-8", text, count=1).encode("utf-8", "replace")


def from_file(data: bytes, content_type: Optional[str]) -> Tuple[str, Optional[str]]:
    """(response, contentType) for a file the browser saved."""
    kind = media_type(content_type)
    if may_be_xml(content_type):
        text = decode(data, content_type)
        if is_xml(content_type, text):
            return text, None
    if kind == "text/html" or not _MEDIA_TYPE.fullmatch(kind):
        # A client reads a missing type, or text/html, as a page.
        kind = "application/octet-stream"
    elif kind.startswith("text/") and _charset(content_type):
        kind += "; charset=" + _charset(content_type)
    return base64.b64encode(data).decode("ascii"), kind
