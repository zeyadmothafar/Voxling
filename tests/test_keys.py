from __future__ import annotations

import pytest

from voxling.core.keys import (
    EXTENDED_KEYS,
    MODIFIERS,
    SIDED_MODIFIERS,
    VK,
    base_modifier,
    canonical,
    display_combo,
    parse_combo,
)
from voxling.core.types import CommandError


def test_modifiers_are_the_contract_tuple():
    assert MODIFIERS == ("ctrl", "shift", "alt", "win")


@pytest.mark.parametrize("name, code", [
    ("a", 0x41), ("z", 0x5A), ("0", 0x30), ("9", 0x39),
    ("enter", 0x0D), ("tab", 0x09), ("escape", 0x1B), ("space", 0x20), ("backspace", 0x08),
    ("delete", 0x2E), ("insert", 0x2D), ("home", 0x24), ("end", 0x23),
    ("pageup", 0x21), ("pagedown", 0x22),
    ("left", 0x25), ("up", 0x26), ("right", 0x27), ("down", 0x28),
    ("f1", 0x70), ("f12", 0x7B), ("f24", 0x87),
    ("ctrl", 0x11), ("shift", 0x10), ("alt", 0x12), ("win", 0x5B),
    ("lctrl", 0xA2), ("rctrl", 0xA3), ("lshift", 0xA0), ("rshift", 0xA1),
    ("lalt", 0xA4), ("ralt", 0xA5), ("lwin", 0x5B), ("rwin", 0x5C),
    ("printscreen", 0x2C), ("capslock", 0x14), ("numlock", 0x90), ("scrolllock", 0x91),
    ("pause", 0x13), ("apps", 0x5D),
    ("volumeup", 0xAF), ("volumedown", 0xAE), ("mute", 0xAD),
    ("nexttrack", 0xB0), ("prevtrack", 0xB1), ("mediastop", 0xB2), ("playpause", 0xB3),
    ("browserback", 0xA6), ("browserforward", 0xA7),
    (";", 0xBA), ("=", 0xBB), ("+", 0xBB), (",", 0xBC), ("-", 0xBD), (".", 0xBE), ("/", 0xBF),
    ("`", 0xC0), ("[", 0xDB), ("\\", 0xDC), ("]", 0xDD), ("'", 0xDE),
    ("numpad0", 0x60), ("numpad9", 0x69),
])
def test_virtual_key_codes(name, code):
    assert VK[name] == code


def test_every_name_is_canonical_and_a_byte():
    for name, code in VK.items():
        assert name == name.lower()
        assert canonical(name) == name
        assert 0 < code < 0x100


def test_table_covers_letters_digits_and_function_keys():
    for ch in "abcdefghijklmnopqrstuvwxyz0123456789":
        assert ch in VK
    for i in range(1, 25):
        assert f"f{i}" in VK
    assert "f25" not in VK


def test_extended_keys_are_known_keys():
    assert EXTENDED_KEYS <= set(VK)
    for key in ("left", "right", "up", "down", "home", "end", "pageup", "pagedown", "insert", "delete",
                "win", "rctrl", "ralt", "printscreen"):
        assert key in EXTENDED_KEYS
    for key in ("enter", "ctrl", "shift", "alt", "a", "space", "tab", "f5", "lctrl"):
        assert key not in EXTENDED_KEYS


@pytest.mark.parametrize("written, expected", [
    ("Control", "ctrl"), ("CTRL", "ctrl"), ("ctl", "ctrl"), ("Ctrl", "ctrl"),
    ("Return", "enter"), ("ENTER", "enter"), ("Escape", "escape"), ("Esc", "escape"),
    ("Del", "delete"), ("Delete", "delete"), ("PgDn", "pagedown"), ("PgUp", "pageup"),
    ("Page_Down", "pagedown"), ("page-up", "pageup"), ("Page Down", "pagedown"),
    ("ArrowLeft", "left"), ("arrow_right", "right"), ("Arrow Up", "up"), ("DownArrow", "down"),
    ("plus", "+"), ("minus", "-"), ("+", "+"), ("-", "-"),
    ("cmd", "win"), ("Command", "win"), ("super", "win"), ("meta", "win"), ("Windows", "win"), ("Win", "win"),
    ("option", "alt"), ("Alt", "alt"), ("AltGr", "ralt"),
    ("Spacebar", "space"), ("Backspace", "backspace"), ("bksp", "backspace"),
    ("PrtSc", "printscreen"), ("Print Screen", "printscreen"), ("Caps Lock", "capslock"),
    ("menu", "apps"), ("ContextMenu", "apps"),
    ("RightShift", "rshift"), ("left ctrl", "lctrl"), ("Right Alt", "ralt"),
    ("Volume Up", "volumeup"), ("volume_down", "volumedown"),
    ("A", "a"), ("T", "t"), ("F5", "f5"), ("f12", "f12"), ("7", "7"),
    ("comma", ","), ("period", "."), ("slash", "/"), ("backslash", "\\"), ("semicolon", ";"),
    ("enter key", "enter"), ("  tab  ", "tab"),
    ("⌘", "win"), ("⇧", "shift"),
])
def test_canonical_accepts_common_spellings(written, expected):
    assert canonical(written) == expected


@pytest.mark.parametrize("bad", ["", "   ", "foo", "ctrl+c", "f25", "enter twice", "print", "play", "--", "ctrl--"])
def test_canonical_rejects_unknown_keys(bad):
    with pytest.raises(CommandError):
        canonical(bad)


def test_canonical_rejects_non_text():
    with pytest.raises(CommandError):
        canonical(None)  # type: ignore[arg-type]


def test_base_modifier():
    assert base_modifier("ctrl") == "ctrl"
    assert base_modifier("rshift") == "shift"
    assert base_modifier("lwin") == "win"
    assert base_modifier("a") is None
    assert set(SIDED_MODIFIERS.values()) == set(MODIFIERS)


@pytest.mark.parametrize("text, expected", [
    ("Ctrl+Shift+T", ("ctrl", "shift", "t")),
    ("t+shift+ctrl", ("ctrl", "shift", "t")),
    ("win+alt+shift+ctrl+x", ("ctrl", "shift", "alt", "win", "x")),
    ("enter", ("enter",)),
    ("Win+D", ("win", "d")),
    ("ctrl++", ("ctrl", "+")),
    ("ctrl+plus", ("ctrl", "+")),
    ("ctrl+-", ("ctrl", "-")),
    ("ctrl+minus", ("ctrl", "-")),
    ("+", ("+",)),
    ("-", ("-",)),
    ("ctrl + shift + t", ("ctrl", "shift", "t")),
    ("ctrl + +", ("ctrl", "+")),
    ("ctrl shift t", ("ctrl", "shift", "t")),
    ("control c", ("ctrl", "c")),
    ("ctrl page down", ("ctrl", "pagedown")),
    ("page up", ("pageup",)),
    ("ctrl-c", ("ctrl", "c")),
    ("ctrl-shift-t", ("ctrl", "shift", "t")),
    ("ctrl--", ("ctrl", "-")),
    ("alt+F4", ("alt", "f4")),
    ("Cmd+Space", ("win", "space")),
    ("option+tab", ("alt", "tab")),
    ("ctrl+a+b", ("ctrl", "a", "b")),
    ("b+a", ("b", "a")),
    ("rshift+a", ("rshift", "a")),
    ("a+rctrl+lshift", ("rctrl", "lshift", "a")),
    ("ctrl+shift", ("ctrl", "shift")),
    ("win", ("win",)),
    ("shift+=", ("shift", "=")),
    ("ctrl+[", ("ctrl", "[")),
    ("ctrl+,", ("ctrl", ",")),
])
def test_parse_combo(text, expected):
    assert parse_combo(text) == expected


@pytest.mark.parametrize("bad", [
    "", "  ", "ctrl+", "+a", "ctrl++t", "ctrl+++", "++", "ctrl+foo", "ctrl+ctrl+t", "a+A",
    "up down", "enter enter", "enter twice", "a+b+c+d+e+f+g", "ctrl+shift+", "ctrl+ +t",
])
def test_parse_combo_rejects(bad):
    with pytest.raises(CommandError):
        parse_combo(bad)


def test_parse_combo_error_names_the_unknown_key():
    with pytest.raises(CommandError, match="foo"):
        parse_combo("ctrl+foo")


@pytest.mark.parametrize("keys, shown", [
    (("ctrl", "shift", "t"), "Ctrl+Shift+T"),
    (("win", "d"), "Win+D"),
    (("enter",), "Enter"),
    (("ctrl", "t"), "Ctrl+T"),
    (("alt", "f4"), "Alt+F4"),
    (("escape",), "Esc"),
    (("ctrl", "pagedown"), "Ctrl+Page Down"),
    (("ctrl", "+"), "Ctrl+Plus"),
    (("ctrl", "-"), "Ctrl+Minus"),
    (("win", "printscreen"), "Win+Print Screen"),
    (("shift", "delete"), "Shift+Delete"),
    (("rctrl",), "Right Ctrl"),
    (("ctrl", "/"), "Ctrl+/"),
    (("volumeup",), "Volume Up"),
    (("numpad5",), "Numpad 5"),
    (("backspace",), "Backspace"),
    ((), ""),
])
def test_display_combo(keys, shown):
    assert display_combo(keys) == shown


def test_display_round_trips_through_parse():
    for combo in ("ctrl+shift+t", "win+d", "alt+f4", "ctrl+pagedown", "ctrl+plus", "shift+delete"):
        keys = parse_combo(combo)
        assert parse_combo(display_combo(keys)) == keys
