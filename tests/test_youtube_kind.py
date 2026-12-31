"""The kind of video asked for decides which one opens (31 Dec 2026).

"The latest interview with <a founder>" opened a news clip of 5:46 about the founder's company: the newest video that held
the name had won. Here the results are made up (people, channels and titles), the decision model is a stand-in, and
nothing goes over the network.
"""
from __future__ import annotations

import pytest

from tests.test_web_navigation import (  # the stand-ins of the search tests: YouTube's data, the browser
    AD, TODAY, Nav, _show, ctx, fake_youtube, run, vid, watch, yt_page, yt_video, yt_watch)
from voxling.brain.decide import Answer
from voxling.skills import web, web_results, youtube, youtube_kind as yk
from voxling.skills.web_page import VIDEO, Card
from voxling.skills.youtube_kind import ABOUT, LIKELY, OFF, SURE, WEAK

NAME = "Elena Marsh"


def video(n: int, title: str, when: str, channel: str = "A channel", length: str = "41:07", **more):
    return yt_video(n, title, when, channel, lengthText={"simpleText": length}, **more)


CLIP = video(1, "Elena Marsh's Orbital faces new questions over chip deal", "2 days ago", "Daily News Channel", "5:46")
STORY = video(2, "How Elena Marsh built Orbital: the untold story", "1 day ago", "Business Tales", "24:10")
SHORT_CUT = video(3, "Elena Marsh interview: best moments", "3 days ago", "Clips Daily", "7:12")
REAL = video(4, "Elena Marsh: full interview with The Long Table", "3 weeks ago", "The Long Table", "1:12:03")
OLDER = video(5, "An interview with Elena Marsh", "5 months ago", "City Stage", "38:00")
UNSAID = video(6, "Elena Marsh on what comes after chips", "9 days ago", "Paper Summit", "31:00")
OTHER = video(7, "Interview with Dana Marsh, gardener", "1 day ago", "Green Fingers", "22:00")
WEEK, MONTH, YEAR = "sp=EgQIAxAB", "sp=EgQIBBAB", "sp=EgQIBRAB"


@pytest.fixture
def no_model(monkeypatch):
    monkeypatch.setattr(yk, "BACKEND", lambda ctx, client: None)


class Decisions:
    """A decision model that says yes to the titles holding one of ``yes``, and keeps what it was asked."""

    name = "stand-in"

    def __init__(self, *yes: str, fails: bool = False):
        self.yes, self.fails, self.asked = yes, fails, []

    async def ask(self, jpeg, context, questions):
        assert jpeg is None
        self.asked.append((context, questions))
        if self.fails:
            raise RuntimeError("no answer")
        lines = {line.split(":", 1)[0]: line for line in context.splitlines()}
        return {q.key: Answer("yes_no", yes=0.95 if any(y in lines[q.key] for y in self.yes) else 0.05) for q in questions}


def opened(monkeypatch, pages: dict[str, str], query: str = "Elena Marsh interview", request: str = "", **args):
    asked = fake_youtube(monkeypatch, pages)
    browser = Nav({})
    _show(monkeypatch, browser)
    monkeypatch.setattr(web, "OPENER", browser.launch)
    got = run("web.search", {"query": query, "site": "youtube", "open": "latest", **args}, ctx(request or f"open the latest {query}"))
    return got, browser.launched, asked


# =========================================================================== the fault


def test_the_latest_interview_is_an_interview_and_not_the_newest_news_clip(monkeypatch, no_model):
    pages = {WEEK: yt_page(AD, CLIP, STORY, SHORT_CUT, OTHER), MONTH: yt_page(CLIP, REAL, SHORT_CUT), YEAR: yt_page(OLDER)}
    got, launched, asked = opened(monkeypatch, pages)
    assert got.ok and launched == [watch(4)], got.summary
    # This week holds none, so this month is looked in; this year is not needed.
    assert [k for a in asked for k in (WEEK, MONTH, YEAR) if k in a] == [WEEK, MONTH]
    assert 'the newest interview YouTube lists for this ("3 weeks ago", 1:12:03 long)' in got.summary
    assert "newer videos about the same are not an interview" in got.summary
    assert 'Say how old it is ("the newest interview I found is from ...")' in got.summary
    assert got.data["uploaded"] == "this month" and got.data["asked_kind"] == "interview" and got.data["is_that_kind"] is True


def test_an_interview_from_this_week_needs_no_wider_search(monkeypatch, no_model):
    mine = video(8, "Exclusive interview with Elena Marsh", "2 days ago", "City Stage", "18:20")
    got, launched, asked = opened(monkeypatch, {WEEK: yt_page(CLIP, mine)})
    assert launched == [watch(8)] and sum("results?" in a for a in asked) == 1
    assert "Say how old it is" not in got.summary and got.data["uploaded"] == "this week"


def test_with_no_interview_anywhere_it_says_what_it_opened_and_that_it_is_none(monkeypatch, no_model):
    page = yt_page(CLIP, STORY)
    got, launched, asked = opened(monkeypatch, {"results?": page})
    assert launched == [watch(2)]  # the longer one: the clip of 5:46 is even less of an interview
    assert "NOT an interview" in got.summary and "never call it the interview" in got.summary
    assert '"1 day ago", 24:10 long' in got.summary and "the newest interview" not in got.summary
    assert got.data["is_that_kind"] is False and sum("results?" in a for a in asked) == 4


def test_a_long_video_that_reads_like_one_is_opened_and_said_to_look_like_one(monkeypatch, no_model):
    got, launched, _asked = opened(monkeypatch, {"results?": yt_page(CLIP, STORY, UNSAID)})
    assert launched == [watch(6)]
    assert "its title does not say it is an interview, so say it looks like one" in got.summary
    # One whose title says so is surer, though it is older.
    got, launched, _asked = opened(monkeypatch, {WEEK: yt_page(CLIP), MONTH: yt_page(UNSAID, REAL)})
    assert launched == [watch(4)]


def test_nothing_about_the_person_is_never_called_the_interview(monkeypatch, no_model):
    got, launched, _asked = opened(monkeypatch, {"results?": yt_page(OTHER)})
    assert launched == [watch(7)] and "NOT an interview" in got.summary


def test_the_kind_is_taken_from_the_users_own_words_when_the_search_leaves_it_out(monkeypatch, no_model):
    pages = {WEEK: yt_page(CLIP), MONTH: yt_page(REAL)}
    got, launched, asked = opened(monkeypatch, pages, NAME, "play me the latest interview with elena marsh on youtube")
    assert launched == [watch(4)] and "search_query=Elena+Marsh+interview" in asked[0]
    # No kind in either: the newest video about it, as before.
    got, launched, asked = opened(monkeypatch, pages, NAME, "play the latest video about elena marsh")
    assert launched == [watch(1)] and "asked_kind" not in got.data
    assert 'the newest of the 1 videos about it that YouTube lists ("2 days ago"), among the videos uploaded this week' in got.summary


def test_open_an_interview_takes_the_first_that_is_one_and_the_first_video_stays_the_first(monkeypatch, no_model):
    page = yt_page(CLIP, OLDER, REAL)
    got, launched, _ = opened(monkeypatch, {"results?": page}, request="open an interview with elena marsh", open="first")
    assert launched == [watch(5)] and "the first interview YouTube lists" in got.summary
    got, launched, _ = opened(monkeypatch, {"results?": page}, request="open the first video", open="first")
    assert launched == [watch(1)] and "the first video in YouTube's results" in got.summary
    got, launched, _ = opened(monkeypatch, {"results?": page}, request="the third one", open="first", nth=3)
    assert launched == [watch(4)]


def test_a_results_page_read_in_the_browser_is_judged_the_same_way():
    rows = [{"title": "Elena Marsh's Orbital faces new questions", "url": watch(1), "kind": "video", "age_days": 2.0, "when": "2 days ago"},
            {"title": "Elena Marsh: full interview", "url": watch(4), "kind": "video", "age_days": 21.0, "when": "3 weeks ago"}]
    pick, why = web_results.choose_result(rows, "Elena Marsh interview", site="youtube", latest=True)
    assert pick["url"] == watch(4) and "the newest interview" in why
    pick, why = web_results.choose_result(rows[:1], "Elena Marsh interview", site="youtube", latest=True)
    assert pick["url"] == watch(1) and "NOT an interview" in why
    pick, why = web_results.choose_result(rows, "Elena Marsh", site="youtube", latest=True)
    assert pick["url"] == watch(1) and "the newest of the 2 dated videos" in why


# =========================================================================== the decision model


def test_the_decision_model_finds_the_interview_whose_title_does_not_say_so(monkeypatch):
    model = Decisions("what comes after chips")
    monkeypatch.setattr(yk, "BACKEND", lambda ctx, client: model)
    pages = {WEEK: yt_page(AD, CLIP, STORY), MONTH: yt_page(CLIP, UNSAID, REAL)}
    got, launched, _asked = opened(monkeypatch, pages)
    assert launched == [watch(6)] and "the newest interview YouTube lists" in got.summary
    assert "so say it looks like one" not in got.summary  # it was judged to be one
    assert len(model.asked) == 2  # one question sheet for a window, and no video is asked about twice
    seen = [line for context, _q in model.asked for line in context.splitlines() if line.startswith("v")]
    assert sum("Orbital: the untold story" in line for line in seen) == 1
    assert "length 31:00" in " ".join(seen) and not any("30 days" in line for line in seen)  # never the advert
    assert all(q.kind == "yes_no" and "interview" in q.text for _c, qs in model.asked for q in qs)


def test_a_no_of_the_decision_model_takes_out_a_title_that_only_says_interview(monkeypatch):
    fake = video(9, "Elena Marsh interview", "1 day ago", "Clips Daily", "12:00")
    model = Decisions("The Long Table")
    monkeypatch.setattr(yk, "BACKEND", lambda ctx, client: model)
    got, launched, _asked = opened(monkeypatch, {WEEK: yt_page(fake), MONTH: yt_page(fake, REAL)})
    assert launched == [watch(4)], got.summary


def test_the_rules_decide_when_the_decision_model_does_not_answer(monkeypatch):
    model = Decisions(fails=True)
    monkeypatch.setattr(yk, "BACKEND", lambda ctx, client: model)
    pages = {WEEK: yt_page(CLIP, STORY), MONTH: yt_page(CLIP, REAL)}
    _got, launched, _asked = opened(monkeypatch, pages)
    assert launched == [watch(4)] and len(model.asked) == 1  # a model that is down is not asked again

    def broken(ctx, client):
        raise RuntimeError("no key")
    monkeypatch.setattr(yk, "BACKEND", broken)
    assert opened(monkeypatch, pages)[1] == [watch(4)]


def test_a_slow_decision_model_never_holds_the_search(monkeypatch):
    import asyncio
    import time

    class Slow:
        name = "slow"

        async def ask(self, jpeg, context, questions):
            await asyncio.sleep(30)
    monkeypatch.setattr(yk, "BACKEND", lambda ctx, client: Slow())
    monkeypatch.setattr(yk, "ASK_TIMEOUT_S", 0.05)
    started = time.monotonic()
    assert opened(monkeypatch, {WEEK: yt_page(CLIP), MONTH: yt_page(REAL)})[1] == [watch(4)]
    assert time.monotonic() - started < 5


def test_the_decision_model_is_not_asked_when_no_kind_was_asked_for(monkeypatch):
    def never(ctx, client):
        raise AssertionError("asked")
    monkeypatch.setattr(yk, "BACKEND", never)
    assert opened(monkeypatch, {WEEK: yt_page(CLIP)}, NAME, "the latest video about elena marsh")[1] == [watch(1)]


def test_a_part_of_the_name_needs_a_clear_yes(monkeypatch):
    ask = yk.ask_of("Elena Marsh interview")
    card = Card("Marsh on chips and patience", watch(1), VIDEO, age_days=1.0, extra={"length": "40:00"})
    for told, want in ((0.7, ABOUT), (0.9, SURE)):
        monkeypatch.setattr(yk, "judged", lambda ask, cards, request, ctx: {c.url: told for c in cards})
        judge = yk.Judge(ask)
        judge.add([card])
        assert judge.final(card) == want


# =========================================================================== the words


@pytest.mark.parametrize("query, kind, about", [
    ("Elena Marsh interview", "interview", ("elena", "marsh")),
    ("latest interview with Elena Marsh", "interview", ("elena", "marsh")),
    ("مقابلة سارة نجيب", "interview", ("ساره", "نجيب")), ("آخر لقاء مع سارة نجيب", "interview", ("ساره", "نجيب")),
    ("última entrevista con Elena Marsh", "interview", ("elena", "marsh")),
    ("dernière interview d'Elena Marsh", "interview", ("elena", "marsh")),
    ("laatste interview met Elena Marsh", "interview", ("elena", "marsh")),
    ("podcast interview with Elena Marsh", "interview", ("elena", "marsh")),
    ("Elena Marsh podcast", "podcast", ("elena", "marsh")), ("بودكاست سارة نجيب", "podcast", ("ساره", "نجيب")),
    ("Orbital keynote", "keynote", ("orbital",)), ("speech recognition tutorial", "tutorial", ("speech", "recognition")),
    ("trailer for The Interview", "trailer", ("interview",)), ("The Interview trailer", "trailer", ("interview",)),
    ("bande annonce Lune Rouge", "trailer", ("lune", "rouge")), ("مراجعة هاتف نور", "review", ("هاتف", "نور")),
    ("reseña del teléfono Nova", "review", ("telefono", "nova")), ("شرح الجداول المحورية", "tutorial", ("جداول", "محوريه")),
    ("discurso de Elena Marsh", "speech", ("elena", "marsh")), ("lezing Elena Marsh", "talk", ("elena", "marsh")),
    ("cats", "", ()), ("peace talks", "", ()), ("conférence de presse Marsh", "", ()),
])
def test_what_is_asked_for_in_five_languages(query, kind, about):
    ask = yk.ask_of(query)
    assert (ask.kind.key if ask.kind else "") == kind
    assert ask.about == about


@pytest.mark.parametrize("request_, kind", [
    ("show me the latest interview with sam", "interview"), ("شغل اخر مقابله مع ساره", "interview"),
    ("pon la ultima entrevista de elena", "interview"), ("the latest video of sam, then write a review in word", ""),
    ("the latest interview with sam and the latest video of dana", ""), ("open an interview with sam", ""),
])
def test_the_request_names_the_kind_only_right_beside_its_one_latest(request_, kind):
    got = yk.ask_of("sam", request_).kind
    assert (got.key if got else "") == kind


@pytest.mark.parametrize("title, channel, length, live, want", [
    ("Elena Marsh: full interview", "City Stage", "41:00", False, SURE),
    ("Elena Marsh interview", "City Stage", "", False, SURE),  # no length known: the title counts
    ("In conversation with Elena Marsh", "City Stage", "55:10", False, SURE),
    ("Una conversación con Elena Marsh", "Museo", "59:19", False, SURE),
    ("Elena Marsh interview", "Daily News Channel", "2:46", False, WEAK),
    ("Elena Marsh interview", "Streams 24/7", "", True, WEAK),
    ("Reacting to the Elena Marsh interview", "Two Friends", "25:00", False, WEAK),
    ("The interview Elena Marsh could not win", "Business Tales", "18:58", False, LIKELY),
    ("Elena Marsh on the next ten years", "Paper Summit", "31:00", False, LIKELY),
    ("Software after code with Elena Marsh", "The Engineer", "1:03:39", False, LIKELY),
    ("Elena Marsh on the next ten years", "Paper Summit", "3:00", False, ABOUT),
    ("The entire history of Elena Marsh in 25 minutes", "Files", "25:22", False, ABOUT),
    ("Elena Marsh: the red dot (documentary)", "Files", "1:01:31", False, ABOUT),
    ("Interview with Dana Marsh", "Green Fingers", "41:00", False, ABOUT),
    ("Interview with Dana Olm", "Green Fingers", "41:00", False, OFF),
    ("مقابلة مع إيلينا مارش", "قناة", "41:00", False, LIKELY),  # the name in another script: it cannot be compared
])
def test_how_surely_a_result_is_the_interview(title, channel, length, live, want):
    assert yk.level(yk.ask_of("Elena Marsh interview"), title, channel, yk.seconds(length), live) == want


@pytest.mark.parametrize("query, title, length, want", [
    ("Red Harbour trailer", "Red Harbour | Official Trailer", "2:24", SURE), ("Red Harbour trailer", "Red Harbour trailer reaction", "14:00", WEAK),
    ("Red Harbour trailer", "Every Red Harbour trailer", "24:00", WEAK), ("Nova 4 phone review", "Nova 4 review: two weeks later", "9:10", SURE),
    ("Nova 4 phone review", "Nova 4 phone: everything announced", "9:10", ABOUT), ("Orbital keynote", "Orbital keynote in 9 minutes", "9:00", WEAK),
    ("Orbital keynote", "Orbital opening keynote 2026", "1:40:00", SURE), ("pivot table tutorial", "How to build a pivot table", "7:00", SURE),
])
def test_the_other_kinds(query, title, length, want):
    assert yk.level(yk.ask_of(query), title, "A channel", yk.seconds(length)) == want


def test_lengths():
    assert [yk.seconds(x) for x in ("5:46", "1:02:03", "", None, "live", "12")] == [346, 3723, 0, 0, 0, 0]


def test_a_live_stream_is_not_the_latest_interview_unless_live_was_asked(monkeypatch, no_model):
    live = video(9, "Elena Marsh interview", "", "Streams", "", badges=[{"metadataBadgeRenderer": {"style": "BADGE_STYLE_TYPE_LIVE_NOW"}}])
    judge = yk.Judge(yk.ask_of("Elena Marsh interview"))
    found = youtube.latest("Elena Marsh interview", today=TODAY, judge=judge) if fake_youtube(
        monkeypatch, {WEEK: yt_page(live), MONTH: yt_page(live, REAL)}) == [] else None
    assert youtube.newest(found.cards, "Elena Marsh interview", judge)[0].url == watch(4)
    assert yk.level(yk.ask_of("Elena Marsh live interview"), "Elena Marsh interview", "Streams", 0, True) == SURE
