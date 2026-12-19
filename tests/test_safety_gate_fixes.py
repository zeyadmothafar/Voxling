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
