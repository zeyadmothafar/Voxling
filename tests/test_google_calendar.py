"""Delete, move or rename an event in Google Calendar (office.calendar_event). On 22 Dec 2026 this still went to the
screen worker, about 5 s a click, while Teams and Outlook had a direct way.

Stand-ins only (``google_page.py``): no browser, no account and nothing of the user's is touched. The same page in a real
Chrome, Edge and Brave on a hidden desktop: ``test_google_calendar_real.py``.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.google_page import LANGUAGES, WORDS, GooglePage, event, install
from voxling.core import access, consent
from voxling.core.config import Settings
from voxling.skills import browsers, events
from voxling.skills import calendar_change as ch
from voxling.skills import google_calendar as gc
from voxling.skills.base import load_all
from voxling.skills.runner import DraftTracker, SkillRunner

TODAY, TOMORROW = date(2026, 12, 22), date(2026, 12, 23)  # a Tuesday
TITLE = "dummy event"
DELETE = "Delete the dummy event today at 10 pm"


def late(**kw):
    return event(TITLE, TODAY, "22:00", "22:30", **kw)


def budget():
    return event("Budget", TODAY, "09:00", "10:00")


def series():
    return [event(TITLE, TODAY + timedelta(days=7 * i), "22:00", "22:30", series="s") for i in range(-1, 3)]


class Desk:
    """One conversation with the made-up page: what was asked, and what came of a call."""

    def __init__(self, page, monkeypatch, *, settings=None):
        install(monkeypatch, page)
        load_all()
        self.page, self.asked = page, []
        self.runner = SkillRunner(settings or Settings())

    def say(self, words, answer=True, **args):
        async def confirm(request):
            from voxling.core import guest_card

            self.asked.append((str(request["title"]), str(request["detail"]), request["kind"]))
            card = guest_card.of(request)
            if card is not None and answer is True:
                guest_card.press(card["token"])  # a yes to a guest card is the press of its own Yes button
            self.page.lose_focus()
            return answer

        self.runner.drafts = DraftTracker(words)
        return asyncio.run(self.runner.call(events.NAME, {"title": TITLE, **args}, mode="background", confirm=confirm))

    def delete(self, words=DELETE, answer=True, when="today at 10 pm", **args):
        return self.say(words, answer, action="delete", when=when, **args)

    def change(self, words, when="today at 10 pm", **args):
        return self.say(words, action="change", when=when, **args)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for name, value in (("GAP_S", 0.001), ("GONE_S", 0.3)):
        monkeypatch.setattr(ch, name, value)
    for name, value in (("SETTLE_S", 0.05), ("FRESH_S", 0.3), ("STILL_S", 0.02), ("OPEN_S", 0.1), ("FORM_S", 0.2), ("FILL_S", 0.05),
                        ("SAVED_S", 0.1), ("TURN_S", 0.1), ("LOAD_S", 0.4)):
        monkeypatch.setattr(gc, name, value)
    monkeypatch.setattr(events, "NOW", lambda: datetime(2026, 12, 22, 8, 27))
    consent.drop()
    yield
    consent.drop()


# =========================================================================== delete


@pytest.mark.parametrize("app", ["chrome", "msedge", "brave"])
@pytest.mark.parametrize("view", ["day", "week", "month"])
def test_delete_asks_once_and_looks_again(monkeypatch, app, view):
    other = budget()
    page = GooglePage([other, late()], view=view, app=app)
    desk = Desk(page, monkeypatch)
    out = desk.delete()
    assert out["ok"] and out["verified"] is True, out
    assert desk.asked == [('Delete "dummy event", today at 22:00', "It comes off your calendar.", "delete")]
    assert page.events == [other] and not page.emails and page.tabs_open == 1 and page.view == view
    assert out["data"]["deleted"] is True and "it is gone" in out["seen"]
    assert page.pressed.count("delete") == 1 and "Sam Lee" not in str(out)


@pytest.mark.parametrize("lang", LANGUAGES)
@pytest.mark.parametrize("view", ["day", "week", "month"])
def test_delete_in_every_language_and_view(monkeypatch, lang, view):
    page = GooglePage([budget(), late()], lang=lang, view=view)
    desk = Desk(page, monkeypatch)
    out = desk.delete()
    assert out["verified"] is True and [e.title for e in page.events] == ["Budget"] and len(desk.asked) == 1, out


@pytest.mark.parametrize("lang", LANGUAGES)
def test_the_schedule_opens_the_day_by_its_address(monkeypatch, lang):
    """The schedule does not show all of a day for sure: an entry that names its day is used, else the day is opened."""
    page = GooglePage([budget(), late()], lang=lang, view="agenda")
    assert Desk(page, monkeypatch).delete()["verified"] is True and not page.opened
    page = GooglePage([budget(), late()], lang=lang, view="agenda", undated=True)
    out = Desk(page, monkeypatch).delete()
    assert out["verified"] is True and page.opened == ["https://calendar.google.com/calendar/u/0/r/day/2026/12/22"]
    assert "Voxling opened Google Calendar in Google Chrome" in out["summary"]


def test_a_no_deletes_nothing(monkeypatch):
    page = GooglePage([late()])
    desk = Desk(page, monkeypatch)
    out = desk.delete(answer=False)
    assert out["status"] == "declined" and len(page.events) == 1 and "delete" not in page.pressed


def test_an_event_that_is_not_there_is_never_asked_about(monkeypatch):
    """Only the day's own page, once it has finished loading, says that it is not there."""
    page = GooglePage([budget()], slow=2)
    desk = Desk(page, monkeypatch)
    out = desk.delete()
    assert not out["ok"] and not desk.asked and "is not in Google Calendar" in out["summary"] and page.view == "day"


def test_a_slow_page_is_waited_for(monkeypatch):
    for showing in ("closed", "behind"):  # opened by its address, or a tab the browser had put to sleep
        page = GooglePage([late()], showing=showing, slow=6)
        page.loading = 6
        assert Desk(page, monkeypatch).delete(DELETE + " in Google Calendar")["verified"] is True, showing


def test_the_card_that_is_still_open_is_used_as_it_is(monkeypatch):
    page = GooglePage([late()], card_closes=False)
    assert Desk(page, monkeypatch).delete()["verified"] is True and page.pressed == [TITLE, "delete"]


@pytest.mark.parametrize("names", [{}, {"close": "Shut"}])
@pytest.mark.parametrize("which", [0, 1])
def test_a_card_the_user_has_open_is_no_obstacle(monkeypatch, names, which):
    """This event's own card, or another one's, with a Close Voxling knows or without."""
    page = GooglePage([budget(), late()], names=names)
    page.card = page.events[which]
    out = Desk(page, monkeypatch).delete()
    assert out["verified"] is True and [e.title for e in page.events] == ["Budget"], out


def test_a_longer_title_is_another_event(monkeypatch):
    page = GooglePage([event("dummy event planning", TODAY, "22:00", "22:30")])
    desk = Desk(page, monkeypatch)
    assert not desk.delete()["ok"] and not desk.asked and len(page.events) == 1


@pytest.mark.parametrize("given,words,there,deleted", [
    ("dummy", "Delete the dummy event today at 10 pm", ["dummy event"], "dummy event"),
    ("Dummy event", "Delete the dummy event today at 10 pm", ["Dummy"], "Dummy"),
    ("dummy", "احذف الحدث dummy اليوم الساعة 10 مساء", ["Dummy Event"], "Dummy Event"),
    ("budget", "Cancel the budget meeting today at 10 pm", ["Budget", "Budget meeting"], "Budget meeting"),
    ("budget", "Delete budget today at 10 pm", ["Budget", "Budget meeting"], "Budget"),
    ("dummy", "Delete the dummy event today at 10 pm", ["dummy event planning"], "")])
def test_the_word_event_may_be_missing_or_too_much(monkeypatch, given, words, there, deleted):
    """Replays of 22 Dec 2026: for "delete the dummy event" the call's title was "dummy", and nothing was found."""
    page = GooglePage([event(t, TODAY, "22:00", "22:30") for t in there], view="month")
    desk = Desk(page, monkeypatch)
    out = desk.delete(words, title=given)
    assert [e.title for e in page.events] == [t for t in there if t != deleted], out
    assert [a[0] for a in desk.asked] == ([f'Delete "{deleted}", today at 22:00'] if deleted else [])


def test_the_real_name_stays_when_only_the_time_changes(monkeypatch):
    page = GooglePage([late()])
    out = Desk(page, monkeypatch).change("Move the dummy event to 4 pm", new_when="4 pm", title="dummy", when="today at 10 p m.")
    assert out["verified"] is True and [(e.title, e.a) for e in page.events] == [(TITLE, 960)], out


def test_the_same_title_on_another_day_is_left_alone(monkeypatch):
    keep = event(TITLE, TOMORROW, "22:00", "22:30")
    page = GooglePage([keep, late()])
    assert Desk(page, monkeypatch).delete()["verified"] is True and page.events == [keep]


def test_an_event_that_ends_the_next_day_belongs_to_the_day_it_starts(monkeypatch):
    for lang in LANGUAGES:
        page = GooglePage([event(TITLE, TODAY, "22:00", "01:00")], lang=lang)
        assert not Desk(page, monkeypatch).delete("Delete the dummy event tomorrow", when="tomorrow")["ok"] and page.events
        out = Desk(page, monkeypatch).delete()
        assert out["verified"] is True and not page.events, (lang, out)


def test_two_that_fit_are_asked_about_once_and_the_answer_is_the_yes(monkeypatch):
    early = event(TITLE, TODAY, "18:00", "18:30")
    page = GooglePage([early, late()])
    desk = Desk(page, monkeypatch)
    out = desk.delete("Delete the dummy event today", when="today")
    assert out["status"] == "asking" and "at 18:00, 22:00. Which one" in out["data"]["question"] and not desk.asked
    out = desk.delete("The 10 pm one")
    assert out["verified"] is True and page.events == [early] and not desk.asked


def test_two_at_the_same_time_are_never_chosen_between(monkeypatch):
    page = GooglePage([late(), late()])
    page.events[1].b = 1410
    desk = Desk(page, monkeypatch)
    monkeypatch.setattr(gc.cc, "_overlap", lambda a, b: False)
    line = page.line
    page.line = lambda e: line(e) + (" (Work)" if e is page.events[1] else "")
    monkeypatch.setattr(GooglePage, "page", _apart(GooglePage.page))
    out = desk.delete()
    assert not out["ok"] and "can't tell them apart" in out["summary"] and len(page.events) == 2 and not desk.asked


def _apart(real):
    def page(self, *a, **kw):
        out, n = real(self, *a, **kw), 0
        for i in out.items:
            if i.ref in self.events:
                i.screen_rect = (i.screen_rect[0] + 60 * n, *i.screen_rect[1:2], 58, i.screen_rect[3])
                n += 1
        return out

    return page


def test_another_time_is_said_before_anything_is_deleted(monkeypatch):
    page = GooglePage([event(TITLE, TODAY, "21:00", "21:30")])
    desk = Desk(page, monkeypatch)
    out = desk.delete()
    assert out["status"] == "asking" and "is at 21:00, not 22:00" in out["data"]["question"] and page.events
    assert desk.delete("yes", when="today at 9 pm")["verified"] is True and not desk.asked


# --------------------------------------------------------------------------- repeating events


@pytest.mark.parametrize("lang", LANGUAGES)
@pytest.mark.parametrize("answer,left", [("just this one", 3), ("all of them", 0)])
def test_a_repeating_event_asks_this_one_or_all(monkeypatch, lang, answer, left):
    page = GooglePage(series(), lang=lang)
    desk = Desk(page, monkeypatch)
    out = desk.delete()
    assert out["status"] == "asking" and "repeats. Only the one on" in out["data"]["question"] and len(page.events) == 4
    out = desk.delete(answer, series="this" if left else "all")
    assert out["verified"] is True and len(page.events) == left and not desk.asked, out
    assert page.pressed[-2:] == ["this" if left else "all", "ok"] and "following" not in page.pressed


def test_a_series_only_googles_dialog_shows_is_asked_then(monkeypatch):
    page = GooglePage(series(), quiet_series=True)
    desk = Desk(page, monkeypatch)
    out = desk.delete()
    assert out["status"] == "asking" and "repeats" in out["data"]["question"] and len(page.events) == 4
    assert not page.asking and page.pressed[-1] == "back"
    assert desk.delete("all of them")["verified"] is True and not page.events and len(desk.asked) == 1


def test_a_choice_that_can_not_be_made_for_sure_is_no_choice(monkeypatch):
    for break_it in ("not chosen", "not offered"):
        page = GooglePage(series(), names={} if break_it == "not chosen" else {"all": "Each and every one"})
        if break_it == "not chosen":
            page.chosen = lambda item: None
        desk = Desk(page, monkeypatch)
        desk.delete()
        out = desk.delete("all of them", series="all")
        assert not out["ok"] and len(page.events) == 4 and not page.asking and "ok" not in page.pressed, (break_it, out)


# --------------------------------------------------------------------------- events with guests


@pytest.mark.parametrize("lang", LANGUAGES)
def test_no_email_goes_to_the_guests(monkeypatch, lang):
    page = GooglePage([late(guests="mine")], lang=lang)
    desk = Desk(page, monkeypatch)
    out = desk.delete()
    assert out["verified"] is True and not page.events and not page.emails and page.pressed[-1] == "dont", out
    assert desk.asked[0][1] == "Other people are in it: it leaves their calendars too, and no email is sent." and len(desk.asked) == 1
    assert out["data"]["sent"] is False and "No email went to the other people" in out["summary"]


@pytest.mark.parametrize("words", ["Delete the dummy event today at 10 pm and tell the guests",
                                   "Delete the dummy event today at 10 pm and send them a cancellation",
                                   "Delete the dummy event today at 10 pm and let everyone know"])
def test_the_guests_are_told_when_the_user_says_so_and_the_question_says_it(monkeypatch, words):
    page = GooglePage([late(guests="mine")])
    desk = Desk(page, monkeypatch)
    out = desk.delete(words)
    assert page.emails == ["delete"] and "they are told that it is cancelled" in desk.asked[0][1] and out["data"]["sent"] is True


@pytest.mark.parametrize("words,told", [
    ("delete it and don't tell them", False), ("delete it without telling anyone", False), ("tell me when it is deleted", False),
    ("let me know when it's gone", False), ("delete it and notify everyone", True), ("elimínalo y avisa a los invitados", True),
    ("elimínalo pero no avises", False), ("supprime-la et préviens les invités", True), ("supprime-la sans prévenir personne", False),
    ("préviens-moi quand c'est fait", False), ("verwijder het en laat de gasten weten", True), ("laat me weten als het weg is", False),
    ("verwijder het, stuur ze geen mail", False), ("delete it, send them nothing", False), ("احذفه وخبرهم", True), ("احذفه وابعت لهم رسالة", True), ("احذفه بدون ما تخبرهم", False),
    ("خبرني لما تخلص", False), ("delete the dummy event", False)])
def test_telling_the_others_is_the_users_own_wish(words, told):
    assert gc.wants_told(words) is told


def test_someone_elses_meeting_says_that_they_may_be_told(monkeypatch):
    for lang in LANGUAGES:
        page = GooglePage([late(guests="theirs")], lang=lang)
        desk = Desk(page, monkeypatch)
        out = desk.delete()
        assert "Someone else made this meeting" in desk.asked[0][1] and out["verified"] is True and not page.events, lang


def test_a_series_with_guests_asks_one_question_and_sends_nothing(monkeypatch):
    many = series()
    for e in many:
        e.guests = "mine"
    page = GooglePage(many)
    desk = Desk(page, monkeypatch)
    out = desk.delete()
    assert "no email is sent" in out["data"]["question"] and "Only the one on" in out["data"]["question"]
    assert desk.delete("only this one")["verified"] is True and len(page.events) == 3 and not page.emails and not desk.asked


# --------------------------------------------------------------------------- when the page is not as known


@pytest.mark.parametrize("what", ["delete", "edit", "both"])
def test_a_name_that_is_different_changes_nothing(monkeypatch, what):
    names = {"delete": {"delete": "Bin it"}, "edit": {"edit": "Pencil"}, "both": {"delete": "Bin it", "edit": "Pencil"}}[what]
    page = GooglePage([late()], names=names)
    desk = Desk(page, monkeypatch)
    if what != "edit":  # the event's own page has a Delete too, for a card without one
        out = desk.delete()
        assert (out["verified"] is True and not page.events) if what == "delete" else (not out["ok"] and page.events)
        if what == "both":
            assert "Nothing was changed" in out["summary"] and "screen_job" in out["summary"] and not desk.asked
        return
    out = desk.change("Rename it to lunch", new_title="lunch")
    assert not out["ok"] and "Not changed" in out["summary"] and page.events[0].title == TITLE


def test_no_delete_anywhere_goes_on_with_the_screen_worker_and_the_same_yes(monkeypatch):
    page = GooglePage([late()], names={"delete": "Bin it", "menu_delete": "Bin it"})
    desk = Desk(page, monkeypatch)
    out = desk.delete()
    assert not out["ok"] and "Not deleted yet" in out["summary"] and "do not ask them again" in out["summary"] and page.events
    yes = consent.take(out["summary"].split('"')[1])
    assert yes is not None and yes.kind == "delete" and yes.clock == "22:00" and len(desk.asked) == 1


@pytest.mark.parametrize("names", [{"dont_send": "Keep quiet"}, {"dont_send": "Keep quiet", "send": "Shout"}])
def test_an_unknown_question_about_an_email_is_never_answered(monkeypatch, names):
    page = GooglePage([late(guests="mine")], names=names)
    desk = Desk(page, monkeypatch)
    out = desk.delete()
    assert not out["ok"] and page.events and not page.emails and "send" not in page.pressed and "dont" not in page.pressed, out


def test_deleted_is_never_said_while_it_is_still_there(monkeypatch):
    page = GooglePage([budget(), late()], works=False)
    out = Desk(page, monkeypatch).delete()
    assert not out["ok"] and out["verified"] is False and "Not deleted" in out["summary"]


def test_a_dialog_nobody_knows_that_hides_the_page_is_not_a_deletion(monkeypatch):
    page = GooglePage([budget(), *series()], names={"this": "x", "following": "y", "all": "z", "cancel": "k", "ok": "fine"})
    desk = Desk(page, monkeypatch)
    desk.delete()
    out = desk.delete("just this one")
    assert not out["ok"] and "Not confirmed" in out["summary"] and len(page.events) == 5


def test_a_card_of_another_event_is_never_deleted(monkeypatch):
    early = event(TITLE, TODAY, "18:00", "18:30")
    page = GooglePage([early, late()])
    press = page.press
    page.press = lambda item: press(SimpleNamespace(name=item.name, ref=early) if item.ref is page.events[1] else item)
    desk = Desk(page, monkeypatch)
    out = desk.delete()
    assert not out["ok"] and "another time" in out["summary"] and len(page.events) == 2 and "delete" not in page.pressed


def test_an_all_day_event_is_left_to_the_screen_worker(monkeypatch):
    page = GooglePage([event(TITLE, TODAY)])
    desk = Desk(page, monkeypatch)
    out = desk.delete("Delete the dummy event today", when="today")
    assert not out["ok"] and "all-day" in out["summary"] and "screen_job" in out["summary"] and page.events and not desk.asked


# =========================================================================== which calendar, which page


def test_a_closed_google_calendar_is_opened_on_the_day_and_said(monkeypatch):
    page = GooglePage([event(TITLE, date(2027, 1, 14), "15:00", "16:00")], showing="closed")
    desk = Desk(page, monkeypatch)
    out = desk.delete("Delete the dummy event on 14 January at 3 pm in my Google calendar", when="14 January at 3 pm")
    assert out["verified"] is True and page.opened == ["https://calendar.google.com/calendar/r/day/2027/1/14"]
    assert out["summary"].startswith("Voxling opened Google Calendar in Google Chrome on that day.") and len(desk.asked) == 1


def test_a_tab_behind_is_brought_to_the_front_not_opened_again(monkeypatch):
    page = GooglePage([late()], showing="behind")
    out = Desk(page, monkeypatch).delete("Delete the dummy event today at 10 pm in Google Calendar")
    assert out["verified"] is True and not page.opened


def test_several_browsers_ask_which_and_the_answer_is_used(monkeypatch):
    page = GooglePage([late()], showing="closed")
    desk = Desk(page, monkeypatch)
    monkeypatch.setattr(browsers, "INSTALLED", lambda: [browsers.Browser(k, browsers.KNOWN[k][0], "x") for k in ("chrome", "msedge", "brave")])
    monkeypatch.setattr(browsers, "SAVE", lambda s: None)
    words = "Delete the dummy event today at 10 pm in Google Calendar"
    out = desk.delete(words)
    assert not out["ok"] and out["data"]["ask_browser"] is True and not page.opened and not desk.asked
    out = desk.delete(words + " Chrome", browser="Chrome", remember=True)
    assert out["verified"] is True and len(page.opened) == 1


def test_a_signed_out_browser_is_told(monkeypatch):
    page = GooglePage([late()], showing="closed", signed_in=False)
    out = Desk(page, monkeypatch).delete("Delete the dummy event today at 10 pm in Google Calendar")
    assert not out["ok"] and "sign in" in out["summary"] and page.events


def test_the_week_beside_is_a_press_away_and_a_far_day_is_opened(monkeypatch):
    page = GooglePage([event(TITLE, TODAY + timedelta(days=9), "22:00", "22:30")])
    assert Desk(page, monkeypatch).delete("Delete it on 31 December at 10 pm", when="31 December at 10 pm")["verified"] is True
    assert page.pressed[0] == "next" and "mini" not in page.pressed and not page.opened
    page = GooglePage([event(TITLE, TODAY + timedelta(days=4), "22:00", "22:30")])  # Saturday, in this week
    assert Desk(page, monkeypatch).delete("Delete it on Saturday at 10 pm", when="Saturday at 10 pm")["verified"] is True
    assert "next" not in page.pressed
    page = GooglePage([event(TITLE, date(2027, 6, 1), "22:00", "22:30")], view="day")
    assert Desk(page, monkeypatch).delete("Delete it on 1 June at 10 pm", when="1 June at 10 pm")["verified"] is True
    assert "next" not in page.pressed and page.opened


def test_an_open_event_page_is_never_left_for_it(monkeypatch):
    page = GooglePage([budget(), late()])
    page.editing, page.form = page.events[0], page._values(page.events[0])
    out = Desk(page, monkeypatch).delete()
    assert out["verified"] is True and page.tabs_open == 2 and "leave" not in page.pressed


def test_an_address_without_a_day_is_today(monkeypatch):
    for view in ("day", "week"):
        page = GooglePage([late()], view=view, bare_address=True)
        assert Desk(page, monkeypatch).delete()["verified"] is True and not page.opened


def _two(page, monkeypatch, front):
    teams = SimpleNamespace(hwnd=5, app="ms-teams", title="Calendar | Microsoft Teams", own=False)
    word = SimpleNamespace(hwnd=6, app="winword", title="Plan - Word", own=False)
    monkeypatch.setattr(browsers, "WINDOWS", lambda: [word, teams, *page.windows()])
    monkeypatch.setattr(events, "FRONT", lambda: {"word": word, "teams": teams}.get(front) or page.windows()[0])
    monkeypatch.setattr(ch, "_window_plan", _never)


async def _never(base):
    raise AssertionError("Teams was used")


def test_the_calendar_named_then_the_one_in_front_then_the_one_it_was_made_in(monkeypatch):
    page = GooglePage([late()])
    desk = Desk(page, monkeypatch)
    _two(page, monkeypatch, "teams")
    assert desk.delete("Delete the dummy event today at 10 pm in Google Calendar", answer=False)["status"] == "declined"
    _two(page, monkeypatch, "google")
    assert desk.delete(answer=False)["status"] == "declined"
    _two(page, monkeypatch, "word")
    out = desk.delete(answer=False)
    assert out["status"] == "asking" and "Microsoft Teams, Google Calendar" in out["data"]["question"] and len(desk.asked) == 2
    ch.cc.remember(SimpleNamespace(opened_tabs=desk.runner.opened_tabs), "google", TITLE, datetime(2026, 12, 22, 22))
    assert desk.delete(answer=False)["status"] == "declined"


def test_it_is_not_there_but_was_made_in_another_calendar_is_a_question(monkeypatch):
    page = GooglePage([budget()])
    desk = Desk(page, monkeypatch)
    ch.cc.remember(SimpleNamespace(opened_tabs=desk.runner.opened_tabs), "teams", TITLE, datetime(2026, 12, 22, 22))
    out = desk.delete()
    assert not out["ok"] and "made an event of that name in Microsoft Teams" in out["summary"] and 'app="teams"' in out["summary"]


def test_an_event_named_after_google_is_no_calendar(monkeypatch):
    seen = []
    monkeypatch.setattr(events, "FRONT", lambda: SimpleNamespace(app="ms-teams", title="Calendar"))
    ctx = SimpleNamespace(request="delete the Google interview tomorrow at 3", opened_tabs={})
    seen.append(ch._calendar_of({}, ctx, "Google interview"))
    assert seen == ["teams"]


def test_a_blocked_browser_is_never_opened(monkeypatch):
    settings = Settings(app_permissions={"chrome": access.BLOCK})
    monkeypatch.setattr(access, "current", lambda a=access.Access(settings, layers=lambda: []): a)
    for showing in ("front", "closed"):
        page = GooglePage([late()], showing=showing)
        out = Desk(page, monkeypatch, settings=settings).delete("Delete the dummy event today at 10 pm in Google Calendar")
        assert not out["ok"] and not page.opened and not page.pressed, out


# =========================================================================== change


@pytest.mark.parametrize("lang", LANGUAGES)
@pytest.mark.parametrize("said,new_when,day,a,b", [
    ("Move the dummy event to 4 pm", "4 pm", TODAY, 960, 990),
    ("Move the dummy event to tomorrow at 9 am", "tomorrow at 9 am", TOMORROW, 540, 570),
    ("Move the dummy event to 14 January at 9 am", "14 January at 9 am", date(2027, 1, 14), 540, 570),
    ("Make the dummy event tomorrow 9 to 11 pm", "tomorrow 9 pm to 11 pm", TOMORROW, 1260, 1380)])
def test_moving_fills_the_events_page_and_checks_the_calendar(monkeypatch, lang, said, new_when, day, a, b):
    page = GooglePage([budget(), late()], lang=lang)
    desk = Desk(page, monkeypatch)
    out = desk.change(said, new_when=new_when)
    assert out["ok"] and out["verified"] is True and not desk.asked, out
    got = page.events[1]
    assert (got.title, got.day, got.a, got.b) == (TITLE, day, a, b) and page.pressed.count("save") == 1


@pytest.mark.parametrize("lang", LANGUAGES)
def test_renaming(monkeypatch, lang):
    page = GooglePage([late()], lang=lang)
    desk, undo = Desk(page, monkeypatch), []
    monkeypatch.setattr(desk.runner, "_note", lambda name, args, out, steps, **kw: undo.extend(steps or ()))
    out = desk.change("Rename the dummy event today at 10 pm to Lunch with Sam", new_title="Lunch with Sam")
    assert out["verified"] is True and [(e.title, e.a, e.b) for e in page.events] == [("Lunch with Sam", 1320, 1350)], out
    back, = undo
    assert back["args"]["new_title"] == TITLE and back["args"]["app"] == "google"


@pytest.mark.parametrize("answer,moved", [("only this one", 1), ("all of them", 4)])
def test_a_repeating_event_is_moved_as_the_user_says(monkeypatch, answer, moved):
    page = GooglePage(series())
    desk = Desk(page, monkeypatch)
    out = desk.change("Move it to 4 pm", new_when="4 pm", series="all")
    assert out["status"] == "asking" and "repeats" in out["data"]["question"] and all(e.a == 1320 for e in page.events)
    out = desk.change(answer, new_when="4 pm")
    assert out["verified"] is True and sum(e.a == 960 for e in page.events) == moved, out


def test_a_change_with_guests_sends_no_email(monkeypatch):
    page = GooglePage([late(guests="mine")])
    out = Desk(page, monkeypatch).change("Move it to 4 pm", new_when="4 pm")
    assert out["verified"] is True and page.events[0].a == 960 and not page.emails and page.pressed[-1] == "dont"


def test_a_change_the_guests_shall_hear_of_waits_for_the_user_to_save_and_send(monkeypatch):
    page = GooglePage([late(guests="mine")])
    out = Desk(page, monkeypatch).change("Move it to 4 pm and tell the guests", new_when="4 pm")
    assert out["ok"] and "NOT saved" in out["summary"] and "save" not in page.pressed and not page.emails


def test_a_page_that_does_not_take_the_time_is_not_saved(monkeypatch):
    page = GooglePage([late()], takes=False)
    out = Desk(page, monkeypatch).change("Move it to 4 pm", new_when="4 pm")
    assert not out["ok"] and "NOT saved" in out["summary"] and "save" not in page.pressed and page.events[0].a == 1320


def test_a_save_that_did_nothing_is_not_called_a_change(monkeypatch):
    page = GooglePage([late()], works=False)
    out = Desk(page, monkeypatch).change("Move it to 4 pm", new_when="4 pm")
    assert not out["ok"] and out["verified"] is False and "does not show as asked" in out["summary"], out


def test_an_unknown_question_after_save_is_told(monkeypatch):
    page = GooglePage([late(guests="mine")], names={"dont_send": "Keep quiet"})
    out = Desk(page, monkeypatch).change("Move it to 4 pm", new_when="4 pm")
    assert not out["ok"] and "NOT saved" in out["summary"] and page.events[0].a == 1320 and not page.emails


# =========================================================================== reading


@pytest.mark.parametrize("line,day,at,minutes", [
    ("10pm to 10:30pm, dummy event, Sam Lee, No location, December 22, 2026", TODAY, "22:00", 30),
    ("10:15 to 14:30, dummy event, Sam Lee, Accepted, Location: Room 5 at 9am, December 22, 2026", TODAY, "10:15", 255),
    ("De 11am a 1pm, dummy event, Sam Lee, Aceptado, Ubicación: Sala 2, 22 de diciembre de 2026", TODAY, "11:00", 120),
    ("de 10:15am à 2:30pm, dummy event, Sam Lee, Accepté, Lieu : Lyon, 22 décembre 2026", TODAY, "10:15", 255),
    ("Van 11am tot 1pm, dummy event, Sam Lee, Geaccepteerd, Geen locatie, 22. december 2026", TODAY, "11:00", 120),
    ("December 22, 2026 at 9:45pm to December 23, 2026 at 12am, dummy event, Sam Lee, No location,", TODAY, "21:45", 135),
    ("Van 22. december 2026 om 9:45pm tot 23. december 2026 om 1am, dummy event, Sam Lee, Geen locatie,", TODAY, "21:45", 195),
    ("All day, dummy event, Sam Lee, Location: 3pm room, December 22, 2026", TODAY, "", 0),
    ("dummy event, 10pm to 10:30pm, December 22, 2026", TODAY, "22:00", 30)])
def test_an_entrys_line_is_read(line, day, at, minutes):
    """The lines of other languages as public code has seen them; a time in the place's name is not the event's."""
    e = gc.read_entry(SimpleNamespace(role="button", name=line), TITLE, TODAY)
    assert (e.day, e.at, e.minutes) == (day, at, minutes)


@pytest.mark.parametrize("url,want", [
    ("https://calendar.google.com/calendar/u/0/r/week/2026/12/22?pli=1", ("week", TODAY, "0")),
    ("https://calendar.google.com/calendar/u/1/r/day/2026/12/22", ("day", TODAY, "1")),
    ("https://calendar.google.com/calendar/r", ("", None, "")), ("https://calendar.google.com/calendar/u/0/r/month", ("month", None, "0")),
    ("https://calendar.google.com/calendar/u/0/r/eventedit/M2E1b2M4?sf=true", ("eventedit", None, "0")),
    ("https://calendar.google.com.evil.example/calendar/u/0/r/day/2026/12/22", None),
    ("https://example.com/calendar/u/0/r/day/2026/12/22", None), ("", None)])
def test_the_address_says_what_the_page_shows(url, want):
    p = gc.place_of(url)
    assert (p and (p.kind, p.day, p.account)) == want


@pytest.mark.parametrize("title,yes", [
    ("Google Calendar - Week of December 21, 2026 - Google Chrome", True), ("Google Agenda - Semaine du 21 décembre 2026", True),
    ("تقويم Google\u200f - أسبوع 21 ديسمبر", True), ("Inbox - Gmail - Google Chrome", False), ("How to use Google Calendar - YouTube", False)])
def test_the_calendars_own_title(title, yes):
    assert gc.is_calendar_title(title) is yes


@pytest.mark.parametrize("shown,want", [
    ("Dec 22, 2026", "Jan 5, 2027"), ("22 dic 2026", "5 ene 2027"), ("22 déc. 2026", "5 janv. 2027"), ("22 dec 2026", "5 jan 2027"),
    ("22\u200f/12\u200f/2026", "05/01/2027"), ("12/22/2026", "01/05/2027"), ("٢٢\u200f/١٢\u200f/٢٠٢٦", "٠٥/٠١/٢٠٢٧"),
    ("22 ديسمبر 2026", "5 يناير 2027"), ("12/12/2026", ""), ("someday", "")])
def test_a_day_is_written_as_the_field_shows_it(shown, want):
    ways = gc.date_ways(shown, date(2027, 1, 5), TODAY)
    assert (want in ways[:4]) if want else ways == []


@pytest.mark.parametrize("shown,want", [
    ("10:00pm", "9:05am"), ("10:00 PM", "9:05 AM"), ("22:00", "09:05"), ("10:00 م", "9:05 ص"), ("10:00\u202fp.\u00a0m.", "9:05\u202fa.\u00a0m."),
    ("soon", "")])
def test_a_time_is_written_as_the_field_shows_it(shown, want):
    assert gc.clock_ways(shown, datetime(2027, 1, 5, 9, 5)) == ([want] if want else [])


def test_every_word_the_stand_in_shows_says_where_it_is_from():
    assert set(WORDS) == {"_about", "from", *LANGUAGES}
    assert len({frozenset(WORDS[lang]) for lang in LANGUAGES}) == 1


def test_nothing_from_the_calendar_reaches_the_log(monkeypatch, caplog):
    with caplog.at_level(logging.DEBUG, logger="voxling"):
        page = GooglePage([late()], showing="closed")
        Desk(page, monkeypatch).delete("Delete the dummy event today at 10 pm in Google Calendar")
        Desk(GooglePage([late()]), monkeypatch).change("Move it to 4 pm", new_when="4 pm")
    assert "google calendar: look: found" in caplog.text
    assert TITLE not in caplog.text and "Sam Lee" not in caplog.text and "/r/day" not in caplog.text
