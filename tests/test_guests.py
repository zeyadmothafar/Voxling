"""Inviting people to a calendar event by a name, by a list of names or by an address (office.calendar_event, ``skills.guests``).

24 Dec 2026: "how this app can add attendees to Gmail or Teams events in a reliable way": every name becomes one address
(given, the people list, the calendar's own suggestions, else the user is asked), one guest card comes before anything is
saved, and the saved event is read again and held against what was approved.

Stand-ins only (``google_page.py``, a people list in a temporary folder): no browser, no account and nothing of the user's
is touched. Every address is made up, at example.com.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime

import pytest

from tests.google_page import GooglePage, event
from tests.test_calendar_events import zone
from tests.test_google_calendar import Desk
from voxling.core import allow_all, consent, guest_card
from voxling.core import people as P
from voxling.skills import calendar_change as ch
from voxling.skills import events
from voxling.skills import google_calendar as gc
from voxling.skills import guests as G
from voxling.skills.runner import DraftTracker
from voxling.skills.when import shown

NOW = datetime(2026, 12, 24, 9, 1)  # a Thursday
TODAY, FRIDAY = NOW.date(), date(2026, 12, 25)
TITLE = "Budget review"
WHEN = "Friday at 7 pm"
AT = shown(datetime(2026, 12, 25, 19, 0))
SAID = "Create an event called Budget review on Friday at 7 pm in my Google calendar and invite Sara and omar@example.com"
SARA, OMAR, KIM = "sara@example.com", "omar@example.com", "kim@example.com"
INVITES = "Google Calendar emails them the invitation when it is saved."
NO_INVITE = "No invitation is emailed. The event may still show on their calendar."


HOLD_S = 0.05


@pytest.fixture(autouse=True)
def fast(monkeypatch, tmp_path):
    for module, values in ((ch, {"GAP_S": 0.001, "GONE_S": 0.3}),
                           (gc, {"SETTLE_S": 0.05, "FRESH_S": 0.3, "STILL_S": 0.02, "OPEN_S": 0.1, "FORM_S": 0.2, "FILL_S": 0.05,
                                 "SAVED_S": 0.1, "TURN_S": 0.1, "LOAD_S": 0.4, "STEADY_S": 0.03, "SAME_PAGE_S": 0.1, "PICK_S": 0.02,
                                 "GUEST_S": 0.1}),
                           (G, {"LIST_S": 0.04, "LIST_STEADY_S": 0.03, "LIST_MAX_S": 0.25})):
        for name, value in values.items():
            monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(events, "NOW", lambda: NOW)
    monkeypatch.setattr(events, "ZONE", lambda: zone("Asia/Riyadh"))
    from voxling.brain.live import tools as live_tools

    monkeypatch.setattr(live_tools, "CARD_HOLD_S", HOLD_S)  # a spoken yes to a guest card is held this long, not 1.2 s
    monkeypatch.setattr(P, "store_path", lambda: tmp_path / "people.json")  # the people list of this test, and no other
    consent.drop()
    guest_card.forget()  # no card that an earlier test's answer took away, and no address of an earlier test to mask
    yield
    consent.drop()
    guest_card.forget()


def people(*lines: str) -> P.PeopleStore:
    store = P.PeopleStore()
    found, unread = P.parse_lines("\n".join(lines))
    assert not unread, unread
    store.add_many(found)
    return store


def page_of(there=(), **kw):
    return GooglePage([event("Budget", TODAY, "09:00", "10:00"), *there], at=TODAY, today=TODAY, **kw)


class Asked(Desk):
    """``Desk``, with the card of each question kept, and with what the user types or chooses on it before they answer."""

    def __init__(self, page, monkeypatch, **kw):
        super().__init__(page, monkeypatch, **kw)
        self.cards: list[dict | None] = []
        self.on_card: dict[int, str] = {}
        self.button = True  # False: a yes that did not come from the card's Yes button

    def say(self, words, answer=True, **args):
        async def confirm(request):
            self.asked.append((str(request["title"]), str(request["detail"]), request["kind"]))
            card = guest_card.of(request)
            self.cards.append(card)
            if card is not None and self.on_card:
                guest_card.put(card["token"], self.on_card)
            if card is not None and answer is True and self.button:
                guest_card.press(card["token"])  # the answer is the card's own Yes button: nothing else invites anyone
            self.page.lose_focus()
            return answer

        self.runner.drafts = DraftTracker(words)
        return asyncio.run(self.runner.call(events.NAME, {"title": TITLE, **args}, mode="background", confirm=confirm))


def make(page, monkeypatch, words=SAID, answer=True, on_card=None, **args):
    desk = Asked(page, monkeypatch)
    desk.on_card = on_card or {}
    return desk, desk.say(words, answer, **{"action": "make", "when": WHEN, "app": "google", **args})


def made(page):
    return next((e for e in page.events if e.title == TITLE), None)


def states(card):
    return [(g["said"], g["state"], g["address"], g["source"]) for g in card["guests"]]


# =========================================================================== what was said, one guest each


def test_names_and_addresses_come_apart_and_a_name_is_never_written_into_the_address_after_it():
    assert G.split(["Sara", "omar@example.com"]) == [("Sara", ""), ("omar@example.com", OMAR)]
    # In one breath: read whole, the words would give "saraandomar@example.com".
    assert G.split(["Sara and omar at example dot com"]) == [("Sara", ""), ("omar at example dot com", OMAR)]
    assert G.split("Sara, Omar Khan and kim@example.com") == [("Sara", ""), ("Omar Khan", ""), ("kim@example.com", KIM)]
    assert G.split(["invite Sara", "also to Omar"]) == [("Sara", ""), ("Omar", "")]
    assert G.split(["sam at example dot com"]) == [("sam at example dot com", "sam@example.com")]
    assert G.split(["Sam Lee <sam@example.com>"]) == [("Sam Lee <sam@example.com>", "sam@example.com")]
    assert G.split([]) == [] and G.split(None) == [] and G.split(["  "]) == []


def test_words_that_were_meant_as_an_address_are_no_name_to_look_up():
    people("Sam Lee <sam@example.com>")
    unclear, = G.resolve(["sam two lee at example dot com"])
    assert unclear.state == "unclear" and not unclear.address and not unclear.options
    half, = G.resolve(["sam@example"])
    assert half.state == "unclear"


# =========================================================================== the people list


def test_sara_takes_her_address_from_the_list_and_a_typed_address_is_taken_as_given():
    people("Sara Ahmed <sara@example.com>", "Lee Park <lee@example.com>")
    sara, omar = G.resolve(["Sara", "omar@example.com"], lines=(SAID,))
    assert (sara.address, sara.source, sara.name, sara.state) == (SARA, "list", "Sara Ahmed", "ok")
    assert (omar.address, omar.source, omar.state) == (OMAR, "given", "ok")


def test_ann_is_not_joann():
    people("Joann Lee <joann@example.com>")
    ann, = G.resolve(["Ann"])
    assert ann.state == "unknown" and not ann.options  # a part of a word fits nobody, and is not even offered
    people("Ann Lee <ann@example.com>")
    ann, = G.resolve(["Ann"])
    assert (ann.address, ann.source) == ("ann@example.com", "list")


def test_two_mohameds_are_asked_about():
    people("Mohamed Ali <m.ali@example.com>", "Mohamed Hassan <m.hassan@example.com>")
    guest, = G.resolve(["Mohamed"])
    assert guest.state == "which" and not guest.address
    assert [(o["name"], o["address"]) for o in guest.options] == [("Mohamed Ali", "m.ali@example.com"),
                                                                   ("Mohamed Hassan", "m.hassan@example.com")]
    full, = G.resolve(["Mohamed Hassan"])
    assert full.address == "m.hassan@example.com"


def test_mohamed_and_mohammed_are_one_name_and_mahmoud_is_another():
    people("Mohammed Saleh <m.saleh@example.com>")
    guest, = G.resolve(["Mohamed"])  # speech-to-text writes either spelling: the one saved Mohammed is meant
    assert guest.state == "ok" and guest.address == "m.saleh@example.com" and guest.source == "list"
    other, = G.resolve(["محمود"])  # Mahmoud: alike, another name: offered, never taken
    assert other.state == "which" and not other.address and [o["address"] for o in other.options] == ["m.saleh@example.com"]


def test_a_name_in_arabic_script_and_its_latin_spelling():
    people("Sara Ahmed <sara@example.com>")
    guest, = G.resolve(["سارة"])  # the same name in the other writing: hers (30 Dec 2026)
    assert (guest.state, guest.address, guest.source, guest.name) == ("ok", SARA, "list", "Sara Ahmed")
    near, = G.resolve(["سارا خان"])  # another family name: not her
    assert near.state == "unknown" and not near.address
    P.PeopleStore().add(P.Person("Omar Khan", OMAR, ("عمر خان",)))  # with its other name it is the same name
    omar, = G.resolve(["عمر خان"])
    assert (omar.address, omar.source, omar.name) == (OMAR, "list", "Omar Khan")
    first, = G.resolve(["عمر"])
    assert first.address == OMAR


def test_a_first_name_that_fits_two_people_is_never_taken_silently():
    people("Sara Ahmed <sara@example.com>", "Sara Khan <s.khan@example.com>", "Omar Khan <omar@example.com>")
    sara, khan = G.resolve(["Sara", "Khan"])
    assert sara.state == "which" and {o["address"] for o in sara.options} == {SARA, "s.khan@example.com"}
    assert khan.state == "which" and {o["address"] for o in khan.options} == {"s.khan@example.com", OMAR}


def test_each_person_once_and_an_unknown_name_stays_unknown():
    people("Sara Ahmed <sara@example.com>")
    got = G.resolve(["Sara", "sara@example.com", "SARA@EXAMPLE.COM", "Zed", "zed"])
    assert [(g.said, g.state) for g in got] == [("Sara", "ok"), ("Zed", "unknown")]
    assert G.to_remove(["Sara", "omar@example.com", "Zed"]) == ([SARA, OMAR], ["Zed"])


def test_a_people_list_that_can_not_be_read_asks_and_guesses_nothing(monkeypatch):
    monkeypatch.setattr(P.PeopleStore, "all", lambda self: (_ for _ in ()).throw(OSError("locked")))
    guest, = G.resolve(["Sara"])
    assert guest.state == "unknown"


# =========================================================================== the calendar's own suggestions


def test_a_line_of_the_list_gives_its_own_address_and_the_name_beside_it():
    assert G.read_row("Sara Ahmed sara@example.com") == ("Sara Ahmed", SARA)
    assert G.read_row("Sara Ahmed <sara@example.com>, press Tab to select") == ("Sara Ahmed", SARA)
    assert G.read_row("\u200fسارة أحمد sara@example.com") == ("سارة أحمد", SARA)
    assert G.read_row("sara@example.com") == ("", SARA)
    assert G.read_row("Sara Ahmed") is None and G.read_row("sara@example.com, omar@example.com") is None


def offered(*rows, **kw):
    return G.Offered(rows=list(rows), **kw)


def test_a_suggestion_is_taken_only_when_exactly_one_fits_the_name():
    one = G.judge(G.Guest("Sara"), offered(("Sara Ahmed", SARA), ("Omar Khan", OMAR)))
    assert (one.address, one.source, one.name) == (SARA, "suggestion", "Sara Ahmed")
    two = G.judge(G.Guest("Sara"), offered(("Sara Ahmed", SARA), ("Sara Khan", "s.khan@example.com")))
    assert two.state == "which" and [o["address"] for o in two.options] == [SARA, "s.khan@example.com"]
    assert all(o["source"] == "suggestion" for o in two.options)


def test_a_wrong_suggestion_is_never_taken_and_not_even_offered():
    for said, row in (("Ann", ("Joann Lee", "joann@example.com")), ("Sara", ("Omar Khan", OMAR)), ("Lee", ("Leena Park", "leena@example.com"))):
        got = G.judge(G.Guest(said), offered(row))
        assert got.state == "unknown" and not got.options, said


def test_a_suggestion_that_is_only_alike_is_offered_and_not_taken():
    near = G.judge(G.Guest("Mohamed"), offered(("Mohammed Saleh", "m.saleh@example.com")))
    assert near.state == "which" and not near.address
    bare = G.judge(G.Guest("Sara"), offered(("", SARA)))  # a line that is an address alone names nobody
    assert bare.state == "which" and not bare.address


def test_a_list_that_was_still_changing_and_a_line_without_an_address_take_nothing():
    moving = G.judge(G.Guest("Sara"), offered(("Sara Ahmed", SARA), settled=False))
    assert moving.state == "which" and not moving.address
    twin = G.judge(G.Guest("Sara"), offered(("Sara Ahmed", SARA), nameless=1, nameless_fit=1))  # another Sara, without an address
    assert twin.state == "which" and not twin.address
    other = G.judge(G.Guest("Sara"), offered(("Sara Ahmed", SARA), nameless=1))  # someone else's line: no matter
    assert other.address == SARA
    listed = G.judge(G.Guest("Sara", options=[{"name": "Sarah Lee", "address": "sarah@example.com", "source": "list"}]),
                     offered(("Sara Ahmed", SARA)))  # the people list had someone alike: the user chooses
    assert listed.state == "which" and [o["address"] for o in listed.options] == ["sarah@example.com", SARA]


# =========================================================================== the request, from the words to the calendar


def test_the_request_is_resolved_asked_once_saved_and_read_again(monkeypatch):
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    desk, out = make(page, monkeypatch, attendees=["Sara", "omar@example.com"])
    assert out["ok"] and out["verified"] is True, out
    # One question, with every guest by the whole address and whether an invitation is emailed.
    assert desk.asked == [(f'Save "Budget review", {AT}, and invite Sara Ahmed ({SARA}), {OMAR}', INVITES, "send")]
    card, = desk.cards
    assert card["title"] == TITLE and card["when"] == AT and card["calendar"] == "Google Calendar" and card["new"] is True
    assert states(card) == [("Sara", "ok", SARA, "list"), (OMAR, "ok", OMAR, "given")]
    assert card["emails"] is True and card["notice"] == [INVITES]
    # Saved with exactly those two, the invitation sent after the yes, and its card read again.
    assert made(page).people == (SARA, OMAR) and page.invited == [SARA, OMAR] and page.emails == ["save"]
    assert "its guest list is the one the user approved, by whole address" in out["summary"]
    assert out["data"]["guests_checked"] is True and out["data"]["guests_listed"] == 2 and out["data"]["sent"] is True
    assert page.card is made(page)  # its details are open at the end
    assert not [u for u in page.opened if u.endswith("/r/eventedit")]  # nobody had to be looked up in the calendar


def test_the_same_request_in_one_breath(monkeypatch):
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    desk, out = make(page, monkeypatch, attendees=["Sara and omar at example dot com"])
    assert out["verified"] is True and made(page).people == (SARA, OMAR), out
    assert "saraandomar" not in str(desk.asked) + str(out)


def test_a_no_saves_nothing_with_guests_and_the_user_is_told(monkeypatch):
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    desk, out = make(page, monkeypatch, answer=False, attendees=["Sara", "omar@example.com"])
    assert out["status"] == "declined" and "the user did not allow it" in out["summary"]
    assert made(page) is None and not page.opened and not page.invited and not page.emails and len(desk.asked) == 1


def test_the_card_comes_even_when_everything_is_allowed(monkeypatch):
    monkeypatch.setattr(allow_all, "active", lambda _settings: True)
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    desk, out = make(page, monkeypatch, answer=False, attendees=["Sara"])
    assert len(desk.asked) == 1 and desk.cards[0] is not None and made(page) is None and not page.emails, out


def test_no_invitation_is_emailed_when_the_user_said_so(monkeypatch):
    page = page_of()
    desk, out = make(page, monkeypatch, "Create an event called Budget review on Friday at 7 pm and invite omar@example.com "
                     "without sending an invitation", attendees=[OMAR])
    assert out["verified"] is True and made(page).people == (OMAR,), out
    assert desk.asked[0][1] == NO_INVITE and desk.cards[0]["emails"] is False and desk.cards[0]["notice"] == [NO_INVITE]
    assert not page.emails and not page.invited and page.pressed.count("dont") == 1 and out["data"]["sent"] is False
    assert "none was sent, as the user said" in out["summary"]


# =========================================================================== a name that fits two; a name nobody knows


def test_a_name_with_two_matches_asks_which_with_the_name_and_address_of_each(monkeypatch):
    people("Sara Ahmed <sara@example.com>", "Sara Khan <s.khan@example.com>")
    page = page_of()
    desk, out = make(page, monkeypatch, attendees=["Sara"])
    title, detail, _kind = desk.asked[0]
    assert "Sara (which one?)" in title
    assert f"Which Sara: Sara Ahmed <{SARA}>; Sara Khan <s.khan@example.com>? Choose on the card, or say which." in detail
    card = desk.cards[0]
    assert states(card) == [("Sara", "which", "", "")] and [o["address"] for o in card["guests"][0]["options"]] == [SARA, "s.khan@example.com"]
    # A yes without a choice saves nothing: the model is told to ask which.
    assert not out["ok"] and out["data"]["reason"] == "guest_address" and out["data"]["ask_user"] is True
    assert made(page) is None and not page.opened and '"Sara" fits 2 people' in out["summary"]
    assert "Never guess" in out["summary"]
    # Who the name fits is on the card and in its question. A result is kept in the history of a job: nobody from the
    # people list who was not chosen is in it.
    for private in (SARA, "s.khan@example.com", "Sara Ahmed", "Sara Khan"):
        assert private not in json.dumps(out, ensure_ascii=False, default=str), private


def test_the_one_chosen_on_the_card_is_invited(monkeypatch):
    people("Sara Ahmed <sara@example.com>", "Sara Khan <s.khan@example.com>")
    page = page_of()
    _desk, out = make(page, monkeypatch, on_card={0: "s.khan@example.com"}, attendees=["Sara"])
    assert out["verified"] is True and made(page).people == ("s.khan@example.com",) and page.invited == ["s.khan@example.com"], out


def test_an_unknown_name_asks_for_the_address_and_nothing_is_saved_without_it(monkeypatch):
    page = page_of()
    desk, out = make(page, monkeypatch, attendees=["Zed", "omar@example.com"])
    title, detail, _kind = desk.asked[0]
    assert "Zed (not in your people list: no address yet)" in title and OMAR in title
    assert detail == ("Not in your people list: Zed. Type the email address on the card, or say it. Add them in "
                      f"Settings > People and the name is enough next time. {INVITES}")
    assert states(desk.cards[0]) == [("Zed", "unknown", "", ""), (OMAR, "ok", OMAR, "given")]
    assert not out["ok"] and out["data"]["reason"] == "guest_address" and 'no email address for "Zed"' in out["summary"]
    assert made(page) is None and not page.invited and not [u for u in page.opened if "action=TEMPLATE" in u]


def test_the_box_on_the_card_takes_the_address_during_the_job(monkeypatch):
    page = page_of()
    desk, out = make(page, monkeypatch, on_card={0: " zed@example.com "}, attendees=["Zed", "omar@example.com"])
    assert out["verified"] is True and made(page).people == ("zed@example.com", OMAR), out
    assert page.invited == ["zed@example.com", OMAR] and len(desk.asked) == 1  # one question, and no second call


def test_a_wrong_address_is_put_right_on_the_card_and_what_is_no_address_saves_nothing(monkeypatch):
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    _desk, out = make(page, monkeypatch, on_card={0: "sara.ahmed@example.com"}, attendees=["Sara"])
    assert out["verified"] is True and made(page).people == ("sara.ahmed@example.com",), out
    page = page_of()
    for typed in ("not an address", ""):
        _desk, out = make(page, monkeypatch, on_card={0: typed}, attendees=["Sara"])
        assert not out["ok"] and out["data"]["reason"] == "guest_address" and made(page) is None, typed


def test_what_was_typed_on_a_card_nobody_said_yes_to_is_dropped(monkeypatch):
    page = page_of()
    desk, out = make(page, monkeypatch, answer=False, on_card={0: "zed@example.com"}, attendees=["Zed"])
    assert out["status"] == "declined" and guest_card.take(desk.cards[0]["token"]) == {}


# =========================================================================== Google Calendar's own suggestions, on its page


def test_a_name_the_calendar_knows_is_taken_from_its_own_suggestion(monkeypatch):
    page = page_of(contacts={KIM: "Kim Park", OMAR: "Omar Khan"})
    desk, out = make(page, monkeypatch, attendees=["Kim"])
    assert states(desk.cards[0]) == [("Kim", "ok", KIM, "suggestion")] and f"Kim Park ({KIM})" in desk.asked[0][0]
    # The blank page it was read on was opened once, nothing was added or saved on it, and it is closed again.
    assert sum(u.endswith("/r/eventedit") for u in page.opened) == 1 and "leave" in page.pressed
    assert out["verified"] is True and made(page).people == (KIM,) and page.invited == [KIM], out
    # Its card lists her by the name the calendar itself showed beside that address.
    assert "listed there by the name Google Calendar showed for that address" in out["summary"]


def test_the_lookup_presses_nothing_but_close_and_saves_nothing(monkeypatch):
    page = page_of(contacts={KIM: "Kim Park"})
    desk = Asked(page, monkeypatch)
    out = desk.say(SAID, False, action="make", when=WHEN, app="google", attendees=["Kim"])
    assert out["status"] == "declined" and page.pressed == ["leave"] and page.form is None and not page.blank
    assert [e.title for e in page.events] == ["Budget"] and not page.emails and not page.invited


def test_two_suggestions_that_fit_are_asked_about(monkeypatch):
    page = page_of(contacts={SARA: "Sara Ahmed", "s.khan@example.com": "Sara Khan"})
    desk, out = make(page, monkeypatch, attendees=["Sara"])
    assert states(desk.cards[0]) == [("Sara", "which", "", "")]
    assert [o["address"] for o in desk.cards[0]["guests"][0]["options"]] == [SARA, "s.khan@example.com"]
    assert not out["ok"] and made(page) is None


def test_a_wrong_suggestion_on_the_page_is_never_taken(monkeypatch):
    """The list offers Joann whatever is typed; "Ann" is not her."""
    page = page_of(contacts={"joann@example.com": "Joann Lee"}, suggests=("joann@example.com",))
    desk, out = make(page, monkeypatch, attendees=["Ann"])
    assert states(desk.cards[0]) == [("Ann", "unknown", "", "")] and "joann" not in str(desk.asked)
    assert not out["ok"] and made(page) is None and not page.invited


def test_a_list_that_has_not_finished_loading_is_not_read_as_all_of_it(monkeypatch):
    """Its first line comes first: taken then, the other Sara would never be seen."""
    contacts = {SARA: "Sara Ahmed", "s.khan@example.com": "Sara Khan"}
    page = page_of(contacts=contacts, list_slow=6)
    # The list must be the same for a quarter of a second here: the six reads that show its first line alone take
    # far less, also on a PC that is busy (with the other tests' 0.03 s, a slow moment made this test read like the
    # hasty reader below, once in the runs of 24 Dec).
    monkeypatch.setattr(G, "LIST_STEADY_S", 0.25)
    monkeypatch.setattr(G, "LIST_MAX_S", 2.0)
    desk, _out = make(page, monkeypatch, attendees=["Sara"])
    assert states(desk.cards[0]) == [("Sara", "which", "", "")] and len(desk.cards[0]["guests"][0]["options"]) == 2
    # The same page read at once, as a list that is believed at first sight: one line, and the wrong certainty.
    monkeypatch.setattr(G, "LIST_STEADY_S", 0.0)
    hasty, _out = make(page_of(contacts=contacts, list_slow=6), monkeypatch, answer=False, attendees=["Sara"])
    assert states(hasty.cards[0]) == [("Sara", "ok", SARA, "suggestion")]


def test_a_list_that_never_stops_changing_takes_nobody(monkeypatch):
    page = page_of(contacts={SARA: "Sara Ahmed", "s.khan@example.com": "Sara Khan"}, list_restless=True)
    desk, _out = make(page, monkeypatch, answer=False, attendees=["Sara"])
    assert desk.cards[0]["guests"][0]["state"] == "which" and not desk.cards[0]["guests"][0]["address"]


def test_lines_without_an_address_are_never_built_into_one(monkeypatch):
    page = page_of(contacts={KIM: "Kim Park"}, row_form="name")
    desk, out = make(page, monkeypatch, attendees=["Kim"])
    assert states(desk.cards[0]) == [("Kim", "unknown", "", "")] and "kim@" not in str(desk.asked)
    assert not out["ok"] and made(page) is None


def test_a_calendar_that_can_not_be_looked_at_asks_for_the_address(monkeypatch):
    page = page_of(contacts={KIM: "Kim Park"}, names={"guest_field": "Who is coming"})
    desk, out = make(page, monkeypatch, attendees=["Kim"])
    assert states(desk.cards[0]) == [("Kim", "unknown", "", "")] and not out["ok"] and made(page) is None


@pytest.mark.parametrize("states_shown", [True, False], ids=["boxes that open a list, as on the real page", "plain boxes"])
@pytest.mark.parametrize("hears", ["", "keys only"], ids=["hears what is put in it", "hears only keys"])
def test_the_lookup_reads_the_guests_box_however_the_page_shows_it(monkeypatch, states_shown, hears):
    """24 Dec 2026, the real page: the guests box opens a list, so it reads as "collapsed" when it is empty and as its
    text and "expanded" while the list is open. Read as it stands, an empty box held a guest, and a name with its list
    open was no name. A page may also hear only what is typed with keys."""
    page = page_of(contacts={KIM: "Kim Park", OMAR: "Omar Khan"}, states=states_shown, hears=hears)
    desk, out = make(page, monkeypatch, attendees=["Kim"])
    assert states(desk.cards[0]) == [("Kim", "ok", KIM, "suggestion")], desk.cards
    assert out["verified"] is True and made(page).people == (KIM,) and page.invited == [KIM], out
    assert sum(u.endswith("/r/eventedit") for u in page.opened) == 1 and "leave" in page.pressed


class _Box:
    def __init__(self, value, name="Add guests", role="combobox"):
        self.value, self.name, self.role = value, name, role


class _BoxPage:
    def __init__(self, box):
        self.box = box

    def named(self, names, known=False):
        return self.box


@pytest.mark.parametrize("value, holds", [
    ("collapsed", ""), ("expanded", ""), ("", ""), ("Add guests", ""),  # empty, however it reads
    ("Zed, expanded", "Zed"), ("Zed", "Zed"), ("zed@example.com, expanded", "zed@example.com"),
    ("  Omar   Khan , expanded", "Omar Khan"),
])
def test_what_the_guests_box_holds_is_read_without_its_state(value, holds):
    assert G.field_holds(_BoxPage(_Box(value))) == holds
    assert G.field_holds(_BoxPage(None)) == ""


@pytest.mark.parametrize("line, got", [
    ("Sara Ahmed (sara@example.com)", ("Sara Ahmed", SARA)),
    ("Sara Ahmed, sara@example.com, External", ("Sara Ahmed", SARA)),
    ("Sara Ahmed\nsara@example.com", ("Sara Ahmed", SARA)),
    ("Sara Ahmed Sara@Example.com", ("Sara Ahmed", "Sara@Example.com")),  # the address as it stands there
    ("sara@example.com Sara Ahmed", ("Sara Ahmed", SARA)),
    ("Sara Ahmed sara@example.com.", ("Sara Ahmed", SARA)),
    ("Sara Ahmed", None), ("Sara at example dot com", None),  # no address on the line: none is built
    ("Sara Ahmed sara@example.com omar@example.com", None),  # two: whose line is it?
    ("", None),
])
def test_a_line_of_the_list_as_a_calendar_may_write_it(line, got):
    assert G.read_row(line) == got


def test_a_line_that_only_repeats_what_was_typed_names_nobody(monkeypatch):
    """A calendar may show the typed words themselves as a line ("Zed"), with no address: nobody is taken for it, and
    it does not make a second person out of the one line that has an address."""
    echo = G.judge(G.Guest("Zed"), offered(nameless=1, nameless_fit=1))
    assert echo.state == "unknown" and not echo.options
    beside = G.judge(G.Guest("Zed"), offered(("Zed Park", "zed@example.com"), nameless=1, nameless_fit=1))
    assert beside.state == "which" and not beside.address, "a line without an address that fits may be another Zed"


def test_every_name_is_looked_up_on_one_page_and_the_field_is_emptied_between_them(monkeypatch):
    page = page_of(contacts={KIM: "Kim Park", OMAR: "Omar Khan", SARA: "Sara Ahmed"})
    filled, fill = [], page.fill
    monkeypatch.setattr(page, "fill", lambda item, text: (filled.append((item.ref, text)), fill(item, text))[1])
    desk, out = make(page, monkeypatch, "Create an event called Budget review on Friday at 7 pm and invite Kim, Omar and Zed",
                     answer=False, attendees=["Kim", "Omar", "Zed"])
    assert states(desk.cards[0]) == [("Kim", "ok", KIM, "suggestion"), ("Omar", "ok", OMAR, "suggestion"),
                                      ("Zed", "unknown", "", "")]
    assert sum(u.endswith("/r/eventedit") for u in page.opened) == 1, "one blank page for all of them"
    typed = [text for ref, text in filled if ref == "guests"]
    # Kim and Omar came by what was put in the box, and went the same way; Zed, whom nothing was listed for, was
    # typed with keys as well, and taken out with them.
    assert [t for t in typed if t] == ["Kim", "Omar", "Zed"] and typed.count("") == 2, typed
    assert page.pressed.count("keys:guests") == 2
    assert page.pressed.count("leave") == 1 and made(page) is None and not page.invited


# =========================================================================== after Save: what was approved, by whole address


def test_an_address_the_page_rewrote_is_told_and_never_called_done(monkeypatch):
    # The page swaps the address only as it saves: its form still showed the approved one. (A form that shows another
    # address before Save is not saved at all: ``tests/test_guests_review5b.py``.)
    people("Sara Ahmed <sara@example.com>")
    page = page_of(rewrites={SARA: "sara.a@example.com"}, rewrite_when="save", account="me@example.com")
    _desk, out = make(page, monkeypatch, attendees=["Sara"])
    assert not out["ok"] and out["verified"] is False and out["error"] == G.NOT_AS_APPROVED, out
    text = out["summary"]
    assert "its guest list is NOT what the user approved" in text and f"NOT listed on its card: {SARA}" in text
    assert "listed on its card and NOT approved by the user: sara.a@example.com" in text and "never say that the guests are done" in text
    assert out["data"]["guests_checked"] is False and out["data"]["guests_not_approved"] == 1 and out["data"]["saved"] is True


@pytest.mark.parametrize("how", [{"own_mark": "line"}, {"account": "me@example.com"}, {"own_mark": "line", "lang": "ar"}])
def test_the_organisers_own_address_on_the_card_is_no_stranger(monkeypatch, how):
    """Where the card marks the organiser's address on its own line, or the page names the account: that address is no
    guest."""
    page = page_of(card_own="me@example.com", **how)
    _desk, out = make(page, monkeypatch, attendees=[OMAR])
    assert out["verified"] is True and "Its card also lists the organiser's own address" in out["summary"], out
    assert out["data"]["guests_checked"] is True and out["data"]["guests_unsure"] == 0


def test_a_mark_on_the_line_under_an_address_does_not_make_it_the_organisers(monkeypatch):
    """The second review of 24 Dec: the mark was read with the line above it, so any address that stood there passed
    for the organiser's own. Such a card is told as not confirmed."""
    page = page_of(card_own="me@example.com", own_mark=True)
    _desk, out = make(page, monkeypatch, attendees=[OMAR])
    assert out["ok"] and out.get("verified") is None and out["data"]["guests_unsure"] == 1, out
    assert "could not confirm its guest list" in out["summary"]


def test_guests_the_card_lists_by_a_name_are_saved_and_not_called_checked(monkeypatch):
    """Someone the account knows shows by their name there: that is no proof of the address."""
    people("Kim Park <kim@example.com>")
    page = page_of(contacts={KIM: "Kim Park"})
    _desk, out = make(page, monkeypatch, attendees=["Kim"])
    assert out["ok"] and out.get("verified") is None and made(page).people == (KIM,), out
    assert "could not see every approved guest by the address" in out["summary"] and "never say that they are confirmed" in out["summary"]


def test_a_card_that_does_not_open_again_is_said_so(monkeypatch):
    async def unread(*_a):
        return None

    monkeypatch.setattr(G, "saved_card", unread)
    _desk, out = make(page_of(), monkeypatch, attendees=[OMAR])
    assert out["ok"] and out.get("verified") is None and "could NOT be read again" in out["summary"]


def test_the_comparison_is_by_the_whole_address():
    lines = ["Budget review", "2 guests", "joann@example.com", "omar@example.com"]
    got = G.compare(["ann@example.com", OMAR], lines, own="me@example.com")
    assert got.listed == [OMAR] and got.missing == ["ann@example.com"] and got.strangers == ["joann@example.com"] and got.differs
    same = G.compare([OMAR, "Joann@Example.com"], lines)
    assert same.same and not same.strangers
    none = G.compare([OMAR], ["Budget review", "Friday"])
    assert none.differs and not none.guests_shown and none.missing == [OMAR]
    before = G.compare([OMAR], ["old@example.com", OMAR, "new@example.com"], before={"old@example.com"})
    assert before.strangers == ["new@example.com"] and not before.may_be_own
    named = G.compare([KIM], ["1 guest", "Kim Park, Awaiting"], shown_as={KIM: "Kim Park"})
    assert named.same and named.by_name == [KIM]
    assert not G.compare([OMAR], None).read


# =========================================================================== an event that is there: a guest by a name


def change(page, monkeypatch, words, answer=True, on_card=None, **args):
    desk = Asked(page, monkeypatch)
    desk.on_card = on_card or {}
    return desk, desk.say(words, answer, **{"action": "change", "title": "dummy event", "when": "1 January 2027 at 7 pm", **args})


def week_of(*guests, **kw):
    day = date(2027, 1, 1)
    return GooglePage([event("Budget", day, "09:00", "10:00"), event("dummy event", day, "19:00", "20:00", people=guests)],
                      at=day, today=TODAY, **kw)


def test_a_guest_is_added_to_an_event_by_a_name_from_the_list(monkeypatch):
    people("Sara Ahmed <sara@example.com>")
    page = week_of()
    desk, out = change(page, monkeypatch, "Add Sara to the dummy event", attendees=["Sara"])
    assert desk.asked == [(f'Add Sara Ahmed ({SARA}) to "dummy event", Friday 1 January 2027, 19:00', INVITES, "send")]
    assert states(desk.cards[0]) == [("Sara", "ok", SARA, "list")] and desk.cards[0]["new"] is False
    assert out["verified"] is True and page.events[1].people == (SARA,) and page.invited == [SARA], out


def test_a_name_nobody_knows_is_typed_on_the_card_for_an_event_that_is_there(monkeypatch):
    page = week_of()
    desk, out = change(page, monkeypatch, "Add Zed to the dummy event")  # no guest at all: nothing to ask about
    assert not desk.cards
    desk, out = change(page, monkeypatch, "Add Zed to the dummy event", attendees=["Zed"])
    assert not out["ok"] and out["data"]["reason"] == "guest_address" and page.events[1].people == () and "edit" not in page.pressed
    desk, out = change(page, monkeypatch, "Add Zed to the dummy event", on_card={0: "zed@example.com"}, attendees=["Zed"])
    assert out["verified"] is True and page.events[1].people == ("zed@example.com",), out


def test_the_calendar_is_asked_before_the_event_is_looked_for(monkeypatch):
    """The blank page is closed again, and the event is found and changed on the calendar behind it."""
    page = week_of(contacts={KIM: "Kim Park"})
    desk, out = change(page, monkeypatch, "Add Kim to the dummy event", attendees=["Kim"])
    assert states(desk.cards[0]) == [("Kim", "ok", KIM, "suggestion")]
    assert out["verified"] is True and page.events[1].people == (KIM,) and page.pressed[0] == "leave", out


def test_a_guest_is_taken_out_by_a_name_from_the_list(monkeypatch):
    people("Sara Ahmed <sara@example.com>")
    page = week_of(SARA, OMAR)
    desk, out = change(page, monkeypatch, "Take Sara out of the dummy event", remove_guests=["Sara"])
    assert out["verified"] is True and page.events[1].people == (OMAR,) and not desk.asked and not page.emails, out


def test_an_address_on_the_card_that_nobody_approved_is_not_called_done(monkeypatch):
    page = week_of(rewrites={OMAR: "omar.k@example.com"}, account="me@example.com")
    _desk, out = change(page, monkeypatch, "Add omar@example.com to the dummy event", attendees=[OMAR])
    assert not out["ok"] and out["verified"] is False, out
    assert "its card now lists omar.k@example.com, which the user did not approve" in out["summary"]


# =========================================================================== privacy: the log


def test_the_log_has_counts_and_kinds_and_never_a_name_or_an_address(monkeypatch, caplog):
    people("Sara Ahmed <sara@example.com>", "Sara Khan <s.khan@example.com>", "Lee Park <lee@example.com>")
    with caplog.at_level(logging.DEBUG, logger="voxling"):
        make(page_of(contacts={KIM: "Kim Park"}), monkeypatch, attendees=["Lee", "omar@example.com", "Kim"])
        make(page_of(), monkeypatch, on_card={0: "s.khan@example.com", 1: "zed@example.com"}, attendees=["Sara", "Zed"])
        make(page_of(), monkeypatch, attendees=["Zed", "sam two lee at example dot com"])
        make(page_of(rewrites={OMAR: "omar.k@example.com"}, rewrite_when="save", account="me@example.com"), monkeypatch,
             attendees=[OMAR])
    text = caplog.text
    for part in ("guests: a new event: 3 guest(s): 1 given, 1 list, 1 suggestion", "guests: looked up 1 name(s) in the calendar: 1 taken",
                 "guests: suggestions for a name: 1 line(s) with an address, 0 without, settled", "1 which, 1 unknown",
                 "guests: the card gave 2 answer(s): 1 typed address(es)", "1 unknown, 1 unclear",
                 "guests: after Save: same; 2 of 3 approved listed, 1 by name", "guests: after Save: differs"):
        assert part in text, part
    for private in ("example.com", "@", "Sara", "Khan", "Lee", "Kim", "Park", "Zed", "omar", "sam two", "Budget review"):
        assert private not in text, private


def test_a_reason_for_the_log_has_no_name_no_address_and_nothing_quoted():
    told = G._kinds_only('the guests field holds "Kim Park kim@example.com" after kim was typed for KIM@example.com', ["Kim", ""])
    assert told == "the guests field holds <quoted> after <name> was typed for <address>"
    assert len(G._kinds_only("x" * 200, [])) == 80


def test_a_lookup_that_gets_stuck_logs_no_name(monkeypatch, caplog):
    def stuck(page, said):
        raise ch.Stuck(f'the list for "{said}" did not open')

    monkeypatch.setattr(G, "offered", stuck)
    with caplog.at_level(logging.DEBUG, logger="voxling"):
        desk, out = make(page_of(contacts={KIM: "Kim Park"}), monkeypatch, attendees=["Kim"])
    assert states(desk.cards[0]) == [("Kim", "unknown", "", "")] and not out["ok"]
    assert "the list for <quoted> did not open" in caplog.text
    for private in ("Kim", "Park", "example.com"):
        assert private not in caplog.text, private
