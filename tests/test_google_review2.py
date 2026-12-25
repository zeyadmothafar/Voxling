"""The second independent review of guests in Google Calendar (24 Dec 2026, of the commits up to ``eec9501``).

Its blocker: a Remove outside the guest's own row could still be pressed, and the press that followed hid it. The stand-in
had lines 24 px high and every other button far away, so neither half of the rule was pinned by a test. Here the page is
as that review made it: lines 48 px high, a guest's Remove on the page only while the focus is on their line, and the
event's notification with a "Remove notification" of its own (no id of Google's) in the other column, at the first guest's
height and 80 px from that row.

Stand-ins only (``google_page.py``): no browser, no account and nothing of the user's is touched.
"""
from __future__ import annotations

import re

import pytest

from tests.google_page import LANGUAGES
from tests.test_google_guests import DAY, KIM, SAM, change, fast, page_of, the_event  # noqa: F401
from voxling.core.types import Element
from voxling.skills import calendar_change as ch
from voxling.skills import google_calendar as gc

GONE = "Remove kim@example.com from the dummy event"
OWN, OTHERS_OWN = str(("unguest", KIM)), str(("unguest", SAM))
FOREIGN = ("unnotify", "unmeet")  # the notification's and the meeting's own Remove: never a guest's


def presses(page) -> list[str]:
    """What was pressed of the things that matter here, in order."""
    return [p for p in page.pressed if p in (*FOREIGN, "save", "leave") or "unguest" in p]


# =========================================================================== 1. only the Remove of the guest's own row


def thing(n: int, role: str, name: str, rect: tuple, aid: str = "") -> Element:
    return Element(n, role, name, rect=rect, screen_rect=rect, ref=name, automation_id=aid)


def a_page(*more: Element) -> tuple[gc.Page, list[Element]]:
    """One guest's row, 48 px high, and whatever else is on the page."""
    page = gc.Page(None, 7, {"title": "x", "day": DAY.isoformat(), "at": "19:00"})
    return page, [thing(1, "row", KIM, (700, 200, 240, 48)), *more]


def test_the_remove_inside_the_guests_row_is_taken():
    page, items = a_page(thing(2, "button", "Remove", (910, 212, 24, 24)))
    assert page.remove_of(items, KIM) is items[1]


@pytest.mark.parametrize("rect", [
    (608, 212, 24, 24),  # 80 px beyond the row's left end, at its height: the review's button
    (500, 212, 24, 24),  # 188 px beyond it: inside the reach of four line heights the rule had
    (948, 212, 24, 24),  # just beyond its right end
    (910, 176, 24, 24), (910, 252, 24, 24),  # above and below it
])
def test_a_remove_outside_the_guests_row_is_never_taken(rect):
    """The distance half of the rule: with the reach as it was (``max(4 * h, 96)`` px beyond an end), the first three are
    taken."""
    page, items = a_page(thing(2, "button", "Remove", rect))
    assert page.remove_of(items, KIM) is None


@pytest.mark.parametrize("aid", ["xRemRtcBu", "xCancelBu", "xSaveBu", "xDetDlgDelBu"])
def test_a_fixed_control_of_the_page_is_never_a_guests_remove(aid):
    """The id half of the rule: one of Google's own controls is not a guest's Remove, wherever it stands and whatever it
    is called."""
    page, items = a_page(thing(2, "button", "Remove", (910, 212, 24, 24), aid))
    assert page.remove_of(items, KIM) is None


@pytest.mark.parametrize("name", ["Remove notification", "Remove attachment", "Remove conferencing", "Remove sam@example.com",
                                  "Eliminar notificación", "Supprimer la notification", "حذف الإشعار", "Remover", "Removed"])
def test_a_remove_of_something_else_is_never_taken_wherever_it_stands(name):
    """The name half: a word for Remove with more after it is the guest's only when that more is this guest."""
    page, items = a_page(thing(2, "button", name, (910, 212, 24, 24)))
    assert page.remove_of(items, KIM) is None


@pytest.mark.parametrize("name", ["Remove", "remove guest", "Remove kim@example.com", "Remove Kim@Example.com", "Quitar",
                                  "Supprimer l'invité", "kim@example.com verwijderen", "إزالة kim@example.com"])
def test_a_remove_that_names_only_this_guest_is_taken(name):
    page, items = a_page(thing(2, "button", name, (910, 212, 24, 24)))
    assert page.remove_of(items, KIM) is items[1]


def test_with_two_removes_in_the_row_neither_is_taken():
    page, items = a_page(thing(2, "button", "Remove", (880, 212, 24, 24)), thing(3, "button", "Remove", (910, 212, 24, 24)))
    assert page.remove_of(items, KIM) is None


def test_a_row_that_names_other_people_too_is_nobodys_own_line():
    """A line that sums up the guests holds every guest's Remove: it is not the line of one of them."""
    page = gc.Page(None, 7, {"title": "x", "day": DAY.isoformat(), "at": "19:00"})
    both = thing(1, "row", f"{KIM}, {SAM}", (700, 190, 240, 120))
    own = thing(2, "row", KIM, (700, 200, 240, 48))
    button = thing(3, "button", "Remove", (910, 212, 24, 24))
    assert page.line_of([both, own, button], KIM) is own and page.remove_of([both, own, button], KIM) is button
    assert page.line_of([both, button], KIM) is None and page.remove_of([both, button], KIM) is None


@pytest.mark.parametrize("shows", ["focus", "always"])
@pytest.mark.parametrize("lang", LANGUAGES)
def test_the_notifications_remove_is_never_pressed_for_a_guest(monkeypatch, shows, lang):
    """The review's run: the guest's own Remove is not on the page at the first look, and the notification's is the only
    button at that height that begins with a word for Remove. It was pressed, the guest stayed, the guest's own was
    pressed next, and the page was saved without its notification: "removed the guest", verified."""
    page = page_of(KIM, SAM, guest_line=("button", "row", "text"), remove_shows=shows, lang=lang)
    assert page.notification and page.meeting  # both are on the event's page, each with a Remove of its own
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert out["ok"] and out["verified"] is True and the_event(page).people == (SAM,), out
    assert presses(page) == [OWN, "save"] and page.lost == []


@pytest.mark.parametrize("says, at", [("word", "inside"), ("who", "inside"), ("who", "beyond")])
def test_a_guests_remove_is_known_by_the_word_alone_or_with_the_guest(monkeypatch, says, at):
    page = page_of(KIM, SAM, remove_says=says, remove_at=at)
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert out["ok"] and out["verified"] is True and presses(page) == [OWN, "save"] and page.lost == [], out


def test_a_remove_just_beyond_the_rows_end_is_not_pressed(monkeypatch):
    """A button that is only called Remove is a guest's by its place alone. Beyond the row's end it is left alone: nothing
    is pressed, nothing is saved, and the job can go on by the screen."""
    page = page_of(KIM, SAM, remove_says="word", remove_at="beyond", remove_shows="always")
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert not out["ok"] and presses(page) == [] and the_event(page).people == (KIM, SAM), out
    assert "no Remove on their own line" in out["summary"] and "screen_job" in out["summary"]


# =========================================================================== 1 and 2. a press that did not take the guest out


class Decoy:
    """A page whose first look shows a "Remove" inside the guest's row that is not theirs (it takes the notification off);
    with the focus on the line the guest's own Remove stands at another place."""

    @staticmethod
    def of(*people, **kw):
        page = page_of(*people, remove_shows="focus", **kw)
        read = page.page

        def with_decoy(hwnd=7, page_only=True):
            out = read(hwnd, page_only)
            if page.form is not None and not page.asking and page.focus != ("guest", KIM) and KIM in page.people:
                out.items.append(Element(len(out.items) + 1, "button", "Remove", rect=(760, 212, 24, 24),
                                         screen_rect=(760, 212, 24, 24), ref="unnotify"))
            return out

        page.page = with_decoy
        return page


def test_a_second_press_on_another_button_means_the_first_was_wrong_and_nothing_is_saved(monkeypatch):
    """The press that follows can't tell "unheard" from "another button": when the line's Remove is another button with the
    focus there, the first press went to something else. Nothing more is pressed, and nothing is saved."""
    page = Decoy.of(KIM, SAM)
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert not out["ok"] and presses(page) == ["unnotify"] and the_event(page).people == (KIM, SAM) and page.lost == [], out
    text = out["summary"]
    assert "their Remove is another button" in text and "NOT saved" in text
    assert "screen_job" not in text and "Do NOT go on with a screen job" in text and "Save once" not in text


@pytest.mark.parametrize("how", [{"remove_shows": "always", "remove_needs": "never"},
                                 {"remove_shows": "focus", "remove_needs": "never"},
                                 {"remove_says": "word", "remove_at": "inside", "remove_needs": "never"}])
def test_after_a_remove_that_did_not_take_the_guest_out_no_job_goes_on_from_that_page(monkeypatch, how):
    """In the state of the second real run the page would have been handed to a screen job with "click Save once": a
    page from which that press may have taken something else."""
    page = page_of(KIM, SAM, **how)
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    text = out["summary"]
    assert not out["ok"] and "save" not in page.pressed and the_event(page).people == (KIM, SAM), out
    assert "still listed after their own Remove was pressed" in text and "NOT saved" in text
    assert "screen_job" not in text and "Do NOT go on with a screen job" in text and "Save once" not in text
    assert OTHERS_OWN not in page.pressed and not set(FOREIGN) & set(page.pressed)


def test_with_no_remove_to_press_the_job_can_still_go_on_by_the_screen(monkeypatch):
    """Nothing was pressed there: the screen worker points at the guest's row, which the skill can't."""
    page = page_of(KIM, SAM, remove_shows="never")
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert not out["ok"] and presses(page) == [] and "screen_job" in out["summary"], out


def test_a_press_that_is_heard_only_with_the_focus_goes_to_the_very_same_button(monkeypatch):
    page = page_of(KIM, SAM, remove_shows="always", remove_needs="focus")
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert out["ok"] and out["verified"] is True and presses(page) == [OWN, OWN, "save"] and page.lost == [], out


def test_a_guest_who_is_back_on_the_page_before_save_is_not_saved(monkeypatch):
    """Gone at one reading of the page is not gone: the guests are read once more before Save."""
    page = page_of(KIM, SAM)
    press = page.press

    def comes_back(item):
        done = press(item)
        if item.ref == ("unguest", KIM):
            page.reads_back = page.reads + 1  # gone at the next reading of the page, and back at the one after it
        return done

    read = page.page

    def later(hwnd=7, page_only=True):
        if getattr(page, "reads_back", 0) and page.reads >= page.reads_back and KIM not in page.people and page.form is not None:
            page.people.insert(0, KIM)
        return read(hwnd, page_only)

    page.press, page.page = comes_back, later
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert not out["ok"] and "save" not in page.pressed and the_event(page).people == (KIM, SAM), out
    assert "listed on it again" in out["summary"] and "screen_job" not in out["summary"]


# =========================================================================== what lists a guest


@pytest.mark.parametrize("notes", ["Ask kim@example.com about the budget", "Agenda\n- kim@example.com brings the slides\n- lunch",
                                   "kim@example.com"])
def test_an_address_in_the_description_is_no_guest(monkeypatch, notes):
    """The real page shows the description's text. Any text that held the address counted as the guest: a new guest "was a
    guest already" and was never added."""
    page = page_of(notes=notes)
    _desk, out = change(page, monkeypatch, "Add kim@example.com to the dummy event", attendees=[KIM])
    assert out["ok"] and out["verified"] is True and the_event(page).people == (KIM,), out
    assert "a guest already" not in out["summary"] and the_event(page).notes == notes


@pytest.mark.parametrize("notes", ["Ask kim@example.com about the budget", "- kim@example.com brings the slides"])
def test_someone_named_only_in_the_description_is_not_taken_out(monkeypatch, notes):
    page = page_of(SAM, notes=notes)
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert presses(page) in ([], ["leave"]) and the_event(page).people == (SAM,) and the_event(page).notes == notes, out
    assert "not among its guests" in out["summary"]


def test_the_list_under_the_guests_field_lies_over_the_guests(monkeypatch):
    """On the real page the list under the field covers the lines of the guests the event has. One guest is put in and
    another taken out all the same, each by their own entry and their own Remove."""
    page = page_of(KIM, guest_way="pick", suggests=("other@example.org",))
    assert page.list_over
    _desk, out = change(page, monkeypatch, "Add sam@example.com to the dummy event and take kim@example.com out",
                        attendees=[SAM], remove_guests=[KIM])
    assert out["ok"] and out["verified"] is True and the_event(page).people == (SAM,), out
    assert presses(page) == [OWN, "save"] and str(("pick", SAM)) in page.pressed and page.lost == []


# =========================================================================== Enter, and a place of one word


def test_enter_is_pressed_only_with_the_focus_read_anew(monkeypatch):
    """After a pick that did not come, the focus as it was read before is up to a second old. It is read again before
    Enter: here it has left the guests field meanwhile, and is put back first."""
    page = page_of()
    fields, seen = page.fields, []

    def drift(hwnd):
        got = fields(hwnd)
        seen.append(page.focus)
        if page.focus == "guests" and len([f for f in seen if f == "guests"]) == 1:
            page.focus = "title"  # ... right after the reading that saw it in the guests field
        return got

    monkeypatch.setattr(page, "fields", drift)
    _desk, out = change(page, monkeypatch, "Add sam@example.com to the dummy event", attendees=[SAM])
    assert out["ok"] and the_event(page).people == (SAM,), out
    assert [p for p in page.pressed if p.startswith("enter")] == ["enter:guests"]  # never Enter in the title: that saves


@pytest.mark.parametrize("place", ["collapsed", "Expanded"])
def test_a_place_that_is_a_word_for_the_boxs_state_is_not_told_as_set(monkeypatch, place):
    """An empty place reads "collapsed": a place of that one word read as there already, and "nothing to change" was told."""
    page = page_of()
    _desk, out = change(page, monkeypatch, f"Set the place of the dummy event to {place}", location=place)
    assert not out["ok"] and "can't be told from an empty box" in out["summary"] and the_event(page).place == "", out
    assert "save" not in page.pressed


# =========================================================================== 6. a job that goes on says what to do


def test_a_new_guest_for_an_event_that_does_not_open_is_handed_to_no_job(monkeypatch):
    """The card did not open for the look, so the skill's own question about the guest was never put. The job that went on
    said: "Change the event ... in the calendar in Google Calendar: ."; then it named the guest and was told to type the
    address in and not to save. Since the fifth review of 25 Dec 2026 no job gets a guest: nobody had pressed a card for
    this one, and "do not press Save" was the only thing between the address and an invitation."""
    page = page_of(names={"edit": "Xyz", "delete": "Abc"})
    desk, out = change(page, monkeypatch, "Add sam@example.com to the dummy event", attendees=[SAM])
    text = out["summary"]
    assert not out["ok"] and desk.asked == [] and the_event(page).people == (), out
    assert "screen_job" not in text and "Do not go on with a screen job for this" in text
    assert f"NOT added: {SAM}" in text and "add the guest" not in text and "type the address" not in text


@pytest.mark.parametrize("args, said, wants", [
    ({"new_title": "Lunch with Sam"}, "Call the dummy event Lunch with Sam", "call it Lunch with Sam"),
    ({"new_when": "2 January 2027 at 8 pm"}, "Move the dummy event to 2 January at 8 pm", "move it to 2 January 2027 at 8 pm"),
    ({"location": "Room 4"}, "Put the dummy event in Room 4", "set its location field to 'Room 4'"),
    ({"remove_guests": [KIM]}, GONE, "remove the guest kim@example.com"),
])
def test_every_change_of_an_event_that_does_not_open_is_named_in_the_job(monkeypatch, args, said, wants):
    page = page_of(KIM, names={"edit": "Xyz", "delete": "Abc"})
    _desk, out = change(page, monkeypatch, said, **args)
    job = re.search(r'this text: "(.*)"', out["summary"])[1]
    assert not out["ok"] and wants in job and ": ." not in job, out


def test_a_job_with_nothing_in_it_is_never_handed_over():
    plan = {"action": "change", "app": "google", "title": "dummy event", "day": DAY.isoformat(), "at": "19:00"}
    assert "screen_job" not in ch._by_screen(plan, "Google Calendar") and "Do not go on with a screen job" in ch._by_screen(plan, "Google Calendar")
    shown = ch._by_screen({**plan, "show": True}, "Google Calendar")
    assert "Open the event dummy event" in shown and "change nothing" in shown
    only = ch._by_screen({**plan, "add": [SAM], "email": True}, "Google Calendar")
    assert "screen_job" not in only and f"NOT added: {SAM}" in only  # a guest alone is no job: no job adds one
    asked = ch._by_screen({**plan, "add": [SAM], "email": True}, "Google Calendar", done={"added": [SAM]},
                          stands="its own page is open and NOT saved, with the guest added")
    # The skill put the guest on the page itself, after the Yes button of their card: the job may save from there.
    assert "Save once" in asked and "do NOT answer it" in asked and "NOT added" not in asked


# =========================================================================== the third real run (24 Dec 2026, on 58aba26)
#
# The guest's line as the real page had it: a row 440 x 40 px, named by a row, two buttons and a text; the guest's own
# Remove a button at the row's height, 40 px beyond its end, named in five words with the guest's whole address, on the
# page whether or not the focus is on the line. The rule of ``58aba26`` (inside the row only) took nothing there.

REAL = "Remove kim@example.com from this event"
REAL_LINE = ("row", "button", "remove", "text")  # what names the guest there, in the page's order: two of them buttons


def real_row(*more: Element) -> tuple[gc.Page, list[Element]]:
    """The guest's row as the real page had it, and whatever else is on the page."""
    page = gc.Page(None, 7, {"title": "x", "day": DAY.isoformat(), "at": "19:00"})
    return page, [thing(1, "row", KIM, (700, 200, 440, 40)), *more]


def test_the_stand_in_has_the_guests_line_of_the_real_page(monkeypatch):
    """What the third real run read of the line, on the stand-in: so that a rule which fails there fails here."""
    page = page_of(KIM, SAM, guest_line=REAL_LINE, organizer="Dana Field")
    read, seen = page.page, []

    def kept(hwnd=7, page_only=True):
        out = read(hwnd, page_only)
        if page.form is not None and KIM in page.people and not seen:
            seen.append(list(out.items))
        return out

    page.page = kept
    change(page, monkeypatch, GONE, remove_guests=[KIM])
    items = seen[0]
    line = next(i for i in items if i.role == "row" and i.name == KIM)
    x, y, w, h = line.screen_rect
    assert (w, h) == (440, 40)
    assert [i.role for i in items if KIM in i.name] == ["row", "button", "button", "text"]
    own = [i for i in items if i.role == "button" and gc.remove_kind(i.name, KIM) == "named"]
    assert len(own) == 1 and len(own[0].name.split()) == 5 and not own[0].automation_id
    mx, my = own[0].screen_rect[0] + own[0].screen_rect[2] / 2, own[0].screen_rect[1] + own[0].screen_rect[3] / 2
    assert y <= my <= y + h and mx - (x + w) == 40  # at the row's height, 40 px beyond its end
    assert not any(i.role == "button" and gc.remove_kind(i.name, KIM) and gc._within(i, line.screen_rect) for i in items)
    # ... and the other buttons that begin with a word for Remove: the organizer's, the notification's, the meeting's
    others = [i for i in items if i.role == "button" and i.name.startswith("Remove") and i is not own[0]]
    assert len(others) >= 4 and sum(1 for i in others if i.automation_id) == 1
    assert not any(y <= i.screen_rect[1] + i.screen_rect[3] / 2 <= y + h for i in others if not i.automation_id and "@" not in i.name
                   and i.screen_rect[0] > 700)


def test_the_real_pages_remove_is_taken_forty_pixels_beyond_the_rows_end():
    page, items = real_row(thing(2, "button", "Mark kim@example.com as optional", (1140, 208, 24, 24)),
                           thing(3, "button", REAL, (1168, 208, 24, 24)))
    assert page.remove_of(items, KIM) is items[2]


@pytest.mark.parametrize("name, kind", [
    ("Remove", "bare"), ("Remove guest", "bare"), (REAL, "named"), ("Remove kim@example.com", "named"),
    ("kim@example.com uit deze afspraak verwijderen", "named"), ("Quitar a kim@example.com de este evento", "named"),
    ("Retirer kim@example.com de cet événement", "named"), ("إزالة kim@example.com من هذا الحدث", "named"),
    ("Remove sam@example.com from this event", ""), ("Remove kim@example.com and sam@example.com", ""),
    ("Remove notification", ""), ("Remove attachment", ""), ("Remove Kim Park from this event", ""),
    ("Mark kim@example.com as optional", ""), ("kim@example.com", ""), ("Do not remove kim@example.com yet", ""),
    ("Remove akim@example.com from this event", ""), ("", ""),
])
def test_how_a_buttons_name_makes_it_a_guests_remove(name, kind):
    assert gc.remove_kind(name, KIM) == kind


def test_a_guest_listed_by_a_name_is_named_in_their_remove_by_that_name():
    assert gc.remove_kind("Remove Kim Park from this event", KIM, "Kim Park") == "named"
    assert gc.remove_kind("Remove Sam Field from this event", KIM, "Kim Park") == ""
    assert gc.remove_kind("Remove sam@example.com from this event", KIM, "Kim Park") == ""


@pytest.mark.parametrize("more", [
    [(REAL, (1168, 160, 24, 24), "")],  # for this guest, and above their row
    [(REAL, (1168, 248, 24, 24), "")],  # ... and below it
    [("Remove sam@example.com from this event", (1168, 208, 24, 24), "")],  # at their height, and for another guest
    [("Remove notification", (1168, 208, 24, 24), "")],  # at their height, and of something else
    [("Remove", (1168, 208, 24, 24), "")],  # only called Remove, and beyond the row's end
    [(REAL, (1168, 208, 24, 24), "xRemRtcBu")],  # one of the page's fixed controls
    [(REAL, (1168, 208, 24, 24), ""), (REAL, (1100, 208, 24, 24), "")],  # two of them: neither
    [(REAL, (1168, 208, 24, 24), ""), ("Remove", (1100, 208, 24, 24), "")],  # ... of either kind
])
def test_what_is_not_the_guests_own_remove_on_the_real_pages_line(more):
    page, items = real_row(*(thing(n + 2, "button", name, rect, aid) for n, (name, rect, aid) in enumerate(more)))
    assert page.remove_of(items, KIM) is None


@pytest.mark.parametrize("lang", LANGUAGES)
def test_a_guest_is_taken_out_of_the_page_as_the_real_one_lists_them(monkeypatch, lang):
    """The whole way on the real page's shape, with the organizer listed above the guests by a name and with a Remove of
    their own, the notification's Remove and the meeting's on the page: one press, on the guest's own, and Save."""
    page = page_of(KIM, SAM, lang=lang, guest_line=REAL_LINE, organizer="Dana Field")
    desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert out["ok"] and out["verified"] is True and the_event(page).people == (SAM,), out
    assert presses(page) == [OWN, "save"] and page.lost == [] and str(("organizer", "remove")) not in page.pressed


def test_a_press_that_goes_unheard_is_made_once_more_and_then_the_guest_is_out(monkeypatch):
    """The second real run pressed once and the guest stayed. The Remove names the guest, so it is theirs wherever the
    page has moved it to in between: the same name is pressed once more, with the focus asked onto the line."""
    page = page_of(KIM, SAM, remove_needs="focus")
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert out["ok"] and out["verified"] is True and presses(page) == [OWN, OWN, "save"] and page.lost == [], out


def test_a_remove_that_hears_no_press_is_pressed_by_enter_with_the_focus_on_it(monkeypatch):
    """A web page can leave a press that comes without the pointer unheard, and hear the Enter key on the button that has
    the focus. Only for a Remove that names this guest, and only once the focus was read to be on that very button."""
    page = page_of(KIM, SAM, remove_needs="keys")
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert out["ok"] and out["verified"] is True and the_event(page).people == (SAM,) and page.lost == [], out
    assert presses(page) == [OWN, OWN, f"enter:{('unguest', KIM)}", "save"]


def test_enter_is_never_pressed_when_the_focus_is_not_read_on_the_guests_remove(monkeypatch):
    """Enter anywhere else can save the page. When the focus does not come to the button, no key is pressed, nothing is
    saved and no job goes on from that page."""
    page = page_of(KIM, SAM, remove_needs="keys", focus_lag=10_000)
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert not out["ok"] and the_event(page).people == (KIM, SAM) and "save" not in page.pressed, out
    assert not [p for p in page.pressed if p.startswith("enter:")]
    assert "still listed after their own Remove was pressed" in out["summary"] and "screen_job" not in out["summary"]


def test_enter_is_not_tried_for_a_button_that_is_only_called_remove(monkeypatch):
    page = page_of(KIM, SAM, remove_says="word", remove_at="inside", remove_needs="keys")
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert not out["ok"] and not [p for p in page.pressed if p.startswith("enter:")] and "save" not in page.pressed, out


def test_a_line_that_goes_late_is_read_once_more_before_the_guest_is_called_still_listed(monkeypatch):
    """The press was heard and the page took longer than a try is given: the guest is out, and that is what is said."""
    monkeypatch.setattr(gc, "GUEST_S", 0.1)
    page = page_of(KIM, SAM, remove_lag_s=0.25)
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert out["ok"] and out["verified"] is True and the_event(page).people == (SAM,) and page.lost == [], out


def test_each_try_to_take_a_guest_out_is_kept_for_the_log(monkeypatch):
    """What the next real run is to say: was the first press heard, the second, the key; and how long each waited."""
    seen: list[dict] = []
    remove = gc.Page.remove_guest

    def kept(self, address):
        try:
            return remove(self, address)
        finally:
            seen.append(dict(self.removal))

    monkeypatch.setattr(gc.Page, "remove_guest", kept)
    page = page_of(KIM, SAM, remove_needs="keys")
    change(page, monkeypatch, GONE, remove_guests=[KIM])
    got = seen[0]
    assert got["at_first_look"] is True and got["names_the_guest"] is True and got["focus_on_the_button"] is True
    assert [(way, went) for way, went, _s, _sent in got["tries"]] == [("press", False), ("press, focus on the line", False),
                                                                      ("enter, focus on the button", True)]
    # ... each with its seconds, and with whether the press or the key went out without an error from the app
    assert all(isinstance(s, float) and sent is True for _w, _g, s, sent in got["tries"]) and KIM not in str(got)


# =========================================================================== the fifth real run (24 Dec 2026, on 65e9205)
#
# The guest went at the first press. The real-calendar check then counted what was new on the page to find the answers
# of a question, at the moment the page had drawn itself anew, and took 19 of the page's own buttons for answers
# (``tests/test_real_check_google.py``). The skill counts nothing: it takes an answer by its whole name among what is
# new since the reading before Save. These tests draw the page anew in that very gap.


def redrawn_at_save(*people, **kw):
    """A page that draws itself anew at the moment Save is pressed (after the reading the skill's questions start from),
    and whose own controls are read behind a question, as on the real page."""
    page = page_of(*people, redraw_s=999.0, hidden_behind=False, **kw)
    press = page.press

    def anew(item):
        if item.ref == "save":
            page.moved += 16
        return press(item)

    page.press = anew
    return page


@pytest.mark.parametrize("lang", LANGUAGES)
def test_googles_question_after_save_is_answered_on_a_page_that_drew_itself_anew(monkeypatch, lang):
    """A new guest: Google asks whether to send the invitation, and the page's own buttons are new by their places too.
    The answer is still the question's own, and it is pressed once."""
    page = redrawn_at_save(lang=lang)
    desk, out = change(page, monkeypatch, attendees=["sam at example dot com"])
    assert out["ok"] and out["verified"] is True and the_event(page).people == (SAM,), out
    assert page.moved == 16 and page.pressed.count("save") == 1 and page.pressed.count("send") == 1 and page.lost == []
    assert page.emails == ["save"] and not {"unmeet", "unnotify"} & set(page.pressed)


def test_a_guest_is_taken_out_and_saved_on_a_page_that_drew_itself_anew(monkeypatch):
    page = redrawn_at_save(KIM, SAM)
    _desk, out = change(page, monkeypatch, GONE, remove_guests=[KIM])
    assert out["ok"] and out["verified"] is True and the_event(page).people == (SAM,) and page.lost == [], out
    assert page.moved == 16 and presses(page) == [OWN, "save"] and page.emails == []
