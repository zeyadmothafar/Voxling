"""A dropped Gemini Live connection comes back and the job carries on.

What happened on the owner's PC (2026-12-20): mid-job, right after ``web.mail_attach``, the socket dropped
(1006). The resume was refused with 1008 "BidiGenerateContent session is already connected to an existing
client" (Google still held the old connection), which Voxling took as the end, and the conversation closed.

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


def test_1006_then_already_connected_twice_then_resumed_and_the_job_goes_on():
    seen: dict[str, Any] = {}

    async def main():
        async with FakeGemini(first_job(seen), busy, busy, back_handler(seen, "resumed")) as srv:
            h, be, waits = await session_on(srv)
            await until(lambda: seen.get("continued"), timeout=8.0)
            await until(lambda: h.session._timing is not None)
            sessions = srv.sessions
            await h.session.stop()
            return h, be, waits, sessions

    h, be, waits, sessions = run(main())
    assert waits.waits == [1.0, 2.0], "the same handle, tried again after 1 s and 2 s"
    setups = [sessions[1].got[0], sessions[2].got[0], seen["resumed"]]
    assert all(s["setup"]["sessionResumption"] == {"handle": "h1"} for s in setups)
    assert be.reconnects == 1 and be.fresh_sessions == 0
    after = seen["resumed_after"]
    reminders = [t for t in texts(after) if "not finished yet" in t]
    assert len(reminders) == 1 and reminders[0].startswith(BACK_TEXT), "one reminder, and it says Voxling is back"
    assert REQUEST in reminders[0]
    assert not notes(after) or all("connection was renewed" not in n for n in notes(after)), "a resumed session needs no recap"
    assert [n for n in h.ev.notices if n[1] == BACK_NOTICE] == [("info", BACK_NOTICE, "")]
    assert not [n for n in h.ev.notices if n[0] == "error"]
    assert "reconnecting" in h.ev.state_names


def test_resume_refused_every_time_starts_a_fresh_session_with_the_request_and_its_steps():
    seen: dict[str, Any] = {}

    async def main():
        handlers = (first_job(seen), busy, busy, busy, busy, back_handler(seen, "fresh"))
        async with FakeGemini(*handlers) as srv:
            h, be, waits = await session_on(srv)
            await until(lambda: seen.get("continued"), timeout=8.0)
            h.clock.advance(30)  # long past STALL_S: the stall watch must not add a second reminder
            await h.session.tick()
            await asyncio.sleep(0.2)
            await h.session.stop()
            return h, be, waits

    h, be, waits = run(main())
    assert waits.waits == [1.0, 2.0, 4.0], "three waits on the old handle, then a fresh session"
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


def test_stop_while_waiting_on_a_busy_session_ends_cleanly():
    seen: dict[str, Any] = {}

    async def main():
        async with FakeGemini(first_job(seen), busy, back_handler(seen, "never")) as srv:
            h = make()
            be = backend(srv)
            waits = with_waits(be)
            waits.hold = True
            h.deps.backend = be
            h.session.d.decider = lambda: _AnnouncedDecider(0.9)
            await h.session.start()
            await asyncio.wait_for(waits.held.wait(), 8.0)
            assert be.state == "reconnecting"
            await h.session.stop()
            attempts = srv.attempts
            await asyncio.sleep(0.2)
            return h, be, attempts, srv.attempts

    h, be, attempts, later = run(main())
    assert not h.session.running and be.state == "closed"
    assert attempts == later == 2, "no try after the stop"
    assert "never" not in seen
    assert not [n for n in h.ev.notices if n[1] == BACK_NOTICE]


def test_mute_while_reconnecting_keeps_the_conversation_going():
    seen: dict[str, Any] = {}

    async def main():
        async with FakeGemini(first_job(seen), busy, back_handler(seen, "resumed")) as srv:
            h = make()
            be = backend(srv)
            waits = with_waits(be)
            waits.hold = True
            h.deps.backend = be
            h.session.d.decider = lambda: _AnnouncedDecider(0.1)
            await h.session.start()
            await asyncio.wait_for(waits.held.wait(), 8.0)
            h.session.set_muted(True)
            await asyncio.sleep(0.05)
            waits.release()
            await until(lambda: be.reconnects == 1, timeout=8.0)
            await asyncio.sleep(0.2)
            running = h.session.running
            await h.session.stop()
            return h, running

    h, running = run(main())
    assert running and h.session.muted
    assert not [n for n in h.ev.notices if n[0] == "error"]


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
        async with FakeGemini(first, busy, busy, busy, busy, fresh) as srv:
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
