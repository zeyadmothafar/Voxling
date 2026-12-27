"""Where the news of "the top six news articles, a Word document each" comes from (27 Dec 2026).

The request named Yahoo News. The browser showed a cloud console, so ``web.articles_to_docs`` found "0 articles of 12 links"
there and the job ended without having opened a news site. Now the site that was named is read, and opened when it does not
hand its stories out; with none named and no stories in front the user is asked once, together with where to save.

The web, the browser and both text models are the stand-ins of ``test_docs_speed``: no real site is asked and nothing opens.
"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from tests.test_articles_to_docs import word_docs  # noqa: F401
from tests.test_docs_speed import STORIES, URLS, a_call, run, runner, world  # noqa: F401
from tests.test_skills_office import com, ctx  # noqa: F401
from voxling.brain.live import asked
from voxling.skills import chains, news_sites
from voxling.skills.base import SkillResult
from voxling.skills.runner import ASKING, DONE, FAILED, DraftTracker

YAHOO, BBC = "https://www.yahoo.com/news/", "https://www.bbc.com/news"
SITED = ("Can you open the top six news articles on Yahoo News? Open each one of them in a separate page. And then summarize each one "
         "of them and put each of the summaries in a separate new Word document.")
SITELESS = "Get the top six news stories and put a summary of each in a separate Word document"
CONSOLE = "https://console.example.com/#home"


class Pages:
    """The page in front, the sites that hand their stories out to a plain request, and the ones that only show them open."""

    def __init__(self, world: Any, monkeypatch: Any, *, front: str = CONSOLE, fetched: tuple[str, ...] = (), shown: tuple[str, ...] = (),
                 stories: tuple[str, ...] = (), loads_after: int = 0) -> None:
        self.front, self.fetched, self.shown, self.stories, self.loads_after = front, fetched, shown, stories, loads_after
        self.asked: list[str] = []  # each web.links call: the address it was given, "" for the page in front
        self.sites: list[str] = []  # the sites opened in the browser
        world.web.links, open_stories = self.links, world.web.open

        async def open_(args: dict, ctx: Any) -> SkillResult:
            if args.get("url"):
                world.web.calls.append("web.open")
                self.sites.append(args["url"])
                self.front = args["url"]
                return SkillResult(True, "Opened it.", {"url": args["url"]}, verified=True)
            return await open_stories(args, ctx)

        world.web.open = open_
        world.web.install(world.runner)
        titles = {YAHOO: "Yahoo News - Latest", BBC: "Home - BBC News"}
        monkeypatch.setattr(chains, "_front_title", lambda: titles.get(self.front, "Home - Console"))
        monkeypatch.setattr(chains, "SITE_LOOK_S", 0.0)
        self.calls = world.web.calls

    async def links(self, args: dict, ctx: Any) -> SkillResult:
        self.calls.append("web.links")
        url, count = str(args.get("url") or ""), int(args.get("count") or 6)
        self.asked.append(url)
        ok = url in self.fetched if url else self.front in (*self.shown, *self.stories)
        if ok and not url and self.loads_after:
            self.loads_after, ok = self.loads_after - 1, False
        page = {"page_url": url or self.front, "page_title": "News"}
        if not ok:
            return SkillResult(False, "Found no news stories.", {"links": [], **page}, error="none")
        return SkillResult(True, f"{count} stories.", {"links": [{"n": i + 1, "text": STORIES[i][0], "url": URLS[i]} for i in range(count)], **page},
                           verified=True)


def documents(world: Any) -> int:
    return len(list(world.desktop.glob("*.docx")))


def ask(world: Any, request: str, **args: Any) -> dict:
    world.runner.drafts = DraftTracker(request)
    return run(a_call(world.runner, "web.articles_to_docs", count=6, **args))


# --------------------------------------------------------------------------- a site was named


def test_the_named_site_is_read_and_not_the_page_that_happens_to_be_in_front(world, monkeypatch):
    pages = Pages(world, monkeypatch, fetched=(YAHOO,))
    out = ask(world, SITED + " Save them on my desktop.")
    assert out["status"] == DONE and out["data"]["made"] == 6 and documents(world) == 6, out["summary"]
    assert pages.asked == [YAHOO] and pages.sites == []


def test_stories_of_another_site_in_front_are_not_taken_for_the_named_ones(world, monkeypatch):
    pages = Pages(world, monkeypatch, front=BBC, stories=(BBC,), fetched=(YAHOO,))
    assert ask(world, SITED + " Save them on my desktop.")["status"] == DONE
    assert pages.asked == [YAHOO]


def test_a_site_that_refuses_a_plain_request_is_opened_and_read_there(world, monkeypatch):
    pages = Pages(world, monkeypatch, shown=(YAHOO,), loads_after=2)
    out = ask(world, SITED + " Save them on my desktop.")
    assert out["status"] == DONE and out["data"]["made"] == 6 and documents(world) == 6, out["summary"]
    assert pages.sites == [YAHOO] and pages.asked == [YAHOO, "", "", ""]  # fetched, then looked at until it had loaded


def test_the_named_site_in_front_already_is_used_as_it_is(world, monkeypatch):
    pages = Pages(world, monkeypatch, front=YAHOO, stories=(YAHOO,))
    assert ask(world, SITED + " Save them on my desktop.")["status"] == DONE
    assert pages.asked == [""] and pages.sites == []


def test_a_site_that_shows_no_stories_even_when_open_is_told_by_name(world, monkeypatch):
    monkeypatch.setattr(chains, "SITE_WAIT_S", 0.05)
    pages = Pages(world, monkeypatch)
    out = ask(world, SITED + " Save them on my desktop.")
    assert out["status"] == FAILED and "www.yahoo.com is open in the browser" in out["summary"] and documents(world) == 0
    assert pages.sites == [YAHOO]


def test_the_owners_job_the_place_is_asked_and_the_named_site_is_read_meanwhile(world, monkeypatch):
    """His words named no place, so that one question is right; the answer then ends the job, and nothing is asked twice."""
    pages = Pages(world, monkeypatch, fetched=(YAHOO,))

    async def main() -> tuple[dict, dict]:
        world.runner.drafts = DraftTracker(SITED)
        first = await a_call(world.runner, "web.articles_to_docs", count=6)
        assert world.runner.drafts.save.hear("Save them on desktop.")
        return first, await a_call(world.runner, "web.articles_to_docs", count=6)

    first, done = run(main())
    assert first["status"] == ASKING and first["data"]["needs_place"] is True and first["data"]["preparing"] is True
    assert "which_site" not in first["data"]
    assert done["status"] == DONE and documents(world) == 6 and pages.asked == [YAHOO], done["summary"]


def test_nothing_is_opened_while_the_place_is_being_asked(world, monkeypatch):
    pages = Pages(world, monkeypatch, shown=(YAHOO,))

    async def main() -> tuple[list[str], dict]:
        world.runner.drafts = DraftTracker(SITED)
        await a_call(world.runner, "web.articles_to_docs", count=6)
        await asyncio.sleep(0.05)
        during = list(pages.sites)
        assert world.runner.drafts.save.hear("on the desktop")
        return during, await a_call(world.runner, "web.articles_to_docs", count=6)

    during, done = run(main())
    assert during == [] and pages.sites == [YAHOO] and done["status"] == DONE and documents(world) == 6


def test_a_page_the_call_names_itself_counts_before_the_words(world, monkeypatch):
    pages = Pages(world, monkeypatch, fetched=(BBC,))
    assert ask(world, SITED + " Save them on my desktop.", url=BBC)["status"] == DONE
    assert pages.asked == [BBC]


def test_two_sites_are_two_calls(world, monkeypatch):
    pages = Pages(world, monkeypatch, fetched=(YAHOO, BBC))
    out = ask(world, "Take the top six news from Yahoo and the BBC, a Word document for each on my desktop")
    assert not out["ok"] and YAHOO in out["summary"] and BBC in out["summary"] and pages.asked == []


# --------------------------------------------------------------------------- no site was named


def test_with_no_site_and_no_stories_in_front_the_site_and_the_place_are_one_question(world, monkeypatch):
    pages = Pages(world, monkeypatch, fetched=(BBC,))
    out = ask(world, SITELESS)
    assert out["status"] == ASKING and out["data"]["question"] == asked.WHICH_SITE_AND_PLACE and out["data"]["needs_place"] is True
    assert "BBC News, Reuters, Yahoo News" in out["summary"] and "Never pick one yourself" in out["summary"]
    assert pages.sites == [] and documents(world) == 0
    world.runner.drafts.save.hear("BBC, on the desktop")
    world.runner.drafts.said("BBC, on the desktop")
    done = run(a_call(world.runner, "web.articles_to_docs", count=6))
    assert done["status"] == DONE and documents(world) == 6 and pages.asked == ["", BBC], done["summary"]


def test_a_place_that_was_named_is_not_asked_for_again(world, monkeypatch):
    pages = Pages(world, monkeypatch, fetched=(BBC,))
    out = ask(world, SITELESS + " on my desktop")
    assert out["status"] == ASKING and out["data"]["question"] == asked.WHICH_NEWS_SITE and "needs_place" not in out["data"]
    world.runner.drafts = world.runner.drafts.goes_on("The BBC please")
    done = run(a_call(world.runner, "web.articles_to_docs", count=6))
    assert done["status"] == DONE and documents(world) == 6 and pages.asked == ["", BBC], done["summary"]


def test_the_typed_answer_names_the_site_and_the_question_does_not(world, monkeypatch):
    pages = Pages(world, monkeypatch, fetched=(BBC,))
    question = "BBC News, Reuters or Yahoo News?"
    typed = f'{SITELESS} on my desktop\n(You asked: "{question}" The user answered: "{{}}")'
    assert ask(world, typed.format("BBC"))["status"] == DONE and pages.asked == [BBC]
    world.runner.opened_tabs.clear()
    out = ask(world, typed.format("the first one"))
    assert out["status"] == FAILED and "Do not ask again" in out["summary"] and "url" in out["summary"]


def test_the_site_is_asked_for_once_in_a_conversation(world, monkeypatch):
    pages = Pages(world, monkeypatch, fetched=(BBC,))
    assert ask(world, SITELESS + " on my desktop")["status"] == ASKING
    assert ask(world, "The top six from the BBC, a Word document for each on my desktop")["status"] == DONE
    world.runner.opened_tabs.pop(chains.ARTICLES_KEY)
    again = ask(world, SITELESS + " on my desktop")
    assert again["status"] == DONE and pages.asked[-2:] == ["", BBC], again["summary"]


def test_a_news_page_in_front_is_used_and_nothing_is_asked(world, monkeypatch):
    pages = Pages(world, monkeypatch, front=BBC, stories=(BBC,))
    assert ask(world, SITELESS + " on my desktop")["status"] == DONE
    assert pages.asked == [""]  # looked at once


def test_a_saved_preference_is_used_instead_of_a_question(world, monkeypatch):
    pages = Pages(world, monkeypatch, fetched=(BBC,))
    remembers(world, "Short answers.\nTakes the news from the BBC.")
    assert ask(world, SITELESS + " on my desktop")["status"] == DONE and pages.asked == ["", BBC]


def remembers(world: Any, preferences: str, *, enabled: bool = True, shared: bool = True) -> None:
    """The saved preferences, with memory on or off and shared with an online model or not (the real gate decides)."""
    from voxling.brain import memory

    assert memory.save_preferences(preferences)
    world.runner.settings.memory_enabled, world.runner.settings.memory_cloud = enabled, shared
    world.runner.settings.history_enabled = True


@pytest.mark.parametrize("how", ["memory off", "not shared", "private"])
def test_what_voxling_keeps_about_the_user_stays_unread_when_they_turned_it_off(world, monkeypatch, how):
    from voxling.core import private

    pages = Pages(world, monkeypatch, fetched=(BBC,))
    remembers(world, "Takes the news from the BBC.", enabled=how != "memory off", shared=how != "not shared")
    if how == "private":
        monkeypatch.setattr(private, "active", lambda: True)
    out = ask(world, SITELESS + " on my desktop")
    assert out["status"] == ASKING and out["data"]["which_site"] is True and pages.asked == [""]
    assert BBC not in str(out)


def test_when_they_mean_the_page_in_front_no_site_is_offered(world, monkeypatch):
    Pages(world, monkeypatch)
    out = ask(world, "Take the six news at the top of this page, a Word document for each on my desktop")
    assert out["status"] == FAILED and out["data"]["failed_step"] == "web.links"


# --------------------------------------------------------------------------- a site Voxling does not know

UNKNOWN = "Open Example News, take the top six, a Word document for each"


@pytest.mark.parametrize("answer, page", [("example.com/news", "https://example.com/news"), ("It's example dot com", "https://example.com/"),
                                          ("then take the BBC", BBC)])
def test_an_unknown_site_is_said_and_asked_about_never_the_page_in_front(world, monkeypatch, answer, page):
    pages = Pages(world, monkeypatch, front=BBC, stories=(BBC,), fetched=(page,))  # another site's stories are in front
    out = ask(world, UNKNOWN + " on my desktop")
    assert out["status"] == ASKING and "does not know where Example News is" in out["data"]["question"], out
    assert "Never guess its address" in out["summary"] and "needs_place" not in out["data"]
    assert pages.asked == [] and pages.sites == [] and documents(world) == 0
    world.runner.drafts = world.runner.drafts.goes_on(answer)
    done = run(a_call(world.runner, "web.articles_to_docs", count=6))
    assert done["status"] == DONE and documents(world) == 6, done["summary"]
    assert pages.asked == ([""] if page == BBC else [page])  # the BBC is in front already


def test_an_unknown_site_and_an_open_place_are_asked_about_together(world, monkeypatch):
    Pages(world, monkeypatch)
    out = ask(world, UNKNOWN)
    assert out["data"]["needs_place"] is True and "in the same breath where to save" in out["summary"]


def test_an_unknown_site_that_is_in_front_is_used(world, monkeypatch):
    pages = Pages(world, monkeypatch, front=CONSOLE, stories=(CONSOLE,))
    monkeypatch.setattr(chains, "_front_title", lambda: "Example News | Top stories - Google Chrome")
    assert ask(world, UNKNOWN + " on my desktop")["status"] == DONE and pages.asked == [""]


@pytest.mark.parametrize("line, name", [
    ("open example news and take six", "Example News"), ("the top six from the springfield herald", "Springfield Herald"),
    ("open the latest tech news", ""), ("open the top six news stories", ""), ("get me the news from today", ""), ("open world news", ""),
    ("read the news on my screen", ""), (SITELESS, ""), ("open it three times", "")])
def test_the_name_of_a_site_that_is_not_in_the_list(line, name):
    assert news_sites.unknown_name(line) == name


# --------------------------------------------------------------------------- the words


@pytest.mark.parametrize("line, sites", [
    (SITED, [YAHOO]), ("open bbc and take the top six", [BBC]), ("the news from bbc.com", [BBC]),
    ("the top six on example.com/news", ["https://example.com/news"]),
    ("Abre Yahoo Noticias y toma las seis noticias principales", [YAHOO]), ("Prends les six premiers articles sur Le Monde", ["https://www.lemonde.fr/"]),
    ("Pak de zes belangrijkste artikelen van NOS", ["https://nos.nl/"]), ("افتح ياهو نيوز وخذ أهم ست أخبار", [YAHOO]),
    ("أهم ست أخبار من الجزيرة", ["https://www.aljazeera.net/"]), ("not Yahoo, the BBC", [BBC]), ("the news from Yahoo and the BBC", [YAHOO, BBC]),
    # no source
    (SITELESS, []), ("the top news about Reuters", []), ("email the news to CNN", []), ("send the top news to bob@example.com", []),
    ("open my Yahoo mail", []), ("résume un de nos articles", []), ("the news on wired headphones", [])])
def test_the_site_a_line_names(line, sites):
    assert news_sites.named([line]) == sites
    assert news_sites.named([line.casefold()]) == sites


def test_the_newest_line_that_names_a_site_counts():
    assert news_sites.named([SITED, "no, the BBC", "on the desktop"]) == [BBC]


@pytest.mark.parametrize("line, yes", [("the second one", True), ("you pick", True), ("La primera", True), ("de tweede", True), ("BBC", False),
                                       (SITELESS, False), (SITED, False)])
def test_a_choice_without_a_name(line, yes):
    assert news_sites.chosen_otherwise([line]) is yes


def test_every_address_in_the_list_is_a_plain_https_front_page():
    for names, url in news_sites._SITES:
        assert url.startswith("https://") and url.endswith(("/", "news", "arabic", "mundo", "international")), (names, url)


@pytest.mark.parametrize("args, where", [({}, "stories, open"), ({"url": YAHOO}, "stories on yahoo.com, open"), ({"tab": "News"}, 'the tab "News"')])
def test_the_step_never_says_the_page_in_front(args, where):
    from voxling.skills.base import REGISTRY

    said = REGISTRY["web.articles_to_docs"].describe({"count": 6, **args})
    assert where in said and "page in front" not in said


def test_web_links_sends_the_worker_to_the_named_site(monkeypatch):
    from tests.test_web_links import FakeBrowser, _show
    from voxling.skills.base import REGISTRY, SkillContext

    _show(monkeypatch, FakeBrowser([{"name": "Home - Console", "url": CONSOLE, "rows": [("All services", CONSOLE, (0, 0, 80, 20), False)]}]))
    out = asyncio.run(REGISTRY["web.links"].run({"kind": "articles", "count": 6}, SkillContext(settings=None, request=SITED.casefold())))
    assert not out.ok and f"url {YAHOO}" in out.summary and "Do not ask which page" in out.summary


# --------------------------------------------------------------------------- in a conversation


def test_both_halves_of_the_spoken_answer_reach_the_job(monkeypatch):
    """"BBC, on the desktop" answers where to save, and its other half names the site for the same request."""
    from tests import test_live_session as live
    from tests.test_asked import _say
    from tests.test_live_job_brain import _brain
    from tests.test_live_job_worker import ScriptModel

    async def main() -> None:
        h, _ = _brain(monkeypatch, ScriptModel([]), {})
        await h.session.start()
        await _say(h, SITELESS)
        drafts = h.session.tools.skills.drafts
        drafts.save.asked, drafts.save.question = True, asked.WHICH_SITE_AND_PLACE
        await _say(h, "BBC, on the desktop", voxling="Which news site, and where should I save them?")
        now = h.session.tools.skills.drafts
        assert now is drafts and now.save.heard.value == "Desktop" and news_sites.named(now.lines) == [BBC]
        assert now.asked["documents"] == 6
        await h.session.stop()

    live.run(main())
