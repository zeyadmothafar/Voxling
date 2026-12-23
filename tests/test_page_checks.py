"""A site that shows a check instead of its page: the user is told so in one sentence, and the job goes on after it.

23 Dec 2026: Reuters wanted to check that the visitor is human. ``web.links`` found nothing, the job ended with "no
stories", and the user had to work out by themself what stood in the way. Voxling never does such a check: it asks the
user to do it in the open tab, and the same job goes on from there. Browser, Word and text model are fakes here.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.test_articles_to_docs import word_docs  # noqa: F401
from tests.test_skill_summaries import ARTICLES, model  # noqa: F401
from tests.test_skills_office import com  # noqa: F401
from tests.test_web_links import (REQUEST, TOP6, FakeBrowser, _show, browser_and_strip, call, links, runner,  # noqa: F401
                                  screen_rows, site, story_url)
from voxling.skills import web_links, web_read
from voxling.skills.runner import ASKING, DONE, DraftTracker

DATADOME = {"name": "reuters.com", "url": "https://www.reuters.com/", "rows": [], "text": (
    "Verification Required\nSlide right to complete the puzzle.\nWe want to make sure it is actually you we are dealing "
    "with and not a robot.\nWhy is this verification required? Something about the behaviour of the browser has caught "
    "our attention.")}


@pytest.mark.parametrize("url,title,text,count,wall", [
    ("https://www.reuters.com/", "reuters.com", DATADOME["text"], 0, "human"),
    ("https://geo.captcha-delivery.com/captcha/?cid=1", "", "", 0, "human"),
    ("https://news.test/", "Just a moment...", "", 0, "human"),
    ("https://news.test/", "news.test", "Verify you are human by completing the action below.", 2, "human"),
    ("https://news.test/", "news.test", "Verifying you are human. This may take a few seconds.", 0, "human"),
    ("https://news.test/", "news.test", "Press & Hold to confirm you are a human (and not a bot).", 1, "human"),
    ("https://www.google.com/sorry/index?continue=x", "", "Our systems have detected unusual traffic", 1, "human"),
    ("https://news.test/", "", "I'm not a robot reCAPTCHA Privacy Terms", 2, "human"),
    ("https://news.test/", "", "Verifica que eres humano para continuar", 0, "human"),
    ("https://news.test/", "", "Vérifiez que vous êtes humain", 0, "human"),
    ("https://news.test/", "", "Controleer of je een mens bent", 0, "human"),
    ("https://news.test/", "", "تحقق من أنك إنسان", 0, "human"),
    ("https://consent.yahoo.com/v2/collectConsent", "Yahoo", "", 4, "cookies"),
    ("https://news.test/", "", "Before you continue. We use cookies. Reject all Accept all", 3, "cookies"),
    ("https://news.test/", "", "Nous utilisons des cookies. Tout refuser Tout accepter", 3, "cookies"),
    ("https://news.test/login?next=/", "Log in", "Email Password", 5, "signin"),
    ("https://news.test/", "", "Sign in to continue reading", 6, "signin"),
    ("https://news.test/", "", "Inicia sesión para seguir leyendo", 6, "signin"),
    # pages like any other
    ("https://news.test/", "Test News", "River plan agreed. Market opens. Sign in. Subscribe.", 300, ""),
    ("https://news.test/", "Test News", "Stories. We use cookies. Cookie settings. Accept all", 120, ""),
    ("https://news.test/robots", "How websites tell a robot from a human", "Many sites ask: are you human?", 180, ""),
    ("https://news.test/empty", "Empty", "There is nothing here today.", 1, ""),
    ("https://news.test/", "", "", 0, ""),
])
def test_a_check_is_told_apart_from_a_page_without_stories(url, title, text, count, wall):
    assert web_links.wall_of(url, title, text, count) == wall


def test_the_user_is_asked_to_do_the_check_in_the_open_tab(monkeypatch):
    _show(monkeypatch, FakeBrowser([DATADOME]))
    out = links(kind="articles", count=6)
    assert not out.ok and out.data["wall"] == "human" and out.data["ask_user"] is True
    assert out.data["question"] == web_links.WALLS["human"] == out.error
    assert "Never do such a check for them" in out.summary and "nothing they have said before is asked again" in out.summary


def test_the_checks_own_help_links_are_not_the_pages_links(monkeypatch):
    rows = [("Privacy", "https://www.reuters.com/privacy", (0, 900, 80, 920), False)]
    _show(monkeypatch, FakeBrowser([{**DATADOME, "rows": rows}]))
    assert links(kind="all").data["wall"] == "human"


def test_a_page_the_browser_shows_nothing_of_and_the_site_refuses_is_asked_about(monkeypatch):
    _show(monkeypatch, FakeBrowser([{"name": "news.test", "url": "https://news.test/", "rows": []}]))

    def refused(client, url, *, local_ok=()):
        raise web_read.FetchFailed(web_read.REFUSED, 401)

    monkeypatch.setattr(web_read, "fetch", refused)
    out = links(kind="articles", count=6)
    assert out.data["wall"] == "blocked" and out.data["question"] == web_links.WALLS["blocked"]
    # Only fetched, not open anywhere: there is no tab yet in which the user could do anything.
    out = links(kind="articles", count=6, url="https://news.test/")
    assert not out.ok and "wall" not in out.data and "Open it in the browser with web.open" in out.summary


def test_every_sentence_is_translated_and_its_word_continues_the_work():
    from tests.going_on_cases import NEWS
    from voxling.brain.live.asked import OPEN, goes_on
    from voxling.ui.i18n import load_catalogue

    said = {"en": "continue", "ar": "كمّل", "es": "continúa", "fr": "continue", "nl": "ga door"}
    for lang, word in said.items():
        for text in web_links.WALLS.values():
            shown = text if lang == "en" else load_catalogue(lang)[text]
            assert word in shown, (lang, shown)
        assert goes_on(word, NEWS, OPEN), lang


# =========================================================================== the whole job


def test_the_front_page_checks_first_then_the_job_makes_all_six_and_the_place_is_asked_once(
        com, runner, word_docs, site, browser_and_strip, model, monkeypatch):
    browser, strip = browser_and_strip
    real = web_read.fetch

    def refused(client, url, *, local_ok=()):
        raise web_read.FetchFailed(web_read.REFUSED, 401)

    monkeypatch.setattr(web_read, "fetch", refused)
    page = browser.tabs[0]
    browser.tabs[0] = {**DATADOME, "url": page["url"]}
    runner.drafts = DraftTracker(REQUEST)
    asking = call(runner, ARTICLES, count=6)
    assert asking["status"] == ASKING and asking["data"]["needs_place"] is True
    assert runner.drafts.save.hear("your Voxling folder")
    check = call(runner, ARTICLES, count=6)
    assert check["status"] == ASKING and check["data"]["wall"] == "human" and "needs_place" not in check["data"]
    assert check["data"]["question"] == web_links.WALLS["human"] and strip.launches == [] and not model.requests
    assert "call web.articles_to_docs again with the same arguments" in check["summary"]
    browser.tabs[0] = page  # the user did the check
    monkeypatch.setattr(web_read, "fetch", real)
    runner.drafts = runner.drafts.goes_on("I verified the access. Continue with your job.")
    done = call(runner, ARTICLES, count=6)
    assert done["status"] == DONE and done["data"]["made"] == 6, done["summary"]


def test_the_stories_own_tabs_check_and_the_same_stories_go_on(com, runner, word_docs, site, browser_and_strip, model,
                                                              monkeypatch):
    browser, strip = browser_and_strip
    runner.drafts = DraftTracker(REQUEST + " Save them in my Voxling folder.")
    real = web_read.fetch

    def refused(client, url, *, local_ok=()):
        raise web_read.FetchFailed(web_read.REFUSED, 403)

    monkeypatch.setattr(web_read, "fetch", refused)
    launch = strip.launch

    def opened(*args, **kw):
        browser.tabs.append({**DATADOME, "url": story_url(site, 0)})
        browser.front = 1
        return launch(*args, **kw)

    monkeypatch.setattr("voxling.skills.web.LAUNCH_TABS", opened)
    check = call(runner, ARTICLES, count=6)
    assert check["status"] == ASKING and check["data"]["wall"] == "human", check
    assert check["data"]["failed_step"] == "web.read" and not model.requests
    monkeypatch.setattr(web_read, "fetch", real)
    browser.tabs[1] = {"name": TOP6[0], "url": story_url(site, 0), "rows": []}
    runner.drafts = runner.drafts.goes_on("done, continue")
    done = call(runner, ARTICLES, count=6)
    assert done["status"] == DONE and done["data"]["made"] == 6, done["summary"]
    assert [l["text"] for l in done["data"]["links"]] == TOP6 and len(strip.launches) == 1  # the same stories and tabs
