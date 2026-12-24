"""Reading official documentation: fetched by the app, never by Claude, and failing closed.

URL rules are enforced before any request, and again on every redirect.
`DocsError` messages are returned to Claude by a tool, so they are in English.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from app.coach.technologies import clean_domain

MAX_URL_CHARS = 500
MAX_PAGE_BYTES = 3_000_000
FETCH_TIMEOUT_S = 20.0  # per httpx phase
FETCH_TOTAL_S = 30.0  # for the whole download: a slow-dripping server cannot stretch it out
MAX_REDIRECTS = 3
MIN_PAGE_CHARS = 200
MAX_LINKS = 400
USER_AGENT = "english-coach-docs-reader"

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
TEXT_TYPES = frozenset({"text/plain", "text/markdown"})
# Tags whose content is not documentation.
SKIPPED_TAGS = frozenset({"script", "style", "noscript", "svg", "template", "nav", "header", "footer", "aside"})
MAIN_TAGS = frozenset({"main", "article"})
BLOCK_TAGS = frozenset({"p", "div", "section", "ul", "ol", "dl", "dt", "dd", "table", "tr", "blockquote", "br",
                        "hr", "figure", "figcaption", "details", "summary", "form", "fieldset"})
HEADING_RE = re.compile(r"h([1-6])\Z")
WHITESPACE_RE = re.compile(r"\s+")


class DocsError(ValueError):
    """A page that could not be read. Its message goes to Claude, so it is in English."""


def _clean_domains(domains: Sequence[str]) -> set[str]:
    """Allowed domains, lowercased and clean (no port, IP, or open hosts), or raise `DocsError`."""
    if isinstance(domains, str):
        raise DocsError("The allowed domains must be a list, not a single string.")
    cleaned: set[str] = set()
    for domain in domains:
        try:
            cleaned.add(clean_domain(domain.lower() if isinstance(domain, str) else domain))
        except ValueError:
            raise DocsError("The list of allowed domains has an entry that is not a clean domain name.") from None
    return cleaned


def allowed_url(url: str, domains: Sequence[str]) -> str:
    """Return the requestable URL (lowercased host, no fragment) or raise `DocsError`.

    Only `https` with a host matching `domains` exactly, without port, userinfo, or IP.
    """
    if not isinstance(url, str) or not url:
        raise DocsError("The address is empty.")
    if len(url) > MAX_URL_CHARS:
        raise DocsError(f"The address is longer than {MAX_URL_CHARS} characters.")
    # Spaces, control characters, and backslashes: parsers treat them inconsistently, so reject them.
    if "\\" in url or any(ord(char) <= 0x20 or ord(char) == 0x7F for char in url):
        raise DocsError("The address has spaces, control characters or a backslash.")
    try:
        parts = urlsplit(url)
        netloc = parts.netloc
    except ValueError:
        raise DocsError("The address is not valid.") from None
    if parts.scheme != "https":
        raise DocsError("Only https addresses are allowed.")
    # A port, userinfo, or IP cannot match any domain in the list.
    allowed = _clean_domains(domains)
    if netloc.lower() not in allowed:
        raise DocsError("The address is not on the allowed documentation domains.")
    return urlunsplit(("https", netloc.lower(), parts.path, parts.query, ""))


def normalize_url(url: str) -> str:
    """URL without fragment or trailing slash (except root). Used only for comparison, never for fetching."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme, parts.netloc.lower(), path, parts.query, ""))


@dataclass(frozen=True)
class FetchResult:
    status: int
    headers: Mapping[str, str]  # with lowercased header names
    body: bytes


Fetch = Callable[[str], FetchResult]


def http_fetch(url: str) -> FetchResult:
    """A GET request without following redirects or using environment proxies, with a bounded body.

    Uses httpx (certifi); certificate verification is never disabled.
    """
    try:
        with httpx.Client(follow_redirects=False, trust_env=False, timeout=FETCH_TIMEOUT_S,
                          headers={"User-Agent": USER_AGENT}) as client:
            with client.stream("GET", url) as response:
                body = bytearray()
                deadline = time.monotonic() + FETCH_TOTAL_S
                for chunk in response.iter_bytes():
                    if time.monotonic() > deadline:
                        raise DocsError("The page took too long to download.")
                    body.extend(chunk)
                    if len(body) > MAX_PAGE_BYTES:
                        raise DocsError("The page is too large.")
                headers = {name.lower(): value for name, value in response.headers.items()}
                return FetchResult(response.status_code, headers, bytes(body))
    except httpx.HTTPError as error:
        raise DocsError(f"The page could not be downloaded ({type(error).__name__}).") from None


@dataclass(frozen=True)
class DocPage:
    url: str  # final URL after redirects
    title: str
    text: str
    links: tuple[str, ...]


class _PageParser(HTMLParser):
    """Collect the title, text (full and `main`/`article`), and links from an HTML document."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.hrefs: list[str] = []
        self.all_tokens: list[tuple[str, object]] = []
        self.main_tokens: list[tuple[str, object]] = []
        self._skip = 0
        self._kept_headers = 0  # <header> inside main/article: keep it (used by Docusaurus for <h1>)
        self._main = 0
        self._in_title = False
        self._in_pre = False
        self._pre: list[str] = []
        self._li_open = 0

    def _emit(self, kind: str, value: object) -> None:
        self.all_tokens.append((kind, value))
        if self._main:
            self.main_tokens.append((kind, value))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":  # links are collected from the entire document, including navigation
            for name, value in attrs:
                if name == "href" and value:
                    self.hrefs.append(value)
        if tag == "title":
            self._in_title = True
        if tag == "header" and self._main and not self._skip:
            self._kept_headers += 1
            return
        if tag in SKIPPED_TAGS:
            self._skip += 1
            return
        if self._skip:
            return
        if tag == "br" and self._in_pre:  # Docusaurus code blocks separate lines with <br>
            self._pre.append("\n")
        elif tag in MAIN_TAGS:
            self._main += 1
        elif tag == "pre":
            self._emit("break", 2)
            self._in_pre = True
            self._pre = []
        elif HEADING_RE.match(tag):
            self._emit("break", 2)
            self._emit("text", "#" * int(tag[1]) + " ")
        elif tag == "li":
            self._emit("break", 1)
            self._emit("text", "- ")
        elif tag == "code" and not self._in_pre:
            self._emit("text", "`")
        elif tag in BLOCK_TAGS:
            self._emit("break", 2)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag == "header" and self._kept_headers and not self._skip:
            self._kept_headers -= 1
            return
        if tag in SKIPPED_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag in MAIN_TAGS:
            # Close after emitting pending content so the break stays inside `main`.
            self._emit("break", 2)
            self._main = max(0, self._main - 1)
        elif tag == "pre" and self._in_pre:
            self._in_pre = False
            code = "".join(self._pre).strip("\n")
            if code.strip():
                self._emit("pre", code)
            self._emit("break", 2)
        elif HEADING_RE.match(tag):
            self._emit("break", 2)
        elif tag == "li":
            self._emit("break", 1)
            self._emit("liend", 0)
        elif tag == "code" and not self._in_pre:
            self._emit("text", "`")
        elif tag in BLOCK_TAGS:
            self._emit("break", 2)

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
            return
        if self._skip:
            return
        if self._in_pre:
            self._pre.append(data)
        else:
            self._emit("text", data)


def _render(tokens: list[tuple[str, object]]) -> str:
    """Join fragments: text collapses whitespace, blocks are separated by a blank line."""
    blocks: list[tuple[int, str]] = []
    current = ""
    lead = 0
    marker = ""  # the "- " marker from an <li> whose text is inside an inner block (<li><p>...</p></li>)

    def flush() -> None:
        nonlocal current, lead, marker
        text = WHITESPACE_RE.sub(" ", current).strip()
        current = ""
        if text == "-":
            marker = "- "
        elif text and text not in ("`", "``"):
            blocks.append((lead, marker + text))
            lead = 0
            marker = ""

    for kind, value in tokens:
        if kind == "text":
            current += str(value)
        elif kind == "liend":
            flush()
            marker = ""
        elif kind == "break":
            flush()
            lead = max(lead, int(value))  # type: ignore[arg-type]
        else:  # "pre": preserve verbatim
            flush()
            marker = ""
            blocks.append((max(lead, 2), f"```\n{value}\n```"))
            lead = 0
    flush()
    out = ""
    for index, (before, text) in enumerate(blocks):
        out += text if index == 0 else "\n" * max(before, 1) + text
    return out


def html_to_page(html: str, base_url: str, domains: Sequence[str]) -> tuple[str, str, tuple[str, ...]]:
    """Extract title, text, and allowed normalized deduplicated links from an HTML string."""
    parser = _PageParser()
    parser.feed(html)
    parser.close()
    text = _render(parser.main_tokens)
    if len(text) < MIN_PAGE_CHARS:
        text = _render(parser.all_tokens)
    links: list[str] = []
    for href in parser.hrefs:
        try:
            link = normalize_url(allowed_url(urljoin(base_url, href), domains))
        except ValueError:
            continue
        if link not in links:
            links.append(link)
        if len(links) >= MAX_LINKS:
            break
    return WHITESPACE_RE.sub(" ", parser.title).strip(), text, tuple(links)


def _decode(body: bytes, content_type: str) -> str:
    match = re.search(r"charset=([\w.-]+)", content_type, re.IGNORECASE)
    try:
        return body.decode(match.group(1) if match else "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def read_page(url: str, domains: Sequence[str], fetch: Fetch = http_fetch) -> DocPage:
    """Read a page: validate the URL, fetch it, and follow redirects that also pass the rules."""
    current = allowed_url(url, domains)
    for hops in range(MAX_REDIRECTS + 1):
        result = fetch(current)
        if result.status not in REDIRECT_STATUSES:
            break
        if hops == MAX_REDIRECTS:
            raise DocsError("Too many redirects.")
        location = result.headers.get("location")
        if not location:
            raise DocsError("The page redirects without saying where.")
        try:
            current = allowed_url(urljoin(current, location), domains)
        except DocsError:
            raise DocsError("The page redirects outside the allowed documentation domains.") from None
    if result.status != 200:
        raise DocsError(f"The page answered with status {result.status}.")
    content_type = result.headers.get("content-type", "")
    kind = content_type.split(";")[0].strip().lower()
    if kind not in HTML_TYPES and kind not in TEXT_TYPES:
        raise DocsError(f"The page is not text or HTML ({kind or 'unknown type'}).")
    body = _decode(result.body, content_type)
    if kind in HTML_TYPES:
        title, text, links = html_to_page(body, current, domains)
    else:
        title, text, links = "", body.strip(), ()
    if len(text) < MIN_PAGE_CHARS:
        raise DocsError("The page has almost no text: it probably does not exist.")
    return DocPage(current, title, text, links)
