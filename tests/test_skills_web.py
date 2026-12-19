"""The web skills, with an injected opener: no browser or mail app is ever started."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from voxling.skills import web
from voxling.skills.base import REGISTRY, SkillContext


@pytest.fixture
def opened(monkeypatch) -> list[str]:
    calls: list[str] = []

    def fake_open(url):
        calls.append(url)
        return True, "Opened"

    monkeypatch.setattr(web, "OPENER", fake_open)
    return calls


@pytest.fixture(autouse=True)
def no_real_opener(monkeypatch, request):
    if "opened" not in request.fixturenames:
        monkeypatch.setattr(web, "OPENER", lambda url: pytest.fail("a test tried to open " + url))


@pytest.fixture
def ctx() -> SkillContext:
    return SkillContext(settings=SimpleNamespace())


def run(name: str, args: dict, ctx: SkillContext):
    return asyncio.run(REGISTRY[name].run(args, ctx))


def test_skills_are_registered():
    for name in ("web.open", "web.search", "web.email", "web.calendar"):
        skill = REGISTRY[name]
        assert skill.group == "web" and skill.summary
        assert skill.describe({"url": "x", "query": "q", "to": ["a@b.co"], "subject": "s"}).endswith(".")


@pytest.mark.parametrize("url", ["https://example.com:99999/", "https://example.com:bad/", "https://[abc"])
def test_malformed_address_never_launches_browser(url, ctx, opened):
    result = run("web.open", {"url": url}, ctx)
    assert not result.ok and "complete web address" in result.error and not opened


# --------------------------------------------------------------------------- web.open


@pytest.mark.parametrize("raw, url", [
    ("https://example.com/a?b=c", "https://example.com/a?b=c"),
    ("http://example.com", "http://example.com"),
    ("example.com", "https://example.com"),
    ("www.bbc.co.uk/news", "https://www.bbc.co.uk/news"),
    ("localhost:3000", "http://localhost:3000"),
    ("127.0.0.1:8080/x", "http://127.0.0.1:8080/x"),
    ("  <https://example.com>  ", "https://example.com"),
])
def test_normalize_url(raw, url):
    assert web.normalize_url(raw) == url


@pytest.mark.parametrize("raw", ["javascript:alert(1)", "file:///C:/Windows/win.ini", "ms-settings:privacy",
                                 "mailto:a@b.co", "vbscript:x", "data:text/html,hi", "ftp://example.com",
                                 "search-ms:query=x", "http:example.com", "not a url", "hello", "",
                                 "https://user:pass@example.com", "C:\\Windows\\notepad.exe"])
def test_only_http_and_https_are_opened(ctx, raw):
    verdict = REGISTRY["web.open"].risk({"url": raw}, ctx)
    assert verdict.level == "deny" and verdict.reason, raw
    with pytest.raises(web.Refused):
        web.normalize_url(raw)


def test_open(ctx, opened):
    assert REGISTRY["web.open"].risk({"url": "example.com"}, ctx).level == "safe"
    result = run("web.open", {"url": "example.com/page"}, ctx)
    assert result.ok and opened == ["https://example.com/page"] and "example.com" in result.summary
    refused = run("web.open", {"url": "javascript:alert(1)"}, ctx)
    assert not refused.ok and "http or https" in refused.error and len(opened) == 1


def test_program_downloads_ask_first(ctx):
    verdict = REGISTRY["web.open"].risk({"url": "https://example.com/setup.exe"}, ctx)
    assert (verdict.level, verdict.kind) == ("confirm", "install")


def test_open_failure_is_plain(ctx, monkeypatch):
    monkeypatch.setattr(web, "OPENER", lambda url: (False, "Windows has no app set up to open it"))
    result = run("web.open", {"url": "https://example.com"}, ctx)
    assert not result.ok and result.error == "Could not open the page: Windows has no app set up to open it"


# --------------------------------------------------------------------------- web.search


@pytest.mark.parametrize("site, host", [
    ("web", "www.google.com"), ("images", "www.google.com"), ("news", "news.google.com"),
    ("youtube", "www.youtube.com"), ("maps", "www.google.com"), ("wikipedia", "en.wikipedia.org"),
    ("amazon", "www.amazon.com"), ("github", "github.com"), ("stackoverflow", "stackoverflow.com"),
    ("reddit", "www.reddit.com"),
])
def test_search_sites(site, host):
    url, _where = web.search_url("cats & dogs?", site)
    parts = urlsplit(url)
    assert parts.scheme == "https" and parts.hostname == host
    assert "cats & dogs?" in [v for values in parse_qs(parts.query).values() for v in values]


def test_search_within_a_domain_and_engine(ctx, opened):
    url, where = web.search_url("budget", domain="https://bbc.co.uk/")
    assert parse_qs(urlsplit(url).query)["q"] == ["site:bbc.co.uk budget"] and where == "bbc.co.uk"
    assert urlsplit(web.search_url("x", engine="bing")[0]).hostname == "www.bing.com"
    assert urlsplit(web.search_url("x", engine="nonsense")[0]).hostname == "www.google.com"
    ctx.settings.search_engine = "duckduckgo"
    result = run("web.search", {"query": "weather tomorrow"}, ctx)
    assert result.ok and urlsplit(opened[-1]).hostname == "duckduckgo.com"
    tube = run("web.search", {"query": "lofi", "site": "youtube"}, ctx)
    assert tube.ok and "YouTube" in tube.summary and "search_query=lofi" in opened[-1]


def test_search_errors_are_plain(ctx):
    assert run("web.search", {"query": "   "}, ctx).error == "Say what to search for."
    assert not run("web.search", {"query": "x", "domain": "not a domain"}, ctx).ok
    assert not run("web.search", {"query": "x" * 600}, ctx).ok
    assert REGISTRY["web.search"].risk({"query": "x"}, ctx).level == "safe"


# --------------------------------------------------------------------------- web.email


def test_email_opens_a_prefilled_draft(ctx, opened):
    args = {"to": ["sam@example.com", "kim@example.org"], "cc": ["boss@example.com"],
            "subject": "Lunch & plans?", "body": "Hi,\nSee you at 1 = ok?\n"}
    assert REGISTRY["web.email"].risk(args, ctx).level == "safe"
    result = run("web.email", args, ctx)
    assert result.ok and "not sent" in result.summary
    url = opened[-1]
    assert url.startswith("mailto:sam@example.com,kim@example.org?")
    query = parse_qs(urlsplit(url).query)
    assert query["subject"] == ["Lunch & plans?"] and query["cc"] == ["boss@example.com"]
    assert unquote(url.split("body=")[1]) == "Hi,\r\nSee you at 1 = ok?\r\n"


def test_email_without_recipients_and_bad_input(ctx, opened):
    assert run("web.email", {"subject": "Notes"}, ctx).ok and opened[-1] == "mailto:?subject=Notes"
    bad = run("web.email", {"to": ["not-an-address"]}, ctx)
    assert not bad.ok and bad.error == '"not-an-address" in to is not an email address.'
    sneaky = run("web.email", {"to": ["a@b.co?bcc=evil@x.com"]}, ctx)
    assert not sneaky.ok
    assert not run("web.email", {"subject": "a\nb"}, ctx).ok
    long = run("web.email", {"body": "é" * 1400}, ctx)
    assert not long.ok and "too long" in long.error
