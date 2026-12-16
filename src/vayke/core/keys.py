"""Canonical key names and their Windows virtual-key codes.

Pure data and string handling: no Win32 import, so the parser, the safety gate
and the tests can use it on any OS. ``VK`` follows the US keyboard layout for
punctuation (the ``VK_OEM_*`` codes); letters and digits are layout-neutral.

Canonical names are lower case: ``ctrl shift alt win``, ``enter tab escape
space backspace delete insert home end pageup pagedown up down left right``,
``f1..f24``, letters, digits, punctuation, ``printscreen``, ``volumeup`` and so
on. ``canonical`` accepts the spellings models and people actually write
("Control", "Return", "PgDn", "ArrowLeft", "cmd") and normalises them.
"""
from __future__ import annotations

import re
from typing import Sequence

from .types import CommandError

MODIFIERS: tuple[str, ...] = ("ctrl", "shift", "alt", "win")

# Left/right variants and the modifier each one stands for.
SIDED_MODIFIERS: dict[str, str] = {
    "lctrl": "ctrl", "rctrl": "ctrl",
    "lshift": "shift", "rshift": "shift",
    "lalt": "alt", "ralt": "alt",
    "lwin": "win", "rwin": "win",
}

MAX_COMBO_KEYS = 6


def _build_vk() -> dict[str, int]:
    vk: dict[str, int] = {}
    for i in range(26):
        vk[chr(ord("a") + i)] = 0x41 + i
    for i in range(10):
        vk[str(i)] = 0x30 + i
        vk[f"numpad{i}"] = 0x60 + i
    for i in range(1, 25):
        vk[f"f{i}"] = 0x6F + i
    vk.update({
        # modifiers ("win" is the left Windows key)
        "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
        "lctrl": 0xA2, "rctrl": 0xA3, "lshift": 0xA0, "rshift": 0xA1,
        "lalt": 0xA4, "ralt": 0xA5, "lwin": 0x5B, "rwin": 0x5C,
        # editing and navigation
        "enter": 0x0D, "tab": 0x09, "escape": 0x1B, "space": 0x20, "backspace": 0x08,
        "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
        "pageup": 0x21, "pagedown": 0x22,
        "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
        # locks and system keys
        "printscreen": 0x2C, "capslock": 0x14, "numlock": 0x90, "scrolllock": 0x91,
        "pause": 0x13, "apps": 0x5D,
        # numeric keypad operators
        "numpadmultiply": 0x6A, "numpadadd": 0x6B, "numpadsubtract": 0x6D,
        "numpaddecimal": 0x6E, "numpaddivide": 0x6F,
        # volume, media and browser keys
        "volumeup": 0xAF, "volumedown": 0xAE, "mute": 0xAD,
        "nexttrack": 0xB0, "prevtrack": 0xB1, "mediastop": 0xB2, "playpause": 0xB3,
        "browserback": 0xA6, "browserforward": 0xA7,
        # punctuation, US layout. "+" is the same physical key as "=".
        ";": 0xBA, "=": 0xBB, "+": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF,
        "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
    })
    return vk


VK: dict[str, int] = _build_vk()

# Keys whose scan codes carry the E0 prefix: SendInput needs
# KEYEVENTF_EXTENDEDKEY for them (otherwise the arrows act as the numeric
# keypad when Num Lock is off, and the right-hand modifiers become left ones).
EXTENDED_KEYS: frozenset[str] = frozenset({
    "insert", "delete", "home", "end", "pageup", "pagedown",
    "left", "up", "right", "down",
    "printscreen", "numlock", "apps", "numpaddivide",
    "win", "lwin", "rwin", "rctrl", "ralt",
    "volumeup", "volumedown", "mute",
    "nexttrack", "prevtrack", "mediastop", "playpause",
    "browserback", "browserforward",
})

# Other spellings, keyed by the compact form (lower case, separators removed).
_ALIASES: dict[str, str] = {
    # modifiers
    "control": "ctrl", "ctl": "ctrl", "strg": "ctrl", "⌃": "ctrl",
    "⇧": "shift",
    "option": "alt", "opt": "alt", "⌥": "alt", "altgr": "ralt",
    "cmd": "win", "command": "win", "super": "win", "meta": "win", "windows": "win",
    "winkey": "win", "windowskey": "win", "⌘": "win", "⊞": "win",
    "leftctrl": "lctrl", "leftcontrol": "lctrl", "lcontrol": "lctrl", "ctrlleft": "lctrl",
    "rightctrl": "rctrl", "rightcontrol": "rctrl", "rcontrol": "rctrl", "ctrlright": "rctrl",
    "leftshift": "lshift", "shiftleft": "lshift", "rightshift": "rshift", "shiftright": "rshift",
    "leftalt": "lalt", "altleft": "lalt", "rightalt": "ralt", "altright": "ralt",
    "leftwin": "lwin", "leftwindows": "lwin", "rightwin": "rwin", "rightwindows": "rwin",
    # editing and navigation
    "return": "enter", "ret": "enter", "↵": "enter", "⏎": "enter",
    "esc": "escape", "⎋": "escape",
    "spacebar": "space", "␣": "space",
    "bksp": "backspace", "bkspc": "backspace", "⌫": "backspace",
    "del": "delete", "forwarddelete": "delete", "⌦": "delete",
    "ins": "insert", "⇥": "tab",
    "pgup": "pageup", "pgdn": "pagedown", "pgdown": "pagedown",
    "arrowleft": "left", "arrowright": "right", "arrowup": "up", "arrowdown": "down",
    "leftarrow": "left", "rightarrow": "right", "uparrow": "up", "downarrow": "down",
    "←": "left", "→": "right", "↑": "up", "↓": "down",
    # locks and system keys
    "prtsc": "printscreen", "prtscn": "printscreen", "prntscrn": "printscreen",
    "printscr": "printscreen", "snapshot": "printscreen",
    "caps": "capslock", "break": "pause",
    "menu": "apps", "contextmenu": "apps", "application": "apps",
    # volume and media
    "volup": "volumeup", "voldown": "volumedown", "volumemute": "mute",
    "medianext": "nexttrack", "medianexttrack": "nexttrack",
    "mediaprev": "prevtrack", "mediaprevious": "prevtrack", "mediaprevioustrack": "prevtrack",
    "previoustrack": "prevtrack",
    "mediaplaypause": "playpause", "mediaplay": "playpause",
    # punctuation by name
    "plus": "+", "minus": "-", "dash": "-", "hyphen": "-", "equal": "=", "equals": "=",
    "comma": ",", "period": ".", "dot": ".", "slash": "/", "forwardslash": "/",
    "backslash": "\\", "semicolon": ";", "quote": "'", "apostrophe": "'",
    "backtick": "`", "grave": "`",
    "leftbracket": "[", "lbracket": "[", "rightbracket": "]", "rbracket": "]",
}

_DISPLAY: dict[str, str] = {
    "ctrl": "Ctrl", "shift": "Shift", "alt": "Alt", "win": "Win",
    "lctrl": "Left Ctrl", "rctrl": "Right Ctrl", "lshift": "Left Shift", "rshift": "Right Shift",
    "lalt": "Left Alt", "ralt": "Right Alt", "lwin": "Left Win", "rwin": "Right Win",
    "enter": "Enter", "tab": "Tab", "escape": "Esc", "space": "Space", "backspace": "Backspace",
    "delete": "Delete", "insert": "Insert", "home": "Home", "end": "End",
    "pageup": "Page Up", "pagedown": "Page Down",
    "left": "Left", "up": "Up", "right": "Right", "down": "Down",
    "printscreen": "Print Screen", "capslock": "Caps Lock", "numlock": "Num Lock",
    "scrolllock": "Scroll Lock", "pause": "Pause", "apps": "Menu",
    "numpadmultiply": "Numpad *", "numpadadd": "Numpad +", "numpadsubtract": "Numpad -",
    "numpaddecimal": "Numpad .", "numpaddivide": "Numpad /",
    "volumeup": "Volume Up", "volumedown": "Volume Down", "mute": "Mute",
    "nexttrack": "Next Track", "prevtrack": "Previous Track", "mediastop": "Stop",
    "playpause": "Play/Pause", "browserback": "Browser Back", "browserforward": "Browser Forward",
    "+": "Plus", "-": "Minus",
}

_INNER_SEPARATORS = re.compile(r"(?<=[a-z0-9])[\s_\-]+(?=[a-z0-9])")


def base_modifier(key: str) -> str | None:
    """``"rshift"`` -> ``"shift"``, ``"ctrl"`` -> ``"ctrl"``, ``"a"`` -> ``None``."""
    if key in MODIFIERS:
        return key
    return SIDED_MODIFIERS.get(key)


def canonical(key: str) -> str:
    """The canonical name of one key. Raises ``CommandError`` for unknown keys."""
    if not isinstance(key, str):
        raise CommandError("a key name must be text")
    k = key.strip()
    if not k:
        raise CommandError("empty key name")
    low = k.lower()
    if len(low) > 1:
        # "Page_Up", "page-down", "Arrow Left": separators inside a name are noise.
        low = _INNER_SEPARATORS.sub("", low)
    if low in VK:
        return low
    hit = _ALIASES.get(low)
    if hit is None and low.endswith("key") and len(low) > 3:
        stem = low[:-3]
        hit = stem if stem in VK else _ALIASES.get(stem)
    if hit is None:
        raise CommandError(f'unknown key "{k[:24]}"')
    return hit


def _is_modifier_name(part: str) -> bool:
    try:
        return base_modifier(canonical(part)) is not None
    except CommandError:
        return False


def _split_combo(s: str) -> list[str]:
    """Split a combo into key names; the result may hold unknown or empty names."""
    if "+" in s and s != "+":
        if s.endswith("++"):  # "ctrl++": the last key is "+"
            return s[:-2].split("+") + ["+"]
        return s.split("+")
    try:
        canonical(s)
        return [s]
    except CommandError:
        pass
    # No "+": accept "ctrl shift t" and "ctrl-c", but only as modifiers
    # followed by one key ("up down" is two presses, not a chord).
    words = s.split()
    if len(words) > 1:
        lead = 0
        while lead < len(words) - 1 and _is_modifier_name(words[lead]):
            lead += 1
        if lead:
            return words[:lead] + [" ".join(words[lead:])]
    elif "-" in s:
        parts = s[:-2].split("-") + ["-"] if s.endswith("--") else s.split("-")
        if len(parts) > 1 and all(parts) and all(_is_modifier_name(p) for p in parts[:-1]):
            return parts
    return [s]


def parse_combo(text: str) -> tuple[str, ...]:
    """``"Ctrl+Shift+T"`` -> ``("ctrl", "shift", "t")``.

    Modifiers come first in canonical order (ctrl, shift, alt, win); the other
    keys keep the order they were written in. Raises ``CommandError`` for an
    empty combo, an empty part ("ctrl+"), an unknown key or a repeated key.
    """
    if not isinstance(text, str):
        raise CommandError("a key combo must be text")
    s = re.sub(r"\s*\+\s*", "+", text.strip())
    if not s:
        raise CommandError("no key given; write e.g. press enter or press ctrl+s")
    parts = _split_combo(s)
    if any(not p.strip() for p in parts):
        raise CommandError(f'empty key in "{s[:32]}"; write e.g. ctrl+shift+t')
    keys = [canonical(p) for p in parts]
    if len(keys) > MAX_COMBO_KEYS:
        raise CommandError(f"too many keys in one combo (max {MAX_COMBO_KEYS})")
    if len(set(keys)) != len(keys):
        raise CommandError(f'a key is repeated in "{s[:32]}"')
    mods = sorted((k for k in keys if base_modifier(k)), key=lambda k: MODIFIERS.index(base_modifier(k) or k))
    rest = [k for k in keys if not base_modifier(k)]
    return tuple(mods + rest)


def display_key(key: str) -> str:
    """One key the way Windows writes it: ``"ctrl"`` -> ``"Ctrl"``, ``"t"`` -> ``"T"``."""
    shown = _DISPLAY.get(key)
    if shown:
        return shown
    if key.startswith("numpad") and key[6:].isdigit():
        return f"Numpad {key[6:]}"
    return key.upper() if len(key) == 1 or re.fullmatch(r"f\d{1,2}", key) else key.capitalize()


def display_combo(keys: Sequence[str]) -> str:
    """``("ctrl", "shift", "t")`` -> ``"Ctrl+Shift+T"``; ``("enter",)`` -> ``"Enter"``."""
    return "+".join(display_key(k) for k in keys)
