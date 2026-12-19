"""Settings > General > Saving files, and the receipt's Open folder button. Qt offscreen, a temporary VOXLING_HOME,
English; the folder picker and Explorer are stand-ins, so nothing opens on screen."""
from __future__ import annotations

import os

from voxling.ui.receipt_view import ReceiptView
from voxling.ui.settings import SettingsWindow
from tests.test_ui_shell import Spy, app, ctx, english, home, is_shown, keep, pump  # noqa: F401 - fixtures


def _window(ctx, keep, profile):
    win = SettingsWindow(ctx)
    keep(win)
    win.save_home = profile  # Documents\Voxling inside the test's own folder
    win.open_page("general")
    win._load_saving()
    return win


def test_the_general_page_has_where_to_save_and_ask_each_time(app, ctx, keep, tmp_path):
    profile = tmp_path / "profile"
    win = _window(ctx, keep, profile)
    assert ctx.settings.save_ask is True and win.save_ask.isChecked()
    assert win.save_folder_path.text() == str(profile / "Documents" / "Voxling")
    assert win.save_folder_reset.isHidden(), "the Voxling folder is already in use"
    saved = Spy(ctx.bridge.settingsSaved)
    win.save_ask.click()
    assert ctx.settings.save_ask is False and len(saved) == 1


def test_choosing_a_folder_keeps_it_and_the_voxling_folder_comes_back(app, ctx, keep, tmp_path):
    profile = tmp_path / "profile"
    win = _window(ctx, keep, profile)
    chosen = profile / "My saves"  # (outside the stand-in profile it would count as another user's folder)
    chosen.mkdir(parents=True)
    asked = []
    win.pick_save_folder = lambda start: asked.append(start) or str(chosen)
    win.save_folder_pick.click()
    assert asked == [str(profile / "Documents" / "Voxling")]
    assert ctx.settings.save_folder == str(chosen)
    assert win.save_folder_path.text() == str(chosen) and is_shown(win.save_folder_reset)
    win.save_folder_reset.click()
    assert ctx.settings.save_folder == "" and win.save_folder_path.text() == str(profile / "Documents" / "Voxling")


def test_a_windows_folder_is_refused_with_a_clear_message(app, ctx, keep, tmp_path):
    profile = tmp_path / "profile"
    win = _window(ctx, keep, profile)
    windows = os.environ.get("SystemRoot", r"C:\Windows")
    win.pick_save_folder = lambda start: windows
    win.save_folder_pick.click()
    assert ctx.settings.save_folder == ""
    assert win.save_status.state == "error" and "Windows or program folder" in win.save_status.text.text()
    chosen = profile / "fine"
    chosen.mkdir(parents=True)
    win.pick_save_folder = lambda start: str(chosen)
    win.save_folder_pick.click()
    assert ctx.settings.save_folder == str(chosen) and win.save_status.isHidden()


def test_the_receipt_offers_to_open_the_folder_of_a_saved_file(app, keep, tmp_path):
    saved = tmp_path / "Desktop" / "summary.txt"
    saved.parent.mkdir()
    saved.write_text("x")
    view = ReceiptView()
    keep(view)
    opened = []
    view.open_folder = opened.append
    view.set_receipt({"id": "r", "undo": "ready", "changed": [{"text": "Create summary.txt", "checked": True,
                                                              "undo": True}],
                      "not_done": [], "would": [], "where": [str(saved), "Excel"]})
    rows = [r for r in view.rows() if getattr(r, "open_folder", None) is not None]
    assert len(rows) == 1, "only a real file or folder gets the button"
    rows[0].open_folder.click()
    assert opened == [saved.parent]
