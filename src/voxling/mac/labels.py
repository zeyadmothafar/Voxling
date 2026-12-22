"""The Mac window's words in the interface language (the shared catalogues of ``ui.i18n``)."""
from __future__ import annotations

from typing import Callable

from ..ui.i18n import tr

# Interface language -> the name the providers' instructions use for it.
LANGUAGES = {"en": "English", "ar": "Arabic", "fr": "French", "es": "Spanish", "nl": "Dutch"}

# Commands to try. ``actions.match_action`` must know them, so they are not left to a translator.
EXAMPLES = {
    "en": ("Open Notes", "Open Downloads", "افتح الحاسبة"),
    "ar": ("افتح الملاحظات", "افتح التنزيلات", "افتح الحاسبة"),
    "fr": ("Ouvre Notes", "Ouvre Téléchargements", "Ouvre Calculette"),
    "es": ("Abre Notas", "Abre Descargas", "Abre Calculadora"),
    "nl": ("Open Notities", "Open Downloads", "Open Rekenmachine"),
}


class Words:
    """Texts that stay on the screen: said once here, and again in the new language when it changes."""

    def __init__(self) -> None:
        self._said: list[tuple[Callable[[str], object], str]] = []

    def put(self, setter: Callable[[str], object], text: str) -> None:
        self._said.append((setter, text))
        setter(tr(text))

    def refresh(self) -> None:
        for setter, text in self._said:
            setter(tr(text))
