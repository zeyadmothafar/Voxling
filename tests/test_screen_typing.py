"""Typing that sticks, and steps that do not go round in a circle (24 Dec 2026), with fakes only.

The page here behaves like the ones that failed: its guests box takes nothing but keys, offers what was typed as a
suggestion a moment after the last key, and makes a guest of it at Enter (only while the suggestion shows) or at a
click on the suggestion. Text that is merely in the box is no guest.
"""
from __future__ import annotations

import asyncio
import io
import logging
import time
import zlib

import pytest
from PIL import Image, ImageDraw

from tests.test_fast_press import Decisions
from tests.test_screen_worker import Events, Monitor, Screen, Script, Shell, WIN, run
from voxling.brain import screen_worker as sw
from voxling.brain.computer_use import Action
from voxling.brain.executor import Executor, choose_click_action
from voxling.brain.screen_worker import ScreenWorker
from voxling.brain.typed import AGAIN, IN_ALREADY, STILL_THERE, TWICE, Repeats, Typing, came_up, offered
from voxling.core.config import Settings
from voxling.core.safety import SafetyGate
from voxling.core.types import ActionResult, Display, Element, ElementTable, Frame, WindowInfo

GUEST = "sam@example.com"


class Page:
    """The form, as the list of its controls and as what takes the keys and clicks."""

    name = "fake"

    def __init__(self, *, delay=0.05, offers=True, suggestion="{text}", refuses=True, window=WIN, uia_focus=True):
        self.delay, self.offers, self.suggestion, self.refuses, self.window = delay, offers, suggestion, refuses, window
        self.uia_focus = uia_focus  # does a "focus" through accessibility put the keyboard there?
        self.title = self.text = self.focus = ""
        self.guests: list[str] = []
        self.saved: list[str] | None = None
        self.acts: list[tuple] = []
        self.events: list = []
        self.typed_at = 0.0
        self.entered_at: list[float] = []
        self.selected = False
        self.held: set[str] = set()
        self.row = 0  # a list in which the arrow keys move
        self.pointer = (0, 0)
        self.released = 0
        self.box_h = 24  # the guests box's height in the picture
        self.scale = 1.0  # the display's scaling
        self.tiny = 0  # a small thing in the picture that some keys move (a caret, a highlight)

    # ---- the page itself
    def offering(self) -> bool:
        return self.offers and bool(self.text) and time.monotonic() - self.typed_at >= self.delay

    def stamp(self) -> tuple:
        return self.title, self.text, self.focus, tuple(self.guests), self.offering(), self.saved, self.row

    def take(self) -> None:
        self.guests.append(self.text)
        self.text = ""

    def controls(self) -> list[Element]:
        def el(n, role, name, rect, value=None, acts=("invoke",), focused=False):
            return Element(n=n, role=role, name=name, value=value, rect=rect, focused=focused,
                           screen_rect=(rect[0] + 100, rect[1] + 50, rect[2], rect[3]), actions=frozenset(acts))

        out = [el(1, "field", "Add title", (20, 20, 200, 24), self.title, ("set_value", "focus"), self.focus == "title"),
               el(2, "field", "Add guests", (20, 60, 200, self.box_h), self.text, ("set_value", "focus"),
                  self.focus == "guests"),
               el(3, "button", "Save", (20, 240, 60, 24))]
        if self.offering():
            out.append(el(4, "row", self.suggestion.format(text=self.text), (20, 86, 200, 22), None, ("select",)))
        out += [el(10 + i, "button", f"Remove {g}", (240, 60 + 26 * i, 150, 22)) for i, g in enumerate(self.guests)]
        return out

    # ---- as the window's controls (UI Automation)
    def snapshot(self, frame, hwnd=None, *, limit=160):
        return ElementTable(elements=self.controls(), window=self.window, frame_seq=frame.seq)

    def is_current(self, element):
        return True

    def act(self, element, action, text=""):
        self.acts.append((element.name, action, text))
        if action == "set_value":
            if element.name == "Add title" or not self.refuses:
                if element.name == "Add title":
                    self.title = text
                else:
                    self.text, self.typed_at = text, time.monotonic()
                return ActionResult(True, via="uia-set_value")
            return ActionResult(False, error="needs_drive", detail='"Add guests" did not accept the text; it has '
                                                                   "to be typed with the keyboard.")
        if action != "focus" or self.uia_focus:
            self.press(element.name, element.role)
        return ActionResult(True, via="uia-" + action)

    def press(self, name, role):
        if role == "row":
            self.take()
        elif name == "Save":
            self.saved = list(self.guests)
        elif role == "field":
            self.focus = "title" if name == "Add title" else "guests"
        else:
            self.focus = ""

    # ---- as the mouse and keyboard
    def post(self, events):
        for e in events:
            self.events.append(e)
            if e.kind.startswith("mouse") and e.x:  # a press by itself comes where the pointer was moved to
                self.pointer = (e.x, e.y)
            if e.kind == "mouse_down":
                at = (self.pointer[0] - 100, self.pointer[1] - 50)
                hit = next((c for c in reversed(self.controls())
                            if c.rect[0] <= at[0] < c.rect[0] + c.rect[2] and c.rect[1] <= at[1] < c.rect[1] + c.rect[3]),
                           None)
                self.press(hit.name if hit else "", hit.role if hit else "")
            elif e.kind == "text":
                if self.focus == "guests":
                    self.text = ("" if self.selected else self.text) + e.text
                    self.typed_at = time.monotonic()
                elif self.focus == "title":
                    self.title = ("" if self.selected else self.title) + e.text
                self.selected = False
            elif e.kind == "key_down":
                self.held.add(e.key)
                if e.key == "a" and "ctrl" in self.held:
                    self.selected = True
                elif e.key in ("delete", "backspace") and self.selected:
                    if self.focus == "guests":
                        self.text = ""
                    elif self.focus == "title":
                        self.title = ""
                    self.selected = False
                elif e.key == "enter":
                    self.entered_at.append(time.monotonic())
                    if self.focus == "guests" and self.offering():
                        self.take()
                elif e.key == "down":
                    self.row += 1
                elif e.key in ("backspace", "tab", "right"):
                    self.tiny += 1
            elif e.kind == "key_up":
                self.held.discard(e.key)

    def release_all(self):
        self.released += 1


class PageScreen(Screen):
    """The page's picture: it shows what the page holds, so a step that changes the page changes the picture."""

    def __init__(self, page):
        super().__init__()
        self.page = page

    def displays(self):
        return [Display(id=1, x=0, y=0, width=800, height=600, primary=True, scale=self.page.scale)]

    def grab(self, display=None, *, max_edge=1280, quality=70):
        self.seq += 1
        img = Image.new("RGB", (800, 600), "white")
        d = ImageDraw.Draw(img)
        for i, part in enumerate(self.page.stamp()):
            h = zlib.crc32(repr(part).encode())
            d.rectangle((120 + 50 * i, 200, 150 + 50 * i, 230 + h % 40), fill=(h % 200, (h >> 8) % 200, (h >> 16) % 200))
        if self.page.tiny:  # two pixels wide: there at full size, lost in a coarse look at the window
            d.rectangle((400 + 4 * self.page.tiny, 300, 401 + 4 * self.page.tiny, 301), fill="black")
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return Frame(jpeg=buf.getvalue(), width=800, height=600, region=(0, 0, 800, 600), display_id=1, seq=self.seq)


@pytest.fixture(autouse=True)
def quick_pages(monkeypatch):
    """The waits of a real page, shortened: the page here offers after 50 ms."""
    monkeypatch.setattr(sw, "SETTLE_S", 0.02)
    monkeypatch.setattr(sw, "OFFER_QUIET_S", 0.12)
    monkeypatch.setattr(sw, "FOCUS_S", 0.1)


def form(turns, page=None, *, answer=True, window=WIN, check=("yes", "the guest is on the event"), decisions=None,
         mode="drive"):
    page = page or Page(window=window)
    s = Settings()
    s.mode, s.drive_allowed, s.drive_fallback = mode, True, "session"
    screen, events = PageScreen(page), Events(answer)

    class Front(Shell):
        def foreground(self):
            return window

        def window_at(self, sx, sy):
            return window

    ex = Executor(settings=s, capture=screen, elements=page, shell=Front(), input_backend=page, monitor=Monitor(),
                  gate=SafetyGate(confirmations=True), events=events)

    async def checker(job, before, now, state):
        return check

    client = Script(turns)
    w = ScreenWorker(executor=ex, capture=screen, elements=page, shell=Front(), settings=s, events=events,
                     client=client, checker=checker, progress=lambda line: None,
                     decider=(lambda: decisions) if decisions is not None else None)
    return w, page, client, events


def texts(page):
    return [e.text for e in page.events if e.kind == "text"]


BOX = {"x": 120, "y": 72}  # the guests box, in the window's picture
FINISH = [Action("finish", {"success": True, "summary": "Added."})]

# --------------------------------------------------------------------------- typing that sticks


def test_the_enter_asked_for_with_the_text_waits_for_the_page():
    """Enter sent together with the text came before the page had offered anything, and did nothing (24 Dec)."""
    w, page, client, _ = form([[Action("click", BOX), Action("type", {"text": GUEST, "press_enter": True}),
                                Action("control", {"id": "c3", "action": "invoke"})], FINISH],
                              Page(suggestion="Sam Lee {text}", delay=0.08))
    out = run(w.run("add the guest and save"))
    assert out.state == "done" and page.saved == [GUEST]
    assert texts(page) == [GUEST]
    typed = max(i for i, e in enumerate(page.events) if e.kind == "text")
    assert not [e for e in page.events[:typed] if e.kind == "key_down" and e.key == "enter"]
    assert page.entered_at and page.entered_at[0] - page.typed_at >= page.delay or page.guests  # after the offer
    assert "the page took the text" in client.seen[1][0] and "Remove sam@example.com" in client.seen[1][0]
    assert len(client.seen) == 2  # the three steps came in one reply and were all done


def test_the_suggestion_that_is_the_text_is_picked_without_another_reply():
    w, page, client, _ = form([[Action("click", BOX), Action("type", {"text": GUEST})], FINISH])
    out = run(w.run("add the guest"))
    assert out.state == "done" and page.guests == [GUEST] and texts(page) == [GUEST]
    assert not page.entered_at  # picked, not entered
    assert "which Voxling picked" in client.seen[1][0]
    assert out.actions == 3  # the click, the typing, and the pick Voxling made itself


def test_a_contact_line_with_the_typed_address_is_the_one_to_pick():
    w, page, client, _ = form([[Action("click", BOX), Action("type", {"text": GUEST})], FINISH],
                              Page(suggestion="Sam Lee {text}"))
    run(w.run("add the guest"))
    assert page.guests == [GUEST]


def test_a_suggestion_that_only_starts_like_the_text_is_left_to_the_model():
    """A search box's "budget" is not its suggestion "budget 2025": Voxling picks nothing by itself."""
    w, page, client, _ = form([[Action("click", BOX), Action("type", {"text": "budget"})],
                               [Action("finish", {"success": False, "summary": "It needs a choice."})]],
                              Page(suggestion="{text} 2025"))
    run(w.run("look for the budget"))
    assert page.guests == [] and page.text == "budget"
    told = client.seen[1][0]
    assert "a list of suggestions is open" in told and '"budget 2025"' in told and "has not taken the text" in told


def test_the_rest_of_a_reply_waits_while_the_page_has_not_taken_the_text():
    """Save was planned on the text being in. With a list still open under the box it is not: the model looks first."""
    w, page, client, _ = form([[Action("click", BOX), Action("type", {"text": "budget"}),
                                Action("control", {"id": "c3", "action": "invoke"})],
                               [Action("control", {"id": "c4", "action": "select"}),
                                Action("control", {"id": "c3", "action": "invoke"})], FINISH],
                              Page(suggestion="{text} 2025"))
    out = run(w.run("add the budget and save"))
    assert out.state == "done" and page.saved == ["budget"]  # saved once, after the pick
    assert page.acts.count(("Save", "invoke", "")) == 1


def test_after_the_quick_pick_the_reply_that_waited_goes_on():
    """One reply planned the whole form. The box's list needed a choice, the decision model made it, and the steps
    that came after go on: the screen model is not asked for the same steps a second time."""
    quick = Decisions(("other", 0.99), ("budget 2025", 0.97))
    w, page, client, _ = form([[Action("click", BOX), Action("type", {"text": "budget"}),
                                Action("control", {"id": "c3", "action": "invoke"}), FINISH[0]]],
                              Page(suggestion="{text} 2025"), decisions=quick)
    out = run(w.run("add the budget and save"))
    assert out.state == "done" and page.saved == ["budget"]
    assert len(client.seen) == 1  # one reply of the screen model for the whole job
    assert ("budget 2025", "select", "") in page.acts and page.acts.count(("Save", "invoke", "")) == 1


def test_a_box_that_takes_no_value_is_typed_into_without_another_reply():
    """Each such refusal cost a reply of 4 to 7 s: Voxling clicks into the box and types, as a person would."""
    w, page, client, _ = form([[Action("control", {"id": "c2", "action": "set_value", "value": GUEST})], FINISH])
    out = run(w.run("add the guest"))
    assert out.state == "done" and page.guests == [GUEST] and texts(page) == [GUEST]
    assert ("Add guests", "set_value", GUEST) in page.acts
    assert len(client.seen) == 2


def test_in_the_background_the_box_is_clicked_for_real_when_accessibility_put_no_keyboard_there():
    """"In the background" clicks through the app's accessibility first. Where that leaves the keyboard elsewhere,
    typing at once sent the keys nowhere (or into the app's shortcuts). The real mouse clicks, and only then it types."""
    w, page, client, events = form([[Action("control", {"id": "c2", "action": "set_value", "value": GUEST})], FINISH],
                                   Page(uia_focus=False), mode="background")
    out = run(w.run("add the guest"))
    assert out.state == "done" and page.guests == [GUEST] and texts(page) == [GUEST]
    assert ("Add guests", "focus", "") in page.acts  # tried without the mouse first
    down = [i for i, e in enumerate(page.events) if e.kind == "mouse_down"]
    typed = [i for i, e in enumerate(page.events) if e.kind == "text"]
    assert down and down[0] < typed[0]
    assert [c["title"] for c in events.confirms] == ["Use the mouse and keyboard for this job"]  # asked once


def test_nothing_is_typed_when_the_keyboard_never_gets_into_the_box():
    page = Page(uia_focus=False)
    page.press = lambda name, role: None  # no click puts the keyboard there
    w, page, client, _ = form([[Action("control", {"id": "c2", "action": "set_value", "value": GUEST})],
                               [Action("finish", {"success": False, "summary": "no"})]], page)
    run(w.run("add the guest"))
    assert not texts(page) and not [e for e in page.events if e.kind == "key_down"]
    assert "typed nothing" in client.seen[1][0]


def test_typing_over_what_a_box_holds_selects_it_only_with_the_keyboard_seen_there():
    page = Page(offers=False)
    page.text = "old"
    w, page, client, _ = form([[Action("control", {"id": "c2", "action": "set_value", "value": GUEST})], FINISH], page)
    run(w.run("change the guest"))
    assert page.text == GUEST  # selected and typed over, not added to "old"

    page = Page(offers=False)
    page.text = "old"
    page.press = lambda name, role: None  # the click does not put the keyboard into the box
    w, page, client, _ = form([[Action("control", {"id": "c2", "action": "set_value", "value": GUEST})],
                               [Action("finish", {"success": False, "summary": "no"})]], page)
    run(w.run("change the guest"))
    assert not texts(page) and not [e for e in page.events if e.kind == "key_down"]  # no Ctrl+A anywhere else
    assert "could not see the keyboard go into" in client.seen[1][0]


def test_a_plain_box_that_holds_the_text_is_done_and_said_so():
    w, page, client, _ = form([[Action("control", {"id": "c1", "action": "set_value", "value": "Budget plan"})], FINISH])
    run(w.run("name the event"))
    assert page.title == "Budget plan"
    assert "the box \"Add title\" holds 'Budget plan' now" in client.seen[1][0]


def test_the_same_text_does_not_go_into_the_same_box_again():
    """The model asks for the same once more: it is not typed, and the model hears that it is in already."""
    w, page, client, _ = form([[Action("control", {"id": "c1", "action": "set_value", "value": "Budget plan"})],
                               [Action("control", {"id": "c1", "action": "set_value", "value": "Budget plan"})],
                               FINISH])
    out = run(w.run("name the event"))
    assert out.state == "done" and page.acts.count(("Add title", "set_value", "Budget plan")) == 1
    assert "NOT done" in client.seen[2][0] and "is in already" in client.seen[2][0]


def test_the_loop_of_24_december_ends_after_the_second_typing():
    """Select all, delete, type the address: four rounds and more in the log, on a box that never made a guest of
    it. Now it is typed once, typed once more after it was seen not to work and cleared, and never a third time."""
    again = [Action("hotkey", {"keys": ["ctrl", "a"]}), Action("press_key", {"key": "delete"}),
             Action("type", {"text": GUEST})]
    w, page, client, _ = form([[Action("click", BOX), Action("type", {"text": GUEST, "press_enter": True})],
                               *[list(again) for _ in range(6)]], Page(offers=False))
    out = run(w.run("add the guest"))
    assert texts(page) == [GUEST, GUEST]
    assert out.state == "failed" and out.ended == "gave_up" and out.turns == 4
    assert '"Add guests"' in out.summary and "again and again" in out.summary and GUEST not in out.summary
    assert TWICE in client.seen[3][0]


def test_text_that_is_still_in_the_box_is_not_typed_on_top():
    w, page, client, _ = form([[Action("click", BOX), Action("type", {"text": "budget"})],
                               [Action("type", {"text": "budget"})],
                               [Action("finish", {"success": False, "summary": "stuck"})]], Page(suggestion="{text} 2025"))
    run(w.run("look for the budget"))
    assert texts(page) == ["budget"] and STILL_THERE in client.seen[2][0]


def test_enter_in_a_chat_is_asked_about_after_the_text_and_a_no_ends_the_job():
    chat = WindowInfo(hwnd=7, pid=1, app="whatsapp.exe", title="WhatsApp", rect=(100, 50, 400, 300))
    page = Page(offers=False, window=chat)
    w, page, client, events = form([[Action("click", BOX), Action("type", {"text": "On my way", "press_enter": True})]],
                                   page, answer=False, window=chat)
    out = run(w.run("tell Sam I am on my way"))
    assert out.state == "declined" and texts(page) == ["On my way"] and not page.entered_at
    assert len(events.confirms) == 1 and events.confirms[0]["title"].startswith("Send the message")


def test_enter_after_text_where_no_box_is_known_is_still_pressed():
    page = Page(offers=False)
    w, page, client, _ = form([[Action("type", {"text": "hello", "press_enter": True})], FINISH], page)
    run(w.run("type hello"))
    assert len(page.entered_at) == 1 and "Enter was pressed after it" in client.seen[1][0]


# --------------------------------------------------------------------------- no going round in circles


def test_the_same_step_on_the_same_screen_is_not_done_a_third_time():
    dead = [Action("click", {"x": 300, "y": 150})]
    w, page, client, _ = form([list(dead) for _ in range(8)])
    out = run(w.run("click the dead place"))
    assert len([e for e in page.events if e.kind == "mouse_down"]) == 2
    assert out.state == "failed" and out.ended == "gave_up" and out.turns == 4 and "same steps" in out.summary
    assert AGAIN in client.seen[3][0]


def test_a_key_that_moves_something_each_time_may_be_pressed_again_and_again():
    w, page, client, _ = form([[Action("press_key", {"key": "down"})] for _ in range(5)] + [FINISH])
    out = run(w.run("go five lines down"))
    assert page.row == 5 and out.state == "done"


def test_a_round_of_steps_done_twice_is_not_begun_a_third_time():
    """Open, type, save, and the same again: the third round does not begin."""
    round_ = [Action("click", {"x": 300, "y": 150}), Action("press_key", {"key": "escape"})]
    w, page, client, _ = form([list(round_) for _ in range(6)])
    out = run(w.run("open it"))
    assert len([e for e in page.events if e.kind == "mouse_down"]) == 2 and out.state == "failed"


def test_repeats_tell_a_third_round():
    r = Repeats()
    for sig in ("a", "b", "c", "a", "b", "c"):
        assert not r.third(sig)
        r.did(sig)
    assert r.third("a") and not r.third("b")
    r.did("x")
    assert not r.third("a")
    one = Repeats()
    one.did("k")
    assert not one.third("k")
    one.did("k")
    assert one.third("k") and not one.third("other")
    moving = Repeats()  # one step by itself is "the same again" only when it changed nothing either time
    for _ in range(5):
        assert not moving.third("backspace")
        moving.did("backspace", True)
    moving.did("backspace", False)
    assert not moving.third("backspace")
    moving.did("backspace", False)
    assert moving.third("backspace")


def test_what_was_typed_where():
    t = Typing()
    assert t.why_not("box", "Leeds", "") == ""
    t.note("box", "Leeds", "open", "its list is open")
    assert t.why_not("box", "leeds", "Leeds") == STILL_THERE  # still there, not taken
    assert t.why_not("box", "Leeds", "") == ""  # seen to fail and cleared: once more
    assert t.why_not("other box", "Leeds", "Leeds") == ""
    t.note("box", "Leeds", "empty")
    assert t.why_not("box", "Leeds", "") == TWICE and t.times("box", "Leeds") == 2
    t.note("to", "Lyon", "holds", "the box holds it")
    assert t.why_not("to", "Lyon", "Lyon") == IN_ALREADY.format(how="the box holds it")
    assert t.why_not("to", "Lyon", "") == ""  # the page dropped it again: it may be typed once more
    t.note("guests", GUEST, "chip", "the page took it")
    assert "is in already" in t.why_not("guests", GUEST, "")  # the box is empty because the page took it
    assert t.why_not("guests", "", "") == ""


@pytest.mark.parametrize("text, names, want", [
    (GUEST, [GUEST], 0),
    (GUEST, ["Pat Lee pat@example.com", "Sam Lee sam@example.com"], 1),
    (GUEST, ["Sam Lee <sam@example.com>"], 0),
    (GUEST, ["Sam Lee sam@example.com", "Sam L. sam@example.com"], None),  # two of them: the model chooses
    (GUEST, ["sam@example.com.au"], None),
    ("budget", ["budget 2025.xlsx"], None),
    ("3:00 PM", ["2:30 PM", "3:00 PM", "3:30 PM"], 1),
    ("Leeds", ["Leeds", "Leeds Bradford Airport"], 0),
    ("Lee", ["Leeds", "Leeds Bradford Airport"], None),
    ("", ["anything"], None),
])
def test_the_suggestion_that_is_the_text(text, names, want):
    assert offered(text, names) == want


def test_what_came_up_is_only_what_is_new_and_can_be_picked():
    def el(n, role, name, enabled=True):
        return Element(n=n, role=role, name=name, rect=(0, 20 * n, 100, 18), enabled=enabled)

    before = [el(1, "field", "To"), el(2, "row", "Old line")]
    after = before + [el(3, "row", "Leeds"), el(4, "button", "Clear"), el(5, "row", ""), el(6, "row", "Off", False)]
    assert [e.name for e in came_up(before, after, sw._press_key, sw._OFFERED)] == ["Leeds"]


# --------------------------------------------------------------------------- the log, and a click into a text box


def test_a_job_stopped_from_outside_logs_the_turns_it_had(caplog):
    """`stopped after 0 turns, 14 actions` (24 Dec): the count was lost with the job's cancelling."""
    async def main():
        w, page, client, _ = form([[Action("click", BOX)], [Action("click", {"x": 30, "y": 30})]])
        slow = client.next

        async def waits(text, pictures):
            if len(client.seen) >= 2:
                await asyncio.sleep(30)
            return await slow(text, pictures)

        client.next = waits
        task = asyncio.ensure_future(w.run("add the guest"))
        while len(client.seen) < 2 or w.turns < 3:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with caplog.at_level(logging.INFO, logger="voxling.worker"):
        run(main())
    lines = [r.getMessage() for r in caplog.records]
    assert any(line.startswith("screen job: stopped after 3 turns, 2 actions") for line in lines)
    summary = next(line for line in lines if "steps by the model" in line)
    assert "2 steps by the model in 3 replies" in summary and "model " in summary and "settle " in summary
    assert GUEST not in "\n".join(lines) and "Add guests" not in "\n".join(lines)


def test_what_is_typed_is_never_in_the_log(caplog):
    with caplog.at_level(logging.DEBUG):
        w, page, client, _ = form([[Action("click", BOX), Action("type", {"text": GUEST, "press_enter": True})], FINISH])
        run(w.run("add the guest"))
    said = "\n".join(r.getMessage() for r in caplog.records)
    assert "text into a box: chip" in said
    assert GUEST not in said and "Add guests" not in said and "Remove" not in said


@pytest.mark.parametrize("role, acts, want", [
    ("field", {"invoke", "focus", "set_value"}, "focus"),  # a Qt text box's "invoke" does nothing
    ("field", {"invoke", "set_value"}, None),  # no way to put the keyboard there: the real click does it
    ("document", {"invoke", "focus"}, "focus"),
    ("button", {"invoke", "focus"}, "invoke"),
])
def test_a_click_into_a_text_box_puts_the_keyboard_there(role, acts, want):
    e = Element(n=1, role=role, name="Add guests", rect=(0, 0, 100, 20), actions=frozenset(acts))
    assert choose_click_action(e) == want


# --------------------------------------------------------------------------- what a review of this found (S2 to S7)

LONG = "Quarterly planning " + "with the whole team, room four, bring the numbers; " * 6  # more than 200 characters


class LongPage(Page):
    """A page as UI Automation reads it: a look keeps the first 199 characters of what a box holds, and "…"."""

    def __init__(self, *, reads_all: bool, **kw):
        super().__init__(**kw)
        if reads_all:
            self.full_text = lambda element, limit=20000: self.title if element.name == "Add title" else self.text

    def controls(self):
        from dataclasses import replace

        def cut(v):
            return v if v is None or len(v) <= 200 else v[:199] + "\u2026"

        return [replace(e, value=cut(e.value)) for e in super().controls()]


@pytest.mark.parametrize("reads_all", [True, False], ids=["all of it read", "only its beginning read"])
def test_a_text_longer_than_a_look_keeps_is_not_called_missing_and_typed_again(reads_all):
    """S2: the box was read back cut at 200 characters, a longer text was "not in it", and the model typed it again."""
    step = [Action("control", {"id": "c1", "action": "set_value", "value": LONG})]
    w, page, client, _ = form([list(step), list(step), FINISH], LongPage(reads_all=reads_all, offers=False))
    out = run(w.run("write the title"))
    assert out.state == "done" and page.title == LONG
    assert page.acts.count(("Add title", "set_value", LONG)) == 1  # not a second time
    assert "the text is not in it" not in client.seen[1][0] and 'the box "Add title" holds' in client.seen[1][0]
    assert "NOT done" in client.seen[2][0] and "is in already" in client.seen[2][0]


def test_what_a_cut_look_cannot_tell_is_said_so():
    has = sw._has
    assert has("abc", "b") is True and has("abc", "x") is False and has(None, "x") is None and has("abc", "") is False
    cut = "x" * 199 + "\u2026"
    assert has(cut, "x" * 300) is True  # the box begins with the text
    assert has(cut, "xxx") is True  # the text is in the part that was read
    assert has(cut, "at the end") is None  # it may be further on: not "not in it"
    assert has("y" * 199 + "\u2026", "x" * 300) is None
    t = Typing()
    t.note("box", "Leeds", "holds")
    assert "is in already" in t.why_not("box", "Leeds", None)  # last seen in it, and not readable now
    t.note("list", "Lyon", "open")
    assert t.why_not("list", "Lyon", None) == ""


class ChatPage(Page):
    """Three chats in one window whose title stays the same (as WhatsApp's): Enter in the box sends to the open one,
    and what was sent shows in that chat."""

    def __init__(self):
        super().__init__(delay=0.0)
        self.chat = "Sam"
        self.sent: dict[str, list[str]] = {"Sam": [], "Alex": [], "Kim": []}

    def stamp(self):
        return self.chat, self.text, self.focus, tuple(tuple(v) for v in self.sent.values())

    def take(self):
        self.sent[self.chat].append(self.text)
        self.text = ""

    def controls(self):
        def el(n, role, name, rect, value=None, acts=(), focused=False):
            return Element(n=n, role=role, name=name, value=value, rect=rect, focused=focused,
                           screen_rect=(rect[0] + 100, rect[1] + 50, rect[2], rect[3]), actions=frozenset(acts))

        out = [el(1 + i, "row", name, (20, 20 + 30 * i, 80, 24), None, ("select",)) for i, name in enumerate(self.sent)]
        out.append(el(5, "field", "Type a message", (120, 240, 200, 24), self.text, ("set_value", "focus"),
                      self.focus == "guests"))
        return out + [el(20 + i, "text", m, (120, 20 + 26 * i, 200, 22)) for i, m in enumerate(self.sent[self.chat])]

    def press(self, name, role):
        if role == "row":
            self.chat, self.focus = name, ""
        else:
            self.focus = "guests" if role == "field" else ""


def test_the_same_message_goes_to_the_next_person_and_never_twice_to_one():
    """S3: once the page had made something of a text, that text was refused in that box for the rest of the job.
    "Running late" to Sam, then to Alex and to Kim, is the same box and the same text, and not the same again."""
    late = "Running late"

    def to(i):
        return [Action("click", {"x": 60, "y": 32 + 30 * i}), Action("click", {"x": 220, "y": 252}),
                Action("type", {"text": late, "press_enter": True})]

    again = [Action("click", {"x": 220, "y": 252}), Action("type", {"text": late, "press_enter": True})]
    w, page, client, _ = form([to(0), to(1), to(2), again, FINISH], ChatPage())
    out = run(w.run("tell Sam, Alex and Kim that I am running late"))
    assert page.sent == {"Sam": [late], "Alex": [late], "Kim": [late]} and out.state == "done"
    assert "NOT done" in client.seen[4][0] and "is in already" in client.seen[4][0]  # not twice to Kim


def test_a_step_that_gets_somewhere_makes_the_next_refusal_a_first_one_again():
    """S3: two refusals anywhere in a job ended it, however much was done in between."""
    twice = [Action("click", BOX), Action("type", {"text": GUEST})]
    w, page, client, _ = form([list(twice), list(twice),
                               [Action("control", {"id": "c1", "action": "set_value", "value": "Lunch"})],
                               list(twice), FINISH])
    out = run(w.run("add the guest and name the event"))
    assert out.state == "done" and page.guests == [GUEST] and page.title == "Lunch"
    assert "NOT done" in client.seen[2][0] and "NOT done" in client.seen[4][0]


def test_waiting_three_times_for_a_page_that_loads_is_no_circle():
    """S4: a third wait on a screen that had not changed yet was refused."""
    w, page, client, _ = form([[Action("wait", {"seconds": 0.01})] for _ in range(3)] + [FINISH])
    out = run(w.run("wait for the page"))
    assert out.state == "done" and not any("NOT done" in text for text, _pictures in client.seen)


@pytest.mark.parametrize("key", ["backspace", "tab", "right"])
def test_a_key_whose_small_effect_a_coarse_look_misses_may_be_pressed_a_third_time(key):
    """S4: the window is told apart coarsely for "the same again", and a third Backspace, arrow or Tab was refused
    though each had done its small thing. The picture at full size shows it."""
    w, page, client, _ = form([[Action("press_key", {"key": key})] for _ in range(7)] + [FINISH])
    out = run(w.run("seven times"))
    assert page.tiny == 7 and out.state == "done"


def test_a_key_that_shows_nothing_in_the_window_may_be_pressed_a_third_time():
    w, page, client, _ = form([[Action("press_key", {"key": "volumeup"})] for _ in range(4)] + [FINISH])
    out = run(w.run("volume up four notches"))
    assert len([e for e in page.events if e.kind == "key_down" and e.key == "volumeup"]) == 4
    assert not any("NOT done" in text for text, _pictures in client.seen)


class LatePage(Page):
    """A box that reports a failure for a value set through the app, and has taken it all the same (a browser may
    apply it a moment late): a look made before still shows the box empty."""

    def act(self, element, action, text=""):
        result = super().act(element, action, text)
        if action == "set_value" and not result.ok:
            self.text = text
        return result


def test_typing_into_a_box_always_types_over_what_is_in_it():
    """S5: Ctrl+A came only when the look before had shown a value, so the keys were put after a value that landed
    late: "a@b.coa@b.co", read back as "holds"."""
    w, page, client, _ = form([[Action("control", {"id": "c2", "action": "set_value", "value": GUEST})], FINISH],
                              LatePage(offers=False))
    run(w.run("add the guest"))
    assert page.text == GUEST


def test_a_box_is_one_line_by_its_height_at_the_displays_scaling():
    """S6: 64 px of the picture was the limit whatever the display's scaling: at 200% an ordinary box is higher."""
    box = Element(n=1, role="field", name="Add guests", rect=(0, 0, 300, 96))
    assert not sw._one_line(box) and sw._one_line(box, 2.0) and not sw._one_line(box, 1.25)
    frame = Frame(jpeg=b"", width=800, height=600, region=(0, 0, 800, 600))
    assert sw._zoom_of(Display(id=1, x=0, y=0, width=800, height=600, scale=2.0), frame) == 2.0
    small = Frame(jpeg=b"", width=1600, height=900, region=(0, 0, 3840, 2160))  # a large window, made smaller
    assert round(sw._zoom_of(Display(id=1, x=0, y=0, width=3840, height=2160, scale=2.0), small), 2) == 0.83
    assert sw._zoom_of(None, frame) == 1.0


def test_the_loop_of_24_december_ends_the_same_on_a_display_set_to_200_percent():
    again = [Action("hotkey", {"keys": ["ctrl", "a"]}), Action("press_key", {"key": "delete"}),
             Action("type", {"text": GUEST})]
    page = Page(offers=False)
    page.box_h, page.scale = 96, 2.0
    w, page, client, _ = form([[Action("click", BOX), Action("type", {"text": GUEST, "press_enter": True})],
                               *[list(again) for _ in range(6)]], page)
    out = run(w.run("add the guest"))
    assert texts(page) == [GUEST, GUEST] and out.ended == "gave_up" and TWICE in client.seen[3][0]


class AskPage(Page):
    """Save brings up a question of the page's own, with these buttons."""

    def __init__(self, buttons, **kw):
        super().__init__(**kw)
        self.buttons, self.asking = buttons, False

    def stamp(self):
        return (*super().stamp(), self.asking)

    def controls(self):
        out = super().controls()
        if self.asking:
            out += [Element(n=30 + i, role="button", name=name, rect=(60 + 90 * i, 150, 80, 24),
                            screen_rect=(160 + 90 * i, 200, 80, 24), actions=frozenset({"invoke"}))
                    for i, name in enumerate(self.buttons)]
        return out

    def press(self, name, role):
        if name == "Save":
            self.asking = True
        super().press(name, role)


@pytest.mark.parametrize("buttons, cut", [(("OK",), True), (("Yes", "No"), True), (("Send", "Don't send"), True),
                                          (("Delete", "Keep it"), True), (("Send",), False), (("Share",), False)])
def test_text_and_enter_planned_for_the_page_do_not_go_to_a_question_that_came_up(buttons, cut):
    """S7: for a step with no place of its own (text, a key) only the window and "two new Delete buttons" were looked
    at: a question that came up after an earlier step of the same reply got the text and the Enter."""
    w, page, client, _ = form([[Action("control", {"id": "c3", "action": "invoke"}),
                                Action("type", {"text": "see you", "press_enter": True})],
                               [Action("finish", {"success": False, "summary": "a question came up"})]],
                              AskPage(buttons, offers=False))
    run(w.run("save, then write see you"))
    assert (texts(page) == [] and not page.entered_at) is cut
    assert ("the rest of that reply was not done" in client.seen[1][0]) is cut


class StickyPage(Page):
    """A list whose line can be picked and stays open all the same."""

    def take(self):
        pass


def test_voxling_presses_no_enter_the_model_did_not_ask_for():
    """A note of the review: with the picked line first in a list that stayed open, Voxling pressed Enter by itself.
    In a form with no list that sends the form."""
    w, page, client, _ = form([[Action("click", BOX), Action("type", {"text": GUEST})],
                               [Action("finish", {"success": False, "summary": "it needs a choice"})]], StickyPage())
    run(w.run("add the guest"))
    assert not page.entered_at and "a list of suggestions is open" in client.seen[1][0]


class MentionPage(Page):
    """A chat whose message box offers a person after "@": the offered line has the keyboard focus (as a web chat
    tells it), Enter takes the mention, and the next Enter sends the message."""

    def __init__(self, window):
        super().__init__(window=window)
        self.focus, self.picked, self.sent = "guests", False, []

    def popup(self):
        return "@" in self.text and not self.picked

    def offering(self):
        return bool(self.text)  # Enter always does something here

    def stamp(self):
        return self.text, self.popup(), tuple(self.sent)

    def take(self):
        if self.popup():
            self.picked = True
        else:
            self.sent.append(self.text)
            self.text, self.picked = "", False

    def controls(self):
        def el(n, role, name, rect, value=None, acts=(), focused=False):
            return Element(n=n, role=role, name=name, value=value, rect=rect, focused=focused,
                           screen_rect=(rect[0] + 100, rect[1] + 50, rect[2], rect[3]), actions=frozenset(acts))

        out = [el(1, "field", "Message to #general", (20, 240, 300, 24), self.text, ("set_value", "focus"),
                  not self.popup())]
        return out + ([el(2, "row", "Maria Lopez", (20, 212, 200, 22), None, ("select",), True)] if self.popup() else [])

    def focused_element(self, frame, hwnd):
        return next(e for e in self.controls() if e.focused)

    def press(self, name, role):
        pass


def test_in_a_screen_job_the_enter_that_takes_a_mention_and_the_enter_that_sends_are_two_questions():
    """B2 of the review, through a whole job: "... ready @maria", Enter takes the mention, Enter sends. The first
    Enter is asked about as what it is, and a yes to it is no yes to the message."""
    slack = WindowInfo(hwnd=7, pid=1, app="slack.exe", title="general - Acme - Slack", rect=(100, 50, 400, 300))
    enter = [Action("press_key", {"key": "enter"})]
    w, page, client, events = form([[Action("type", {"text": "the build is ready @maria"})], list(enter), list(enter),
                                    FINISH], MentionPage(slack), window=slack)
    out = run(w.run("tell the channel that the build is ready and mention Maria"))
    assert [c["title"] for c in events.confirms] == ['Press Enter on "Maria Lopez"', 'Send the message to "#general"']
    assert page.sent == ["the build is ready @maria"] and out.state == "done"

    w, page, client, events = form([[Action("type", {"text": "the build is ready @maria"})], list(enter), list(enter)],
                                   MentionPage(slack), window=slack)
    answers = iter([True, False])  # yes to the mention, no to the message

    async def confirm(request):
        events.confirms.append(request)
        return next(answers)

    events.confirm = confirm
    out = run(w.run("tell the channel that the build is ready and mention Maria"))
    assert page.sent == [] and page.picked and out.state == "declined" and len(events.confirms) == 2

