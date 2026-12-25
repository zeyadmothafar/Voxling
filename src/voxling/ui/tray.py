"""The tray icon, its glass menu, and the lifetime of every shell window.

``Tray`` owns the ask panel and creates setup, settings and history on demand
(one instance each). It listens to the ``Bridge`` for requests to show them and
keeps the icon, tooltip and menu in step with what Voxling is doing. The menu's
first item starts or ends a live conversation; while one is on, the next
mutes or unmutes the microphone.

When the interface language changes, ``retranslate()`` rebuilds the menu and
every window that is open, in the new language, where it was.
"""
from __future__ import annotations

import logging
import time

from PySide6.QtCore import QObject, QTimer
from PySide6.QtGui import QAction, QActionGroup, QGuiApplication, QIcon
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from ..core import allow_all, branding, frozen
from . import i18n, motion, theme
from . import shell_glass as SG
from . import shell_live as L
from . import widgets as W
from .bridge import AppContext
from .i18n import tr
from .panel import Panel

log = logging.getLogger("voxling.ui.tray")

_BUSY_FRAMES = 8
DONE_LINGER_MS = 1500  # the tray orb stays green this long after a request finishes, like the orb
UPDATE_FIRST_CHECK_MS = 45_000  # the daily update check waits until Voxling has settled after starting
UPDATE_RECHECK_MS = 6 * 3600 * 1000  # then looks again now and then; core.updates.due() keeps it to once a day


def _alive(obj) -> bool:
    """False for None and for a Qt object whose C++ side is already gone."""
    if obj is None:
        return False
    try:
        import shiboken6

        return bool(shiboken6.isValid(obj))
    except Exception:
        return True


def _drop(window) -> None:
    """Close a window at once (no leaving animation) and let Qt delete it."""
    try:
        window.hide()
        window.close()  # hidden, so it closes for real
        window.deleteLater()
    except RuntimeError:
        pass


TOOLTIP_MAX = 127  # characters Windows shows of a tray icon's tooltip


class Tray(QObject):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.ctx = ctx
        self.bridge = ctx.bridge
        self.panel: Panel | None = None
        self.onboarding = None
        self.settings_window = None
        self.history_window = None
        self.examples_window = None
        self.icon: QSystemTrayIcon | None = None
        self.menu: SG.GlassMenu | None = None
        self.toasts: list[tuple[str, str, str]] = []  # (level, title, body) of every toast shown

        self._started = False
        self._busy = False
        self._companion = "idle"
        self._live = "off"
        self._muted = False  # the microphone is muted in the conversation (bridge.liveMuted)
        self._private = (False, False)  # a private conversation is on, and stays on this PC (bridge.privateChanged)
        self._guide = None  # the open models guide, when opened from here
        self._allow_all_dialog: list = []  # the Allow everything warning while it is open
        self._task: dict = {}
        self._confirms: set[str] = set()
        self._error = False
        self._state = "idle"
        self._frame = 0
        self._mode = ctx.settings.mode if ctx.settings.mode in W.MODE_ORDER else "background"
        self._share: dict = {"shared": False}  # what Voxling sees: the whole screen or one window
        self.outline = None  # the soft outline around the shared window (voxling.ui.share_outline)
        self.mouse_marker = None  # "Voxling is using the mouse", by the pointer (voxling.ui.mouse_marker)
        self._last_toast = 0.0
        self._last_toast_kind = ""  # "update" when the last balloon offered a new version
        self.updates = None  # ui.updates.UpdateChecker, set in start()
        self._update_timer: QTimer | None = None
        self._icons: dict[tuple[str, int], QIcon] = {}
        self._mode_actions: dict[str, QAction] = {}
        self._theme_name = ""
        self._retranslate_pending = False
        self._wired: list = []  # (signal, connection) made by _wire, undone by stop
        self._language_wired = False

        self._spin = QTimer(self)
        self._spin.setInterval(140)
        self._spin.timeout.connect(self._next_frame)
        self._done = False
        self._done_timer = QTimer(self)
        self._done_timer.setSingleShot(True)
        self._done_timer.setInterval(DONE_LINGER_MS)
        self._done_timer.timeout.connect(self._done_over)

    # ------------------------------------------------------------------ start / stop
    def start(self) -> None:
        """Tray icon and menu; creates the panel; opens onboarding on first run."""
        if self._started:
            return
        self._started = True
        app = QApplication.instance()
        if app is not None:
            app.setQuitOnLastWindowClosed(False)  # closing Settings must not quit a tray app
            app.setWindowIcon(W.app_icon())
        self._theme_name = W.use_theme(self.ctx.settings.theme).name
        motion.set_preference(self.ctx.settings.motion)
        SG.install_glass_tooltips()

        self.panel = Panel(self.ctx)
        self._build_menu()
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.icon = QSystemTrayIcon(self._icon_for("idle", 0), self)
            self.icon.setContextMenu(self.menu)
            self.icon.activated.connect(self._activated)
            self.icon.messageClicked.connect(self._message_clicked)
            self.icon.show()
        else:
            log.info("no system tray here; the panel opens with the shortcut only")
        self._wire()
        i18n.languageChanged.connect(self._on_language)
        self._language_wired = True
        self._refresh_state()
        self._start_update_checks()
        if not self.ctx.settings.onboarded:
            log.info("first start: opening setup")
            self.show_onboarding()

    def stop(self) -> None:
        """Take the icon away and close every window (called on quit)."""
        self._spin.stop()
        if self._update_timer is not None:
            self._update_timer.stop()
        self._done_timer.stop()
        # Nothing from the brain reaches the tray once it is going away.
        for signal, conn in self._wired:
            try:
                signal.disconnect(conn)
            except (RuntimeError, TypeError):
                pass
        self._wired.clear()
        if self._language_wired:  # connected in start(); disconnecting what never was only warns
            self._language_wired = False
            try:
                i18n.languageChanged.disconnect(self._on_language)
            except (RuntimeError, TypeError):
                pass
        if self.icon is not None:
            self.icon.hide()
        for w in (self.panel, self.onboarding, self.settings_window, self.history_window, self.examples_window,
                  self.outline, *self._allow_all_dialog):
            if w is not None:
                w.close()

    def _wire(self) -> None:
        b = self.bridge
        for signal, slot in (
            (b.showPanelRequested, lambda: self.show_panel("orb")),
            (b.showSettingsRequested, self.show_settings),
            (b.showHistoryRequested, self.show_history),
            (b.showHistoryAtRequested, self.show_history_at),
            (b.showOnboardingRequested, self.show_onboarding),
            (b.showExamplesRequested, self.show_examples),
            (b.askTextRequested, self._ask_again),
            (b.quitRequested, self.stop),
            (b.busyChanged, self._on_busy),
            (b.companionState, self._on_companion),
            (b.liveState, self._on_live),
            (b.liveMuted, self._on_muted),
            (b.privateChanged, self._on_private),
            (b.allowAllChanged, lambda _v: self._sync_menu()),
            (b.allowAllOffered, self.offer_allow_all),
            (b.showOpenModelsRequested, self.show_open_models),
            (b.shareChanged, self._on_share),
            (b.mouseHeld, self._on_mouse_held),
            (b.taskChanged, self._on_task),
            (b.confirmRequested, self._on_confirm),
            (b.confirmResolved, self._on_confirm_resolved),
            (b.notice, self._on_notice),
            (b.modeChanged, self._on_mode),
            (b.modeSelected, self._on_mode),
            (b.settingsChanged, self._on_settings),
            (b.settingsSaved, self._on_settings),
        ):
            self._wired.append((signal, signal.connect(slot)))
        hints = QGuiApplication.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(lambda *_: self._on_system_theme())

    # ------------------------------------------------------------------ menu
    def _build_menu(self) -> None:
        menu = SG.GlassMenu()
        self.menu = menu
        self._mode_actions = {}
        self.live_action = menu.addAction(tr("Start talking"))  # tr: starts a live conversation
        f = self.live_action.font()
        f.setBold(True)
        self.live_action.setFont(f)
        self.live_action.triggered.connect(self.bridge.liveToggleRequested)
        self.mute_action = menu.addAction(L.mute_words(False))
        self.mute_action.triggered.connect(self.bridge.muteToggleRequested)
        self.ask_action = menu.addAction(tr("Ask Voxling…"))  # tr: opens the panel to type a request
        self.ask_action.triggered.connect(lambda: self.show_panel("orb"))
        self.setup_action = menu.addAction(tr("Finish setting up…"))
        self.setup_action.triggered.connect(self.show_onboarding)
        self.examples_action = menu.addAction(tr("What can I say?"))  # tr: menu item; opens a list of example requests
        self.examples_action.triggered.connect(self.show_examples)
        self.share_action = menu.addAction(tr("Share only this window"))  # tr: menu item: Voxling then sees and acts only in the window the user was working in
        self.share_action.triggered.connect(self._toggle_share)
        menu.addSeparator()
        # A private conversation: nothing is saved and no memory is used; the second one also stays on this PC.
        self.private_action = menu.addAction(tr("Private conversation"))  # tr: menu item; turns private mode on or off
        self.private_action.setCheckable(True)
        self.private_action.setToolTip(tr("Nothing is saved on this PC and your memory is not used."))
        self.private_action.triggered.connect(lambda on: self.bridge.privateRequested.emit("on" if on else "off"))
        self.private_local_action = menu.addAction(tr("Private and on this PC only"))  # tr: menu item; private mode that also sends nothing online
        self.private_local_action.setCheckable(True)
        self.private_local_action.setToolTip(tr("Nothing is saved and nothing goes online. Needs an AI on this PC."))
        self.private_local_action.triggered.connect(
            lambda on: self.bridge.privateRequested.emit("local" if on else "off"))
        # Allow everything: on only through its warning; a click turns it off at once.
        self.allow_all_action = menu.addAction(tr(allow_all.NAME))
        self.allow_all_action.setCheckable(True)
        self.allow_all_action.setToolTip(tr("Voxling stops asking before risky actions. Money, passwords, personal "
                                            "data and security still ask."))
        self.allow_all_action.triggered.connect(self._toggle_allow_all)
        menu.setToolTipsVisible(True)

        self.mode_menu = menu.add_submenu(tr("How Voxling works"))
        group = QActionGroup(self.mode_menu)
        group.setExclusive(True)
        for mode in W.MODE_ORDER:
            act = self.mode_menu.addAction(W.mode_label(mode))
            act.setCheckable(True)
            act.setToolTip(W.mode_help(mode))
            act.setStatusTip(W.mode_help(mode))
            act.triggered.connect(lambda _=False, m=mode: self._pick_mode(m))
            group.addAction(act)
            self._mode_actions[mode] = act
        self.mode_menu.setToolTipsVisible(True)

        self.stop_action = menu.addAction(tr("Stop"))  # tr: menu item; stops what Voxling is doing
        self.stop_action.setEnabled(False)
        self.stop_action.triggered.connect(self.bridge.stopRequested)
        menu.addSeparator()
        self.history_action = menu.addAction(tr("History"))
        self.history_action.triggered.connect(self.show_history)
        self.settings_action = menu.addAction(tr("Settings"))
        self.settings_action.triggered.connect(lambda: self.show_settings(""))
        self.update_action = menu.addAction(tr("Download the new version of Voxling…"))  # tr: menu item, shown when a new version is out
        self.update_action.setVisible(False)
        self.update_action.triggered.connect(self._open_update)
        menu.addSeparator()
        self.quit_action = menu.addAction(tr("Quit Voxling"))
        self.quit_action.triggered.connect(self.bridge.quitRequested)
        self._style_menu()
        self._sync_menu()

    def _style_menu(self) -> None:
        p = W.pal()
        for m in (self.menu, getattr(self, "mode_menu", None)):
            if m is not None:
                m.setPalette(W.qpalette(p))
                m.update()

    def _sync_menu(self) -> None:
        if self.menu is None:
            return
        for mode, act in self._mode_actions.items():
            act.setChecked(mode == self._mode)
        self.mode_menu.setTitle(tr("How Voxling works: {mode}",  # tr: menu item opening the modes; {mode} is the current one, e.g. In the background
                                   mode=W.mode_label(self._mode)))
        active = self._busy or str(self._task.get("state", "")) in ("running", "waiting")
        self.stop_action.setEnabled(active)
        if active:
            self.stop_action.setText(tr("Stop what Voxling is doing"))  # tr: menu item while Voxling works
        else:
            self.stop_action.setText(tr("Stop"))  # tr: menu item; stops what Voxling is doing
        self.setup_action.setVisible(not self.ctx.settings.onboarded)
        share = getattr(self, "share_action", None)
        if share is not None:
            if self._share.get("shared"):
                share.setText(tr("Sharing only {app}: share the whole screen",  # tr: menu item while Voxling sees one window; {app} is an app such as Excel
                                 app=str(self._share.get("name") or "")))
            else:
                share.setText(tr("Share only this window"))  # tr: menu item: Voxling then sees and acts only in the window the user was working in
        self.live_action.setVisible(self.ctx.settings.interaction != "push" and not self._private[1])
        if L.is_on(self._live):
            self.live_action.setText(tr("End conversation"))  # tr: menu item; ends the live conversation
        else:
            self.live_action.setText(tr("Start talking"))  # tr: starts a live conversation
        self.mute_action.setVisible(L.is_on(self._live))
        self.mute_action.setText(L.mute_words(self._muted))
        on, local = self._private
        self.private_action.setChecked(on and not local)
        self.private_local_action.setChecked(on and local)
        allowed = allow_all.active(self.ctx.settings)
        self.allow_all_action.setChecked(allowed)
        self.allow_all_action.setText(tr("Allow everything is on: turn it off") if allowed  # tr: menu item while the setting "Allow everything" is on; clicking it turns it off
                                      else tr(allow_all.NAME))
        latest = self.updates.latest if self.updates is not None else None
        self.update_action.setVisible(latest is not None)
        if latest is not None:
            self.update_action.setText(tr("Download Voxling {version}…",  # tr: menu item when a new version is out; {version} is like 0.2.0
                                          version=latest.version))

    # ------------------------------------------------------------------ updates
    def _start_update_checks(self) -> None:
        try:
            from . import updates

            self.updates = updates.checker(self.ctx.version)
            self.updates.changed.connect(self._on_update)
        except Exception:
            log.exception("the update check is unavailable")
            return
        self._update_timer = QTimer(self)
        self._update_timer.setInterval(UPDATE_RECHECK_MS)
        self._update_timer.timeout.connect(self._check_updates)
        self._update_timer.start()
        QTimer.singleShot(UPDATE_FIRST_CHECK_MS, self, self._check_updates)

    def _check_updates(self) -> None:
        if self.updates is not None:
            self.updates.check_if_due(self.ctx.settings)

    def _on_update(self) -> None:
        self._sync_menu()
        update = self.updates.announce_once() if self.updates is not None else None
        if update is None or self.icon is None:
            return
        self._last_toast_kind = "update"
        self.icon.showMessage(tr("A new version of Voxling is ready"),  # tr: title of a Windows notification
                              tr("Voxling {version} is available. Click here to download it.", version=update.version),
                              QSystemTrayIcon.MessageIcon.Information, 15000)

    def _open_update(self) -> None:
        latest = self.updates.latest if self.updates is not None else None
        if latest is not None:
            W.open_url(latest.download_url)

    def _message_clicked(self) -> None:
        if self._last_toast_kind == "update":
            self._open_update()
        else:
            self.show_panel("orb")

    def _pick_mode(self, mode: str) -> None:
        if self.panel is None:
            return
        if not self.panel.request_mode(mode):
            # Using the mouse needs the one-time consent: show the question in the panel.
            self.show_panel("orb")
        self._sync_menu()

    # ------------------------------------------------------------------ windows
    def show_panel(self, where: str = "orb") -> None:
        if self.panel is not None:
            self.panel.open(where)
            self._error = False
            self._refresh_state()

    def toggle_panel(self) -> None:
        if self.panel is None:
            return
        if self.panel.isVisible():
            self.panel.hide()
        elif time.monotonic() - self.panel.last_hidden < 0.35:
            # The click that reached the tray already closed the panel by taking focus from it.
            return
        else:
            self.show_panel("orb")

    def show_onboarding(self) -> None:
        if self.onboarding is None:
            from .onboarding import Onboarding

            self.onboarding = Onboarding(self.ctx)
        elif not self.onboarding.isVisible():
            self.onboarding.restart()
        self.onboarding.present()

    def show_settings(self, page: str = "") -> None:
        if self.settings_window is None:
            from .settings import SettingsWindow

            self.settings_window = SettingsWindow(self.ctx)
        self.settings_window.open_page(page)
        self.settings_window.present()

    def show_open_models(self) -> None:
        """The open models guide, to set up an AI on this PC (for a private conversation kept here)."""
        from .open_models_guide import open_guide

        self._guide = open_guide(self.ctx, "")
        self._guide.present()

    def _on_private(self, on: bool, local: bool) -> None:
        self._private = (bool(on), bool(on and local))
        self._refresh_state()

    def _toggle_allow_all(self, _checked: bool = False) -> None:
        """The menu item: off at once when it is on; otherwise its warning opens (only that turns it on)."""
        from .allow_all_dialog import turn_off

        if allow_all.active(self.ctx.settings):
            turn_off(self.ctx)
        else:
            self.offer_allow_all()
        self._sync_menu()

    def offer_allow_all(self) -> None:
        """Show the Allow everything warning (from the menu, Settings, or "allow everything" said aloud)."""
        from .allow_all_dialog import offer

        try:
            offer(self.ctx, self._allow_all_dialog)
        except Exception:
            log.exception("the Allow everything warning could not be shown")

    def private_state(self) -> tuple[bool, bool]:
        return self._private

    def show_history(self) -> None:
        if self.history_window is None:
            from .history import HistoryWindow

            self.history_window = HistoryWindow(self.ctx)
            self.history_window.askAgain.connect(self._ask_again)
            self.history_window.saveAsWorkflow.connect(self._workflow_draft)
        self.history_window.reload()
        self.history_window.present()

    def show_history_at(self, started: float) -> None:
        """History, at the run that started about ``started`` (a conversation in the spending window)."""
        self.show_history()
        if self.history_window is not None:
            self.history_window.show_run_near(started)

    def _workflow_draft(self, draft: dict) -> None:
        """History's "Save as workflow": the run's steps in Settings > Workflows, to check and name."""
        self.show_settings("workflows")
        if self.settings_window is not None:
            self.settings_window.workflows.open_draft(draft)

    def show_examples(self) -> None:
        """"What can I say?": a click on one puts it in the panel's ask box."""
        if self.examples_window is None or not _alive(self.examples_window):
            from .help_window import ExamplesWindow

            self.examples_window = ExamplesWindow(self.ctx)
            self.examples_window.picked.connect(self._ask_again)
        self.examples_window.present()

    def _ask_again(self, text: str) -> None:
        self.show_panel("orb")
        if self.panel is not None:
            self.panel.set_text(text)

    def windows(self) -> list:
        return [w for w in (self.panel, self.onboarding, self.settings_window, self.history_window,
                            self.examples_window) if w is not None]

    # ------------------------------------------------------------------ state
    def state(self) -> str:
        return self._state

    def tooltip(self) -> str:
        text = self._state_text()
        # The installed Voxling looks the same and can be older: the one started from the code says so.
        full = text if frozen.is_frozen() else f"{text}\n{W.test_version_text()}"
        return full if len(full) <= TOOLTIP_MAX else text

    def _state_text(self) -> str:
        talk = self.ctx.settings.hotkey_talk
        push = self.ctx.settings.interaction == "push" or self._private[1]
        title = str(self._task.get("title", "")).strip()
        if len(title) > 48:
            title = title[:47].rstrip() + "…"
        # Tooltips of the tray icon; {keys} is a shortcut such as Ctrl+Win.
        if self._state == "listening":
            if push:
                return tr("Voxling: listening. Let go when you are done.")  # tr: tray icon tooltip
            if talk:
                return tr("Voxling: in a conversation ({state}). Press {keys} to end it.",  # tr: tray icon tooltip; {state} is e.g. listening, {keys} a shortcut such as Ctrl+Win
                          state=L.live_words(self._live).lower(), keys=W.display_combo(talk))
            return tr("Voxling: in a conversation. Click to see it.")  # tr: tray icon tooltip
        if self._state == "attention":
            return tr("Voxling: waiting for your answer.")  # tr: tray icon tooltip
        if self._state == "busy":
            if title:  # the user's own request, as typed
                return tr("Voxling: working on “{request}”. Press Esc twice to stop.",  # tr: tray icon tooltip; {request} is the user's request
                          request=title)
            return tr("Voxling: working. Press Esc twice to stop.")  # tr: tray icon tooltip
        if self._state == "error":
            return tr("Voxling: the last request did not finish. Click to see why.")  # tr: tray icon tooltip
        if self._state == "done":
            return tr("Voxling: done.")  # tr: tray icon tooltip
        if self._private[0]:
            return tr("Voxling: private conversation. Nothing is saved.")  # tr: tray icon tooltip while private mode is on
        if talk and push:
            return tr("Voxling: idle. Hold {keys} to talk.", keys=W.display_combo(talk))  # tr: tray icon tooltip; {keys} is a shortcut such as Ctrl+Win
        if talk:
            return tr("Voxling: idle. Press {keys} to start talking.",  # tr: tray icon tooltip; {keys} is a shortcut such as Ctrl+Win
                      keys=W.display_combo(talk))
        return tr("Voxling: idle. Click to ask.")  # tr: tray icon tooltip

    def _compute_state(self) -> str:
        task_state = str(self._task.get("state", ""))
        if self._companion == "listening" or self._live in ("connecting", "listening", "hearing", "speaking"):
            return "listening"
        if self._confirms or task_state == "waiting" or self._live == "reconnecting":
            return "attention"
        if self._busy or task_state == "running" or self._live in ("thinking", "acting"):
            return "busy"
        if self._error:
            return "error"
        if self._done:
            return "done"
        return "idle"

    def _refresh_state(self) -> None:
        self._state = self._compute_state()
        if self._state == "busy" and motion.enabled():
            if not self._spin.isActive() and self.icon is not None:
                self._spin.start()
        else:
            self._spin.stop()
            self._frame = 0
        if self.icon is not None:
            self.icon.setIcon(self._icon_for(self._state, self._frame))
            self.icon.setToolTip(self.tooltip())
        self._sync_menu()

    def _icon_for(self, state: str, frame: int) -> QIcon:
        key = (state, frame if state == "busy" else 0)
        if key not in self._icons:
            self._icons[key] = W.tray_icon(*key)
        return self._icons[key]

    def _next_frame(self) -> None:
        self._frame = (self._frame + 1) % _BUSY_FRAMES
        if self.icon is not None:
            self.icon.setIcon(self._icon_for("busy", self._frame))

    # ------------------------------------------------------------------ bridge reactions
    def _activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.toggle_panel()

    def _on_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        if busy:
            self._error = False
        self._refresh_state()

    def _on_companion(self, state: str, _label: str) -> None:
        self._companion = state
        self._refresh_state()

    def _on_live(self, state: str, _label: str) -> None:
        self._live = state if state in L.ON_STATES or state in ("off", "error") else "off"
        if not L.is_on(self._live):
            self._muted = False  # the conversation ended: nothing is muted any more
        if state == "error":
            self._error = not self._panel_open()
        self._refresh_state()

    def _toggle_share(self) -> None:
        self.bridge.shareRequested.emit("screen" if self._share.get("shared") else "window")

    def _on_share(self, state: dict) -> None:
        self._share = dict(state) if isinstance(state, dict) else {"shared": False}
        self._sync_menu()
        try:
            if self.outline is None and self._share.get("shared"):
                from .share_outline import ShareOutline

                self.outline = ShareOutline(self.ctx)
            if self.outline is not None:
                self.outline.set_state(self._share)
        except Exception:
            log.warning("the outline of the shared window could not be shown", exc_info=True)

    def _on_mouse_held(self, state: dict) -> None:
        held = isinstance(state, dict) and bool(state.get("held"))
        try:
            if self.mouse_marker is None and held:
                from .mouse_marker import MouseMarker

                self.mouse_marker = MouseMarker(self.ctx)
            if self.mouse_marker is not None:
                self.mouse_marker.set_state({"held": held})
        except Exception:
            log.warning("the mouse marker could not be shown", exc_info=True)

    def _on_muted(self, muted: bool) -> None:
        self._muted = bool(muted) and L.is_on(self._live)
        self._sync_menu()

    def muted(self) -> bool:
        return self._muted

    def _on_task(self, task: dict) -> None:
        if not isinstance(task, dict):
            return
        before = str(self._task.get("state", "")) if self._task.get("id") == task.get("id") else ""
        self._task = dict(task)
        state = str(task.get("state", ""))
        if state in ("running", "waiting"):
            self._error = False
        if state in ("done", "failed", "stopped"):
            self._confirms.clear()
        if state == "done" and before != "done":
            self._done = True
            self._done_timer.start()
        elif state in ("running", "waiting", "failed"):
            self._done = False
        if state == "failed" and before != "failed":
            self._error = not self._panel_open()
            # The summary comes from voxling/brain (English, or the model's words): through tr; the
            # title is the user's own request, shown as typed.
            summary = tr(str(task.get("summary", "")).strip())
            title = str(task.get("title", "")).strip()
            self._toast("error", tr("Voxling could not finish"),  # tr: title of a Windows notification
                        summary or title or tr("The request did not finish."))
        self._refresh_state()

    def _done_over(self) -> None:
        self._done = False
        self._refresh_state()

    def _on_confirm(self, confirm: dict) -> None:
        if isinstance(confirm, dict) and confirm.get("id"):
            self._confirms.add(str(confirm["id"]))
            self._refresh_state()

    def _on_confirm_resolved(self, confirm_id: str) -> None:
        self._confirms.discard(str(confirm_id))
        self._refresh_state()

    def _on_notice(self, level: str, message: str, hint: str) -> None:
        if level not in ("warn", "error"):
            return
        if level == "error" and not self._panel_open():
            self._error = True
            self._refresh_state()
        # message and hint: English from voxling/controller.py (and voxling/brain through it), through tr.
        if branding.is_subscriber(self.ctx):
            message, hint = branding.neutral_notice(message, hint)  # a subscriber never reads a service's name
        body = " ".join(tr(part) for part in (message.strip(), hint.strip()) if part)
        if level == "warn":
            title = tr("Voxling needs your attention")  # tr: title of a Windows notification
        else:
            title = tr("Voxling ran into a problem")  # tr: title of a Windows notification
        self._toast(level, title, body)

    def _panel_open(self) -> bool:
        return self.panel is not None and self.panel.isVisible()

    def _toast(self, level: str, title: str, body: str) -> None:
        """A balloon, only when the panel is closed, and not twice in a row."""
        if self._panel_open() or not body:
            return
        now = time.monotonic()
        if now - self._last_toast < 3.0:
            return
        self._last_toast = now
        self._last_toast_kind = "notice"
        self.toasts.append((level, title, body))
        if self.icon is not None:
            kind = QSystemTrayIcon.MessageIcon.Critical if level == "error" else QSystemTrayIcon.MessageIcon.Warning
            self.icon.showMessage(title, body, kind, 9000)

    def _on_mode(self, mode: str) -> None:
        if mode in W.MODE_ORDER:
            self._mode = mode
            self._sync_menu()

    def _on_settings(self) -> None:
        i18n.apply_settings(self.ctx.settings)  # nothing happens unless the language changed
        motion.set_preference(self.ctx.settings.motion)
        name = theme.palette(self.ctx.settings.theme).name
        if name != self._theme_name:
            self._retheme()
        if self.icon is not None:
            self.icon.setToolTip(self.tooltip())
        self._sync_menu()

    def _on_system_theme(self) -> None:
        if self.ctx.settings.theme == "system":
            self._retheme()

    def _retheme(self) -> None:
        self._theme_name = W.use_theme(self.ctx.settings.theme).name
        self._style_menu()
        for w in self.windows():
            w.apply_theme()

    # ------------------------------------------------------------------ a new language
    def _on_language(self, _code: str = "") -> None:
        # Later, not now: the change may come from inside a Settings control's own handler,
        # and that control's window is about to be rebuilt.
        if not self._retranslate_pending:
            self._retranslate_pending = True
            QTimer.singleShot(0, self._retranslate_later)

    def _retranslate_later(self) -> None:
        if self._retranslate_pending:
            self.retranslate()

    def retranslate(self) -> None:
        """Show everything in the current language: a new menu and tooltip, and
        every window built again. A window that was open opens again where it
        was (same page or step); one that was hidden is made next time it is needed."""
        self._retranslate_pending = False
        active = QApplication.activeWindow()
        focus_next = None

        if self.menu is not None:
            old_menu = self.menu
            self._build_menu()
            if self.icon is not None:
                self.icon.setContextMenu(self.menu)
            if _alive(old_menu):
                old_menu.hide()
                old_menu.deleteLater()
        if self.icon is not None:
            self.icon.setToolTip(self.tooltip())

        old_panel = self.panel
        if old_panel is not None:
            new = self._rebuild_panel(old_panel)
            if active is not None and active is old_panel:
                focus_next = new

        old = self.settings_window
        self.settings_window = None
        if _alive(old):
            shown, geom, page = old.isVisible(), old.geometry(), old.page()
            _drop(old)
            if shown:
                self.show_settings(page)
                self.settings_window.setGeometry(geom)
                if active is old:
                    focus_next = self.settings_window

        old = self.history_window
        self.history_window = None
        if _alive(old):
            shown, geom = old.isVisible(), old.geometry()
            _drop(old)
            if shown:
                self.show_history()
                self.history_window.setGeometry(geom)
                if active is old:
                    focus_next = self.history_window

        old = self.examples_window
        self.examples_window = None
        if _alive(old):
            shown, geom = old.isVisible(), old.geometry()
            _drop(old)
            if shown:
                self.show_examples()
                self.examples_window.setGeometry(geom)
                if active is old:
                    focus_next = self.examples_window

        old = self.onboarding
        self.onboarding = None
        if _alive(old):
            shown, geom, step = old.isVisible(), old.geometry(), old.step()
            _drop(old)
            if shown:
                self.show_onboarding()
                ob = self.onboarding
                # Straight to the same step: no gate is passed again and nothing is decided
                # (going "next" through the consent step would allow it).
                jump = getattr(ob, "_show_step", None)
                if jump is not None:
                    jump(step)
                else:
                    ob.go_to(step)
                ob.setGeometry(geom)
                if active is old:
                    focus_next = ob

        if focus_next is not None:
            # The window that had the keyboard before (usually Settings, where the language was picked).
            focus_next.raise_()
            focus_next.activateWindow()
        self._refresh_state()

    def _rebuild_panel(self, old: Panel) -> Panel:
        """A new panel in the current language that carries on where ``old`` was."""
        if not _alive(old):
            self.panel = Panel(self.ctx)
            return self.panel
        shown, pos, moved = old.isVisible(), old.pos(), old._moved_by_user or old.pin.isChecked()
        new = Panel(self.ctx)
        new.carry_over(old)  # the mode, task, notices, conversation and typed text it showed
        # What the tray knows, in case the old panel missed it.
        if self._mode != new.current_mode():
            new._on_mode_changed(self._mode)
        if self._task and str(self._task.get("state", "")) in ("running", "waiting") \
                and new.task_card.task_id() != str(self._task.get("id", "")):
            new._on_task(dict(self._task))
        if L.is_on(self._live) and not L.is_on(new.live_state()):
            new._on_live_state(self._live, "")
        if L.is_on(self._live) and self._muted != new.is_muted():
            new._on_muted(self._muted)
        _drop(old)
        self.panel = new
        if shown:
            new.open(new._where)
            if moved:
                new.move(pos)
                new.moved_by_user()
        return new
