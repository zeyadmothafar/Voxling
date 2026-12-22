"""macOS Qt appearance and the bundled Voxling typefaces."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import QApplication

from ..ui.theme import BRAND, DARK, LIGHT, R_CONTROL, TAJAWAL, Palette, load_fonts


def system_palette() -> Palette:
    app = QGuiApplication.instance()
    if app is not None and app.styleHints().colorScheme() == Qt.ColorScheme.Light:
        return LIGHT
    return DARK


def prepare_fonts(app: QApplication) -> None:
    """Keep native macOS Latin typography and register Tajawal for Arabic."""
    font = QFont(app.font())
    font.setPointSizeF(10.5)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    if load_fonts():
        families = font.families()
        if TAJAWAL not in families:
            font.setFamilies([*families, TAJAWAL])
    app.setFont(font)


def _stylesheet(pal: Palette) -> str:
    focus = pal.accent
    return f"""
QWidget {{ color: {pal.text}; font-size: 10.5pt; }}
QWidget#window, QDialog, QMessageBox {{ background: {pal.bg}; }}
QLabel#brand {{ font-weight: 600; font-size: 16pt; }}
QLabel#sub, QLabel#note {{ color: {pal.text_muted}; font-size: 9.5pt; }}
QLabel#status {{ color: {pal.accent}; font-weight: 600; }}
QPushButton, QComboBox {{
    background: {pal.surface}; padding: 7px 12px; min-height: 18px;
    border-radius: {R_CONTROL}px; border: 1px solid {pal.border};
}}
QPushButton:hover, QComboBox:hover {{ background: {pal.surface_hover}; }}
QPushButton#primary {{
    background: {pal.accent}; color: {pal.accent_text};
    border-color: {pal.accent}; font-weight: 600;
}}
QPushButton#primary:hover {{ background: {pal.accent_hover}; border-color: {pal.accent_hover}; }}
QLineEdit, QTextEdit {{
    border: 1px solid {pal.border}; border-radius: {R_CONTROL}px;
    background: {pal.surface}; padding: 8px 12px;
    selection-background-color: {pal.accent}; selection-color: {pal.accent_text};
}}
QTextEdit {{ font-size: 11.5pt; }}
QLineEdit {{ min-height: 18px; }}
QPushButton:focus, QPushButton#primary:focus, QLineEdit:focus, QTextEdit:focus, QComboBox:focus {{
    border-color: {focus};
}}
QPushButton#primary:focus {{ border-color: {pal.text}; }}
QPushButton:disabled, QPushButton#primary:disabled, QComboBox:disabled, QLineEdit:disabled {{
    color: {pal.text_muted}; background: {pal.bg}; border-color: {pal.border};
}}
QCheckBox:disabled {{ color: {pal.text_muted}; }}
QCheckBox::indicator {{
    width: 16px; height: 16px; border-radius: 6px; border: 1px solid {pal.text_muted};
}}
QCheckBox::indicator:checked {{ background: {BRAND}; border: 2px solid {pal.accent_text}; }}
QCheckBox::indicator:focus {{ border-color: {focus}; }}
QCheckBox::indicator:disabled {{ border-color: {pal.border}; }}
QCheckBox {{ spacing: 8px; padding: 4px 0; }}
QComboBox QAbstractItemView {{
    background: {pal.surface}; border: 1px solid {pal.border};
    selection-background-color: {pal.surface_hover}; selection-color: {pal.text};
}}
QToolTip {{ background: {pal.surface}; color: {pal.text}; border: 1px solid {pal.border}; padding: 4px 8px; }}
*[script="arabic"] {{ font-family: "Tajawal"; }}
"""


STYLE = _stylesheet(DARK)


def window_style() -> str:
    """The control stylesheet using the desktop's current color scheme."""
    pal = system_palette()
    return STYLE if pal is DARK else _stylesheet(pal)
