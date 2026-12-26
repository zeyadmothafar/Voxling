"""The open-source notices: ``NOTICE`` and ``LICENSE``, to read inside Voxling.

It opens from Settings > About. Both files have no extension, so Windows may not know how to open
them, and every copy of Voxling must carry them where its user can find them. The texts are shown as
they are: in English and left to right, whatever the interface language.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QPlainTextEdit, QVBoxLayout

from ..core.frozen import licence_text
from . import shell_glass as SG
from . import theme
from . import widgets as W
from .bridge import AppContext
from .i18n import tr


def notices_text() -> str:
    """Both files, the notices first. "" when either is missing from this copy."""
    notice, licence = licence_text("NOTICE").strip(), licence_text("LICENSE").strip()
    if not notice or not licence:
        return ""
    return f"{notice}\n\n\nVoxling's own licence\n---------------------\n\n{licence}\n"


class NoticesWindow(W.Window):
    """The licence texts, read-only: they can be scrolled, selected and copied."""

    def __init__(self, ctx: AppContext):
        super().__init__(ctx, tr("Open-source notices"), (760, 680), (520, 400))
        root = QVBoxLayout(self.body)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        top = QHBoxLayout()
        top.setContentsMargins(*((12, 14, 24, 0) if self.isRightToLeft() else (24, 14, 12, 0)))
        top.setSpacing(10)
        top.addWidget(W.Mark(22))
        top.addWidget(W.label(tr("Open-source notices"), "strong"))
        top.addStretch(1)
        top.addWidget(self.caption_buttons(minimise=False))
        root.addLayout(top)
        self.header_height = 60

        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                          | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.text.setAccessibleName(tr("Open-source notices"))
        self.text.setTabChangesFocus(True)
        self.text.setLayoutDirection(Qt.LayoutDirection.LeftToRight)  # English, also in an Arabic window
        self.text.setPlainText(notices_text() or tr("The licence files are missing from this copy of Voxling. "
                                                    "You can read them on the project page."))
        SG.glass_scrollbars(self.text)
        inner = QVBoxLayout()
        inner.setContentsMargins(24, 12, 24, 24)
        inner.addWidget(self.text)
        root.addLayout(inner, 1)

        self.apply_theme()
        self.text.setFocus()
        W.register_window(ctx, self)

    def apply_theme(self) -> None:
        super().apply_theme()
        p = theme.palette(self.ctx.settings.theme)
        mono = theme.font(mono=True).family()  # the files line their columns up with spaces
        self.text.setStyleSheet(
            f"QPlainTextEdit {{ font-family: \"{mono}\"; font-size: 9.5pt; background: {p.surface}; border: 2px solid {p.border}; "
            f"border-radius: {theme.R_CONTROL}px; padding: 8px; }}"
            f"QPlainTextEdit:focus {{ border-color: {p.accent}; }}"
        )
