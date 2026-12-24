import httpx
import pytest

from app.classes.docs import (
    MAX_PAGE_BYTES,
    MIN_PAGE_CHARS,
    USER_AGENT,
    DocsError,
    FetchResult,
    allowed_url,
    html_to_page,
    http_fetch,
    normalize_url,
    read_page,
)
from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies

DOMAINS = ("docs.nestjs.com", "docs.bullmq.io")
BODY = "A guard decides whether a request is handled. " * 10
PAGE = ("<html><head><title>Guards | NestJS</title><style>p{}</style></head><body>"
        "<nav><a href='/pipes'>Pipes</a></nav><main><h1>Guards</h1><p>" + BODY + "</p>"
        "<pre><code>@Injectable()\nexport class RolesGuard {}</code></pre>"
        "<a href='https://docs.bullmq.io/guide/queues/#top'>q</a><a href='https://evil.test/x'>x</a>"
        "<script>alert(1)</script></main></body></html>")


def html(body=PAGE, status=200, **headers):
    return FetchResult(status, {"content-type": "text/html; charset=utf-8", **headers}, body.encode())


def fetcher(pages):
    """A fake `fetch`: returns the page for each URL and records requested URLs in `fetch.calls`."""
    def fetch(url):
        fetch.calls.append(url)
        return pages[url]
    fetch.calls = []
    return fetch


@pytest.mark.parametrize("url", [
    "http://docs.nestjs.com/guards", "https://evil.test/", "https://docs.nestjs.com.evil.test/",
    "https://sub.docs.nestjs.com/", "https://user@docs.nestjs.com/", "https://docs.nestjs.com:8443/",
    "https://127.0.0.1/", "docs.nestjs.com/guards", "file:///c:/x", "https://docs.nestjs.com/" + "a" * 500,
    "https://docs.nestjs.com:/guards", "https://docs.nestjs.com:99999/", "https://docs.nestjs.com:abc/",
    "https:///guards", "https://", "https://docs.nestjs.com\\@evil.test/", "https://evil.test\\.docs.nestjs.com/",
    "https://docs.nestjs.com/guards\n", " https://docs.nestjs.com/guards", "https://docs.nestjs.com/a b",
    "https://docs.nestjs.com/a\tb", "https://docs.nestjs.com/a\x00b", "https://docs.nestjs.com./",
    "https://[::1]/", "https://docs.nestjs.com@evil.test/", "https://evil.test#@docs.nestjs.com/",
    "https://evil.test?@docs.nestjs.com/", "", "//docs.nestjs.com/guards", "javascript:alert(1)",
])
def test_urls_outside_the_rules_are_refused(url):
    with pytest.raises(DocsError):
        allowed_url(url, DOMAINS)


def test_allowed_url_keeps_the_path_and_normalize_url_drops_the_last_slash():
    assert allowed_url("https://DOCS.nestjs.com/guards/#intro", DOMAINS) == "https://docs.nestjs.com/guards/"
    assert allowed_url("https://docs.nestjs.com/a?b=1#c", DOMAINS) == "https://docs.nestjs.com/a?b=1"
    assert normalize_url("https://DOCS.nestjs.com/guards/#intro") == "https://docs.nestjs.com/guards"
    assert normalize_url("https://docs.nestjs.com/") == "https://docs.nestjs.com/"
    assert normalize_url("https://docs.nestjs.com/a?b=1#c") == "https://docs.nestjs.com/a?b=1"


def test_domains_are_compared_lowercased():
    assert allowed_url("https://docs.nestjs.com/x", ("DOCS.nestjs.com",)) == "https://docs.nestjs.com/x"


def test_read_page_gives_title_text_code_and_inside_links():
    page = read_page("https://docs.nestjs.com/guards", DOMAINS, fetcher({"https://docs.nestjs.com/guards": html()}))
    assert page.title == "Guards | NestJS" and "# Guards" in page.text
    assert "```\n@Injectable()\nexport class RolesGuard {}\n```" in page.text
    assert "Pipes" not in page.text and "alert" not in page.text and "p{}" not in page.text
    assert page.links == ("https://docs.nestjs.com/pipes", "https://docs.bullmq.io/guide/queues")


def test_redirect_inside_the_list_is_followed_and_reported():
    fetch = fetcher({"https://docs.bullmq.io/guide/queues": FetchResult(301, {"location": "/guide/queues/"}, b""),
                     "https://docs.bullmq.io/guide/queues/": html()})
    page = read_page("https://docs.bullmq.io/guide/queues", DOMAINS, fetch)
    assert page.url == "https://docs.bullmq.io/guide/queues/"
    assert fetch.calls == ["https://docs.bullmq.io/guide/queues", "https://docs.bullmq.io/guide/queues/"]


def test_redirect_to_another_domain_is_refused():
    fetch = fetcher({"https://docs.nestjs.com/a": FetchResult(302, {"location": "https://evil.test/x"}, b"")})
    with pytest.raises(DocsError, match="redirect"):
        read_page("https://docs.nestjs.com/a", DOMAINS, fetch)
    assert fetch.calls == ["https://docs.nestjs.com/a"]  # the target was never requested


def test_redirect_without_location_is_refused():
    fetch = fetcher({"https://docs.nestjs.com/a": FetchResult(302, {}, b"")})
    with pytest.raises(DocsError, match="redirect"):
        read_page("https://docs.nestjs.com/a", DOMAINS, fetch)


def test_too_many_redirects_fail():
    pages = {f"https://docs.nestjs.com/r{i}": FetchResult(302, {"location": f"/r{i + 1}"}, b"") for i in range(6)}
    fetch = fetcher(pages)
    with pytest.raises(DocsError, match="redirect"):
        read_page("https://docs.nestjs.com/r0", DOMAINS, fetch)
    assert len(fetch.calls) == 4  # the initial request and three hops; the fourth hop is not followed


def test_a_page_with_almost_no_text_is_refused():
    shell = "<html><head><title>Documentation | NestJS</title></head><body><script>app()</script></body></html>"
    with pytest.raises(DocsError, match="almost no text"):
        read_page("https://docs.nestjs.com/nope", DOMAINS, fetcher({"https://docs.nestjs.com/nope": html(shell)}))


@pytest.mark.parametrize("result", [
    FetchResult(404, {"content-type": "text/html"}, b"<html></html>"),
    FetchResult(500, {"content-type": "text/html"}, b"<html></html>"),
    FetchResult(200, {"content-type": "image/png"}, b"\x89PNG"),
    FetchResult(200, {}, b"hello"),
])
def test_error_status_and_other_content_types_are_refused(result):
    with pytest.raises(DocsError):
        read_page("https://docs.nestjs.com/a", DOMAINS, fetcher({"https://docs.nestjs.com/a": result}))


def test_without_main_the_whole_body_is_read():
    body = "<html><body><div><h2>Intro</h2><p>" + BODY + "</p><ul><li>one</li><li>two</li></ul></div></body></html>"
    _, text, _ = html_to_page(body, "https://docs.nestjs.com/x", DOMAINS)
    assert "## Intro" in text and "A guard decides" in text
    assert "- one\n- two" in text


def test_a_short_main_falls_back_to_the_body():
    body = "<html><body><main><p>tiny</p></main><div><p>" + BODY + "</p></div></body></html>"
    _, text, _ = html_to_page(body, "https://docs.nestjs.com/x", DOMAINS)
    assert "tiny" in text and "A guard decides" in text


def test_main_only_text_is_used_when_long_enough():
    body = "<html><body><div><p>outside</p></div><article><p>" + BODY + "</p></article></body></html>"
    _, text, _ = html_to_page(body, "https://docs.nestjs.com/x", DOMAINS)
    assert "outside" not in text and "A guard decides" in text


def test_inline_code_gets_backticks_and_blocks_are_separated_by_a_blank_line():
    body = "<html><body><p>Use <code>@Get()</code> here.</p><p>Second.</p>" + "<p>" + BODY + "</p></body></html>"
    _, text, _ = html_to_page(body, "https://docs.nestjs.com/x", DOMAINS)
    assert text.startswith("Use `@Get()` here.\n\nSecond.\n\n")


def test_plain_text_and_markdown_pages_are_returned_as_they_are():
    md = "# Title\n\n" + BODY
    for ctype in ("text/plain", "text/markdown; charset=utf-8"):
        fetch = fetcher({"https://docs.nestjs.com/a.md": FetchResult(200, {"content-type": ctype}, md.encode())})
        page = read_page("https://docs.nestjs.com/a.md", DOMAINS, fetch)
        assert page.text == md.strip() and page.links == ()


def test_br_inside_pre_keeps_the_code_lines_apart():
    body = ("<html><body><p>" + BODY + "</p><pre><code><span>npm i @nestjs/core<br></span>"
            "<span>npm i rxjs<br></span></code></pre></body></html>")
    _, text, _ = html_to_page(body, "https://docs.nestjs.com/x", DOMAINS)
    assert "```\nnpm i @nestjs/core\nnpm i rxjs\n```" in text


def test_list_items_with_inner_blocks_keep_their_marker():
    body = ("<html><body><p>" + BODY + "</p><ul><li><p>one</p></li><li><p>two</p></li><li></li></ul>"
            "<p>after</p></body></html>")
    _, text, _ = html_to_page(body, "https://docs.nestjs.com/x", DOMAINS)
    assert "- one\n\n- two" in text
    assert text.endswith("after") and "- after" not in text


# --- http_fetch, using a fake httpx transport (no internet) -----------------------------------------------------

@pytest.fixture
def transport(monkeypatch):
    """Configures `httpx.Client` to use a MockTransport with the given `handler`; records requests in `requests`."""
    real_client = httpx.Client
    state = {"handler": None, "requests": []}

    def handle(request: httpx.Request) -> httpx.Response:
        state["requests"].append(request)
        return state["handler"](request)

    def client(**kwargs):
        return real_client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    return state


def test_http_fetch_never_follows_a_redirect_by_itself(transport):
    transport["handler"] = lambda request: (
        httpx.Response(302, headers={"Location": "https://docs.nestjs.com/b"}) if request.url.path == "/a"
        else httpx.Response(200, text="followed"))
    result = http_fetch("https://docs.nestjs.com/a")
    assert result.status == 302 and result.headers["location"] == "https://docs.nestjs.com/b"
    assert [str(r.url) for r in transport["requests"]] == ["https://docs.nestjs.com/a"]  # /b was never requested


def test_http_fetch_sends_its_user_agent_and_returns_the_body(transport):
    transport["handler"] = lambda request: httpx.Response(200, headers={"Content-Type": "text/html"}, content=b"<p>ok")
    result = http_fetch("https://docs.nestjs.com/a")
    assert (result.status, result.headers["content-type"], result.body) == (200, "text/html", b"<p>ok")
    assert transport["requests"][0].headers["user-agent"] == USER_AGENT


def test_http_fetch_turns_a_network_error_into_a_docs_error(transport):
    def broken(request):
        raise httpx.ConnectError("no route", request=request)
    transport["handler"] = broken
    with pytest.raises(DocsError, match=r"could not be downloaded \(ConnectError\)"):
        http_fetch("https://docs.nestjs.com/a")


def test_http_fetch_cuts_a_body_over_the_limit(transport):
    transport["handler"] = lambda request: httpx.Response(200, content=b"x" * MAX_PAGE_BYTES)
    assert len(http_fetch("https://docs.nestjs.com/a").body) == MAX_PAGE_BYTES  # right at the limit, kept intact
    transport["handler"] = lambda request: httpx.Response(200, content=b"x" * (MAX_PAGE_BYTES + 1))
    with pytest.raises(DocsError, match="too large"):
        http_fetch("https://docs.nestjs.com/a")


@pytest.mark.parametrize("domains", [
    ("127.0.0.1",), ("docs.nestjs.com:8443",), "docs.nestjs.com", ("github.com",), ("localhost",), ("user@docs.nestjs.com",),
    (None,),
])
def test_dirty_domain_lists_are_refused(domains):
    for url in ("https://127.0.0.1/", "https://docs.nestjs.com:8443/", "https://d/", "https://github.com/x",
                "https://docs.nestjs.com/"):
        with pytest.raises(DocsError):
            allowed_url(url, domains)


@pytest.mark.network
def test_every_docs_domain_serves_its_home_page():
    for tech in load_technologies(TECHNOLOGIES_PATH).values():
        for domain in tech.doc_domains:
            assert len(read_page(f"https://{domain}/", tech.doc_domains).text) >= MIN_PAGE_CHARS


@pytest.mark.network
def test_real_guards_page_and_a_missing_one():
    assert "CanActivate" in read_page("https://docs.nestjs.com/guards", ("docs.nestjs.com",)).text
    with pytest.raises(DocsError):
        read_page("https://docs.nestjs.com/no-such-page-xyz", ("docs.nestjs.com",))


def test_a_header_inside_the_article_keeps_its_title():
    page = ("<html><body><header><h1>Site banner</h1></header><nav>menu</nav><article><header><h1>Relations</h1>"
            "</header><p>" + BODY + "</p></article><footer>foot</footer></body></html>")
    _title, text, _links = html_to_page(page, "https://docs.nestjs.com/x", DOMAINS)
    assert text.startswith("# Relations") and "Site banner" not in text
    # Closing the preserved <header> does not decrement a skip depth: content after a skipped nav stays skipped.
    page = ("<html><body><main><header><h1>Title</h1></header><nav><p>skip me</p></nav><p>" + BODY +
            "</p><aside>skip too</aside></main></body></html>")
    _title, text, _links = html_to_page(page, "https://docs.nestjs.com/x", DOMAINS)
    assert "# Title" in text and "skip me" not in text and "skip too" not in text


def test_a_slow_download_is_cut(monkeypatch):
    from app.classes import docs

    now = [0.0]

    def monotonic():
        now[0] += 40.0  # each chunk takes 40 s
        return now[0]

    class Response:
        status_code = 200
        headers = {"content-type": "text/html"}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def iter_bytes(self):
            yield from (b"x" * 10 for _ in range(5))

    class Client:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def stream(self, method, url):
            return Response()

    monkeypatch.setattr(docs.httpx, "Client", Client)
    monkeypatch.setattr(docs.time, "monotonic", monotonic)
    with pytest.raises(DocsError, match="took too long"):
        http_fetch("https://docs.nestjs.com/guards")
