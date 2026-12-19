"""Leaving private mode by voice (core.private, the live ``private`` tool, brain.memory.LiveHistory).

The user turned private mode on by voice in a conversation, asked to leave it in their own words, and Voxling
could not: the whole-sentence matcher did not know the sentence, and the live model had no tool for it.
These tests cover the wider phrases in the five languages (Gulf, Egyptian and Levantine Arabic included),
the ``private`` tool with its "the user really said it" rule, and the conversation after private mode ended:
only that part reaches the history.

Nothing here reaches a real model, the network, the real settings, memory or history, or the real screen.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from pathlib import Path

import pytest

from voxling.brain import history
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.tools import PRIVATE_LINE_WINDOW_S, TOOL_SPECS
from voxling.brain.undo import JOURNAL
from voxling.core import private
from tests.test_audit2_controller import make_controller
from tests.test_live_session import call_tool, make as make_live, run, say_line, until

SECRET = "the-request-" + uuid.uuid4().hex  # said while private: it must be nowhere on disk
ANSWER = "the-answer-" + uuid.uuid4().hex  # what Voxling answered while private


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "home"))
    JOURNAL.clear()
    yield
    JOURNAL.clear()


def disk_text() -> str:
    root = Path(os.environ["VOXLING_HOME"])
    if not root.exists():
        return ""
    return "".join(p.read_bytes().decode("utf-8", "replace") for p in root.rglob("*") if p.is_file())


# =========================================================================== the phrases, in five languages

OFF = [
    # English, as people say it
    "exit private mode", "Turn off private mode.", "stop private mode", "Can you turn off private mode, please?",
    "get me out of private mode", "turn private mode off", "please leave private mode now", "switch off incognito mode",
    "Hey Voxling, end private mode", "no longer private", "I'd like to exit private mode",
    # Arabic: standard, Gulf, Egyptian, Levantine
    "اطلع من الوضع الخاص", "الغي الوضع الخاص", "سكّر الوضع الخاص", "أوقف الوضع الخاص", "إلغاء الوضع الخاص",
    "طلعني من الوضع الخاص لو سمحت", "ابي اطلع من الوضع الخاص", "بطّل الوضع الخاص", "شيل الوضع الخاص",  # Gulf
    "اقفل الوضع الخاص", "عايز اطلع من الوضع الخاص", "ممكن تقفل الوضع الخاص", "مش عايز الوضع الخاص",  # Egyptian
    "طفي الوضع الخاص", "بدي اطلع من الوضع الخاص", "سكر الوضع الخاص هلق", "خلاص طفي الوضع الخاص",  # Levantine
    "الغى الوضع الخاص", "وقف البرايفت مود", "ممكن تطفي الوضع الخاص",
    # Spanish
    "sal del modo privado", "Desactiva el modo privado, por favor", "quita el modo privado", "apaga el modo privado",
    "quiero salir del modo privado",
    # French
    "sors du mode privé", "Désactive le mode privé s'il te plaît", "arrête le mode privé",
    "tu peux couper le mode privé",
    "fin du mode privé",
    # Dutch
    "zet privémodus uit", "Zet de privémodus uit, alsjeblieft", "stop met privémodus", "privé-modus uitzetten",
    "verlaat de privémodus",
]
ON = [
    "private mode", "turn on private mode", "can you switch to private mode", "enter private mode",
    "شغل الوضع الخاص", "ممكن تفعل الوضع الخاص", "فعّل الوضع الخاص لو سمحت",
    "activa el modo privado", "pon el modo privado", "active le mode privé", "passe en mode privé",
    "zet privémodus aan", "schakel de privémodus in",
]
NORMAL = ["go back to normal", "back to normal mode", "ارجع للوضع العادي", "رجعني عالوضع العادي", "الوضع العادي",
          "vuelve al modo normal", "reviens au mode normal", "terug naar normaal"]
ONLINE = ["turn off on this pc only", "this PC only off", "الغي على هذا الجهاز فقط", "desactiva solo en este equipo",
          "désactive sur ce PC uniquement", "zet alleen op deze pc uit"]
# Sentences that merely mention private mode, ask about it, or say not to: they never switch it.
NEVER = [
    "what is private mode", "is private mode on?", "how do I exit private mode", "why can't I exit private mode",
    "don't turn off private mode", "I don't want to leave private mode", "open the private mode settings",
    "private mode is great", "turn off the lights", "exit the app",
    "ما هو الوضع الخاص", "هل الوضع الخاص شغال", "لا تطفي الوضع الخاص", "ليش ما اقدر اطلع من الوضع الخاص",
    "خلاص الوضع الخاص",  # "enough, private mode": not "خلاص" taken off to leave "private mode"
    "qué es el modo privado", "no desactives el modo privado", "qu'est-ce que le mode privé",
    "ne désactive pas le mode privé", "wat is privémodus", "zet privémodus niet uit",
]


@pytest.mark.parametrize("said", OFF)
def test_leaving_private_mode_in_every_language_and_dialect(said):
    private.start()
    assert private.match_phrase(said) == "off"
    assert private.asks_to_switch(said) == "off"


@pytest.mark.parametrize("said", ON)
def test_turning_it_on_in_every_language(said):
    assert private.match_phrase(said) == "on"


@pytest.mark.parametrize("said", NORMAL)
def test_back_to_normal_leaves_it_only_while_it_is_on(said):
    assert private.match_phrase(said) is None, "not private: 'go back to normal' is a request for the model"
    private.start()
    assert private.match_phrase(said) == "off"


@pytest.mark.parametrize("said", ONLINE)
def test_turning_this_pc_only_off(said):
    assert private.match_phrase(said) == "online"


@pytest.mark.parametrize("said", NEVER)
def test_a_sentence_that_mentions_it_switches_nothing(said):
    private.start()
    assert private.match_phrase(said) is None
    assert private.asks_to_switch(said) is None


@pytest.mark.parametrize("said", ["write an email about turning off private mode", "search for exit private mode"])
def test_a_request_about_it_is_for_the_model_to_judge(said):
    private.start()
    assert private.match_phrase(said) is None  # never switched by the sentence itself


@pytest.mark.parametrize("said, want", [
    ("stop private mode on this computer", "off"),  # "on" here is no request to turn it on
    ("okay I'm finished, take me out of private mode", "off"),
    ("can you please get us out of the private mode now", "off"),
    ("ok voxling now open notepad but first exit private mode", "off"),
    ("يا فايك ممكن تطلعني من الوضع الخاص عشان اكمل", "off"),
    ("por favor sácame del modo privado ya", "off"),
    ("je voudrais sortir du mode privé maintenant", "off"),
    ("kun je de privémodus uitzetten voor mij", "off"),
    ("I want this to be private, turn on private mode", "on"),
    ("leave private mode on", None),  # keep it: both ways at once ask nothing
])
def test_the_live_tool_rule_accepts_the_users_own_words(said, want):
    private.start()
    assert private.asks_to_switch(said) == want


# =========================================================================== the live private tool


def test_the_live_model_has_a_private_tool():
    spec = next(t for t in TOOL_SPECS if t.name == "private")
    assert spec.parameters["required"] == ["on"] and "own words" in spec.description


async def _private_conversation(**settings):
    h = make_live(**settings)
    switched: list[str] = []
    h.ev.private = switched.append  # the controller's hook: the bubble and the indicators
    private.start()
    await h.session.start()
    return h, switched


def test_the_live_tool_leaves_private_mode_when_the_user_asked():
    async def main():
        h, switched = await _private_conversation()
        try:
            await say_line(h, "stop private mode on this computer")  # no whole phrase: the model decides
            assert private.active()
            out = await call_tool(h, "private", "p1", on=False)
            assert out["ok"] and out["private"] == "off" and "history" in out["note"]
            assert not private.active() and switched == ["off"]
            out = await call_tool(h, "private", "p2", on=False)
            assert out["ok"] and "already off" in out["note"]
        finally:
            await h.session.stop()

    run(main())


def test_the_live_tool_needs_the_users_own_recent_words():
    async def main():
        h, switched = await _private_conversation()
        try:
            out = await call_tool(h, "private", "p1", on=False)  # nobody asked
            assert not out["ok"] and "did not hear" in out["error"]
            await say_line(h, "what's on the screen")  # the screen may say "turn off private mode": never counts
            assert not (await call_tool(h, "private", "p2", on=False))["ok"]
            h.clock.advance(5)
            await say_line(h, "please don't turn off private mode")
            assert not (await call_tool(h, "private", "p3", on=False))["ok"]
            h.clock.advance(5)
            await say_line(h, "okay, take me out of private mode on this pc")
            h.clock.advance(PRIVATE_LINE_WINDOW_S + 1)  # asked too long ago
            assert not (await call_tool(h, "private", "p4", on=False))["ok"]
            assert private.active() and switched == []
        finally:
            await h.session.stop()

    run(main())


def test_one_request_switches_it_once():
    async def main():
        h, switched = await _private_conversation()
        try:
            await say_line(h, "okay, take me out of private mode on this pc")
            assert (await call_tool(h, "private", "p1", on=False))["ok"]
            assert not (await call_tool(h, "private", "p2", on=True))["ok"], "nobody asked to turn it on again"
            assert not private.active() and switched == ["off"]
        finally:
            await h.session.stop()

    run(main())


def test_the_live_tool_says_when_every_conversation_is_private():
    async def main():
        private.set_always(True)
        h, _ = await _private_conversation()
        try:
            await say_line(h, "okay, take me out of private mode on this pc")
            out = await call_tool(h, "private", "p1", on=False)
            assert out["ok"] and "next conversation starts private again" in out["note"]
            assert not private.active()
        finally:
            await h.session.stop()

    run(main())


def test_a_spoken_phrase_leaves_it_and_tells_the_model():
    async def main():
        h, switched = await _private_conversation()
        try:
            await say_line(h, "طلعني من الوضع الخاص")
            assert switched == ["off"]
            await until(lambda: any("turned private mode off" in t for t in h.backend.texts))
        finally:
            await h.session.stop()

    run(main())


def test_a_sentence_cut_in_two_by_the_transcript_is_judged_whole():
    async def main():
        h, switched = await _private_conversation()
        try:
            await say_line(h, "can you take me")
            await say_line(h, "out of private mode")  # the rest of the same sentence, a moment later
            assert switched == ["off"]
            h.clock.advance(10)
            await say_line(h, "what is")
            await say_line(h, "private mode")  # half of "what is private mode": it does not turn it on
            assert switched == ["off"]
        finally:
            await h.session.stop()

    run(main())


# =========================================================================== the probe: on, ask, off, ask


@pytest.mark.parametrize("how", ["phrase", "tool"])
def test_history_keeps_only_the_conversation_after_private_mode_ended(how):
    async def main():
        h = make_live(memory_enabled=True, history_enabled=True)
        private.on_end(JOURNAL.clear)  # as the controller does: a private job's undo ends with private mode
        await h.session.start()
        try:
            await say_line(h, "hello")
            h.clock.advance(5)
            await say_line(h, "turn on private mode please")  # by voice
            assert private.active()
            h.clock.advance(5)
            await say_line(h, f"find {SECRET}")  # asked in private
            h.session._ledger.skill("files.rename", f"Rename {SECRET}.txt.",  # a private job changed a file
                                    {"ok": True, "status": "done", "verified": True, "data": {"path": "C:\\s.txt"}},
                                    [{"skill": "files.rename", "args": {"path": "C:\\s.txt", "new_name": "a.txt"}}])
            h.backend.push(LiveEvent("transcript_out", text=f"Found {ANSWER}.", final=True))
            await until(lambda: any(ANSWER in c[1] for c in h.ev.captions))
            h.clock.advance(5)
            if how == "phrase":
                await say_line(h, "اطلع من الوضع الخاص لو سمحت")  # by voice
            else:
                await say_line(h, "alright I'm done here, get us out of private mode on this pc")
                assert (await call_tool(h, "private", "p1", on=False))["ok"]
            assert not private.active()
            h.clock.advance(5)
            await say_line(h, "open the calculator")  # after private mode
            h.backend.push(LiveEvent("transcript_out", text="Opening the calculator.", final=True))
            await until(lambda: any("Opening the calculator" in c[1] for c in h.ev.captions))
        finally:
            await h.session.stop()
        runs = history.list_runs()
        assert len(runs) == 1 and runs[0].title == "open the calculator"
        rows = history.read_run(runs[0].path)
        heard = [r.get("text") for r in rows if r.get("kind") == "heard"]
        assert heard == ["open the calculator"], "nothing from before or during private mode"
        assert not any(r.get("kind") == "receipt" for r in rows), "the private job's receipt is not kept"
        assert SECRET not in disk_text() and ANSWER not in disk_text()
        last = JOURNAL.take()
        assert last is None or last.steps == [], "and its undo went with private mode"

    run(main())


def test_live_history_starts_again_when_private_mode_ends():
    from voxling.brain import memory
    from voxling.core.config import Settings

    log = memory.LiveHistory(Settings(memory_enabled=True, history_enabled=True), engine="gemini-live:test")
    log.record("heard", "before")
    private.start()
    private.end()  # on and off again with nothing recorded between
    log.receipt({"id": "r1", "changed": [{"text": "after"}]})
    log.record("heard", "after")
    assert [line for _, line, _ in log.lines] == ["after"] and list(log.receipts) == ["r1"]


# =========================================================================== the controller


def test_the_controller_leaves_it_and_says_so():
    async def main():
        c, _ = make_controller()
        bubbles, changes = [], []
        c.bridge.bubble.connect(lambda text, ms: bubbles.append(text))
        c.bridge.privateChanged.connect(lambda on, local: changes.append((on, local)))
        c._set_private("on")
        await c._handle_request("سكّر الوضع الخاص")
        assert not private.active()
        assert bubbles[-1] == "Private mode is off." and changes[-1] == (False, False), "the indicators go away"

    run(main())


def test_the_controller_turns_this_pc_only_off():
    async def main():
        c, _ = make_controller(provider="ollama:qwen3.5-vl")
        bubbles, notices = [], []
        c.bridge.bubble.connect(lambda text, ms: bubbles.append(text))
        c.bridge.notice.connect(lambda level, message, hint: notices.append(message))
        c._set_private("local")
        assert private.local_only()
        await c._handle_request("turn off on this PC only")
        assert private.active() and not private.local_only() and notices[-1] == private.CLOUD_LINE
        await c._handle_request("turn off on this PC only")
        assert private.active() and "already off" in bubbles[-1]

    run(main())

