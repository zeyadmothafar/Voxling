"""The Voxling key on screen: first in Settings > Your key and in setup, checked by Voxling's service before it is
saved, and the panel's strip when the plan does not work. Offscreen only; the service is not asked here."""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone

import pytest

from voxling.core import branding, service, subscription as S

from .test_subscriber_branding import folder, onboarding, settings_window, status, ui, vendor_hits, visible_texts  # noqa: F401

KEY = "vox_" + "Test0000" * 5
WORKS = "It works. Your plan is Plus."
UNKNOWN = "Voxling does not know this key. Copy the whole key from your Voxling email and paste it in Settings > Your key."


@pytest.fixture
def asked():
    return []


def listen(ctx, asked):
    ctx.bridge.keyCheckRequested.connect(lambda *a: asked.append(a))


def until(ui, true) -> None:
    for _ in range(300):
        ui.app.processEvents()
        if true():
            return
        time.sleep(0.01)
    raise AssertionError("it did not happen")


def pick(win, vendor):
    win.provider.setCurrentIndex(win.provider.findData(vendor))


# --------------------------------------------------------------------------- Settings > Your key


def test_the_voxling_key_is_first_in_the_list_and_only_picking_it_changes_nothing(ui, asked):
    ctx, _ = ui.make(subscriber=False, provider="openai:gpt-6", keys={"openai": "sk-own"})
    win = settings_window(ui, ctx)
    win.open_page("models")
    listen(ctx, asked)
    page = win.stack.currentWidget()
    assert win.provider.itemData(0) == "voxling" and win.provider.currentData() == "openai", "the service in use stays picked"
    saves: list = []
    ctx.bridge.settingsSaved.connect(lambda: saves.append(1))
    pick(win, "voxling")
    assert ctx.settings.provider == "openai:gpt-6" and not saves
    assert win.key.stack.currentIndex() == 0 and win.key.edit.isVisibleTo(page)
    assert not win.model_row.isVisibleTo(page) and not win.base_url_row.isVisibleTo(page)
    win.refresh()  # an echo of the settings: the pick stays
    assert win.provider.currentData() == "voxling"
    pick(win, "openai")
    assert win.key.has_saved() and win.model_row.isVisibleTo(page) and ctx.settings.provider == "openai:gpt-6"


def test_a_pasted_key_is_checked_then_saved_and_the_plan_shows(ui, asked):
    ctx, sub = ui.make(subscriber=False)
    win = settings_window(ui, ctx)
    win.open_page("models")
    listen(ctx, asked)
    pick(win, "voxling")
    win.key.edit.setText(KEY)
    win.key.save.click()
    assert asked == [("voxling", "", KEY)] and not branding.is_subscriber(ctx) and win.key.result.state == "busy"
    sub.remember(KEY, status())  # as the check does
    ctx.bridge.keyCheckResult.emit("voxling", True, WORKS)
    assert ctx.secrets.get("voxling") == KEY and win.key.edit.text() == ""
    page = win.stack.currentWidget()
    assert win.plan_name.text() == "Everyday" and win.plan_row.isVisibleTo(page) and not win.provider_row.isVisibleTo(page)
    assert win.plan_row.description_label.text() == "62% of this month's allowance used · Resets on 1 January 2027."
    assert win.key.result.text.text() == WORKS and win.manage_plan.isEnabled()
    assert not vendor_hits(visible_texts(page))


def test_a_wrong_key_is_not_saved_and_the_field_says_what_to_do(ui, asked):
    ctx, _ = ui.make(subscriber=False)
    win = settings_window(ui, ctx)
    win.open_page("models")
    pick(win, "voxling")
    win.key.edit.setText(KEY)
    win.key._on_return()
    ctx.bridge.keyCheckResult.emit("voxling", False, UNKNOWN)
    assert not ctx.secrets.get("voxling") and win.key.edit.text() == KEY and win.key.edit.error
    assert win.key.result.text.text() == UNKNOWN and win.key.save.isEnabled()


@pytest.mark.parametrize("st,words", [
    (dict(active=False), "not active"),
    (dict(used_share=1.0), "100% of this month's allowance used"),
])
def test_the_your_key_page_says_how_the_plan_stands(ui, st, words):
    ctx, _ = ui.make(subscriber=True, st=status(**st))
    win = settings_window(ui, ctx)
    win.open_page("models")
    assert words in win.plan_row.description_label.text()


def test_a_plan_that_cannot_be_read_says_why(ui):
    class Down:
        def fetch(self, _key):
            err = service.ProviderError(service.UNREACHABLE[0], hint=service.UNREACHABLE[1])
            raise err

    ctx, _ = ui.make(subscriber=True)
    S.use_source(Down()).refresh(ctx.secrets, wait=True)
    win = settings_window(ui, ctx)
    win.open_page("models")
    assert win.plan_row.description_label.text() == "Voxling could not reach its service. Check your internet connection and try again."


def test_a_plan_has_no_switch_for_a_search_it_does_not_have(ui):
    for subscriber in (True, False):
        ctx, _ = ui.make(subscriber=subscriber)
        assert settings_window(ui, ctx).web_search_row.isHidden() is subscriber


def test_a_plan_has_no_dollar_limits(ui):
    ctx, _ = ui.make(subscriber=True)
    win = settings_window(ui, ctx)
    win.open_page("spending")
    page = win.stack.currentWidget()
    assert not any(w.isVisibleTo(page) for w in win.spending.limits_card)
    assert not [t for t in visible_texts(page) if "$" in t]


# --------------------------------------------------------------------------- setup


def test_setup_offers_the_voxling_key_first(ui, asked):
    ctx, _ = ui.make(subscriber=False, keys={})
    win = onboarding(ui, ctx)
    listen(ctx, asked)
    steps = win.google_steps.parentWidget().layout()
    assert win.voxling_card.isVisibleTo(win.model_page) and steps.indexOf(win.voxling_card) < steps.indexOf(win.google_steps)
    win.voxling_button.click()
    assert win.voxling_mode() and not win.voxling_card.isVisibleTo(win.model_page) and win.voxling_link.isVisibleTo(win)
    win.key.edit.setText(KEY)
    win.key._on_return()
    ctx.bridge.keyCheckResult.emit("voxling", False, UNKNOWN)
    assert win.key.result.text.text() == UNKNOWN and not ctx.secrets.get("voxling")
    win.go_next()
    assert win.asking_no_key(), "a refused key asks before setup goes on without one"
    win._back_to_key()
    win.key._on_return()
    ctx.bridge.keyCheckResult.emit("voxling", True, WORKS)
    assert ctx.secrets.get("voxling") == KEY and win.key.result.text.text() == WORKS and win.can_advance()
    assert asked == [("voxling", "", KEY)] * 2 and not vendor_hits(visible_texts(win.model_page))


def test_a_voxling_key_on_the_clipboard_is_offered(ui, asked, monkeypatch):
    ctx, _ = ui.make(subscriber=False, keys={})
    win = onboarding(ui, ctx)
    listen(ctx, asked)
    monkeypatch.setattr(win, "clipboard_text", lambda: KEY)
    assert win.check_clipboard()
    win.paste_key()
    assert win.voxling_mode() and asked == [("voxling", "", KEY)]


# --------------------------------------------------------------------------- the panel


def panel(ui, ctx):
    from voxling.ui.panel import Panel

    win = Panel(ctx)
    ui.keep(win)
    win.refresh()
    ui.app.processEvents()
    return win


def test_the_panel_says_when_the_plan_does_not_work_and_has_the_link_emailed(ui, monkeypatch):
    asked: list = []
    monkeypatch.setattr(service, "email_manage_link", lambda key: asked.append(key) or service.MANAGE_SENT)
    ctx, sub = ui.make(subscriber=True)
    win = panel(ui, ctx)
    assert win._setup_notice is None, "a plan that works says nothing"
    sub.source.status = status(used_share=1.0, resets_on=date(2027, 1, 1))
    sub.outdated()
    win.add_notice("error", *service.PROBLEMS["voxling_allowance_used"][:2])  # what a refused call shows
    for _ in range(200):
        ui.app.processEvents()
        if win._setup_notice is not None:
            break
        __import__("time").sleep(0.01)
    strip = win._setup_notice
    assert strip.message == "You have used all of this month's Voxling allowance."
    assert strip.hint == "It starts again on 1 January 2027. A bigger plan works right away."
    assert strip.action.text() == "Manage subscription"
    told: list = []
    ctx.bridge.notice.connect(lambda *a: told.append(a))
    strip.action.click()
    until(ui, lambda: told)
    assert asked == [ctx.secrets.get("voxling")] and told == [("info", service.MANAGE_SENT, "")]


def test_the_panel_says_when_the_plan_is_off(ui):
    ctx, _ = ui.make(subscriber=True, st=status(active=False, can_manage=False))
    win = panel(ui, ctx)
    assert win._setup_notice.message == "Your Voxling plan is not active."
    pages: list = []
    ctx.bridge.showSettingsRequested.connect(pages.append)
    win._setup_notice.action.click()
    assert pages == ["models"], "without a subscription to manage it opens Settings > Your key"


# --------------------------------------------------------------------------- a plan that was cancelled

END = datetime(2027, 1, 1, 9, 30, 40, tzinfo=timezone.utc)


def ends(at: datetime = END) -> str:
    return str(service.plan_ends(at))


def test_a_cancelled_plan_says_everywhere_when_it_ends_instead_of_when_it_resets(ui, folder):
    from voxling.core.date_words import moment_words

    assert ends() == f"Your plan ends on {moment_words(END.replace(second=0))} and won't renew."
    ctx, sub = ui.make(subscriber=True, st=status(ends_at=END))
    said = plan_places(ui, ctx, sub, folder)
    assert said["key"] == f"62% of this month's allowance used · {ends()} Your key works until then."
    for place, text in said.items():
        assert text.endswith(f"{ends()} Your key works until then.") and "Resets" not in text, (place, text)
    assert panel(ui, ctx)._setup_notice is None, "nothing is wrong"
    # The customer takes the cancellation back: as before.
    ctx, sub = ui.make(subscriber=True, st=status())
    for place, text in plan_places(ui, ctx, sub, folder).items():
        assert text.endswith("Resets on 1 January 2027.") and "ends" not in text, (place, text)


def test_a_plan_with_months_left_says_both(ui, folder):
    later = END + timedelta(days=200)  # paid by the year, and cancelled
    for used in (0.62, 1.0):
        ctx, sub = ui.make(subscriber=True, st=status(ends_at=later, used_share=used))
        for place, text in plan_places(ui, ctx, sub, folder).items():
            assert text.endswith(f"Resets on 1 January 2027. {ends(later)} Your key works until then."), (place, text)
    assert panel(ui, ctx)._setup_notice.hint == "It starts again on 1 January 2027. A bigger plan works right away."


def test_a_plan_that_is_over_names_no_day_on_which_it_starts_again(ui, folder):
    ctx, sub = ui.make(subscriber=True, st=status(active=False, used_share=0.0, ends_at=END))
    said = plan_places(ui, ctx, sub, folder)
    assert said["key"] == ("Your plan is not active, so Voxling can't work with this key. Manage subscription shows why. "
                           "0% of this month's allowance used")
    for place, text in said.items():
        assert "Resets" not in text and "ends on" not in text and "until then" not in text, (place, text)
    assert panel(ui, ctx)._setup_notice.message == "Your Voxling plan is not active."


def test_a_cancelled_plan_that_is_used_up_does_not_promise_a_new_month(ui, folder):
    ctx, sub = ui.make(subscriber=True, st=status(ends_at=END, used_share=1.0))
    for place, text in plan_places(ui, ctx, sub, folder).items():
        assert text.endswith(ends()), (place, text)
    strip = panel(ui, ctx)._setup_notice
    assert strip.message == "You have used all of this month's Voxling allowance."
    assert strip.hint == f"{ends()} To keep it, press Manage subscription." and strip.action.text() == "Manage subscription"


@pytest.mark.parametrize("lang", ["ar", "es", "fr", "nl"])
def test_the_end_is_told_in_the_users_language(ui, folder, lang):
    from voxling.ui.i18n import tr

    ctx, sub = ui.make(subscriber=True, st=status(ends_at=END), lang=lang)
    for text in plan_places(ui, ctx, sub, folder).values():
        assert text.endswith(f"{tr(ends())} {tr('Your key works until then.')}") and "ends" not in text and "until" not in text


# --------------------------------------------------------------------------- the first days of a new plan

FIRST = service.PROBLEMS["voxling_first_days"][0]


def first_days(used: float, after: timedelta = timedelta(days=2)) -> S.FirstDays:
    return S.FirstDays(share=0.3, used_share=used, opens_at=datetime.now(timezone.utc) + after)


def opens(first: S.FirstDays) -> str:
    return str(service.rest_opens(first.opens_at))


def plan_places(ui, ctx, sub, folder) -> dict[str, str]:
    """What stands about the allowance in each place that shows it."""
    from voxling.ui.spending_window import SpendingWindow

    win = settings_window(ui, ctx)
    win.open_page("models")
    key = win.plan_row.description_label.text()
    win.spending.refresh_totals()
    window = SpendingWindow(ctx, folder=folder, subscription=sub)
    ui.keep(window)
    window.reload()
    ui.app.processEvents()
    return {"key": key, "page": win.spending.allowance_left.text(), "window": window.left_words.text()}


@pytest.mark.parametrize("used", [0.0, 0.63, 1.0])
def test_every_place_says_what_can_be_used_in_the_first_days_and_when_the_rest_opens(ui, folder, used):
    first = first_days(used)
    ctx, sub = ui.make(subscriber=True, st=status(used_share=0.3 * used, first_days=first))
    said = plan_places(ui, ctx, sub, folder)
    want = FIRST if used == 1 else "In the first days of your plan you can use up to 30% of the month's allowance."
    for place, text in said.items():
        assert text.endswith(f"Resets on 1 January 2027. {want} {opens(first)}"), (place, text)
        assert "$" not in text and "voxling_" not in text
        assert "pace" not in text and "Talk for a while" not in text or used < 1, "no hours are left for now"
    assert said["key"].startswith(f"{round(30 * used)}% of this month's allowance used · ")


def test_without_first_days_or_once_they_are_over_every_place_says_what_it_did(ui, folder):
    ctx, sub = ui.make(subscriber=True)
    before = plan_places(ui, ctx, sub, folder)
    assert before["key"] == "62% of this month's allowance used · Resets on 1 January 2027."
    assert before["page"].endswith("Resets on 1 January 2027.") and before["window"].endswith("Resets on 1 January 2027.")
    ctx, sub = ui.make(subscriber=True, st=status(first_days=first_days(1.0, -timedelta(seconds=1))))
    assert plan_places(ui, ctx, sub, folder) == before
    assert panel(ui, ctx)._setup_notice is None


@pytest.mark.parametrize("lang", ["ar", "es", "fr", "nl"])
def test_the_first_days_are_told_in_the_users_language(ui, folder, lang):
    from voxling.ui.i18n import tr

    first = first_days(1.0)
    ctx, sub = ui.make(subscriber=True, st=status(used_share=0.3, first_days=first), lang=lang)
    for text in (*plan_places(ui, ctx, sub, folder).values(), f"{panel(ui, ctx)._setup_notice.message} {panel(ui, ctx)._setup_notice.hint}"):
        assert tr(FIRST) in text and tr(opens(first)) in text and FIRST not in text and "The rest opens" not in text


def test_the_panel_says_when_the_part_for_the_first_days_is_used_up_until_the_rest_opens(ui):
    first = first_days(0.99)
    ctx, sub = ui.make(subscriber=True, st=status(used_share=0.29, first_days=first))
    win = panel(ui, ctx)
    assert win._setup_notice is None, "a part is left: nothing is wrong"
    first = first_days(1.0, timedelta(seconds=1.5))
    sub.source.status = status(used_share=0.3, first_days=first)
    err = service.problem({"error": {"code": "voxling_first_days", "opens_at": first.opens_at.isoformat()}}, 402)
    notice = win.add_notice("error", str(err), err.hint)  # what a refused call shows
    assert (notice.message, notice.hint) == (FIRST, opens(first))
    until(ui, lambda: win._setup_notice is not None)
    strip = win._setup_notice
    assert (strip.message, strip.hint, strip.action.text()) == (FIRST, opens(first), "Open Settings > Your key")
    pages: list = []
    ctx.bridge.showSettingsRequested.connect(pages.append)
    strip.action.click()
    assert pages == ["models"]
    until(ui, lambda: win._setup_notice is None)  # by itself, when the rest opens
    # The month itself is used up: nothing opens before the next one.
    sub.remember(ctx.secrets.get("voxling"), status(used_share=1.0, first_days=first_days(1.0)))
    win.refresh()
    assert win._setup_notice.message == service.PROBLEMS["voxling_allowance_used"][0]
    from voxling.ui.spending_window import first_days_text

    assert first_days_text(sub.cached(ctx.secrets)) == ""


def test_an_own_key_user_sees_nothing_of_a_plan(ui):
    ctx, _ = ui.make(subscriber=False)
    win = panel(ui, ctx)
    assert win._setup_notice is None


# --------------------------------------------------------------------------- "Manage subscription": the link comes by email


@pytest.mark.parametrize("where", ["settings", "spending page", "spending window"])
def test_manage_subscription_has_the_link_emailed_and_says_so(ui, folder, monkeypatch, where):
    from voxling.ui import widgets as W
    from voxling.ui.spending_window import SpendingWindow

    asked, opened = [], []
    monkeypatch.setattr(W, "open_url", opened.append)
    monkeypatch.setattr(service, "email_manage_link", lambda key: asked.append(key) or service.MANAGE_SENT)
    ctx, sub = ui.make(subscriber=True)
    if where == "spending window":
        win = SpendingWindow(ctx, folder=folder, subscription=sub)
        ui.keep(win)
        win.reload()
        button, words = win.manage, win.left_words
    else:
        win = settings_window(ui, ctx)
        win.open_page("models" if where == "settings" else "spending")
        button, words = ((win.manage_plan, win.plan_row.description_label) if where == "settings"
                         else (win.spending.manage, win.spending.allowance_left))
    button.click()
    until(ui, lambda: service.MANAGE_SENT in words.text() or service.MANAGE_SENT in " ".join(visible_texts(win)))
    assert asked == [ctx.secrets.get("voxling")] and not opened, "whoever has the key cannot open the customer's page"


# --------------------------------------------------------------------------- a Voxling key goes nowhere else


def test_a_voxling_key_in_another_services_field_is_neither_saved_nor_sent(ui, asked):
    from voxling.ui import widgets as W

    ctx, _ = ui.make(subscriber=False, keys={})
    listen(ctx, asked)
    for vendor in ("openai", "groq", "anthropic", "openrouter", "gemini"):
        field = W.KeyField(ctx)
        field.set_provider(W.provider_info(vendor))
        field.testRequested.connect(asked.append)
        field.edit.setText(f"  {KEY} ")
        field.save.click()
        assert not field.save_typed()
        field._on_test()
        assert field.result.text.text() == str(service.MISPLACED).replace("\\", "") and not asked, vendor
        assert not ctx.secrets.get(vendor) and field.edit.text().strip() == KEY


def test_the_your_key_page_warns_about_an_address_that_is_not_voxlings(ui):
    from types import SimpleNamespace

    ctx, _ = ui.make(subscriber=True)
    try:
        service.configure(SimpleNamespace(base_urls={"voxling": "https://example.com"}))
        win = settings_window(ui, ctx)
        win.open_page("models")
        assert "does not send your key there" in win.plan_row.description_label.text()
    finally:
        service.configure(SimpleNamespace(base_urls={}))
