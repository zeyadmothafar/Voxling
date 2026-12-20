"""Sharing one window and per-app permissions (voxling.core.access, voxling.win.scoped).

Fakes only: no real screen is captured, no real window is read or touched, no input is posted.
A fake window list stands in for the z-order, fake captures paint known colours so masking can
be checked pixel by pixel, and every action path (the act tool, quick commands, the planner's
executor, background skills including office.do, the screen worker) runs against the same gate.
"""
from __future__ import annotations

import asyncio
import io
import json
from dataclasses import replace

import pytest
from PIL import Image

from voxling.brain.executor import Executor, TurnContext
from voxling.core import access as A
from voxling.core.access import Access, Layer, SharedWindowGone, match_share, pick_window, skill_targets
from voxling.core.commands import parse_line
from voxling.core.config import Settings, load_settings, save_settings
from voxling.core.safety import SafetyGate
from voxling.core.types import Display, Element, ElementTable, Frame, WindowInfo
from voxling.skills.base import FunctionSkill, Risk, SkillResult
from voxling.skills.runner import SkillRunner
from voxling.win import scoped
from voxling.win.capture import MASK_RGB, ScreenCapture, encode_bgrx

SHEET = Layer(hwnd=100, rect=(0, 0, 800, 600), pid=5, app="excel", title="Budget - Excel")
MAIL = Layer(hwnd=200, rect=(500, 100, 400, 300), pid=9, app="chrome", title="Inbox - Gmail")
TASKBAR = Layer(hwnd=300, rect=(0, 1040, 1920, 40), pid=7, app="explorer", title="")
TOAST = Layer(hwnd=400, rect=(1500, 800, 400, 200), pid=8, app="shellexperiencehost", title="New message")
DIALOG = Layer(hwnd=101, rect=(200, 200, 300, 150), pid=5, app="excel", title="Format Cells", owner=100)
MENU = Layer(hwnd=102, rect=(50, 30, 120, 200), pid=5, app="excel", popup=True)
ORB = Layer(hwnd=900, rect=(700, 500, 80, 80), pid=1, app="voxling", own=True)
VAULT = Layer(hwnd=500, rect=(1000, 0, 600, 500), pid=11, app="keepassxc", title="Passwords.kdbx - KeePassXC")
SCREEN = (0, 0, 1920, 1080)


def window(layer: Layer, **kw) -> WindowInfo:
    return WindowInfo(hwnd=layer.hwnd, pid=layer.pid, app=layer.app, title=layer.title, rect=layer.rect, **kw)


def make_access(layers: list[Layer], settings: Settings | None = None) -> tuple[Access, list[Layer]]:
    stack = list(layers)

    def one(hwnd: int):
        return next((l for l in stack if l.hwnd == hwnd), None)

    return Access(settings or Settings(), layers=lambda: list(stack), window=one), stack


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- what may be seen


def test_sharing_one_window_keeps_only_its_visible_part():
    a, _ = make_access([TASKBAR, TOAST, MAIL, ORB, SHEET])
    assert a.keep_rects(SCREEN) is None  # nothing limited: the whole screen, no masking at all
    assert a.share(window(SHEET)) == ""
    keep = a.keep_rects(SCREEN)
    area = sum(w * h for _x, _y, w, h in keep)
    assert area == 800 * 600 - 300 * 300  # the sheet minus the mail window lying over it
    assert A.contains(keep, 100, 100) and not A.contains(keep, 600, 200)  # under the mail window: masked
    assert not A.contains(keep, 10, 1050) and not A.contains(keep, 1600, 900)  # taskbar, notification
    assert A.contains(keep, 720, 520)  # under Voxling's own orb (already left out of every capture)
    assert not A.contains(keep, 900, 50)  # outside the sheet


def test_the_shared_windows_own_dialogs_and_menus_stay_visible():
    a, _ = make_access([DIALOG, MENU, MAIL, SHEET])
    a.share(window(SHEET))
    keep = a.keep_rects(SCREEN)
    assert A.contains(keep, 300, 250)  # its Format Cells dialog
    assert A.contains(keep, 60, 40)  # its open menu (a popup of the same program)
    assert a.in_scope(DIALOG) and a.in_scope(MENU) and not a.in_scope(MAIL)


def test_hidden_apps_are_cut_out_of_every_picture():
    s = Settings()
    s.app_permissions = {"keepassxc": "hide"}
    a, _ = make_access([VAULT, SHEET], s)
    keep = a.keep_rects(SCREEN)
    assert not A.contains(keep, 1200, 200) and A.contains(keep, 100, 100) and A.contains(keep, 1800, 900)
    assert a.sees(window(SHEET)) and not a.sees(window(VAULT))
    assert "hidden" in a.share(window(VAULT))  # a hidden app cannot be shared either
    assert a.shared is None


def test_a_closed_or_minimised_shared_window_sends_nothing_and_says_so():
    a, stack = make_access([MAIL, SHEET])
    a.share(window(SHEET))
    seen: list[dict] = []
    a.subscribe(seen.append)
    stack[:] = [MAIL, replace(SHEET, minimised=True)]
    with pytest.raises(SharedWindowGone) as first:
        a.keep_rects(SCREEN)
    assert first.value.minimised and not first.value.repeated and "minimised" in str(first.value)
    with pytest.raises(SharedWindowGone) as again:
        a.keep_rects(SCREEN)
    assert again.value.repeated  # logged once per spell, not once per frame
    assert seen[-1]["gone"] is True
    stack[:] = [MAIL]  # closed
    with pytest.raises(SharedWindowGone) as closed:
        a.keep_rects(SCREEN)
    assert "closed" in str(closed.value)
    stack[:] = [SHEET, MAIL]  # back, and in front
    assert A.contains(a.keep_rects(SCREEN), 600, 200)
    assert seen[-1] == {**seen[-1], "gone": False}


def test_a_reused_window_handle_is_not_the_shared_window():
    a, stack = make_access([SHEET])
    a.share(window(SHEET))
    stack[:] = [replace(SHEET, pid=77, app="notepad")]  # Excel closed; another program got its handle
    with pytest.raises(SharedWindowGone):
        a.keep_rects(SCREEN)


class PaintedCapture:
    """A 1920x1080 display painted orange: masking shows up as the mask colour."""

    def __init__(self):
        self.grabs = 0

    def displays(self):
        return [Display(id=1, x=0, y=0, width=1920, height=1080, primary=True)]

    def display_at(self, sx, sy):
        return self.displays()[0]

    def cursor_pos(self):
        return (5, 5)

    def grab(self, display=None, *, max_edge=1280, quality=70):
        self.grabs += 1
        img = Image.new("RGB", (1280, 720), (250, 120, 30))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=95)
        return Frame(jpeg=buf.getvalue(), width=1280, height=720, region=SCREEN, display_id=1, seq=self.grabs)


def pixel(frame: Frame, sx: int, sy: int) -> tuple[int, int, int]:
    img = Image.open(io.BytesIO(frame.jpeg)).convert("RGB")
    fx, fy = frame.from_screen(sx, sy)
    return img.getpixel((fx, fy))


def near(c, want, tol=24) -> bool:
    return all(abs(a - b) <= tol for a, b in zip(c, want))


def test_frames_are_masked_outside_the_shared_window_with_a_fake_capture():
    a, _ = make_access([TASKBAR, MAIL, SHEET])
    cap = scoped.ScopedCapture(PaintedCapture(), a)
    whole = cap.grab(None)
    assert near(pixel(whole, 1500, 700), (250, 120, 30))  # nothing limited: untouched
    a.share(window(SHEET))
    frame = cap.grab(None, max_edge=1280, quality=80)
    assert near(pixel(frame, 100, 100), (250, 120, 30))  # inside the sheet
    for x, y in ((600, 200), (1500, 700), (10, 1060)):  # the mail window, the rest, the taskbar
        assert near(pixel(frame, x, y), MASK_RGB), (x, y)
    assert frame.thumb is not None  # change detection sees the masked picture


def test_the_real_encoder_masks_before_it_encodes():
    raw = bytes([30, 120, 250, 0]) * (400 * 300)  # BGRX orange
    jpeg, w, h, thumb = encode_bgrx(raw, 400, 300, max_edge=400, quality=90, keep=[(0, 0, 200, 300)],
                                    region=(1000, 0, 400, 300))
    assert (w, h) == (400, 300)
    img = Image.open(io.BytesIO(jpeg)).convert("RGB")
    assert near(img.getpixel((50, 150)), MASK_RGB)  # the kept area lies outside the picture: all of it is masked
    jpeg2, *_ = encode_bgrx(raw, 400, 300, max_edge=400, quality=90, keep=[(1000, 0, 200, 300)],
                            region=(1000, 0, 400, 300))
    img2 = Image.open(io.BytesIO(jpeg2)).convert("RGB")
    assert near(img2.getpixel((50, 150)), (250, 120, 30)) and near(img2.getpixel((350, 150)), MASK_RGB)
    assert len(thumb) == Frame.THUMB_W * Frame.THUMB_H


def test_a_gone_shared_window_raises_a_capture_error_so_no_frame_goes_out():
    from voxling.win.capture import CaptureError

    a, stack = make_access([SHEET])
    cap = scoped.ScopedCapture(PaintedCapture(), a)
    a.share(window(SHEET))
    stack[:] = []
    with pytest.raises(CaptureError) as err:
        cap.grab(None)
    assert isinstance(err.value, SharedWindowGone)
    assert cap.unscoped.grabs == 0  # nothing was even captured


class Tree:
    def __init__(self):
        self.reads: list[int | None] = []

    def snapshot(self, frame, hwnd=None, *, limit=160):
        self.reads.append(hwnd)
        return ElementTable(elements=[
            Element(n=1, role="button", name="Sum", screen_rect=(50, 50, 40, 20), rect=(50, 50, 40, 20)),
            Element(n=2, role="button", name="Under the mail", screen_rect=(600, 200, 40, 20),
                    rect=(600, 200, 40, 20)),
        ], frame_seq=1)

    def focused_element(self, frame, hwnd=None):
        return Element(n=2, role="field", name="Under the mail", screen_rect=(600, 200, 40, 20))


class Windows:
    def __init__(self, layers, front):
        self.layers_ = {l.hwnd: l for l in layers}
        self.front = front

    def layer(self, hwnd):
        return self.layers_.get(hwnd)

    def window_info(self, hwnd):
        l = self.layers_.get(hwnd)
        return window(l) if l else None

    def foreground(self):
        return window(self.layers_[self.front])


def test_ui_automation_reads_only_the_shared_window_and_what_is_not_covered():
    a, _ = make_access([MAIL, SHEET, VAULT])
    shell = Windows([MAIL, SHEET, VAULT], front=200)
    tree = Tree()
    els = scoped.ScopedElements(tree, a, shell)
    frame = Frame(jpeg=b"", width=1920, height=1080, region=SCREEN)
    assert len(els.snapshot(frame, 200).elements) == 2  # nothing limited
    a.share(window(SHEET))
    assert els.snapshot(frame, 200).elements == []  # the mail window is not shared: read as empty
    names = [e.name for e in els.snapshot(frame, 100).elements]
    assert names == ["Sum"]  # the control under the mail window is dropped
    assert els.focused_element(frame, 100) is None
    a.unshare()
    a.settings.app_permissions = {"keepassxc": "hide"}
    assert els.snapshot(frame, 500).elements == []  # a hidden app's controls are never read


def test_the_window_in_front_is_the_shared_one_while_sharing():
    a, _ = make_access([MAIL, DIALOG, SHEET, VAULT])
    shell = scoped.ScopedShell(Windows([MAIL, DIALOG, SHEET, VAULT], front=200), a)
    assert shell.foreground().app == "chrome"
    a.share(window(SHEET))
    assert shell.foreground().hwnd == 100  # the shared window, so it is the one seen and acted in
    shell.unscoped.front = 101
    assert shell.foreground().hwnd == 101  # its own dialog in front stays in front
    a.unshare()
    a.settings.app_permissions = {"keepassxc": "hide"}
    shell.unscoped.front = 500
    assert shell.foreground().title == ""  # a hidden app's window title says nothing


# --------------------------------------------------------------------------- what may be done: the gate


def gate_for(a: Access) -> SafetyGate:
    return SafetyGate(confirmations=True, access=a)


def test_input_outside_the_shared_window_is_refused_with_a_clear_message():
    a, _ = make_access([TASKBAR, MAIL, SHEET])
    g = gate_for(a)
    a.share(window(SHEET))
    sheet, mail = window(SHEET), window(MAIL)
    ok = g.check(parse_line("click 100 100"), mode="background", window=sheet, point=(100, 100), target=sheet)
    assert ok.decision == "allow"
    under = g.check(parse_line("click 600 200"), mode="background", window=sheet, point=(600, 200), target=mail)
    assert under.decision == "deny" and "sharing only Excel" in under.reason
    assert "share the whole screen" in under.reason
    bar = g.check(parse_line("click 10 1060"), mode="drive", window=sheet, point=(10, 1060), target=None)
    assert bar.decision == "deny"
    typed = g.check(parse_line('type "hello"'), mode="background", window=mail)
    assert typed.decision == "deny"  # the keyboard goes to a window that is not shared
    opened = g.check(parse_line('open "notepad"'), mode="background", window=sheet)
    assert opened.decision == "deny" and "does not open other things" in opened.reason
    a.unshare()
    assert g.check(parse_line("click 600 200"), mode="background", window=sheet, point=(600, 200),
                   target=mail).decision == "allow"


def test_each_permission_level_on_a_command():
    s = Settings()
    a, _ = make_access([SHEET, VAULT], s)
    g = gate_for(a)
    vault = window(VAULT)
    type_cmd = parse_line('type "x"')
    # password managers start at "Ask first", and it asks even with confirmations off
    v = g.check(type_cmd, mode="background", window=vault)
    assert v.decision == "confirm" and v.risk == "app" and 'KeePassXC is set to "Ask first" in Settings > Apps' in v.reason
    g.confirmations = False
    assert g.check(type_cmd, mode="background", window=vault).decision == "confirm"
    assert g.check(type_cmd, mode="dry-run", window=vault).decision == "allow"  # practice posts nothing
    s.app_permissions = {"keepassxc": "allow"}
    assert g.check(type_cmd, mode="background", window=vault).decision == "allow"
    for level in ("block", "hide"):
        s.app_permissions = {"keepassxc": level}
        v = g.check(type_cmd, mode="background", window=vault)
        assert v.decision == "deny" and '"Blocked" in Settings > Apps' in v.reason
    # a risky control in an "Ask first" app: one question with both reasons
    s.app_permissions = {"excel": "ask"}
    g.confirmations = True
    send = Element(n=1, role="button", name="Send")
    v = g.check(parse_line("click #1"), mode="background", element=send, window=window(SHEET))
    assert v.decision == "confirm" and "Ask first" in v.reason and "sends" in v.reason and v.risk == "send"
    # the safety rules still come first
    s.app_permissions = {"excel": "ask", "powershell": "ask"}
    shell = WindowInfo(hwnd=500, pid=11, app="powershell", title="Windows PowerShell", rect=(0, 0, 800, 600))
    v = g.check(parse_line('type "format c:"'), mode="background", window=shell)
    assert v.decision == "deny" and "Settings > Apps" not in v.reason


def test_apps_voxling_acts_in_are_listed_for_settings():
    s = Settings()
    a, _ = make_access([SHEET], s)
    used: list[tuple[str, str]] = []
    a.on_used(lambda app, name: used.append((app, name)))
    g = gate_for(a)
    g.check(parse_line('type "1"'), mode="background", window=window(SHEET))
    g.check(parse_line('type "2"'), mode="background", window=window(SHEET))
    assert s.apps_used == {"excel": "Excel"} and used == [("excel", "Excel")]
    assert a.known_apps() == {"excel": "Excel"}


def test_skills_are_mapped_to_the_apps_they_work_in():
    assert skill_targets("office.excel_chart", {}) == ("app", ["excel"])
    assert skill_targets("office.do", {"app": "word"}) == ("app", ["winword"])
    assert skill_targets("office.ppt_new", {}) == ("app", ["powerpnt"])
    assert skill_targets("apps.close", {"target": "the KeePassXC window"}, ["keepassxc"]) == ("app", ["keepassxc"])
    assert skill_targets("apps.open", {"name": "Microsoft Word"}) == ("app", ["winword"])
    assert skill_targets("files.open", {"path": "a.txt"})[0] == "screen"
    assert skill_targets("web.open", {"url": "https://x"})[0] == "screen"
    assert skill_targets("files.list", {}) == ("none", [])
    assert skill_targets("system.volume_set", {"level": 3}) == ("none", [])


# --------------------------------------------------------------------------- every action path


def office_registry(ran: list) -> dict:
    async def do(args, ctx):
        ran.append(dict(args))
        return SkillResult(True, "Done in Office.")

    async def close(args, ctx):
        ran.append(dict(args))
        return SkillResult(True, "Closed.")

    async def listing(args, ctx):
        ran.append(dict(args))
        return SkillResult(True, "Listed.")

    return {s.name: s for s in (
        FunctionSkill("office.do", "Do anything in Office.", {"type": "object", "properties": {
            "app": {"type": "string", "enum": ["excel", "word", "powerpoint", "outlook"]},
            "steps": {"type": "array"}}, "required": ["app"]}, do),
        FunctionSkill("apps.close", "Close a window.", {"type": "object", "properties": {"target": {"type": "string"}}},
                      close, risk_fn=lambda a, c: Risk("confirm", "Closing may lose work.", "quit")),
        FunctionSkill("files.list", "List a folder.", {"type": "object", "properties": {}}, listing),
    )}


class Asker:
    def __init__(self, answer=True):
        self.answer = answer
        self.requests: list[dict] = []

    async def __call__(self, request):
        self.requests.append(request)
        return self.answer


@pytest.mark.parametrize("level", ["allow", "ask", "block", "hide"])
def test_each_level_on_office_do_and_a_skill_that_targets_a_window(level):
    s = Settings()
    s.app_permissions = {"excel": level}
    a, _ = make_access([SHEET], s)
    ran: list = []
    r = SkillRunner(s, gate=gate_for(a), registry=office_registry(ran))
    ask = Asker()
    out = run(r.call("office.do", {"app": "excel", "steps": []}, mode="background", confirm=ask))
    if level == "allow":
        assert out["status"] == "done" and ask.requests == []
    elif level == "ask":
        assert out["status"] == "done" and len(ask.requests) == 1
        assert ask.requests[0]["kind"] == "app" and "Ask first" in ask.requests[0]["detail"]
    else:
        assert out["status"] == "denied" and ran == [] and ask.requests == []
        assert 'Excel is set to "Blocked" in Settings > Apps' in out["error"]
    ran.clear()
    ask.requests.clear()
    out = run(r.call("apps.close", {"target": "Budget - Excel"}, mode="background", confirm=ask))
    if level in ("block", "hide"):
        assert out["status"] == "denied" and ran == []
    else:
        assert out["status"] == "done" and len(ask.requests) == 1  # one question, both reasons
        detail = ask.requests[0]["detail"]
        assert ("Ask first" in detail) == (level == "ask") and "lose work" in detail


def test_ask_first_on_a_skill_asks_even_with_confirmations_off_and_a_no_stops_it():
    s = Settings()
    s.confirmations = False
    s.app_permissions = {"excel": "ask"}
    a, _ = make_access([SHEET], s)
    ran: list = []
    r = SkillRunner(s, gate=SafetyGate(confirmations=False, access=a), registry=office_registry(ran))
    out = run(r.call("office.do", {"app": "excel"}, mode="background", confirm=Asker(answer=False)))
    assert out["status"] == "declined" and ran == []
    practice = run(r.call("office.do", {"app": "excel"}, mode="dry-run", confirm=Asker()))
    assert practice["status"] == "practice" and ran == []


def test_skills_while_sharing_one_window():
    a, _ = make_access([MAIL, SHEET])
    ran: list = []
    r = SkillRunner(Settings(), gate=gate_for(a), registry=office_registry(ran))
    a.share(window(SHEET))
    assert run(r.call("office.do", {"app": "excel"}, mode="background", confirm=Asker()))["status"] == "done"
    word = run(r.call("office.do", {"app": "word"}, mode="background", confirm=Asker()))
    assert word["status"] == "denied" and "sharing only Excel" in word["error"]
    assert run(r.call("files.list", {}, mode="background"))["status"] == "done"  # no window involved


# the executor: the act tool, the planner and quick commands all run their lines through it

from tests.test_brain_loop import Events, FakeCapture, FakeElements, FakeInput, FakeMonitor, FakeShell  # noqa: E402


def executor_for(a: Access, *, mode="background", shell=None) -> tuple[Executor, FakeElements, FakeInput, Events]:
    s = Settings()
    s.mode = mode
    s.drive_allowed = True
    s.drive_fallback = "always"
    els, inp, ev = FakeElements(), FakeInput(), Events()
    ex = Executor(settings=s, capture=FakeCapture(), elements=els, shell=shell or FakeShell(), input_backend=inp,
                  monitor=FakeMonitor(), gate=SafetyGate(confirmations=True, access=a), events=ev)
    return ex, els, inp, ev


def ctx_for(ex: Executor, window_info: WindowInfo, mode="background") -> TurnContext:
    frame = Frame(jpeg=b"j", width=1280, height=720, region=(0, 0, 1280, 720), seq=1)
    table = ElementTable(elements=FakeElements().snapshot(frame).elements, frame_seq=1)
    return TurnContext(mode=mode, frame=frame, table=table, window=window_info)


@pytest.mark.parametrize("level", ["allow", "ask", "block", "hide"])
def test_each_level_on_the_executor_used_by_act_the_planner_and_quick_commands(level):
    s = Settings()
    s.app_permissions = {"fixture": level}
    a, _ = make_access([], s)
    ex, els, inp, ev = executor_for(a)
    fixture = FakeShell().window
    res = run(ex.run(parse_line('type #2 "Jev"'), ctx_for(ex, fixture)))
    if level == "allow":
        assert res.ok and els.acts and ev.confirms == []
    elif level == "ask":
        assert res.ok and len(ev.confirms) == 1 and "Ask first" in ev.confirms[0]["detail"]
    else:
        assert not res.ok and res.error == "denied" and els.acts == [] and inp.events == []
        assert "Settings > Apps" in res.detail


def test_a_quick_command_in_a_blocked_app_is_refused_with_the_setting():
    from voxling.core.instant import match_instant

    s = Settings()
    s.app_permissions = {"fixture": "block"}
    a, _ = make_access([], s)
    ex, els, inp, _ev = executor_for(a, mode="drive")
    lines = match_instant("scroll down")
    assert lines
    res = run(ex.run(parse_line(lines[0]), ctx_for(ex, FakeShell().window, mode="drive")))
    assert not res.ok and res.error == "denied" and "Blocked" in res.detail and inp.events == []


class TwoWindows(FakeShell):
    """The fixture window in front, a mail window lying over its right half."""

    def window_at(self, sx, sy):
        if sx >= 400:
            return window(MAIL)
        return self.window


def test_a_click_landing_outside_the_shared_window_is_refused_by_the_executor():
    fixture = FakeShell().window
    a, _ = make_access([replace(MAIL, rect=(400, 0, 800, 720)),
                        Layer(hwnd=100, rect=(0, 0, 1280, 720), pid=1, app="fixture", title="Fixture")])
    a.share(fixture)
    ex, els, inp, _ = executor_for(a, mode="drive", shell=TwoWindows())
    ctx = ctx_for(ex, fixture, mode="drive")
    inside = run(ex.run(parse_line("click #2"), ctx))  # "Name" at x 50..190
    assert inside.ok
    outside = run(ex.run(parse_line("click 600 300"), ctx_for(ex, fixture, mode="drive")))
    assert not outside.ok and outside.error == "denied" and "sharing only Fixture" in outside.detail


# the screen worker drives the same executor

from tests import test_screen_worker as SW  # noqa: E402


@pytest.mark.parametrize("level", ["allow", "ask", "block"])
def test_each_level_on_the_screen_worker(level):
    from voxling.brain.computer_use import Action

    s = Settings()
    s.app_permissions = {"app": level}
    a, _ = make_access([], s)
    w, inp, events, _els, _client, _checks = SW.make([
        [Action("click", {"x": 60, "y": 60})],
        [Action("finish", {"success": True, "summary": "Clicked."})],
    ])
    w.executor.gate.access = a
    run(w.run("click it"))
    clicks = [e for e in inp.events if e.kind == "mouse_down"]
    if level == "block":
        assert clicks == []
    elif level == "ask":
        assert clicks and any("Ask first" in str(c.get("detail")) for c in events.confirms)
    else:
        assert clicks and not any("Ask first" in str(c.get("detail")) for c in events.confirms)


def test_the_screen_worker_cannot_drag_out_of_the_shared_window():
    from voxling.brain.computer_use import Action

    win = SW.WIN
    a, _ = make_access([Layer(hwnd=win.hwnd, rect=win.rect, pid=win.pid, app=win.app, title=win.title)])
    a.share(win)
    w, inp, _events, _els, _client, _checks = SW.make([
        [Action("drag_and_drop", {"start_x": 70, "start_y": 70, "end_x": 390, "end_y": 70})],  # ends at x 490: inside
        [Action("drag_and_drop", {"start_x": 70, "start_y": 70, "end_x": 600, "end_y": 70})],  # ends at x 700: outside
        [Action("finish", {"success": False, "summary": "Could not."})],
    ])
    w.executor.gate.access = a
    run(w.run("drag the square"))
    ups = [e for e in inp.events if e.kind == "mouse_up"]
    assert all(e.x < win.rect[0] + win.rect[2] for e in ups)


# --------------------------------------------------------------------------- the live conversation

from tests.test_live_session import call_tool, make as make_live  # noqa: E402


def test_the_live_share_tool_is_offered_only_when_the_app_provides_it():
    from voxling.brain.live.tools import tool_specs

    assert "share" not in [t.name for t in tool_specs()]
    assert "share" in [t.name for t in tool_specs(share=True)]

    calls: list[tuple[str, str]] = []

    async def share(op, who):
        calls.append((op, who))
        return True, "Voxling now sees only Excel."

    async def main():
        h = make_live()
        from voxling.brain.live.session import LiveSession

        deps = replace(h.deps, share=share)
        session = LiveSession(deps)
        h.session = session
        await session.start()
        assert "share" in [t.name for t in h.backend.tools]
        out = await call_tool(h, "share", op="window", window="Excel")
        assert out == {"ok": True, "note": "Voxling now sees only Excel."} and calls == [("window", "Excel")]
        bad = await call_tool(h, "share", call_id="t2", op="nonsense")
        assert "error" in bad
        await session.stop()

    run(main())


def test_live_act_is_refused_outside_the_shared_window_and_frames_are_masked():
    async def main():
        h = make_live()
        from voxling.brain.live.session import LiveSession

        fixture = h.shell.window
        layers = [Layer(hwnd=200, rect=(180, 90, 200, 100), pid=9, app="chrome", title="Mail"),
                  Layer(hwnd=fixture.hwnd, rect=fixture.rect, pid=fixture.pid, app=fixture.app, title=fixture.title)]
        a = Access(h.s, layers=lambda: layers, window=lambda hwnd: next((l for l in layers if l.hwnd == hwnd), None))
        cap, shell, els = scoped.wrap(a, PaintedCapture(), h.shell, h.els)
        deps = replace(h.deps, capture=cap, shell=shell, elements=els,
                       gate=SafetyGate(confirmations=True, access=a))
        session = LiveSession(deps)
        h.session = session
        a.share(fixture)
        await session.start()
        # "Search" (200..280, 100..130) lies under the mail window: Voxling cannot see it, so it cannot use it
        out = await call_tool(h, "act", lines=['click @"Search button"'])
        assert out["ok"] is False
        assert h.els.acts == []
        named = await call_tool(h, "act", call_id="t2", lines=['type @"name field" "Jev"'])  # 50..190: visible
        assert named["ok"] is True and h.els.acts == [(2, "set_value", "Jev")]
        frame = session.tools.grab(fixture, 1280)
        assert near(pixel(frame, 100, 100), (250, 120, 30)) and near(pixel(frame, 250, 120), MASK_RGB)
        assert near(pixel(frame, 1500, 700), MASK_RGB)
        await session.stop()

    run(main())


# --------------------------------------------------------------------------- saying it


@pytest.mark.parametrize("text, want", [
    ("only look at Excel", ("window", "excel")),
    ("Please just look at this window.", ("window", "")),
    ("share only the budget spreadsheet", ("window", "budget spreadsheet")),
    ("share the whole screen again", ("screen", "")),
    ("look at everything again", ("screen", "")),
    ("انظر فقط إلى اكسل", ("window", "اكسل")),
    ("شارك الشاشة كلها", ("screen", "")),
    ("mira solo Excel", ("window", "excel")),
    ("comparte toda la pantalla", ("screen", "")),
    ("regarde seulement Excel", ("window", "excel")),
    ("partage tout l'écran", ("screen", "")),
    ("kijk alleen naar Excel", ("window", "excel")),
    ("deel het hele scherm", ("screen", "")),
    ("open excel", None),
    ("only look at Excel and then make a chart of column B for me please", None),
])
def test_share_requests_in_every_language(text, want):
    assert match_share(text) == want


def test_a_spoken_name_picks_the_window():
    layers = [MAIL, SHEET, ORB]
    assert pick_window("Excel", layers).hwnd == 100
    assert pick_window("اكسل", layers).hwnd == 100
    assert pick_window("gmail", layers).hwnd == 200  # a word of its title
    assert pick_window("voxling", layers) is None  # never one of Voxling's own
    assert pick_window("photoshop", layers) is None


# --------------------------------------------------------------------------- settings


def test_app_permissions_are_saved_and_unknown_levels_dropped(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings()
    s.app_permissions = {"excel": "block", "keepass": "allow"}
    s.apps_used = {"excel": "Excel"}
    save_settings(s, path)
    back = load_settings(path)
    assert back.app_permissions == {"excel": "block", "keepass": "allow"} and back.apps_used == {"excel": "Excel"}
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["app_permissions"] = {"excel": "maybe", "word": "ask"}
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert load_settings(path).app_permissions == {"word": "ask"}


def test_defaults_and_storing_only_what_differs():
    a = Access(Settings())
    assert a.level("KeePassXC.exe") == "ask" and a.level("Quicken") == "ask" and a.level("notepad") == "allow"
    assert A.with_level({}, "keepassxc", "ask") == {}  # its default: nothing stored
    assert A.with_level({}, "keepassxc", "allow") == {"keepassxc": "allow"}
    assert A.with_level({"excel": "block"}, "excel", "allow") == {}
