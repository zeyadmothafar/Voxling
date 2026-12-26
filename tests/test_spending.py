"""What Voxling spends, and the limits on it: the local ledger, the warning at 80%, the stop at
100%, the reset at the start of each day and month, the gates on new conversations and typed
tasks, and the cost the panel and Settings show. No network, no window on screen, no real data:
every ledger here lives in a temporary folder."""
from __future__ import annotations

import asyncio
import json
import os
import time
from types import SimpleNamespace

import pytest

from voxling.brain.live.base import LiveEvent
from voxling.brain.live.fake import FakeLiveBackend
from voxling.core import spending
from voxling.core.config import Settings, load_settings, save_settings
from voxling.core.types import Usage


def at(y, mo, d, h=12, mi=0) -> float:
    """A local time, as the ledger's periods use it."""
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


class Clock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def book(tmp_path):
    clock = Clock(at(2026, 12, 18))
    led = spending.Ledger(tmp_path / "spending", clock=clock)
    old = spending.use_ledger(led)
    yield led
    spending.use_ledger(old)


# --------------------------------------------------------------------------- the ledger


def test_the_ledger_lives_in_the_data_folder_and_holds_no_content(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    led = spending.Ledger(clock=lambda: at(2026, 12, 18))
    led.record("task", "gemini:gemini-4-hydrogen", 0.0123, tokens_in=1000, tokens_out=50)
    path = tmp_path / "data" / "spending" / "2026-12.jsonl"
    assert led.folder == tmp_path / "data" / "spending" and path.is_file()
    row = json.loads(path.read_text(encoding="utf-8").strip())
    assert row == {"t": pytest.approx(at(2026, 12, 18)), "k": "task", "m": "gemini:gemini-4-hydrogen",
                   "usd": 0.0123, "in": 1000, "out": 50, "est": True}
    assert set(row) <= {"t", "k", "m", "usd", "in", "out", "est"}, "amounts and names only: never what was said"


def test_the_ledger_adds_up_reads_back_and_skips_what_cost_nothing(book):
    assert book.record("conversation", "gemini-live:gemini-4-live", 0.0) is None
    assert book.record("task", "x", float("nan")) is None
    book.record("conversation", "gemini-live:gemini-4-live", 0.25)
    book.record("image", "gemini:gemini-nano-banana-3", 0.034)
    book.clock.t = at(2026, 12, 17)
    book.record("task", "openai:gpt-6.1-terra", 1.0)
    book.clock.t = at(2026, 12, 18)
    assert book.spent("day") == pytest.approx(0.284)
    assert book.spent("month") == pytest.approx(1.284)
    with open(book.path_for("2026-12"), "a", encoding="utf-8") as f:
        f.write("not json\n{\"usd\": -3, \"t\": 1}\n")  # a damaged line is skipped, never counted
    again = spending.Ledger(book.folder, clock=book.clock)
    summary = again.summary()
    assert summary.today == pytest.approx(0.284) and summary.month == pytest.approx(1.284) and summary.calls == 3
    assert summary.by_kind == {"conversation": pytest.approx(0.25), "image": pytest.approx(0.034),
                               "task": pytest.approx(1.0)}


def test_periods_reset_at_the_start_of_each_day_and_month(book):
    book.clock.t = at(2026, 12, 31, 23, 50)
    book.record("task", "m", 2.0)
    assert book.spent("day") == pytest.approx(2.0) and book.spent("month") == pytest.approx(2.0)
    book.clock.t = at(2027, 1, 1, 0, 5)  # a new day and a new month
    assert book.spent("day") == 0 and book.spent("month") == 0
    book.record("task", "m", 0.5)
    book.clock.t = at(2027, 1, 2, 9)  # a new day, the same month
    assert book.spent("day") == 0 and book.spent("month") == pytest.approx(0.5)
    assert book.path_for("2026-12").is_file() and book.path_for("2027-01").is_file(), "one file a month"


def test_money_reads_plainly():
    assert spending.money(0) == "$0.00"
    assert spending.money(0.001) == "< $0.01"
    assert spending.money(0.042) == "$0.04"
    assert spending.money(12.5) == "$12.50"
    assert spending.money(-1) == "$0.00" and spending.money(float("inf")) == "$0.00"


def test_limits_load_from_settings_with_sensible_defaults(tmp_path):
    s = Settings()
    assert (s.spend_limit_conversation, s.spend_limit_day, s.spend_limit_month) == (1.0, 0.0, 0.0)
    s.spend_limit_month = 20
    s.spend_limit_day = 5.5
    save_settings(s, tmp_path / "s.json")
    back = load_settings(tmp_path / "s.json")
    assert back.spend_limit_month == 20.0 and back.spend_limit_day == 5.5
    (tmp_path / "bad.json").write_text(json.dumps({"spend_limit_day": -4, "spend_limit_month": 1e9}))
    bad = load_settings(tmp_path / "bad.json")
    assert bad.spend_limit_day == 0.0 and bad.spend_limit_month == 10000.0
    assert spending.Limits.from_settings(bad).day == 0.0


# --------------------------------------------------------------------------- 80% and 100%


def test_the_warning_comes_once_at_80_percent_and_the_stop_once_at_100(book):
    s = Settings(spend_limit_conversation=1.0)
    w = spending.Watch(s, conversation=True, book=book)
    book.record("check", "m", 0.5)
    assert not w.check() and w.take() is None
    book.record("screen", "m", 0.31)
    warn = w.take()
    assert warn.level == "warn" and warn.period == "conversation" and warn.limit == 1.0
    book.record("screen", "m", 0.05)
    assert w.take() is None, "said once"
    book.record("image", "m", 0.2)
    over = w.take()
    assert over.level == "over" and over.spent == pytest.approx(1.06)
    book.record("image", "m", 0.2)
    assert w.take() is None, "the stop is handed out once"
    w.close()
    book.record("image", "m", 5)
    assert w.spent == pytest.approx(1.26), "a closed watch counts nothing more"


def test_a_day_warning_is_said_once_a_day_across_activities(book):
    s = Settings(spend_limit_conversation=0, spend_limit_day=1.0)
    first = spending.Watch(s, conversation=False, book=book)
    book.record("task", "m", 0.85)
    assert first.take().period == "day"
    first.close()
    second = spending.Watch(s, conversation=False, book=book)
    assert not second.check(), "already said today"
    second.close()
    book.clock.t = at(2026, 12, 19)  # tomorrow: a new day, a new allowance
    book.record("task", "m", 0.9)
    third = spending.Watch(s, conversation=False, book=book)
    assert third.check() and third.take().level == "warn"


def test_a_used_up_day_or_month_blocks_new_paid_activity_until_it_resets(book):
    s = Settings(spend_limit_day=2.0, spend_limit_month=10.0)
    assert spending.blocked(s, book) is None
    book.record("task", "m", 2.0)
    stop = spending.blocked(s, book)
    assert stop is not None and stop.period == "day"
    book.clock.t = at(2026, 12, 19)
    assert spending.blocked(s, book) is None, "the next day starts afresh"
    for day in (19, 20, 21, 22, 23):
        book.clock.t = at(2026, 12, day)
        book.record("task", "m", 1.99)
    assert spending.blocked(s, book).period == "month", "under today's limit, but the month is used up"
    s.spend_limit_month = 20.0  # the user raised the limit
    assert spending.blocked(s, book) is None
    book.clock.t = at(2027, 1, 1)
    s.spend_limit_month = 10.0
    assert spending.blocked(s, book) is None, "a new month starts afresh"


# --------------------------------------------------------------------------- prices and paid calls


def test_prices_follow_the_tables_and_local_models_cost_nothing(book):
    from voxling.brain import prices

    assert prices.text_cost("gemini-4-hydrogen", Usage(1_000_000, 0)) == pytest.approx(1.50)
    assert prices.text_cost("claude-opus-5-5", Usage(1_000_000, 1_000_000, cached_tokens=1_000_000)) == pytest.approx(0.20 + 20)
    assert prices.text_price("anthropic/claude-haiku-5.5") == prices.TEXT_PRICES["claude-haiku-5-5"]
    assert prices.text_price("models/gemini-4-neon") == prices.TEXT_PRICES["gemini-4-neon"]
    assert prices.text_price("gemini-9-ultra") == prices.TEXT_PRICES["gemini-4-carbon"], "unknown: the dearer guess"
    paid = SimpleNamespace(vendor="gemini", model="gemini-4-hydrogen", local=False, last_usage=Usage(2000, 100))
    prices.book_call(paid)
    local = SimpleNamespace(vendor="ollama", model="qwen3-vl:8b", local=True, last_usage=Usage(2000, 100))
    prices.book_call(local)
    lan = SimpleNamespace(vendor="openai-compatible", model="m", local=False, base_url="http://192.168.1.20:8000/v1",
                          last_usage=Usage(2000, 100))
    prices.book_call(lan)
    rows = book.charges()
    assert [(c.kind, c.model) for c in rows] == [("task", "gemini:gemini-4-hydrogen")]
    assert rows[0].usd == pytest.approx((2000 * 1.5 + 100 * 7.5) / 1e6) and rows[0].estimate


def test_calls_are_booked_by_what_they_are_for(book):
    from voxling.brain import prices
    from voxling.brain.computer_use import _book
    from voxling.skills.images import _book as book_image

    with spending.spend_kind("check"):
        prices.book_call(SimpleNamespace(vendor="openai", model="gpt-6-luna", last_usage=Usage(1000, 10)))
    _book("gemini", "gemini-4-hydrogen", Usage(5000, 200))
    book_image("gemini", "gemini-nano-banana-3")
    assert [c.kind for c in book.charges()] == ["check", "screen", "image"]
    assert book.charges()[2].usd == pytest.approx(0.034)


def test_a_typed_task_books_its_model_calls(book):
    """A real provider call through the shared streaming base ends in exactly one ledger line."""
    import httpx

    from voxling.brain.providers.openai_provider import OpenAIProvider
    from voxling.core.types import ChatMessage

    events = [
        {"type": "response.output_text.delta", "delta": "done"},
        {"type": "response.completed", "response": {"status": "completed", "usage": {
            "input_tokens": 4000, "output_tokens": 200, "input_tokens_details": {"cached_tokens": 1000}}}},
    ]
    body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=body,
                                                               headers={"content-type": "text/event-stream"}))
    provider = OpenAIProvider("gpt-6.1-terra", key="sk-test", transport=transport)

    async def main():
        out = ""
        async for delta in provider.stream([ChatMessage(role="user", text="hi")]):
            out += delta
        await provider.aclose()
        return out

    assert asyncio.run(main()) == "done"
    (charge,) = book.charges()
    assert charge.kind == "task" and charge.model == "openai:gpt-6.1-terra"
    assert charge.usd == pytest.approx((3000 * 1.00 + 1000 * 0.05 + 200 * 5.00) / 1e6)


# --------------------------------------------------------------------------- the live conversation


def _live(**settings):
    from tests.test_live_session import make

    return make(**settings)


def _usage(dollars: float) -> LiveEvent:
    """A turn costing ``dollars`` at Gemini Live's audio input price ($3 a million)."""
    return FakeLiveBackend.usage(in_audio=int(round(dollars / 3.0 * 1e6)))


def test_a_conversation_reports_its_cost_and_books_each_turn(book):
    from tests.test_live_session import run, until

    async def main():
        h = _live(spend_limit_conversation=0)
        await h.session.start()
        h.backend.push(_usage(0.03))
        await until(lambda: h.session.usage.in_audio > 0)
        spending.record("check", "gemini:gemini-3.5-flash-lite", 0.01)  # a check made during the conversation
        await h.session.tick()
        info = h.ev.usages[-1]
        assert info["cost_usd"] == pytest.approx(0.04, abs=1e-4) and info["estimate"] is True
        await h.session.stop()
        assert [(c.kind, c.model) for c in book.charges()] == [("conversation", "fake-live:demo"),
                                                                ("check", "gemini:gemini-3.5-flash-lite")]

    run(main())


def test_the_practice_demo_costs_nothing_and_is_never_limited(book):
    from tests.test_live_session import run, until

    async def main():
        h = _live(spend_limit_conversation=0.01)
        h.backend.name = "demo-live:practice"
        h.session._free = True
        await h.session.start()
        h.backend.push(_usage(5.0))
        await until(lambda: h.session.usage.in_audio > 0)
        await h.session.tick()
        assert h.ev.usages[-1]["cost_usd"] == 0 and h.ev.usages[-1]["free"] is True
        assert h.session.running and not h.ev.notices and book.charges() == []
        await h.session.stop()

    run(main())


def test_at_80_percent_voxling_says_so_once(book):
    from tests.test_live_session import run, until

    async def main():
        h = _live(spend_limit_conversation=1.0)
        await h.session.start()
        h.backend.push(_usage(0.5))
        await until(lambda: h.session.usage.in_audio > 0)
        await h.session.tick()
        assert not h.ev.notices
        h.backend.push(_usage(0.32))
        await until(lambda: h.session.usage.cost_usd() > 0.8)
        h.clock.advance(1.1)
        await h.session.tick()
        assert [n[0] for n in h.ev.notices] == ["info"] and "most of its limit of $1.00" in h.ev.notices[0][1]
        await until(lambda: any("Spending notice" in t for t in h.backend.texts))
        h.backend.push(_usage(0.05))
        for _ in range(3):
            h.clock.advance(1.1)
            await h.session.tick()
        assert len(h.ev.notices) == 1 and sum("Spending notice" in t for t in h.backend.texts) == 1
        assert h.session.running
        await h.session.stop()

    run(main())


def test_at_100_percent_the_conversation_says_goodbye_and_ends_when_the_user_keeps_the_limit(book):
    from tests.test_live_session import call_tool, run, say_line, until

    async def main():
        h = _live(spend_limit_conversation=0.10)
        await h.session.start()
        h.backend.push(_usage(0.12))
        await until(lambda: h.session.usage.in_audio > 0)
        await h.session.tick()
        assert h.session.running, "it asks first"
        await until(lambda: any("Raise it by $0.10 and keep going?" in t for t in h.backend.texts))
        await say_line(h, "No, thanks.")
        assert h.session.running, "it says goodbye first"
        await until(lambda: any("spending limit" in t for t in h.backend.texts))
        refused = await call_tool(h, "look", call_id="late")
        assert refused["ok"] is False and "spending limit" in refused["error"], "nothing more runs or costs"
        h.backend.push(LiveEvent("transcript_out", text="I'm ending our chat because of your spending limit.",
                                 final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: h.session._limit_said)
        await h.session.tick()
        await until(lambda: not h.session.running)
        level, message, hint = h.ev.notices[-1]
        assert "reached your spending limit of $0.10 for a conversation" in message and "Settings > Spending" in hint
        assert h.session._stop_reason == "spending_limit"

    run(main())


def test_at_100_percent_the_conversation_ends_even_without_a_goodbye(book):
    from tests.test_live_session import run, until

    async def main():
        h = _live(spend_limit_conversation=0, spend_limit_day=0.5)
        book.record("task", "m", 0.45)  # most of today's allowance went to earlier tasks
        await h.session.start()
        h.backend.push(_usage(0.06))
        await until(lambda: h.session.usage.in_audio > 0)
        await h.session.tick()
        assert h.session.running
        from voxling.brain.live.session import LIMIT_GOODBYE_S

        h.clock.advance(LIMIT_GOODBYE_S + 0.5)
        await h.session.tick()
        await until(lambda: not h.session.running)
        assert "daily spending limit of $0.50" in h.ev.notices[-1][1]

    run(main())


# --------------------------------------------------------------------------- the controller's gates


def _controller(**settings):
    from tests.test_audit2_controller import make_controller

    c, rec = make_controller(**settings)
    notices: list[tuple[str, str, str]] = []
    states: list[str] = []
    c.bridge.notice.connect(lambda level, message, hint: notices.append((level, str(message), str(hint))))
    c.bridge.liveState.connect(lambda state, label: states.append(state))
    return c, notices, states


REQUEST = "read the article on screen and write a short reply to Sam about it"


def test_a_used_up_day_starts_no_typed_task_or_conversation(book):
    from tests.test_audit2_controller import run

    async def main():
        c, notices, states = _controller(spend_limit_day=1.0)
        book.record("task", "m", 1.0)
        await c._handle_request(REQUEST)
        assert c.brain.runs == [] and c._task is None
        assert notices[-1][0] == "warn" and "daily spending limit of $1.00" in notices[-1][1]
        await c._start_live()
        assert c.live is None and states[-1] == "off" and len(notices) == 2
        c.settings.provider = "ollama:qwen3-vl:8b"  # a model on this PC costs nothing: never limited
        await c._handle_request(REQUEST)
        await asyncio.sleep(0)
        assert len(c.brain.runs) == 1
        c._task.cancel()
        await asyncio.wait({c._task})

    run(main())


def test_a_typed_task_is_warned_once_and_stopped_at_the_limit(book):
    from tests.test_audit2_controller import run

    async def main():
        c, notices, _states = _controller(spend_limit_day=1.0)
        await c._handle_request(REQUEST)
        for _ in range(5):
            await asyncio.sleep(0)
        assert len(c.brain.runs) == 1
        spending.record("task", "gemini:gemini-4-hydrogen", 0.85)
        await asyncio.sleep(0.01)
        assert [n[0] for n in notices] == ["info"] and "today" in notices[0][1] and c.brain.stops == 0
        spending.record("task", "gemini:gemini-4-hydrogen", 0.2)
        await asyncio.sleep(0.01)
        assert c.brain.stops == 1 and "Voxling stopped because it reached your daily spending limit" in notices[-1][1]
        c._task.cancel()
        await asyncio.wait({c._task})

    run(main())


# --------------------------------------------------------------------------- what the user sees (offscreen)


@pytest.fixture
def ui(book):
    from tests.test_ui_shell import MemSecrets
    from voxling.ui.bridge import AppContext, Bridge

    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    if app.platformName() != "offscreen":
        pytest.skip("these tests open windows; they only run on Qt's offscreen platform")
    from voxling.ui import i18n

    i18n.set_language("en")
    ctx = AppContext(settings=Settings(theme="light", onboarded=True, disclosure_accepted=True),
                     secrets=MemSecrets(), bridge=Bridge())
    made: list = []
    yield SimpleNamespace(app=app, ctx=ctx, keep=made.append)
    for w in made:
        w.close()
        w.deleteLater()
    app.processEvents()


def test_the_panel_shows_the_conversations_cost_quietly(ui):
    from voxling.ui.panel import Panel

    panel = Panel(ui.ctx)
    ui.keep(panel)
    b = ui.ctx.bridge
    b.liveUsage.emit({"seconds": 3, "cost_usd": 0.01, "silence_left_s": None})
    assert panel.cost_line.isHidden(), "no conversation: no cost line"
    b.liveState.emit("listening", "")
    b.liveUsage.emit({"seconds": 84, "cost_usd": 0.0432, "silence_left_s": None, "estimate": True})
    assert not panel.cost_line.isHidden() and panel.cost_line.text() == "≈ $0.04 so far"
    assert panel.cost_line.objectName() == "caption", "the quiet caption style, not a warning"
    b.liveUsage.emit({"seconds": 85, "cost_usd": 0.0, "silence_left_s": None, "free": True})
    assert panel.cost_line.isHidden(), "the practice demo shows no cost"
    b.liveUsage.emit({"seconds": 86, "cost_usd": 0.002, "silence_left_s": None})
    assert panel.cost_line.text() == "≈ < $0.01 so far"
    b.liveState.emit("off", "")
    assert panel.cost_line.isHidden()


def test_the_orb_shows_the_cost_on_hover(ui):
    from voxling.ui.overlay_hit import OrbHitSpot

    spot = OrbHitSpot()
    ui.keep(spot)
    assert spot.toolTip() == ""
    spot.set_cost("≈ $0.04 so far")
    assert spot.toolTip() == "≈ $0.04 so far" and spot.accessibleDescription().endswith("≈ $0.04 so far")
    spot.set_cost("")
    assert spot.toolTip() == "" and "$" not in spot.accessibleDescription()


def test_the_overlay_puts_the_cost_on_the_orb_during_a_conversation(ui):
    from tests.test_ui_overlay import Clock as OverlayClock
    from voxling.ui.overlay import Overlay

    ov = Overlay(ui.ctx, clock=OverlayClock(), pointer=lambda: (100.0, 100.0), animations=False)
    ov.start()
    try:
        b = ui.ctx.bridge
        b.liveState.emit("listening", "")
        b.liveUsage.emit({"seconds": 12, "cost_usd": 0.0432, "silence_left_s": None})
        assert ov.cost == "≈ $0.04 so far" and ov._hit is not None and ov._hit.toolTip() == ov.cost
        b.liveState.emit("off", "")
        assert ov.cost == "" and ov._hit.toolTip() == ""
    finally:
        ov.stop()


def test_settings_shows_today_and_this_month_and_sets_the_limits(ui, book):
    from voxling.ui import widgets as W
    from voxling.ui.settings import PAGES, SettingsWindow

    book.record("conversation", "gemini-live:gemini-4-live", 0.93)
    book.record("task", "gemini:gemini-4-hydrogen", 0.18)
    book.clock.t = at(2026, 12, 17)
    book.record("image", "gemini:gemini-nano-banana-3", 0.5)
    book.clock.t = at(2026, 12, 18)
    saved: list[int] = []
    ui.ctx.bridge.settingsSaved.connect(lambda: saved.append(1))
    win = SettingsWindow(ui.ctx)
    ui.keep(win)
    assert "spending" in dict(PAGES)
    win.open_page("spending")
    assert win.page() == "spending"
    page = win.spending
    assert page.today.text() == "$1.11" and page.month.text() == "$1.61"
    assert page.breakdown.text() == "Where it went: conversations $0.93 · pictures $0.50 · typed tasks $0.18"
    conv = page.steppers["spend_limit_conversation"]
    assert conv.spin.text() == "$1.00"
    conv.plus.click()
    assert ui.ctx.settings.spend_limit_conversation == 1.25 and saved
    month = page.steppers["spend_limit_month"]
    assert month.spin.text() == "No limit" and not month.minus.isEnabled()
    month.plus.click()
    assert ui.ctx.settings.spend_limit_month == 5.0
    month.minus.click()
    assert ui.ctx.settings.spend_limit_month == 0.0 and month.spin.text() == "No limit"
    image = W.render(win, 1.0).toImage()
    assert not image.isNull() and image.width() > 500


def test_the_ledger_never_lands_in_the_real_data_folder():
    """The autouse fixture in conftest points the shared ledger at a temporary folder."""
    real = os.environ.get("LOCALAPPDATA", "")
    folder = str(spending.ledger().folder)
    assert not real or not folder.lower().startswith(real.lower() + os.sep + "voxling")


# --------------------------------------------------------------------------- a conversation that costs nothing


@pytest.mark.parametrize("settings, keys, refused", [
    ({"provider": "ollama:qwen3-vl:8b"}, {}, False),
    ({"provider": "lmstudio:qwen3-vl-8b"}, {}, False),
    ({"provider": "ollama:qwen3-vl:235b-cloud"}, {}, True),  # one of Ollama's online models
    ({"provider": "ollama:qwen3-vl:8b", "live_hear": "groq"}, {"groq": "gsk-test"}, True),  # heard by a paid service
    ({"provider": "groq:qwen/qwen3.6-27b"}, {"groq": "gsk-test"}, True),
])
def test_a_used_up_day_does_not_stop_a_conversation_that_costs_nothing(book, monkeypatch, settings, keys, refused):
    from tests.test_audit2_controller import run

    monkeypatch.setattr("voxling.voice.stt.local_available", lambda: True)

    async def main():
        c, notices, _states = _controller(spend_limit_day=1.0, **settings)
        c.secrets = SimpleNamespace(get=lambda name: keys.get(name, ""))
        book.record("task", "m", 1.0)
        reached = []

        def parts():
            reached.append(True)
            raise RuntimeError("far enough: the limit let it start")

        monkeypatch.setattr(c, "_live_parts", parts)
        await c._start_live()
        assert bool(reached) is not refused
        assert any("daily spending limit" in n[1] for n in notices) is refused

    run(main())


@pytest.mark.parametrize("extra, watched", [({}, False), ({"live_speak": "groq"}, True)])
def test_a_conversation_that_costs_nothing_has_no_spending_watch(book, monkeypatch, extra, watched):
    from tests.test_audit2_controller import run
    from tests.test_live_cascade import FakeHearing, FakeVoice, Keys, ScriptChat, ScriptDetector, talk_harness
    from voxling.brain.live import voice_parts

    monkeypatch.setattr("voxling.voice.stt.local_available", lambda: True)
    book.record("task", "m", 5.0)

    async def main():
        s = Settings(provider="ollama:qwen3-vl:8b", spend_limit_day=1.0, **extra)
        backend = voice_parts.make_cascade_backend(
            s, Keys({"groq": "gsk-test"} if extra else {}), chat=ScriptChat(["Hello."], vendor="ollama", model="qwen3-vl:8b"),
            hearing=FakeHearing([]), voice=FakeVoice(), windows=None, detector=ScriptDetector())
        h = talk_harness(backend, spend_limit_day=1.0)
        await h.session.start()
        assert (h.session._spend is not None) is watched
        await h.session.stop("user")

    run(main())
