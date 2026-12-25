"""Audit fixes for the safety gate, spending limits, custom app connections and protected-area words.

* H1: "Ask before risky actions" off skips ordinary questions only: money, passwords, personal data leaving the
  PC and security changes still ask, as with Allow everything.
* M4: spending limits fail closed: a ledger that cannot be read stops paid work (local models still run).
* H5: a custom app connection that starts a program on this PC asks first, showing the resolved program, and
  refuses one it cannot find.
* H2: wider checkout, payment, transfer, wallet, gift card and password-reset words and page addresses.

Stand-ins only: no real window, skill, app, ledger or service is touched, and settings live in a temporary
VOXLING_HOME."""
from __future__ import annotations

import asyncio

import pytest

from voxling.core import allow_all
from voxling.core.access import Access
from voxling.core.commands import parse_line
from voxling.core.config import Settings
from voxling.core.safety import SafetyGate
from voxling.core.types import Element, WindowInfo
from voxling.skills.base import FunctionSkill, Risk, SkillResult
from voxling.skills.runner import SkillRunner


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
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

from voxling.core import spending  # noqa: E402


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


# --------------------------------------------------------------------------- H5: a program on this PC asks first

import os  # noqa: E402
import sys  # noqa: E402

from voxling.connections import manager as M  # noqa: E402
from voxling.connections import programs  # noqa: E402
from voxling.connections.catalog import ServerSpec  # noqa: E402
from voxling.connections.store import ConnectionsConfig, load_config, save_config  # noqa: E402
from voxling.win.credentials import MemorySecretStore  # noqa: E402


def _tool_cmd(folder, name="mytool"):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.cmd"
    path.write_text("@echo off\r\n", encoding="utf-8")
    return path


class Opened(list):
    """A stand-in opener: records the spec it was asked to start, then connects to the fake server."""

    def __init__(self):
        super().__init__()
        from tests.test_connections import FakeServer

        self.server = FakeServer()

    def __call__(self, spec, vault, interactive):
        self.append(spec)
        return self.server.opener(spec, vault, interactive)


def _manager(spec, **cfg):
    opened = Opened()
    config = ConnectionsConfig(enabled={spec.id: True}, allow_own=True, own=[spec], **cfg)
    mgr = M.ConnectionManager(MemorySecretStore(), config, opener=opened, save=None)
    mgr.start()
    return mgr, opened


def _stdio(command, args=("serve",), sid="mine"):
    return ServerSpec(sid, "Mine", transport="stdio", command=command, args=tuple(args), auth="none", curated=False)


def test_a_program_on_this_pc_does_not_start_before_the_users_yes():
    mgr, opened = _manager(_stdio(sys.executable))
    try:
        message = mgr.connect("mine").result(10)
        assert message == programs.NEEDS_YES
        assert mgr.status("mine").state == M.APPROVE
        assert opened == [], "nothing was started"
        assert mgr.needs_approval("mine")
        shown = mgr.program("mine")
        assert shown.path == os.path.abspath(sys.executable) and shown.args == ("serve",)
        assert mgr.approve("mine", shown) is not None
        assert not mgr.needs_approval("mine")
        assert mgr.connect("mine").result(10) == ""
        assert mgr.status("mine").state == M.CONNECTED
        assert [s.command for s in opened] == [shown.path], "started by its full path"
    finally:
        mgr.shutdown()


def test_a_changed_command_or_arguments_asks_again():
    spec = _stdio(sys.executable)
    mgr, opened = _manager(spec)
    try:
        assert mgr.approve("mine") is not None
        assert mgr.connect("mine").result(10) == ""
        mgr.disconnect("mine").result(10)
        mgr.config.own = [_stdio(sys.executable, ("serve", "--all"))]  # e.g. connections.json was edited
        assert mgr.needs_approval("mine")
        assert mgr.connect("mine").result(10) == programs.NEEDS_YES
        assert len(opened) == 1
    finally:
        mgr.shutdown()


def test_a_program_that_cannot_be_found_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    mgr, opened = _manager(_stdio("no-such-program-voxling"))
    try:
        assert mgr.program("mine") is None and mgr.approve("mine") is None
        message = mgr.connect("mine").result(10)
        assert "could not find the program no-such-program-voxling" in str(message)
        assert mgr.status("mine").state == M.ERROR and opened == []
    finally:
        mgr.shutdown()


def test_a_different_program_first_on_path_asks_again(tmp_path, monkeypatch):
    first = _tool_cmd(tmp_path / "a")
    monkeypatch.setenv("PATH", str(tmp_path / "a"))
    mgr, opened = _manager(_stdio("mytool"))
    try:
        # The manager connects by itself when it starts: on a busy PC that came after the yes below, and rightly
        # started the approved program. Let it be refused first.
        assert mgr.connect("mine").result(10) == programs.NEEDS_YES
        found = mgr.program("mine")
        assert found is not None and os.path.normcase(found.path) == os.path.normcase(str(first))
        assert mgr.approve("mine", found) is not None
        assert not mgr.needs_approval("mine")
        _tool_cmd(tmp_path / "b")
        monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path / "b"), str(tmp_path / "a")]))
        assert mgr.needs_approval("mine"), "another mytool now comes first"
        assert mgr.approve("mine", found) is None, "a yes to the old program is not a yes to the new one"
        assert mgr.connect("mine").result(10) == programs.NEEDS_YES and opened == []
    finally:
        mgr.shutdown()


def test_the_yes_is_kept_in_connections_json(tmp_path):
    cfg = ConnectionsConfig(allow_own=True, own=[_stdio(sys.executable)])
    found = programs.resolve(sys.executable, ("serve",))
    cfg.approved["mine"] = found.key
    path = tmp_path / "connections.json"
    save_config(cfg, path)
    back = load_config(path)
    assert back.approved == {"mine": found.key}


def test_resolve_and_signature():
    found = programs.resolve(sys.executable, ["a b", "c"])
    assert found.path == os.path.abspath(sys.executable)
    assert found.args_line() == '"a b" c'
    assert programs.resolve("") is None and programs.resolve("C:\\no\\such\\file.exe") is None
    assert programs.signature(found.path) in (programs.SIGNED, programs.UNSIGNED, programs.UNKNOWN)
    if sys.platform == "win32":
        assert programs.signature(os.path.join(os.environ["SystemRoot"], "System32", "notepad.exe")) == \
            programs.SIGNED, "Windows' own programs are signed through its catalogs"


def test_the_connections_page_shows_the_program_and_starts_it_only_on_yes(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    if app.platformName() != "offscreen":
        pytest.skip("this test opens a window; it only runs on Qt's offscreen platform")
    from voxling.core.config import Settings as S
    from voxling.ui import i18n, motion
    from voxling.ui.bridge import AppContext, Bridge
    from voxling.ui.settings import SettingsWindow

    i18n.set_language("en")
    monkeypatch.setattr(motion, "_system_animations", lambda: False)
    opened = Opened()
    secrets = MemorySecretStore()
    cfg = ConnectionsConfig(allow_own=True, own=[_stdio(sys.executable)])
    mgr = M.ConnectionManager(secrets, cfg, opener=opened)
    M.install(mgr)
    win = SettingsWindow(AppContext(settings=S(), secrets=secrets, bridge=Bridge()))
    try:
        win.open_page("connections")
        row = win.connections._rows["mine"]
        row["connect"].click()
        app.processEvents()
        assert not row["approve"].isHidden() and opened == []
        text = row["approve"].hint
        assert os.path.abspath(sys.executable) in text and "Arguments: serve" in text
        assert "digital signature" in text
        row["approve"].dismissed.emit()  # no
        assert row["approve"].isHidden() and opened == [] and mgr.needs_approval("mine")
        row["connect"].click()
        app.processEvents()
        row["approve"].actionClicked.emit()  # "Start it"
        end = time.monotonic() + 5
        while time.monotonic() < end and mgr.status("mine").state != M.CONNECTED:
            app.processEvents()
            time.sleep(0.02)
        assert mgr.status("mine").state == M.CONNECTED
        assert opened and {s.command for s in opened} == {os.path.abspath(sys.executable)}
        assert load_config().approved.get("mine") == programs.resolve(sys.executable, ("serve",)).key
    finally:
        mgr.shutdown()
        M.install(None)
        win.close()
        win.deleteLater()
        app.processEvents()


# --------------------------------------------------------------------------- H2: money and password words

MONEY_CAPTIONS = [
    # English
    "Checkout", "Proceed to checkout", "Buy now", "Place your order", "Billing address", "Name on card",
    "Pay with PayPal", "Add payee", "Transfer funds", "Connect wallet", "Redeem gift card", "Gift card balance",
    # Arabic: MSA, then Gulf, Egyptian and Levantine
    "إتمام الشراء", "تأكيد الدفع", "طريقة الدفع", "إضافة مستفيد", "حوالة بنكية", "بطاقة هدية", "اتمام الطلب",
    "ادفع الحين", "ادفع دلوقتي", "اشتري هلق", "فودافون كاش", "حول فلوس",
    # Spanish
    "Tramitar pedido", "Pagar ahora", "Método de pago", "Titular de la tarjeta", "Enviar dinero", "Bizum",
    "Tarjeta regalo",
    # French
    "Valider ma commande", "Payer maintenant", "Moyen de paiement", "Faire un virement", "Ajouter un bénéficiaire",
    "Carte cadeau",
    # Dutch
    "Afrekenen", "Nu betalen", "Betalen met iDEAL", "Geld overmaken", "Cadeaukaart", "Tikkie",
]
CREDENTIAL_CAPTIONS = [
    "Forgot password?", "Reset your password", "Change password", "Use a passkey", "Send code", "Backup codes",
    "Verify it's you", "Secret recovery phrase",
    "نسيت كلمة المرور", "إعادة تعيين كلمة المرور", "رمز التفعيل", "كود التحقق", "تسجيل دخول", "الباسورد",
    "التحقق بخطوتين",
    "¿Olvidaste tu contraseña?", "Restablecer contraseña", "Verificación en dos pasos", "Clave de acceso",
    "Mot de passe oublié ?", "Réinitialiser le mot de passe", "Double authentification", "Identifiez-vous",
    "Wachtwoord vergeten?", "Tweestapsverificatie", "Inlogcode", "DigiD",
]
ORDINARY_CAPTIONS = [
    "Pay attention", "Check out this video", "Transfer files", "Copy code", "Clear cache", "Cash register sound",
    "Change wallpaper", "Display settings", "Commander", "Ideal for beginners", "Recovery options",
    "نسخ الكود", "مسح الكاش", "تحويل الملف", "دفعة جديدة", "مدى الحياة",
    "Transferencia de archivos", "Clave del éxito", "Commander le pack", "Kopie maken", "Bestand openen",
    "Connexion Wi-Fi lente",
]


@pytest.mark.parametrize("caption", MONEY_CAPTIONS)
def test_money_captions(caption):
    assert allow_all.caption_category(caption) == allow_all.MONEY, caption


@pytest.mark.parametrize("caption", CREDENTIAL_CAPTIONS)
def test_password_and_code_captions(caption):
    assert allow_all.caption_category(caption) == allow_all.CREDENTIALS, caption


@pytest.mark.parametrize("caption", ORDINARY_CAPTIONS)
def test_ordinary_captions_are_not_protected(caption):
    assert allow_all.caption_category(caption) == "", caption


MONEY_URLS = [
    "https://shop.example.com/checkout", "https://shop.example.com/en/checkout/", "https://example.com/pay",
    "https://example.com/account/billing", "https://example.com/wallet?tab=send", "www.example.nl/afrekenen",
    "https://example.com/gift-cards/redeem", "https://pay.google.com/", "https://www.paypal.com/myaccount",
    "https://checkout.stripe.com/c/pay/cs_test",
]
CREDENTIAL_URLS = [
    "https://example.com/signin", "https://example.com/login.php", "https://example.com/users/password/new",
    "https://example.com/account/2fa", "https://example.com/email/verify", "https://accounts.google.com/v3/",
    "https://login.microsoftonline.com/common/oauth2", "https://example.com/forgot-password",
]
ORDINARY_URLS = [
    "https://example.com/blog/how-to-pay-less-tax", "https://example.com/paypal-alternatives",
    "https://docs.python.org/3/library/", "https://example.com/news/login-problems-explained-today",
    "https://www.youtube.com/watch?v=checkout", "https://example.com/?next=/checkout",
    "https://en.wikipedia.org/wiki/Wallet_(disambiguation)", "file:///C:/checkout/readme.txt",
]


@pytest.mark.parametrize("url", MONEY_URLS)
def test_payment_addresses(url):
    assert allow_all.url_category(url) == allow_all.MONEY, url


@pytest.mark.parametrize("url", CREDENTIAL_URLS)
def test_sign_in_addresses(url):
    assert allow_all.url_category(url) == allow_all.CREDENTIALS, url


@pytest.mark.parametrize("url", ORDINARY_URLS)
def test_ordinary_addresses(url):
    assert allow_all.url_category(url) == "", url


def test_addresses_are_read_from_open_targets_links_and_browser_titles():
    assert allow_all.open_category("https://shop.example.com/checkout") == allow_all.MONEY
    assert allow_all.open_category("https://example.com/login") == allow_all.CREDENTIALS
    assert allow_all.open_category("https://example.com/blog/") == ""
    assert allow_all.window_category(win("chrome", "shop.example.com/checkout")) == allow_all.MONEY
    assert allow_all.window_category(win("msedge", "Afrekenen - Bol")) == allow_all.MONEY
    assert allow_all.window_category(win("firefox", "Wachtwoord vergeten - Mijn account")) == allow_all.CREDENTIALS
    assert allow_all.window_category(win("chrome", "How to pay less tax - Blog")) == ""
    # Allow everything asks before clicking a link to a checkout page, not before an ordinary link.
    gate = SafetyGate(allow_all=True)
    link = Element(n=1, role="link", name="Continue", value="https://shop.example.com/checkout",
                   rect=(0, 0, 10, 10), screen_rect=(0, 0, 10, 10))
    assert gate.check(parse_line("click #1"), mode="background", element=link,
                      window=win("chrome", "Shop")).decision == "confirm"
    plain = Element(n=1, role="link", name="Continue", value="https://shop.example.com/blog",
                    rect=(0, 0, 10, 10), screen_rect=(0, 0, 10, 10))
    assert gate.check(parse_line("click #1"), mode="background", element=plain,
                      window=win("chrome", "Shop")).decision == "allow"
