"""Fewer replies and fewer misses in on-screen jobs (27 Dec 2026): an app that answers a press late, a control that moved
while the model thought, one that is scrolled out of view, a drawn surface, a service that is busy for a moment.

A window made of fakes, the real worker, executor and safety gate. No model, no screen, no mouse.
``scripts/screen_step_bench.py`` measures the same on real windows on a hidden desktop."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import httpx
import pytest
from PIL import Image, ImageDraw

from tests.test_browser_tabs_real import ENABLED, HIDDEN_DESKTOP_FLAGS, _browsers
from tests.test_screen_worker import Events, Input, Monitor, Script
from voxling.brain import computer_use as cu
from voxling.brain import keypad as sums
from voxling.brain import screen_worker as sw
from voxling.brain.computer_use import Action, ComputerUseError
from voxling.brain.executor import Executor
from voxling.core.config import Settings
from voxling.core.safety import SafetyGate
from voxling.core.types import ActionResult, Display, Element, ElementTable, Frame, WindowInfo

W, H = 800, 600
WIN = WindowInfo(hwnd=7, pid=1, app="app", title="Plans", rect=(0, 0, W, H))
LATE_S = 2.0  # as in the worker
DONE = Action("finish", {"success": True, "summary": "Done."})


def button(n, name, x=100, y=100, w=120, h=30, **kw):
    kw.setdefault("actions", frozenset({"invoke"}))
    return Element(n, kw.pop("role", "button"), name, rect=(x, y, w, h), screen_rect=(x, y, w, h), **kw)


class App:
    """A window whose controls are ``els``. ``on[name]`` runs when that control is pressed; ``later`` puts a change off."""

    def __init__(self, *els):
        self.els, self.beyond = list(els), []
        self.on, self.pressed, self.scrolled, self.gone = {}, [], [], set()
        self.due: list[tuple[float, object]] = []
        self.ink = 0  # a mark on the picture: something besides the controls changed
        self.cursor, self.seq, self.looks = (0, 0), 0, 0

    def later(self, seconds, change):
        self.due.append((time.monotonic() + seconds, change))

    def tick(self):
        for due in [d for d in self.due if d[0] <= time.monotonic()]:
            self.due.remove(due)
            due[1]()

    # -- the capture
    def displays(self):
        return [Display(id=1, x=0, y=0, width=W, height=H, primary=True)]

    def display_at(self, sx, sy):
        return self.displays()[0]

    def cursor_pos(self):
        return self.cursor

    def grab_image(self, display=None):
        self.tick()
        self.seq += 1
        img = Image.new("RGB", (W, H), "white")
        d = ImageDraw.Draw(img)
        for e in self.els:
            x, y, w, h = e.rect
            d.rectangle((x, y, x + w, y + h), fill="navy")
        if self.ink:
            d.rectangle((500, 400, 500 + 30 * self.ink, 440), fill="red")
        return Frame(jpeg=b"", width=W, height=H, region=(0, 0, W, H), display_id=1, seq=self.seq, image=img)

    # -- the controls
    def snapshot(self, frame, hwnd=None, *, limit=160):
        self.tick()
        self.looks += 1
        return ElementTable(elements=list(self.els), window=WIN, frame_seq=frame.seq)

    def named(self, frame, hwnd, words, limit=8):
        return [(e, True) for e in self.beyond]

    def is_current(self, element):
        self.tick()
        return any(e is element for e in self.els)

    def act(self, element, action, text=""):
        if action == "scroll":
            self.scrolled.append(element.name)
            self.on["scroll"]()
            return ActionResult(True, via="uia-scroll")
        self.pressed.append(element.name)
        self.on.get(element.name, lambda: None)()
        return ActionResult(True, via="uia-" + action)


class Shell:
    def foreground(self):
        return WIN

    def is_foreground(self, hwnd):
        return True

    def window_at(self, sx, sy):
        return WIN

    def activate(self, hwnd):
        return True


def make(app, turns, *, mode="drive", check="yes", answer=True):
    s = Settings()
    s.mode, s.drive_allowed, s.drive_fallback = mode, True, "session"
    inp, events, client = Input(app), Events(answer), Script(turns)
    ex = Executor(settings=s, capture=app, elements=app, shell=Shell(), input_backend=inp, monitor=Monitor(),
                  gate=SafetyGate(confirmations=True), events=events)

    async def checker(job, before, now, state):
        return check, "looks right"

    w = sw.ScreenWorker(executor=ex, capture=app, elements=app, shell=Shell(), settings=s, events=events, client=client,
                        checker=checker)
    return w, inp, events, client


def run(w, job="do it"):
    return asyncio.run(w.run(job))


def press(n):
    return Action("control", {"id": f"c{n}", "action": "invoke"})


def downs(inp):
    return [(e.x, e.y) for e in inp.events if e.kind == "mouse_down"]


# --------------------------------------------------------------------------- an app that answers late


def test_a_dialog_that_opens_a_second_later_is_waited_for_and_the_button_is_pressed_once():
    app = App(button(1, "New entry"))
    app.on["New entry"] = lambda: app.later(1.0, lambda: app.els.append(button(2, "Entry name", 300, 200)))
    w, _, _, client = make(app, [[press(1)], [DONE]])
    assert run(w).state == "done" and app.pressed == ["New entry"]
    assert "nothing on the screen changed" not in client.seen[1][0] and "Entry name" in client.seen[1][0]


def test_a_press_that_does_nothing_is_still_told_so_and_waited_for_only_the_first_time():
    app = App(button(1, "Dead"), button(2, "Other", 300, 300))
    w, _, _, client = make(app, [[press(1)], [press(1)], [DONE]])
    began = time.monotonic()
    run(w)
    took = time.monotonic() - began
    assert client.seen[1][0].count("nothing on the screen changed") == 1
    assert LATE_S <= took < 2 * LATE_S  # once, not once for each press


def test_an_app_that_answers_at_once_is_not_waited_for():
    app = App(button(1, "Save"))
    app.on["Save"] = lambda: setattr(app, "ink", 1)
    w, _, _, _ = make(app, [[press(1)], [DONE]])
    began = time.monotonic()
    assert run(w).state == "done" and time.monotonic() - began < LATE_S


def late_saver(seconds):
    """Something shows at once, and that it is done only later: a folder that opens, a page that saves."""
    app = App(button(1, "Save"))
    app.on["Save"] = lambda: (setattr(app, "ink", 1), app.later(seconds, lambda: app.els.append(button(2, "Saved", 300, 300))))
    return app


def saved(took=0.0):
    asked = []

    async def check(_job, _before, now, _state):
        asked.append(any(e.name == "Saved" for e in now.table.elements))
        await asyncio.sleep(took)
        return ("yes", "") if asked[-1] else ("no", "it does not show")

    return check, asked


class Slow(Script):
    """A model that needs a moment, as the real one does."""

    async def next(self, text, pictures):
        if self.seen:
            await asyncio.sleep(0.9)
        return await super().next(text, pictures)


def test_the_end_check_judges_the_window_as_it_is_when_the_model_says_done():
    app = late_saver(0.8)  # while the model thinks
    w, *_ = make(app, [])
    w.client = Slow([[press(1)], [DONE]])
    w.checker, asked = saved()
    assert run(w).state == "done" and asked == [True] and app.pressed == ["Save"]


def test_after_a_no_the_next_reply_gets_a_new_look():
    app = late_saver(0.8)  # while the check runs
    w, _, _, client = make(app, [[press(1)], [DONE], [DONE]])
    w.checker, asked = saved(took=0.9)
    assert run(w).state == "done" and asked == [False, True]
    assert '"Saved"' not in client.seen[1][0] and '"Saved"' in client.seen[2][0]


# --------------------------------------------------------------------------- a control that moved


def moves(app, old, new, after=()):
    """The page is drawn anew while the model thinks: ``old`` is gone, ``new`` is there."""
    def change():
        app.els = [e for e in app.els if e is not old] + [new, *after]
    return change


class Thinks(Script):
    def __init__(self, turns, meanwhile):
        super().__init__(turns)
        self.meanwhile = meanwhile

    async def next(self, text, pictures):
        if self.meanwhile:
            self.meanwhile, now = None, self.meanwhile
            now()
        return await super().next(text, pictures)


def moved(old, new, *, first=(), after=(), action=None, answer=True, job="do it"):
    app = App(old, *first)
    app.on[old.name] = lambda: setattr(app, "ink", 1)
    w, inp, events, _ = make(app, [], answer=answer)
    w.client = Thinks([[action or press(old.n)], [DONE]], moves(app, old, new, after))
    return app, w, inp, events, run(w, job)


def test_a_control_that_moved_while_the_model_thought_is_found_again_without_another_reply():
    app, w, _, _, out = moved(button(1, "Export"), button(1, "Export", 100, 190))
    assert out.state == "done" and app.pressed == ["Export"]
    assert "found it again" in out.steps[0] and w.counts["replies"] == 2  # the press and the finish


def test_a_click_on_a_place_goes_where_the_control_is_now():
    app, _, inp, _, out = moved(button(1, "Export", 100, 100), button(1, "Export", 100, 190),
                                action=Action("click", {"x": 160, "y": 115}))
    assert out.state == "done" and app.pressed == ["Export"] and not downs(inp)


def test_a_click_on_a_place_keeps_to_the_same_part_of_a_control_that_moved():
    a = sw._aimed(Action("click", {"x": 120, "y": 110}), button(1, "Time line", 100, 100, 200, 20),
                  button(1, "Time line", 300, 400, 400, 20))
    assert (a.args["x"], a.args["y"]) == (340, 410)


def test_a_click_meant_for_one_of_many_alike_never_lands_on_what_took_its_place():
    rows = [button(n, "Remove", 100, 100 + 40 * n) for n in (1, 2, 3)]
    app = App(*rows)
    w, inp, _, client = make(app, [])

    def one_row_less():
        app.els = [button(n, "Remove", 100, 100 + 40 * n) for n in (1, 2)]  # the third is at the second's place now

    w.client = client = Thinks([[Action("click", {"x": 160, "y": 195})], [DONE]], one_row_less)
    run(w)
    assert app.pressed == [] and not downs(inp) and "has moved" in client.seen[1][0]


@pytest.mark.parametrize("case", ["two of that name", "a question came up", "its state is another", "it is off now", "gone"])
def test_a_control_there_is_doubt_about_is_not_pressed(case):
    old = button(1, "Remove me", role="checkbox", value="unchecked", actions=frozenset({"toggle"}))
    there = {"value": "checked"} if case == "its state is another" else {"value": "unchecked"}
    new = button(1, "Remove me" if case != "gone" else "Something else", 100, 190, role="checkbox",
                 actions=frozenset({"toggle"}), enabled=case != "it is off now", **there)
    after = {"two of that name": [button(3, "Remove me", 100, 260, role="checkbox", value="unchecked")],
             "a question came up": [button(4, "OK", 400, 300), button(5, "Cancel", 540, 300)]}.get(case, [])
    app, _, inp, _, out = moved(old, new, after=after, action=Action("control", {"id": "c1", "action": "toggle"}))
    assert app.pressed == [] and not downs(inp) and "did not work" in out.steps[0]


def test_a_deletion_that_moved_is_asked_about_once_and_a_no_stands():
    app, _, _, events, out = moved(button(1, "Delete"), button(1, "Delete", 100, 190), job="delete the plan")
    assert out.state == "done" and app.pressed == ["Delete"] and len(events.confirms) == 1
    app, _, _, events, out = moved(button(1, "Delete"), button(1, "Delete", 100, 190), answer=False)
    assert out.state == "declined" and app.pressed == [] and len(events.confirms) == 1


# --------------------------------------------------------------------------- a control out of view


def far(name="Quiet hours", twice=False, **kw):
    app = App(button(1, "Other thing"))
    app.beyond = [button(9, name, 100, 2400, **kw)]
    app.on["scroll"] = lambda: setattr(app, "els", [button(3, name, 100, 300, **kw)] + (
        [button(4, name, 100, 400, **kw)] if twice else []))
    app.on[name] = lambda: setattr(app, "ink", 1)
    return app


FAR = Action("control", {"id": "c901", "action": "invoke"})


def test_a_control_out_of_view_is_listed_and_scrolled_to_in_the_same_step():
    app = far()
    w, _, _, client = make(app, [[FAR], [DONE]])
    assert run(w, "turn on quiet hours").state == "done"
    assert 'c901 button "Quiet hours" out of view [invoke]' in client.seen[0][0]
    assert app.scrolled == ["Quiet hours"] and app.pressed == ["Quiet hours"] and len(client.seen) == 2


def long_page(*names, asks=None):
    app = App(button(1, "Other thing"))

    def named(frame, hwnd, words, limit=8):
        if asks is not None:
            asks.append((tuple(words), limit))
        return [] if words else [(button(20 + i, n, 100, 2000 + 40 * i), True) for i, n in enumerate(names)][:limit]

    app.named = named
    app.on["scroll"] = lambda: setattr(app, "els", [button(3, app.scrolled[-1], 100, 300)])
    app.on["Advanced"] = lambda: setattr(app, "ink", 1)
    return app


SCROLL = Action("scroll", {"direction": "down", "magnitude_in_pixels": 500})


def test_once_the_model_scrolls_it_hears_what_else_the_page_has(monkeypatch):
    """The job says "refresh rate", the page "Advanced": six replies went into scrolling in Settings (27 Dec 2026)."""
    asks = []
    app = long_page("Advanced", "Remove", "Remove", asks=asks)
    w, _, _, client = make(app, [[SCROLL], [FAR], [DONE]])
    scrolled = w.do

    async def do(a, shot, ids):
        return (ActionResult(True, via="uia-scroll"), "") if a.name == "scroll" else await scrolled(a, shot, ids)

    w.do = do
    assert run(w, "open the refresh rate page").state == "done" and app.pressed == ["Advanced"]
    assert "Advanced" not in client.seen[0][0]  # nothing more than before until it scrolls
    assert 'c901 button "Advanced" out of view [invoke]' in client.seen[1][0]
    assert "Remove" not in client.seen[1][0]  # two of one name could not be told apart
    assert [a for a in asks if not a[0]] == [((), sw.BEYOND_LISTED)]


def test_a_window_that_does_not_say_what_is_out_of_view_is_asked_once():
    asks = []
    w, *_ = make(long_page(asks=asks), [[SCROLL], [SCROLL], [SCROLL], [DONE]])

    async def do(a, shot, ids):
        return ActionResult(True, via="uia-scroll"), ""

    w.do = do
    run(w, "open the refresh rate page")
    assert len([a for a in asks if not a[0]]) == 1


def test_what_comes_after_the_part_in_view_is_listed_first():
    from types import SimpleNamespace as S

    from voxling.win import uia

    def el(name, off, kind=uia.CT_BUTTON):
        return S(CachedName=name, CachedIsOffscreen=off, CachedControlType=kind)

    page = [el("a", 1), el("b", 0), el("c", 0), el("words", 1, uia.CT_TEXT), el("d", 1), el("e", 1)]
    assert [e.CachedName for e in uia._beyond(page)] == ["d", "e", "a"]


def test_after_the_scroll_two_of_that_name_are_left_to_the_model():
    app = far(twice=True)
    w, _, _, client = make(app, [[FAR], [DONE]])
    run(w, "turn on quiet hours")
    assert app.pressed == [] and "cannot tell it from the rest" in client.seen[1][0]


def test_a_deletion_out_of_view_is_asked_about_as_any_other():
    app = far("Delete account")
    w, _, events, _ = make(app, [[FAR], [DONE]], answer=False)
    assert run(w, "delete account").state == "declined"
    assert app.pressed == [] and len(events.confirms) == 1


def test_a_password_field_out_of_view_is_never_listed():
    app = far("Quiet hours", secure=True)
    w, _, _, client = make(app, [[DONE]])
    run(w, "turn on quiet hours")
    assert "Quiet hours" not in client.seen[0][0]


def test_the_search_by_name_keeps_to_what_the_user_shares():
    from voxling.win.scoped import ScopedElements

    app = far()

    class Limits:
        shared = None

        def limited(self):
            return True

        def sees(self, _window):
            return False

        def keep_rects(self, _area):
            return []

    class Windows:
        def window_info(self, hwnd):
            return WIN

    scoped = ScopedElements(app, Limits(), Windows())
    assert scoped.named(None, 7, ["quiet"]) == []


# --------------------------------------------------------------------------- a window with many controls


def keypad(many=0):
    """As the real Calculator is: 24 keys of one size, "=" the last of them, and some 30 other controls."""
    keys = ["Percent", "Clear entry", "Clear", "Backspace", "Reciprocal", "Square", "Root", "Divide by", "Seven", "Eight", "Nine",
            "Multiply by", "Four", "Five", "Six", "Minus", "One", "Two", "Three", "Plus", "Negative", "Zero", "Point", "Equals"]
    others = [button(100 + i, f"Other {i}", 5 + 25 * (i % 30), 5 + 20 * (i // 30), 20 + i, 15) for i in range(30 + many)]
    return App(*others, *(button(i + 1, k, 10 + 100 * (i % 4), 200 + 50 * (i // 4), 90, 45) for i, k in enumerate(keys)))


def test_the_last_key_of_a_calculator_is_in_the_list():
    app = keypad()
    for name in ("Five", "Plus", "Seven", "Equals"):
        app.on[name] = lambda: setattr(app, "ink", app.ink + 1)
    w, _, _, client = make(app, [[press(14), press(20), press(9), press(24)], [DONE]])
    assert run(w, "work out 5 + 7").state == "done"
    assert app.pressed == ["Five", "Plus", "Seven", "Equals"]
    assert 'c24 button "Equals"' in client.seen[0][0] and "more controls than are listed" not in client.seen[0][0]


def test_a_window_with_very_many_controls_says_so_and_the_list_stays_short():
    w, _, _, client = make(keypad(many=60), [[DONE]])
    run(w, "work out 5 + 7")
    said = client.seen[0][0]
    assert said.count("[invoke]") == sw.CONTROLS_LISTED + sw.MORE_LISTED and "more controls than are listed" in said


def test_the_quick_model_gets_the_list_it_was_measured_with():
    w, *_ = make(keypad(), [])
    shot = asyncio.run(w.shoot())
    assert len(w.options(shot, w.controls(shot)[1])) == sw.CONTROLS_LISTED


# --------------------------------------------------------------------------- a drawn surface


def surface(name="Canvas"):
    app = App(button(1, name, 20, 40, 700, 500), button(2, "Close", 740, 5, 40, 20))
    return app


class Hits(Input):
    def post(self, events):
        super().post(events)
        if any(e.kind == "mouse_down" for e in events):
            self.screen.ink += 1


def test_a_click_on_a_drawing_reaches_the_very_place_and_the_next_one_goes_there_at_once():
    app = surface()
    click = lambda x, y: Action("click", {"x": x, "y": y})  # noqa: E731
    w, _, _, _ = make(app, [[click(300, 200)], [click(500, 90)], [DONE]])
    w.executor.input = inp = Hits(app)
    out = run(w)
    assert out.state == "done" and downs(inp) == [(300, 200), (500, 90)]
    assert app.pressed == ["Canvas"]  # tried through accessibility once, not again


def test_a_big_button_with_a_risky_name_is_not_clicked_a_second_time_by_itself():
    app = surface("Send all")
    w, inp, _, _ = make(app, [[Action("click", {"x": 300, "y": 200})], [DONE]])
    run(w)
    assert app.pressed == ["Send all"] and not downs(inp)


def test_a_small_control_gets_the_real_mouse_only_when_the_model_asks_again():
    app = App(button(1, "Odd one"))
    click = Action("click", {"x": 160, "y": 115})
    w, _, _, _ = make(app, [[click], [Action("click", dict(click.args))], [DONE]])
    w.executor.input = inp = Hits(app)
    run(w)
    assert app.pressed == ["Odd one"] and len(downs(inp)) == 1


def test_in_the_background_the_mouse_is_still_asked_for():
    app = surface()
    w, inp, events, _ = make(app, [[Action("click", {"x": 300, "y": 200})], [DONE]], mode="background", answer=False)
    w.settings.drive_fallback = "ask"
    out = run(w)
    assert out.state == "declined" and not downs(inp) and len(events.confirms) == 1


# --------------------------------------------------------------------------- a service that is busy for a moment


class Busy(Script):
    def __init__(self, turns, error, key=""):
        super().__init__(turns)
        self.error, self.key, self.asked = error, key, 0

    async def next(self, text, pictures):
        self.asked += 1
        if self.asked == 1:
            raise self.error
        return await super().next(text, pictures)


@pytest.mark.parametrize("passing, key, asked", [
    (True, "", 2),
    (False, "", 1),  # a wrong request stays wrong
    (True, "vx", 1),  # with a Voxling key both would count
])
def test_a_reply_that_broke_off_is_asked_for_once_more(monkeypatch, passing, key, asked):
    error = ComputerUseError("no")
    error.passing = passing
    monkeypatch.setattr(sw, "AGAIN_S", 0.01, raising=False)
    monkeypatch.setattr(sw.service, "is_voxling_key", lambda k: k == "vx")
    w, *_ = make(App(button(1, "Save")), [])
    w.client = Busy([[DONE]], error, key)
    out = run(w)
    assert w.client.asked == asked and (out.state == "done") == (asked == 2)


@pytest.mark.parametrize("answer, passing", [(503, True), (500, True), (400, False), (429, False), (None, True)])
def test_what_google_answers_says_whether_to_ask_again(answer, passing):
    def reply(request):
        if answer is None:
            raise httpx.ConnectError("no connection")
        return httpx.Response(answer, json={"error": {"message": "no"}})

    client = cu.GeminiComputerUse("k", client=httpx.AsyncClient(transport=httpx.MockTransport(reply)))
    with pytest.raises(ComputerUseError) as got:
        asyncio.run(client.next("job", []))
    assert got.value.passing is passing


def test_the_connection_outlives_a_few_quick_steps():
    pool = cu.GeminiComputerUse("k")._http()._transport._pool  # type: ignore[attr-defined]
    assert pool._keepalive_expiry >= 60


def test_a_look_that_only_a_quick_step_uses_packs_no_picture(monkeypatch):
    packed = []
    monkeypatch.setattr(sw, "_png", lambda img: packed.append(1) or b"png")
    w, *_ = make(App(button(1, "Save")), [])
    shot = asyncio.run(w.shoot())
    assert packed == [] and shot.image is not None
    assert shot.picture().png == b"png" and shot.picture().image is shot.image and packed == [1]


@pytest.mark.parametrize("said, key", [("Control_L", "ctrl"), ("Shift_R", "shift"), ("Alt_L", "alt"), ("Super_L", "win"),
                                       ("Ctrl", "ctrl"), ("page_down", "pagedown"), ("l", "l")])
def test_the_names_a_model_has_for_the_keys(said, key):
    assert sw._key_name(said) == sw._key_name(key)  # "Control_L" cost a step in a live run (27 Dec 2026)


# --------------------------------------------------------------------------- a sum on a calculator's keys

KEYS = ["Zero", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Plus", "Minus", "Multiply by",
        "Divide by", "Decimal separator", "Equals"]


def calculator(at_first="0", wrong=0):
    """It works, as the real one does: a display that says "Display is 58"."""
    app = App(*(button(i + 1, k, 10 + 100 * (i % 4), 200 + 50 * (i // 4), 90, 45) for i, k in enumerate(KEYS)))
    typed = []

    def show(text):
        app.ink += 1
        app.els = [e for e in app.els if e.role != "text"] + [
            button(40, f"Display is {text}", 10, 100, 300, 40, role="text", actions=frozenset())]

    def pressed(key):
        typed.append(".+-*/"[["Decimal separator", "Plus", "Minus", "Multiply by", "Divide by"].index(key)]
                     if key not in KEYS[:10] and key != "Equals" else "" if key == "Equals" else str(KEYS.index(key)))
        show(eval("".join(typed)) + wrong if key == "Equals" else "".join(typed))  # noqa: S307 - the test's own digits

    show(at_first)
    app.on = {k: lambda k=k: pressed(k) for k in KEYS}
    return app


class Asked:
    """A decision model that must not be needed."""

    failed = asked = 0

    def backend(self):
        return self

    async def pick(self, *_a, **_k):
        self.asked += 1
        return sw.Pick(why="other")


def test_a_sum_is_pressed_at_once_without_a_model_and_the_answer_is_told():
    app = calculator()
    w, _, _, client = make(app, [])
    w.presser = Asked()
    out = run(w, "Open the Calculator and work out 58 times 12")
    assert app.pressed == ["Five", "Eight", "Multiply by", "One", "Two", "Equals"]
    assert out.state == "done" and out.checked == "yes" and '"Display is 696"' in out.summary
    assert client.seen == [] and w.presser.asked == 0


def test_a_long_sum_is_not_cut_off():
    app = calculator()
    w, *_ = make(app, [])
    assert run(w, "work out 12345 plus 67890").state == "done" and len(app.pressed) == 12


def test_a_wrong_result_is_not_called_done():
    app = calculator(wrong=1)
    w, _, _, client = make(app, [[Action("finish", {"success": False, "summary": "It shows another number."})]])
    assert run(w, "work out 5 + 7").state == "failed"
    assert len(client.seen) == 1 and "does not show the result it expected" in client.seen[0][0]


def test_the_end_check_still_has_the_last_word_on_a_sum():
    app = calculator()
    w, _, _, client = make(app, [[Action("finish", {"success": False, "summary": "No."})]], check="no")
    assert run(w, "work out 5 + 7").state == "failed" and len(client.seen) == 1


@pytest.mark.parametrize("change", ["begun", "a key less", "a key twice", "no keypad"])
def test_a_calculator_that_is_not_ready_is_left_to_the_model(change):
    app = calculator("5" if change == "begun" else "0")
    if change == "a key less":
        app.els = [e for e in app.els if e.name != "Seven"]
    elif change == "a key twice":
        app.els.append(button(60, "Seven", 600, 400))
    elif change == "no keypad":
        app.els = [button(1, "Save")]
    w, _, _, client = make(app, [[Action("finish", {"success": False, "summary": "No."})]])
    run(w, "work out 5 + 7")
    assert app.pressed == [] and len(client.seen) == 1


def test_a_longer_sum_goes_to_the_screen_model_first():
    w, _, _, client = make(calculator(), [[DONE]])
    w.presser = Asked()
    run(w, "work out 5 + 7 + 9")
    assert w.presser.asked == 0 and len(client.seen) == 1


@pytest.mark.parametrize("job, want", [
    ("what is 58 * 12?", 696), ("Give me 58 × 12", 696), ("work out 5 minus 7", -2), ("calcula 12 por 4", 48),
    ("cuánto es 12 dividido por 4", 3), ("reken uit 12 keer 4", 48), ("combien font 5,5 fois 2", 11), ("احسب ٥٨ في ١٢", 696)])
def test_a_sum_in_the_words_people_use(job, want):
    assert sums.result(sums.the_sum(job)) == want


@pytest.mark.parametrize("job", ["do not work out 5 + 7", "work out 58 times 12 then add 3", "5 + 7 + 9", "15 percent of 240",
                                 "work out 1,234 times 2", "open the 12/27 file", "12/27/2026", "send 5 x 7 to Sara", "press 5"])
def test_what_is_more_than_one_sum_is_none(job):
    assert sums.the_sum(job) is None


@pytest.mark.parametrize("text, is_696", [("Display is 696", True), ("Display is 69.6", False), ("Display is 6,960", False),
                                          ("Display is 1696", False), ("Display is -696", False), ("696", True)])
def test_the_result_is_that_very_number(text, is_696):
    now = [button(1, text, role="text")]
    assert bool(sums.shown(("58", "*", "12"), [], now)) is is_696
    assert sums.shown(("58", "*", "12"), now, now) == ""  # it was there before


def test_big_and_broken_numbers_are_read_as_a_display_writes_them():
    def shows(what, text):
        return bool(sums.shown(what, [], [button(1, text, role="text")]))

    assert shows(("1234", "*", "1000"), "Display is 1,234,000") and shows(("1234", "*", "1000"), "Display is 1.234.000")
    assert shows(("1", "/", "3"), "Display is 0.3333333333333333") and shows(("5", "/", "2"), "Display is 2,5")


# --------------------------------------------------------------------------- the reader, on what a XAML app says


def test_a_control_a_xaml_app_gives_no_place_for_is_found_by_name():
    """Settings: what is scrolled out of view has the rectangle (0, 0, 0, 0), and Voxling left it out (27 Dec 2026)."""
    from collections import defaultdict
    from types import SimpleNamespace

    from voxling.win import uia

    pid = defaultdict(lambda: "none", {"IsInvokePatternAvailable": "invoke"})
    el = SimpleNamespace(
        CachedControlType=uia.CT_HYPERLINK, CachedIsOffscreen=1, CachedName="Advanced display settings", CachedAutomationId="",
        CachedBoundingRectangle=SimpleNamespace(left=0, top=0, right=0, bottom=0), CachedIsPassword=0, CachedHelpText="",
        CachedFrameworkId="XAML", CachedIsEnabled=1, CachedHasKeyboardFocus=0, CachedIsKeyboardFocusable=1,
        GetCachedPropertyValue=lambda what: what == "invoke")
    ctx = SimpleNamespace(COMError=OSError, pid=pid, req_children=None)

    def walk(hidden):
        state = uia._WalkState(time.perf_counter() + 5, hidden=hidden)
        uia.UIAElements._walk(SimpleNamespace(), ctx, uia._OnlyChild(el), 7, 1, (0, 0, 900, 700), state, descend=False)
        return [(c.role, c.name) for c in state.cands]

    assert walk(True) == [("link", "Advanced display settings")]
    assert walk(False) == []  # a look lists what shows, as before


# --------------------------------------------------------------------------- scrolling a page


class Scroller:
    CurrentVerticalViewSize = 25.0
    CurrentVerticalScrollPercent = 10.0

    def __init__(self):
        self.to = None

    def SetScrollPercent(self, across, down):  # noqa: N802
        self.to = (across, down)


class Box:
    class CurrentBoundingRectangle:
        left, top, right, bottom = 0, 100, 900, 700

    def __init__(self, framework="Chrome"):
        self.CurrentFrameworkId = framework


@pytest.mark.parametrize("framework", ["Chrome", "XAML"])  # XAML: Settings and store apps
def test_a_page_moves_as_far_as_was_asked(framework):
    from voxling.win.uia import _scroll_exactly

    page = Scroller()  # 600 px of 2400 show: 1800 px to scroll
    assert _scroll_exactly(page, Box(framework), True, 5) and page.to[0] == -1.0
    assert round((page.to[1] - 10.0) / 100 * 1800) == 500
    assert _scroll_exactly(page, Box(), True, 99) and page.to[1] == 100.0
    assert _scroll_exactly(page, Box(), True, -99) and page.to[1] == 0.0


def test_other_apps_and_pages_that_do_not_say_scroll_as_before():
    from voxling.win.uia import _scroll_exactly

    assert not _scroll_exactly(Scroller(), Box("Win32"), True, 5)
    page = Scroller()
    page.CurrentVerticalViewSize = 100.0
    assert not _scroll_exactly(page, Box(), True, 5) and page.to is None
    assert not _scroll_exactly(object(), Box(), True, 5)


# --------------------------------------------------------------------------- a real browser, out of sight (opt-in)

PAGE = """<!DOCTYPE html><meta charset="utf-8"><title>Far</title><h1>Far</h1><script>
for (let i = 0; i < 90; i++) { const d = document.createElement('div'); d.style.padding = '12px';
  d.innerHTML = i === 70 ? '<button>Quiet hours report</button>' : i === 72 ?
    '<label>Quiet password <input type="password"></label>' : '<button>Report ' + i + '</button>';
  document.body.appendChild(d); }</script>"""


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_in_a_real_page_a_far_control_is_found_brought_and_never_a_password(tmp_path, key, exe):
    from voxling.bench.desktop import HiddenDesktop

    root, out = Path(__file__).resolve().parents[1], tmp_path / "result.json"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root), str(root / "src")]), "VOXLING_HOME": str(tmp_path)}
    with HiddenDesktop(f"VoxlingFar{os.getpid()}") as desk:
        desk.run([sys.executable, __file__, str(out), exe, str(tmp_path)], env=env, timeout_s=60)
    got = json.loads(out.read_text(encoding="utf-8"))
    assert got["first"] == ["Quiet hours report", True] and got["passwords"] == 0, got
    assert "Quiet hours report" in got["rest"] and "Report 1" not in got["rest"] and not any("password" in n for n in got["rest"]), got
    assert got["brought"] is True and 450 <= got["moved"] <= 550, got


def _inner(out: Path, exe: str, tmp: Path) -> None:
    import subprocess

    from voxling.bench.desktop import on_hidden_desktop
    from voxling.bench.sandbox import Windows, window_rect
    from voxling.win.dpi import ensure_dpi_aware
    from voxling.win.uia import UIAElements

    assert on_hidden_desktop()
    ensure_dpi_aware()
    (tmp / "far.html").write_text(PAGE, encoding="utf-8")
    private = ["--inprivate"] if "edge" in exe.lower() else []
    browser = subprocess.Popen([exe, f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check",
                                "--disable-sync", "--force-device-scale-factor=1", *HIDDEN_DESKTOP_FLAGS, *private,
                                "--new-window", (tmp / "far.html").as_uri()])
    windows, elements = Windows(), UIAElements()
    windows.pids.add(browser.pid)
    try:
        table, hwnd = ElementTable(), 0
        end = time.monotonic() + 30
        while time.monotonic() < end and not any(e.name == "Report 1" for e in table.elements):
            time.sleep(0.4)
            hwnd = next((h for h in windows.list() if min(window_rect(h)[2:]) > 100), 0)
            table = elements.snapshot(None, hwnd) if hwnd else table
        frame = Frame(jpeg=b"", width=window_rect(hwnd)[2], height=window_rect(hwnd)[3], region=window_rect(hwnd))
        found = elements.named(frame, hwnd, ["password", "report", "quiet", "hours"])
        rest = [e.name for e, hidden in elements.named(frame, hwnd, (), 60) if hidden]
        page = next(e for e in table.elements if e.role == "document")
        top = next(e for e in table.elements if e.name == "Report 9").screen_rect[1]
        elements.act(page, "scroll", "down 5")
        time.sleep(0.5)
        after = elements.named(frame, hwnd, ["report 9"])
        moved = top - next(e for e, _hidden in after if e.name == "Report 9").ref.raw[1]
        elements.act(found[0][0], "scroll", "")
        time.sleep(0.5)
        brought = any(e.name == "Quiet hours report" for e in elements.snapshot(frame, hwnd).elements)
        out.write_text(json.dumps({"first": [found[0][0].name, found[0][1]], "moved": moved, "brought": brought, "rest": rest,
                                   "passwords": sum("password" in e.name.lower() for e, _hidden in found)}), encoding="utf-8")
    finally:
        subprocess.Popen(["taskkill", "/PID", str(browser.pid), "/T", "/F"], stdout=subprocess.DEVNULL)
        elements.close()


if __name__ == "__main__":
    _inner(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]))
    os._exit(0)
