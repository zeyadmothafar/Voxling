"""A Voxling subscriber never sees which models or companies Voxling uses (core.branding).

For a subscriber (a Voxling key saved) the AI is only "Voxling": Settings, the spending dashboard and its CSV,
History, notices, the tray, onboarding and the doctor name no service and no model, the voices have neutral
names, and the live and typed prompts tell the model not to name itself. Someone with their own key sees all
of it as before. Offscreen only; windows are rendered to images, never shown.
"""
from __future__ import annotations

import csv
import io
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxling.core import branding, spending, spending_report as R, subscription as S
from voxling.core.config import Settings
from voxling.win.credentials import MemorySecretStore

# The names a subscriber must never read: services, companies, model families and ids, and the voices'
# own names (Google's and OpenAI's prebuilt voices).
VOICE_NAMES = ("Zephyr", "Puck", "Charon", "Kore", "Fenrir", "Leda", "Orus", "Aoede", "Callirrhoe", "Autonoe",
               "Enceladus", "Iapetus", "Umbriel", "Algieba", "Despina", "Erinome", "Algenib", "Rasalgethi",
               "Laomedeia", "Achernar", "Alnilam", "Schedar", "Gacrux", "Pulcherrima", "Achird", "Zubenelgenubi",
               "Vindemiatrix", "Sadachbia", "Sadaltager", "Sulafat", "Marin", "Cedar", "Alloy", "Ballad", "Coral",
               "Shimmer", "Verse", "Nova", "Onyx", "Fable")
VOICES = re.compile(r"\b(?:" + "|".join(VOICE_NAMES) + r")\b")
# The same names in Arabic script, as a translator might have written them.
ARABIC_NAMES = re.compile(r"جوجل|غوغل|جيميني|جيمناي|أوبن ?إيه ?آي|أوبن ?ايه ?اي|كلود|أنثروبيك|جروك")


def vendor_hits(texts) -> list[str]:
    return [t for t in texts if t and (branding.names_vendor(t) or VOICES.search(t) or ARABIC_NAMES.search(t))]


def at(y, mo, d, h=12, mi=0, s=0) -> float:
    return time.mktime((y, mo, d, h, mi, s, 0, 0, -1))


NOW = at(2026, 12, 20, 15)


def status(**kw) -> S.SubscriptionStatus:
    base = dict(plan="Everyday", used_share=0.62, resets_on=__import__("datetime").date(2027, 1, 1), can_manage=True)
    base.update(kw)
    return S.SubscriptionStatus(**base)


@pytest.fixture
def folder(tmp_path):
    R.month_cache().clear()
    return tmp_path / "spending"


@pytest.fixture
def sample(folder):
    clock = lambda: at(2026, 12, 2, 9)  # noqa: E731
    book = spending.Ledger(folder, clock=clock)
    a = at(2026, 12, 2, 9)
    for _ in range(3):
        book.record("conversation", "gemini-live:gemini-4-live", 0.20, conversation=a)
    book.record("image", "gemini:gemini-nano-banana-3", 0.04, conversation=a)
    book.record("check", "google:gemini-decision-2", 0.01, conversation=a)
    book.record("task", "openai:gpt-6-mini", 0.10)
    return book


@pytest.fixture
def ui(folder):
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    if app.platformName() != "offscreen":
        pytest.skip("these tests open windows; they only run on Qt's offscreen platform")
    from voxling.ui import i18n
    from voxling.ui.bridge import AppContext, Bridge

    made: list = []

    def make(*, subscriber: bool, lang: str = "en", theme: str = "light", st: S.SubscriptionStatus | None = None,
             keys: dict | None = None, **settings_kw):
        i18n.set_language(lang)
        settings = Settings(theme=theme, onboarded=True, disclosure_accepted=True, motion="off", **settings_kw)
        secrets = MemorySecretStore(dict(keys if keys is not None else {"gemini": "AIza-own"}))
        if subscriber:
            secrets.set(S.KEY_NAME, "vx-test-key")
        sub = S.use_source(S.FixedSource(st if st is not None else status()))
        sub.refresh(secrets, wait=True)
        return AppContext(settings=settings, secrets=secrets, bridge=Bridge()), sub

    yield SimpleNamespace(app=app, make=make, keep=made.append)
    for w in made:
        w.close()
        w.deleteLater()
    app.processEvents()
    i18n.set_language("en")
    S.use_source(None)


def visible_texts(root) -> list[str]:
    """Every text a person can read in ``root``: labels, buttons, tooltips, list items and segmented choices."""
    from PySide6.QtWidgets import QAbstractButton, QComboBox, QLabel, QLineEdit, QWidget

    out: list[str] = []
    for w in root.findChildren(QWidget):
        if not w.isVisibleTo(root):
            continue
        if isinstance(w, QLabel):
            out.append(w.text())
        elif isinstance(w, QAbstractButton):
            out.append(w.text())
        elif isinstance(w, QComboBox):
            out += [w.itemText(i) for i in range(w.count())]
        elif isinstance(w, QLineEdit):
            out.append(w.placeholderText())
        options = getattr(w, "_options", None)
        if isinstance(options, list) and options and isinstance(options[0], tuple):
            out += [str(label) for _v, label in options]
        out += [w.toolTip(), w.accessibleName(), w.accessibleDescription()]
    return [t for t in out if t]


def settings_window(ui, ctx):
    from voxling.ui.settings import SettingsWindow

    win = SettingsWindow(ctx)
    ui.keep(win)
    return win


def page_texts(win, key: str) -> list[str]:
    from voxling.ui.settings import PAGES

    win.open_page(key)
    win.refresh()
    page = win.stack.widget([k for k, _ in PAGES].index(key))
    return visible_texts(page)


# Pages of Settings; Connections lists the user's own AI apps by name (they are theirs, not Voxling's engine).
SETTINGS_PAGES = ("conversation", "models", "spending", "voice", "shortcuts", "safety", "apps", "workflows",
                  "privacy", "general", "advanced", "about")


# --------------------------------------------------------------------------- the helper


def test_one_helper_decides_who_is_a_subscriber():
    own = MemorySecretStore({"gemini": "AIza"})
    sub = MemorySecretStore({"voxling": "vx-1"})
    assert not branding.is_subscriber(own) and branding.is_subscriber(sub)
    assert not branding.is_subscriber(None)
    assert branding.is_subscriber(SimpleNamespace(secrets=sub)) and not branding.is_subscriber(SimpleNamespace(secrets=own))
    assert branding.public_name("gemini", "gemini-4-live", subscriber=True) == "Voxling"
    assert branding.public_name("gemini", subscriber=False) == "Google (Gemini)"  # the catalogue's own label
    assert branding.public_name("openai", "gpt-6", subscriber=False) == "OpenAI (GPT) · gpt-6"


def test_names_of_services_and_models_are_found_but_the_users_apps_are_not():
    for text in ("Google did not accept the Gemini key.", "gemini-4-live", "OpenAI Realtime", "claude-opus-5-5",
                 "whisper-large-v3-turbo", "openai:gpt-6", "Groq voices", "Anthropic", "Ollama"):
        assert branding.names_vendor(text), text
    for text in ("Open Google Drive", "Google Chrome", "Voxling's service", "Your plan", "Gmail and YouTube"):
        assert not branding.names_vendor(text), text


@pytest.mark.parametrize("message, hint", [
    ("Google did not accept the Gemini key.", "Check the Gemini key in Settings > Your key."),
    ("You have used up your Google quota for now.", "Wait a while, or check your plan and billing in Google AI Studio."),
    ("Your OpenAI account is out of credit.", "Check your plan and billing on the OpenAI platform."),
    ("Google did not accept the voice or language setting.", "Pick another voice or language for live conversations in Settings."),
    ("The connection to OpenAI dropped.", "Check your internet connection and try again."),
    ("Google did not answer in time.", "Check your internet connection and try again."),
    ("Google ended the conversation.", "Start the conversation again."),
    ("Claude declined this request. Nothing more was done.", ""),
    ("Groq did not answer.", ""),
    ('Google does not have the model "gemini-9".', "Pick another model in Settings > Your key."),
    ("No Google (Gemini) key is saved.", "Open Settings > Your key and paste your Gemini key."),
    ("Google's decision model needs a Gemini key.", "Open Settings > Your key and paste your Gemini key."),
])
def test_a_subscribers_notices_say_it_in_voxlings_words(message, hint):
    shown, shown_hint = branding.neutral_notice(message, hint)
    assert not vendor_hits([shown, shown_hint]), (shown, shown_hint)
    assert shown and shown != message


def test_the_kinds_of_problems_keep_their_meaning():
    assert branding.neutral_notice("Google did not accept the Gemini key.", "")[0] == branding.KEY[0]
    assert branding.neutral_notice("You have used up your Google quota for now.", "")[0] == branding.ALLOWANCE[0]
    assert branding.neutral_notice("The connection to Google was lost.", "")[0] == branding.NETWORK[0]
    assert branding.neutral_notice("Google did not accept the voice or language setting.", "")[0] == branding.VOICE[0]
    # A notice that names nothing stays as it is, also its hint.
    assert branding.neutral_notice("Voxling now works this way: Practice.", "") == ("Voxling now works this way: Practice.", "")
    assert branding.neutral_notice("The file was saved.", "Open History.") == ("The file was saved.", "Open History.")
    # A hint that sends the user to a model they don't pick gets the message's own kind of hint.
    assert branding.neutral_notice("The screen check failed.", "Pick another live model in Settings > Your key.") == \
        ("The screen check failed.", branding.TROUBLE[1])


def test_the_doctors_words_lose_every_model_and_service():
    line = "through gemini:gemini-4-flash, hearing with Groq (whisper-large-v3-turbo); slower than Gemini Live or OpenAI Realtime"
    out = branding.scrub_names(line)
    assert not branding.names_vendor(out) and "Voxling" in out


# --------------------------------------------------------------------------- prompts


def test_the_live_prompt_tells_a_subscribers_model_it_is_voxling():
    from voxling.brain.live.prompt import system_instruction
    from voxling.brain.prompt import IDENTITY_RULE

    sub = system_instruction("background", "en", subscriber=True)
    own = system_instruction("background", "en")
    assert IDENTITY_RULE in sub and IDENTITY_RULE not in own
    assert own == system_instruction("background", "en", subscriber=False)
    assert sub == own + IDENTITY_RULE + "\n"
    assert "Voxling's own assistant" in IDENTITY_RULE and "Never name" in IDENTITY_RULE
    assert "which model or AI you are" in IDENTITY_RULE and "searched the web" in IDENTITY_RULE
    assert "Claude Code" in IDENTITY_RULE  # the user's own apps keep their names


def test_the_typed_planners_prompt_has_the_same_rule():
    from voxling.brain.prompt import IDENTITY_RULE, system_prompt

    own = system_prompt("background", "pixels", "grammar")
    assert own == system_prompt("background", "pixels", "grammar", subscriber=False)
    assert IDENTITY_RULE not in own
    assert system_prompt("background", "pixels", "grammar", subscriber=True) == own + IDENTITY_RULE + "\n"


def test_the_cascade_engine_gets_the_same_instruction():
    """The cascade engine (the user's own chat model holding a conversation) is handed the session's system
    instruction as it is: the rule reaches it too."""
    from voxling.brain.live import cascade
    from voxling.brain.live.prompt import system_instruction
    from voxling.brain.prompt import IDENTITY_RULE

    instruction = system_instruction("background", "en", subscriber=True)
    backend = cascade.CascadeBackend.__new__(cascade.CascadeBackend)
    backend._system = ""
    tool_protocol = cascade.tool_protocol
    backend._system = (instruction or "") + "\n" + tool_protocol(())
    assert IDENTITY_RULE in backend._system


def test_the_session_and_the_planner_pass_the_subscription_on():
    src = Path(__file__).resolve().parents[1] / "src" / "voxling" / "brain"
    session = (src / "live" / "session.py").read_text(encoding="utf-8")
    loop = (src / "loop.py").read_text(encoding="utf-8")
    assert "subscriber=is_subscriber(d.secrets)" in session
    assert "subscriber=is_subscriber(self.d.secrets)" in loop


# --------------------------------------------------------------------------- Settings


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_no_settings_page_names_a_service_for_a_subscriber(ui, lang):
    ctx, _sub = ui.make(subscriber=True, lang=lang)
    win = settings_window(ui, ctx)
    for key in SETTINGS_PAGES:
        hits = vendor_hits(page_texts(win, key))
        assert not hits, (key, hits)


def test_a_subscribers_your_key_page_shows_the_plan_and_the_voxling_key(ui):
    from voxling.ui import widgets as W

    ctx, _sub = ui.make(subscriber=True)
    win = settings_window(ui, ctx)
    win.open_page("models")
    assert win.plan_name.text() == "Everyday"
    assert win.manage_plan.isEnabled() and win.manage_plan.text() == "Manage subscription"
    assert not win.provider_row.isVisibleTo(win.stack.currentWidget())
    assert not any(w.isVisibleTo(win.stack.currentWidget()) for w in win.tune_card)
    assert win.key.info is W.VOXLING_KEY and win.key.has_saved()
    assert not win.key.test.isVisibleTo(win), "Voxling's service checks the key, not a test call"
    assert win.key_row.title_label.text() == "Voxling key"
    lead = win.models_lead.text()
    assert "Voxling subscription covers" in lead and "does not look facts up on the web by itself" in lead


def test_a_subscribers_voices_have_numbers_and_the_same_ids(ui):
    from voxling.ui.settings import LIVE_VOICES

    ctx, _sub = ui.make(subscriber=True, live_voice="Kore")
    win = settings_window(ui, ctx)
    combo = win.live_voice
    items = [(combo.itemData(i), combo.itemText(i)) for i in range(combo.count())]
    assert items[0] == ("", "Default (Voxling chooses)")
    assert [v for v, _t in items[1:]] == [name for name, _c in LIVE_VOICES], "the same voice ids, in the same order"
    assert items[1][1] == "Voice 1: Bright" and combo.currentText() == "Voice 4: Firm"
    assert win.live_voice_row.description_label.text() == "The voice Voxling talks with in a conversation."
    assert not any(w.isVisibleTo(win) for w in win.talk_card), "Voxling holds every conversation: no choice of engine"


def test_removing_the_voxling_key_brings_the_services_back(ui):
    ctx, _sub = ui.make(subscriber=True)
    win = settings_window(ui, ctx)
    win.open_page("models")
    win.key.remove_saved()
    assert not branding.is_subscriber(ctx)
    page = win.stack.currentWidget()
    assert win.provider_row.isVisibleTo(page) and not any(w.isVisibleTo(page) for w in win.plan_card)
    assert win.key.info is not None and win.key.info.id == "gemini"


def test_an_own_key_user_still_sees_every_service_and_model(ui):
    """Own-key behaviour is unchanged: the services, the model pickers, the Google voice and its names."""
    ctx, _sub = ui.make(subscriber=False, live_voice="Kore")
    win = settings_window(ui, ctx)
    models = page_texts(win, "models")
    assert "Google (recommended)" in models and "For experts" in models
    assert any("One Gemini or OpenAI key covers it all" in t for t in models)
    assert not any(w.isVisibleTo(win.stack.currentWidget()) for w in win.plan_card)
    conv = page_texts(win, "conversation")
    assert "The Google voice Voxling talks with in a conversation." in conv
    assert "Kore: firm" in conv and "Default (Google chooses)" in conv
    assert any("Voxling asks Google Search" in t for t in conv)
    assert "Who holds conversations" in conv
    advanced = page_texts(win, "advanced")
    assert "Decision model" in advanced and "Google Decisions API" in advanced
    voice = page_texts(win, "voice")
    assert any("Google" in t or "Gemini" in t for t in voice)
    about = page_texts(win, "about")
    assert any("the service whose key you added" in t for t in about)
    spend = page_texts(win, "spending")
    assert any("at the AI service you chose" in t for t in spend)
    privacy = page_texts(win, "privacy")
    assert any("(Google, unless you pick another)" in t for t in privacy)


# --------------------------------------------------------------------------- spending


def spending_window(ui, ctx, sub, folder):
    from voxling.ui.spending_window import SpendingWindow

    win = SpendingWindow(ctx, folder=folder, clock=lambda: NOW, subscription=sub)
    ui.keep(win)
    win.reload()
    return win


def test_the_dashboard_has_no_service_section_for_a_subscriber(ui, sample, folder):
    ctx, sub = ui.make(subscriber=True)
    win = spending_window(ui, ctx, sub, folder)
    assert not win.models_box.isVisibleTo(win)
    assert win.kinds_box.isVisibleTo(win), "the shares by kind stay"
    assert not vendor_hits(visible_texts(win))


def test_the_dashboard_keeps_its_service_section_for_an_own_key(ui, sample, folder):
    ctx, sub = ui.make(subscriber=False)
    win = spending_window(ui, ctx, sub, folder)
    assert win.models_box.isVisibleTo(win)
    rows = " ".join(" ".join(r[:2]) for r in win.models.rows)
    assert "Google" in rows and "gemini-4-live" in rows


def test_a_subscribers_csv_has_no_service_model_or_dollar_column(ui, sample, folder):
    ctx, sub = ui.make(subscriber=True)
    win = spending_window(ui, ctx, sub, folder)
    text = win.csv_for_view()
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0] == ["Date", "Time of day", "What", "Share of allowance (%)", "Words in (tokens)",
                       "Words out (tokens)", "Conversation started"]
    assert "Model" not in rows[0] and "Service" not in rows[0] and "Estimated cost (US dollars)" not in rows[0]
    assert len(rows) == 1 + 6 and all(len(r) == 7 for r in rows)
    assert not branding.names_vendor(text)
    assert all(float(r[3]) > 0 for r in rows[1:]), "each call as a share of the allowance"
    target = folder.parent / "export.csv"
    win._export_to = lambda _name: str(target)
    win._export()
    saved = target.read_text(encoding="utf-8-sig")
    assert saved.splitlines()[0].startswith("Date,Time of day,What,Share of allowance") and not branding.names_vendor(saved)


def test_an_own_key_csv_is_as_before(ui, sample, folder):
    ctx, sub = ui.make(subscriber=False)
    win = spending_window(ui, ctx, sub, folder)
    rows = list(csv.reader(io.StringIO(win.csv_for_view())))
    assert rows[0][3:5] == ["Service", "Model"] and "gemini-4-live" in {r[4] for r in rows[1:]}


# --------------------------------------------------------------------------- notices, the tray and History


@pytest.mark.parametrize("who", ["subscriber", "own"])
def test_panel_notices(ui, who):
    from voxling.ui.panel import Panel

    ctx, _sub = ui.make(subscriber=who == "subscriber")
    panel = Panel(ctx)
    ui.keep(panel)
    notice = panel.add_notice("error", "Google did not accept the Gemini key.",
                              "Check the Gemini key in Settings > Your key.")
    texts = [notice.message_label.text(), notice.hint_label.text()]
    if who == "subscriber":
        assert not vendor_hits(texts)
        assert texts == list(branding.KEY)
        assert notice.action.text() == "Open Settings > Your key", "the hint still opens the page"
    else:
        assert texts == ["Google did not accept the Gemini key.", "Check the Gemini key in Settings > Your key."]


def test_a_subscriber_without_a_google_key_is_not_asked_for_one(ui):
    from voxling.ui.panel import Panel

    ctx, _sub = ui.make(subscriber=True, keys={})
    panel = Panel(ctx)
    ui.keep(panel)
    panel._refresh_setup_notice()
    assert panel._setup_kind == "" and not vendor_hits(visible_texts(panel))
    own, _ = ui.make(subscriber=False, keys={})
    other = Panel(own)
    ui.keep(other)
    other._refresh_setup_notice()
    assert other._setup_kind == "key:gemini"


def test_the_panels_task_card_says_a_failure_plainly(ui):
    from voxling.ui.panel import Panel

    ctx, _sub = ui.make(subscriber=True)
    panel = Panel(ctx)
    ui.keep(panel)
    panel.task_card.set_task({"id": "t1", "title": "Sum the column", "state": "error",
                              "summary": "Google refused the request (400): bad",
                              "steps": [{"text": "Look at the screen", "state": "failed",
                                         "detail": "OpenAI did not answer (ReadTimeout)."}]})
    panel.task_card.show()
    texts = visible_texts(panel.task_card)
    assert any("Voxling" in t for t in texts) and not vendor_hits(texts), texts
    own, _ = ui.make(subscriber=False)
    plain = Panel(own)
    ui.keep(plain)
    plain.task_card.set_task({"id": "t1", "title": "x", "state": "error", "summary": "Google refused the request (400): bad",
                              "steps": []})
    assert plain.task_card.summary.text() == "Google refused the request (400): bad"


def test_the_tray_toast_names_no_service_for_a_subscriber(ui):
    from voxling.ui.tray import Tray

    ctx, _sub = ui.make(subscriber=True)
    tray = Tray.__new__(Tray)
    tray.ctx, tray.panel, tray.icon, tray.toasts = ctx, None, None, []
    tray._error, tray._last_toast, tray._last_toast_kind = False, 0.0, ""
    tray._refresh_state = lambda: None
    tray._on_notice("error", "You have used up your Google quota for now.",
                    "Wait a while, or check your plan and billing in Google AI Studio.")
    assert tray.toasts and not vendor_hits([tray.toasts[-1][2]])


def test_history_steps_and_errors_name_no_service_for_a_subscriber():
    from voxling.ui.history import steps_from_rows

    rows = [{"kind": "start", "t": 1.0, "title": "x"},
            {"kind": "step", "t": 2.0, "text": "Look", "state": "failed", "error": "Google refused the request (400): bad"},
            {"kind": "error", "t": 3.0, "text": "You have used up your OpenAI quota for now."}]
    sub = steps_from_rows(rows, subscriber=True)
    assert not vendor_hits([s["text"] for s in sub] + [s["detail"] for s in sub])
    own = steps_from_rows(rows)
    assert own[0]["detail"] == "Google refused the request (400): bad"


def test_the_history_window_shows_a_subscribers_failed_run_plainly(ui, tmp_path):
    from voxling.ui.history import HistoryWindow

    ctx, _sub = ui.make(subscriber=True)
    win = HistoryWindow(ctx)
    ui.keep(win)
    run = SimpleNamespace(path=str(tmp_path / "none.jsonl"), title="Sum the column", state="error", checked=False,
                          started=time.time(), mode="background", duration_s=3.0, steps=1,
                          summary="Google did not answer in time.")
    win._show_run(run)
    assert not vendor_hits([win.summary.text()])


# --------------------------------------------------------------------------- onboarding


def onboarding(ui, ctx):
    from voxling.ui.onboarding import MODEL_STEP, Onboarding

    win = Onboarding(ctx)
    ui.keep(win)
    win.go_to(MODEL_STEP, allow=True)
    return win


def test_a_subscriber_sees_only_the_voxling_key_in_setup(ui):
    from voxling.ui import widgets as W

    ctx, _sub = ui.make(subscriber=True, keys={})
    win = onboarding(ui, ctx)
    assert win.voxling_mode() and win.key.info is W.VOXLING_KEY
    page = win.model_page
    texts = visible_texts(page) + visible_texts(win.footer_links)
    assert not vendor_hits(texts), vendor_hits(texts)
    assert page.inner.title_label.text() == "Connect your Voxling subscription"
    assert not win.others.isVisibleTo(win) and not win.google_steps.isVisibleTo(win)
    assert win.can_advance()
    disclosure = vendor_hits(win.disclosure_labels)
    assert not disclosure


def test_pasting_a_voxling_key_in_setup_makes_a_subscriber(ui):
    ctx, _sub = ui.make(subscriber=False, keys={})
    win = onboarding(ui, ctx)
    assert not win.voxling_mode()
    assert win.model_page.inner.title_label.text() == "Connect Voxling to Google", "own-key setup as before"
    win.voxling_link.click()
    assert win.voxling_mode() and not win.can_advance()
    assert not vendor_hits(visible_texts(win.model_page))
    win.key.edit.setText("vx-from-the-email")
    assert win.can_advance()
    win.go_next()
    assert ctx.secrets.get(S.KEY_NAME) == "vx-from-the-email" and branding.is_subscriber(ctx)
    assert not ctx.secrets.get("gemini")


def test_enter_in_the_voxling_key_asks_only_voxlings_service(ui):
    ctx, _sub = ui.make(subscriber=False, keys={})
    win = onboarding(ui, ctx)
    win.use_voxling_key(True)
    asked: list = []
    ctx.bridge.keyCheckRequested.connect(lambda *a: asked.append(a))
    win.key.edit.setText("vx-2")
    win.key._on_test()
    assert asked == [("voxling", "", "vx-2")] and not ctx.secrets.get(S.KEY_NAME), "saved once the service knows it"
    ctx.bridge.keyCheckResult.emit("voxling", True, "It works. Your plan is Plus.")
    assert ctx.secrets.get(S.KEY_NAME) == "vx-2" and win.key.result.text.text() == "It works. Your plan is Plus."
    win.use_voxling_key(False)
    assert win.key.info is not None and win.key.info.id == "gemini"


# --------------------------------------------------------------------------- the doctor


def test_the_doctor_names_no_service_for_a_subscriber(capsys):
    from voxling import doctor

    r = doctor._Report()
    r.subscriber = True
    r.ok("Live conversation", "gemini-4-live with your Google Gemini key")
    r.fail("Service and key", "no key saved for Google Gemini", doctor.key_fix("gemini"))
    r.warn("Speech to text", "Groq's whisper-large-v3-turbo", "Paste your key at https://aistudio.google.com/apikey")
    out = capsys.readouterr().out
    assert not branding.names_vendor(out) and "google.com" not in out, out
    assert doctor.SUBSCRIBER_FIX in out
    own = doctor._Report()
    own.ok("Live conversation", "gemini-4-live with your Google Gemini key")
    assert "gemini-4-live with your Google Gemini key" in capsys.readouterr().out


# --------------------------------------------------------------------------- renders (offscreen, never on screen)


def render_dir(tmp_path: Path) -> Path:
    out = Path(os.environ.get("VOXLING_RENDER_DIR") or tmp_path)
    out.mkdir(parents=True, exist_ok=True)
    return out


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_subscriber_renders(ui, sample, folder, lang, tmp_path):
    from voxling.ui import widgets as W

    out = render_dir(tmp_path)
    theme = "dark" if lang == "ar" else "light"
    spending.use_ledger(spending.Ledger(folder, clock=lambda: NOW))
    ctx, sub = ui.make(subscriber=True, lang=lang, theme=theme)
    win = settings_window(ui, ctx)
    for key in ("models", "conversation", "voice", "spending", "about"):
        win.open_page(key)
        W.settle_layouts(win)
        image = W.render(win, 1.0).toImage()
        assert not image.isNull()
        image.save(str(out / f"subscriber-settings-{key}-{lang}.png"))
    dash = spending_window(ui, ctx, sub, folder)
    dash.set_pane_size(780, 1500)
    W.settle_layouts(dash)
    dash_image = W.render(dash, 1.0).toImage()
    assert not dash_image.isNull()
    dash_image.save(str(out / f"subscriber-spending-{lang}.png"))
    setup_ctx, _ = ui.make(subscriber=True, lang=lang, theme=theme, keys={})
    setup = onboarding(ui, setup_ctx)
    W.settle_layouts(setup)
    setup_image = W.render(setup, 1.0).toImage()
    assert not setup_image.isNull()
    setup_image.save(str(out / f"subscriber-setup-key-{lang}.png"))
