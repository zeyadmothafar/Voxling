"""Five articles, five summaries, five Word documents: web.read, office.word_many and the clipboard's own copy.

The user's case (2026-12-20, ``voxling.log``): "Open 5 news articles, summarise each one, and put each summary in a
separate document." The model clicked the links with ``act``, then for each page pressed Ctrl+A and Ctrl+C and
called clipboard.read, which asked the user's approval every time. After two pages it stalled, the stall guard gave
up, and no Word document was made.

Now: ``web.read`` reads several pages in one call (fetched over HTTP, or the text an open tab shows), and
``office.word_many`` makes every document in one call, saved under its title and read back; a retry or "continue"
makes only the missing ones. Reading back Voxling's own copy from the clipboard asks nothing.

Since 24 Dec 2026 ``office.word_many`` writes each document as its file and Word is not started for it (six took
21 s through Word); ``tests/test_docs_speed.py`` has the tests of the files themselves.

Pages come from a local HTTP server with synthetic articles (no real site, no real text). Word is the fake Word of
``test_skills_office``, except the "real Word" test, which starts its own hidden Word (never the user's).
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_excel_to_word import WordDoc
from tests.test_skills_office import _installed, com, ctx, private_com  # noqa: F401
from voxling.brain import prompt
from voxling.brain.live import prompt as live_prompt, topics
from voxling.core.types import Element
from voxling.skills import chains, clipboard, docx_write, office, web_read
from voxling.skills.base import REGISTRY, SkillContext, load_all
from voxling.skills.runner import ASKING, DONE, DraftTracker, SkillRunner

load_all()

WORDS = ("river", "market", "council", "harbour", "festival", "railway", "school", "weather", "library", "bridge")


def article(i: int, paragraphs: int = 6) -> str:
    """A synthetic news page: a site menu, a cookie banner, the article (with a share bar, an advert and related
    links inside), comments and a footer."""
    w = WORDS[i % len(WORDS)]
    body = "".join(f"<p>Paragraph {k + 1} of story {i}: the {w} plan was discussed again on day {k + 1}, and the "
                   f"town heard new details about its cost, its timing and who will pay for it.</p>"
                   + ('<div class="ad-slot">Advertisement</div>' if k == 1 else "")
                   for k in range(paragraphs))
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Story {i} about the {w} | Test Gazette</title>
<meta property="og:site_name" content="Test Gazette"></head>
<body><header class="site-header"><nav><a href="/">Home</a> <a href="/news">News</a> <a href="/sport">Sport</a></nav></header>
<div id="cookie-consent">We use cookies to improve your experience. <button>Accept all</button></div>
<main><article><header><h1>Story {i} about the {w}</h1><div class="share-bar"><a href="#">Share</a></div></header>
{body}
<ul class="related-links"><li><a href="/x1">Another story you may like</a></li><li><a href="/x2">More news</a></li></ul>
</article><section id="comments"><p>A reader wrote a long comment that should never be part of the summary text.</p>
</section></main><footer><p>© 2026 Test Gazette. All rights reserved.</p></footer></body></html>"""


JSONLD = """<html><head><title>Fallback title</title><script type="application/ld+json">
{"@context":"https://schema.org","@type":"NewsArticle","headline":"Headline from the data",
 "articleBody":"First paragraph of the published body, long enough to count as the article itself and more.\\n\\nSecond paragraph of the published body, with a little more to say about the river plan and its cost.\\n\\nThird paragraph: the council meets again next month to decide."}
</script></head><body><div class="teaser"><p>Short teaser.</p></div></body></html>"""


class Pages(BaseHTTPRequestHandler):
    delay = 0.0
    active = 0
    peak = 0
    lock = threading.Lock()
    hits: list[str] = []

    def log_message(self, *a: Any) -> None:  # quiet
        pass

    def do_GET(self) -> None:  # noqa: N802
        cls = type(self)
        with cls.lock:
            cls.active += 1
            cls.peak = max(cls.peak, cls.active)
            cls.hits.append(self.path)
        try:
            if cls.delay:
                time.sleep(cls.delay)
            path = self.path.split("?", 1)[0]
            if path.startswith("/a"):
                self._send(200, article(int(path[2:])))
            elif path == "/long":
                self._send(200, article(9, paragraphs=400))
            elif path == "/jsonld":
                self._send(200, JSONLD)
            elif path == "/refuse":
                self._send(403, "<html><body>Forbidden</body></html>")
            elif path == "/busy":
                self._send(429, "<html><body>Too many requests</body></html>")
            elif path == "/signin":
                self._send(200, "<html><body><p>Please sign in to continue.</p></body></html>")
            elif path == "/moved":
                self.send_response(302)
                self.send_header("Location", "/a3")
                self.end_headers()
            elif path == "/file.pdf":
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.end_headers()
                self.wfile.write(b"%PDF-1.4")
            else:
                self._send(404, "<html><body>Not here</body></html>")
        finally:
            with cls.lock:
                cls.active -= 1

    def _send(self, code: int, text: str) -> None:
        data = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture(scope="module")
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def _reset_pages():
    Pages.delay, Pages.peak, Pages.active = 0.0, 0, 0
    Pages.hits.clear()


def read(request: str = "", **args: Any) -> Any:
    return web_read._read(args, SkillContext(settings=None, request=request))


# =========================================================================== reading pages


def test_five_pages_in_one_call_without_menus_adverts_or_comments(site):
    out = read(urls=[f"{site}/a{i}" for i in range(1, 6)])
    assert out.ok and out.read_only and out.data["read"] == 5 and out.data["not_read"] == 0, out.summary
    for i, page in enumerate(out.data["pages"], start=1):
        assert page["n"] == i and page["via"] == "web" and page["host"] == "127.0.0.1"
        assert page["title"] == f"Story {i} about the {WORDS[i % len(WORDS)]}" and page["site"] == "Test Gazette"
        text = page["text"]
        assert text.startswith(f"Story {i} about") and f"Paragraph 6 of story {i}" in text
        for junk in ("Home", "cookies", "Advertisement", "Share", "Another story", "reader wrote", "rights reserved"):
            assert junk not in text, junk
        assert page["chars"] == len(text) and "cut" not in page
    assert "Read 5 of 5 pages" in out.summary and "office.word_many" in out.summary


def test_three_at_a_time(site):
    Pages.delay = 0.3
    started = time.perf_counter()
    out = read(urls=[f"{site}/a{i}" for i in range(1, 7)])
    took = time.perf_counter() - started
    assert out.data["read"] == 6
    assert Pages.peak == web_read.PARALLEL == 3
    assert took < 6 * 0.3  # not one after another


def test_refused_busy_missing_and_not_a_page_are_reported_not_retried(site):
    out = read(urls=[f"{site}/a1", f"{site}/refuse", f"{site}/busy", f"{site}/nothing", f"{site}/file.pdf",
                     "javascript:alert(1)"])
    assert out.ok and out.data["read"] == 1 and out.data["not_read"] == 5
    pages = out.data["pages"]
    assert [p["n"] for p in pages] == [1, 2, 3, 4, 5, 6]  # in the order asked
    assert pages[1]["why"] == web_read.REFUSED and pages[1]["status"] == 403
    assert pages[2]["why"] == web_read.BUSY and pages[2]["status"] == 429
    assert pages[3]["why"] == web_read.NOT_FOUND
    assert pages[4]["why"] == web_read.NOT_A_PAGE
    assert "not" in pages[5]["why"].lower() and "javascript" in pages[5]["why"]
    assert "Page 2 (127.0.0.1) was not read: the site refused automatic reading." in out.summary
    assert Pages.hits.count("/refuse") == 1 and Pages.hits.count("/busy") == 1  # asked once, never again


def test_a_very_long_page_is_cut_at_a_paragraph_and_says_so(site):
    out = read(urls=[f"{site}/long"])
    page = out.data["pages"][0]
    assert page["cut"] is True and page["chars"] <= web_read.PAGE_CHARS < page["chars_total"]
    assert page["text"].endswith("for it.")  # a whole paragraph, never half a word
    out = read(urls=[f"{site}/long"], page_chars=2000)
    assert out.data["pages"][0]["chars"] <= 2000


def test_many_long_pages_share_the_total(site, monkeypatch):
    monkeypatch.setattr(web_read, "TOTAL_CHARS", 9_000)
    out = read(urls=[f"{site}/long", f"{site}/long?b", f"{site}/long?c"])
    assert sum(p["chars"] for p in out.data["pages"]) <= 9_000


def test_the_published_article_body_and_redirects(site):
    out = read(urls=[f"{site}/jsonld", f"{site}/moved"])
    first, second = out.data["pages"]
    assert first["title"] == "Headline from the data" and first["text"].startswith("First paragraph")
    assert "Short teaser" not in first["text"]
    assert second["url"].endswith("/a3") and second["title"].startswith("Story 3")


def test_a_public_page_never_redirects_to_this_pc():
    client = web_read._client()
    try:
        with pytest.raises(web_read.FetchFailed) as caught:
            web_read.fetch(client, "http://127.0.0.1:9/x", local_ok=False)
    finally:
        client.close()
    assert caught.value.why == web_read.LOCAL_REDIRECT


def test_nothing_to_read_and_the_risk():
    out = read()
    assert not out.ok and out.error == web_read.NOTHING_TO_READ
    skill = REGISTRY["web.read"]
    ctx = SkillContext(settings=None)
    assert skill.risk({"urls": ["https://example.com/a"]}, ctx).level == "safe"
    assert skill.risk({"tabs": True}, ctx).level == "safe"
    assert skill.risk({"urls": ["http://192.168.1.1/admin"]}, ctx).level == "confirm"
    assert skill.risk({"urls": ["file:///C:/x"]}, ctx).level == "deny"


def test_readable_keeps_an_article_whose_wrapper_looks_like_a_sidebar():
    html = ('<html><body class="layout-with-sidebar"><div class="page-with-nav">'
            + "".join(f"<p>Sentence number {k} of a page with no article tag, long enough to keep.</p>" for k in range(6))
            + "</div></body></html>")
    found = web_read.readable(html)
    assert "Sentence number 5" in found.text


# =========================================================================== the open tabs, through a fake UIA


class FakeUIA:
    """One Chrome window: its tab strip, its address bar (what the tab in front shows) and its page text."""

    def __init__(self, tabs: list[tuple[str, str, str]], front: int) -> None:
        self.tabs = tabs  # (name, address as shown, page text)
        self.front = front
        self.selected: list[int] = []
        self.closed = False

    def snapshot(self, frame: Any, hwnd: int, limit: int = 160) -> Any:
        elements = [Element(1, "field", name="Address and search bar", value=self.tabs[self.front][1])]
        elements += [Element(i + 2, "tab", name=name, ref=i) for i, (name, _u, _t) in enumerate(self.tabs)]
        return SimpleNamespace(elements=elements)

    def act(self, element: Element, action: str) -> Any:
        if action != "select":
            return SimpleNamespace(ok=False)
        self.front = element.ref
        self.selected.append(element.ref)
        return SimpleNamespace(ok=True)

    def document_text(self, hwnd: int, max_chars: int) -> str:
        return self.tabs[self.front][2][:max_chars]

    def close(self) -> None:
        self.closed = True


def _browser(monkeypatch, uia: FakeUIA) -> None:
    title = uia.tabs[uia.front][0] + " - Google Chrome"
    monkeypatch.setattr(web_read, "WINDOWS", lambda: [SimpleNamespace(hwnd=11, app="chrome", title=title)])
    monkeypatch.setattr(web_read, "UIA", lambda: uia)
    monkeypatch.setattr(web_read, "TAB_WAIT_S", 0.0)
    monkeypatch.setattr(web_read, "is_local_address", lambda host: host == "router")  # the test site is "public"


BROWSER_TEXT = "\n".join(["Menu", "Sign in"] + [f"Line {k} of the members-only story that the browser shows, in full."
                                                  for k in range(8)])


def test_the_open_tabs_are_listed_with_their_addresses_and_the_users_tab_goes_back(site, monkeypatch):
    host = site.removeprefix("http://")
    uia = FakeUIA([("New Tab", "chrome://newtab", ""), ("Story 1 about the market", f"{host}/a1", ""),
                   ("Inbox (3) - Gmail", "mail.google.com/mail/u/0/#inbox", ""),
                   ("Story 2 about the council", f"{host}/a2", "")], front=1)
    _browser(monkeypatch, uia)
    tabs = web_read.list_tabs(uia)
    assert [t.title for t in tabs] == ["New Tab", "Story 1 about the market", "Inbox (3) - Gmail",
                                       "Story 2 about the council"]
    assert [t.url for t in tabs] == ["", f"{site}/a1", "https://mail.google.com/mail/u/0/#inbox", f"{site}/a2"]
    assert [t.front for t in tabs] == [False, True, False, False]
    assert uia.front == 1 and uia.selected[-1] == 1  # the tab the user had in front is in front again
    out = read("which tabs are open?", list_tabs=True)
    assert out.ok and [t["title"] for t in out.data["tabs"]] == ["Story 1 about the market", "Story 2 about the council"]
    assert out.data["left_out"] == 2 and "Nothing was read" in out.summary  # the browser's page and the mail


def test_reading_the_open_tabs_fetches_them_and_reads_a_refused_one_from_the_browser(site, monkeypatch):
    host = site.removeprefix("http://")
    uia = FakeUIA([("Story 1 about the market", f"{host}/a1", ""), ("Members story", f"{host}/refuse", BROWSER_TEXT),
                   ("Inbox - Gmail", "mail.google.com/mail/u/0/", "private mail text"),
                   ("Story 3 about the harbour", f"{host}/a3", "")], front=0)
    _browser(monkeypatch, uia)
    out = read("summarise my open tabs", tabs=True)
    assert out.ok and out.data["read"] == 3 and out.data["left_out"] == 1, out.summary
    pages = out.data["pages"]
    assert [p["via"] for p in pages] == ["web", "browser", "web"]
    assert pages[1]["title"] == "Members story" and "Line 7 of the members-only story" in pages[1]["text"]
    assert "Menu" not in pages[1]["text"] and "Sign in" not in pages[1]["text"]
    assert all("private mail" not in p["text"] for p in pages)
    assert uia.front == 0 and uia.closed  # the user's tab is in front again
    assert Pages.hits.count("/refuse") == 1  # the site was asked once; the rest is what the browser already shows


def test_a_refused_address_is_read_from_its_tab_only_when_it_is_open(site, monkeypatch):
    host = site.removeprefix("http://")
    uia = FakeUIA([("Members story", f"{host}/refuse", BROWSER_TEXT)], front=0)
    _browser(monkeypatch, uia)
    out = read(urls=[f"{site}/refuse", f"{site}/busy"])
    first, second = out.data["pages"]
    assert first["via"] == "browser" and "members-only" in first["text"]
    assert not second.get("text") and second["why"] == web_read.BUSY


# =========================================================================== five documents in one call


@pytest.fixture
def word_docs(monkeypatch):
    monkeypatch.setattr("tests.test_skills_office.FakeDoc", WordDoc)


@pytest.fixture
def runner(tmp_path, monkeypatch):
    from voxling.core.config import Settings

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "voxling"))
    (tmp_path / "Documents").mkdir(exist_ok=True)
    r = SkillRunner(Settings())
    r.home = tmp_path
    return r


REQUEST = "Open 5 news articles, summarise each one, and put each summary in a separate document."


def docs(n: int, start: int = 1) -> list[dict[str, Any]]:
    return [{"title": f"Story {i}: the {WORDS[i % len(WORDS)]} plan",
             "paragraphs": [{"style": "Heading 1", "text": "Summary"}, {"text": f"The {WORDS[i % len(WORDS)]} plan "
                                                                                 f"moved forward (story {i})."},
                            {"style": "List Bullet", "text": "Cost and timing were discussed."}]}
            for i in range(start, start + n)]


def call(runner: SkillRunner, name: str, **args: Any) -> dict:
    return asyncio.run(runner.call(name, args, mode="background"))


def word(com) -> Any:
    return com.running[office.WORD]


def no_word(com) -> bool:
    """Word was never started (the documents were written as files)."""
    return com.running.get(office.WORD) is None and office.WORD not in com.created


def test_safe_file_names():
    assert chains.safe_name('Q3: "Sales/Costs" <draft>?') == "Q3 Sales Costs draft"
    assert chains.safe_name("  ...  ") == "Document"
    assert chains.safe_name("", "Document 4") == "Document 4"
    assert chains.safe_name("CON") == "CON_" and chains.safe_name("com1.txt") == "com1.txt_"
    long = chains.safe_name("word " * 40)
    assert len(long) <= chains.NAME_MAX and not long.endswith(" ") and long.endswith("word")
    assert chains.safe_name("Résumé — العربية") == "Résumé — العربية"


def test_five_documents_ask_once_where_then_are_made_saved_and_read_back(com, runner, word_docs, tmp_path):
    runner.drafts = DraftTracker(REQUEST)
    out = call(runner, "office.word_many", documents=docs(5))
    assert out["status"] == ASKING and out["data"]["needs_place"] is True, out
    assert com.running.get(office.WORD) is None  # nothing made before the answer
    assert runner.drafts.save.hear("your Voxling folder")
    out = call(runner, "office.word_many", documents=docs(5))
    assert out["status"] == DONE and out["verified"] is True, out
    folder = tmp_path / "Documents" / "Voxling"
    names = [Path(d["path"]).name for d in out["data"]["documents"]]
    assert names == [f"Story {i} the {WORDS[i % len(WORDS)]} plan.docx" for i in range(1, 6)]
    assert all((folder / n).is_file() for n in names) and out["data"]["folder"] == str(folder)
    assert out["data"]["made_now"] == 5 and out["data"]["count"] == 5
    assert all(d["verified"] for d in out["data"]["documents"])
    assert no_word(com)  # each is written as its file: Word is not started for them
    assert docx_write.read_paragraphs(folder / names[0]) == [
        ("Title", "Story 1: the market plan", False), ("Heading1", "Summary", False),
        ("", "The market plan moved forward (story 1).", False), ("ListBullet", "Cost and timing were discussed.", False)]
    assert "Made 5 Word documents" in out["summary"] and str(folder / names[0]) in out["summary"]
    assert "not opened in Word" in out["summary"] and out["data"]["shown"] == 0
    assert runner.last_doc is None  # a file is not "the document open in Word" for a later "add to it"
    made = [m for m in runner.made if m["ext"] == "docx" and m["path"]]
    assert len(made) == 5 and {m["title"] for m in made} == {d["title"] for d in docs(5)}


def test_a_retry_makes_no_second_copy(com, runner, word_docs, tmp_path):
    runner.drafts = DraftTracker(REQUEST + " Save them in my Voxling folder.")
    first = call(runner, "office.word_many", documents=docs(5))
    assert first["status"] == DONE and first["data"]["made_now"] == 5
    again = call(runner, "office.word_many", documents=docs(5))
    assert again["status"] == DONE and again["verified"] is True
    assert again["data"]["made_now"] == 0 and again["data"]["made_before"] == 5
    assert [d["path"] for d in again["data"]["documents"]] == [d["path"] for d in first["data"]["documents"]]
    assert no_word(com) and len(list((tmp_path / "Documents" / "Voxling").glob("*.docx"))) == 5
    assert "already made earlier in this conversation" in again["summary"]


def test_continue_makes_only_the_missing_ones_where_the_others_are(com, runner, word_docs, tmp_path):
    runner.drafts = DraftTracker(REQUEST + " Put them on the desktop.")
    (tmp_path / "Desktop").mkdir()
    out = call(runner, "office.word_many", documents=docs(3))
    assert out["status"] == DONE and out["data"]["made_now"] == 3
    runner.drafts = DraftTracker("continue")  # a new request: nothing in it says where to save
    out = call(runner, "office.word_many", documents=docs(5))
    assert out["status"] == DONE, out  # no second "where should I save it?"
    assert out["data"]["made_now"] == 2 and out["data"]["made_before"] == 3
    assert len(list((tmp_path / "Desktop").glob("*.docx"))) == 5 and no_word(com)


def test_a_failure_part_way_keeps_what_was_made_and_the_retry_finishes(com, runner, word_docs, tmp_path, monkeypatch):
    runner.drafts = DraftTracker(REQUEST + " Save them in my Voxling folder.")
    real = REGISTRY["office.word_new"].do
    calls = {"n": 0}

    async def flaky(args, ctx):
        calls["n"] += 1
        if calls["n"] == 4:
            from voxling.skills.base import SkillResult

            return SkillResult(False, "Word did not answer.", error="Word did not answer.")
        return await real(args, ctx)

    monkeypatch.setattr(REGISTRY["office.word_new"], "do", flaky)
    out = call(runner, "office.word_many", documents=docs(5))
    assert not out["ok"] and out["data"]["failed_step"] == "office.word_new"
    assert len(out["data"]["documents"]) == 3 and "makes only the missing ones" in out["summary"]
    out = call(runner, "office.word_many", documents=docs(5))
    assert out["status"] == DONE and out["data"]["made_now"] == 2 and out["data"]["made_before"] == 3
    assert len(list((tmp_path / "Documents" / "Voxling").glob("*.docx"))) == 5


def test_the_same_title_twice_is_two_files_and_never_replaces_the_earlier_document(com, runner, word_docs, tmp_path):
    runner.drafts = DraftTracker("Write a short note about the plan.")
    first = call(runner, "office.word_new", title="Notes", text="An earlier note.")
    assert first["status"] == DONE and runner.last_doc is not None
    # "put them" would make office.word_new change that document; each of these is a new one
    runner.drafts = DraftTracker("Now put them each in a separate document in my Voxling folder.")
    same = [{"title": "Story", "text": "One."}, {"title": "Story", "text": "Two."}]
    out = call(runner, "office.word_many", documents=same)
    assert out["status"] == DONE, out
    assert [Path(d["path"]).name for d in out["data"]["documents"]] == ["Story.docx", "Story (2).docx"]
    assert [p[0] for p in word(com).docs[0].paras][:2] == ["Notes", "An earlier note."]  # untouched
    # Word still has only the note, and it is no longer "the document" a later "make it shorter" means: the newest
    # documents are the two files
    assert len(word(com).docs) == 1 and runner.last_doc is None
    again = call(runner, "office.word_many", documents=same)
    assert again["data"]["made_now"] == 0 and again["data"]["made_before"] == 2


def test_word_many_in_the_catalogue_and_its_shapes():
    skill = REGISTRY["office.word_many"]
    args = chains._normalize_word_many({"docs": [{"title": "A", "paragraphs": ["one", "two"]}], "path": "Desktop"})
    assert args == {"documents": [{"title": "A", "paragraphs": [{"text": "one"}, {"text": "two"}]}],
                    "folder": "Desktop"}
    assert skill.risk({}, None).level == "safe" and skill.read_only


# =========================================================================== the clipboard: Voxling's own copy


@pytest.fixture
def board(monkeypatch):
    state = {"seq": 100, "text": ""}

    class Board:
        def get_text(self) -> str:
            return state["text"]

        def set_text(self, text: str) -> None:
            state["text"] = text
            state["seq"] += 1

    monkeypatch.setattr(clipboard, "CLIPBOARD", lambda: Board())
    monkeypatch.setattr(clipboard, "SEQUENCE", lambda: state["seq"])
    monkeypatch.setattr(clipboard, "_own", {"seq": None, "when": 0.0, "job": None})
    return state


def risk_of_read() -> str:
    return REGISTRY["clipboard.read"].risk({}, SkillContext(settings=None)).level


def test_reading_back_voxlings_own_copy_asks_nothing_but_anything_else_asks(board):
    assert risk_of_read() == "confirm"  # whatever the user had copied
    out = asyncio.run(REGISTRY["clipboard.set"].run({"text": "summary text"}, SkillContext(settings=None)))
    assert out.ok and risk_of_read() == "safe"
    read_out = asyncio.run(REGISTRY["clipboard.read"].run({}, SkillContext(settings=None)))
    assert read_out.data["text"] == "summary text" and read_out.data["own_copy"] is True
    board["seq"] += 1  # the user copied something since
    assert risk_of_read() == "confirm"


def test_voxlings_own_ctrl_c_counts_once_the_app_has_copied(board, monkeypatch):
    monkeypatch.setattr(clipboard, "COPY_SETTLE_S", 1.0)
    from voxling.brain import executor

    cmd = SimpleNamespace(verb="press", keys=("ctrl", "c"), text="", n=None)
    before = executor._clipboard_number(cmd, SimpleNamespace(table=None, skill_out=None))
    assert before == 100
    assert executor._clipboard_number(SimpleNamespace(verb="press", keys=("ctrl", "v"), text="", n=None),
                                      SimpleNamespace(table=None, skill_out=None)) == 0
    executor._own_copy(before)
    board["seq"] += 2  # the browser put its copy there (two formats)
    deadline = time.monotonic() + 3
    while risk_of_read() != "safe" and time.monotonic() < deadline:
        time.sleep(0.05)
    assert risk_of_read() == "safe"


def test_an_earlier_requests_copy_still_asks(board, monkeypatch):
    from voxling.core import save_place

    first, second = save_place.SaveJob("copy the summary"), save_place.SaveJob("read my clipboard")
    token = save_place.JOB.set(first)
    try:
        clipboard.note_own_copy()
        assert risk_of_read() == "safe"
    finally:
        save_place.JOB.reset(token)
    token = save_place.JOB.set(second)
    try:
        assert risk_of_read() == "confirm"
    finally:
        save_place.JOB.reset(token)
    monkeypatch.setattr(clipboard, "OWN_COPY_S", -1.0)
    assert risk_of_read() == "confirm"  # too long ago


# =========================================================================== the prompts


@pytest.mark.parametrize("which", ["planner", "live"])
def test_the_prompts_read_pages_with_web_read_and_make_every_document_in_one_call(which):
    text = (prompt.system_prompt("background", "pixels", "", skills="x") if which == "planner"
            else live_prompt.system_instruction("background", skills="x") + "\n" + topics.RULES["web"])
    flat = " ".join(text.split())
    assert "Web pages and articles are read with web.read, several in one call" in flat
    assert "Never select all and copy a page, and never read the clipboard for it." in flat
    assert ("two calls: web.read for all of them, then office.word_many once, with one {title, paragraphs} per "
            "article") in flat
    assert "open them first with web.open, then web.read their addresses" in flat


# =========================================================================== the whole job, timed


def test_five_pages_and_five_documents_well_under_a_minute(site, com, runner, word_docs, tmp_path):
    Pages.delay = 0.4  # a slow site
    runner.drafts = DraftTracker(REQUEST + " Save them in my Voxling folder.")
    started = time.perf_counter()
    out = asyncio.run(runner.call("web.read", {"urls": [f"{site}/a{i}" for i in range(1, 6)]}, mode="background",
                                  confirm=_yes))
    read_s = time.perf_counter() - started
    assert out["status"] == DONE and out["data"]["read"] == 5, out
    summaries = [{"title": p["title"], "paragraphs": [{"text": p["text"].split("\n\n")[1][:200]}]}
                 for p in out["data"]["pages"]]
    t1 = time.perf_counter()
    made = call(runner, "office.word_many", documents=summaries)
    write_s = time.perf_counter() - t1
    total = time.perf_counter() - started
    assert made["status"] == DONE and made["data"]["made_now"] == 5 and made["verified"] is True
    print(f"\n[timing] web.read of 5 pages (0.4 s each, 3 at a time): {read_s:.2f} s; office.word_many of 5 "
          f"documents (fake Word): {write_s:.2f} s; together {total:.2f} s")
    assert total < 10.0


async def _yes(request: dict) -> bool:
    return True  # the local test site is on this PC, so web.read asks first


# =========================================================================== real Word (a hidden instance of its own)


@pytest.mark.skipif(not _installed("Word.Application"), reason="real Office: Word is not installed")
def test_real_word_three_documents_made_saved_and_read_back(private_com, tmp_path, monkeypatch):
    if office.process_running("WINWORD.EXE"):
        pytest.skip("Word is open; Windows would hand back the user's own Word")
    from voxling.core.config import Settings

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "voxling"))
    (tmp_path / "Documents").mkdir(exist_ok=True)
    r = SkillRunner(Settings())
    r.home = tmp_path
    r.drafts = DraftTracker("Summarise the three articles, each in its own document, in my Voxling folder.")
    three = docs(3)
    three[2] = {"title": "ملخص المقال الثالث", "paragraphs": [{"text": "هذا ملخص قصير للمقال الثالث عن الجسر."}]}
    started = time.perf_counter()
    out = asyncio.run(r.call("office.word_many", {"documents": three}, mode="background"))
    took = time.perf_counter() - started
    assert out["status"] == DONE and out["verified"] is True, out
    paths = [d["path"] for d in out["data"]["documents"]]
    assert all(Path(p).is_file() and Path(p).parent == tmp_path / "Documents" / "Voxling" for p in paths)
    for doc, path in zip(three, paths):
        back = asyncio.run(r.call("office.word_read", {"path": path}, mode="background"))
        assert back["ok"], back
        text = json.dumps(back["data"]["blocks"], ensure_ascii=False)
        assert doc["title"] in text and doc["paragraphs"][-1]["text"] in text
    print(f"\n[real Word] 3 documents made, saved and read back in {took:.2f} s")
