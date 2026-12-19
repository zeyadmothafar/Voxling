"""Settings > Apps: where Voxling may act, app by app, and what it may see.

One row per app Voxling has used (and every app the user gave a setting):

* **Allowed** (the default): Voxling acts in it as usual.
* **Ask first**: Voxling asks before any action in it. Password managers and
  banking apps start here.
* **Blocked**: Voxling does not act in it. With "Hide from Voxling" also on, the
  app's windows are greyed out of every picture and its controls are not read.

"Add app" puts an app on the list before Voxling has used it: one of the apps open
now, or a name typed in. The rules live in ``settings.app_permissions`` and are
enforced in ``voxling.core.access`` (the one check every action path makes).

Above the list, the "Sharing" card says what Voxling sees now (the whole screen,
or one window) and widens it back.
"""
from __future__ import annotations

import logging
from typing import Any

import shiboken6
from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from ..core import access as A
from . import widgets as W
from .i18n import N_, tr

log = logging.getLogger("voxling.ui.apps")

LEVEL_CHOICES: tuple[tuple[str, str], ...] = (
    (A.ALLOW, N_("Allowed")),  # tr: per-app permission: Voxling may act in this app
    (A.ASK, N_("Ask first")),  # tr: per-app permission: Voxling asks before any action in this app
    (A.BLOCK, N_("Blocked")),  # tr: per-app permission: Voxling does not act in this app
)
LEVEL_HELP: dict[str, str] = {
    A.ALLOW: N_("Voxling may act in this app."),  # tr: description under an app in Settings > Apps
    A.ASK: N_("Voxling asks before every action in this app."),  # tr: description under an app in Settings > Apps
    A.BLOCK: N_("Voxling does not act in this app."),  # tr: description under an app in Settings > Apps
    A.HIDE: N_("Voxling does not act in this app, and its windows are hidden from Voxling."),  # tr: description under an app in Settings > Apps
}
HIDE_NAME = N_("Hide from Voxling")  # tr: check box beside a blocked app: its windows are greyed out of what Voxling sees
DEFAULTS_NOTE = N_("Password managers and banking apps start at “Ask first”. A refused step says which setting "  # tr: note at the top of Settings > Apps
                   "stopped it.")
SHARE_HOW = N_("To let Voxling see only one window, click that window, then choose “Share only this window” in "  # tr: how to share one window, on Settings > Apps
               "Voxling's menu (its icon by the clock) or the Ask panel, or say “only look at Excel”.")


class AppsPage(QObject):
    """Builds and runs the Apps page inside the settings window ``win``."""

    def __init__(self, win: Any, page: QVBoxLayout) -> None:
        super().__init__(win)
        self.win = win
        self.ctx = win.ctx
        self._rows: dict[str, dict[str, Any]] = {}
        self._loading = False
        self._share_state: dict = {"shared": False}
        access = A.current()
        if access is not None:
            self._share_state = access.state()

        sharing = win._card(page, tr("Sharing"))  # tr: heading on Settings > Apps: what Voxling sees on the screen
        self.share_state = W.label("", "strong", wrap=True)
        self.share_all = W.button(tr("Share the whole screen"), "secondary")  # tr: button: Voxling may see the whole screen again (not only one window)
        state_row = QWidget()
        s = QHBoxLayout(state_row)
        s.setContentsMargins(0, 0, 0, 0)
        s.setSpacing(12)
        s.addWidget(self.share_state, 1)
        s.addWidget(self.share_all, 0, Qt.AlignmentFlag.AlignVCenter)
        sharing.addWidget(state_row)
        sharing.addWidget(W.label(tr(SHARE_HOW), "muted", wrap=True))

        apps = win._card(page, tr("Your apps"))  # tr: heading of the list of apps on Settings > Apps
        apps.addWidget(W.label(tr(DEFAULTS_NOTE), "muted", wrap=True))
        self.box = QVBoxLayout()
        self.box.setContentsMargins(0, 4, 0, 0)
        self.box.setSpacing(0)
        apps.addLayout(self.box)
        self.empty = W.label(tr("Apps Voxling works in appear here."), "caption", wrap=True)  # tr: Settings > Apps before Voxling has acted in any app
        apps.addWidget(self.empty)

        add = win._card(page, tr("Add app"))  # tr: heading: put an app on the list before Voxling has used it
        self.open_apps = W.Combo()
        self.open_apps.setMinimumWidth(240)
        self.add_open = W.button(tr("Add"), "primary")  # tr: button that adds the chosen app to the list
        self.name = W.GlassLineEdit()
        self.name.setPlaceholderText(tr("App name, such as Excel or keepass"))  # tr: placeholder in a field; keep "Excel" and "keepass" as they are
        self.add_named = W.button(tr("Add app"), "primary")  # tr: button that adds the typed app to the list
        named = QWidget()
        n = QHBoxLayout(named)
        n.setContentsMargins(0, 0, 0, 0)
        n.setSpacing(8)
        n.addWidget(self.name, 1)
        n.addWidget(self.add_named)
        pick = QWidget()
        p = QHBoxLayout(pick)
        p.setContentsMargins(0, 0, 0, 0)
        p.setSpacing(8)
        p.addWidget(self.open_apps, 1)
        p.addWidget(self.add_open)
        self.open_row = W.setting_row(tr("An app that is open now"), "", pick, below=True)  # tr: label of a list of the apps open now, on Settings > Apps
        self.add_error = W.label("", "caption", wrap=True)
        self.add_error.hide()
        W.add_rows(add, self.open_row,
                   W.setting_row(tr("Or type its name"), "", named, below=True))  # tr: label: add an app by typing its name
        add.addWidget(self.add_error)
        page.addStretch(1)

        self.share_all.clicked.connect(lambda: self.ctx.bridge.shareRequested.emit("screen"))
        self.add_open.clicked.connect(self._add_open)
        self.add_named.clicked.connect(self._add_named)
        self.name.returnPressed.connect(self._add_named)
        self.ctx.bridge.shareChanged.connect(self._on_share)
        self.refresh()

    # ------------------------------------------------------------------ state

    def _settings(self) -> Any:
        return self.ctx.settings

    def _access(self) -> A.Access:
        """The app run's Access, or one over the same settings (tests, a window opened on its own)."""
        return A.current() or A.Access(self._settings())

    def levels(self) -> dict[str, str]:
        """Every listed app and its level now (what the page shows)."""
        a = self._access()
        return {app: a.level(app) for app in self._apps()}

    def _apps(self) -> dict[str, str]:
        a = self._access()
        apps = a.known_apps()
        return dict(sorted(apps.items(), key=lambda kv: (kv[1] or kv[0]).casefold()))

    # ------------------------------------------------------------------ rows

    def _row(self, app: str, name: str) -> dict[str, Any]:
        row = self._rows.get(app)
        if row is not None:
            return row
        combo = W.Combo()
        combo.setMinimumWidth(170)
        combo.set_items([(v, tr(t)) for v, t in LEVEL_CHOICES])
        combo.setAccessibleName(tr("Permission for {app}", app=name))  # tr: accessible name of the choice beside one app; {app} is an app such as Excel
        hide = W.CheckBox(tr(HIDE_NAME))
        hide.setAccessibleName(tr("Hide {app} from Voxling", app=name))  # tr: accessible name of the check box beside one blocked app; {app} is an app such as Excel
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 6, 0, 6)
        lay.setSpacing(4)
        head = W.setting_row(name, "", combo)
        lay.addWidget(head)
        lay.addWidget(hide)  # under the app's words: only for a blocked app
        if self.box.count():
            self.box.addWidget(W.separator())
        self.box.addWidget(box)
        row = {"head": head, "combo": combo, "hide": hide, "name": name, "box": box}
        combo.currentIndexChanged.connect(lambda _i, a=app: self._on_level(a))
        hide.toggled.connect(lambda _on, a=app: self._on_level(a))
        self._rows[app] = row
        return row

    def refresh(self) -> None:
        if not shiboken6.isValid(self.win):
            return
        self._loading = True
        try:
            for app, name in self._apps().items():
                row = self._row(app, name)
                self._show(app, row)
            self.empty.setVisible(not self._rows)
            self._fill_open_apps()
            self._show_share()
        finally:
            self._loading = False

    def _show(self, app: str, row: dict[str, Any]) -> None:
        level = self._access().level(app)
        shown = A.BLOCK if level == A.HIDE else level
        combo, hide = row["combo"], row["hide"]
        combo.blockSignals(True)
        combo.setCurrentIndex(max(0, combo.findData(shown)))
        combo.blockSignals(False)
        combo.update()
        hide.blockSignals(True)
        hide.setChecked(level == A.HIDE)
        hide.blockSignals(False)
        hide.setVisible(shown == A.BLOCK)
        label = row["head"].description_label
        label.setText(tr(LEVEL_HELP[level]))
        label.setVisible(True)
        W.set_tone(label, "warn" if level in (A.BLOCK, A.HIDE) else "muted")

    def _on_level(self, app: str) -> None:
        if self._loading:
            return
        row = self._rows.get(app)
        if row is None:
            return
        level = row["combo"].data() or A.ALLOW
        if level == A.BLOCK and row["hide"].isChecked():
            level = A.HIDE
        self.set_level(app, level)

    def set_level(self, app: str, level: str) -> None:
        """Change one app's level and save (the page's controls follow)."""
        if level not in A.LEVELS:
            return
        s = self._settings()
        rules = A.with_level(dict(getattr(s, "app_permissions", {}) or {}), app, level)
        key = A.app_key(app)
        used = dict(getattr(s, "apps_used", {}) or {})
        if key and key not in used:
            used[key] = self._rows.get(key, {}).get("name") or A.display_name(key)
            s.apps_used = used
        if rules != s.app_permissions:
            s.app_permissions = rules
            self.ctx.bridge.settingsSaved.emit()
        row = self._rows.get(key)
        if row is not None:
            self._loading = True
            try:
                self._show(key, row)
            finally:
                self._loading = False

    # ------------------------------------------------------------------ adding

    def _fill_open_apps(self) -> None:
        a = A.current()
        found: dict[str, str] = {}
        layers = []
        if a is not None and a._layers is not None:  # noqa: SLF001 - the page reads the same window list
            try:
                layers = a._layers()  # noqa: SLF001
            except Exception:  # noqa: BLE001
                layers = []
        for layer in layers:
            key = A.app_key(layer.app)
            if not key or layer.own or layer.popup or key in self._rows or key in found:
                continue
            if key in ("explorer", "shellexperiencehost", "searchhost", "startmenuexperiencehost", "textinputhost"):
                if not layer.title:
                    continue
            found[key] = A.display_name(key, layer.title)
        self.open_apps.set_items(sorted(found.items(), key=lambda kv: kv[1].casefold()))
        W.show_row(self.open_row, bool(found))

    def _add(self, app: str, name: str = "") -> bool:
        key = A.app_key(A.app_in_text(app, self._access().known_apps()) or app)
        if not key or len(key) > 60:
            self.add_error.setText(tr("Type the app's name, such as Excel."))  # tr: error under the field on Settings > Apps
            self.add_error.show()
            return False
        self.add_error.hide()
        s = self._settings()
        used = dict(getattr(s, "apps_used", {}) or {})
        if key not in used:
            used[key] = name or A.display_name(key)
            s.apps_used = used
            self.ctx.bridge.settingsSaved.emit()
        self.refresh()
        return True

    def _add_open(self) -> None:
        key = self.open_apps.data()
        if key:
            self._add(str(key), self.open_apps.currentText())

    def _add_named(self) -> None:
        if self._add(self.name.text().strip()):
            self.name.clear()

    # ------------------------------------------------------------------ sharing

    def _on_share(self, state: dict) -> None:
        if shiboken6.isValid(self.win):
            self._share_state = dict(state)
            self._show_share()

    def _show_share(self) -> None:
        state = self._share_state
        if state.get("shared"):
            name = str(state.get("name") or "")
            if state.get("gone"):
                text = tr("Voxling sees nothing: {app}, the window you share, is closed or minimised.", app=name)  # tr: on Settings > Apps; {app} is an app such as Excel
            else:
                text = tr("Voxling sees only {app}.", app=name)  # tr: on Settings > Apps; {app} is an app such as Excel
        else:
            text = tr("Voxling sees the whole screen.")  # tr: on Settings > Apps
        self.share_state.setText(text)
        self.share_all.setVisible(bool(state.get("shared")))
