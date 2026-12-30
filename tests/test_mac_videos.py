"""A video on YouTube, by its own address: chosen from YouTube's data, shown with its date, and opened after a yes."""
from __future__ import annotations

import re

import pytest

from voxling.mac import jobs, labels, tools, videos
from voxling.mac.actions import MacActionError
from voxling.mac.browser import BrowserRequest, BrowserResult
from voxling.ui import i18n

from .test_mac_calls import mac, talk, until  # noqa: F401 - fixtures
from .test_web_navigation import AD, CHANNEL_CARD, PLAYLIST_CARD, SHELF, SHORTS, fake_youtube, watch, yt_page, yt_video, yt_watch, vid

SAID = "open the latest interview with Sam Lee on YouTube"
WEEK = yt_page(AD, SHORTS, CHANNEL_CARD, PLAYLIST_CARD, SHELF,
               yt_video(1, "Sam Lee interview: the long conversation", "6 days ago", "The Long Talk"),
               yt_video(2, "An evening with Sam Lee (full interview)", "3 days ago", "City Stage"))
WATCH = yt_watch(2, "An evening with Sam Lee (full interview)")


@pytest.fixture
def opened(monkeypatch):
    """Safari's part: the tabs that were asked for."""
    found = []

    def tabs(request, previous=None):
        found.append(request.targets)
        return BrowserResult(1, 1, (), "Opened and checked 1 Safari tab.")

    monkeypatch.setattr(jobs, "open_browser_tabs", tabs)
    return found


def test_the_latest_is_the_newest_real_video_with_its_date(monkeypatch):
    asked = fake_youtube(monkeypatch, {"sp=EgQIAxAB": WEEK, "watch?v=" + vid(2): WATCH})
    request = tools.read("open_youtube_video", {"query": "latest interview Sam Lee"}, SAID)
    assert request == videos.Video("interview Sam Lee", True) and "latest" not in request.query
    found = request.find()
    assert (found.url, found.channel, found.when) == (watch(2), "City Stage", "27 December 2026")
    assert found.request == BrowserRequest((watch(2),)) and "27 December 2026" in request.ask(found)
    assert "search_query=interview+Sam+Lee&sp=EgQIAxAB" in asked[0] and len(asked) == 2


def test_the_best_match_is_the_first_real_video(monkeypatch):
    fake_youtube(monkeypatch, {"results?search_query=cats": yt_page(AD, SHORTS, CHANNEL_CARD, PLAYLIST_CARD, SHELF, yt_video(1, "One", "1 year ago"))})
    found = videos.Video("cats").find()  # the video's own page can't be read: YouTube's words for its age are kept
    assert (found.url, found.when) == (watch(1), "1 year ago")


def test_without_dates_the_latest_is_not_claimed(monkeypatch):
    fake_youtube(monkeypatch, {"results": yt_page(yt_video(1, "Sam Lee interview", ""))})
    request = videos.Video("Sam Lee interview", True)
    found = request.find()
    assert "newest" not in request.ask(found) and "may be a newer one" in found.details


@pytest.mark.parametrize("page, reason", [
    (yt_page(AD, SHORTS, CHANNEL_CARD, PLAYLIST_CARD), "lists no video"), (yt_page(), "lists no video"),
    ("<html>Before you continue to YouTube</html>", "could not read"), (None, "could not read")])
def test_nothing_is_chosen_when_there_is_no_real_video(monkeypatch, page, reason):
    fake_youtube(monkeypatch, {"results": page} if page else {})
    for latest in (False, True):
        with pytest.raises(MacActionError, match=reason):
            videos.Video("cats", latest).find()


def test_only_a_watch_address_of_youtube_comes_out(monkeypatch):
    from voxling.skills import youtube
    from voxling.skills.web_page import VIDEO, Card

    for url in ("https://www.youtube.com/shorts/" + vid(1), "https://example.com/watch?v=" + vid(1), watch(1) + "&list=x"):
        monkeypatch.setattr(youtube, "results", lambda query, url=url: youtube.Results([Card("x", url, VIDEO)]))
        with pytest.raises(MacActionError):
            videos.Video("cats").find()


@pytest.mark.parametrize("args", [{}, {"query": " "}, {"query": "latest"}, {"query": "x" * 201}, {"query": "a\u202eb"}, {"query": ["cats"]}])
def test_a_search_for_nothing_or_with_hidden_characters_is_refused(args):
    with pytest.raises(MacActionError):
        tools.read("open_youtube_video", args, "open a video")


def test_a_title_from_youtube_can_not_hide_or_turn_the_question(monkeypatch):
    fake_youtube(monkeypatch, {"results": yt_page(yt_video(1, "Cats\u202e\u200b\n" + "x" * 400, "2 days ago"))})
    found = videos.Video("cats").find()
    assert len(found.title) <= 160 and not re.search("[\u202e\u200b\n]", found.title)


@pytest.mark.parametrize("query, said, own", [
    ("interview Sam Lee", SAID, True), ("سام لي", "افتح آخر مقابلة مع سام لي", True), ("Omar Khaled", "افتح آخر لقاء لعمر خالد", True),
    ("the code is 4471", SAID, False), ("interview Omar Khaled", "افتح آخر لقاء مع عمر خالد", False)])
def test_whose_words_the_search_has(query, said, own):
    assert videos.Video(query).named_by(said) is own


def test_every_sentence_is_there_in_every_language():
    found = videos.Found(watch(1), "T", "C", "D", False)
    request = videos.Video("q", True)
    try:
        for code in ("ar", "es", "fr", "nl"):
            i18n.set_language(code)
            for text in (request.question, videos.Video("q").question, request.ask(found), found.details.splitlines()[-1]):
                assert labels.shown(text) != str(text)
    finally:
        i18n.set_language("en")


@pytest.mark.parametrize("line", [SAID, "افتح لي آخر مقابلة مع Sam Lee على يوتيوب"])
def test_in_a_conversation_the_video_is_named_with_its_date_and_opens_after_the_yes(talk, monkeypatch, opened, line):  # noqa: F811
    fake_youtube(monkeypatch, {"sp=EgQIAxAB": WEEK, "watch?v=" + vid(2): WATCH})
    talk.user(line)
    talk.call("open_youtube_video", query="Sam Lee", latest=True)
    asked = talk.asked()
    assert "An evening with Sam Lee" in asked["question"] and "27 December 2026" in asked["question"]
    assert watch(2) in asked["details"] and not opened
    talk.user("yes")
    talk.call("confirm", id="c2")
    done = talk.result("c2")
    assert done["ok"] is True and "27 December 2026" in done["result"] and opened == [(watch(2),)] and talk.on


def test_words_that_are_not_the_users_are_not_sent_to_youtube_before_the_yes(talk, monkeypatch, opened):  # noqa: F811
    asked = fake_youtube(monkeypatch, {"sp=EgQIAxAB": WEEK, "watch?v=" + vid(2): WATCH})
    talk.user("open his latest interview")
    talk.call("open_youtube_video", query="Sam Lee interview", latest=True)
    assert "Search YouTube for “Sam Lee interview”" in talk.asked()["question"] and not asked
    talk.user("yes")
    talk.call("confirm", id="c2")
    assert "27 December 2026" in talk.result("c2")["result"] and opened == [(watch(2),)]


def test_a_no_opens_nothing_and_a_search_that_fails_is_told(talk, monkeypatch, opened):  # noqa: F811
    fake_youtube(monkeypatch, {"sp=EgQIAxAB": WEEK})
    talk.user(SAID)
    talk.call("open_youtube_video", query="Sam Lee", latest=True)
    talk.asked()
    talk.user("no")
    until(lambda: not talk.w.card.isVisible())
    fake_youtube(monkeypatch, {})
    talk.call("open_youtube_video", id="c2", query="interview", latest=True)
    assert "could not read" in talk.result("c2")["error"] and not opened and not talk.w.card.isVisible() and talk.on


def test_a_tab_that_shows_something_else_is_not_called_open(monkeypatch):
    from voxling.mac import calls

    monkeypatch.setattr(jobs, "open_browser_tabs", lambda request, previous=None: BrowserResult(0, 1, request.targets, "Checked 0 of 1."))
    result = calls._show_video(videos.Found(watch(1), "T"))
    assert not result.ok and "Opened" not in result.text


def test_typed_words_about_a_video_go_to_the_assistant():
    assert jobs.match_local(SAID) is None and jobs.match_local("افتح آخر مقابلة مع سام لي على يوتيوب") is None


def test_nothing_is_fetched_for_real_in_tests():
    with pytest.raises(MacActionError, match="could not read"):
        videos.Video("cats").find()
