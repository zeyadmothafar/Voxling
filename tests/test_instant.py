from __future__ import annotations

import pytest

from voxling.core.commands import parse_line
from voxling.core.instant import (ENGLISH, LANGUAGES, LINE_REPEATS, MAXIMIZE, MINIMIZE, REPEAT_WINDOW_S, RESTORE,
                                  InstantState, match_instant)
from voxling.core.safety import SafetyGate


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def state(clock: Clock) -> InstantState:
    return InstantState(clock=clock)


# --------------------------------------------------------------------------- fixed phrases


@pytest.mark.parametrize("said, lines", [
    ("page down", ["press pagedown"]),
    ("page up", ["press pageup"]),
    ("next tab", ["press ctrl+tab"]),
    ("go to the next tab", ["press ctrl+tab"]),
    ("previous tab", ["press ctrl+shift+tab"]),
    ("switch to the previous tab", ["press ctrl+shift+tab"]),
    ("new tab", ["press ctrl+t"]),
    ("open a new tab", ["press ctrl+t"]),
    ("close tab", ["press ctrl+w"]),
    ("close this tab", ["press ctrl+w"]),
    ("close the tab", ["press ctrl+w"]),
    ("reopen closed tab", ["press ctrl+shift+t"]),
    ("reopen the closed tab", ["press ctrl+shift+t"]),
    ("re-open the closed tab", None),
    ("zoom in", ["press ctrl+plus"]),
    ("zoom out", ["press ctrl+-"]),
    ("reset zoom", ["press ctrl+0"]),
    ("zoom reset", ["press ctrl+0"]),
    ("copy", ["press ctrl+c"]),
    ("copy that", ["press ctrl+c"]),
    ("copy this", ["press ctrl+c"]),
    ("paste", ["press ctrl+v"]),
    ("paste it here", ["press ctrl+v"]),
    ("cut", ["press ctrl+x"]),
    ("undo", ["press ctrl+z"]),
    ("undo that", ["press ctrl+z"]),
    ("redo", ["press ctrl+y"]),
    ("select all", ["press ctrl+a"]),
    ("save", ["press ctrl+s"]),
    ("save the file", ["press ctrl+s"]),
    ("find", ["press ctrl+f"]),
    ("refresh", ["press f5"]),
    ("reload", ["press f5"]),
    ("reload the page", ["press f5"]),
    ("go back", ["press alt+left"]),
    ("go forward", ["press alt+right"]),
    ("new window", ["press ctrl+n"]),
    ("close window", ["press alt+f4"]),
    ("close the window", ["press alt+f4"]),
    ("minimize", [MINIMIZE]),
    ("minimise the window", [MINIMIZE]),
    ("maximize", [MAXIMIZE]),
    ("maximize this window", [MAXIMIZE]),
    ("minimise it", [MINIMIZE]),
    ("make this window full screen", [MAXIMIZE]),
    ("restore the window", [RESTORE]),
    ("show desktop", ["press win+d"]),
    ("show the desktop", ["press win+d"]),
    ("switch window", ["press alt+tab"]),
    ("take a screenshot", ["press win+printscreen"]),
    ("screenshot", ["press win+printscreen"]),
    ("lock the computer", ["press win+l"]),
    ("lock my pc", ["press win+l"]),
    ("lock", ["press win+l"]),
    ("click", ["click"]),
    ("click here", ["click"]),
    ("left click", ["click"]),
    ("double click", ["double"]),
    ("double-click", ["double"]),
    ("Double click that", ["double"]),
    ("right click", ["click right"]),
    ("right-click here", ["click right"]),
    ("middle click", ["click middle"]),
    ("triple click", ["click x3"]),
])
def test_fixed_phrases(said, lines):
    assert match_instant(said) == lines


@pytest.mark.parametrize("said", [
    "Next tab.", "NEXT TAB", "  next   tab  ", "next tab!", "please next tab", "next tab please",
    "can you go to the next tab?", "Could you please go to the next tab, please?", "Voxling, next tab",
    "hey Voxling next tab", "next tab, thanks", "next tab now",
])
def test_case_punctuation_and_politeness_are_ignored(said):
    assert match_instant(said) == ["press ctrl+tab"]


# --------------------------------------------------------------------------- scroll


@pytest.mark.parametrize("said, line", [
    ("scroll down", "scroll 0 3"),
    ("scroll up", "scroll 0 -3"),
    ("scroll left", "scroll -3 0"),
    ("scroll right", "scroll 3 0"),
    ("scroll down 5", "scroll 0 5"),
    ("scroll up 10", "scroll 0 -10"),
    ("scroll down by 2", "scroll 0 2"),
    ("scroll down 5 times", "scroll 0 5"),
    ("scroll down three", "scroll 0 3"),
    ("scroll up two notches", "scroll 0 -2"),
    ("scroll right 4 steps", "scroll 4 0"),
    ("scroll down a bit", "scroll 0 1"),
    ("scroll down a little", "scroll 0 1"),
    ("scroll up a little bit", "scroll 0 -1"),
    ("scroll a bit down", "scroll 0 1"),
    ("scroll down a lot", "scroll 0 10"),
    ("scroll left a lot", "scroll -10 0"),
    ("Scroll down.", "scroll 0 3"),
    ("can you scroll down a bit?", "scroll 0 1"),
    ("scroll to the top", "press ctrl+home"),
    ("scroll up to the top", "press ctrl+home"),
    ("scroll to the bottom", "press ctrl+end"),
    ("scroll down to the bottom", "press ctrl+end"),
    ("scroll all the way down", "press ctrl+end"),
    ("go to the top", "press ctrl+home"),
])
def test_scroll(said, line):
    assert match_instant(said) == [line]


@pytest.mark.parametrize("said", [
    "scroll", "scroll down 0", "scroll down 500", "scroll down 51", "scroll sideways", "scroll down fast",
    "scroll down and click the link", "scroll down until you see the footer", "scroll left to the top",
    "scroll down 5 6", "scroll to the comments", "scroll down the page a bit more please and stop",
])
def test_scroll_that_is_not_instant(said):
    assert match_instant(said) is None


def test_again_repeats_the_last_scroll(state):
    assert match_instant("scroll down 4", state) == ["scroll 0 4"]
    for said in ("again", "once more", "one more time", "more", "do it again", "keep going", "Again!"):
        assert match_instant(said, state) == ["scroll 0 4"], said


def test_a_little_more_halves_the_last_scroll(state):
    assert match_instant("scroll up 5", state) == ["scroll 0 -5"]
    assert match_instant("a little more", state) == ["scroll 0 -3"]
    assert match_instant("a bit more", state) == ["scroll 0 -2"]
    assert match_instant("a little more", state) == ["scroll 0 -1"]
    assert match_instant("a little more", state) == ["scroll 0 -1"]
    assert match_instant("again", state) == ["scroll 0 -1"]


def test_repeat_keeps_horizontal_scrolls_horizontal(state):
    match_instant("scroll right 6", state)
    assert match_instant("a little more", state) == ["scroll 3 0"]


def test_repeat_expires_after_15_seconds(state, clock):
    match_instant("scroll down", state)
    clock.now += REPEAT_WINDOW_S - 0.5
    assert match_instant("again", state) == ["scroll 0 3"]  # and this refreshes the window
    clock.now += REPEAT_WINDOW_S - 0.5
    assert match_instant("again", state) == ["scroll 0 3"]
    clock.now += REPEAT_WINDOW_S + 0.5
    assert match_instant("again", state) is None
    assert match_instant("more", state) is None


def test_repeat_needs_a_previous_scroll(state):
    for said in ("again", "more", "a little more", "once more"):
        assert match_instant(said, state) is None
        assert match_instant(said) is None
    match_instant("next tab", state)
    assert match_instant("again", state) is None
    match_instant("scroll to the top", state)
    assert match_instant("again", state) is None


def test_the_loop_can_note_a_model_scroll(state, clock):
    state.note_scroll(0, 8)
    assert state.recent_scroll() == (0, 8)
    assert match_instant("a little more", state) == ["scroll 0 4"]
    state.note_scroll(0, 0)  # not a scroll: ignored
    assert state.recent_scroll() == (0, 4)
    state.forget()
    assert match_instant("again", state) is None


def test_default_state_uses_a_real_clock():
    state = InstantState()
    assert match_instant("scroll down", state) == ["scroll 0 3"]
    assert match_instant("again", state) == ["scroll 0 3"]


# --------------------------------------------------------------------------- press


@pytest.mark.parametrize("said, line", [
    ("press enter", "press enter"),
    ("press Enter.", "press enter"),
    ("press ctrl+shift+t", "press ctrl+shift+t"),
    ("press Ctrl+C", "press ctrl+c"),
    ("press control c", "press ctrl+c"),
    ("press control shift t", "press ctrl+shift+t"),
    ("press control plus t", "press ctrl+t"),
    ("press control and c", "press ctrl+c"),
    ("press control plus plus", "press ctrl+plus"),
    ("press alt f4", "press alt+f4"),
    ("press the escape key", "press escape"),
    ("press escape", "press escape"),
    ("press tab", "press tab"),
    ("press page down", "press pagedown"),
    ("press windows d", "press win+d"),
    ("hit enter", "press enter"),
    ("press f5", "press f5"),
    ("press delete", "press delete"),
    ("press the mute key", "press mute"),
    ("press the home key", "press home"),
    ("please press enter", "press enter"),
])
def test_press(said, line):
    assert match_instant(said) == [line]


@pytest.mark.parametrize("said", [
    "press", "press the send button", "press play", "press mute", "press home", "press end", "press pause",
    "press enter twice", "press enter and then tab", "press up down", "press ok", "press the red button",
    "press submit", "press a b c d e f g h", "press on the link",
])
def test_press_that_is_not_a_key(said):
    assert match_instant(said) is None


# --------------------------------------------------------------------------- type


@pytest.mark.parametrize("said, line", [
    ("type hello", 'type "hello"'),
    ("type hello world", 'type "hello world"'),
    ("Type hello world.", 'type "hello world"'),
    ("type Hello World", 'type "Hello World"'),
    ("type how are you?", 'type "how are you?"'),
    ("type wow!", 'type "wow!"'),
    ('type "hello"', 'type "hello"'),
    ('type "Hello, World!"', 'type "Hello, World!"'),
    ("type 'see you at 5'", 'type "see you at 5"'),
    ("type \u201csmart quotes\u201d", 'type "smart quotes"'),
    ('type "a reply to Anna"', 'type "a reply to Anna"'),
    ("type I'll be there in five minutes", 'type "I\'ll be there in five minutes"'),
    ("please type hello", 'type "hello"'),
    ("type 12345", 'type "12345"'),
    ("type C:\\Users\\me", 'type "C:\\\\Users\\\\me"'),
    ('type she said "hi"', 'type "she said \\"hi\\""'),
    ("type please", 'type "please"'),
    ("type scroll down", 'type "scroll down"'),
])
def test_type(said, line):
    lines = match_instant(said)
    assert lines == [line]
    parse_line(line)  # what we emit is a valid command


@pytest.mark.parametrize("said", [
    "type", "type ", "type a reply to Anna", "type the password", "type my address", "type in the search box",
    "type hello in the search box", "type hello into the form", "type hello and press enter",
    "type hello then send it", "type something funny", "type it out", "type your name",
    'type "hello" in the search box', "type hello to the group chat for the team", "type " + "x" * 6000,
])
def test_type_that_is_a_task(said):
    assert match_instant(said) is None


def test_typed_text_keeps_its_exact_characters():
    lines = match_instant('type "  tab\there \\ back  "')
    assert lines is None  # a tab is a control character: let the model handle it
    assert parse_line(match_instant("type 50% off \\ today")[0]).text == "50% off \\ today"
    assert parse_line(match_instant("type \u0645\u0631\u062d\u0628\u0627")[0]).text == "\u0645\u0631\u062d\u0628\u0627"


# --------------------------------------------------------------------------- open


@pytest.mark.parametrize("said, line", [
    ("open notepad", 'open "notepad"'),
    ("Open Notepad.", 'open "Notepad"'),
    ("open the downloads folder", 'open "downloads"'),
    ("open my documents folder", 'open "documents"'),
    ("open downloads", 'open "downloads"'),
    ("launch chrome", 'open "chrome"'),
    ("launch the calculator app", 'open "calculator"'),
    ("open file explorer", 'open "file explorer"'),
    ("open control panel", 'open "control panel"'),
    ("open visual studio code", 'open "visual studio code"'),
    ("open task manager please", 'open "task manager"'),
    ("can you open settings?", 'open "settings"'),
    ("open youtube.com", 'open "youtube.com"'),
    ("open https://example.com/a?b=1", 'open "https://example.com/a?b=1"'),
    ("open C:\\Users\\me\\notes.txt", 'open "C:\\\\Users\\\\me\\\\notes.txt"'),
    ("open up the recycle bin", 'open "recycle bin"'),
    ("open Microsoft Word", 'open "Microsoft Word"'),
    ('open "notepad"', 'open "notepad"'),
    ('open "The Last of Us"', 'open "The Last of Us"'),
    ("open 'C:\\Users\\me\\My Files'", 'open "C:\\\\Users\\\\me\\\\My Files"'),
])
def test_open(said, line):
    assert match_instant(said) == [line]
    assert parse_line(line).verb == "open"


@pytest.mark.parametrize("said", [
    "open", "open it", "open this", "open that", "open the link", "open the first result", "open the file",
    "open file", "open the folder", "open the menu", "open the file menu", "open the last email from Bob",
    "open the settings and turn on dark mode", "open notepad and type hello", "open a file", "open a new document",
    "open the attachment", "open chrome then go to youtube", "open the pdf", "open the next one",
    "open settings for the display", "open one two three four five", "open " + "x" * 80,
    'open ""', 'open "notepad" and type hello', "open C:\\Program Files\\App folder thing",
])
def test_open_that_is_a_task(said):
    assert match_instant(said) is None


# --------------------------------------------------------------------------- strictness


@pytest.mark.parametrize("said", [
    "", "   ", "?", "what's the weather today", "send an email to Bob", "click the Send button",
    "click on the blue link", "double click the file", "right click the desktop and make a new folder",
    "copy this into a new document", "save as report.pdf", "save and close", "find the cheapest flight",
    "undo the last three changes", "go back to the home page", "close all the tabs", "new tab and go to gmail",
    "zoom in on the map", "paste and press enter", "next", "tab", "scroll down\nscroll down", "lock the door",
    "screenshot the window and email it", "minimize everything except chrome", "again and again", "more results",
    "please", "thanks", "delete this file", "shut down the computer", "restart",
])
def test_anything_longer_or_ambiguous_goes_to_the_model(said):
    assert match_instant(said) is None


def test_non_text_and_unknown_language():
    assert match_instant(None) is None  # type: ignore[arg-type]
    assert match_instant(42) is None  # type: ignore[arg-type]
    assert match_instant("scroll down", language="xx") is None


def test_every_phrase_in_the_table_matches_and_parses():
    seen: set[str] = set()
    for line, phrases in ENGLISH.commands.items():
        parse_line(line)
        for phrase in phrases:
            assert phrase not in seen, f"{phrase!r} is listed twice"
            seen.add(phrase)
            assert phrase == phrase.lower().strip()
            assert not set(phrase.split()) & ENGLISH.fillers, f"{phrase!r} holds a filler word"
            assert match_instant(phrase) == [line] * LINE_REPEATS.get(line, 1), phrase
    assert LANGUAGES["en"] is ENGLISH


def test_every_match_is_a_valid_command_that_the_gate_sees():
    gate = SafetyGate()
    said = ["scroll down", "next tab", "copy", "click", "double click", "right click", "open notepad",
            "type hello", "press ctrl+s", "lock the computer", "take a screenshot", "zoom in"]
    for phrase in said:
        for line in match_instant(phrase) or []:
            cmd = parse_line(line)
            assert gate.check(cmd, mode="drive").decision == "allow"
            assert gate.check(cmd, mode="guide").decision == "deny"


def test_instant_lines_still_go_through_the_gate():
    gate = SafetyGate()
    (line,) = match_instant("type format c:")
    assert gate.check(parse_line(line), mode="drive").decision == "deny"
    (line,) = match_instant("open C:\\Users\\me\\setup.exe")
    assert gate.check(parse_line(line), mode="drive").decision == "confirm"
    (line,) = match_instant("press shift+delete")
    assert gate.check(parse_line(line), mode="drive").decision == "confirm"
