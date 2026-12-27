"""The Voxling key on the Mac, against Voxling's service played on this PC: where the key goes, what a refusal says,
and the window to paste it in. No real key, no Keychain and no address but this PC's."""
from __future__ import annotations

import asyncio
import os
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QLineEdit, QMessageBox, QPushButton

from tests.mac_window import away
from tests.voxling_service_fake import KEY, FakeService
from voxling.core import service, spending, subscription
from voxling.core.config import Settings
from voxling.core.types import ProviderError
from voxling.mac import generate, guide, jobs, live, plan, summaries, window
from voxling.mac.actions import MacActionError
from voxling.ui import i18n

GOOGLE = "AIza" + "a" * 35


class Keys(dict):
    """A key store in memory, as ``KeychainStore`` is used."""

    def get(self, name):
        return super().get(name)

    def has(self, name):
        return name in self

    set = dict.__setitem__

    def delete(self, name):
        self.pop(name, None)


@pytest.fixture
def cloud(monkeypatch):
    """The service, and the only place anything can be sent to."""
    real, asked = socket.getaddrinfo, []

    def lookup(host, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        if name not in ("127.0.0.1", "localhost", None):
            asked.append(name)
            raise OSError("no other address in this test")
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(spending, "record", lambda *a, **k: None)
    with FakeService() as fake:
        monkeypatch.setattr(service, "_address", fake.url)
        subscription.use_source(service.BackendSource())
        fake.elsewhere = asked
        yield fake
    subscription.use_source(None)


@pytest.fixture
def qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    yield QApplication.instance() or QApplication([])
    i18n.set_language("en")


def wait_for(done, seconds=8.0):
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "timed out"
        QApplication.processEvents()
        time.sleep(0.005)


def no_limits():
    return SimpleNamespace(spend_limit_day=0.0, spend_limit_month=0.0)


def talk(key, provider, monkeypatch):
    """A conversation with no microphone or speaker: its events up to the first words, or to its end."""
    sound = SimpleNamespace(start=lambda *a: None, stop=lambda: None, flush=lambda: None)
    monkeypatch.setattr(live, "MicStream", lambda **kw: sound)
    monkeypatch.setattr(live, "SpeakerStream", lambda: sound)
    seen = []
    conversation = live.LiveGuide(key, lambda *event: seen.append(event), provider=provider)

    async def ready(event, backend, now):
        conversation._connected = True
        seen.append(("ready", type(backend).__name__))
        conversation.stop()

    monkeypatch.setattr(conversation, "_ready", ready)
    asyncio.run(asyncio.wait_for(conversation.run(), 20))
    return seen


# --------------------------------------------------------------------------- where the key goes


def test_every_way_to_a_model_goes_to_voxlings_service_only(cloud, monkeypatch, tmp_path):
    answer = asyncio.run(guide.ask(KEY, "What is a tide?", provider="voxling"))
    assert "works" in answer.text
    assert generate.generate_image(KEY, "a boat", provider="voxling").startswith(b"\x89PNG")
    with pytest.raises(MacActionError):  # the pretend service proposes no steps: asked, and nothing ran
        asyncio.run(jobs.prepare_plan("tidy my desktop", "voxling", KEY, no_limits(), lambda: False))
    pages = [{"title": "Tides", "text": "The moon pulls the sea. " * 30, "ok": True, "url": "https://example.com/a"}]
    monkeypatch.setattr(summaries, "fetch_pages", lambda urls: pages)
    ctx = summaries.context(Settings(spend_limit_day=0.01), "voxling", KEY)
    assert ctx.settings.spend_limit_day == 0 and ctx.secrets.get("openai") is None
    try:
        summaries.make(("https://example.com/a",), tmp_path, ctx, "English", False, lambda: False)
    except MacActionError:
        pass  # what the pretend service says is no summary; it was asked
    events = talk(KEY, "voxling", monkeypatch)
    assert ("ready", "GeminiLiveBackend") in events, events

    assert cloud.elsewhere == []
    assert {key for _how, _path, key in cloud.seen} == {KEY}
    paths = " ".join(path for _how, path, _key in cloud.seen)
    assert "/interactions" in paths and "enerateContent" in paths and any(how == "LIVE" for how, _p, _k in cloud.seen)
    assert KEY not in " ".join(cloud.bodies)


@pytest.mark.parametrize("provider,key", [("openai", KEY), ("gemini", KEY), ("openai", "vox_cut"), ("voxling", GOOGLE),
                                          ("voxling", "sk-something")])
def test_a_key_in_the_wrong_place_is_sent_nowhere(cloud, monkeypatch, provider, key):
    with pytest.raises(ProviderError):
        asyncio.run(guide.ask(key, "Hello", provider=provider))
    with pytest.raises(generate.ImageGenerationError):
        generate.generate_image(key, "a boat", provider=provider)
    with pytest.raises(MacActionError):
        asyncio.run(jobs.prepare_plan("tidy my desktop", provider, key, no_limits(), lambda: False))
    with pytest.raises(ProviderError):
        summaries.context(Settings(), provider, key)
    events = talk(key, provider, monkeypatch)
    assert events[0][0] == "error" and key not in str(events)
    assert cloud.seen == [] and cloud.elsewhere == []


def test_a_key_of_ones_own_goes_where_it_always_went(cloud):
    with pytest.raises(ProviderError):
        asyncio.run(guide.ask(GOOGLE, "Hello", provider="gemini"))
    assert cloud.seen == [] and set(cloud.elsewhere) == {"generativelanguage.googleapis.com"}


# --------------------------------------------------------------------------- what a refusal says


@pytest.mark.parametrize("code,words", [
    ("voxling_allowance_used", "Choose API key to see the day it starts again."),
    ("voxling_first_days", "Choose API key to see when the rest opens."),
    ("voxling_key_inactive", "Choose API key and press Manage subscription"),
    ("voxling_key_unknown", "then choose API key and paste it."),
])
def test_a_refusal_says_what_to_do_on_a_mac_and_is_asked_once(cloud, monkeypatch, qt, code, words):
    cloud.refuse = code
    said = []
    for ask in (lambda: asyncio.run(guide.ask(KEY, "Hello", provider="voxling")),
                lambda: generate.generate_image(KEY, "a boat", provider="voxling"),
                lambda: asyncio.run(jobs.prepare_plan("tidy my desktop", "voxling", KEY, no_limits(), lambda: False))):
        before = len([1 for how, _p, _k in cloud.seen if how == "POST"])
        with pytest.raises(Exception) as error:
            ask()
        said.append(str(error.value))
        assert len([1 for how, _p, _k in cloud.seen if how == "POST"]) == before + 1
    said.append(next(text for kind, text in talk(KEY, "voxling", monkeypatch) if kind == "error"))
    for text in said:
        assert words in text and "Settings > Your key" not in text and "Gemini" not in text and "Google" not in text, text
        for language in ("ar", "es", "fr", "nl"):
            i18n.set_language(language)
            assert "Voxling key" not in i18n.tr(text) and "Choose" not in i18n.tr(text), i18n.tr(text)
        i18n.set_language("en")


@pytest.mark.parametrize("code", ["voxling_allowance_used", "voxling_busy"])
def test_a_page_whose_summary_failed_goes_to_no_second_model(cloud, monkeypatch, tmp_path, code):
    cloud.refuse = code
    monkeypatch.setattr(summaries, "fetch_pages", lambda urls: [{"title": "Tides", "text": "The moon pulls the sea. " * 30}])
    with pytest.raises(MacActionError, match="check your Voxling plan"):
        summaries.make(("https://example.com/a",), tmp_path, summaries.context(Settings(), "voxling", KEY), "English", False,
                       lambda: False)
    assert len(cloud.seen) == 1 and not list(tmp_path.iterdir())


def test_a_service_that_cannot_be_reached_names_no_other_service(cloud, monkeypatch):
    monkeypatch.setattr(service, "_address", "http://127.0.0.1:9")
    for ask in (lambda: asyncio.run(guide.ask(KEY, "Hello", provider="voxling")),
                lambda: asyncio.run(jobs.prepare_plan("tidy my desktop", "voxling", KEY, no_limits(), lambda: False))):
        with pytest.raises(Exception) as error:
            ask()
        assert "Voxling" in str(error.value) and "Google" not in str(error.value) and "Gemini" not in str(error.value)


# --------------------------------------------------------------------------- the window


def press(dialog, words):
    next(b for b in dialog.findChildren(QPushButton) if b.text() == words).click()


def test_a_key_is_checked_before_it_is_kept_and_the_plan_shows(cloud, qt):
    store = Keys()
    dialog = plan.VoxlingKey(None, store)
    assert not dialog.save.isEnabled() and dialog.plan.text() == ""
    dialog.field.setText("vox_" + "Wrong000" * 5)
    dialog.save.click()
    wait_for(lambda: dialog.field.isEnabled())
    assert store == {} and dialog.saved is None and "does not know this key" in dialog.message.text()
    dialog.field.setText(f"  {KEY}\n")
    dialog.save.click()
    wait_for(lambda: dialog.saved)
    assert store == {"voxling": KEY} and dialog.field.text() == ""
    assert dialog.message.text() == "It works. Your plan is Plus."
    assert "25%" in dialog.plan.text() and "2027" in dialog.plan.text() and "$" not in dialog.plan.text()
    assert KEY not in " ".join(label.text() for label in dialog.findChildren(QLabel))
    press(dialog, "Manage subscription")
    wait_for(lambda: "We sent a link" in dialog.message.text())
    assert cloud.emails == 1
    press(dialog, "Remove key")
    assert store == {} and dialog.saved is False
    away(dialog)


def test_an_answer_after_the_window_closed_keeps_no_key(cloud, qt, monkeypatch):
    go, asked = threading.Event(), threading.Event()

    def slow(key):
        asked.set()
        go.wait(5)
        return "It works."

    monkeypatch.setattr(service, "check_key", slow)
    store = Keys()
    dialog = plan.VoxlingKey(None, store)
    dialog.field.setText(KEY)
    dialog.save.click()
    assert asked.wait(5)
    dialog.reject()
    go.set()
    end = time.monotonic() + 0.3
    while time.monotonic() < end:
        qt.processEvents()
    assert store == {} and dialog.saved is None
    away(dialog)


def test_a_keychain_that_refuses_is_told(cloud, qt):
    store = Keys()
    store.set = lambda name, value: (_ for _ in ()).throw(OSError("locked"))
    dialog = plan.VoxlingKey(None, store)
    dialog.field.setText(KEY)
    dialog.save.click()
    wait_for(lambda: dialog.field.isEnabled())
    assert dialog.saved is None and dialog.message.text() == plan.NOT_KEPT and dialog.field.text() == KEY
    away(dialog)


@pytest.fixture
def panel(qt, monkeypatch):
    store = Keys(gemini=GOOGLE)
    monkeypatch.setattr(window, "KeychainStore", lambda: store)
    w = window.Window()
    yield w
    away(w)


def test_voxling_is_chosen_at_the_start_only_when_its_key_is_saved(panel):
    panel.use_saved_plan()
    assert panel.provider.currentData() == "gemini"
    panel.store.set("voxling", KEY)
    panel.store.get = lambda name: pytest.fail("the key is not read for this")
    panel.use_saved_plan()
    assert panel.provider.currentData() == "voxling"


def test_a_voxling_key_cannot_be_saved_as_another_services(panel, monkeypatch):
    seen = []

    def look(dialog):
        field = dialog.findChild(QLineEdit)
        save = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Save")
        for text in (KEY, GOOGLE):
            field.setText(text)
            seen.append((save.isEnabled(), any(label.text() == plan.MISPLACED for label in dialog.findChildren(QLabel))))
        return 0

    monkeypatch.setattr(QDialog, "exec", look)
    panel._key_dialog("gemini")
    assert seen == [(False, True), (True, False)]


def test_a_plan_has_no_limits_in_dollars_and_says_what_a_request_uses(panel, monkeypatch):
    panel.options.daily.setValue(0.01)
    monkeypatch.setattr(spending, "blocked", lambda limits: SimpleNamespace(period="day"))
    panel.store.set("voxling", KEY)
    assert panel._key("gemini") is None
    assert "API charges may apply" in panel.notice.text()
    panel.provider.setCurrentIndex(panel.provider.findData("voxling"))
    assert panel._key("voxling") == KEY
    assert "Voxling allowance" in panel.notice.text() and "API charges" not in panel.notice.text()
    asked = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: asked.append(box.text()) or QMessageBox.No)
    panel._generate("a boat")
    assert "Voxling" in asked[0] and "allowance" in asked[0] and "API charges" not in asked[0]


def test_a_conversation_with_a_plan_shows_no_dollars():
    seen = []
    conversation = live.LiveGuide(KEY, lambda *event: seen.append(event), provider="voxling")
    usage = SimpleNamespace(cost_usd=lambda: 5.0, booked=True)
    ended = asyncio.run(conversation._handle(SimpleNamespace(kind="usage", usage=usage), None, None, 0.0))
    assert ended == "" and seen == []


@pytest.mark.parametrize("language", ["en", "ar", "es", "fr", "nl"])
def test_the_first_days_of_a_plan_are_told_with_the_time_the_rest_opens(cloud, qt, language):
    opens = datetime.now(timezone.utc) + timedelta(days=2)
    cloud.plan = {**cloud.plan, "first_days": {"share_percent": 30, "used_percent": 60, "opens_at": opens.isoformat()}}
    store = Keys(voxling=KEY)
    i18n.set_language(language)
    dialog = plan.VoxlingKey(None, store)
    wait_for(lambda: dialog.plan.text())
    told = dialog.plan.text()
    assert "30" in told.splitlines()[-1] and i18n.tr(service.rest_opens(opens)) in told
    assert "Settings" not in told and "$" not in told
    away(dialog)

    cloud.plan["first_days"]["used_percent"] = 100
    subscription.subscription().refresh(store, force=True, wait=True)
    told = plan.plan_words(store)
    assert i18n.tr(service.PROBLEMS["voxling_first_days"][0]) in told and i18n.tr(service.rest_opens(opens)) in told

    cloud.plan["first_days"]["opens_at"] = "2026-01-01T00:00:00Z"  # over: as for any other month
    subscription.subscription().refresh(store, force=True, wait=True)
    assert i18n.tr(service.PROBLEMS["voxling_first_days"][0]) not in plan.plan_words(store)


KEEP = "To keep it, choose API key and press Manage subscription."


@pytest.mark.parametrize("language", ["en", "ar", "es", "fr", "nl"])
def test_a_cancelled_plan_says_when_it_ends_instead_of_when_it_resets(cloud, qt, language):
    usual = datetime.fromisoformat(cloud.plan["resets_on"]).replace(tzinfo=timezone.utc)
    ends = usual.replace(hour=9, minute=30)
    i18n.set_language(language)
    resets = i18n.tr("Resets on {date}.", date="|").split("|")[0]
    end, until = i18n.tr(service.plan_ends(ends)), i18n.tr("Your key works until then.")
    store = Keys(voxling=KEY)
    cloud.plan = {**cloud.plan, "ends_at": ends.isoformat()}
    dialog = plan.VoxlingKey(None, store)
    wait_for(lambda: dialog.plan.text())
    told = dialog.plan.text()
    assert end in told and until in told and resets not in told and "Settings" not in told, told
    assert language == "en" or "ends on" not in told
    away(dialog)

    def words(**changed):
        cloud.plan = {**cloud.plan, **changed}
        subscription.subscription().refresh(store, force=True, wait=True)
        return plan.plan_words(store)

    told = words(used_percent=100)  # the last month is used up
    assert end in told and until not in told and resets not in told, told
    told = words(active=False)  # over
    assert end not in told and resets not in told, told
    told = words(active=True, ends_at=(ends + timedelta(days=200)).isoformat())  # paid by the year: months are left
    assert resets in told and i18n.tr(service.plan_ends(ends + timedelta(days=200))) in told and until in told, told
    told = words(ends_at=None)  # the cancellation was taken back
    assert resets in told and until not in told, told


def test_a_refusal_in_the_last_month_of_a_cancelled_plan_names_the_macs_buttons(cloud, monkeypatch, qt):
    ends = datetime.fromisoformat(cloud.plan["resets_on"]).replace(hour=9, minute=30, tzinfo=timezone.utc)
    cloud.plan = {**cloud.plan, "used_percent": 100, "ends_at": ends.isoformat()}
    subscription.subscription().refresh(Keys(voxling=KEY), force=True, wait=True)
    cloud.refuse = "voxling_allowance_used"
    said = []
    for ask in (lambda: asyncio.run(guide.ask(KEY, "Hello", provider="voxling")),
                lambda: generate.generate_image(KEY, "a boat", provider="voxling"),
                lambda: asyncio.run(jobs.prepare_plan("tidy my desktop", "voxling", KEY, no_limits(), lambda: False))):
        with pytest.raises(Exception) as error:
            ask()
        said.append(str(error.value))
    said.append(next(text for kind, text in talk(KEY, "voxling", monkeypatch) if kind == "error"))
    for text in said:
        assert service.plan_ends(ends) in text and KEEP in text, text
        assert "Settings > Your key" not in text and "starts again" not in text, text
        for language in ("ar", "es", "fr", "nl"):
            i18n.set_language(language)
            shown = i18n.tr(text)
            assert i18n.tr(service.plan_ends(ends)) in shown and i18n.tr(KEEP) in shown and i18n.tr(KEEP) != KEEP, shown
        i18n.set_language("en")


def test_a_picture_that_has_to_wait_or_does_not_fit_says_so(cloud, monkeypatch, qt):
    """The Mac makes one picture at a time, and asks once."""
    real, said = cloud._refusal, []
    monkeypatch.setattr(cloud, "_refusal", lambda code: (lambda status, body, kind: (
        status, {"error": {**body["error"], "reason": "room"}}, kind))(*real(code)))
    for code, words in (("voxling_too_fast", "Voxling is still busy with your other requests."),
                        ("voxling_allowance_used", "There isn't enough of this month's Voxling allowance left to make a picture.")):
        cloud.refuse, before = code, len(cloud.seen)
        with pytest.raises(generate.ImageGenerationError) as error:
            generate.generate_image(KEY, "a boat", provider="voxling")
        text = str(error.value)
        assert words in text and "Settings > Your key" not in text and len(cloud.seen) == before + 1, text
        said.append(text)
    assert "Choose API key" in said[1]
    for language in ("ar", "es", "fr", "nl"):
        i18n.set_language(language)
        assert all("still busy" not in i18n.tr(text) and "allowance left" not in i18n.tr(text) for text in said)
