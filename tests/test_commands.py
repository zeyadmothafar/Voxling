from __future__ import annotations

import dataclasses

import pytest

from voxling.core.commands import (
    GRAMMAR_HELP,
    MAX_TEXT,
    MOUSE,
    LineBuffer,
    describe,
    format_command,
    is_noise,
    parse_line,
    quote,
    to_frame_px,
)
from voxling.core.types import VERBS, Command, CommandError, Element


def fields(cmd: Command) -> dict:
    """The fields of a command that differ from a bare Command of the same verb."""
    blank = Command(cmd.verb)
    return {f.name: getattr(cmd, f.name) for f in dataclasses.fields(cmd)
            if f.name not in ("verb", "raw") and getattr(cmd, f.name) != getattr(blank, f.name)}


def parsed(line: str) -> tuple[str, dict]:
    cmd = parse_line(line)
    return cmd.verb, fields(cmd)


# --------------------------------------------------------------------------- the grammar as written


@pytest.mark.parametrize("line, verb, expected", [
    ("click 120 340", "click", {"x": 120, "y": 340}),
    ("click 120 340 right", "click", {"x": 120, "y": 340, "button": "right"}),
    ("click 120 340 middle x2", "click", {"x": 120, "y": 340, "button": "middle", "count": 2}),
    ("click 120 340 left x3", "click", {"x": 120, "y": 340, "count": 3}),
    ("click #12", "click", {"n": 12}),
    ("click #12 right", "click", {"n": 12, "button": "right"}),
    ("click #12 x2", "click", {"n": 12, "count": 2}),
    ("click", "click", {}),
    ("click right", "click", {"button": "right"}),
    ("click x2", "click", {"count": 2}),
    ("double 5 6", "double", {"x": 5, "y": 6}),
    ("double #3", "double", {"n": 3}),
    ("double", "double", {}),
    ("move 5 6", "move", {"x": 5, "y": 6}),
    ("move #9", "move", {"n": 9}),
    ("drag 1 2 300 400", "drag", {"x": 1, "y": 2, "x2": 300, "y2": 400}),
    ("scroll 640 400 0 5", "scroll", {"x": 640, "y": 400, "dy": 5}),
    ("scroll 640 400 -2 0", "scroll", {"x": 640, "y": 400, "dx": -2}),
    ("scroll #7 0 -3", "scroll", {"n": 7, "dy": -3}),
    ("scroll 0 5", "scroll", {"dy": 5}),
    ("scroll -3 0", "scroll", {"dx": -3}),
    ('type "hello"', "type", {"text": "hello"}),
    ('type #4 "hello world"', "type", {"n": 4, "text": "hello world"}),
    ("press enter", "press", {"keys": ("enter",)}),
    ("press ctrl+shift+t", "press", {"keys": ("ctrl", "shift", "t")}),
    ("hold shift", "hold", {"keys": ("shift",)}),
    ("release shift", "release", {"keys": ("shift",)}),
    ("hold mouse", "hold", {"keys": (MOUSE,)}),
    ("hold mouse right", "hold", {"keys": (MOUSE,), "button": "right"}),
    ("release mouse", "release", {"keys": (MOUSE,)}),
    ("release mouse middle", "release", {"keys": (MOUSE,), "button": "middle"}),
    ("focus #2", "focus", {"n": 2}),
    ("wait 300", "wait", {"ms": 300}),
    ("wait 0", "wait", {}),
    ('open "Notepad"', "open", {"text": "Notepad"}),
    ('open "https://example.com/a?b=1#c"', "open", {"text": "https://example.com/a?b=1#c"}),
    ('say "Working on it"', "say", {"text": "Working on it"}),
    ('ask "Which file?"', "ask", {"text": "Which file?"}),
    ('done "Saved the file."', "done", {"text": "Saved the file."}),
    ("point 10 20", "point", {"x": 10, "y": 20}),
    ('point 10 20 "Click here"', "point", {"x": 10, "y": 20, "text": "Click here"}),
    ("point #5", "point", {"n": 5}),
    ('point #5 "The Send button"', "point", {"n": 5, "text": "The Send button"}),
    ("circle 100 200 30", "circle", {"x": 100, "y": 200, "r": 30}),
    ("arrow 1 2 3 4", "arrow", {"x": 1, "y": 2, "x2": 3, "y2": 4}),
    ("highlight 10 20 300 40", "highlight", {"x": 10, "y": 20, "w": 300, "h": 40}),
    ("highlight #8", "highlight", {"n": 8}),
    ("clear", "clear", {}),
])
def test_grammar(line, verb, expected):
    assert parsed(line) == (verb, expected)


def test_raw_keeps_the_line_as_written():
    assert parse_line("  - `click 1 2`  ").raw == "- `click 1 2`"


def test_every_verb_parses():
    samples = {
        "click": "click 1 2", "double": "double 1 2", "move": "move 1 2", "drag": "drag 1 2 3 4",
        "scroll": "scroll 0 1", "type": 'type "x"', "press": "press a", "hold": "hold a",
        "release": "release a", "focus": "focus #1", "open": 'open "x"', "wait": "wait 1",
        "say": 'say "x"', "ask": 'ask "x"', "done": "done", "point": "point 1 2",
        "circle": "circle 1 2 3", "arrow": "arrow 1 2 3 4", "highlight": "highlight 1 2 3 4",
        "clear": "clear", "do": "do files.list {}",
    }
    assert set(samples) == VERBS
    for verb, line in samples.items():
        assert parse_line(line).verb == verb


# --------------------------------------------------------------------------- forgiving about habits


@pytest.mark.parametrize("line, verb, expected", [
    ("- click 120 340", "click", {"x": 120, "y": 340}),
    ("* click 120 340", "click", {"x": 120, "y": 340}),
    ("\u2022 click 120 340", "click", {"x": 120, "y": 340}),
    ("1. click 120 340", "click", {"x": 120, "y": 340}),
    ("12) click 120 340", "click", {"x": 120, "y": 340}),
    ("1. - click 120 340", "click", {"x": 120, "y": 340}),
    ("`click 120 340`", "click", {"x": 120, "y": 340}),
    ("```click 120 340```", "click", {"x": 120, "y": 340}),
    ("   click   120    340   ", "click", {"x": 120, "y": 340}),
    ("\ufeffclick 120 340", "click", {"x": 120, "y": 340}),
    ("click 120, 340", "click", {"x": 120, "y": 340}),
    ("click 120,340", "click", {"x": 120, "y": 340}),
    ("click (120, 340)", "click", {"x": 120, "y": 340}),
    ("click(120, 340)", "click", {"x": 120, "y": 340}),
    ("click [120, 340]", "click", {"x": 120, "y": 340}),
    ("drag (10, 20) (30, 40)", "drag", {"x": 10, "y": 20, "x2": 30, "y2": 40}),
    ("CLICK 120 340", "click", {"x": 120, "y": 340}),
    ("Click 120 340 RIGHT", "click", {"x": 120, "y": 340, "button": "right"}),
    ("click 120 340 x2", "click", {"x": 120, "y": 340, "count": 2}),
    ("click 120 340 x 2", "click", {"x": 120, "y": 340, "count": 2}),
    ("click 120 340 2x", "click", {"x": 120, "y": 340, "count": 2}),
    ("click 120 340 \u00d72", "click", {"x": 120, "y": 340, "count": 2}),
    ("click 120.4 339.6", "click", {"x": 120, "y": 340}),
    ("click 2.5 3.5", "click", {"x": 3, "y": 4}),
    ("click 120 340 # the Send button", "click", {"x": 120, "y": 340}),
    ("click #12 # opens the menu", "click", {"n": 12}),
    ("scroll 640 400 0 5 # down a bit", "scroll", {"x": 640, "y": 400, "dy": 5}),
    ("press ctrl+s # save", "press", {"keys": ("ctrl", "s")}),
    ("wait 500 # let it load", "wait", {"ms": 500}),
    ("press #12", "click", {"n": 12}),
    ("key enter", "press", {"keys": ("enter",)}),
    ("KEY Ctrl+T", "press", {"keys": ("ctrl", "t")}),
    ("press Control + Shift + T", "press", {"keys": ("ctrl", "shift", "t")}),
    ('press "enter"', "press", {"keys": ("enter",)}),
    ("press ctrl++", "press", {"keys": ("ctrl", "+")}),
    ("press ctrl+plus", "press", {"keys": ("ctrl", "+")}),
    ("press ctrl+`", "press", {"keys": ("ctrl", "`")}),
    ("`press ctrl+``", "press", {"keys": ("ctrl", "`")}),
    ("press Return", "press", {"keys": ("enter",)}),
    ("press PgDn", "press", {"keys": ("pagedown",)}),
    ("press cmd+c", "press", {"keys": ("win", "c")}),
    ("double-click 5 6", "double", {"x": 5, "y": 6}),
    ("double click 5 6", "double", {"x": 5, "y": 6}),
    ("doubleclick #3", "double", {"n": 3}),
    ("double_click 5 6", "double", {"x": 5, "y": 6}),
    ("right-click 5 6", "click", {"x": 5, "y": 6, "button": "right"}),
    ("right click #4", "click", {"n": 4, "button": "right"}),
    ("rightclick 5 6", "click", {"x": 5, "y": 6, "button": "right"}),
    ("middle click 5 6", "click", {"x": 5, "y": 6, "button": "middle"}),
    ("hover 5 6", "move", {"x": 5, "y": 6}),
    ("sleep 250", "wait", {"ms": 250}),
    ("wait 500ms", "wait", {"ms": 500}),
    ("wait 2s", "wait", {"ms": 2000}),
    ("wait 0.5 s", "wait", {"ms": 500}),
    ("wait(300)", "wait", {"ms": 300}),
    ("scroll down", "scroll", {"dy": 3}),
    ("scroll up 5", "scroll", {"dy": -5}),
    ("scroll 640 400 down 2", "scroll", {"x": 640, "y": 400, "dy": 2}),
    ("scroll #7 left", "scroll", {"n": 7, "dx": -3}),
    ("scroll right 1", "scroll", {"dx": 1}),
    ("type 'hello'", "type", {"text": "hello"}),
    ("type 'don't stop'", "type", {"text": "don't stop"}),
    ("type \u201chello\u201d", "type", {"text": "hello"}),
    ("type \u201cit\u2019s fine\u201d", "type", {"text": "it\u2019s fine"}),
    ("type \u2018hi\u2019", "type", {"text": "hi"}),
    ('type: "hello"', "type", {"text": "hello"}),
    ('type("hello")', "type", {"text": "hello"}),
    ('type #4: "hello"', "type", {"n": 4, "text": "hello"}),
    ('type "a # b"', "type", {"text": "a # b"}),
    ('type "hello" # greet', "type", {"text": "hello"}),
    ('type #4 "x" # into the box', "type", {"n": 4, "text": "x"}),
    ('say: "hi there"', "say", {"text": "hi there"}),
    ("say Working on it", "say", {"text": "Working on it"}),
    ("say I'm on it", "say", {"text": "I'm on it"}),
    ("done", "done", {}),
    ('done ""', "done", {}),
    ("done All set.", "done", {"text": "All set."}),
    ('done "Saved it as "notes.txt""', "done", {"text": 'Saved it as "notes.txt"'}),
    ("DONE \"ok\"", "done", {"text": "ok"}),
    ("point 10, 20 'Here'", "point", {"x": 10, "y": 20, "text": "Here"}),
    ("point 10 20 # no label", "point", {"x": 10, "y": 20}),
    ('point #5 "a   b"', "point", {"n": 5, "text": "a b"}),
    ("highlight (10, 20, 300, 40)", "highlight", {"x": 10, "y": 20, "w": 300, "h": 40}),
])
def test_forgiving(line, verb, expected):
    assert parsed(line) == (verb, expected)


# --------------------------------------------------------------------------- strings


@pytest.mark.parametrize("line, text", [
    (r'type "say \"hi\""', 'say "hi"'),
    (r'type "a\\b"', "a\\b"),
    (r'type "line1\nline2"', "line1\nline2"),
    (r'type "a\tb"', "a\tb"),
    (r'type "a\r\nb"', "a\r\nb"),
    (r'type "100%\n"', "100%\n"),
    (r'type "  padded  "', "  padded  "),
    (r'type " "', " "),
    # Windows paths: raw backslashes are kept, doubled ones are unescaped.
    (r'type "C:\Users\sam\Documents\notes.txt"', r"C:\Users\sam\Documents\notes.txt"),
    (r'type "C:\\Users\\sam\\notes.txt"', r"C:\Users\sam\notes.txt"),
    (r'type "C:\\temp\\new.txt"', r"C:\temp\new.txt"),
    (r'type "\\server\share\file.txt"', r"\\server\share\file.txt"),
    (r'type "\\\\server\\share"', r"\\server\share"),
    (r'type "C:\Program Files\App\"', "C:\\Program Files\\App\\"),
    (r'type "regex \d+ here"', r"regex \d+ here"),
    (r'type "C:\Temp\Notes.txt"', r"C:\Temp\Notes.txt"),
    # A label followed by a line break is not a drive letter.
    (r'type "Option A:\nThe first one"', "Option A:\nThe first one"),
    (r'type "Q:\n\nA: yes"', "Q:\n\nA: yes"),
    (r'type "Subject:\nhello"', "Subject:\nhello"),
    (r'type "x:\t1"', "x:\t1"),
    ('type "\u0645\u0631\u062d\u0628\u0627"', "\u0645\u0631\u062d\u0628\u0627"),
    ('type "caf\u00e9 \U0001f600"', "caf\u00e9 \U0001f600"),
])
def test_string_escapes(line, text):
    assert parse_line(line).text == text


@pytest.mark.parametrize("line, target", [
    (r'open "C:\Users\sam\notes.txt"', r"C:\Users\sam\notes.txt"),
    (r'open "C:\\Users\\sam\\notes.txt"', r"C:\Users\sam\notes.txt"),
    (r'open "C:\Users\sam\"', "C:\\Users\\sam\\"),
    (r'open "\\nas01\media"', r"\\nas01\media"),
    ('open "Downloads"', "Downloads"),
    ('open "  Notepad  "', "Notepad"),
    ("open 'Visual Studio Code'", "Visual Studio Code"),
    ('open: "calc"', "calc"),
])
def test_open_targets(line, target):
    assert parse_line(line).text == target


@pytest.mark.parametrize("line", [
    r'type "C:\temp\new.txt"',
    r'type "C:\new folder"',
    r'open "C:\temp\notes"',
    r'type "\\nas\temp"',
])
def test_ambiguous_windows_path_is_refused_not_guessed(line):
    with pytest.raises(CommandError, match="backslash"):
        parse_line(line)


# --------------------------------------------------------------------------- strict about meaning


@pytest.mark.parametrize("line, hint", [
    ("", "empty"),
    ("   ", "empty"),
    ("frobnicate 1 2", "unknown command"),
    ("I will click the button now", "unknown command"),
    ("tap 1 2", "unknown command"),
    ("123 456", "not a command"),
    ("#12", "not a command"),
    ("click 120", "X Y"),
    ("click 1 2 3", "x2"),
    ("click 1 2 3 4", "X Y"),
    ("click abc def", "option"),
    ("click the Send button", "option"),
    ("click 120 340 sideways", "option"),
    ("click 120 340 x9", "1-5"),
    ("click 120 340 x0", "1-5"),
    ("click #12 34 56", "not both"),
    ("click #x", "element"),
    ("click #1234567", "element"),
    ("click -5 10", "negative"),
    ("click 5 -10", "negative"),
    ("click 99999999 5", "outside"),
    ("click 1e3 5", "option"),
    ("double 5", "X Y"),
    ("double 5 6 right", "no options"),
    ("double 5 6 x3", "no options"),
    ("move", "X Y or #N"),
    ("move 5", "X Y or #N"),
    ("move 5 6 7", "X Y or #N"),
    ("move #1 right", "unexpected"),
    ("drag 1 2 3", "X1 Y1 X2 Y2"),
    ("drag 1 2 3 4 5", "X1 Y1 X2 Y2"),
    ("drag #1 #2", "X1 Y1 X2 Y2"),
    ("drag 1 2 1 2", "different"),
    ("drag 1 2 -3 4", "negative"),
    ("scroll", "scroll needs"),
    ("scroll 5", "scroll needs"),
    ("scroll 1 2 3", "scroll needs"),
    ("scroll 1 2 3 4 5", "scroll needs"),
    ("scroll #3 5", "scroll needs"),
    ("scroll #3 1 2 3 4", "scroll needs"),
    ("scroll 0 0", "non-zero"),
    ("scroll 10 20 0 0", "non-zero"),
    ("scroll 0 101", "notches"),
    ("scroll 640 400 0 -300", "notches"),
    ("scroll 640 400 500 0", "notches"),
    ("scroll down 500", "notches"),
    ("scroll down -2", "negative"),
    ("scroll down fast", "scroll needs"),
    ("scroll -5 10 0 3", "negative"),
    ("type", "quoted"),
    ("type hello", "quoted"),
    ("type #4 hello", "quoted"),
    ("type #4", "quoted"),
    ('type 12 34 "x"', "quoted"),
    ('type ""', "some text"),
    ('type "abc', "unterminated"),
    ("type 'abc", "unterminated"),
    ('type "He said "hi" to me"', "after the closing quote"),
    ('type "a" "b"', "after the closing quote"),
    ('type "x" x2', "after the closing quote"),
    ('type "a\x00b"', "control"),
    ("press", "key"),
    ("press nothing", "unknown key"),
    ("press ctrl+", "empty key"),
    ("press enter twice", "unknown key"),
    ("press tab tab", "unknown key"),
    ("press ctrl+ctrl", "repeated"),
    ("hold", "needs a key"),
    ("hold mouse sideways", "left, right or middle"),
    ("release bogus", "unknown key"),
    ("focus", "#N"),
    ("focus 10 20", "#N"),
    ("focus #1 #2", "#N"),
    ("wait", "milliseconds"),
    ("wait soon", "milliseconds"),
    ("wait 60001", "0-60000"),
    ("wait 120s", "0-60000"),
    ("wait -5", "0-60000"),
    ("open", "quoted target"),
    ("open notepad", "quoted target"),
    ('open ""', "target"),
    ('open "   "', "target"),
    ('say', "needs text"),
    ('say ""', "needs text"),
    ("ask", "needs text"),
    ("point", "X Y or #N"),
    ("point 10", "X Y or #N"),
    ('point "label only"', "X Y or #N"),
    ("point 10 20 label", "X Y or #N"),
    ("circle 1 2", "X Y R"),
    ("circle 1 2 0", "positive"),
    ("circle 1 2 -3", "positive"),
    ("arrow 1 2 3", "X1 Y1 X2 Y2"),
    ("arrow 1 2 1 2", "different"),
    ("highlight 1 2 3", "X Y W H"),
    ("highlight 1 2 0 5", "positive"),
    ("highlight 1 2 5 -5", "positive"),
    ("highlight #3 extra", "unexpected"),
    ("clear everything", "unexpected"),
])
def test_strict(line, hint):
    with pytest.raises(CommandError) as err:
        parse_line(line)
    message = str(err.value)
    assert hint in message
    assert len(message) <= 120 and "\n" not in message


def test_open_refuses_a_multi_line_target():
    with pytest.raises(CommandError, match="one line"):
        parse_line(r'open "first\nsecond"')


def test_text_limits():
    assert len(parse_line('type "' + "a" * MAX_TEXT + '"').text) == MAX_TEXT
    with pytest.raises(CommandError, match="longer"):
        parse_line('type "' + "a" * (MAX_TEXT + 1) + '"')
    with pytest.raises(CommandError, match="longer"):
        parse_line('say "' + "a" * (MAX_TEXT + 1) + '"')
    with pytest.raises(CommandError, match="one line"):
        parse_line('open "' + "a" * 2001 + '"')
    with pytest.raises(CommandError, match="longer"):
        parse_line('point 1 2 "' + "a" * 201 + '"')


def test_limits_are_inclusive():
    assert parse_line("wait 60000").ms == 60000
    assert parse_line("click 1 2 x5").count == 5
    assert parse_line("scroll 0 100").dy == 100
    assert parse_line("scroll -100 0").dx == -100


def test_parse_line_rejects_non_text():
    with pytest.raises(CommandError):
        parse_line(None)  # type: ignore[arg-type]


def test_command_error_is_a_value_error():
    with pytest.raises(ValueError):
        parse_line("nonsense")


# --------------------------------------------------------------------------- noise


@pytest.mark.parametrize("line", [
    "", "   ", "\t", "\ufeff", "```", "```text", "```python", "``` ", "~~~", "---", "***", "===", "___",
    "...", "\u2026", "- ", "# Plan", "## Steps", "# click the button", "// a comment",
    "<commands>", "</commands>", "Plan:", "Here is what I will do:", "Step 1:", "Commands:",
])
def test_noise(line):
    assert is_noise(line)


@pytest.mark.parametrize("line", [
    "click 1 2", "- click 1 2", "```click 1 2```", "```clear", "done", "clear", 'say "Here is the plan:"',
    "done Here is what I did:", "I will click the button", "frobnicate", "#12", "press ctrl+-", "1. click 1 2",
])
def test_not_noise(line):
    assert not is_noise(line)


# --------------------------------------------------------------------------- format


ROUND_TRIP = [
    "click 120 340", "click 120 340 right", "click 120 340 middle x3", "click #12", "click #12 right x2",
    "click", "click right", "click x2", "double 5 6", "double #3", "double", "move 5 6", "move #9",
    "drag 1 2 300 400", "scroll 640 400 0 5", "scroll 640 400 -2 3", "scroll #7 0 -3", "scroll 0 5",
    "scroll -3 0", 'type "hello"', 'type #4 "hello world"', r'type "say \"hi\"\n\tdone\\"',
    r'type "a\r\nb"', "press enter", "press ctrl+shift+t", "press ctrl+plus", "press ctrl+-", "press -",
    "press plus", "press ctrl+`", "press ctrl+'", "press ctrl+,", "press ctrl+[", "press \\", "press ;",
    "press win+printscreen", "hold shift", "hold ctrl+shift", "release shift", "hold mouse",
    "hold mouse right", "release mouse", "release mouse middle", "focus #2", "wait 300", "wait 0",
    'open "Notepad"', r'open "C:\\Users\\me\\notes.txt"', r'open "\\\\nas\\share"',
    'open "https://example.com/a?b=1#c"', 'say "Working on it"', 'ask "Which file?"',
    'done "Saved the file."', 'done ""', "point 10 20", 'point 10 20 "Click here"', "point #5",
    'point #5 "The \\"Send\\" button"', "circle 100 200 30", "arrow 1 2 3 4", "highlight 10 20 300 40",
    "highlight #8", "clear",
]


@pytest.mark.parametrize("line", ROUND_TRIP)
def test_canonical_lines_format_back_to_themselves(line):
    assert format_command(parse_line(line)) == line


@pytest.mark.parametrize("line", ROUND_TRIP + [
    "- CLICK (120, 340) RIGHT 2x", "press Control + Shift + T", "scroll down", "scroll 5 5 up 2",
    "type 'don't stop'", "wait 1.5s", "press #12", "rightclick 5 6", "press plus+a", "done All set",
    r'type "C:\Users\sam\notes.txt"', "press ctrl++", 'type "#hash and \u201cquotes\u201d"',
])
def test_format_round_trips(line):
    cmd = parse_line(line)
    again = parse_line(format_command(cmd))
    again.raw = cmd.raw
    assert again == cmd


def test_format_round_trips_built_commands():
    built = [
        Command("type", text='tab\there "quoted" back\\slash\nnew line'),
        Command("type", n=3, text="  spaces  "),
        Command("open", text="C:\\Program Files\\App\\app.exe"),
        Command("press", keys=("ctrl", "shift", "+")),
        Command("click", n=0, button="middle", count=5),
        Command("scroll", x=1, y=2, dx=-100, dy=100),
        Command("point", x=1, y=2, text="it's here"),
    ]
    for cmd in built:
        again = parse_line(format_command(cmd))
        again.raw = ""
        assert again == cmd


def test_format_rejects_unknown_verbs():
    with pytest.raises(CommandError):
        format_command(Command("teleport"))


def test_quote():
    assert quote('a "b" \\ c\n') == r'"a \"b\" \\ c\n"'


# --------------------------------------------------------------------------- describe


def el(name="Send", role="button", **kw) -> Element:
    return Element(n=kw.pop("n", 12), role=role, name=name, **kw)


@pytest.mark.parametrize("line, element, text", [
    ("click #12", el(), 'Click "Send"'),
    ("click 120 340", None, "Click at (120, 340)"),
    ("click 120 340", el(), 'Click "Send"'),
    ("click #12", None, "Click #12"),
    ("click", None, "Click at the pointer"),
    ("click #12 right", el(), 'Right-click "Send"'),
    ("click 5 6 middle", None, "Middle-click at (5, 6)"),
    ("click #12 x2", el(), 'Double-click "Send"'),
    ("click #12 x3", el(), 'Triple-click "Send"'),
    ("click #12 x4", el(), 'Click "Send" 4 times'),
    ("click #12", el(name=""), "Click the button"),
    ("double #12", el(name="report.docx", role="row"), 'Double-click "report.docx"'),
    ("double 5 6", None, "Double-click at (5, 6)"),
    ("move 5 6", None, "Move to (5, 6)"),
    ("move #12", el(), 'Move to "Send"'),
    ("drag 1 2 3 4", None, "Drag from (1, 2) to (3, 4)"),
    ("scroll 0 5", None, "Scroll down"),
    ("scroll 0 -5", None, "Scroll up"),
    ("scroll 5 0", None, "Scroll right"),
    ("scroll -5 0", None, "Scroll left"),
    ("scroll 10 20 0 3", None, "Scroll down"),
    ("scroll #12 0 3", el(name="Inbox", role="list"), 'Scroll down in "Inbox"'),
    ('type "hello"', None, 'Type "hello"'),
    ('type #12 "hello"', el(name="Search", role="field"), 'Type "hello" into "Search"'),
    ('type #12 "hunter2secret"', el(name="Password", role="field", secure=True), "Type into the password field"),
    (r'type "one\ntwo"', None, 'Type "one two"'),
    ("press ctrl+t", None, "Press Ctrl+T"),
    ("press enter", None, "Press Enter"),
    ("press win+d", None, "Press Win+D"),
    ("hold shift", None, "Hold Shift"),
    ("release shift", None, "Release Shift"),
    ("hold mouse", None, "Hold the left mouse button"),
    ("release mouse right", None, "Release the right mouse button"),
    ("focus #12", el(name="Search", role="field"), 'Focus "Search"'),
    ("focus #12", None, "Focus #12"),
    ("wait 300", None, "Wait 0.3 s"),
    ("wait 1000", None, "Wait 1 s"),
    ("wait 1500", None, "Wait 1.5 s"),
    ('open "Notepad"', None, 'Open "Notepad"'),
    ('say "Working on it"', None, 'Say "Working on it"'),
    ('ask "Which file?"', None, 'Ask "Which file?"'),
    ("done", None, "Done"),
    ('done "Saved the file."', None, "Done: Saved the file."),
    ('point 1 2 "Here"', None, 'Point at "Here"'),
    ("point 1 2", None, "Point at (1, 2)"),
    ("point #12", el(), 'Point at "Send"'),
    ("circle 1 2 3", None, "Circle (1, 2)"),
    ("arrow 1 2 3 4", None, "Draw an arrow to (3, 4)"),
    ("highlight #12", el(), 'Highlight "Send"'),
    ("highlight 1 2 3 4", None, "Highlight an area"),
    ("clear", None, "Clear the drawings"),
])
def test_describe(line, element, text):
    assert describe(parse_line(line), element) == text


def test_describe_truncates_typed_text_at_40_characters():
    text = describe(parse_line('type "' + "abcdefghij" * 6 + '"'))
    assert text == 'Type "' + "abcdefghij" * 4 + '\u2026"'


def test_describe_truncates_long_element_names():
    shown = describe(parse_line("click #1"), el(name="x" * 100))
    assert shown == 'Click "' + "x" * 40 + '\u2026"'


def test_describe_never_shows_text_for_secure_elements():
    cmd = parse_line('type #1 "correct horse battery staple"')
    shown = describe(cmd, el(name="Password", role="field", secure=True))
    assert "correct" not in shown and "horse" not in shown


def test_describe_covers_every_verb():
    for verb in VERBS:
        assert describe(Command(verb, x=1, y=2, x2=3, y2=4, keys=("a",), text="t"))


# --------------------------------------------------------------------------- coordinates


def test_to_frame_px_pixels_is_identity():
    cmd = parse_line("click 500 500")
    assert to_frame_px(cmd, "pixels", 1280, 720) is cmd


@pytest.mark.parametrize("line, expected", [
    ("click 500 500", {"x": 640, "y": 360}),
    ("click 0 0", {"x": 0, "y": 0}),
    ("click 1000 1000", {"x": 1279, "y": 719}),
    ("click 999 999 right x2", {"x": 1278, "y": 719, "button": "right", "count": 2}),
    ("drag 0 0 1000 500", {"x": 0, "y": 0, "x2": 1279, "y2": 360}),
    ("scroll 500 500 0 5", {"x": 640, "y": 360, "dy": 5}),
    ("highlight 100 100 500 500", {"x": 128, "y": 72, "w": 640, "h": 360}),
    ("highlight 0 0 1 1", {"x": 0, "y": 0, "w": 1, "h": 1}),
    ("circle 500 500 100", {"x": 640, "y": 360, "r": 100}),
    ("arrow 250 250 750 750", {"x": 320, "y": 180, "x2": 960, "y2": 540}),
    ("point 500 500 \"x\"", {"x": 640, "y": 360, "text": "x"}),
])
def test_to_frame_px_norm1000(line, expected):
    assert fields(to_frame_px(parse_line(line), "norm1000", 1280, 720)) == expected


def test_to_frame_px_leaves_untargeted_commands_alone():
    for line in ("click #3", "scroll 0 5", "press enter", 'type "x"', "click", "wait 500"):
        cmd = parse_line(line)
        assert to_frame_px(cmd, "norm1000", 1280, 720) == cmd


def test_to_frame_px_keeps_raw_and_does_not_mutate():
    cmd = parse_line("click 500 500")
    out = to_frame_px(cmd, "norm1000", 1280, 720)
    assert (cmd.x, cmd.y) == (500, 500)
    assert out.raw == "click 500 500"


def test_to_frame_px_rejects_points_off_the_grid():
    with pytest.raises(CommandError, match="0-1000"):
        to_frame_px(parse_line("click 1001 5"), "norm1000", 1280, 720)
    with pytest.raises(CommandError, match="0-1000"):
        to_frame_px(parse_line("highlight 0 0 2000 5"), "norm1000", 1280, 720)


def test_to_frame_px_rejects_bad_arguments():
    cmd = parse_line("click 5 5")
    with pytest.raises(ValueError):
        to_frame_px(cmd, "inches", 1280, 720)
    with pytest.raises(ValueError):
        to_frame_px(cmd, "norm1000", 0, 720)


# --------------------------------------------------------------------------- streaming


def test_line_buffer_splits_on_newlines():
    buf = LineBuffer()
    assert buf.feed("click 1 2\nclick 3 4\n") == ["click 1 2", "click 3 4"]
    assert buf.flush() == []


def test_line_buffer_never_splits_an_unfinished_line():
    buf = LineBuffer()
    assert buf.feed("cli") == []
    assert buf.feed("ck 1") == []
    assert buf.pending == "click 1"
    assert buf.feed(" 2\npress en") == ["click 1 2"]
    assert buf.feed("ter") == []
    assert buf.flush() == ["press enter"]
    assert buf.flush() == []


def test_line_buffer_handles_crlf_split_across_deltas():
    buf = LineBuffer()
    assert buf.feed("click 1 2\r") == []
    assert buf.feed("\nclick 3 4\r\n") == ["click 1 2", "click 3 4"]
    assert buf.feed("done\r") == []
    assert buf.flush() == ["done"]


def test_line_buffer_keeps_blank_lines_for_is_noise():
    buf = LineBuffer()
    lines = buf.feed("```\nclick 1 2\n\n```\n")
    assert lines == ["```", "click 1 2", "", "```"]
    assert [line for line in lines if not is_noise(line)] == ["click 1 2"]


def test_line_buffer_ignores_empty_deltas_and_blank_remainders():
    buf = LineBuffer()
    assert buf.feed("") == []
    assert buf.feed("   ") == []
    assert buf.flush() == []


def test_line_buffer_one_character_at_a_time():
    buf = LineBuffer()
    text = 'type "a b"\r\npress ctrl+s\nsay "done"'
    lines = [line for ch in text for line in buf.feed(ch)] + buf.flush()
    assert [format_command(parse_line(line)) for line in lines] == ['type "a b"', "press ctrl+s", 'say "done"']


def test_a_stream_of_messy_model_output():
    stream = (
        "Here is the plan:\n```\n1. click #3\n2. type #4 \u201chello\u201d\n- press Enter  # submit\n"
        "frobnicate now\n```\ndone \"Sent it.\""
    )
    buf = LineBuffer()
    commands, errors = [], []
    for line in buf.feed(stream) + buf.flush():
        if is_noise(line):
            continue
        try:
            commands.append(format_command(parse_line(line)))
        except CommandError as exc:
            errors.append(str(exc))
    assert commands == ["click #3", 'type #4 "hello"', "press enter", 'done "Sent it."']
    assert errors == ['unknown command "frobnicate"']


# --------------------------------------------------------------------------- the prompt block


def test_grammar_help_names_every_verb_and_is_compact():
    for verb in VERBS:
        assert verb in GRAMMAR_HELP
    assert len(GRAMMAR_HELP) < 2500
    assert "cmd+" not in GRAMMAR_HELP and "command+" not in GRAMMAR_HELP


def test_grammar_help_examples_parse():
    examples = GRAMMAR_HELP.split("Examples:\n", 1)[1].strip().splitlines()
    assert 2 <= len(examples) <= 4
    for line in examples:
        cmd = parse_line(line)
        assert format_command(cmd) == line
    assert parse_line(examples[1]).text == r"C:\Users\me\notes.txt"


# --------------------------------------------------------------------------- paste


def test_paste_is_a_type_command_that_goes_through_the_clipboard():
    from voxling.core.commands import PASTE_KEYS, is_paste

    cmd = parse_line(r'paste "Name\tAge\nAda\t36"')
    assert cmd.verb == "type" and cmd.acts and is_paste(cmd)
    assert cmd.keys == PASTE_KEYS and cmd.text == "Name\tAge\nAda\t36"
    assert not is_paste(parse_line('type "x"'))
    target = parse_line('paste #4 "a\tb"')
    assert target.n == 4 and is_paste(target)
    # Round trip, and the step text says what it does.
    assert format_command(cmd) == r'paste "Name\tAge\nAda\t36"'
    assert parse_line(format_command(cmd)).text == cmd.text and is_paste(parse_line(format_command(cmd)))
    assert format_command(target) == r'paste #4 "a\tb"'
    assert describe(cmd) == 'Paste "Name Age Ada 36"'
    assert describe(target, Element(n=4, role="field", name="Notes")) == 'Paste "a b" into "Notes"'
    assert describe(cmd, Element(n=1, role="field", secure=True)) == "Paste into the password field"
    # Real tab and newline characters (a model's JSON escapes) are text too.
    assert parse_line('paste "x\ty\nz"').text == "x\ty\nz"


@pytest.mark.parametrize("line, words", [
    ("paste", "paste needs quoted text"),
    ('paste ""', "paste needs some text"),
    ('paste "a\x07"', "paste text holds control characters"),
])
def test_paste_errors_name_paste(line, words):
    with pytest.raises(CommandError) as err:
        parse_line(line)
    assert words in str(err.value)


def test_grammar_help_teaches_paste_and_tab_separated_blocks():
    assert 'paste "text"' in GRAMMAR_HELP and "\\t presses Tab" in GRAMMAR_HELP
    assert 'paste "Name\\tAge\\nAda\\t36' in GRAMMAR_HELP


# --------------------------------------------------------------------------- do: background skills


def test_do_lines_carry_a_skill_name_and_json_arguments():
    from voxling.core.commands import skill_call, skill_command

    cmd = parse_line('do files.write {"path": "Desktop\\\\a.txt", "text": "a # b", "rows": [[1, "x"]]}  # note')
    assert cmd.verb == "do" and cmd.acts
    assert skill_call(cmd) == ("files.write", {"path": "Desktop\\a.txt", "text": "a # b", "rows": [[1, "x"]]})
    line = format_command(cmd)
    assert line == 'do files.write {"path":"Desktop\\\\a.txt","text":"a # b","rows":[[1,"x"]]}'
    assert parse_line(line).text == cmd.text  # the canonical text reads back unchanged
    assert skill_call(parse_line("do system.battery")) == ("system.battery", {})
    assert skill_call(parse_line("- `do media.pause {}`")) == ("media.pause", {})
    assert skill_command("files.list", {"path": "é"}).text == 'files.list {"path":"é"}'
    assert describe(parse_line("do nothing.known {}")) == "Use nothing.known"


@pytest.mark.parametrize("line, message", [
    ("do", "skill name"),
    ("do Files.write {}", "skill name"),
    ("do files {}", "skill name"),
    ('do files.write "x"', "skill name"),
    ('do files.write {"path": }', "not valid JSON"),
    ('do files.write {"a": 1} extra', "after the JSON"),
    ("do files.write [1, 2]", "skill name"),
])
def test_bad_do_lines_say_what_is_wrong(line, message):
    with pytest.raises(CommandError, match=message):
        parse_line(line)


def test_do_is_in_the_grammar_help_and_prose_about_doing_is_noise():
    assert 'do skill.name {"arg": "value"}' in GRAMMAR_HELP
    assert is_noise("Do the following:") and is_noise("Here is what I will do:")
    assert not is_noise("do files.list {}")
