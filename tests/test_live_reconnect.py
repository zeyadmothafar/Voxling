"""A dropped Gemini Live connection comes back and the job carries on.

What happened on the owner's PC (2026-12-20): mid-job, right after ``web.mail_attach``, the socket dropped
(1006). The resume was refused with 1008 "BidiGenerateContent session is already connected to an existing
client" (Google still held the old connection), which Voxling took as the end, and the conversation closed.

And on 2026-12-24: the same refusal came 2.5 s after each resume was asked; Voxling waited 1, 2 and 4 s between
four of them, so the drop lasted 17.9 s before a fresh session (0.75 s) ended it. What the user said meanwhile was
lost, and a job that ended meanwhile was also called unfinished. Now a refused resume goes to a fresh session at
once, a resume that does not answer gets a fresh session started beside it, and the microphone's audio is kept.

The scripted local WebSocket service of ``test_live_gemini`` plays Google; the session around it uses the
fakes of ``test_live_session`` and its fake clock. The backend's waits between tries go through a recorder,
so nothing here waits for real seconds.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

pytest.importorskip("websockets")

from voxling.brain.live.base import LiveEvent  # noqa: E402
from voxling.brain.live.gemini import GeminiLiveBackend, error_for_close  # noqa: E402
from voxling.brain.live.session import BACK_TEXT  # noqa: E402
from tests.test_live_gemini import (  # noqa: E402
    TOOLS,
    FakeGemini,
    Session,
    _fast,  # noqa: F401  (autouse: quick backoff for plain failures)
    backend,
    collect,
    kinds,
)
from tests.test_live_session import _AnnouncedDecider, make, until  # noqa: E402

BUSY = "BidiGenerateContent session is already connected to an existing client"
REQUEST = "Find the report and attach it to the email"
BACK_NOTICE = "The connection dropped for a moment. Voxling is back."


def run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, 15))


class Waits:
    """Stands in for the backend's sleep between reconnect tries: records each wait, takes no time.
    ``hold`` makes the next wait block until ``release`` (a stop or a mute arrives meanwhile)."""

    def __init__(self) -> None:
        self.waits: list[float] = []
        self.hold = False
        self.held = asyncio.Event()
        self._gate = asyncio.Event()

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)
        if self.hold:
            self.held.set()
            await self._gate.wait()
        await asyncio.sleep(0)

    def release(self) -> None:
        self._gate.set()


def with_waits(be: GeminiLiveBackend) -> Waits:
    waits = Waits()
    be._sleep = waits
    return waits


async def busy(s: Session) -> None:
    """Google still holds the old connection on this session."""
    s.got.append(await s.recv())
    await s.conn.close(1008, BUSY)


def busy_after(seconds: float, seen: dict[str, Any] | None = None):
    """As on 24 Dec 2026: the refusal comes a while after the resume was asked (2.5 s then)."""

    async def handler(s: Session) -> None:
        s.got.append(await s.recv())
        try:
            await asyncio.sleep(seconds)
            await s.conn.close(1008, BUSY)
        finally:
            if seen is not None:
                seen["refused_at"] = asyncio.get_running_loop().time()

    return handler


def first_job(seen: dict[str, Any]):
    """The user asks for a job; the model takes one step; its result goes back; then the line drops."""

    async def handler(s: Session) -> None:
        await s.accept()
        await s.send({"sessionResumptionUpdate": {"newHandle": "h1", "resumable": True}})
        await s.send({"serverContent": {"inputTranscription": {"text": REQUEST, "finished": True}}})
        await s.send({"serverContent": {"outputTranscription": {"text": "Looking for it."}}})
        await s.send({"toolCall": {"functionCalls": [{"id": "c1", "name": "look", "args": {}}]}})
        seen["result"] = await s.recv(timeout=5.0)
        await asyncio.sleep(0.05)
        s.conn.transport.abort()  # 1006: no close handshake, so Google may not notice at once

    return handler


def back_handler(seen: dict[str, Any], key: str):
    """The connection that works: record the setup and what Voxling sends, then let the model go on."""

    async def handler(s: Session) -> None:
        seen[key] = await s.accept()
        got: list[dict[str, Any]] = []
        seen[key + "_after"] = got
        try:
            while True:
                msg = await s.recv(timeout=5.0)
                got.append(msg)
                text = json.dumps(msg)
                if "not finished yet" in text:
                    await s.send({"serverContent": {"outputTranscription": {"text": "Attaching it now."}}})
                    await s.send({"toolCall": {"functionCalls": [{"id": "c2", "name": "look", "args": {}}]}})
                if "toolResponse" in text and "c2" in text:
                    seen["continued"] = True
        except (asyncio.TimeoutError, Exception):
            pass

    return handler


def texts(msgs: list[dict[str, Any]]) -> list[str]:
    return [m["realtimeInput"]["text"] for m in msgs if "text" in (m.get("realtimeInput") or {})]


def notes(msgs: list[dict[str, Any]]) -> list[str]:
    return [p["text"] for m in msgs if "clientContent" in m
            for t in m["clientContent"]["turns"] for p in t["parts"]]


async def session_on(srv: FakeGemini, *, judge: float = 0.9):
    h = make()
    be = backend(srv)
    waits = with_waits(be)
    h.deps.backend = be
    h.session.d.decider = lambda: _AnnouncedDecider(judge)
    await h.session.start()
    return h, be, waits


# --------------------------------------------------------------------------- the close reason


def test_already_connected_is_a_busy_session_that_a_reconnect_can_fix():
    err = error_for_close(1008, BUSY)
    assert err.kind == "busy" and err.retryable
    assert "key" not in str(err).lower()
    assert error_for_close(1008, "ALREADY_EXISTS: duplicate session").kind == "busy"
    # The other 1008 reasons keep their meaning.
    assert error_for_close(1008, "BidiGenerateContent session not found or expired").kind == "expired"
    assert error_for_close(1008, "Session closed due to client inactivity.").kind == "idle"


# --------------------------------------------------------------------------- the whole path, session included


def test_1006_then_already_connected_goes_to_a_fresh_session_at_once_with_the_request_and_its_steps():
    seen: dict[str, Any] = {}

    async def main():
        async with FakeGemini(first_job(seen), busy, back_handler(seen, "fresh")) as srv:
            h, be, waits = await session_on(srv)
            await until(lambda: seen.get("continued"), timeout=8.0)
            h.clock.advance(30)  # long past STALL_S: the stall watch must not add a second reminder
            await h.session.tick()
            await asyncio.sleep(0.2)
            attempts, sessions = srv.attempts, srv.sessions
            await h.session.stop()
            return h, be, waits, attempts, sessions

    h, be, waits, attempts, sessions = run(main())
    assert waits.waits == [], "no waiting for Google to let the old connection go"
    assert attempts == 3, "one resume, refused, then the fresh session"
    assert sessions[1].got[0]["setup"]["sessionResumption"] == {"handle": "h1"}
    assert seen["fresh"]["setup"]["sessionResumption"] == {}, "the fresh session carries no handle"
    assert be.reconnects == 1 and be.fresh_sessions == 1
    after = seen["fresh_after"]
    first = after[0]
    assert "clientContent" in first and first["clientContent"]["turnComplete"] is False, "the recap starts no turn"
    recap = notes([first])[0]
    assert f"User: {REQUEST}" in recap and "Voxling: Looking for it." in recap
    assert f"The user's latest request: \"{REQUEST}\"" in recap
    assert "Steps already done for it" in recap and "- look: ok" in recap
    reminders = [t for t in texts(after) if "not finished yet" in t]
    assert len(reminders) == 1 and reminders[0].startswith(BACK_TEXT)
    assert sum(t.startswith(BACK_TEXT) for t in texts(after)) == 1, "the user is told once"
    assert [n for n in h.ev.notices if n[1] == BACK_NOTICE] == [("info", BACK_NOTICE, "")]
    assert not [n for n in h.ev.notices if n[0] == "error"]
    assert "reconnecting" in h.ev.state_names


def after(seconds: float, handler):
    """A connection that takes a while to be set up (a fresh session took 0.75 s on 24 Dec 2026)."""

    async def delayed(s: Session) -> None:
        await asyncio.sleep(seconds)
        await handler(s)

    return delayed


def test_a_resume_that_does_not_answer_gets_a_fresh_session_beside_it_as_on_24_dec():
    """24 Dec 2026, scaled to a tenth: the refusal comes 0.25 s after the resume is asked (2.5 s then), and a fresh
    session takes 0.075 s to set up (0.75 s). The fresh session starts beside the resume after 0.12 s and is ready at
    about 0.2 s; it is used the moment the refusal comes, with no wait and no further try (17.9 s that day)."""
    seen: dict[str, Any] = {}

    async def main():
        async with FakeGemini(first_job(seen), busy_after(0.25, seen), after(0.075, back_handler(seen, "fresh"))) as srv:
            h = make()
            be = backend(srv)
            be.RESUME_HEDGE_S, be.RESUME_GRACE_S = 0.12, 0.3  # 1.2 s and more than the refusal needs here
            waits = with_waits(be)
            h.deps.backend = be
            h.session.d.decider = lambda: _AnnouncedDecider(0.1)
            await h.session.start()
            await until(lambda: be.reconnects == 1, timeout=8.0)
            back_at = asyncio.get_running_loop().time()
            await asyncio.sleep(0.4)
            attempts = srv.attempts
            await h.session.stop()
            return be, waits, attempts, back_at

    be, waits, attempts, back_at = run(main())
    assert be.fresh_sessions == 1 and waits.waits == []
    assert attempts == 3, "the resume, the fresh session beside it, and no try after"
    assert seen["fresh"]["setup"]["sessionResumption"] == {}
    assert back_at - seen["refused_at"] < 0.15, "back as soon as Google's refusal came"


def test_a_resume_that_is_slow_but_good_is_used_and_the_fresh_session_beside_it_is_let_go():
    """Review, 24 Dec 2026: a fresh session that was ready first won over a resume that answered a moment later, and
    the conversation went on from a summary. The resume knows everything: it gets ``RESUME_GRACE_S`` more."""
    seen: dict[str, Any] = {}

    async def slow_resume(s: Session) -> None:
        seen["resumed"] = await s.recv()
        await asyncio.sleep(0.25)
        await s.send({"setupComplete": {}})
        await s.hold()

    async def main():
        async with FakeGemini(first_job(seen), slow_resume, back_handler(seen, "fresh")) as srv:
            be = backend(srv)
            be.RESUME_HEDGE_S, be.RESUME_GRACE_S = 0.08, 0.5
            await be.connect("", TOOLS)
            events: list[LiveEvent] = []
            async for ev in be.events():
                events.append(ev)
                if ev.kind == "tool_call":
                    await be.send_tool_result("c1", "look", {"ok": True})
                if ev.kind == "ready" and len([e for e in events if e.kind == "ready"]) == 2:
                    break
            attempts = srv.attempts
            await be.close()
            return be, events, attempts

    be, events, attempts = run(main())
    assert attempts == 3, "the fresh session was started beside it"
    assert [e.fresh for e in events if e.kind == "ready"] == [False, False], "and the resumed session is the one used"
    assert be.reconnects == 1 and be.fresh_sessions == 0


def test_a_resume_that_stays_silent_past_the_grace_leaves_the_conversation_to_the_fresh_session():
    seen: dict[str, Any] = {}

    async def main():
        async with FakeGemini(first_job(seen), silent, back_handler(seen, "fresh")) as srv:
            be = backend(srv)
            be.RESUME_HEDGE_S, be.RESUME_GRACE_S = 0.05, 0.1
            await be.connect("", TOOLS)
            events: list[LiveEvent] = []
            began = None
            async for ev in be.events():
                events.append(ev)
                if ev.kind == "tool_call":
                    await be.send_tool_result("c1", "look", {"ok": True})
                if ev.kind == "reconnecting":
                    began = asyncio.get_running_loop().time()
                if ev.kind == "ready" and len([e for e in events if e.kind == "ready"]) == 2:
                    break
            took = asyncio.get_running_loop().time() - began
            await be.close()
            return be, events, took

    be, events, took = run(main())
    assert [e.fresh for e in events if e.kind == "ready"] == [False, True]
    assert be.fresh_sessions == 1 and 0.12 <= took < 1.0, "after the wait for the resume, and no longer"


def test_a_second_fresh_session_starts_when_the_first_failed_and_the_resume_is_then_refused():
    """Review, 24 Dec 2026: the fresh session started beside a silent resume failed, the resume was then refused, and
    no fresh session was started for the refusal: the try was lost and the waits between tries came back."""
    seen: dict[str, Any] = {}

    async def no_fresh(s: Session) -> None:
        await s.recv()
        await s.conn.close(1011, "Internal error")

    async def main():
        async with FakeGemini(first_job(seen), busy_after(0.2, seen), no_fresh, back_handler(seen, "fresh")) as srv:
            h = make()
            be = backend(srv)
            be.RESUME_HEDGE_S, be.RESUME_GRACE_S = 0.05, 0.1
            waits = with_waits(be)
            h.deps.backend = be
            h.session.d.decider = lambda: _AnnouncedDecider(0.1)
            await h.session.start()
            await until(lambda: be.reconnects == 1, timeout=8.0)
            attempts = srv.attempts
            await h.session.stop()
            return be, waits, attempts

    be, waits, attempts = run(main())
    assert be.fresh_sessions == 1 and waits.waits == [], "no wait between tries: the second fresh session is the try"
    assert attempts == 4, "the resume, the fresh session that failed, and the one that worked"
    assert seen["fresh"]["setup"]["sessionResumption"] == {}


def test_a_slow_resume_is_used_when_the_fresh_session_beside_it_fails():
    seen: dict[str, Any] = {}

    async def slow_resume(s: Session) -> None:
        seen["resumed"] = await s.recv()
        await asyncio.sleep(0.3)
        await s.send({"setupComplete": {}})
        await s.hold()

    async def no_fresh(s: Session) -> None:
        await s.recv()
        await s.conn.close(1011, "Internal error")

    async def main():
        async with FakeGemini(first_job(seen), slow_resume, no_fresh) as srv:
            be = backend(srv)
            be.RESUME_HEDGE_S = 0.05
            await be.connect("", TOOLS)
            events: list[LiveEvent] = []
            async for ev in be.events():
                events.append(ev)
                if ev.kind == "tool_call":
                    await be.send_tool_result("c1", "look", {"ok": True})
                if ev.kind == "ready" and len([e for e in events if e.kind == "ready"]) == 2:
                    break
            await be.close()
            return be, events

    be, events = run(main())
    assert [e.fresh for e in events if e.kind == "ready"] == [False, False], "the resumed session, not a fresh one"
    assert be.reconnects == 1 and be.fresh_sessions == 0
    assert seen["resumed"]["setup"]["sessionResumption"] == {"handle": "h1"}


def test_a_done_request_gets_no_reminder_after_the_reconnect():
    seen: dict[str, Any] = {}

    async def main():
        async with FakeGemini(first_job(seen), busy, back_handler(seen, "resumed")) as srv:
            h, be, waits = await session_on(srv, judge=0.1)  # the judge: the request is done
            await until(lambda: be.reconnects == 1, timeout=8.0)
            await asyncio.sleep(0.3)
            h.clock.advance(30)
            await h.session.tick()
            await asyncio.sleep(0.2)
            await h.session.stop()
            return h

    h = run(main())
    assert not [t for t in texts(seen["resumed_after"]) if "not finished yet" in t]
    assert [n for n in h.ev.notices if n[1] == BACK_NOTICE] == [("info", BACK_NOTICE, "")]


def test_two_drops_in_one_request_count_twice_in_the_timing_line(caplog):
    seen: dict[str, Any] = {}

    async def second(s: Session) -> None:
        await s.accept()
        await asyncio.sleep(0.05)
        s.conn.transport.abort()

    async def main():
        async with FakeGemini(first_job(seen), second, back_handler(seen, "third")) as srv:
            h, be, waits = await session_on(srv, judge=0.1)
            await until(lambda: be.reconnects == 2, timeout=8.0)
            await asyncio.sleep(0.2)
            await h.session.stop()
            return h

    with caplog.at_level("INFO", logger="voxling.live"):
        h = run(main())
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("request timing:")]
    assert lines and "reconnects=2" in lines[-1]
    assert len([n for n in h.ev.notices if n[1] == BACK_NOTICE]) == 2  # once for each drop


async def silent(s: Session) -> None:
    """A connection that takes the setup and then says nothing."""
    await s.recv()
    await s.hold()


def test_stop_while_the_resume_and_the_fresh_session_are_both_out_ends_cleanly():
    seen: dict[str, Any] = {}

    async def main():
        async with FakeGemini(first_job(seen), silent, silent) as srv:
            h = make()
            be = backend(srv)
            be.RESUME_HEDGE_S = 0.05
            h.deps.backend = be
            h.session.d.decider = lambda: _AnnouncedDecider(0.9)
            await h.session.start()
            await until(lambda: srv.attempts == 3, timeout=8.0)  # the resume and the fresh session beside it
            assert be.state == "reconnecting"
            await h.session.stop()
            attempts = srv.attempts
            await asyncio.sleep(0.3)
            return h, be, attempts, srv.attempts

    h, be, attempts, later = run(main())
    assert not h.session.running and be.state == "closed"
    assert attempts == later == 3, "no try after the stop"
    assert not [n for n in h.ev.notices if n[1] == BACK_NOTICE]


def test_mute_while_reconnecting_keeps_the_conversation_going():
    seen: dict[str, Any] = {}
    gate = asyncio.Event()

    async def held_resume(s: Session) -> None:
        await s.recv()
        seen["asked"] = True
        await gate.wait()
        await s.send({"setupComplete": {}})
        await back_handler(seen, "resumed_after_setup")(_Accepted(s))

    async def main():
        async with FakeGemini(first_job(seen), held_resume) as srv:
            h = make()
            be = backend(srv)
            h.deps.backend = be
            h.session.d.decider = lambda: _AnnouncedDecider(0.1)
            await h.session.start()
            await until(lambda: seen.get("asked"), timeout=8.0)
            assert be.state == "reconnecting"
            h.session.set_muted(True)
            await asyncio.sleep(0.05)
            gate.set()
            await until(lambda: be.reconnects == 1, timeout=8.0)
            await asyncio.sleep(0.2)
            running = h.session.running
            await h.session.stop()
            return h, running

    h, running = run(main())
    assert running and h.session.muted
    assert not [n for n in h.ev.notices if n[0] == "error"]


class _Accepted:
    """A session whose setup was answered already, for a handler that starts with ``accept``."""

    def __init__(self, s: Session) -> None:
        self._s = s

    async def accept(self) -> dict[str, Any]:
        return self._s.got[0]

    def __getattr__(self, name: str) -> Any:
        return getattr(self._s, name)


# --------------------------------------------------------------------------- what was said while it was away


def test_what_the_microphone_heard_while_the_connection_was_away_goes_out_when_it_is_back():
    """24 Dec 2026: the user spoke during the drop, none of it arrived, and they had to say it again."""
    seen: dict[str, Any] = {}

    async def first(s: Session) -> None:
        await s.accept()
        await s.send({"sessionResumptionUpdate": {"newHandle": "h1", "resumable": True}})
        await asyncio.sleep(0.05)
        s.conn.transport.abort()

    async def second(s: Session) -> None:
        await s.recv()
        await asyncio.sleep(0.3)  # the user speaks meanwhile
        await s.send({"setupComplete": {}})
        got: list[dict[str, Any]] = []
        seen["after"] = got
        try:
            while True:
                got.append(await s.recv(timeout=0.4))
        except asyncio.TimeoutError:
            pass
        await s.conn.close(1000)

    spoken = [bytes([i]) * 3200 for i in range(1, 4)]  # three chunks of 0.1 s, each its own

    async def main() -> GeminiLiveBackend:
        async with FakeGemini(first, second) as srv:
            be = backend(srv)
            await be.connect("", TOOLS)
            async for ev in be.events():
                if ev.kind == "reconnecting":
                    for chunk in spoken:
                        await be.send_audio(chunk)
                    await be.send_frame(b"jpeg")  # a picture of then is not sent later
                    await be.send_text("typed meanwhile")
                if ev.kind == "closed":
                    break
            return be

    be = run(main())
    after = seen["after"]
    audio = [m["realtimeInput"]["audio"]["data"] for m in after if "audio" in (m.get("realtimeInput") or {})]
    import base64

    assert [base64.b64decode(a) for a in audio] == spoken, "all of it, in the order it was said"
    kinds_sent = ["text" if "text" in m.get("realtimeInput", {}) else "audio" if "audio" in m.get("realtimeInput", {})
                  else "other" for m in after]
    assert kinds_sent == ["text", "audio", "audio", "audio"], "what was typed first, then the words; no old picture"
    assert not be._away and be._away_bytes == 0


def test_only_the_newest_seconds_of_the_microphone_are_kept_while_away():
    be = GeminiLiveBackend(api_key="k")
    be._state = "reconnecting"
    second = b"\x01" * (be.AWAY_AUDIO_BYTES // 10)

    async def main() -> None:
        for _ in range(25):
            await be.send_audio(second)

    asyncio.run(main())
    assert be._away_bytes <= be.AWAY_AUDIO_BYTES and len(be._away) == 10, "ten seconds, the newest"
    assert not be._out, "nothing waits for the socket meanwhile"
    be._state = "closed"
    asyncio.run(be.send_audio(second))
    assert len(be._away) == 10, "after the end nothing is kept"


# --------------------------------------------------------------------------- the backend alone


def test_a_result_for_a_call_of_the_old_session_goes_to_the_fresh_one_as_a_note():
    seen: dict[str, Any] = {}

    async def first(s: Session) -> None:
        await s.accept()
        await s.send({"sessionResumptionUpdate": {"newHandle": "h1", "resumable": True}})
        await s.send({"serverContent": {"outputTranscription": {"text": "Attaching the file."},
                                        "turnComplete": True}})
        await s.send({"toolCall": {"functionCalls": [{"id": "c7", "name": "act", "args": {"command": "x"}}]}})
        await asyncio.sleep(0.05)
        s.conn.transport.abort()

    async def fresh(s: Session) -> None:
        seen["setup"] = await s.accept()
        seen["got"] = [await s.recv(timeout=3.0), await s.recv(timeout=3.0)]
        await s.conn.close(1000)

    async def main() -> list[LiveEvent]:
        async with FakeGemini(first, busy, fresh) as srv:
            be = backend(srv)
            with_waits(be)
            be.restore_note = lambda: "[Voxling] The user's latest request: \"attach it\"."
            await be.connect("", TOOLS)
            events: list[LiveEvent] = []
            async for ev in be.events():
                events.append(ev)
                if ev.kind == "ready" and ev.fresh:
                    await be.send_tool_result("c7", "act", {"ok": True, "done": "attached"})
                if ev.kind == "closed":
                    break
            return events

    events = run(main())
    assert seen["setup"]["setup"]["sessionResumption"] == {}
    note, result = seen["got"]
    recap = notes([note])[0]
    assert "Voxling: Attaching the file." in recap and "The user's latest request: \"attach it\"" in recap
    assert "toolResponse" not in result, "the fresh session has no call c7"
    text = result["realtimeInput"]["text"]
    assert text.startswith("[Voxling] The result of the act tool, which was called before the connection was renewed")
    assert '"done":"attached"' in text
    readies = [e for e in events if e.kind == "ready"]
    assert [e.fresh for e in readies] == [False, True]
    assert "error" not in kinds(events)


def test_a_waiting_result_of_the_old_session_becomes_a_note_too():
    seen: dict[str, Any] = {}

    async def first(s: Session) -> None:
        await s.accept()
        await s.send({"sessionResumptionUpdate": {"newHandle": "h1", "resumable": True}})
        await s.send({"toolCall": {"functionCalls": [{"id": "c8", "name": "look", "args": {}}]}})
        await asyncio.sleep(0.05)
        s.conn.transport.abort()

    async def refuses_handle(s: Session) -> None:
        await s.recv()
        await s.conn.close(1008, "BidiGenerateContent session not found or expired")

    async def fresh(s: Session) -> None:
        seen["setup"] = await s.accept()
        seen["got"] = await s.recv(timeout=3.0)
        await s.conn.close(1000)

    async def main() -> list[LiveEvent]:
        async with FakeGemini(first, refuses_handle, fresh) as srv:
            be = backend(srv)
            with_waits(be)
            await be.connect("", TOOLS)
            events: list[LiveEvent] = []
            async for ev in be.events():
                events.append(ev)
                if ev.kind == "reconnecting":
                    await be.send_tool_result("c8", "look", {"ok": True})  # waits for the connection
                if ev.kind == "closed":
                    break
            return events

    events = run(main())
    assert seen["got"]["realtimeInput"]["text"].startswith("[Voxling] The result of the look tool")
    assert [e.fresh for e in events if e.kind == "ready"] == [False, True]


# --------------------------------------------------------------------------- OpenAI Realtime: the same restore


def test_openai_reconnects_as_a_fresh_session_with_the_request_and_its_steps():
    from tests.test_live_openai import FakeService, Recorder, backend as oai_backend, call, response, said
    from tests.test_live_openai import until as oai_until

    async def main():
        svc = FakeService()
        be = oai_backend(svc)
        be.restore_note = lambda: "[Voxling] The user's latest request: \"open the budget\".\nSteps already done for it"
        rec = Recorder(be)
        await be.connect("You are Voxling.", TOOLS)
        first = svc.ws
        first.push(*response("r1", said("Opening the budget."), call("c1", "act", {"command": "open budget"})))
        await rec.wait(lambda r: "tool_call" in r.kinds())
        first.drop(1011, "Internal server error")
        await rec.wait(lambda r: r.kinds().count("ready") == 2)
        await oai_until(lambda: svc.ws is not first and svc.ws.items())
        await be.close()
        return svc, rec, be

    svc, rec, be = run(main())
    readies = [e for e in rec.events if e.kind == "ready"]
    assert [e.fresh for e in readies] == [False, True]
    note = svc.sockets[1].items()[0]["content"][0]["text"]
    assert note.startswith("[Voxling] The connection was renewed") and "Voxling: Opening the budget." in note
    assert "The user's latest request: \"open the budget\"" in note
    assert be.reconnects == 1
