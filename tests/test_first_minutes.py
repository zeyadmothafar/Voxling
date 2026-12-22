"""The first minutes with Voxling: the key step when a key is new, free or refused, and the Ask
panel on a screen that is too low for all of it.

Everything runs on Qt's offscreen platform against a temporary VOXLING_HOME and an in-memory
secret store. No service is called: Google's answers are made up, and so is every key.
"""
from __future__ import annotations

import asyncio
import json
import time
from io import BytesIO

import httpx
import pytest
from PIL import Image
from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from voxling.brain import computer_use as CU
from voxling.core.config import Settings
from voxling.core.redact import scrub
from voxling.core.types import ProviderError, Usage
from voxling.ui import first_run as FR
from voxling.ui import i18n, motion
from voxling.ui import panel as P
from voxling.ui import shell_live as L
from voxling.ui import widgets as W
from voxling.ui.bridge import AppContext, Bridge
from voxling.ui.onboarding import MODEL_STEP, VOICE_STEP, Onboarding
from voxling.ui.settings import SettingsWindow
from voxling.voice import stt

NEW_KEY = "AQ." + "example-not-a-real-key-" + "0" * 24
OLD_KEY = "AIza" + "S" * 35
# What the controller's key check says (English): 401 comes with a reason, a wrong standard key (400) without.
SAID_401 = "Google rejected the key (Request had invalid authentication credentials). The key was rejected. " \
           "Check it in Settings > Your key."
SAID_400 = "Google rejected the key. The key was rejected. Check it in Settings > Your key."
LANGS = ("en", "ar", "es", "fr", "nl")


class MemSecrets:
    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def get(self, name: str):
        return self.items.get(name)

    def set(self, name: str, value: str) -> None:
        self.items[name] = value

    def delete(self, name: str) -> None:
        self.items.pop(name, None)


@pytest.fixture(scope="session")
def app():
    qapp = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    if qapp.platformName() != "offscreen":
        pytest.skip("these tests open windows; they only run on Qt's offscreen platform")
    return qapp


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    monkeypatch.setattr(W, "open_url", lambda url: True)
    monkeypatch.setattr(W, "mic_status_safe", lambda: (True, "Microphone: Test microphone"))
    monkeypatch.setattr(W, "list_voices_safe", lambda: [])
    monkeypatch.setattr(motion, "_system_animations", lambda: False)
    monkeypatch.setattr(motion, "_preference", "system")
    monkeypatch.setattr(i18n, "system_language", lambda: "en")
    monkeypatch.delenv(i18n.PSEUDO_ENV, raising=False)
    i18n.set_language("en")
    yield
    i18n.set_language("en")


_CLOSED: list = []  # never deleted: see tests/test_ui_onboarding.py


@pytest.fixture
def keep(app):
    made: list = []
    yield lambda w: made.append(w) or w
    for w in made:
        w.close()
        w.hide()
        _CLOSED.append(w)
    app.processEvents()


def wait_ms(ms: int) -> None:
    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        QApplication.instance().processEvents()
        time.sleep(0.002)


def make_ctx(**settings) -> AppContext:
    return AppContext(Settings(theme="light", **settings), MemSecrets(), Bridge())


# --------------------------------------------------------------------------- both kinds of Google key


@pytest.mark.parametrize("vendor,key,message,may", [
    ("gemini", NEW_KEY, SAID_401, True),
    ("gemini", NEW_KEY, SAID_400, True),
    ("gemini", OLD_KEY, SAID_401, True),  # any key that Google does not know yet
    ("gemini", OLD_KEY, SAID_400, False),  # a mistyped standard key
    ("gemini", NEW_KEY, "Google rejected the key (API key not valid). The key was rejected.", False),
    ("gemini", NEW_KEY, "Google rejected the key (Your API key was reported as leaked). The key was rejected.", False),
    ("gemini", NEW_KEY, "Google rejected the key (Permission denied). The key was rejected.", False),
    ("gemini", NEW_KEY, "Could not reach Google. Check your internet connection.", False),
    ("gemini", "", SAID_401, False),
    ("anthropic", "sk-ant-" + "0" * 30, "Anthropic rejected the key (invalid). The key was rejected.", False),
])
def test_only_a_key_google_may_still_be_switching_on_is_tried_again(vendor, key, message, may):
    assert FR.may_be_switching_on(vendor, key, message) is may


def test_the_new_kind_of_key_never_reaches_a_log():
    for text in (f"key {NEW_KEY} refused", f'{{"x-goog-api-key": "{NEW_KEY}"}}', f"({NEW_KEY}.part-two)"):
        for cleaned in (scrub(text), stt._scrub(text)):
            assert "not-a-real-key" not in cleaned and "part-two" not in cleaned
    for text in ("The FAQ. Everything else is below", "AQ. is short"):
        assert scrub(text) == text


@pytest.fixture
def at_key_step(app, keep):
    ctx = make_ctx()
    tests: list = []
    ctx.bridge.keyCheckRequested.connect(lambda *a: tests.append(a))
    ob = keep(Onboarding(ctx))
    ob.accept.setChecked(True)
    ob.go_to(MODEL_STEP)
    return ob, ctx, tests


def test_setup_waits_quietly_for_a_new_key_and_says_so(at_key_step, monkeypatch):
    ob, ctx, tests = at_key_step
    monkeypatch.setattr(FR, "SWITCH_ON_EVERY_MS", 5)
    ob.key.edit.setText(NEW_KEY)
    ob.key.test.click()
    assert len(tests) == 1
    ctx.bridge.keyCheckResult.emit("gemini", False, SAID_401)
    assert ob.key.waiting_for_key() and ob.key.is_testing()
    assert ob.key.result.state == "busy" and "still switching this key on" in ob.key.result.text.text()
    assert ob.key_help.isHidden() and not ob.key.edit.error, "nothing says that the key is wrong"
    for _ in range(50):  # 5 ms after the refusal, but a busy PC may take longer
        wait_ms(60)
        if len(tests) > 1:
            break
    assert len(tests) == 2 and tests[-1] == tests[0], "the same key is tested again without a click"
    ctx.bridge.keyCheckResult.emit("gemini", True, "Google is ready.")
    assert ob.key.result.state == "ok" and not ob.key.waiting_for_key()
    wait_ms(40)
    assert len(tests) == 2


def test_setup_gives_up_on_a_new_key_after_about_a_minute(at_key_step, monkeypatch):
    ob, ctx, tests = at_key_step
    assert 60 <= FR.SWITCH_ON_S <= 90
    ob.key.edit.setText(NEW_KEY)
    ob.key.test.click()
    ctx.bridge.keyCheckResult.emit("gemini", False, SAID_401)
    ob.key._waiting_since -= FR.SWITCH_ON_S
    ctx.bridge.keyCheckResult.emit("gemini", False, SAID_401)
    assert not ob.key.waiting_for_key() and not ob.key.is_testing()
    assert ob.key.result.state != "busy" and not ob.key_help.isHidden(), "now it says what to do"


def test_typing_another_key_ends_the_wait(at_key_step, monkeypatch):
    ob, ctx, tests = at_key_step
    monkeypatch.setattr(FR, "SWITCH_ON_EVERY_MS", 5)
    ob.key.edit.setText(NEW_KEY)
    ob.key.test.click()
    ctx.bridge.keyCheckResult.emit("gemini", False, SAID_401)
    ob.key.edit.setText(NEW_KEY + "1")
    assert not ob.key.waiting_for_key() and not ob.key.is_testing()
    wait_ms(40)
    assert len(tests) == 1


def test_settings_waits_for_a_new_key_too_also_once_it_is_saved(app, keep):
    ctx = make_ctx(onboarded=True, disclosure_accepted=True, provider="gemini:gemini-4-hydrogen")
    win = keep(SettingsWindow(ctx))
    win.key.edit.setText(NEW_KEY)
    assert win.key.save_typed()
    win.key.set_testing(True)
    ctx.bridge.keyCheckResult.emit("gemini", False, SAID_401)
    assert win.key.waiting_for_key() and win.key.result.state == "busy"
    win.key._saved_at -= 600  # a key saved long ago is not a new one
    win.key._stop_waiting()
    ctx.bridge.keyCheckResult.emit("gemini", False, SAID_401)
    assert not win.key.waiting_for_key() and win.key.result.state != "busy"


# --------------------------------------------------------------------------- what a free key means


@pytest.mark.parametrize("lang", LANGS)
def test_consent_and_the_key_step_say_what_a_free_key_means(app, keep, lang):
    i18n.set_language(lang)
    ob = keep(Onboarding(make_ctx(ui_language=lang)))
    assert len(ob.disclosure_labels) == 4 and "Google" in ob.disclosure_labels[1]
    assert " ".join(ob.disclosure_labels) == i18n.tr(W.DISCLOSURE_TEXT)
    ob.accept.setChecked(True)
    ob.go_to(MODEL_STEP)
    assert not ob.money_note.isHidden() and "Google" in ob.money_note.text()


def test_the_words_about_money_are_only_for_google(at_key_step):
    ob, _ctx, _tests = at_key_step
    ob.show_others(True)
    ob._on_provider("anthropic")
    assert ob.vendor() == "anthropic" and ob.money_note.isHidden()


# --------------------------------------------------------------------------- a refused key


def refuse(ob, ctx, message=SAID_400, key="wrong-example") -> None:
    ob.key.edit.setText(key)
    ob.key.test.click()
    ctx.bridge.keyCheckResult.emit("gemini", False, message)


def test_next_with_a_refused_key_asks_and_going_back_is_the_main_choice(at_key_step):
    ob, ctx, _tests = at_key_step
    ob.show()
    refuse(ob, ctx)
    ob.go_next()
    assert ob._index == MODEL_STEP
    assert ob.asking_no_key() and ob.nav.isHidden()
    assert ob.no_key_question.text() == "Continue without a working key?"
    assert ob.no_key_back.kind == "primary" and ob.no_key_go.kind == "secondary"
    wait_ms(30)
    assert ob.focusWidget() is ob.no_key_back
    # why it was refused stays in full view above the question
    area = ob.model_page
    top = ob.key_help.mapTo(area.viewport(), QPoint(0, 0)).y()
    assert top >= 0 and top + ob.key_help.height() <= area.viewport().height()
    ob.no_key_back.click()
    assert not ob.asking_no_key() and ob._index == MODEL_STEP and ob.key.typed_key() == "wrong-example"


def test_escape_answers_the_question_with_going_back(at_key_step):
    ob, ctx, _tests = at_key_step
    refuse(ob, ctx)
    ob.go_next()
    ob.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
    assert not ob.asking_no_key() and ob._index == MODEL_STEP


def test_continuing_anyway_goes_on_and_does_not_keep_the_refused_key(at_key_step):
    ob, ctx, _tests = at_key_step
    refuse(ob, ctx)
    ob.go_next()
    ob.no_key_go.click()
    assert ob._index == VOICE_STEP and not ob.asking_no_key()
    assert not ctx.secrets.get("gemini")


def test_no_question_when_the_key_was_not_refused(at_key_step):
    ob, ctx, _tests = at_key_step
    refuse(ob, ctx, message="Could not reach Google. Check your internet connection.", key=NEW_KEY)
    ob.go_next()
    assert ob._index == VOICE_STEP and ctx.secrets.get("gemini") == NEW_KEY


def test_a_key_that_is_still_being_switched_on_is_asked_about_and_kept(at_key_step):
    ob, ctx, _tests = at_key_step
    refuse(ob, ctx, message=SAID_401, key=NEW_KEY)
    ob.go_next()
    assert ob.asking_no_key()
    ob.no_key_go.click()
    assert ob._index == VOICE_STEP and ctx.secrets.get("gemini") == NEW_KEY
    assert not ob.key.waiting_for_key()


# --------------------------------------------------------------------------- a free key and screen work

ZERO = json.dumps({"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message":
                             "You exceeded your current quota. Quota exceeded for metric: "
                             "generate_content_free_tier_requests, limit: 0, model: gemini-4-hydrogen"}})
USED_UP = ZERO.replace("limit: 0", "limit: 20")


@pytest.mark.parametrize("status,body,free", [
    (429, ZERO, True),
    (429, USED_UP, False),  # the free use of today is gone: another message
    (429, "Resource has been exhausted", False),
    (403, "Computer use is not available on the free tier.", True),
    (400, "This tool is only available on the paid tier.", True),
    (400, "Billing is disabled for this project.", True),
    (401, "Request had invalid authentication credentials.", False),
    (403, "Your project has been denied access. It needs a paid plan and is not supported.", False),
    (400, "User location is not supported for the API use without a paid plan.", False),
    (400, "API key not valid. Please pass a valid API key.", False),
    (400, "Invalid value at tools[0]: unknown field.", False),
    (500, "free tier not available", False),
    (503, ZERO, False),
])
def test_only_an_answer_that_says_so_means_a_free_key(status, body, free):
    assert CU.free_key_refusal(status, body) is free


def picture() -> CU.Picture:
    buf = BytesIO()
    Image.new("RGB", (200, 100), "white").save(buf, "PNG")
    return CU.Picture(buf.getvalue(), 200, 100)


class PlainProvider:
    def __init__(self, reply="", error=None) -> None:
        self.reply, self.error, self.last_usage = reply, error, Usage()

    async def stream(self, messages, **_kw):
        if self.error:
            raise self.error
        yield self.reply

    async def aclose(self) -> None:
        pass


def screen_model(status, body, plain) -> tuple[CU.GeminiComputerUse, list]:
    asked: list = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(status, text=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    fallback = CU.PlannerComputerUse(lambda spec: plain, "gemini:gemini-4-hydrogen") if plain else None
    return CU.GeminiComputerUse("example", client=client, plain=fallback), asked


def step(model) -> CU.Turn:
    return asyncio.run(model.next("job", [picture()]))


def test_a_free_key_goes_on_in_the_ordinary_way_without_asking_google_twice():
    model, asked = screen_model(429, ZERO, PlainProvider('{"actions": [{"name": "click", "x": 500, "y": 500}]}'))
    for _ in range(2):
        turn = step(model)
        assert [(a.name, a.args["x"], a.args["y"]) for a in turn.actions] == [("click", 100, 50)]
    assert len(asked) == 1 and model.free_key


def test_when_that_does_not_work_out_either_the_user_reads_why():
    model, _ = screen_model(429, ZERO, PlainProvider(
        '{"actions": [{"name": "finish", "success": false, "summary": "The button did not react."}]}'))
    said = step(model).actions[0].args["summary"]
    assert said.startswith("The button did not react.") and CU.FREE_KEY in said
    for plain in (None, PlainProvider(error=ProviderError("no"))):
        with pytest.raises(CU.ComputerUseError) as e:
            step(screen_model(429, ZERO, plain)[0])
        assert "free Google key" in str(e.value) and "Turn on billing" in str(e.value)


def test_a_job_that_succeeds_the_ordinary_way_says_nothing_about_the_key():
    model, _ = screen_model(403, "Not available on the free tier", PlainProvider(
        '{"actions": [{"name": "finish", "success": true, "summary": "Done."}]}'))
    assert step(model).actions[0].args["summary"] == "Done."


def test_other_refusals_are_not_blamed_on_a_free_key():
    for status, body in ((429, USED_UP), (401, "invalid"), (400, "API key not valid.")):
        model, _ = screen_model(status, body, PlainProvider("{}"))
        with pytest.raises(CU.ComputerUseError) as e:
            step(model)
        assert "free Google key" not in str(e.value) and not model.free_key


# --------------------------------------------------------------------------- the Ask panel on a low screen

ASK = "Summarise these five articles, each in its own Word document"


class LowScreen:
    """1366 x 768, and 1920 x 1080 at 150 %: less height than the panel wants."""

    height = 672

    def availableGeometry(self) -> QRect:  # noqa: N802
        return QRect(0, 0, 1280, self.height)

    def geometry(self) -> QRect:
        return QRect(0, 0, 1280, self.height + 48)


@pytest.fixture
def low(monkeypatch):
    class Gui(P.QGuiApplication):
        @staticmethod
        def screenAt(_p):  # noqa: N802
            return LowScreen()

        @staticmethod
        def primaryScreen():  # noqa: N802
            return LowScreen()

    monkeypatch.setattr(P, "QGuiApplication", Gui)


def job(n: int = 9, state: str = "running", tid: str = "t1") -> dict:
    run = state == "running"
    return {"id": tid, "title": ASK, "mode": "background", "state": state, "started": time.time() - 40,
            "summary": "" if run else "I made five documents and saved them in your Documents folder.",
            "steps": [{"text": f"Write the document for article {i + 1}", "detail": "",
                       "state": "running" if run and i == n - 1 else "ok"} for i in range(n)]}


def panel_for(keep, live: bool = False, lang: str = "en") -> P.Panel:
    i18n.set_language(lang)
    ctx = make_ctx(onboarded=True, disclosure_accepted=True, provider="gemini:gemini-4-hydrogen", ui_language=lang)
    ctx.secrets.set("gemini", "example")
    panel = keep(P.Panel(ctx))
    if live:
        ctx.bridge.liveState.emit("acting", "")
        ctx.bridge.caption.emit("you", ASK, True)
        ctx.bridge.caption.emit("voxling", "Sure. I'll read each one and make a document for it.", True)
        ctx.bridge.liveUsage.emit({"seconds": 84, "silence_left_s": None, "cost_usd": 0.04})
    return panel


def fit(panel) -> None:
    for _ in range(3):
        panel.fit_now()
        QApplication.instance().processEvents()


def where(panel, w) -> tuple[int, int]:
    y = w.mapTo(panel, QPoint(0, 0)).y()
    return y, y + w.height()


def in_pane(panel, w) -> bool:
    """Whole inside the glass, and not cut off by the scrolling middle."""
    top, bottom = where(panel, w)
    if not w.isVisibleTo(panel) or top < P.SHADOW or bottom > panel.height() - P.SHADOW:
        return False
    if panel._mid.isAncestorOf(w):
        a, b = where(panel, panel.middle)
        return top >= a and bottom <= b
    return True


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("lang", LANGS)
def test_a_running_job_never_pushes_the_box_or_stop_off_a_low_screen(app, keep, low, live, lang):
    panel = panel_for(keep, live, lang)
    panel.ctx.bridge.taskChanged.emit(job())
    fit(panel)
    assert panel.height() <= LowScreen.height - P.ORB_CLEARANCE - P.EDGE_GAP + 2 * P.SHADOW
    assert panel.layout().totalHeightForWidth(panel.width()) <= panel.height(), "nothing is squeezed or cut off"
    card = panel.task_card
    for w in (panel.live, panel.edit, panel.send, card.stop):
        assert in_pane(panel, w), w
    assert in_pane(panel, card.steps.rows[-1]), "the newest step is in view without scrolling"
    assert panel.examples.isHidden() and panel.hint.isHidden(), "tips and examples fold away"


@pytest.mark.parametrize("live", [False, True])
def test_the_result_is_in_view_when_the_job_ends(app, keep, low, live):
    panel = panel_for(keep, live)
    panel.ctx.bridge.taskChanged.emit(job())
    fit(panel)
    panel.ctx.bridge.taskChanged.emit(job(state="done"))
    fit(panel)
    card = panel.task_card
    assert in_pane(panel, card.status) and in_pane(panel, card.summary) and in_pane(panel, panel.edit)
    assert not card.stop.isVisibleTo(panel)


def test_a_failed_job_shows_its_notice_with_the_result(app, keep, low):
    panel = panel_for(keep)
    panel.ctx.bridge.taskChanged.emit(job(12, "failed"))
    panel.ctx.bridge.notice.emit("error", "A step needed the real mouse.", "Let Voxling use your mouse in Settings > Safety.")
    fit(panel)
    assert panel.middle.clipped()
    assert in_pane(panel, panel._notice_holder) and in_pane(panel, panel.task_card.status)


def test_new_steps_stay_in_view_until_the_user_scrolls(app, keep, low):
    panel = panel_for(keep)
    for n in (6, 9, 14):
        panel.ctx.bridge.taskChanged.emit(job(n))
        fit(panel)
        assert in_pane(panel, panel.task_card.steps.rows[-1])
    bar = panel.middle.verticalScrollBar()
    before = bar.value()
    panel.edit.setFocus()
    for key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageUp):
        QApplication.sendEvent(panel.edit, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))
    assert bar.value() < before, "Page Up in the request box scrolls what is above it"
    at = bar.value()
    panel.ctx.bridge.taskChanged.emit(job(15))
    fit(panel)
    assert bar.value() == at, "where the user scrolled to stays put"
    panel.ctx.bridge.taskChanged.emit(job(15, "done"))
    fit(panel)
    assert in_pane(panel, panel.task_card.status), "the end of the job is shown again"


def test_everything_is_back_in_its_place_with_room_again(app, keep, low, monkeypatch):
    panel = panel_for(keep, live=True)
    panel.ctx.bridge.taskChanged.emit(job())
    fit(panel)
    card = panel.task_card
    assert card.stop.isVisibleTo(panel) and not card.isAncestorOf(card.stop)
    monkeypatch.setattr(LowScreen, "height", 1400)
    fit(panel)
    assert card.isAncestorOf(card.stop) and card.stop.isVisibleTo(panel) and card.stop_hint.isVisibleTo(panel)
    assert panel.pinned.isHidden() and not panel.middle.clipped() and panel.middle.bar.isHidden()
    assert panel.mode_toggle.isVisibleTo(panel)


def test_the_ways_of_working_and_the_mouse_question_fit_a_low_screen(app, keep, low):
    panel = panel_for(keep)
    panel.mode_toggle.setChecked(True)
    fit(panel)
    assert in_pane(panel, panel.edit) and in_pane(panel, panel.live)
    assert not panel.request_mode("drive"), "it asks first"
    fit(panel)
    assert in_pane(panel, panel.edit) and in_pane(panel, panel.live)
    top, bottom = where(panel, panel.consent_allow)
    a, b = where(panel, panel.lower)
    assert a <= top and bottom <= b, "the answer to the question is in view"
    assert panel.layout().totalHeightForWidth(panel.width()) <= panel.height()


# --------------------------------------------------------------------------- muted


@pytest.mark.parametrize("lang", LANGS)
def test_a_muted_conversation_says_muted_not_listening(app, keep, lang):
    panel = panel_for(keep, live=True, lang=lang)
    b, live = panel.ctx.bridge, panel.live
    b.liveState.emit("listening", "")
    listening = live.text_now()
    assert listening == i18n.tr("Listening")
    b.liveMuted.emit(True)
    muted = i18n.tr("Muted")
    assert live.text_now() == muted != listening
    spoken = live.accessibleName() + " " + live.accessibleDescription()
    assert muted in spoken and listening not in spoken, "a screen reader hears the same"
    b.liveState.emit("speaking", "")
    assert live.text_now() == i18n.tr("Speaking")
    b.liveState.emit("listening", "")
    assert live.text_now() == muted
    b.liveMuted.emit(False)
    assert live.text_now() == listening
    b.liveMuted.emit(True)
    b.liveState.emit("off", "")
    b.liveState.emit("listening", "")
    assert live.text_now() == listening, "the next conversation starts unmuted"


def test_a_step_that_needs_a_yes_still_says_so_while_muted():
    assert L.live_words("listening", "Send the message", muted=True).startswith("Waiting for your OK")
