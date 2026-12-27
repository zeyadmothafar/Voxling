"""Reading "the tabs" visits and reads the tabs the job opened, never the user's own (27 Dec 2026: a job that opened three
stories brought a calendar, a mail draft and other private tabs to the front, and the text of the others was read).

One fake Chrome behind both ``web.open`` / ``web.search`` and ``web.read``: it records every tab brought to the front and
every page whose text was read. No real browser, window or site.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from voxling.core.types import Element
from voxling.skills import browsers, web, web_read, web_results, web_tabs
from voxling.skills.runner import DraftTracker, SkillRunner
from tests.test_browser_tabs import CHROME

NEWS = ("Find today's top three science news stories, write a short summary of each in a new Word document, save it as "
        "Science news in my Documents, Voxling demo folder, and leave it open.")
SITE = "https://science.example.com"
STORIES = [f"{SITE}/article/new-species-discovered", f"{SITE}/article/vaccine-research", f"{SITE}/article/fish-cells-lasers"]
TITLES = ["We loved meeting these animals this year", "Medicine leapt forward", "This fish can be turned into tiny lasers"]
OWN = [("Team calendar", "https://plans.example.org/week"), ("Draft: hello", "https://notes.example.org/draft"),
       ("Garden shop", "https://garden.example.net/"), ("old search - Search", "https://search.example.net/?q=old"),
       ("Clinic portal", "https://clinic.example.org/me")]


def body(url: str) -> str:
    return "\n".join(f"Sentence {k} of the page at {url}, long enough to be a real line of its text." for k in range(8))


class FakeChrome:
    """One or more windows of tabs; a tab keeps its id whatever page it shows."""

    def __init__(self, ids: bool = True) -> None:
        self.ids = ids  # can the tabs be told apart by their own ids?
        self.windows: dict[int, list[dict[str, Any]]] = {11: []}
        self.front: dict[int, int] = {}  # window -> the id of its tab in front
        self.n = 0
        self.titles = dict(zip(STORIES, TITLES))
        self.visited: list[str] = []
        self.read: list[str] = []
        self.fetched: list[str] = []
        for title, url in OWN:
            self.add(title, url)
        self.front[11] = self.windows[11][0]["id"]

    def add(self, title: str, url: str, hwnd: int = 11, front: bool = False) -> dict[str, Any]:
        self.n += 1
        tab = {"id": self.n, "title": title, "url": url}
        self.windows.setdefault(hwnd, []).append(tab)
        if front or hwnd not in self.front:
            self.front[hwnd] = self.n
        return tab

    def shown(self, hwnd: int) -> dict[str, Any]:
        return next(t for t in self.windows[hwnd] if t["id"] == self.front[hwnd])

    def named(self, url: str) -> dict[str, Any]:
        return next(t for tabs in self.windows.values() for t in tabs if t["url"] == url)

    # what web.open sees
    def launch(self, _browser: Any, links: list[str]) -> tuple[bool, str]:
        for link in links:  # Chrome brings the first of them to the front
            self.add(self.titles.get(link, link), link, front=link == links[0])
        return True, "Opened"

    def names(self, key: str) -> list[str] | None:
        return [t["title"] for tabs in self.windows.values() for t in tabs] if key == "chrome" else None

    def marks(self, key: str) -> list[Any] | None:
        return [(h, (42, t["id"])) for h, tabs in self.windows.items() for t in tabs] if self.ids and key == "chrome" else None

    # what web.read sees
    def wins(self) -> list[Any]:
        return [SimpleNamespace(hwnd=h, app="chrome", title=f"{self.shown(h)['title']} - Google Chrome") for h in self.windows]

    def snapshot(self, _frame: Any, hwnd: int, limit: int = 160) -> Any:
        elements = [Element(1, "field", name="Address and search bar", value=self.shown(hwnd)["url"].removeprefix("https://"))]
        return SimpleNamespace(elements=elements + [
            Element(i + 2, "tab", name=t["title"], ref=(hwnd, t["id"])) for i, t in enumerate(self.windows[hwnd])])

    def element_id(self, element: Element) -> tuple[int, ...]:
        return (42, element.ref[1]) if self.ids else ()

    def act(self, element: Element, action: str) -> Any:
        hwnd, self.front[element.ref[0]] = element.ref
        self.visited.append(self.shown(hwnd)["url"])
        return SimpleNamespace(ok=action == "select")

    def document_text(self, hwnd: int, _max: int) -> str:
        self.read.append(self.shown(hwnd)["url"])
        return body(self.shown(hwnd)["url"])

    def close(self) -> None:
        pass


@pytest.fixture
def chrome(monkeypatch) -> FakeChrome:
    return _install(monkeypatch, FakeChrome())


def _install(monkeypatch, c: FakeChrome) -> FakeChrome:
    def refused(_client: Any, url: str, *, local_ok: Any = ()) -> Any:
        c.fetched.append(url)
        raise web_read.FetchFailed(web_read.REFUSED, 403)

    monkeypatch.setattr(browsers, "INSTALLED", lambda: [CHROME])
    monkeypatch.setattr(browsers, "DEFAULT", lambda: "chrome")
    monkeypatch.setattr(browsers, "LAUNCH", lambda b, url: c.launch(b, [url]))
    monkeypatch.setattr(web, "LAUNCH_TABS", c.launch)
    monkeypatch.setattr(web, "TABS", c.names)
    monkeypatch.setattr(web, "TAB_MARKS", c.marks)
    monkeypatch.setattr(web, "TABS_WAIT_S", 0.0)
    monkeypatch.setattr(web, "MARK_WAIT_S", 0.0)
    monkeypatch.setattr(web_read, "WINDOWS", c.wins)
    monkeypatch.setattr(web_read, "UIA", lambda: c)
    monkeypatch.setattr(web_read, "TAB_WAIT_S", 0.0)
    monkeypatch.setattr(web_read, "TAB_SHOWS_S", 0.0)
    monkeypatch.setattr(web_read, "fetch", refused)
    return c


class Job:
    """One conversation: its runner, and the user's words now."""

    def __init__(self, request: str) -> None:
        self.runner = SkillRunner(SimpleNamespace(skills_enabled=True))
        self.says(request)

    def says(self, request: str) -> None:
        self.runner.drafts = DraftTracker(request)

    def __call__(self, name: str, **args: Any) -> dict[str, Any]:
        async def yes(_request: Any) -> bool:  # an address no page of this test showed is asked about first
            return True

        return asyncio.run(self.runner.call(name, args, mode="background", confirm=yes))


def own_untouched(c: FakeChrome) -> bool:
    own = {u for _t, u in OWN}
    return not own & {*c.read, *c.fetched}


def read_urls(out: dict[str, Any]) -> list[str]:
    return [p["url"] for p in out["data"]["pages"] if p.get("text")]


# --------------------------------------------------------------------------- the job's own tabs


def test_only_the_three_tabs_the_job_opened_are_visited_and_read(chrome):
    job = Job(NEWS)
    assert job("web.open", urls=STORIES)["ok"]
    out = job("web.read", tabs=True)
    assert out["ok"] and read_urls(out) == STORIES, out["summary"]
    assert set(chrome.visited) <= set(STORIES) and set(chrome.read) == set(STORIES) and own_untouched(chrome)
    assert "not_matched" not in out["data"]


def test_the_whole_run_of_27_december(chrome):
    """Search, a result opened by a click in the search's tab, a refused read, web.open, then the same read again."""
    job = Job(NEWS)
    assert job("web.search", query="top science news stories today")["ok"]
    chrome.shown(11).update(url=f"{SITE}/", title="Science News")
    first = job("web.read", urls=STORIES)
    assert not first["ok"] and "open it with web.open, then call web.read again with the same urls" in first["summary"]
    assert chrome.visited == [] and chrome.read == []  # looking for the pages used to go through every tab
    assert job("web.open", urls=STORIES)["ok"]
    again = job("web.read", urls=STORIES)
    assert again["ok"] and read_urls(again) == STORIES and set(chrome.visited) <= set(STORIES) and own_untouched(chrome)
    chrome.visited.clear()
    tabs = job("web.read", tabs=True)
    assert read_urls(tabs) == STORIES and set(chrome.visited) <= set(STORIES) and own_untouched(chrome)


def test_the_users_tab_in_front_goes_back_in_front_and_is_not_read(chrome):
    job = Job(NEWS)
    job("web.open", urls=STORIES)
    chrome.front[11] = chrome.named(OWN[4][1])["id"]  # the user went back to their own tab
    out = job("web.read", tabs=True)
    assert read_urls(out) == STORIES and own_untouched(chrome)
    assert chrome.shown(11)["url"] == OWN[4][1] and set(chrome.visited) == {*STORIES, OWN[4][1]}


def test_a_window_of_the_users_is_never_switched(chrome):
    chrome.add("Their other window", "https://family.example.org/a", hwnd=22)
    chrome.add("Its second tab", "https://family.example.org/b", hwnd=22)
    job = Job(NEWS)
    job("web.open", urls=STORIES)
    out = job("web.read", tabs=True)
    assert read_urls(out) == STORIES and not any("family" in u for u in chrome.visited + chrome.read + chrome.fetched)


def test_a_users_tab_whose_name_changed_meanwhile_is_not_visited(chrome):
    job = Job(NEWS)
    job("web.open", urls=STORIES)
    chrome.windows[11][1]["title"] = "(2) New message - vaccine research"
    job("web.read", tabs=True)
    assert set(chrome.visited) <= set(STORIES) and own_untouched(chrome)


def test_without_tab_ids_only_new_tabs_that_look_like_the_pages_are_visited(monkeypatch):
    c = _install(monkeypatch, FakeChrome(ids=False))
    c.titles = {STORIES[0]: "New species discovered this year - Science", STORIES[1]: "science.example.com/article/vaccine",
                STORIES[2]: "You will not believe it"}
    job = Job(NEWS)
    job("web.open", urls=STORIES)
    c.front[11] = c.named(OWN[0][1])["id"]
    c.windows[11][1]["title"] = "(2) New message"
    out = job("web.read", tabs=True)
    assert read_urls(out) == STORIES[:2] and "https://notes.example.org/draft" not in c.visited and own_untouched(c)
    assert out["data"]["not_matched"] == 1  # a name that says nothing about its page: left alone, and said


def test_a_browser_that_restores_its_own_tabs_as_it_starts_does_not_make_them_the_jobs(monkeypatch):
    c = FakeChrome()
    own, c.windows[11] = c.windows[11], []
    _install(monkeypatch, c)
    launch = c.launch

    def starts(b: Any, links: list[str]) -> tuple[bool, str]:
        c.windows[11] = [*own]
        return launch(b, links)

    monkeypatch.setattr(web, "LAUNCH_TABS", starts)
    c.titles = {u: f"{u.rpartition('/')[2].replace('-', ' ')} - Science" for u in STORIES}
    job = Job(NEWS)
    job("web.open", urls=STORIES)
    out = job("web.read", tabs=True)
    assert read_urls(out) == STORIES and set(c.visited) <= set(STORIES) and own_untouched(c)


# --------------------------------------------------------------------------- a tab that can't be matched


def test_a_job_tab_that_shows_another_page_now_is_skipped_and_said(chrome):
    job = Job(NEWS)
    job("web.open", urls=STORIES)
    chrome.named(STORIES[1]).update(url="https://bills.example.org/me", title="My bills")
    out = job("web.read", tabs=True)
    assert read_urls(out) == [STORIES[0], STORIES[2]] and out["data"]["not_matched"] == 1
    assert "1 page opened for this could not be matched to an open tab" in out["summary"]
    assert "https://bills.example.org/me" not in chrome.read + chrome.fetched


def test_a_redirect_on_the_same_site_is_still_the_jobs_tab(chrome):
    job = Job(NEWS)
    job("web.open", urls=STORIES)
    chrome.named(STORIES[1])["url"] = f"{SITE}/2026/12/vaccine-research?from=home"
    out = job("web.read", tabs=True)
    assert out["data"]["read"] == 3 and "not_matched" not in out["data"]


def test_closed_tabs_leave_the_users_alone(chrome):
    job = Job(NEWS)
    job("web.open", urls=STORIES)
    chrome.windows[11] = chrome.windows[11][:5]
    chrome.front[11] = chrome.windows[11][0]["id"]
    out = job("web.read", tabs=True)
    assert not out["ok"] and out["error"] == web_read.NO_JOB_TABS and out["data"]["not_matched"] == 3
    assert chrome.visited == [] and chrome.read == []


def test_a_tab_the_user_switched_to_while_reading_is_not_read_as_the_page(chrome):
    """The selected tab must show its own address before its text is read."""
    job = Job(NEWS)
    job("web.open", urls=STORIES)
    act, calls = chrome.act, []

    def switched(element: Element, action: str) -> Any:
        out = act(element, action)
        calls.append(1)
        if len(calls) > 3:  # after the listing: the user goes back to their own tab at once
            chrome.front[11] = chrome.windows[11][4]["id"]
        return out

    chrome.act = switched
    out = job("web.read", tabs=True)
    assert own_untouched(chrome) and len(read_urls(out)) < 3


def test_nothing_opened_and_nothing_said_about_tabs_reads_none(chrome):
    out = Job("Tell me the news")("web.read", tabs=True)
    assert not out["ok"] and out["error"] == web_read.NO_JOB_TABS and "The user's own tabs were not looked at" in out["summary"]
    assert not Job("Tell me the news")("web.read", list_tabs=True)["ok"] and chrome.visited == []


# --------------------------------------------------------------------------- the user's own tabs, when they ask


def test_summarise_my_open_tabs_still_reads_them(chrome):
    out = Job("Summarise my open tabs")("web.read", tabs=True)
    assert out["ok"] and read_urls(out) == [u for _t, u in OWN]
    assert chrome.shown(11)["url"] == OWN[0][1]  # and theirs is in front again


def test_the_tabs_i_have_open_are_the_users_even_when_the_job_opened_some(chrome):
    job = Job("Open the three stories and summarise them with the tabs I have open")
    job("web.open", urls=STORIES)
    assert read_urls(job("web.read", tabs=True)) == [*(u for _t, u in OWN), *STORIES]


def test_the_open_tabs_are_the_jobs_when_it_opened_some(chrome):
    job = Job("Open the three stories, then summarise the open tabs")
    job("web.open", urls=STORIES)
    assert read_urls(job("web.read", tabs=True)) == STORIES and own_untouched(chrome)


def test_the_second_one_goes_back_to_that_tab_only(chrome):
    job = Job("Which tabs are open?")
    listed = job("web.read", list_tabs=True)["data"]["tabs"]
    assert [t["url"] for t in listed] == [u for _t, u in OWN] and chrome.read == []
    chrome.visited.clear()
    job.says("Read the second one to me")
    out = job("web.read", urls=[listed[1]["url"]])
    assert read_urls(out) == [OWN[1][1]] and set(chrome.visited) <= {OWN[1][1], OWN[0][1]} and chrome.read == [OWN[1][1]]


def test_this_page_is_the_tab_in_front_and_no_other(chrome):
    out = Job("Summarise this page")("web.read", tabs=True)
    assert read_urls(out) == [OWN[0][1]] and chrome.visited == [] and chrome.read == [OWN[0][1]]


def test_mail_and_bank_tabs_stay_out_of_the_users_own_too(chrome):
    chrome.add("Inbox", "https://mail.google.com/mail/u/0/")
    out = Job("Summarise my open tabs")("web.read", tabs=True)
    assert out["data"]["left_out"] == 1 and not any("mail.google" in u for u in chrome.read + chrome.fetched)


# --------------------------------------------------------------------------- more than one request


def test_them_in_the_next_request_are_the_tabs_the_last_one_opened(chrome):
    job = Job("Open these three stories")
    job("web.open", urls=STORIES)
    job.says("Now summarise them")
    assert read_urls(job("web.read", tabs=True)) == STORIES and own_untouched(chrome)


def test_an_earlier_requests_tabs_are_not_read_with_this_ones(chrome):
    job = Job("Open the first story")
    job("web.open", url=STORIES[0])
    job.says(NEWS)
    job("web.open", urls=STORIES[1:])
    assert read_urls(job("web.read", tabs=True)) == STORIES[1:] and STORIES[0] not in chrome.visited


def test_continue_keeps_the_tabs_opened_before(chrome):
    job = Job(NEWS)
    job("web.open", urls=STORIES)
    job.runner.drafts = job.runner.drafts.goes_on("continue")
    assert job("web.open", urls=STORIES)["data"]["already_opened"]
    assert read_urls(job("web.read", tabs=True)) == STORIES and own_untouched(chrome)


def test_a_page_a_search_opened_is_the_jobs_tab(chrome, monkeypatch):
    found = web_results.Found([{"n": 1, "title": TITLES[0], "url": STORIES[0], "host": "science.example.com"}], "browser")
    monkeypatch.setattr(web_results, "READ", lambda *a: found)
    job = Job("Find the story about new species and tell me what it says")
    assert job("web.search", query="new species", open="first")["ok"]
    assert read_urls(job("web.read", tabs=True)) == [STORIES[0]] and own_untouched(chrome)


# --------------------------------------------------------------------------- the words


@pytest.mark.parametrize("about, words", [
    ("mine", "summarise my open tabs"), ("mine", "Summarise the tabs I have open"), ("mine", "what do my Chrome tabs say?"),
    ("mine", "the five articles I've got open, one summary each"), ("mine", "summarise the other open tabs"),
    ("mine", "resume mis pestañas abiertas"), ("mine", "résume les onglets que j'ai ouverts"),
    ("mine", "vat de tabbladen samen die ik open heb"), ("mine", "لخص التبويبات المفتوحة عندي"), ("mine", "لخص التابات اللي فاتحها"),
    ("open", "summarise the open tabs"), ("open", "which tabs are open?"), ("open", "summarise the articles open in my browser"),
    ("open", "resume las pestañas abiertas"), ("open", "résume les onglets ouverts"), ("open", "vat de open tabbladen samen"),
    ("open", "لخص التبويبات المفتوحة"),
    ("front", "what does this article say?"), ("front", "resume esta página"), ("front", "résume cet article"),
    ("front", "vat deze pagina samen"), ("front", "لخص هذه الصفحة"),
    ("", NEWS), ("", "open 5 tabs"), ("", "open these three websites in new tabs and summarise them"),
    ("", "open the top six stories, each in its own tab, and summarise each"), ("", "summarise the stories and open tabs for each"),
    ("", "don't touch my open tabs, find three science stories"), ("", "Close all my tabs, then open the top three stories"),
    ("", "leave my other tabs alone and look up the weather"), ("", "abre cinco noticias, cada una en una pestaña"),
    ("", "no toques mis pestañas abiertas y busca tres noticias"), ("", "ne touche pas à mes onglets, trouve trois articles"),
    ("", "ouvre six articles, chacun dans un onglet"), ("", "open zes nieuwsberichten, elk in een eigen tabblad"),
    ("", "I want the top three stories open in separate tabs, with a summary of each"),
    ("", "افتح ستة أخبار كل واحد في تبويب منفصل ولخص كل واحد"),
])
def test_what_the_words_say_about_open_tabs(about, words):
    assert web_tabs.asked(words) == about


def test_the_notes_hold_no_tab_of_the_users_on_disk_or_in_the_log(chrome, caplog):
    import logging

    with caplog.at_level(logging.DEBUG, logger="voxling"):
        job = Job(NEWS)
        job("web.open", urls=STORIES)
        job("web.read", tabs=True)
    said = " ".join(r.getMessage() for r in caplog.records)
    assert not any(title in said or url.split("//")[1].rstrip("/") in said for title, url in OWN)
