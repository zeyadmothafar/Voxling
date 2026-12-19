"""Help for later: "What can I say?" and the tips shown the first few times
something new happens.

``ExamplesWindow`` lists requests that work well, by kind. A click puts one in
the ask box; saying it works just as well. It opens from the panel, the tray
menu, the last setup step and an empty History.

``TipBook`` decides whether a tip is due. Each tip is shown once, never two in
the same few minutes, and none once the user turns tips off in Settings >
General. What has been shown is kept in ``ui_state.json`` (only tip names).
"""
from __future__ import annotations

import time

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from . import widgets as W
from .bridge import AppContext
from .i18n import N_, tr

# The first three are the ones setup and the panel suggest: they work with the
# key Voxling starts with and show seeing, doing and making.
FIRST_THINGS: tuple[str, ...] = (
    N_("What's on my screen?"),  # tr: an example of something to say to Voxling
    N_("Open Notepad and write a shopping list"),  # tr: an example of something to say to Voxling
    N_("Make a small Excel sheet of my weekly expenses"),  # tr: an example of something to say to Voxling
)

# (heading, examples). English here, shown through tr().
EXAMPLE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (N_("Your screen"), (  # tr: a heading over example requests
        N_("What's on my screen?"),  # tr: an example of something to say to Voxling
        N_("Explain this error message"),  # tr: an example of something to say to Voxling
        N_("Summarise this page in three lines"),  # tr: an example of something to say to Voxling
    )),
    (N_("Apps and files"), (  # tr: a heading over example requests
        N_("Open Notepad and write a shopping list"),  # tr: an example of something to say to Voxling
        N_("Open my Downloads folder and sort by date"),  # tr: an example of something to say to Voxling
        N_("Find the PDF I downloaded yesterday"),  # tr: an example of something to say to Voxling
    )),
    (N_("Office"), (  # tr: a heading over example requests (Word, Excel, PowerPoint)
        N_("Make a small Excel sheet of my weekly expenses"),  # tr: an example of something to say to Voxling
        N_("Write a short thank-you letter in Word"),  # tr: an example of something to say to Voxling
        N_("Make a five-slide presentation about healthy breakfasts"),  # tr: an example of something to say to Voxling
    )),
    (N_("The web"), (  # tr: a heading over example requests
        N_("What's the weather tomorrow?"),  # tr: an example of something to say to Voxling
        N_("Play relaxing music on YouTube"),  # tr: an example of something to say to Voxling
    )),
    (N_("Learn your PC"), (  # tr: a heading over example requests
        N_("Show me how to take a screenshot"),  # tr: an example of something to say to Voxling
        N_("Show me how to change my wallpaper"),  # tr: an example of something to say to Voxling
        N_("Turn the volume down a little"),  # tr: an example of something to say to Voxling
    )),
    (N_("For fun"), (  # tr: a heading over example requests
        N_("Draw a cat in Paint"),  # tr: an example of something to say to Voxling
        N_("Tell me a short joke"),  # tr: an example of something to say to Voxling
    )),
)


# The small badges on the orb's rim, in the order they are explained here: (kind, what it means).
BADGE_LINES: tuple[tuple[str, str], ...] = (
    ("allow_all", N_("Allow everything is on: Voxling acts without asking. Money and passwords still ask.")),  # tr: help line beside the orange lightning badge on the orb
    ("private", N_("Private conversation: nothing is saved.")),  # tr: help line beside the orange shield badge on the orb
    ("camera", N_("Voxling can see your camera.")),  # tr: help line beside the red camera badge on the orb
)


class BadgeIcon(QWidget):
    """One of the orb's badges, drawn the way the orb draws it, beside its help line."""

    SIZE = 22

    def __init__(self, kind: str) -> None:
        super().__init__()
        self.kind = kind
        self.setFixedSize(QSize(self.SIZE, self.SIZE))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def paintEvent(self, _event) -> None:  # noqa: N802
        from .overlay_paint import paint_allow_all_badge, paint_camera_badge, paint_private_badge

        paint = {"allow_all": paint_allow_all_badge, "private": paint_private_badge,
                 "camera": paint_camera_badge}[self.kind]
        p = QPainter(self)
        paint(p, (1.0, 1.0, 20.0, 20.0))
        p.end()


def all_examples() -> list[str]:
    return [text for _heading, texts in EXAMPLE_GROUPS for text in texts]


class ExamplesWindow(W.Window):
    """Things to say, by kind. ``picked`` carries the chosen one, in the interface language."""

    picked = Signal(str)

    def __init__(self, ctx: AppContext):
        super().__init__(ctx, tr("What can I say?"), (600, 620), (520, 480))
        self.bridge = ctx.bridge
        root = QVBoxLayout(self.body)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        top = QHBoxLayout()
        top.setContentsMargins(*((12, 14, 24, 0) if self.isRightToLeft() else (24, 14, 12, 0)))
        top.setSpacing(10)
        top.addWidget(W.Mark(22))
        top.addWidget(W.label(tr("What can I say?"), "strong"))
        top.addStretch(1)
        top.addWidget(self.caption_buttons(minimise=False))
        root.addLayout(top)
        self.header_height = 60

        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(36, 6, 36, 20)
        lay.setSpacing(10)
        lay.addWidget(W.label(tr("Talk to Voxling the way you would to a person. These work well to start with."),
                              "lead", wrap=True))
        keys = W.display_combo(ctx.settings.hotkey_talk) if ctx.settings.hotkey_talk else ""
        self.how = W.label(
            tr("Press {keys} and say one, or click one to put it in the ask box.", keys=keys)  # tr: {keys} is a shortcut such as Ctrl+Win
            if keys else tr("Click one to put it in the ask box, or click the orb and say it."), "muted", wrap=True)
        lay.addWidget(self.how)
        lay.addSpacing(4)
        self.buttons: list[W.GlassButton] = []
        for heading, texts in EXAMPLE_GROUPS:
            lay.addWidget(W.label(tr(heading), "section", wrap=True))
            for text in texts:
                shown = tr(text)
                b = W.button(shown, "example", tr("Put this in the box"))
                b.clicked.connect(lambda _=False, t=shown: self._pick(t))
                self.buttons.append(b)
                lay.addWidget(b)
            lay.addSpacing(4)
        lay.addWidget(W.label(tr("Signs on the orb"), "section", wrap=True))  # tr: a heading over what the small badges on Voxling's orb mean
        self.badge_lines: list = []
        for kind, text in BADGE_LINES:
            row = QHBoxLayout()
            row.setSpacing(10)
            row.addWidget(BadgeIcon(kind), 0, Qt.AlignmentFlag.AlignTop)
            line = W.label(tr(text), "", wrap=True)
            self.badge_lines.append(line)
            row.addWidget(line, 1)
            lay.addLayout(row)
        lay.addWidget(W.label(tr("Point at a sign to see what it means. Click it to change it."), "muted", wrap=True))  # tr: below the help lines about the badges on the orb
        lay.addSpacing(4)
        lay.addWidget(W.label(
            tr("Voxling asks before anything risky, and Esc twice stops it at any time."), "caption", wrap=True))
        lay.addStretch(1)
        self.area = W.scroll_area(inner)
        root.addWidget(self.area, 1)

        self.apply_theme()
        W.register_window(ctx, self)

    def _pick(self, text: str) -> None:
        self.picked.emit(text)
        self.close()


# --------------------------------------------------------------------------- tips

# id -> (the tip, English; shown through tr()). Short and calm: one thing each.
TIPS: dict[str, str] = {
    "conversation": N_("Talk normally, the way you would to a person. When you stop talking for a minute, "
                       "the conversation ends by itself."),
    "confirm": N_("Voxling asks before anything risky. Say yes or click Allow to go ahead; say no, or just wait, "
                  "and nothing happens."),
    "failed": N_("When something goes wrong, tell Voxling what you see, or pick Show me how and do it together."),
    "typed": N_("You can also just talk: click the orb, or use the talk shortcut."),
    "mouse": N_("Move your mouse at any time to take over. Esc twice stops everything."),
}
TIP_GAP_S = 180.0  # never two tips closer together than this


class TipBook:
    """Which tips have been shown. One instance per panel; state lives in ui_state.json."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        state = W.load_ui_state()
        seen = state.get("tips_seen", [])
        self._seen: set[str] = {str(s) for s in seen} if isinstance(seen, list) else set()
        self._last = 0.0

    def seen(self, tip: str) -> bool:
        return tip in self._seen

    def due(self, tip: str, now: float | None = None) -> bool:
        """Should ``tip`` be shown now? (It is not marked shown until ``shown``.)"""
        now = time.monotonic() if now is None else now
        if not self.enabled or tip not in TIPS or tip in self._seen:
            return False
        return self._last == 0.0 or now - self._last >= TIP_GAP_S

    def shown(self, tip: str, now: float | None = None) -> None:
        self._seen.add(tip)
        self._last = time.monotonic() if now is None else now
        W.save_ui_state(tips_seen=sorted(self._seen))

    def text(self, tip: str) -> str:
        return tr(TIPS[tip]) if tip in TIPS else ""


def first_success_pending() -> bool:
    """True until the first finished job has been celebrated."""
    return not bool(W.load_ui_state().get("first_success", False))


def mark_first_success() -> None:
    W.save_ui_state(first_success=True)


__all__ = ["EXAMPLE_GROUPS", "FIRST_THINGS", "ExamplesWindow", "TIPS", "TipBook", "all_examples",
           "first_success_pending", "mark_first_success"]
