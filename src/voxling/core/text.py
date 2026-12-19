"""Sentences for the user, written outside the UI.

The brain, the voice code and the controller write what users read (notices,
errors, step results, status lines) in English. They must not import Qt or the
UI, so they only *mark* that text; ``voxling.ui.i18n.tr`` translates it where it
is shown::

    from ..core.text import N_, fmt

    hint = N_("Check your internet connection.")            # a fixed sentence
    message = fmt("Could not reach {service}.", service=label)  # a sentence with values

``N_`` returns its argument unchanged. ``fmt`` returns a ``Message``: a ``str``
equal to the English sentence (so logs, tests, comparisons and anything sent to
a model see exactly the English), which also remembers its template and
values. ``tr`` translates the template and then fills in the values, so the
sentence reaches translators whole and a translation can move the values.

``fmt_n(one, many, n)`` is a count (``tr_n`` picks the form). ``join(a, b)``
puts whole sentences side by side (a message and its hint); each part is
translated on its own. ``marked(text)`` makes a string marked with ``N_``
elsewhere (a constant) count as translatable where it is used as a value.

Text crosses threads through Qt signals typed ``str`` and ``dict``, which hand
the slot a plain ``str``, and ``str(exception)`` is plain too. So every
``Message`` with values is also remembered here by its English text for a
while (``recall``), and ``tr`` finds it again from the plain string.

The extractor (``python -m voxling.ui.i18n --extract``) collects every literal
passed to ``N_``, ``fmt`` and ``fmt_n`` anywhere in ``src/voxling``. A comment
``# tr: <note>`` on the line adds a note for translators.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any

__all__ = ["Message", "N_", "fmt", "fmt_n", "join", "marked", "clip", "recall"]

_KEEP = 2048  # how many recent messages ``recall`` can find again


class Message(str):
    """An English sentence that knows how it was made (see the module docstring).

    ``template`` is the sentence with ``{placeholders}``, ``values`` fill them.
    ``plural`` is ``(one, many)`` for a count of ``n``. ``sep`` is set for
    sentences joined by ``join``: every value is then a sentence of its own.
    """

    template: str
    values: dict[str, Any]
    plural: tuple[str, str] | None
    n: Any
    sep: str | None

    def __new__(cls, text: str = "", template: str | None = None, values: dict[str, Any] | None = None, *,
                plural: tuple[str, str] | None = None, n: Any = None, sep: str | None = None) -> "Message":
        self = super().__new__(cls, text)
        self.template = str(text) if template is None else template
        self.values = dict(values or {})
        self.plural = plural
        self.n = n
        self.sep = sep
        return self

    def __reduce__(self) -> tuple:
        return (_rebuild, (str(self), self.template, self.values, self.plural, self.n, self.sep))


def _rebuild(text: str, template: str, values: dict, plural: Any, n: Any, sep: Any) -> Message:
    return Message(text, template, values, plural=plural, n=n, sep=sep)


_recent: "OrderedDict[str, Message]" = OrderedDict()
_lock = threading.Lock()


def _remember(m: Message) -> Message:
    key = str(m)
    if not key or (key == m.template and m.sep is None):
        return m  # the English is the template: a catalogue finds it without help
    with _lock:
        _recent[key] = m
        _recent.move_to_end(key)
        while len(_recent) > _KEEP:
            _recent.popitem(last=False)
    return m


def recall(text: Any) -> Message | None:
    """The ``Message`` a plain string was made from, if it was made recently."""
    if isinstance(text, Message):
        return text
    if not isinstance(text, str) or not text:
        return None
    with _lock:
        return _recent.get(text)


def N_(text: str) -> str:  # noqa: N802 - the conventional name for a marker
    """Mark a fixed sentence for translation. Returns it unchanged."""
    return text


def fmt(template: str, /, **values: Any) -> Message:
    """``template.format(**values)`` that ``tr`` can translate as a whole.

    Values that are ``Message`` objects (or ``marked`` strings) are translated
    too; any other value (a name, a number, the user's words) is shown as it is.
    """
    return _remember(Message(template.format(**values), template, values))


def fmt_n(one: str, many: str, n: Any, /, **values: Any) -> Message:
    """A count: ``one`` when ``n`` is 1, else ``many`` (in English); ``{n}`` is
    filled in. ``tr`` picks the form by the interface language's rule."""
    values.setdefault("n", n)
    chosen = one if n == 1 else many
    return _remember(Message(chosen.format(**values), chosen, values, plural=(one, many), n=n))


def join(*parts: str, sep: str = " ") -> Message:
    """Whole sentences side by side (a message, then what to do about it).
    Each part is translated on its own; the joined text itself is not a
    sentence for translators."""
    values = {f"p{i}": p for i, p in enumerate(parts)}
    template = sep.replace("{", "{{").replace("}", "}}").join("{" + k + "}" for k in values)
    return _remember(Message(sep.join(str(p) for p in parts), template, values, sep=sep))


def marked(text: str) -> str:
    """A string marked with ``N_`` elsewhere (a module constant, a catalogue
    row), made translatable where it is a value inside ``fmt``."""
    if isinstance(text, Message) or not isinstance(text, str):
        return text
    return Message(text)


def clip(text: str, limit: int) -> str:
    """``text[:limit]``, but the same object (a ``Message`` stays one) when it fits."""
    return text if len(text) <= limit else text[:limit]
