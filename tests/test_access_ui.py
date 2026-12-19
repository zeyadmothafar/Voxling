"""Settings > Apps, the "Share only this window" menu item and panel button, and the outline
around the shared window. Qt's offscreen platform, a temporary VOXLING_HOME, nothing shown."""
from __future__ import annotations

import pytest
from PySide6.QtGui import QImage, QPainter
from PySide6.QtCore import QRectF

from voxling.core import access as A
from voxling.core.access import Access, Layer
from voxling.ui import widgets as W
from voxling.ui.settings import PAGES, SettingsWindow
from tests.test_ui_shell import Spy, app, ctx, english, home, keep, pump  # noqa: F401 - fixtures


@pytest.fixture
def installed(ctx):
    """The app run's Access over the test settings, with a fake list of open windows."""
    layers = [Layer(hwnd=11, rect=(0, 0, 800, 600), pid=3, app="winword", title="Report - Word"),
              Layer(hwnd=12, rect=(0, 0, 400, 300), pid=4, app="spotify", title="Spotify")]
    a = Access(ctx.settings, layers=lambda: layers)
    A.install(a)
    yield a
    A.install(None)


def test_the_apps_page_is_a_new_settings_page(app, ctx, keep, installed):
    assert "apps" in dict(PAGES)
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("apps")
    assert win.page() == "apps"
    image = W.render(win, 1.0).toImage()
    assert not image.isNull() and image.width() > 600


def test_listed_apps_their_levels_and_changing_one(app, ctx, keep, installed):
    ctx.settings.apps_used = {"excel": "Excel", "keepassxc": "KeePassXC"}
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("apps")
    page = win.apps
    assert page.levels() == {"excel": "allow", "keepassxc": "ask"}  # a password manager starts at Ask first
    saved = Spy(ctx.bridge.settingsSaved)
    excel = page._rows["excel"]
    assert not excel["hide"].isVisibleTo(win)  # "Hide from Voxling" only for a blocked app
    excel["combo"].setCurrentIndex(excel["combo"].findData("block"))
    assert ctx.settings.app_permissions == {"excel": "block"} and len(saved) == 1
    assert excel["hide"].isVisibleTo(win)
    excel["hide"].setChecked(True)
    assert ctx.settings.app_permissions == {"excel": "hide"}
    assert "hidden from Voxling" in excel["head"].description_label.text()
    vault = page._rows["keepassxc"]
    vault["combo"].setCurrentIndex(vault["combo"].findData("allow"))
    assert ctx.settings.app_permissions == {"excel": "hide", "keepassxc": "allow"}  # differs from its default
    vault["combo"].setCurrentIndex(vault["combo"].findData("ask"))
    assert "keepassxc" not in ctx.settings.app_permissions  # back at its default: nothing stored


def test_adding_an_app_that_is_open_or_typed(app, ctx, keep, installed):
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("apps")
    page = win.apps
    assert page.open_apps.count() == 2 and page.open_apps.itemText(0) == "Spotify"
    page.open_apps.setCurrentIndex(page.open_apps.findData("winword"))
    page._add_open()
    assert ctx.settings.apps_used["winword"] == "Word" and "winword" in page._rows
    page.name.setText("Bitwarden")
    page._add_named()
    assert "bitwarden" in page._rows and page.levels()["bitwarden"] == "ask" and page.name.text() == ""
    page.name.setText("")
    page._add_named()
    assert page.add_error.isVisibleTo(win)


def test_the_sharing_card_follows_what_is_shared(app, ctx, keep, installed):
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("apps")
    page = win.apps
    assert page.share_state.text() == "Voxling sees the whole screen." and not page.share_all.isVisibleTo(win)
    requests = Spy(ctx.bridge.shareRequested)
    ctx.bridge.shareChanged.emit({"shared": True, "hwnd": 11, "app": "winword", "name": "Word", "gone": False})
    assert page.share_state.text() == "Voxling sees only Word." and page.share_all.isVisibleTo(win)
    page.share_all.click()
    assert requests.last == ("screen",)
    ctx.bridge.shareChanged.emit({"shared": True, "hwnd": 11, "name": "Word", "gone": True})
    assert "closed or minimised" in page.share_state.text()


def test_the_panel_eye_button_shares_and_widens(app, ctx, keep):
    from voxling.ui.panel import Panel

    panel = Panel(ctx)
    keep(panel)
    requests = Spy(ctx.bridge.shareRequested)
    panel.share_button.click()
    assert requests.last == ("window",)
    ctx.bridge.shareChanged.emit({"shared": True, "hwnd": 11, "name": "Word", "gone": False})
    assert panel.share_button.isChecked() and "Voxling sees only Word" in panel.share_button.toolTip()
    panel.share_button.click()
    assert requests.last == ("screen",)
    ctx.bridge.shareChanged.emit({"shared": False})
    assert not panel.share_button.isChecked()


def test_the_outline_label_and_geometry(app, ctx, keep):
    from voxling.ui.share_outline import ShareOutline, outline_geometry

    geo, above = outline_geometry((100, 200, 900, 700), 1.0, top_limit=0)
    assert above and geo == (94, 164, 812, 542)
    geo, above = outline_geometry((0, 0, 1920, 1040), 1.5, top_limit=0)  # a maximised window: label inside
    assert not above and geo[1] == -9
    outline = ShareOutline(ctx)
    keep(outline)
    outline.set_state({"shared": True, "hwnd": 0, "name": "Excel", "gone": False})
    assert outline.label_text() == "Voxling sees only Excel"
    assert not outline.isVisible()  # no such window on this (offscreen) screen: nothing is shown
    image = QImage(400, 300, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    p = QPainter(image)
    outline.paint(p, QRectF(0, 0, 400, 300))
    p.end()
    assert image.pixelColor(200, 150).alpha() == 0  # the shared window itself is left clear
    assert image.pixelColor(2, 150).alpha() > 0  # the outline
    outline.set_state({"shared": False})
    assert not outline.isVisible() and not outline._timer.isActive()


def test_the_tray_menu_offers_sharing(app, ctx, keep, monkeypatch):
    from voxling.ui import tray as T

    tray = T.Tray(ctx) if hasattr(T, "Tray") else None
    if tray is None:
        pytest.skip("no tray class")
    tray._build_menu()
    requests = Spy(ctx.bridge.shareRequested)
    assert tray.share_action.text() == "Share only this window"
    tray.share_action.trigger()
    assert requests.last == ("window",)
    monkeypatch.setattr("voxling.ui.share_outline.ShareOutline.follow", lambda self: None)
    tray._on_share({"shared": True, "hwnd": 11, "name": "Word", "gone": False})
    assert tray.share_action.text() == "Sharing only Word: share the whole screen"
    tray.share_action.trigger()
    assert requests.last == ("screen",)
    if tray.outline is not None:
        keep(tray.outline)
