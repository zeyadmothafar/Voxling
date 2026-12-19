"""The desktop's folder view (voxling.win.desktop_view).

The interface declarations are checked against the vtable slots of the Windows
SDK headers. The one test that talks to the real desktop only reads: the icon
count, the sort columns, the view flags and the icons' places (as counts).
Nothing here sorts, moves or changes the real desktop, and nothing opens a
window; sorting is tested against a desktop in memory."""
from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

import pytest

from voxling.win import desktop_view

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="the desktop view is a Windows shell object")


@windows_only
def test_interfaces_follow_the_sdk_vtable_order():
    t = desktop_view.interfaces()
    for iface, methods in desktop_view.VTABLE.items():
        for method, slot in methods.items():
            assert desktop_view.vtable_slot(t[iface], method) == slot, f"{iface}.{method}"
    # whole interfaces, as counted in the SDK headers (IUnknown's 3 and IDispatch's 4 included)
    assert desktop_view.vtable_slot(t["IFolderView2"], "DoRename") == 41
    assert desktop_view.vtable_slot(t["IFolderView"], "SelectAndPositionItems") == 16
    assert desktop_view.vtable_slot(t["IShellBrowser"], "SetToolbarItems") == 17
    assert desktop_view.vtable_slot(t["IShellView"], "GetItemObject") == 15
    assert desktop_view.vtable_slot(t["IShellWindows"], "ProcessAttachDetach") == 17
    assert desktop_view.vtable_slot(t["IShellItem2"], "GetBool") == 20
    assert t["SORTCOLUMN"].direction.offset == 20  # PROPERTYKEY is a GUID and a DWORD


@windows_only
@pytest.mark.desktop
def test_reading_the_real_desktop_changes_nothing():
    first = desktop_view.desktop_state()
    assert first["view_class"] == "SHELLDLL_DefView", "the desktop's view window answered"
    assert isinstance(first["items"], int) and first["items"] >= 0
    assert isinstance(first["sort"], list)
    for column in first["sort"]:
        assert isinstance(column["by"], str) and isinstance(column["descending"], bool)
    assert {"auto_arrange", "align_to_grid", "icons_shown"} <= set(first)
    for by in desktop_view.SORT_BY:
        layout = desktop_view.desktop_layout(by)
        assert set(layout) == {"items", "positions", "compared", "columns", "in_order", "in_reverse_order"}, by
        assert all(isinstance(v, (int, bool)) for v in layout.values()), "counts only, never names"
        assert layout["items"] == first["items"] and layout["positions"] == layout["items"], by
        assert 0 <= layout["compared"] <= layout["items"]
        assert (layout["columns"] >= 1) == (layout["items"] > 0)
    again = desktop_view.desktop_state()
    assert again == first, "reading the state, the places and the order changed nothing"


def test_a_hung_explorer_never_hangs_the_caller(monkeypatch):
    if sys.platform != "win32":
        with pytest.raises(desktop_view.DesktopViewError) as caught:
            desktop_view.desktop_state()
        assert caught.value.message == desktop_view.NEEDS_WINDOWS
        return
    release = threading.Event()
    monkeypatch.setattr(desktop_view, "_open_desktop", lambda: release.wait(5) and None)
    started = time.monotonic()
    with pytest.raises(desktop_view.DesktopViewError) as caught:
        desktop_view.desktop_state(timeout_s=0.3)
    release.set()
    assert caught.value.message == desktop_view.NO_ANSWER and time.monotonic() - started < 2


@windows_only
def test_errors_on_the_com_thread_come_back_plain(monkeypatch):
    import comtypes

    def unreachable():
        raise desktop_view.DesktopViewError(desktop_view.UNREACHABLE)

    monkeypatch.setattr(desktop_view, "_folder_view", unreachable)
    with pytest.raises(desktop_view.DesktopViewError) as caught:
        desktop_view.desktop_state()
    assert caught.value.message == desktop_view.UNREACHABLE

    def com_error():
        raise comtypes.COMError(-2147467259, "Unspecified error", None)

    monkeypatch.setattr(desktop_view, "_folder_view", com_error)
    with pytest.raises(desktop_view.DesktopViewError) as caught:
        desktop_view.desktop_state()
    assert caught.value.message == "Windows Explorer reported an error (0x80004005)."


def test_active_explorer_folder_uses_the_foreground_tab_and_ignores_other_windows(tmp_path, monkeypatch):
    def window(hwnd, tab, path):
        folder = SimpleNamespace(Self=SimpleNamespace(Path=str(path)))
        return SimpleNamespace(HWND=hwnd, tab=tab, Document=SimpleNamespace(Folder=folder))

    first, current = (tmp_path / name for name in ("First tab", "Current tab"))
    first.mkdir()
    current.mkdir()
    windows = [window(11, 111, first), window(22, 221, first), window(22, 222, current)]
    monkeypatch.setattr(desktop_view, "_shell_browser", lambda w: SimpleNamespace(GetWindow=lambda: w.tab))
    assert desktop_view._explorer_folder_at(windows, 22, 222) == current
    assert desktop_view._explorer_folder_at(windows, 11, 0) == first  # a window without tabs
    assert desktop_view._explorer_folder_at(windows, 22, 0) is None  # unidentified tab
    assert desktop_view._explorer_folder_at(windows, 22, 223) is None  # active tab has not registered yet
    windows.append(window(22, 224, "::{This-PC}"))
    assert desktop_view._explorer_folder_at(windows, 22, 224) is None


# --------------------------------------------------------------------------- sorting, on a desktop in memory

AUTO, GRID = desktop_view.FWF_AUTOARRANGE, desktop_view.FWF_SNAPTOGRID
Icon = desktop_view.Icon


class FakeDesktop:
    """A desktop view in memory, never Windows: icons sit in a 3-row grid, 100 px apart, filled top to
    bottom then left to right. ``sort_moves``: SetSortColumns lays the icons out; ``arrange_moves``:
    turning auto-arrange on lays them out; ``wrong``: laying out puts the files in reverse order."""

    def __init__(self, names, *, auto_arrange=False, sort_moves=False, arrange_moves=True, wrong=False):
        # This PC (no value), a folder, then files, placed in the order given.
        self.all = [Icon(0, "pc", None, None), Icon(1, "folder", True, "Projects")]
        self.all += [Icon(i + 2, f"f{i}", False, name) for i, name in enumerate(names)]
        self.pos = {icon.ident: self.slot(k) for k, icon in enumerate(self.all)}
        self.flag_value = GRID | (AUTO if auto_arrange else 0)
        self.sort_moves, self.arrange_moves, self.wrong = sort_moves, arrange_moves, wrong
        self.flag_calls: list[tuple[int, int]] = []
        self.sort: list[dict] = []
        self.closed = False

    @staticmethod
    def slot(k):
        return 1000 + (k // 3) * 100, 2 + (k % 3) * 100

    def arrange(self):
        desc = self.sort[0]["descending"] if self.sort else False
        files = sorted((i for i in self.all if i.folder is False), key=lambda i: i.key, reverse=desc != self.wrong)
        laid = [i for i in self.all if i.folder is None] + [i for i in self.all if i.folder is True] + files
        self.pos = {icon.ident: self.slot(k) for k, icon in enumerate(laid)}

    def flags(self):
        return self.flag_value

    def set_flags(self, mask, value):
        self.flag_calls.append((mask, value))
        was_on = self.flag_value & AUTO
        self.flag_value = (self.flag_value & ~mask) | (value & mask)
        if self.arrange_moves and not was_on and self.flag_value & AUTO:
            self.arrange()

    def item_count(self):
        return len(self.all)

    def sort_columns(self):
        return list(self.sort)

    def set_sort(self, by, descending):
        self.sort = [{"by": by, "descending": descending}]
        if self.sort_moves:
            self.arrange()

    def spacing(self):
        return 100, 100

    def view_class(self):
        return "SHELLDLL_DefView"

    def icons(self, by):
        return list(self.all)

    def position(self, icon):
        return self.pos.get(icon.ident)

    def close(self):
        self.closed = True


@pytest.fixture
def fake_desktop(monkeypatch):
    """Use a FakeDesktop and a clock that runs out at once (no real waiting)."""
    ticks = iter(range(10_000))
    monkeypatch.setattr(desktop_view, "_clock", lambda: next(ticks) * 10.0)
    monkeypatch.setattr(desktop_view, "_sleep", lambda s: None)

    def install(desk):
        monkeypatch.setattr(desktop_view, "_open_desktop", lambda: desk)
        return desk

    return install


SCRAMBLED = ["delta", "alpha", "echo", "charlie", "bravo"]


@windows_only
def test_a_sort_that_moves_the_icons_is_confirmed_by_their_places(fake_desktop):
    desk = fake_desktop(FakeDesktop(SCRAMBLED, sort_moves=True))
    out = desktop_view.sort_desktop("name")
    assert out["arranged"] and out["method"] == "sort" and not out["already_in_order"]
    assert out["moved"] > 0 and out["compared"] == 6 and out["items"] == 7
    assert desk.flag_calls == [], "auto-arrange was not touched"
    assert out["sort"] == [{"by": "name", "descending": False}] and desk.closed


@windows_only
def test_when_the_sort_alone_does_not_move_them_auto_arrange_does_and_is_set_back(fake_desktop):
    desk = fake_desktop(FakeDesktop(SCRAMBLED, sort_moves=False, arrange_moves=True))
    out = desktop_view.sort_desktop("name", descending=True)
    assert out["arranged"] and out["method"] == "auto_arrange" and out["moved"] > 0
    assert desk.flag_calls == [(AUTO, AUTO), (AUTO, 0)]
    assert not desk.flag_value & AUTO and desk.flag_value & GRID, "auto-arrange off again, align-to-grid kept"
    assert out["auto_arrange"] is False and out["align_to_grid"] is True


@windows_only
def test_when_nothing_moves_the_result_says_so(fake_desktop):
    desk = fake_desktop(FakeDesktop(SCRAMBLED, sort_moves=False, arrange_moves=False))
    out = desktop_view.sort_desktop("name")
    assert out["arranged"] is False and out["moved"] == 0 and out["method"] is None
    assert desk.flag_calls == [(AUTO, AUTO), (AUTO, 0)] and not desk.flag_value & AUTO


@windows_only
def test_icons_that_move_into_the_wrong_order_are_not_called_sorted(fake_desktop):
    fake_desktop(FakeDesktop(SCRAMBLED, sort_moves=True, wrong=True))
    out = desktop_view.sort_desktop("name")
    assert out["arranged"] is False and out["moved"] > 0


@windows_only
def test_auto_arrange_that_was_on_stays_on(fake_desktop):
    desk = fake_desktop(FakeDesktop(SCRAMBLED, auto_arrange=True, sort_moves=True))
    out = desktop_view.sort_desktop("name")
    assert out["arranged"] and desk.flag_calls == [] and out["auto_arrange"] is True

    desk = fake_desktop(FakeDesktop(SCRAMBLED, auto_arrange=True, sort_moves=False, arrange_moves=True))
    out = desktop_view.sort_desktop("name")
    assert out["arranged"] and out["method"] == "auto_arrange"
    assert desk.flag_calls == [(AUTO, 0), (AUTO, AUTO)] and desk.flag_value & AUTO and out["auto_arrange"] is True


@windows_only
def test_icons_already_in_order_are_reported_as_such(fake_desktop):
    desk = fake_desktop(FakeDesktop(sorted(SCRAMBLED), sort_moves=False, arrange_moves=False))
    out = desktop_view.sort_desktop("name")
    assert out["arranged"] and out["already_in_order"] and out["moved"] == 0 and desk.flag_calls == []


@windows_only
def test_sort_desktop_refuses_when_the_icons_are_hidden(fake_desktop):
    desk = fake_desktop(FakeDesktop(SCRAMBLED, sort_moves=True))
    desk.flag_value |= desktop_view.FWF_NOICONS
    with pytest.raises(desktop_view.DesktopViewError) as caught:
        desktop_view.sort_desktop("name")
    assert caught.value.message == desktop_view.ICONS_HIDDEN and desk.sort == [] and desk.closed
    with pytest.raises(ValueError):
        desktop_view.sort_desktop("colour")


def test_reading_order_goes_down_columns_then_across_and_skips_what_cannot_be_compared():
    icons = [Icon(0, "a", False, "b"), Icon(1, "b", False, "a"), Icon(2, "c", None, None), Icon(3, "d", True, "z")]
    # "b" is at the top of the first column, "a" below it; "c" and the folder are in the second column
    positions = {"a": (10, 120), "b": (12, 5), "c": (110, 5), "d": (110, 120)}
    seq = desktop_view.visual_order(icons, positions, (100, 100))
    assert [i.ident for i in seq] == ["b", "a", "c", "d"]
    assert desktop_view.in_order(seq, False) == (True, 3)
    assert desktop_view.in_order(seq, True) == (False, 3)
    natural = [Icon(0, "x", False, "file2"), Icon(1, "y", False, "file10")]
    assert desktop_view.in_order(natural, False)[0] is (sys.platform == "win32"), "Explorer puts file2 before file10"
    assert desktop_view.in_order([Icon(0, "x", False, 5), Icon(1, "y", False, 5)], True) == (True, 2), "ties pass"
