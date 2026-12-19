"""Audit fixes for the safety gate, spending limits, custom app connections and protected-area words.

* H1: "Ask before risky actions" off skips ordinary questions only: money, passwords, personal data leaving the
  PC and security changes still ask, as with Allow everything.
* M4: spending limits fail closed: a ledger that cannot be read stops paid work (local models still run).
* H5: a custom app connection that starts a program on this PC asks first, showing the resolved program, and
  refuses one it cannot find.
* H2: wider checkout, payment, transfer, wallet, gift card and password-reset words and page addresses.

Stand-ins only: no real window, skill, app, ledger or service is touched, and settings live in a temporary
VAYKE_HOME."""
from __future__ import annotations

import asyncio

import pytest

from vayke.core import allow_all
from vayke.core.access import Access
from vayke.core.commands import parse_line
from vayke.core.config import Settings
from vayke.core.safety import SafetyGate
from vayke.core.types import Element, WindowInfo
from vayke.skills.base import FunctionSkill, Risk, SkillResult
from vayke.skills.runner import SkillRunner


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("VAYKE_HOME", str(tmp_path))
    return tmp_path


def run(coro):
    return asyncio.run(coro)


def win(app="fixture", title="Fixture", hwnd=100, **kw) -> WindowInfo:
    return WindowInfo(hwnd=hwnd, pid=1, app=app, title=title, rect=(0, 0, 800, 600), **kw)


def el(name: str, role: str = "button", secure: bool = False) -> Element:
    return Element(n=1, role=role, name=name, rect=(0, 0, 100, 40), screen_rect=(0, 0, 100, 40),
                   actions=frozenset({"invoke", "focus", "set_value"}), secure=secure)


OFF = SafetyGate(confirmations=False)
ON = SafetyGate(confirmations=True)


def gate_check(gate, line, *, mode="drive", **kw):
    return gate.check(parse_line(line), mode=mode, **kw)


# --------------------------------------------------------------------------- H1: confirmations off

# Steps the gate asks about that are in a protected area: they still ask with confirmations off.
PROTECTED_CASES = [
    pytest.param("click #1", {"element": el("Pay now")}, allow_all.MONEY, id="pay-button"),
    pytest.param("click #1", {"element": el("Place your order")}, allow_all.MONEY, id="place-order"),
    pytest.param('type #1 "pw-value-123"', {"element": el("Password", "field", secure=True)},
                 allow_all.CREDENTIALS, id="password-field"),
    pytest.param("press shift+delete", {"window": win("explorer", "Downloads")}, allow_all.SECURITY,
                 id="delete-for-good"),
    pytest.param("click #1", {"element": el("Send"), "window": win("chrome", "PayPal: Send money")},
                 allow_all.MONEY, id="send-on-payment-page"),
    pytest.param("press enter", {"window": win("whatsapp", "WhatsApp"), "recent_text": "card 4111 1111 1111 1111"},
                 allow_all.MONEY, id="card-number-sent"),
    pytest.param("click #1", {"element": el("Send"), "window": win("keepassxc", "KeePassXC")},
                 allow_all.CREDENTIALS, id="password-manager"),
]


@pytest.mark.parametrize("line, kw, category", PROTECTED_CASES)
def test_confirmations_off_still_asks_before_protected_steps(line, kw, category):
    assert gate_check(ON, line, **kw).decision == "confirm"
    verdict = gate_check(OFF, line, **kw)
    assert verdict.decision == "confirm", verdict
    assert allow_all.OFF_NOTES[category] in verdict.reason
    assert "Allow everything" not in verdict.reason
    assert verdict.risk


ORDINARY_CASES = [
    pytest.param("click #1", {"element": el("Send")}, "send", id="send"),
    pytest.param("press delete", {"window": win("explorer", "Downloads")}, "delete", id="recycle-bin-delete"),
    pytest.param('open "C:\\\\x\\\\setup.exe"', {}, "system", id="run-program"),
    pytest.param("press enter", {"window": win("whatsapp", "WhatsApp"), "recent_text": "see you at five"}, "send",
                 id="ordinary-chat"),
]


@pytest.mark.parametrize("line, kw, risk", ORDINARY_CASES)
def test_confirmations_off_still_skips_ordinary_questions(line, kw, risk):
    assert gate_check(ON, line, **kw).decision == "confirm"
    verdict = gate_check(OFF, line, **kw)
    assert (verdict.decision, verdict.risk) == ("allow", risk)
    assert not verdict.waived  # only Allow everything marks steps "Done without asking"


@pytest.mark.parametrize("line, kw, category", PROTECTED_CASES)
def test_dry_run_still_never_asks(line, kw, category):
    assert gate_check(OFF, line, mode="dry-run", **kw).decision == "allow"
    assert gate_check(ON, line, mode="dry-run", **kw).decision == "allow"


def test_confirmations_off_keeps_ask_first_rules(tmp_path):
    access = Access(Settings(app_permissions={"notepad": "ask"}))
    gate = SafetyGate(confirmations=False, access=access)
    verdict = gate_check(gate, "click #1", element=el("Save"), window=win("notepad", "Untitled - Notepad"))
    assert verdict.decision == "confirm" and "Ask first" in str(verdict.reason)


def test_confirmations_off_check_that_fails_asks(monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr(allow_all, "window_category", broken)
    verdict = gate_check(OFF, "click #1", element=el("Send"), window=win("chrome", "Mail"))
    assert verdict.decision == "confirm"


def _skill(name: str, risk: Risk) -> FunctionSkill:
    async def go(args, ctx):
        return SkillResult(True, f"{name} done")

    schema = {"type": "object", "properties": {"path": {"type": "string"}}}
    return FunctionSkill(name, f"{name} (a stand-in).", schema, go, risk_fn=lambda a, c: risk)


def test_skill_runner_confirmations_off_asks_for_protected_files_skill(monkeypatch):
    """A "files" question is skippable with confirmations off, unless the call is in a protected area."""
    asked = []

    async def confirm(request):
        asked.append(request)
        return True

    skill = _skill("files.fixture", Risk("confirm", "Saves over a file.", "files"))
    runner = SkillRunner(Settings(confirmations=False), registry={skill.name: skill})
    out = run(runner.call("files.fixture", {"path": "a.txt"}, mode="background", confirm=confirm))
    assert out["ok"] and not asked  # ordinary: skipped

    monkeypatch.setattr(allow_all, "skill_category", lambda *a, **k: allow_all.MONEY)
    out = run(runner.call("files.fixture", {"path": "a.txt"}, mode="background", confirm=confirm))
    assert out["ok"] and len(asked) == 1
    assert allow_all.OFF_NOTES[allow_all.MONEY] in asked[0]["detail"]


# --------------------------------------------------------------------------- M4: spending limits fail closed

import time  # noqa: E402

from vayke.core import spending  # noqa: E402


def _at(y, mo, d, h=12) -> float:
    return time.mktime((y, mo, d, h, 0, 0, 0, 0, -1))


@pytest.fixture
def book(tmp_path):
    led = spending.Ledger(tmp_path / "spending", clock=lambda: _at(2026, 12, 18))
    old = spending.use_ledger(led)
    yield led
    spending.use_ledger(old)


def _break(book):
    """Make this month's record unreadable: a folder where the file should be."""
    book.path_for("2026-12").mkdir(parents=True)


def test_an_unreadable_ledger_blocks_new_paid_work_when_a_limit_is_set(book):
    _break(book)
    with pytest.raises(OSError):
        spending.blocked(Settings(spend_limit_day=5.0), book)
    with pytest.raises(OSError):
        spending.blocked(Settings(spend_limit_month=20.0), book)
    # With no day or month limit nothing needs reading, and nothing is blocked.
    assert spending.blocked(Settings(), book) is None


def test_the_ledger_is_read_again_after_a_failed_read(book):
    _break(book)
    with pytest.raises(OSError):
        book.spent("day", strict=True)
    assert book.spent("day") == 0.0  # not strict: the old behaviour for the Settings totals
    book.path_for("2026-12").rmdir()
    book.record("task", "m", 0.5)
    assert book.spent("day", strict=True) == pytest.approx(0.5)
    assert spending.blocked(Settings(spend_limit_day=5.0), book) is None


def test_a_running_watch_counts_its_own_spending_when_the_ledger_cannot_be_read(book):
    book.record("task", "m", 0.1)  # this month is read and held
    watch = spending.Watch(Settings(spend_limit_day=1.0), conversation=False, book=book)
    book._month = ""  # the next read goes to disk again (as at the start of a new month)
    _break_now = book.path_for("2026-12")
    _break_now.unlink()
    _break_now.mkdir()
    book.record("task", "m", 1.2)
    assert watch.status().level == "over", "the activity alone used the day up"
    watch.close()


def _controller(**settings):
    from tests.test_spending import _controller as make

    return make(**settings)


def test_the_controller_starts_nothing_paid_when_the_ledger_cannot_be_read(book):
    from tests.test_audit2_controller import run

    _break(book)

    async def main():
        c, notices, states = _controller(spend_limit_day=1.0)
        await c._handle_request("read the article on screen and write a short reply to Sam about it")
        assert c.brain.runs == [] and c._task is None
        assert notices[-1][0] == "warn" and "couldn't read today's spending" in notices[-1][1]
        assert "Settings > Spending" in notices[-1][2]
        await c._start_live()
        assert c.live is None and states[-1] == "off"
        c.settings.provider = "ollama:qwen3-vl:8b"  # a model on this PC costs nothing: never blocked
        await c._handle_request("read the article on screen and write a short reply to Sam about it")
        await asyncio.sleep(0)
        assert len(c.brain.runs) == 1
        c._task.cancel()
        await asyncio.wait({c._task})

    run(main())


def test_a_failing_spending_check_fails_closed(book, monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("boom")

    from tests.test_audit2_controller import run

    monkeypatch.setattr(spending, "blocked", broken)

    async def main():
        c, notices, _states = _controller(spend_limit_day=1.0)
        assert c._spending_blocked() is True
        assert notices and notices[-1][0] == "warn" and "couldn't read" in notices[-1][1]

    run(main())
