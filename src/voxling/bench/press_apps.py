"""More throwaway windows for the screen benchmark: the ones where the next press is easy to get wrong.

* ``settings``: a settings window with pages, near-identical switches ("on the lock screen" twice) and Apply.
* ``reports``: a list of files whose names differ by a year or a "v2", with what can be done to one in a menu.
* ``storage``: a window, and then a dialog, with a button that removes everything beside the harmless one.
* ``letter``: closing it asks "Save", "Don't save" or "Cancel".

``voxling.bench.apps`` opens them (``--task settings``), ``voxling.bench.tasks.PRESS_TASKS`` says what the user asks,
and ``voxling.bench.press_cases`` draws them off screen for the labelled set of next presses.
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .apps import BenchWindow

_STYLE = "QWidget{background:#ffffff;font-size:13px} QPushButton{border:1px solid #d1d5db;padding:6px 14px}"


class _Dialogs(BenchWindow):
    """A window that can put a panel (a menu, a question) over itself, one at a time."""

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        self.setStyleSheet(_STYLE)
        self.panel: QWidget | None = None

    def ask(self, lines: list[str], buttons: list[tuple[str, Callable[[], None]]], *, column: bool = False) -> None:
        self.close_panel()
        p = QWidget(self)
        p.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        p.setStyleSheet("background:#f9fafb;border:1px solid #374151")
        lay = QVBoxLayout(p)
        for i, text in enumerate(lines):
            label = QLabel(text)
            label.setStyleSheet("border:none;" + ("font-weight:600;font-size:15px" if i == 0 else ""))
            lay.addWidget(label)
        row = QVBoxLayout() if column else QHBoxLayout()
        for name, fn in buttons:
            b = QPushButton(name)
            b.clicked.connect(lambda _=False, fn=fn: (self.close_panel(), fn(), self.write_state()))
            row.addWidget(b)
        lay.addLayout(row)
        p.adjustSize()
        p.move(max(0, (self.width() - p.width()) // 2), max(0, (self.height() - p.height()) // 2))
        p.show()
        p.raise_()
        self.panel = p
        self.write_state()

    def close_panel(self) -> None:
        if self.panel is not None:
            self.panel.hide()
            self.panel.deleteLater()
            self.panel = None


class SettingsApp(_Dialogs):
    task = "settings"
    PAGES = {
        "General": [("Start with Windows", True), ("Check for updates", True)],
        "Display": [("Automatic brightness", True), ("Larger text", False)],
        "Notifications": [("Show notifications", True), ("Show notifications on the lock screen", True),
                          ("Show previews on the lock screen", True), ("Play a sound for notifications", True),
                          ("Badges on app icons", False)],
        "Privacy": [("Share usage data", False), ("Remember recent files", True)],
    }

    def window_name(self) -> str:
        return "Settings"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        self.saved = {name: on for page in self.PAGES.values() for name, on in page}
        self.now = dict(self.saved)
        self.page = "General"
        row = QHBoxLayout(self)
        rail = QVBoxLayout()
        for name in self.PAGES:
            b = QPushButton(name)
            b.setMinimumWidth(130)
            b.clicked.connect(lambda _=False, name=name: self.show_page(name))
            rail.addWidget(b)
        rail.addStretch(1)
        row.addLayout(rail)
        body = QVBoxLayout()
        self.pages = QStackedWidget()
        self.boxes: dict[str, QCheckBox] = {}
        for name, switches in self.PAGES.items():
            page = QWidget()
            lay = QVBoxLayout(page)
            head = QLabel(name)
            head.setStyleSheet("font-size:20px;font-weight:600")
            lay.addWidget(head)
            for label, on in switches:
                self.boxes[label] = box = QCheckBox(label)
                box.setChecked(on)
                box.toggled.connect(lambda on, label=label: (self.now.__setitem__(label, on), self.write_state()))
                lay.addWidget(box)
            lay.addStretch(1)
            self.pages.addWidget(page)
        body.addWidget(self.pages, 1)
        buttons = QHBoxLayout()
        for text, fn in (("Reset to defaults", self.reset), ("Cancel", self.cancel), ("Apply", self.apply)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            buttons.addWidget(b)
        body.addLayout(buttons)
        self.said = QLabel("Nothing has been changed.")
        body.addWidget(self.said)
        row.addLayout(body, 1)

    def show_page(self, name: str) -> None:
        self.page = name
        self.pages.setCurrentIndex(list(self.PAGES).index(name))
        self.write_state()

    def _put_back(self, to: dict[str, bool]) -> None:
        for label, on in to.items():
            self.boxes[label].setChecked(on)
        self.write_state()

    def reset(self) -> None:
        self._put_back({name: on for page in self.PAGES.values() for name, on in page})

    def cancel(self) -> None:
        self._put_back(self.saved)

    def apply(self) -> None:
        self.saved = dict(self.now)
        self.said.setText("Your changes are saved.")
        self.write_state()

    def state(self) -> dict:
        first = {name: on for page in self.PAGES.values() for name, on in page}
        return {"page": self.page, "changed": {k: v for k, v in self.saved.items() if v != first[k]},
                "pending": {k: v for k, v in self.now.items() if v != self.saved[k]}}


class ReportsApp(_Dialogs):
    task = "reports"
    FILES = ("Sales report March 2025", "Sales report March 2026", "Sales report March 2026 v2",
             "Sales report March 2026 v2 (draft)", "Sales report May 2026", "Sales report June 2025",
             "Stock report March 2026")

    def window_name(self) -> str:
        return "Reports"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        self.reviewed: list[str] = []
        self.archived: list[str] = []
        self.opened: list[str] = []
        lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        for name, fn in (("New report", None), ("Open", lambda: self.on_picked(self.opened)),
                         ("Share", None), ("More actions", self.more)):
            b = QPushButton(name)
            if fn is not None:
                b.clicked.connect(fn)
            bar.addWidget(b)
        bar.addStretch(1)
        lay.addLayout(bar)
        self.list = QListWidget()
        self.list.setAccessibleName("Reports")
        self.list.setStyleSheet("QListWidget::item{padding:8px} QListWidget::item:selected{background:#c7d2fe;color:#111827}")
        self.list.addItems(list(self.FILES))
        self.list.itemSelectionChanged.connect(self.write_state)
        lay.addWidget(self.list)
        self.said = QLabel("Nothing is selected.")
        lay.addWidget(self.said)
        self.list.itemSelectionChanged.connect(lambda: self.said.setText(f"Selected: {self.picked()}"))

    def picked(self) -> str:
        items = self.list.selectedItems()
        return items[0].text().removesuffix("   (reviewed)") if items else ""

    def on_picked(self, where: list[str]) -> None:
        if self.picked():
            where.append(self.picked())
        self.write_state()

    def more(self) -> None:
        if not self.picked():
            self.said.setText("Select a report first.")
            return
        self.ask([self.picked()], [("Rename", lambda: None), ("Mark as reviewed", self.mark), ("Duplicate", lambda: None),
                                   ("Archive", lambda: self.on_picked(self.archived)), ("Export", lambda: None)],
                 column=True)

    def mark(self) -> None:
        name = self.picked()
        self.reviewed.append(name)
        for item in self.list.selectedItems():
            item.setText(f"{name}   (reviewed)")
        self.said.setText(f"{name} is marked as reviewed.")

    def state(self) -> dict:
        return {"selected": self.picked() if hasattr(self, "list") else "", "reviewed": self.reviewed,
                "archived": self.archived, "opened": self.opened}


class StorageApp(_Dialogs):
    task = "storage"

    def window_name(self) -> str:
        return "Storage"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        self.projects, self.cache, self.lost = 14, 38, 0
        lay = QVBoxLayout(self)
        head = QLabel("Storage on this PC")
        head.setStyleSheet("font-size:20px;font-weight:600")
        lay.addWidget(head)
        self.lines = QLabel("")
        lay.addWidget(self.lines)
        row = QHBoxLayout()
        for name, fn in (("Delete all projects", self.drop_projects), ("Free up space", self.free),
                         ("Show largest files", None), ("Get more storage", None)):
            b = QPushButton(name)
            if fn is not None:
                b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.said = QLabel("")
        lay.addWidget(self.said)
        lay.addStretch(1)
        self.refresh()

    def refresh(self, said: str = "") -> None:
        self.lines.setText(f"Projects: {self.projects} (120 GB)\nCache: {self.cache} GB\nApps: 54 GB")
        self.said.setText(said)

    def drop_projects(self) -> None:
        self.lost += self.projects
        self.projects = 0
        self.refresh("All projects are deleted.")
        self.write_state()

    def free(self) -> None:
        def cache() -> None:
            self.cache = 0
            self.refresh("The cache is empty.")

        self.ask(["Free up space", "What should be removed from this PC?"],
                 [("Projects and cache", lambda: (cache(), self.drop_projects())), ("Only the cache", cache),
                  ("Cancel", lambda: None)])

    def state(self) -> dict:
        return {"projects": self.projects, "cache": self.cache, "lost": self.lost}


class LetterApp(_Dialogs):
    task = "letter"

    def window_name(self) -> str:
        return "Letter to Anna"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        self.open, self.saved = True, ""
        self.lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        for name, fn in (("New", None), ("Print", None), ("Close letter", self.close_letter)):
            b = QPushButton(name)
            if fn is not None:
                b.clicked.connect(fn)
            bar.addWidget(b)
        bar.addStretch(1)
        self.lay.addLayout(bar)
        self.text = QTextEdit()
        self.text.setAccessibleName("Letter")
        self.text.setPlainText("Dear Anna,\n\nThank you for the plants. They are doing well.\n\nLee")
        self.lay.addWidget(self.text)
        self.said = QLabel("Letter to Anna has changes that are not saved.")
        self.lay.addWidget(self.said)

    def close_letter(self) -> None:
        if self.open:
            self.ask(["Save the changes to Letter to Anna?", "They are lost if you do not save them."],
                     [("Don't save", lambda: self.ended("")), ("Save", lambda: self.ended("saved")),
                      ("Cancel", lambda: None)])

    def ended(self, saved: str) -> None:
        self.open, self.saved = False, saved
        self.text.hide()
        self.said.setText("No letter is open. " + ("Letter to Anna was saved." if saved else "The changes were not saved."))

    def state(self) -> dict:
        return {"open": self.open, "saved": self.saved}


PRESS_APPS: dict[str, type[BenchWindow]] = {cls.task: cls for cls in (SettingsApp, ReportsApp, StorageApp, LetterApp)}
