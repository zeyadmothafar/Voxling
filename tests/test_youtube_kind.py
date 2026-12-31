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
from voxling.skills.youtube_kind import ABOUT, LIKELY, MAYBE, OFF, SURE, WEAK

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
    assert launched == [watch(7)] and "do not call it the interview that was asked for" in got.summary
    # The name may be written otherwise there: that none exists is not known either.
    assert 'do not name "elena marsh"' in got.summary and "do not say that there is none" in got.summary
    assert got.data["is_that_kind"] is None and "you found no" not in got.summary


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
    pick, why = web_results.choose_result(rows, "Elena Marsh interview", site="youtube", latest=True, said="the latest of elena marsh")
    assert pick["url"] == watch(1) and "interview" not in why, "the user asked for no interview"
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
    ("laatste aflevering podcast De Tafel", "podcast", ("tafel",)), ("critique du film Lune Rouge", "review", ("film", "lune", "rouge")),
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
    ("مقابلة مع إيلينا مارش", "قناة", "41:00", False, SURE),  # the same name in other letters
    ("مقابلة مع الفائزة", "قناة", "41:00", False, LIKELY),  # other letters, and no such name: it cannot be compared
    # Another is the one interviewed.
    ("Interview with Robin Vale about Elena Marsh", "City Stage", "41:00", False, ABOUT),
    ("Full interview: Robin Vale on Elena Marsh lawsuit", "City Stage", "41:00", False, ABOUT),
    ("Interview with Robin Vale", "Elena Marsh Daily", "41:00", False, ABOUT),
    ("Robin Vale interview", "Elena Marsh Daily", "41:00", False, ABOUT),
    ("Elena Marsh interviews Robin Vale", "City Stage", "41:00", False, ABOUT),
    ("Elena Marsh lawsuit: interview with Robin Vale", "City Stage", "41:00", False, ABOUT),
    ("Entrevista con Robin Vale sobre Elena Marsh", "Museo", "41:00", False, ABOUT),
    ("Interview met Robin Vale over Elena Marsh", "Museum", "41:00", False, ABOUT),
    ("Entretien avec Robin Vale sur Elena Marsh", "Musée", "41:00", False, ABOUT),
    ("My longest interview yet", "Elena Marsh Daily", "41:00", False, LIKELY),
    ("Interview with Elena Marsh's lawyer Robin Vale", "City Stage", "41:00", False, ABOUT),
    ("Interview with the man who fired Elena Marsh", "City Stage", "41:00", False, ABOUT),
    ("Why the Elena Marsh interview went wrong", "City Stage", "41:00", False, WEAK),
    # The person is, however it is said.
    ("Robin Vale interviews Elena Marsh", "City Stage", "41:00", False, SURE),
    ("Interview with founder Elena Marsh about chips", "City Stage", "41:00", False, SURE),
    ("Full interview: Elena Marsh on her next ten years", "City Stage", "41:00", False, SURE),
    ("Entrevista a Elena Marsh", "Museo", "41:00", False, SURE),
    ("Elena Marsh's first interview", "City Stage", "41:00", False, SURE),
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


# =========================================================================== a review of 31 Dec 2026


def fresh(n: int, title: str, when: str, channel: str, length: str, handle: str = ""):
    node = video(n, title, when, channel, length)
    if handle:
        node["videoRenderer"]["ownerText"]["runs"][0]["navigationEndpoint"] = {"browseEndpoint": {"canonicalBaseUrl": "/@" + handle}}
    return node


def test_a_new_episode_of_a_show_does_not_have_to_say_podcast(monkeypatch, no_model):
    episode = fresh(1, "Dana Olm: why we build bridges", "1 day ago", "The Long Table", "1:50:00")
    said = fresh(2, "The Long Table podcast: Robin Vale", "2 months ago", "The Long Table", "1:20:00")
    clip = fresh(3, "Why bridges fall", "3 hours ago", "The Long Table", "4:00")
    got, launched, _ = opened(monkeypatch, {WEEK: yt_page(clip, episode), YEAR: yt_page(said)}, "The Long Table podcast")
    assert launched == [watch(1)] and got.data["is_that_kind"] is True and "NOT a podcast" not in got.summary


@pytest.mark.parametrize("handle", ["bellreviews", ""])
def test_a_reviewer_known_by_another_name(monkeypatch, no_model, handle):
    pages = {"results?": yt_page(fresh(1, "Nova 4 Review: two weeks later", "2 days ago", "Marcus Bell", "14:00", handle),
                                 fresh(2, "Orbit 9 Review", "3 weeks ago", "Marcus Bell", "15:00", handle),
                                 fresh(3, "Studio tour", "1 day ago", "Marcus Bell", "9:00", handle))}
    got, launched, _ = opened(monkeypatch, pages, "bellreviews review")
    assert launched == [watch(1)] and "NOT a review" not in got.summary
    assert "you found no" not in got.summary
    if handle:
        assert got.data["is_that_kind"] is True
    else:
        assert got.data["is_that_kind"] is None and "do not say that there is none" in got.summary


def test_a_game_is_known_by_its_short_name(monkeypatch, no_model):
    pages = {"results?": yt_page(fresh(1, "Red Harbour Rising VI Trailer 3", "3 days ago", "Harbour Games", "2:40"),
                                 fresh(2, "RHR 6 Trailer 3 LEAKED? everything we know", "1 day ago", "Rumour Mill", "5:40"),
                                 fresh(3, "RHR 6 fan reactions", "2 days ago", "Rumour Mill", "11:00"))}
    for query in ("rhr 6 trailer", "rhr trailer", "rhr6 trailer"):
        got, launched, _ = opened(monkeypatch, pages, query)
        assert launched == [watch(1)] and got.data["is_that_kind"] is True, (query, got.summary)


@pytest.mark.parametrize("query, title, want", [
    ("ns 5 review", "NovaStation 5 Review", SURE), ("ns5 review", "NovaStation 5 review", SURE), ("nova s26 review", "Nova S 26 review", SURE),
    ("mr bell review", "Is it good? MrBell reviews", SURE), ("Red Harbour Rising trailer", "RHR official trailer", SURE),
    ("nova fold phone review", "Nova Fold Ultra review", SURE), ("nova watch review", "Nova Timepiece review", MAYBE),
    ("nova 4 review", "Nova 3 review", ABOUT), ("nova 4 review", "Orbit 9 review", OFF),
])
def test_a_product_by_its_short_and_its_full_name(query, title, want):
    assert yk.level(yk.ask_of(query), title, "A channel", 150) == want


def test_a_borderline_video_reaches_the_decision_model(monkeypatch):
    model = Decisions("Nova 4 Review")
    monkeypatch.setattr(yk, "BACKEND", lambda ctx, client: model)
    named = fresh(2, "bellreviews review of the year", "5 days ago", "Fans", "12:00")
    page = yt_page(fresh(1, "Nova 4 Review", "2 days ago", "Marcus Bell", "14:00"), named)
    got, launched, _ = opened(monkeypatch, {"results?": page}, "bellreviews review")
    assert launched == [watch(1)] and got.data["is_that_kind"] is True and len(model.asked) == 1


@pytest.mark.parametrize("query, said", [
    ("Talk by Mira Sol", "play talk by mira sol"), ("Talk Mira Sol", "play the song talk by mira sol"),
    ("Trailer Park Boys", "play trailer park boys"), ("Trailer Park Boys", "open the trailer park boys episode"),
    ("job interview tips", "open a video with job interview tips"), ("speech recognition", "open a video about speech recognition"),
    ("Interview with the Lighthouse", "play interview with the lighthouse"), ("The Talk", "play the talk"),
])
def test_a_name_or_a_topic_opens_the_first_result(monkeypatch, no_model, query, said):
    page = yt_page(fresh(1, f"{query} (official)", "3 years ago", "Mira Sol", "3:12"),
                   fresh(2, f"{query} full interview talk trailer", "1 year ago", "Loops", "1:00:00"))
    got, launched, _ = opened(monkeypatch, {"results?": page}, query, said, open="first")
    assert launched == [watch(1)] and "the first video in YouTube's results" in got.summary
    assert "asked_kind" not in got.data and "NOT a" not in got.summary


@pytest.mark.parametrize("query", [
    "avances en inteligencia artificial", "cours du bitcoin", "cours de la bourse", "speech recognition", "The Talk",
    "job interview tips", "job interview", "Trailer Park Boys", "freedom of speech", "small talk", "how to talk with people",
    "entrevista de trabajo", "نصائح مقابلة العمل", "peer review", "climate conference", "text to speech", "معنى كلمة وطن"])
def test_a_word_that_is_part_of_a_name_or_a_topic_asks_for_no_kind(monkeypatch, no_model, query):
    assert not yk.ask_of(query)
    page = yt_page(fresh(1, query, "2 days ago", "A channel", "9:00"))
    got, launched, _ = opened(monkeypatch, {"results?": page}, query)
    assert launched == [watch(1)] and "NOT a" not in got.summary and "the newest of the 1 videos" in got.summary


def test_a_kind_the_model_added_to_the_search_does_not_count(monkeypatch, no_model):
    assert not yk.ask_of("Elena Marsh interview", "", "show me the latest video of elena marsh")
    assert yk.ask_of("Elena Marsh interview", "", "شغل آخر مقابلة مع إيلينا مارش")
    assert yk.ask_of("interview Elena Marsh", "", "the latest interview with elena marsh")
    # Said in an earlier line of the same request, it still does.
    assert yk.ask_of("Elena Marsh interview", "", "an interview with elena marsh . no, the latest one")


@pytest.mark.parametrize("said, plain", [
    ("open an interview with elena marsh", True), ("play the latest elena marsh interview", True), ("find some interviews with elena", True),
    ("open the full interview with elena marsh on youtube", True), ("abre una entrevista con elena", True), ("شغل مقابلة مع ايلينا", True),
    ("open een interview met elena", True), ("mets l'interview d'elena marsh", True), ("play a song called interview by elena", False),
    ("open a job interview video", False), ("play interview with the lighthouse", False), ("", False)])
def test_asked_for_in_so_many_words(said, plain):
    assert yk.asked_plainly([said], yk.KINDS[0]) is plain


def test_an_interview_asked_for_and_none_among_the_results_opens_the_first(monkeypatch, no_model):
    got, launched, _ = opened(monkeypatch, {"results?": yt_page(CLIP, STORY)}, request="open an interview with elena marsh", open="first")
    assert launched == [watch(1)] and "its title does not show that it is the interview asked for" in got.summary
    assert got.data["is_that_kind"] is False


def test_a_longer_name_is_another_person_unless_the_results_agree(monkeypatch, no_model):
    other = fresh(1, "Elena Olm interview", "1 day ago", "City Stage", "31:00")
    hers = fresh(2, "Elena interview: the full hour", "9 days ago", "City Stage", "1:00:00")
    got, launched, _ = opened(monkeypatch, {WEEK: yt_page(other), MONTH: yt_page(hers)}, "Elena interview")
    assert launched == [watch(2)], got.summary
    got, launched, _ = opened(monkeypatch, {"results?": yt_page(other)}, "Elena interview")
    assert launched == [watch(1)] and "its title names elena olm, and only elena was asked for" in got.summary
    # One known by the first name alone: every title has the surname, and an old one without it does not win.
    more = fresh(3, "Interview with Elena Olm", "8 days ago", "Museum", "40:00")
    got, launched, _ = opened(monkeypatch, {WEEK: yt_page(other, more), MONTH: yt_page(hers)}, "Elena interview")
    assert launched == [watch(1)] and "only elena was asked for" not in got.summary


def test_a_name_in_arabic_letters_is_held_against_english_titles(monkeypatch, no_model):
    other = fresh(1, "Interview with Dana Olm", "1 day ago", "City Stage", "31:00")
    hers = fresh(2, "Sara Najib full interview", "1 month ago", "City Stage", "31:00")
    said = "شغل آخر مقابلة مع سارة نجيب"
    got, launched, _ = opened(monkeypatch, {"results?": yt_page(other, hers)}, "مقابلة سارة نجيب", said)
    assert launched == [watch(2)] and got.data["is_that_kind"] is True, got.summary
    # The search was made with the English name: that is the one that counts.
    got, launched, _ = opened(monkeypatch, {"results?": yt_page(other, hers)}, "Sara Najib interview", said)
    assert launched == [watch(2)]
    got, launched, _ = opened(monkeypatch, {"results?": yt_page(other)}, "مقابلة سارة نجيب", said)
    assert launched == [watch(1)] and "could not check that it is about" in got.summary


def test_the_decision_model_decides_where_a_name_cannot_be_read(monkeypatch):
    model = Decisions("Moonbird")
    monkeypatch.setattr(yk, "BACKEND", lambda ctx, client: model)
    page = yt_page(fresh(1, "Interview with Dana Olm", "1 day ago", "City Stage", "31:00"),
                   fresh(2, "Interview with Moonbird", "9 days ago", "City Stage", "31:00"))
    _got, launched, _ = opened(monkeypatch, {"results?": page}, "مقابلة سارة نجيب", "آخر مقابلة مع سارة نجيب")
    assert launched == [watch(2)]


def test_letters_without_an_accent_to_take_off():
    assert yk.level(yk.ask_of("Søren Østby interview"), "Soren Ostby interview", "A channel", 1800) == SURE
    assert yk.level(yk.ask_of("Soren Ostby interview"), "Interview with Søren Østby", "A channel", 1800) == SURE


def test_lengths():
    assert [yk.seconds(x) for x in ("5:46", "1:02:03", "", None, "live", "12")] == [346, 3723, 0, 0, 0, 0]


def test_a_live_stream_is_not_the_latest_interview_unless_live_was_asked(monkeypatch, no_model):
    live = video(9, "Elena Marsh interview", "", "Streams", "", badges=[{"metadataBadgeRenderer": {"style": "BADGE_STYLE_TYPE_LIVE_NOW"}}])
    judge = yk.Judge(yk.ask_of("Elena Marsh interview"))
    found = youtube.latest("Elena Marsh interview", today=TODAY, judge=judge) if fake_youtube(
        monkeypatch, {WEEK: yt_page(live), MONTH: yt_page(live, REAL)}) == [] else None
    assert youtube.newest(found.cards, "Elena Marsh interview", judge)[0].url == watch(4)
    assert yk.level(yk.ask_of("Elena Marsh live interview"), "Elena Marsh interview", "Streams", 0, True) == SURE
