"""25 Dec 2026: "open a YouTube video and make it full screen" was done, and then Voxling looked frozen.

What happened: the video was full screen, the quick check said so with 0.958 (its yes counts by itself from 0.97),
and the slower model was asked for the last word. In that second the PC lost its internet connection for about 20 s
(Windows' own log: name lookups timed out, "internet" became "local" and came back). The question to the slower
model had no limit of its own, so the job waited 41 s, until the user ended the conversation; the conversation's
connection was as dead, and nothing on the screen said so. The brain loop was not blocked: its watchdog was quiet.

So here: a last check has a limit and a job whose result was seen ends; no look at the screen can hold up the loop,
the conversation or the threads the rest of Voxling works with; and whatever does hold a loop up is named in the log.

Stand-ins only: no real screen, browser, microphone or network (the live service is a local fake).
"""
from __future__ import annotations

import asyncio
import ctypes
import logging
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from voxling.brain import screen_worker as sw
from voxling.brain import stall
from voxling.brain.computer_use import Action, Turn
from voxling.core.types import ActionResult, Element, ElementTable, Usage
from tests.test_screen_worker import WIN, Elements, Script, Screen, make

FULL = [Action("finish", {"success": True, "summary": "The video is full screen."})]
CLICK = [Action("click", {"x": 60, "y": 60})]
JOB = "open the video and make it full screen"


def run(coro: Any, limit: float = 20.0) -> Any:
    return asyncio.run(asyncio.wait_for(coro, limit))


@pytest.fixture(autouse=True)
def _short(monkeypatch):
    """The real limits are seconds; the same rules at a tenth or less."""
    for name, value in dict(SECOND_LOOK_S=0.3, SLOW_CHECK_S=0.3, MODEL_S=0.4, LOOK_S=0.4, CONTROLS_S=0.4).items():
        monkeypatch.setattr(sw, name, value, raising=False)
    yield


class Quick:
    """A decision model that is this sure that the job is done."""

    name = "google:gemini-decision-2"

    def __init__(self, sure: float) -> None:
        self.sure = sure
        self.asked = 0

    async def ask(self, jpeg, context, questions):
        self.asked += 1
        return {q.id: SimpleNamespace(yes=self.sure, refused=False, choice=None, p=self.sure) for q in questions}


class Slow:
    """The slower model: says ``reply``, or never answers (a connection that went dead)."""

    local = False

    def __init__(self, reply: str | None) -> None:
        self.reply = reply
        self.asked = 0
        self.closed = 0

    async def stream(self, messages, **kw):
        self.asked += 1
        if self.reply is None:
            await asyncio.Event().wait()
        yield self.reply

    async def aclose(self):
        self.closed += 1


def checked(sure: float | None, reply: str | None, monkeypatch) -> tuple[Any, Slow]:
    slow = Slow(reply)

    async def quick(decider, job, before, now, state):
        return sure

    monkeypatch.setattr(sw, "decided_done", quick)
    return sw.model_checker(lambda spec: slow, "gemini:x", decider=lambda: None), slow


# --------------------------------------------------------------------------- the job ends when its result is seen


def test_the_25_december_job_ends_on_the_quick_check_when_the_second_look_never_answers(monkeypatch):
    w, _inp, _ev, _els, client, _ = make([CLICK, FULL])
    w.checker, slow = checked(0.958, None, monkeypatch)

    async def main():
        began = time.monotonic()
        out = await asyncio.wait_for(w.run(JOB), 6)
        return out, time.monotonic() - began

    out, took = run(main())
    assert out.state == "done" and out.checked == "yes" and out.summary == "The video is full screen."
    assert slow.asked == 1 and slow.closed == 1, "asked once, and let go"
    assert len(client.seen) == 2, "the screen model is not asked to do more"
    assert took < 5


def test_a_second_look_that_does_answer_has_the_last_word(monkeypatch):
    w, *_ = make([FULL])
    w.checker, slow = checked(0.958, "NO: the video is not full screen", monkeypatch)
    out = run(w.run(JOB))
    assert out.state != "done" and slow.asked == 1


def test_a_very_sure_quick_check_asks_nobody_else(monkeypatch):
    w, *_ = make([FULL])
    w.checker, slow = checked(0.98, None, monkeypatch)
    assert run(w.run(JOB)).state == "done" and slow.asked == 0


@pytest.mark.parametrize("sure", [None, 0.6, 0.89])
def test_a_check_nobody_answers_is_never_called_done_and_nothing_is_done_twice(monkeypatch, sure):
    """Told "not done yet", the screen model would press full screen once more, which ends it."""
    w, _inp, _ev, _els, client, _ = make([CLICK, FULL, CLICK, FULL])
    w.checker, slow = checked(sure, None, monkeypatch)

    async def main():
        return await asyncio.wait_for(w.run(JOB), 8)

    out = run(main())
    assert out.state == "failed" and out.checked == "unsure"
    assert "could not check" in out.summary and "may be done" in out.summary
    assert slow.asked == 2, "once more on a new connection, and no more"
    assert len(client.seen) == 2, "no further step"


def test_a_model_on_this_pc_gets_its_time(monkeypatch):
    """A model on the PC may need longer than any service: the short limits are for services."""
    class Local(Slow):
        local = True

        async def stream(self, messages, **kw):
            self.asked += 1
            await asyncio.sleep(0.7)
            yield "YES: full screen"

    slow = Local("")
    check = sw.model_checker(lambda spec: slow, "ollama:x")
    w, *_ = make([FULL])
    w.checker = check
    assert run(w.run(JOB)).state == "done" and slow.asked == 1


def test_the_bounds_of_the_last_check_are_seconds(monkeypatch):
    monkeypatch.undo()
    assert sw.DECIDED_S + sw.SECOND_LOOK_S <= 7.0  # the quick check was sure
    assert sw.DECIDED_S + 2 * sw.SLOW_CHECK_S <= 19.0  # it was not, or did not answer


def test_a_screen_model_that_never_answers_ends_the_job_plainly():
    class Dead(Script):
        async def next(self, text, pictures):
            self.seen.append(text)
            await asyncio.Event().wait()

    w, *_ = make([])
    w.client = Dead([])

    async def main():
        return await asyncio.wait_for(w.run(JOB), 6)

    out = run(main())
    assert out.state == "failed" and "did not answer" in out.summary
    assert len(w.client.seen) == 2, "asked once more, and no more"


def test_a_control_that_went_stale_is_looked_for_again_once_and_not_pressed_again():
    """Turn 4 of that job: the page had just changed under the control. The next turn sees the page as it is now."""
    button = Element(n=1, role="button", name="Full screen", rect=(20, 20, 30, 20), actions=("invoke",))

    class Gone(Elements):
        def act(self, element, action, text=""):
            self.acts.append((element.n, action, text))
            self.els = []  # the page is another one now
            return ActionResult(False, error="stale_element", detail="gone")

    w, _i, _e, _els, client, _ = make([[Action("control", {"id": "c1", "action": "invoke"})], FULL], els=[button])
    gone = Gone([button])
    w.elements = w.executor.elements = gone
    looks = []
    shoot = w.shoot

    async def counted(*a, **k):
        looks.append(1)
        return await shoot(*a, **k)

    w.shoot = counted
    out = run(w.run(JOB))
    assert out.state == "done"
    assert len(gone.acts) == 1, "never pressed a second time"
    assert "Full screen" not in client.seen[1][0].split("did not work")[-1], "the new look, without that control"


# --------------------------------------------------------------------------- a look that never comes back


class Hung(Screen):
    """A capture that Windows never answers, for the first ``times`` tries (a full-screen video's window)."""

    def __init__(self, times: int = 10 ** 6) -> None:
        super().__init__()
        self.times = times
        self.gate = threading.Event()
        self.tries = 0
        self.threads: set[int] = set()

    def grab(self, display=None, *, max_edge=1280, quality=70):
        self.tries += 1
        if self.tries <= self.times:
            self.threads.add(threading.get_ident())
            self.gate.wait(30)
        return super().grab(display, max_edge=max_edge, quality=quality)


async def beats(during: Any) -> tuple[Any, float]:
    """``during``'s result, and the longest the loop was held up meanwhile."""
    worst = 0.0
    stop = asyncio.Event()

    async def beat() -> None:
        nonlocal worst
        last = time.perf_counter()
        while not stop.is_set():
            await asyncio.sleep(0.01)
            now = time.perf_counter()
            worst, last = max(worst, now - last - 0.01), now

    task = asyncio.ensure_future(beat())
    try:
        return await during, worst
    finally:
        stop.set()
        await task


def test_a_capture_that_never_answers_ends_the_job_and_never_the_loop():
    w, *_ = make([FULL])
    w.capture = hung = Hung()
    try:
        out, worst = run(beats(asyncio.wait_for(w.run(JOB), 5)))
    finally:
        hung.gate.set()
    assert out.state == "failed" and "could not look at the screen" in out.summary
    assert worst < 0.3


def test_a_capture_that_hangs_once_is_taken_again_and_the_job_goes_on():
    w, *_ = make([FULL])
    w.capture = hung = Hung(times=1)
    try:
        out = run(asyncio.wait_for(w.run(JOB), 5))
    finally:
        hung.gate.set()
    assert out.state == "done" and hung.tries >= 2


def test_controls_that_are_never_read_leave_the_picture_to_work_with():
    gate = threading.Event()

    class Stuck(Elements):
        def snapshot(self, frame, hwnd=None, *, limit=160):
            gate.wait(30)
            return ElementTable(elements=[], window=WIN, frame_seq=frame.seq)

        focused_element = None

    w, *_ = make([FULL])
    w.elements = Stuck()
    try:
        out = run(asyncio.wait_for(w.run(JOB), 10))
    finally:
        gate.set()
    assert out.state == "done"


def test_text_recognition_that_never_ends_does_not_keep_a_job_waiting():
    """The window's controls could not be read, so its picture was read on this PC first (``secret_mask``)."""
    from voxling.win.scoped import ScopedCapture
    from voxling.win.secret_mask import SecretMask

    gate = threading.Event()

    def ocr(_window, _why):
        gate.wait(30)
        return []

    class Shell:
        def foreground(self):
            return WIN

    w, *_ = make([FULL])
    w.capture = ScopedCapture(Screen(), None, SecretMask(Shell(), None, fallback=ocr))
    try:
        out = run(asyncio.wait_for(w.run(JOB), 5))
    finally:
        gate.set()
    assert out.state == "failed" and "could not look at the screen" in out.summary


def test_looks_that_never_come_back_do_not_use_up_the_threads_everything_else_works_on(monkeypatch):
    """``asyncio.to_thread`` has a few dozen threads for all of Voxling. A live frame a second on a capture that hangs
    used them up in half a minute, and then every tool, skill and file waited for ever."""
    from tests.test_live_session import make as make_live
    from voxling.brain.live import session as live

    monkeypatch.setattr(live, "FRAME_LIMIT_S", 0.02)

    async def main():
        h = make_live()
        await h.session.start()
        gate, stuck = threading.Event(), []

        def grab(*a, **k):
            stuck.append(threading.get_ident())
            gate.wait(30)
            raise RuntimeError("late")

        h.session.tools.grab = grab
        try:
            for _ in range(45):
                await h.session._send_frame()
            began = time.monotonic()
            assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), 2) == "free"
            assert time.monotonic() - began < 1
            assert len(stuck) <= 8, "a few are left behind, not one for every try"
        finally:
            gate.set()
            await h.session.stop()

    run(main())


def test_a_look_after_the_stuck_ones_came_back_works_again():
    gate = threading.Event()

    async def main():
        for _ in range(stall.MOST_BEHIND + 2):
            with pytest.raises(TimeoutError):
                await stall.look(gate.wait, 30, limit_s=0.05, name="again")
        gate.set()
        await asyncio.sleep(0.3)
        assert await stall.look(lambda: 7, limit_s=1, name="again") == 7

    run(main())


def test_a_look_hands_over_errors_and_context():
    import contextvars

    var = contextvars.ContextVar("v", default="no")

    async def main():
        var.set("yes")
        assert await stall.look(var.get, limit_s=1) == "yes"
        with pytest.raises(ValueError):
            await stall.look(int, "x", limit_s=1)
        assert await stall.look(dict, limit_s=1, name="kw", a=1) == {"a": 1}

    run(main())


# --------------------------------------------------------------------------- the lock of the GPU capture


@pytest.mark.parametrize("kind", ["DxgiCapture", "WgcCapture"])
def test_a_gpu_grab_that_hangs_leaves_the_others_to_gdi_and_can_be_closed(monkeypatch, kind):
    from voxling.win import gpu_capture as g

    monkeypatch.setattr(g, "LOCK_S", 0.2, raising=False)
    gate = threading.Event()
    rect = (0, 0, 100, 100)

    class Stuck:
        closed = False
        have = True

        def grab(self, box, after, wait_ms):
            gate.wait(30)

        def wait_change(self, *a):
            gate.wait(30)

        def close(self):
            pass

    gpu = object.__new__(getattr(g, kind))
    gpu._lock = threading.RLock()
    gpu._outputs = gpu._sources = {rect: Stuck()}
    gpu._gpus = {}
    done: list[str] = []

    def others():
        try:
            gpu.grab(rect, rect)
        except g.GpuCaptureError:
            done.append("gdi")
        gpu.close()
        done.append("closed")

    first = threading.Thread(target=lambda: gpu.grab(rect, rect), daemon=True)
    first.start()
    time.sleep(0.05)
    second = threading.Thread(target=others, daemon=True)
    second.start()
    second.join(3)
    got = list(done)
    gate.set()
    first.join(2)
    assert got == ["gdi", "closed"]


# --------------------------------------------------------------------------- the conversation meanwhile

pytest.importorskip("websockets")
from tests.test_live_gemini import FakeGemini, Session, TOOLS, backend, _fast  # noqa: E402,F401
from tests.test_live_reconnect import BACK_NOTICE, REQUEST, after, back_handler, busy_after, session_on, until  # noqa: E402


def test_the_live_connection_answers_its_pings_while_a_job_looks(monkeypatch):
    """The worker made its pictures on the loop, 0.1 to 0.3 s for each look at a big screen: slowed to 1 s here."""
    real = sw._png

    def slow_png(img):
        time.sleep(1.0)
        return real(img)

    monkeypatch.setattr(sw, "_png", slow_png)
    monkeypatch.setattr(sw, "LOOK_S", 5.0, raising=False)
    waits: list[float] = []

    async def pinging(s: Session) -> None:
        await s.accept()
        while True:
            began = time.perf_counter()
            await (await s.conn.ping())
            waits.append(time.perf_counter() - began)
            await asyncio.sleep(0.02)

    # The service is on a loop of its own, so that its clock does not stop with ours.
    ready, ends = threading.Event(), threading.Event()
    box: dict[str, Any] = {}

    def serve() -> None:
        async def main() -> None:
            async with FakeGemini(pinging) as srv:
                box["srv"] = srv
                ready.set()
                while not ends.is_set():
                    await asyncio.sleep(0.02)

        asyncio.run(main())

    service = threading.Thread(target=serve, daemon=True)
    service.start()
    assert ready.wait(5)

    async def main():
        be = backend(box["srv"])
        await be.connect("", TOOLS)
        w, *_ = make([CLICK, FULL])
        try:
            return await w.run(JOB)
        finally:
            await be.close()

    try:
        out = run(main())
    finally:
        ends.set()
        service.join(3)
    assert out.state == "done"
    assert len(waits) > 20 and max(waits) < 0.5, f"a ping waited {max(waits):.2f} s"


def test_a_connection_that_takes_nothing_any_more_shows_as_reconnecting():
    """On 25 Dec the orb showed the job for 20 s while nothing went out. The microphone's audio that waits says it."""

    async def open_(s: Session) -> None:
        await s.accept()
        await s.hold()

    async def main():
        async with FakeGemini(open_) as srv:
            h, be, _ = await session_on(srv)
            send, dead = be._ws.send, asyncio.Event()

            async def nothing_goes_out(message: Any) -> None:
                await dead.wait()  # websockets' own send waits like this while the network takes nothing
                await send(message)

            second = b"\0" * 32000
            await be.send_audio(second)
            await asyncio.sleep(0.05)
            await h.session.tick()
            assert not be.stalled and h.ev.states[-1][0] != "reconnecting"
            be._ws.send = nothing_goes_out
            for _ in range(4):
                await be.send_audio(second)
                await asyncio.sleep(0.01)
            await h.session.tick()
            assert be.stalled and h.ev.states[-1][0] == "reconnecting"
            dead.set()  # the network is back and what waited goes out: nothing was lost but time
            await until(lambda: not be.stalled)
            await h.session.tick()
            assert h.ev.states[-1][0] != "reconnecting" and be.reconnects == 0
            await h.session.stop()

    run(main())


def test_the_25_december_reconnect_leaves_one_session_and_runs_the_request_once(monkeypatch):
    """The fresh session was ready first, then the resume was refused (1008, still connected). A job runs meanwhile."""
    seen: dict[str, Any] = {}

    async def dropped(s: Session) -> None:
        await s.accept()
        await s.send({"sessionResumptionUpdate": {"newHandle": "h1", "resumable": True}})
        await s.send({"serverContent": {"inputTranscription": {"text": REQUEST, "finished": True}}})
        await s.send({"toolCall": {"functionCalls": [{"id": "c1", "name": "task",
                                                      "args": {"op": "delegate", "text": REQUEST}}]}})
        seen["result"] = await s.recv(timeout=5.0)
        while "toolResponse" not in seen["result"]:
            seen["result"] = await s.recv(timeout=5.0)
        await asyncio.sleep(0.05)
        s.conn.transport.abort()

    async def main():
        async with FakeGemini(dropped, busy_after(0.35, seen), after(0.05, back_handler(seen, "fresh"))) as srv:
            h, be, _ = await session_on(srv)
            be.RESUME_HEDGE_S, be.RESUME_GRACE_S = 0.08, 1.0
            await until(lambda: be.reconnects == 1, timeout=8.0)
            await asyncio.sleep(0.5)
            assert len(h.brain.runs) == 1 and h.session.tools.job_running, "the job goes on, and is not run again"
            live = [s for s in srv.sessions if s.conn.close_code is None]
            assert len(live) == 1 and live[0] is srv.sessions[2], "one session is live: the fresh one"
            assert srv.attempts == 3
            h.brain.finish()
            await until(lambda: not h.session.tools.job_running)
            await until(lambda: any("Sent the report" in str(m) for m in seen["fresh_after"]), timeout=5)
            assert len(h.brain.runs) == 1
            await h.session.stop()

    run(main())
    told = [m for m in seen["fresh_after"] if "worker is doing this request right now" in str(m)]
    assert len(told) == 1, "the fresh session knows that the job is running"
    assert sum("Sent the report" in str(m) for m in seen["fresh_after"]) == 1, "and hears its end once"


# --------------------------------------------------------------------------- the watchdog


def _wait(cond, timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, "timed out waiting"
        time.sleep(0.02)


def test_the_watchdog_names_the_call_that_blocks_the_loop_after_a_couple_of_seconds(caplog):
    caplog.set_level(logging.INFO)
    assert stall.STALL_S <= 3.0
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, name="test-loop", daemon=True)
    thread.start()
    dog = stall.LoopWatchdog(loop, every_s=0.05, stall_s=0.3, name="test")
    gate = threading.Event()

    def read_the_whole_screen():
        gate.wait(10)

    dog.start()
    try:
        time.sleep(0.2)
        loop.call_soon_threadsafe(read_the_whole_screen)
        _wait(lambda: dog.stalls == 1)
        line = next(r.getMessage() for r in caplog.records if "has not answered for" in r.getMessage())
        assert "in read_the_whole_screen" in line.splitlines()[0], "the first line names the call"
        assert "test_video_freeze.py" in line.splitlines()[0]
        gate.set()
        _wait(lambda: "answers again" in caplog.text)
    finally:
        gate.set()
        dog.stop()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2)
        loop.close()


@pytest.mark.skipif(sys.platform != "win32", reason="holds Python's lock through a Windows call")
def test_the_watchdog_says_when_one_call_held_up_all_of_voxling(caplog):
    """A call that keeps Python's lock stops the watchdog too: until now such a freeze left no line at all."""
    caplog.set_level(logging.INFO)
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, name="test-loop", daemon=True)
    thread.start()
    dog = stall.LoopWatchdog(loop, every_s=0.05, stall_s=0.4, name="test")
    holding = ctypes.PyDLL("kernel32")  # PyDLL keeps the lock during the call

    def a_call_that_keeps_the_lock():
        holding.Sleep(1200)
        end = time.monotonic() + 0.3
        while time.monotonic() < end:
            time.time()

    dog.start()
    try:
        time.sleep(0.3)
        loop.call_soon_threadsafe(a_call_that_keeps_the_lock)
        _wait(lambda: "everything in Voxling stood still" in caplog.text)
    finally:
        dog.stop()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2)
        loop.close()
    assert "in a_call_that_keeps_the_lock" in caplog.text


def test_the_watchdog_watches_the_interface_thread_too(caplog):
    pytest.importorskip("PySide6")
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from voxling.ui.heartbeat import QtLoop

    caplog.set_level(logging.INFO)
    # A QApplication, not a bare QCoreApplication: Qt has one application for the whole test run, and the tests
    # of windows that come after this one need it to be able to show them.
    app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
    loop = QtLoop()
    dog = stall.LoopWatchdog(loop, every_s=0.05, stall_s=0.3, name="interface")

    def a_slow_slot():
        time.sleep(0.9)

    dog.start()
    try:
        end = time.monotonic() + 0.4
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        assert dog.stalls == 0
        a_slow_slot()
        end = time.monotonic() + 0.4
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
    finally:
        dog.stop()
    assert dog.stalls == 1 and "the interface loop has not answered" in caplog.text
    assert "in a_slow_slot" in caplog.text and "the interface loop answers again" in caplog.text
