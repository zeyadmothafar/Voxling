"""The kind of video asked for decides which one opens, and never opens a worse one than without it (31 Dec 2026).

"The latest interview with <a founder>" opened a news clip of 5:46 about the founder's company: the newest video that held
the name had won. Now another video is taken only when it shows the kind asked for and the newest does not. Here the
results are made up (people, channels and titles), the decision model is a stand-in, and nothing goes over the network.
"""
from __future__ import annotations

import random
import re

import pytest

from tests.test_web_navigation import (  # the stand-ins of the search tests: YouTube's data, the browser
    AD, Nav, _show, ctx, fake_youtube, run, watch, yt_page, yt_video)
from voxling.brain.decide import Answer
from voxling.skills import web, web_page, web_results, youtube, youtube_kind as yk
from voxling.skills.web_page import VIDEO, Card

NAME = "Elena Marsh"
WEEK, MONTH, YEAR = "sp=EgQIAxAB", "sp=EgQIBBAB", "sp=EgQIBRAB"


def video(n: int, title: str, when: str, channel: str = "A channel", length: str = "41:07", handle: str = "", **more):
    node = yt_video(n, title, when, channel, lengthText={"simpleText": length}, **more)
    if handle:
        node["videoRenderer"]["ownerText"]["runs"][0]["navigationEndpoint"] = {"browseEndpoint": {"canonicalBaseUrl": "/@" + handle}}
    return node


CLIP = video(1, "Elena Marsh's Orbital faces new questions over chip deal", "2 days ago", "Daily News Channel", "5:46")
STORY = video(2, "How Elena Marsh built Orbital: the untold story", "1 day ago", "Business Tales", "24:10")
REAL = video(4, "Elena Marsh: full interview with The Long Table", "3 weeks ago", "The Long Table", "1:12:03")
OLDER = video(5, "An interview with Elena Marsh", "5 months ago", "City Stage", "38:00")
UNSAID = video(6, "Elena Marsh on what comes after chips", "9 days ago", "Paper Summit", "31:00")
OTHER = video(7, "Interview with Dana Olm, gardener", "1 day ago", "Green Fingers", "22:00")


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
    pages = {WEEK: yt_page(AD, CLIP, STORY, OTHER), MONTH: yt_page(CLIP, REAL), YEAR: yt_page(OLDER)}
    got, launched, asked = opened(monkeypatch, pages)
    assert got.ok and launched == [watch(4)], got.summary
    # This week holds none, so this month is looked in; this year is not needed.
    assert [k for a in asked for k in (WEEK, MONTH, YEAR) if k in a] == [WEEK, MONTH]
    assert 'the newest interview YouTube lists for this ("3 weeks ago", 1:12:03 long)' in got.summary
    assert 'Say how old it is ("the newest interview I found is from ...")' in got.summary
    assert got.data["uploaded"] == "this month" and got.data["asked_kind"] == "interview" and got.data["is_that_kind"] is True


def test_an_interview_from_this_week_needs_no_wider_search(monkeypatch, no_model):
    mine = video(8, "Exclusive interview with Elena Marsh", "2 days ago", "City Stage", "18:20")
    got, launched, asked = opened(monkeypatch, {WEEK: yt_page(CLIP, STORY, mine)})
    assert launched == [watch(8)] and sum("results?" in a for a in asked) == 1
    assert "Say how old it is" not in got.summary and got.data["uploaded"] == "this week"


def test_with_no_interview_anywhere_the_newest_opens_and_it_is_said(monkeypatch, no_model):
    got, launched, asked = opened(monkeypatch, {"results?": yt_page(CLIP, STORY, UNSAID)})
    assert launched == [watch(2)], "the newest, as without this"
    assert 'No title there shows that it is an interview for "elena marsh"' in got.summary
    assert "never call it the interview, and do not say that there is none" in got.summary
    assert "the newest of the" in got.summary and "the newest interview" not in got.summary
    assert got.data["is_that_kind"] is False and sum("results?" in a for a in asked) == 4


def test_the_kind_is_taken_from_the_users_own_words_when_the_search_leaves_it_out(monkeypatch, no_model):
    pages = {"search_query=Elena+Marsh+interview&" + WEEK: yt_page(CLIP), "search_query=Elena+Marsh+interview&" + MONTH: yt_page(REAL),
             "search_query=Elena+Marsh&": yt_page(CLIP)}
    got, launched, _ = opened(monkeypatch, pages, NAME, "play me the latest interview with elena marsh on youtube")
    assert launched == [watch(4)], got.summary
    # No kind in either: the newest video about it, as before.
    got, launched, asked = opened(monkeypatch, pages, NAME, "play the latest video about elena marsh")
    assert launched == [watch(1)] and "asked_kind" not in got.data and sum("results?" in a for a in asked) == 1
    assert 'the newest of the 1 videos about it that YouTube lists ("2 days ago"), among the videos uploaded this week' in got.summary


def test_a_results_page_read_in_the_browser_is_judged_the_same_way():
    rows = [{"title": "Elena Marsh's Orbital faces new questions", "url": watch(1), "kind": "video", "age_days": 2.0, "when": "2 days ago"},
            {"title": "Elena Marsh: full interview", "url": watch(4), "kind": "video", "age_days": 21.0, "when": "3 weeks ago"}]

    def choose(rows, query, said=""):
        return web_results.choose_result(rows, query, site="youtube", latest=True, said=said)
    pick, why = choose(rows, "Elena Marsh interview")
    assert pick["url"] == watch(4) and "the newest interview" in why
    pick, why = choose(rows[:1], "Elena Marsh interview")
    assert pick["url"] == watch(1) and "No title there shows that it is an interview" in why
    for query, said in (("Elena Marsh interview", "the latest of elena marsh"), ("Elena Marsh", "")):
        pick, why = choose(rows, query, said)
        assert pick["url"] == watch(1) and "the newest of the 2 dated videos" in why and "interview" not in why


# =========================================================================== the guarantee

# The pick of 0.6.10, word for word: the measure that nothing may fall below.
WINDOWS = (("week", 7.0), ("month", 31.0), ("year", 366.0), ("all", 1e9))


def main_relevant(videos, query):
    pool = videos[:10]
    about = [c for c in pool if web_page.match_score(query, f"{c.text} {c.extra.get('channel') or ''}") >= 0.5]
    return about or pool[:5]


def main_pick(windows, query):
    for cards in windows:
        pool = main_relevant(cards, query)
        if pool:
            dated = [c for c in pool if c.age_days is not None]
            return min(dated, key=lambda c: (c.age_days, pool.index(c))) if dated else pool[0]
    return None


NAMES = ["Elena Marsh", "Robin Vale", "Dana Olm", "Søren Østby", "Red Harbour 6", "Red Harbour 5", "Nova S26", "Nova S25",
         "The Long Table", "Elena", "سارة نجيب", "Moonbird"]
WORDS = {"interview": ["interview", "Interviews", "full interview", "conversation", "podcast", "بودكاست", "مقابلة"], "review": ["Review", "hands-on", "مراجعة"],
         "trailer": ["Trailer", "teaser"], "podcast": ["podcast", "Episode 12", "بودكاست"], "keynote": ["Keynote"], "tutorial": ["Tutorial", "how to"]}
FILLERS = ["", "gets emotional", "breaks silence after the trial", "leaves Orbital", "live stream", "building a cabin", "why", "the rise of",
           "| part 2", "LEAKED?", "official", "2026", "talks about", "in 10 minutes", "with"]


def made_up(rnd: random.Random, n: int) -> list[Card]:
    out = []
    for i in range(n):
        parts = [rnd.choice(FILLERS), rnd.choice(NAMES) if rnd.random() < 0.8 else "", rnd.choice(FILLERS),
                 rnd.choice(rnd.choice(list(WORDS.values()))) if rnd.random() < 0.5 else "", rnd.choice(NAMES) if rnd.random() < 0.2 else ""]
        rnd.shuffle(parts)
        age = rnd.choice([None, *[round(10 ** rnd.uniform(-1, 3.3), 1)] * 9])
        out.append(Card(" ".join(p for p in parts if p) or "A video", watch(i), VIDEO, order=i, age_days=age, when="some time ago",
                        extra={"channel": rnd.choice(NAMES + ["City Stage", "Daily News"]), "length": f"{rnd.randint(0, 700)}:{rnd.randint(10, 59)}"}))
    return out


def plain(text: str) -> list[str]:
    text = web_page.fold(text).replace("ø", "o")
    return re.findall(r"\w+", text)


def shows_it(card: Card, name: str, kind: str) -> bool:
    """Evidence, worked out here on its own: a word for the kind in the title, and the whole name in title or channel;
    a name in other letters than the title counts."""
    title = " " + " ".join(plain(card.text)) + " "
    if not any(f" {' '.join(plain(w))} " in title for w in WORDS[kind]):
        return False
    for w in WORDS[kind]:
        title = title.replace(f" {' '.join(plain(w))} ", "  ")
    there = set(plain(card.text)) | set(plain(card.extra["channel"]))
    return all(w in there or not re.search(r"\d", w) and not re.search("[a-z]" if w.isascii() else "[\u0600-\u06ff]", title)
               for w in plain(name) if w != "the")


LISTS = 1000  # 40,000 more were tried by hand on 31 Dec 2026


def test_the_pick_is_never_worse_than_the_one_of_0_6_10(monkeypatch, no_model):
    rnd = random.Random(20261231)
    same = better = unnamed = 0
    for _ in range(LISTS):
        cards = made_up(rnd, rnd.randint(1, 30))
        name, kind = rnd.choice(NAMES), rnd.choice(list(WORDS))
        query = f"{name} {kind}"
        windows = []
        for _name, days in WINDOWS:
            held = [c for c in cards if (c.age_days or 0.0) <= days]
            rnd.shuffle(held)
            windows.append(held)
        by_code = {code: held for (_n, code, _d), held in zip(youtube.ALL_WINDOWS, windows)}
        monkeypatch.setattr(youtube, "results", lambda q, code="", today=None: youtube.Results(
            list(by_code[code]), why="" if by_code[code] else "YouTube found nothing for these words"))
        ask = yk.ask_of(query)
        assert ask.kind.key == kind, query
        was, now = main_pick(windows, query), yk.find(query, ask).card
        if now is was:
            same += 1
            continue
        assert not shows_it(was, name, kind), (query, was.text, now.text)
        if shows_it(now, name, kind):
            better += 1
            # The smallest window that shows one, and the newest there.
            first = next(w for w in windows if any(shows_it(c, name, kind) for c in w[:10]))
            assert now in first[:10]
            ages = [c.age_days for c in first[:10] if shows_it(c, name, kind) and c.age_days is not None]
            assert now.age_days is None and not ages or now.age_days == min(ages)
        else:  # a name that not one title or channel holds (a nickname): then the word for the kind is the evidence
            unnamed += 1
            assert not re.search(r"\d", name), (query, now.text)
            words = {w for w in plain(name) if w != "the"}
            held = [f"{c.text} | {c.extra['channel']}" for w in windows for c in w[:10] if words & set(plain(f"{c.text} {c.extra['channel']}"))]
            assert not held, (query, ask.about, was.text, now.text, now.extra, held)
            assert shows_it(now, "", kind) and not shows_it(was, "", kind)
    assert same + better + unnamed == LISTS and same > LISTS // 4 and better > LISTS // 8, (same, better, unnamed)


def test_without_latest_or_without_a_kind_everything_is_as_in_0_6_10(monkeypatch):
    def never(ctx, client):
        raise AssertionError("asked")
    monkeypatch.setattr(yk, "BACKEND", never)
    rnd = random.Random(7)
    for _ in range(60):
        nodes, cards = [], []
        for i, c in enumerate(made_up(rnd, 12)):
            nodes.append(video(i, c.text, f"{i * 3 + 1} days ago" if rnd.random() < 0.9 else "", c.extra["channel"], c.extra["length"]))
        rnd.shuffle(nodes)
        page = yt_page(AD, *nodes)
        name, kind = rnd.choice(NAMES), rnd.choice(list(WORDS))
        got, launched, asked = opened(monkeypatch, {"results?": page}, f"{name} {kind}", f"open an {kind} with {name.lower()}", open="first")
        first = nodes[0]["videoRenderer"]["videoId"]
        assert launched == [f"https://www.youtube.com/watch?v={first}"] and sum("results?" in a for a in asked) == 1
        assert "the first video in YouTube's results" in got.summary and "asked_kind" not in got.data and kind not in got.data["why"]
        cards = youtube._usable(youtube.cards_in(youtube.page_data(page, "ytInitialData")))
        _got, launched, _ = opened(monkeypatch, {"results?": page}, name, f"open the latest video of {name.lower()}")
        assert launched == [main_pick([cards], name).url]


# =========================================================================== a review of 31 Dec 2026: cases by name


@pytest.mark.parametrize("title", [
    "Elena Marsh post-match interview", "Elena Marsh's emotional interview", "Elena Marsh Gets Emotional In New Interview",
    "Elena Marsh Breaks Silence In First Interview After Trial", "The rise of Elena Marsh: full interview",
    "Why Elena Marsh left Orbital - full interview", "Elena Marsh, the full interview"])
def test_an_interview_is_one_however_its_title_is_built(monkeypatch, no_model, title):
    new, old = video(11, title, "3 days ago"), video(12, "Interview with Elena Marsh", "10 months ago")
    for pages in ({"results?": yt_page(old, new)}, {WEEK: yt_page(CLIP, new), YEAR: yt_page(old)}, {WEEK: yt_page(), MONTH: yt_page(new), YEAR: yt_page(old)}):
        got, launched, _ = opened(monkeypatch, pages)
        assert launched == [watch(11)] and got.data["is_that_kind"] is True, got.summary


@pytest.mark.parametrize("query", ["Sara Najib interview", "مقابلة سارة نجيب", "مقابلة سارة المنصوري"])
def test_an_arabic_request_and_english_titles(monkeypatch, no_model, query):
    hers = video(1, "Sara Najib full interview", "1 day ago")
    other = video(2, "Interview with Dana Olm", "9 days ago")
    got, launched, _ = opened(monkeypatch, {"results?": yt_page(other, hers)}, query, "شغل آخر مقابلة مع سارة نجيب")
    assert launched == [watch(1)], got.summary
    if query.startswith("Sara"):
        assert got.data["is_that_kind"] is True
    else:
        assert got.data["is_that_kind"] is None and "could not be checked in its title or channel: say so" in got.summary


def test_a_number_is_that_number(monkeypatch, no_model):
    wrong, right = video(1, "RHR 5 Trailer", "1 day ago", "Fans", "2:10"), video(2, "Red Harbour Rising VI Trailer 3", "3 weeks ago", "Studio", "2:40")
    for query in ("Red Harbour Rising 6 trailer", "RHR 6 trailer", "rhr6 trailer"):
        got, launched, _ = opened(monkeypatch, {"results?": yt_page(wrong, right)}, query)
        assert launched == [watch(2)] and got.data["is_that_kind"] is True, (query, got.summary)


@pytest.mark.parametrize("query, title, want", [
    ("nova s26 review", "Nova S26 review", yk.PASSED), ("nova s26 review", "Nova S 26 review", yk.PASSED), ("nova s26 review", "Nova S25 review", ""),
    ("nova 6 review", "Nova VI review", yk.PASSED), ("nova vi review", "Nova 6 review", yk.PASSED), ("nova 6 review", "Nova 5 review", ""),
    ("ps5 review", "PlayStation 5 Review", yk.PASSED), ("ps5 review", "PlayStation 4 Review", ""), ("ps 5 review", "PlayStation 5 Review", yk.PASSED),
    ("Søren Østby interview", "Soren Ostby interview", yk.PASSED), ("Soren Ostby interview", "SØREN ØSTBY interview", yk.PASSED),
    ("mr bell review", "MrBell review", yk.PASSED), ("Elena Marsh interview", "Dana Marsh interview", ""),
    ("مقابلة سيد", "Said interview", yk.UNKNOWN), ("مقابلة مجد", "Majid interview", yk.UNKNOWN), ("مقابلة مارك", "Marek interview", yk.UNKNOWN),
    ("مقابلة سارة", "مقابلة دانا", ""), ("بودكاست سارة", "Sara Najib بودكاست", yk.UNKNOWN), ("بودكاست سارة", "دانا مع Sara بودكاست", ""), ("مقابلة سارة", "مقابلة سارة", yk.PASSED), ("Sam interview", "Some Amazing Moments interview", ""),
])
def test_the_name_check(query, title, want):
    assert yk.name_check(yk.ask_of(query), Card(title, "", VIDEO)) == want


def test_another_number_is_never_taken_for_a_nickname(monkeypatch, no_model):
    pages = {"results?": yt_page(video(1, "Unboxing the S25", "1 day ago"), video(2, "S25 review", "5 days ago"))}
    got, launched, _ = opened(monkeypatch, pages, "Zed S26 review")
    assert launched == [watch(1)] and got.data["is_that_kind"] is False, "the newest, as before, and no review is claimed"


def test_no_length_makes_a_podcast(monkeypatch, no_model):
    cabin = video(1, "Building a cabin in the snow", "2 days ago", "The Long Table", "45:00")
    stream = video(2, "Sunday stream", "1 day ago", "The Long Table", "11:00:00")
    episode = video(3, "The Long Table podcast with Robin Vale", "3 days ago", "The Long Table", "1:20:00")
    got, launched, _ = opened(monkeypatch, {"results?": yt_page(cabin, stream, episode)}, "The Long Table podcast")
    assert launched == [watch(3)], got.summary
    # No title says it: the channel's newest, as before.
    new = video(4, "Dana Olm: why we build bridges", "3 hours ago", "The Long Table", "1:50:00")
    got, launched, _ = opened(monkeypatch, {"results?": yt_page(cabin, new)}, "The Long Table podcast")
    assert launched == [watch(4)] and "do not say that there is none" in got.summary


def test_a_reviewer_known_by_another_name(monkeypatch, no_model):
    def page(handle):
        return {"results?": yt_page(video(1, "Nova 4 Review: two weeks later", "2 days ago", "Marcus Bell", "14:00", handle),
                                    video(2, "Orbit 9 Review", "3 weeks ago", "Marcus Bell", "15:00", handle),
                                    video(3, "Studio tour", "1 day ago", "Marcus Bell", "9:00", handle))}
    got, launched, _ = opened(monkeypatch, page("bellreviews"), "bellreviews review")
    assert launched == [watch(1)] and got.data["is_that_kind"] is True, "the channel's own short name is a name of it"
    for query in ("bellreviews review", "belly gadgets review"):
        got, launched, _ = opened(monkeypatch, page(""), query)
        assert launched == [watch(1)] and got.data["is_that_kind"] is None and "could not be checked" in got.summary


# =========================================================================== the decision model


def test_the_decision_model_finds_the_interview_whose_title_does_not_say_so(monkeypatch):
    model = Decisions("what comes after chips")
    monkeypatch.setattr(yk, "BACKEND", lambda ctx, client: model)
    got, launched, _asked = opened(monkeypatch, {WEEK: yt_page(AD, CLIP, STORY), MONTH: yt_page(CLIP, UNSAID, REAL)})
    assert launched == [watch(6)] and "the newest interview YouTube lists" in got.summary and got.data["is_that_kind"] is True
    assert len(model.asked) == 2  # one question sheet for a window, and no video is asked about twice
    seen = [line for context, _q in model.asked for line in context.splitlines() if line.startswith("v")]
    assert sum("Orbital: the untold story" in line for line in seen) == 1 and not any("30 days" in line for line in seen)
    assert "length 31:00; age 9 days ago" in " ".join(seen) and "Paper Summit" in " ".join(seen)
    assert all(q.kind == "yes_no" and "interview" in q.text for _c, qs in model.asked for q in qs)


def test_an_interview_with_another_about_the_person_is_for_the_decision_model(monkeypatch):
    about = video(9, "Interview with Robin Vale about Elena Marsh", "1 day ago", "City Stage", "12:00")
    pages = {WEEK: yt_page(about), MONTH: yt_page(about, REAL)}
    model = Decisions("The Long Table")
    monkeypatch.setattr(yk, "BACKEND", lambda ctx, client: model)
    assert opened(monkeypatch, pages)[1] == [watch(4)]
    # It says no to all of them: the newest opens, and no interview is claimed.
    monkeypatch.setattr(yk, "BACKEND", lambda ctx, client: Decisions("nothing"))
    got, launched, _ = opened(monkeypatch, pages)
    assert launched == [watch(9)] and got.data["is_that_kind"] is False


def test_the_titles_decide_when_the_decision_model_does_not_answer(monkeypatch):
    model = Decisions(fails=True)
    monkeypatch.setattr(yk, "BACKEND", lambda ctx, client: model)
    pages = {WEEK: yt_page(CLIP, STORY), MONTH: yt_page(CLIP, REAL)}
    assert opened(monkeypatch, pages)[1] == [watch(4)] and len(model.asked) == 1  # a model that is down is not asked again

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


# =========================================================================== the words


@pytest.mark.parametrize("query, kind, about", [
    ("Elena Marsh interview", "interview", ("elena", "marsh")), ("latest interview with Elena Marsh", "interview", ("elena", "marsh")),
    ("Elena Marsh interview 2026", "interview", ("elena", "marsh")), ("Elena Marsh full interview video", "interview", ("elena", "marsh")),
    ("مقابلة سارة نجيب", "interview", ("ساره", "نجيب")), ("آخر لقاء مع سارة نجيب", "interview", ("ساره", "نجيب")),
    ("última entrevista con Elena Marsh", "interview", ("elena", "marsh")), ("laatste interview met Elena Marsh", "interview", ("elena", "marsh")),
    ("dernière interview d'Elena Marsh", "interview", ("elena", "marsh")), ("podcast interview with Elena Marsh", "interview", ("elena", "marsh")),
    ("Elena Marsh podcast", "podcast", ("elena", "marsh")), ("بودكاست سارة نجيب", "podcast", ("ساره", "نجيب")),
    ("Orbital keynote", "keynote", ("orbital",)), ("speech recognition tutorial", "tutorial", ("speech", "recognition")),
    ("trailer for The Interview", "trailer", ("interview",)), ("The Interview trailer", "trailer", ("interview",)),
    ("bande annonce Lune Rouge", "trailer", ("lune", "rouge")), ("مراجعة هاتف نور", "review", ("هاتف", "نور")),
    ("reseña del teléfono Nova", "review", ("telefono", "nova")), ("شرح الجداول المحورية", "tutorial", ("جداول", "محوريه")),
    ("discurso de Elena Marsh", "speech", ("elena", "marsh")), ("lezing Elena Marsh", "talk", ("elena", "marsh")),
    ("cats", "", ()), ("peace talks", "", ()), ("Trailer Park Boys", "", ()), ("job interview tips", "", ()), ("The Talk", "", ()),
    ("speech recognition", "", ()), ("avances en inteligencia artificial", "", ()), ("cours du bitcoin", "", ()), ("latest podcast", "", ()),
])
def test_what_is_asked_for_in_five_languages(query, kind, about):
    ask = yk.ask_of(query)
    assert (ask.kind.key if ask.kind else "") == kind and ask.about == about


@pytest.mark.parametrize("request_, kind", [
    ("show me the latest interview with sam", "interview"), ("شغل اخر مقابله مع ساره", "interview"),
    ("pon la ultima entrevista de elena", "interview"), ("the latest video of sam, then write a review in word", ""),
    ("the latest interview with sam and the latest video of dana", ""), ("open an interview with sam", ""),
    ("the latest trailer park boys", ""),
])
def test_the_request_names_the_kind_only_right_beside_its_one_latest(request_, kind):
    got = yk.ask_of("sam", request_).kind
    assert (got.key if got else "") == kind


def test_a_kind_the_model_added_to_the_search_does_not_count():
    assert not yk.ask_of("Elena Marsh interview", "", "show me the latest video of elena marsh")
    assert yk.ask_of("Elena Marsh interview", "", "شغل آخر مقابلة مع إيلينا مارش")
    assert yk.ask_of("interview Elena Marsh", "", "the latest interview with elena marsh")
    # Said in an earlier line of the same request, it still does.
    assert yk.ask_of("Elena Marsh interview", "", "an interview with elena marsh . no, the latest one")
