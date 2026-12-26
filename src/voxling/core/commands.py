"""The command grammar: parse, format and describe one command per line.

The grammar is defined in docs/ARCHITECTURE.md; ``GRAMMAR_HELP`` is the copy
the planner prompt embeds. ``parse_line`` is forgiving about the wrapping
models add (bullets, numbering, backticks, commas, parentheses, smart quotes,
a trailing ``# comment``, upper-case verbs) and strict about meaning: a line
that does not say exactly what to do raises ``CommandError`` with a short
message the model can act on.

Representation notes for callers:

* A bare ``click`` / ``double`` / ``scroll DX DY`` leaves ``x``, ``y`` and
  ``n`` as ``None``: it acts at the pointer.
* ``hold mouse [button]`` / ``release mouse [button]`` are ``hold`` /
  ``release`` with ``keys == (MOUSE,)`` and ``button`` set.
* ``press #N`` parses to ``click #N``.
* ``paste "text"`` is a ``type`` command with ``keys == PASTE_KEYS``: the
  text goes in through the clipboard and Ctrl+V instead of key by key, and
  every rule that applies to typing (the safety gate, confirmations, the
  modes, the kill switch, the foreground check) applies to it unchanged.
  ``is_paste(cmd)`` tells the two apart.
* Backslashes: ``\\"  \\\\  \\n  \\t  \\r`` are escapes. A string holding a
  backslash that starts none of these was written raw (a Windows path such as
  ``"C:\\Users\\me"``), so every backslash in it is kept as typed. A raw path
  whose backslashes all look like escapes (``"C:\\temp\\notes.txt"``) cannot be
  told from text with line breaks and is refused with a message asking for
  doubled backslashes.
* ``do skill.name {"arg": "value"}`` runs a background skill. The command keeps
  the skill name and its arguments as compact JSON in ``text``
  (``"files.write {"path":"notes.txt"}"``); ``skill_call(cmd)`` gives them back
  as ``(name, args)``. The JSON is read as JSON (no escapes of this grammar).
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import replace
from typing import Callable

from .keys import display_combo, parse_combo
from .types import VERBS, Command, CommandError, Element

MOUSE = "mouse"  # the pseudo-key of "hold mouse" / "release mouse"
PASTE_KEYS: tuple[str, ...] = ("ctrl", "v")  # the keys of a type command that goes in through the clipboard
BUTTONS: tuple[str, ...] = ("left", "right", "middle")

MAX_TEXT = 5000  # characters in one type / say / ask / done
MAX_OPEN = 2000  # characters in an open target
MAX_LABEL = 200  # characters in a point label
MAX_WAIT_MS = 60_000
MAX_CLICKS = 5
MAX_SCROLL = 100  # wheel notches in one command, each axis
MAX_COORD = 100_000
MAX_SKILL_ARGS = 20_000  # characters of JSON arguments in one do line
# group.action, or a connected app's tool: mcp.<app>.<tool>, the tool named as its server names it
# (``connections.policy.safe_name``: mcp.grok-build.ask, mcp.notion.notion-search)
SKILL_NAME = re.compile(r"mcp\.[a-z][a-z0-9_-]*\.[A-Za-z0-9][A-Za-z0-9_\-./:]*|[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*")
DEFAULT_SCROLL = 3  # notches for "scroll down" with no amount
GRID = 1000  # the "norm1000" coordinate space runs 0..GRID on both axes

GRAMMAR_HELP = """\
One command per line and nothing else on the line.
X Y are coordinates in the newest screenshot. #N is an element number from the element list.

click X Y [left|right|middle] [xN]      click #N [right|middle] [xN]
double X Y                              double #N
move X Y                                move #N
drag X1 Y1 X2 Y2
scroll X Y DX DY                        scroll #N DX DY          scroll DX DY   (at the pointer)
type "text"                             type #N "text"
paste "text"                            paste #N "text"
press KEY[+KEY...]
hold KEY          release KEY           hold mouse [button]      release mouse [button]
focus #N
wait MS
open "app name, folder, file path or URL"
say "short message to the user"
ask "a question; ends the turn and waits for the user's answer"
done "one-sentence summary; ends the task"
point X Y ["label"]     point #N ["label"]
circle X Y R            arrow X1 Y1 X2 Y2
highlight X Y W H       highlight #N        clear
do skill.name {"arg": "value"}          (a background skill from the list of skills; JSON arguments)

- Scroll amounts are wheel notches: DY > 0 scrolls down, DX > 0 scrolls right.
- Keys: ctrl shift alt win, enter tab escape space backspace delete insert home end
  pageup pagedown up down left right, f1..f24, letters, digits, punctuation,
  printscreen, volumeup, volumedown, mute.
- Strings use double quotes. Inside one write \\" for a quote, \\\\ for a backslash,
  \\n for a new line and \\t for a tab. In type and paste, \\t presses Tab and \\n presses Enter.
- paste puts the text in at once through the clipboard: use it for a block of text or for
  filling a table. In a spreadsheet, go to the first cell, then paste the rows in one line,
  columns separated by \\t and rows by \\n, e.g. paste "Name\\tAge\\nAda\\t36\\nAlan\\t41".

Examples:
click #12
type #4 "C:\\\\Users\\\\me\\\\notes.txt"
press ctrl+shift+t
scroll 640 400 0 5
"""

# --------------------------------------------------------------------------- lexing

# Other spellings of a verb, keyed by the compact form: verb and preset fields.
_VERB_ALIASES: dict[str, tuple[str, dict[str, str]]] = {
    "key": ("press", {}), "hotkey": ("press", {}), "keypress": ("press", {}),
    "doubleclick": ("double", {}), "dblclick": ("double", {}),
    "leftclick": ("click", {}),
    "rightclick": ("click", {"button": "right"}),
    "middleclick": ("click", {"button": "middle"}),
    "hover": ("move", {}),
    "sleep": ("wait", {}),
}

_EDGE_INVISIBLES = "\ufeff\u200b\u2060"
_BULLET = re.compile(r"^(?:[-*\u2022\u2013\u2014>]\s+|\(?\d{1,3}[.)]\s+)")
_VERB = re.compile(r"(?:(?:double|right|middle|left)[\s_\-]+click|[A-Za-z]+(?:_[A-Za-z]+)*)(?![A-Za-z0-9])", re.I)
_SEPARATORS = re.compile(r"[\s,()\[\]]+")
_COMMENT = re.compile(r"\s#(?!\d).*$", re.S)  # "#12" is an element, never a comment
_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")
_ELEMENT = re.compile(r"#(\d{1,5})")
_COUNT = re.compile(r"[x\u00d7*](\d{1,3})|(\d{1,3})[x\u00d7]")
_WAIT = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*(ms|milliseconds?|s|secs?|seconds?)?")

# Opening quote -> the characters that may close it. A plain double quote is
# closed by the first unescaped double quote; the others (which models use
# around text holding apostrophes) are closed by the one that ends the line.
_QUOTES: dict[str, str] = {
    '"': '"',
    "'": "'",
    "\u201c": "\u201d\u201c\"",
    "\u201d": "\u201d\"",
    "\u201e": "\u201c\u201d\"",
    "\u2018": "\u2019'",
    "\u2019": "\u2019'",
    "\u00ab": "\u00bb",
}
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'"}
_ESCAPE = re.compile(r"\\(.?)", re.S)
# "C:\new" or "\\nas\temp": a path whose every backslash happens to look like
# an escape: the escape letter is followed by more lower-case letters. (An
# upper-case letter after a backslash is never an escape, so "C:\Temp" is read
# as raw; "A:\nThe answer" and "x:\t1" are a label and a line break or tab.)
_AMBIGUOUS_PATH = re.compile(r"(?:(?<![A-Za-z0-9])[A-Za-z]:|(?:^|(?<=\s))\\\\[\w.$-]+)\\[ntr][a-z]")

_DIRECTIONS: dict[str, tuple[int, int]] = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}


def _strip_edges(line: str) -> str:
    return line.strip().strip(_EDGE_INVISIBLES).strip()


def _clean(line: str) -> str:
    """Remove what models wrap a command in: bullets, numbering, backticks."""
    s = _strip_edges(line)
    for _ in range(2):  # "1. - click 3 4"
        s = _BULLET.sub("", s, count=1)
    if s.endswith("```"):
        s = s[:-3].rstrip()
    lead = len(s) - len(s.lstrip("`"))
    if lead:
        s = s[lead:]
        trail = len(s) - len(s.rstrip("`"))
        if trail:  # the backtick itself is a key: only drop the wrapping ones
            s = s[: len(s) - min(lead, trail)]
    return s.strip()


def _verb_of(cleaned: str) -> tuple[str, dict[str, str], str, str] | None:
    """(verb, preset fields, the word as written, the rest of the line), or None."""
    m = _VERB.match(cleaned)
    if not m:
        return None
    word = re.sub(r"[\s_\-]+", "", m.group(0).lower())
    verb, preset = _VERB_ALIASES.get(word, (word, {}))
    return verb, preset, m.group(0), cleaned[m.end():].strip()


def _strip_comment(rest: str) -> str:
    return _COMMENT.sub("", rest)


def _tokens(rest: str) -> list[str]:
    return [t for t in _SEPARATORS.split(_strip_comment(rest)) if t]


def _round(value: float) -> int:
    """Round half away from zero (``round`` would turn 2.5 into 2)."""
    return int(math.copysign(math.floor(abs(value) + 0.5), value))


def _number(token: str) -> int | None:
    if not _NUMBER.fullmatch(token):
        return None
    value = float(token)
    if abs(value) > 1e9:
        raise CommandError(f"number too large: {token[:16]}")
    return _round(value)


def _leading_element(tokens: list[str]) -> tuple[int | None, list[str]]:
    if not tokens or not tokens[0].startswith("#"):
        return None, tokens
    m = _ELEMENT.fullmatch(tokens[0])
    if not m:
        raise CommandError(f'bad element reference "{tokens[0][:12]}"; write #N with a number from the element list')
    return int(m.group(1)), tokens[1:]


def _leading_numbers(tokens: list[str]) -> tuple[list[int], list[str]]:
    nums: list[int] = []
    for t in tokens:
        value = _number(t)
        if value is None:
            break
        nums.append(value)
    return nums, tokens[len(nums):]


def _point(x: int, y: int) -> tuple[int, int]:
    if x < 0 or y < 0:
        raise CommandError(f"coordinates cannot be negative: {x} {y}")
    if x > MAX_COORD or y > MAX_COORD:
        raise CommandError(f"coordinates are outside any screen: {x} {y}")
    return x, y


def _no_extras(verb: str, extras: list[str], usage: str) -> None:
    if extras:
        raise CommandError(f'unexpected "{extras[0][:16]}" after {verb}; write {usage}')


# --------------------------------------------------------------------------- strings


def quote(text: str) -> str:
    """Double-quote ``text`` with the escapes ``parse_line`` reads."""
    out = text.replace("\\", "\\\\").replace('"', '\\"')
    out = out.replace("\n", "\\n").replace("\t", "\\t").replace("\r", "\\r")
    return f'"{out}"'


def _unescape(body: str) -> str:
    if "\\" not in body:
        return body
    if any(m.group(1) not in _ESCAPES for m in _ESCAPE.finditer(body)):
        # A backslash that starts no escape: the model wrote backslashes raw.
        return body.replace('\\"', '"')
    if _AMBIGUOUS_PATH.search(body):
        raise CommandError('ambiguous backslash in a Windows path; write every backslash as \\\\ inside quotes')
    return _ESCAPE.sub(lambda m: _ESCAPES[m.group(1)], body)


def _find_quote(rest: str) -> int:
    """Index of the first quote character before any trailing comment, or -1."""
    comment = _COMMENT.search(rest)
    limit = comment.start() if comment else len(rest)
    for i, ch in enumerate(rest[:limit]):
        if ch in _QUOTES:
            return i
    return -1


def _read_string(s: str) -> str:
    """The text of the quoted string ``s`` starts with; only a comment may follow it."""
    closers = _QUOTES[s[0]]
    strict = s[0] == '"'
    end, i = -1, 1
    while i < len(s):
        ch = s[i]
        if ch == "\\":
            i += 2
            continue
        if ch in closers:
            tail = s[i + 1:].strip()
            if strict or not tail or tail.startswith("#"):
                end = i
                break
        i += 1
    if end < 0:
        # "C:\Users\me\" : the path's last backslash swallowed the closing quote.
        if len(s) >= 3 and s[-1] in closers and s[-2] == "\\":
            end = len(s) - 1
        else:
            raise CommandError('unterminated string; close it with "')
    tail = s[end + 1:].strip()
    if tail and not tail.startswith("#"):
        raise CommandError('unexpected text after the closing quote; write \\" for a quote inside the text')
    return _unescape(s[1:end])


def _has_control(text: str, allowed: str = "") -> bool:
    return any((ord(c) < 32 or ord(c) == 127) and c not in allowed for c in text)


def _talk_text(rest: str) -> str:
    """Text of say / ask / done. These never touch the computer, so quoting
    mistakes are repaired instead of refused."""
    if not rest or rest[0] not in _QUOTES:
        return rest
    try:
        return _read_string(rest)
    except CommandError:
        body = rest[1:]
        if body and body[-1] in _QUOTES[rest[0]]:
            body = body[:-1]
        return body.replace('\\"', '"')


# --------------------------------------------------------------------------- one parser per verb


def _click_options(verb: str, options: list[str]) -> tuple[str, int]:
    button, count = "left", 1
    i = 0
    while i < len(options):
        word = options[i].lower()
        m = _COUNT.fullmatch(word)
        if word in BUTTONS:
            button = word
        elif m:
            count = int(m.group(1) or m.group(2))
        elif word in ("x", "\u00d7") and i + 1 < len(options) and options[i + 1].isdigit():
            count = int(options[i + 1])
            i += 1
        else:
            raise CommandError(f'unknown {verb} option "{options[i][:16]}"; use left, right, middle or xN')
        i += 1
    if not 1 <= count <= MAX_CLICKS:
        raise CommandError(f"click count must be 1-{MAX_CLICKS}")
    return button, count


def _parse_click(verb: str, rest: str) -> Command:
    n, tokens = _leading_element(_tokens(rest))
    nums, options = _leading_numbers(tokens)
    cmd = Command(verb)
    if n is not None:
        if nums:
            raise CommandError(f"{verb} takes #N or X Y, not both")
        cmd.n = n
    elif len(nums) == 2:
        cmd.x, cmd.y = _point(nums[0], nums[1])
    elif len(nums) == 3 and verb == "click":
        raise CommandError("click takes X Y; write x2 for two clicks")
    elif nums:
        raise CommandError(f"{verb} needs X Y or #N")
    button, count = _click_options(verb, options)
    if verb == "double":
        if (button, count) != ("left", 1):
            raise CommandError("double takes no options; use click X Y right x2")
    else:
        cmd.button, cmd.count = button, count
    return cmd


def _parse_move(verb: str, rest: str) -> Command:
    n, tokens = _leading_element(_tokens(rest))
    nums, extras = _leading_numbers(tokens)
    _no_extras(verb, extras, "move X Y or move #N")
    if n is not None and not nums:
        return Command(verb, n=n)
    if n is None and len(nums) == 2:
        x, y = _point(nums[0], nums[1])
        return Command(verb, x=x, y=y)
    raise CommandError("move needs X Y or #N")


def _four_numbers(verb: str, rest: str, usage: str) -> list[int]:
    nums, extras = _leading_numbers(_tokens(rest))
    if len(nums) != 4 or extras:
        raise CommandError(f"{verb} needs {usage}")
    return nums


def _parse_drag(verb: str, rest: str) -> Command:
    x1, y1, x2, y2 = _four_numbers(verb, rest, "X1 Y1 X2 Y2")
    x1, y1 = _point(x1, y1)
    x2, y2 = _point(x2, y2)
    if (x1, y1) == (x2, y2):
        raise CommandError("drag needs two different points")
    return Command(verb, x=x1, y=y1, x2=x2, y2=y2)


def _parse_scroll(verb: str, rest: str) -> Command:
    n, tokens = _leading_element(_tokens(rest))
    words = [t.lower() for t in tokens]
    direction = next((i for i, w in enumerate(words) if w in _DIRECTIONS), -1)
    cmd = Command(verb, n=n)
    usage = "scroll needs X Y DX DY, #N DX DY or DX DY (wheel notches)"
    if direction >= 0:
        # "scroll down", "scroll 640 400 down 5", "scroll #7 up 2"
        where, extra_before = _leading_numbers(tokens[:direction])
        amount, extra_after = _leading_numbers(tokens[direction + 1:])
        if extra_before or extra_after or len(amount) > 1 or len(where) not in (0, 2) or (where and n is not None):
            raise CommandError(usage)
        notches = amount[0] if amount else DEFAULT_SCROLL
        if notches < 0:
            raise CommandError("scroll amount after a direction cannot be negative")
        ux, uy = _DIRECTIONS[words[direction]]
        cmd.dx, cmd.dy = ux * notches, uy * notches
    else:
        where, extras = _leading_numbers(tokens)
        if extras or (n is not None and len(where) != 2) or (n is None and len(where) not in (2, 4)):
            raise CommandError(usage)
        cmd.dx, cmd.dy = where[-2], where[-1]
        where = where[:-2]
    if where:
        cmd.x, cmd.y = _point(where[0], where[1])
    if abs(cmd.dx) > MAX_SCROLL or abs(cmd.dy) > MAX_SCROLL:
        raise CommandError(f"scroll amounts are wheel notches, at most {MAX_SCROLL}; use a small number such as 5")
    if cmd.dx == 0 and cmd.dy == 0:
        raise CommandError("scroll needs a non-zero DX or DY")
    return cmd


def _parse_type(verb: str, rest: str) -> Command:
    usage = f'{verb} needs quoted text: {verb} "text" or {verb} #N "text"'
    i = _find_quote(rest)
    if i < 0:
        raise CommandError(usage)
    head = [t for t in _SEPARATORS.split(rest[:i].replace(":", " ")) if t]
    n = None
    if head:
        m = _ELEMENT.fullmatch(head[0]) if len(head) == 1 else None
        if not m:
            raise CommandError(usage)
        n = int(m.group(1))
    text = _read_string(rest[i:])
    if not text:
        raise CommandError(f"{verb} needs some text")
    if len(text) > MAX_TEXT:
        raise CommandError(f"{verb} text is longer than {MAX_TEXT} characters; split it into several lines")
    if _has_control(text, allowed="\n\t\r"):
        raise CommandError(f"{verb} text holds control characters")
    if verb == "paste":
        return Command("type", n=n, text=text, keys=PASTE_KEYS)
    return Command(verb, n=n, text=text)


def is_paste(cmd: Command) -> bool:
    """A ``paste`` line: a ``type`` command whose text goes in through the clipboard."""
    return cmd.verb == "type" and tuple(cmd.keys) == PASTE_KEYS


def _parse_press(verb: str, rest: str) -> Command:
    body = _strip_comment(rest).strip()
    if re.match(r"#\d", body):
        return _parse_click("click", rest)  # "press #N" is "click #N"
    if len(body) >= 2 and body[0] == body[-1] and body[0] in "\"'":
        body = body[1:-1].strip()
    if not body:
        raise CommandError("press needs a key, e.g. press enter or press ctrl+s")
    return Command(verb, keys=parse_combo(body))


def _parse_hold(verb: str, rest: str) -> Command:
    body = _strip_comment(rest).strip()
    words = body.lower().split()
    if words and words[0] == MOUSE:
        if len(words) == 1:
            return Command(verb, keys=(MOUSE,))
        if len(words) == 2 and words[1] in BUTTONS:
            return Command(verb, keys=(MOUSE,), button=words[1])
        raise CommandError(f"{verb} mouse takes left, right or middle")
    if not body:
        raise CommandError(f"{verb} needs a key or mouse, e.g. {verb} shift")
    return Command(verb, keys=parse_combo(body))


def _parse_focus(verb: str, rest: str) -> Command:
    n, extras = _leading_element(_tokens(rest))
    if n is None or extras:
        raise CommandError("focus needs #N (an element number)")
    return Command(verb, n=n)


def _parse_wait(verb: str, rest: str) -> Command:
    m = _WAIT.fullmatch(_strip_comment(rest).strip().lower())
    if not m:
        raise CommandError("wait needs milliseconds, e.g. wait 500")
    value = float(m.group(1)) * (1000 if (m.group(2) or "ms").startswith("s") else 1)
    if not 0 <= value <= MAX_WAIT_MS:
        raise CommandError(f"wait must be 0-{MAX_WAIT_MS} ms")
    return Command(verb, ms=_round(value))


def _parse_open(verb: str, rest: str) -> Command:
    if not rest or rest[0] not in _QUOTES:
        raise CommandError('open needs a quoted target: open "Notepad"')
    text = _read_string(rest).strip()
    if not text:
        raise CommandError('open needs a target: open "Notepad"')
    if len(text) > MAX_OPEN or _has_control(text):
        raise CommandError("open takes one line: an app name, folder, file path or URL")
    return Command(verb, text=text)


def _parse_talk(verb: str, rest: str) -> Command:
    text = _talk_text(rest).strip()
    if not text and verb != "done":
        raise CommandError(f'{verb} needs text: {verb} "..."')
    if len(text) > MAX_TEXT:
        raise CommandError(f"{verb} text is longer than {MAX_TEXT} characters")
    return Command(verb, text=text)


def _parse_point(verb: str, rest: str) -> Command:
    usage = 'point needs X Y or #N, then an optional "label"'
    i = _find_quote(rest)
    label = ""
    if i >= 0:
        label = " ".join(_read_string(rest[i:]).split())
        if len(label) > MAX_LABEL:
            raise CommandError(f"point label is longer than {MAX_LABEL} characters")
        rest = rest[:i]
    n, tokens = _leading_element(_tokens(rest))
    nums, extras = _leading_numbers(tokens)
    if extras:
        raise CommandError(usage)
    if n is not None and not nums:
        return Command(verb, n=n, text=label)
    if n is None and len(nums) == 2:
        x, y = _point(nums[0], nums[1])
        return Command(verb, x=x, y=y, text=label)
    raise CommandError(usage)


def _parse_circle(verb: str, rest: str) -> Command:
    nums, extras = _leading_numbers(_tokens(rest))
    if len(nums) != 3 or extras:
        raise CommandError("circle needs X Y R")
    x, y = _point(nums[0], nums[1])
    if not 0 < nums[2] <= MAX_COORD:
        raise CommandError("circle needs a positive radius R")
    return Command(verb, x=x, y=y, r=nums[2])


def _parse_arrow(verb: str, rest: str) -> Command:
    x1, y1, x2, y2 = _four_numbers(verb, rest, "X1 Y1 X2 Y2")
    x1, y1 = _point(x1, y1)
    x2, y2 = _point(x2, y2)
    if (x1, y1) == (x2, y2):
        raise CommandError("arrow needs two different points")
    return Command(verb, x=x1, y=y1, x2=x2, y2=y2)


def _parse_highlight(verb: str, rest: str) -> Command:
    n, tokens = _leading_element(_tokens(rest))
    if n is not None:
        _no_extras(verb, tokens, "highlight #N")
        return Command(verb, n=n)
    x, y, w, h = _four_numbers(verb, rest, "X Y W H or #N")
    x, y = _point(x, y)
    if not (0 < w <= MAX_COORD and 0 < h <= MAX_COORD):
        raise CommandError("highlight needs a positive width and height")
    return Command(verb, x=x, y=y, w=w, h=h)


def _parse_clear(verb: str, rest: str) -> Command:
    _no_extras(verb, _tokens(rest), "clear on its own")
    return Command(verb)


def _skill_text(name: str, args: dict) -> str:
    return name + " " + json.dumps(args, ensure_ascii=False, separators=(",", ":"))


def _parse_do(verb: str, rest: str) -> Command:
    usage = 'do needs a skill name and its arguments as JSON: do files.write {"path": "notes.txt", "text": "hi"}'
    body = rest.strip()
    m = SKILL_NAME.match(body)
    if not m:
        raise CommandError(usage)
    name, tail = m.group(0), body[m.end():].strip()
    if tail and not tail.startswith(("{", "#")):
        raise CommandError(usage)
    if len(tail) > MAX_SKILL_ARGS:
        raise CommandError(f"do arguments are longer than {MAX_SKILL_ARGS} characters")
    args: object = {}
    if tail.startswith("{"):
        try:
            args, end = json.JSONDecoder().raw_decode(tail)
        except ValueError as exc:
            raise CommandError(f"do arguments are not valid JSON ({exc.msg}); write them as one JSON object") from None
        after = tail[end:].strip()
        if after and not after.startswith("#"):
            raise CommandError("unexpected text after the JSON arguments of do")
    if not isinstance(args, dict):
        raise CommandError(usage)
    return Command(verb, text=_skill_text(name, args))


def skill_call(cmd: Command) -> tuple[str, dict]:
    """``(skill name, arguments)`` of a ``do`` command. Raises ``CommandError``."""
    if cmd.verb != "do":
        raise CommandError("not a do command")
    name, _, raw = cmd.text.partition(" ")
    try:
        args = json.loads(raw) if raw.strip() else {}
    except ValueError:
        raise CommandError("do arguments are not valid JSON") from None
    if not SKILL_NAME.fullmatch(name) or not isinstance(args, dict):
        raise CommandError("do needs a skill name and a JSON object")
    return name, args


def skill_command(name: str, args: dict) -> Command:
    """The ``do`` command for a call (the inverse of ``skill_call``)."""
    if not SKILL_NAME.fullmatch(name or "") or not isinstance(args, dict):
        raise CommandError("do needs a skill name and a JSON object")
    return Command("do", text=_skill_text(name, args))


_PARSERS: dict[str, Callable[[str, str], Command]] = {
    "click": _parse_click, "double": _parse_click, "move": _parse_move, "drag": _parse_drag,
    "scroll": _parse_scroll, "type": _parse_type, "paste": _parse_type, "press": _parse_press,
    "hold": _parse_hold, "release": _parse_hold, "focus": _parse_focus, "wait": _parse_wait,
    "open": _parse_open, "say": _parse_talk, "ask": _parse_talk, "done": _parse_talk,
    "point": _parse_point, "circle": _parse_circle, "arrow": _parse_arrow,
    "highlight": _parse_highlight, "clear": _parse_clear, "do": _parse_do,
}


# --------------------------------------------------------------------------- public API


def parse_line(line: str) -> Command:
    """Parse one line of model output. Raises ``CommandError``.

    Call ``is_noise`` first: blank lines and code fences are not commands and
    raise here like any other unparseable line.
    """
    if not isinstance(line, str):
        raise CommandError("a command must be text")
    cleaned = _clean(line)
    if not cleaned:
        raise CommandError("empty line")
    found = _verb_of(cleaned)
    if found is None:
        raise CommandError(f'not a command: "{cleaned[:32]}"')
    verb, preset, word, rest = found
    parser = _PARSERS.get(verb)
    if parser is None:
        raise CommandError(f'unknown command "{word[:24]}"')
    if rest.startswith(":"):  # say: "hello"
        rest = rest[1:].lstrip()
    if len(rest) >= 2 and rest[0] == "(" and rest[-1] == ")" and parser is not _parse_talk:  # click(120, 340)
        rest = rest[1:-1].strip()
    cmd = parser(verb, rest)
    if preset and cmd.verb == "click":
        cmd.button = preset["button"]
    cmd.raw = line.strip()
    return cmd


def is_noise(line: str) -> bool:
    """True for lines that are neither a command nor an error: blank lines,
    code fences, separators, headings, whole-line comments and prose labels."""
    s = _strip_edges(line)
    if not s:
        return True
    if s.startswith(("```", "~~~")):
        tag = s.strip("`~").strip()
        if not tag:
            return True
        found = _verb_of(tag)
        return re.fullmatch(r"[\w+.\-]+", tag) is not None and (found is None or found[0] not in VERBS)
    if not any(c.isalnum() for c in s):
        return True  # "---", "***", "..."
    if re.match(r"#(?:\s|#|$)", s) or s.startswith("//"):
        return True  # a heading or a whole-line comment
    if re.fullmatch(r"</?[\w:\-]+>", s):
        return True  # <commands>
    if s.endswith(":"):
        found = _verb_of(_clean(s))
        if found is not None and found[0] == "do":
            return SKILL_NAME.match(found[3]) is None  # "Do the following:" is prose
        if found is not None and not found[3].rstrip(":").strip():
            return True  # "Click:", "Done:": a label over the lines that follow, never a bare command
        return found is None or found[0] not in VERBS  # "Plan:", "Here is what I will do:"
    return False


def format_command(cmd: Command) -> str:
    """The canonical text of a command; ``parse_line`` reads it back unchanged."""
    v = cmd.verb
    if cmd.n is not None:
        target = f"#{cmd.n}"
    elif cmd.has_point:
        target = f"{cmd.x} {cmd.y}"
    else:
        target = ""
    if v == "click":
        parts = [v, target, cmd.button if cmd.button != "left" else "", f"x{cmd.count}" if cmd.count != 1 else ""]
    elif v in ("double", "move", "focus"):
        parts = [v, target]
    elif v in ("drag", "arrow"):
        parts = [v, target, f"{cmd.x2} {cmd.y2}"]
    elif v == "scroll":
        parts = [v, target, f"{cmd.dx} {cmd.dy}"]
    elif v == "type":
        parts = ["paste" if is_paste(cmd) else v, target, quote(cmd.text)]
    elif v == "press":
        parts = [v, "+".join("plus" if k == "+" else k for k in cmd.keys)]
    elif v in ("hold", "release"):
        if cmd.keys == (MOUSE,):
            parts = [v, MOUSE, cmd.button if cmd.button != "left" else ""]
        else:
            parts = [v, "+".join("plus" if k == "+" else k for k in cmd.keys)]
    elif v == "wait":
        parts = [v, str(cmd.ms)]
    elif v in ("open", "say", "ask", "done"):
        parts = [v, quote(cmd.text)]
    elif v == "point":
        parts = [v, target, quote(cmd.text) if cmd.text else ""]
    elif v == "circle":
        parts = [v, target, str(cmd.r)]
    elif v == "highlight":
        parts = [v, target, f"{cmd.w} {cmd.h}" if cmd.n is None else ""]
    elif v == "clear":
        parts = [v]
    elif v == "do":
        name, args = skill_call(cmd)
        parts = [v, _skill_text(name, args)]
    else:
        raise CommandError(f'unknown command "{v}"')
    return " ".join(p for p in parts if p)


def _clip(text: str, limit: int = 40) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit].rstrip() + "\u2026"


def _where(cmd: Command, element: Element | None) -> str:
    """What a command points at, for step text: '"Send"', 'the button', '#12', '(120, 340)'."""
    if element is not None:
        name = _clip(element.name)
        return f'"{name}"' if name else f"the {element.role or 'element'}"
    if cmd.n is not None:
        return f"#{cmd.n}"
    if cmd.has_point:
        return f"({cmd.x}, {cmd.y})"
    return ""


def _click_word(button: str, count: int) -> tuple[str, str]:
    base = {"left": "Click", "right": "Right-click", "middle": "Middle-click"}.get(button, "Click")
    if button == "left" and count in (2, 3):
        return ("Double-click", "") if count == 2 else ("Triple-click", "")
    return base, (f" {count} times" if count > 1 else "")


def describe(cmd: Command, element: Element | None = None) -> str:
    """Short step text for the UI: ``Click "Send"``, ``Press Ctrl+T``.

    Pass the element a ``#N`` command targets (or the one under a coordinate)
    to name it. Text typed into a ``secure`` element is never shown.
    """
    v = cmd.verb
    where = _where(cmd, element)
    named = element is not None or cmd.n is not None
    at = (where if named else f"at {where}") if where else "at the pointer"
    if v in ("click", "double"):
        word, times = ("Double-click", "") if v == "double" else _click_word(cmd.button, cmd.count)
        return f"{word} {at}{times}"
    if v == "move":
        return f"Move to {where}" if where else "Move the pointer"
    if v == "drag":
        return f"Drag from ({cmd.x}, {cmd.y}) to ({cmd.x2}, {cmd.y2})"
    if v == "scroll":
        ways = [w for w in ("down" if cmd.dy > 0 else "up" if cmd.dy < 0 else "",
                            "right" if cmd.dx > 0 else "left" if cmd.dx < 0 else "") if w]
        return "Scroll " + (" and ".join(ways) or "here") + (f" in {where}" if named else "")
    if v == "type":
        word = "Paste" if is_paste(cmd) else "Type"
        if element is not None and element.secure:
            return f"{word} into the password field"
        return f'{word} "{_clip(cmd.text)}"' + (f" into {where}" if named else "")
    if v == "press":
        return f"Press {display_combo(cmd.keys)}"
    if v in ("hold", "release"):
        word = "Hold" if v == "hold" else "Release"
        if cmd.keys == (MOUSE,):
            return f"{word} the {cmd.button} mouse button"
        return f"{word} {display_combo(cmd.keys)}"
    if v == "focus":
        return f"Focus {where}"
    if v == "wait":
        return f"Wait {cmd.ms / 1000:g} s"
    if v == "open":
        return f'Open "{_clip(cmd.text)}"'
    if v in ("say", "ask"):
        return f'{v.capitalize()} "{_clip(cmd.text)}"'
    if v == "done":
        return f"Done: {_clip(cmd.text, 80)}" if cmd.text else "Done"
    if v == "point":
        return f'Point at "{_clip(cmd.text)}"' if cmd.text else f"Point at {where}"
    if v == "circle":
        return f"Circle ({cmd.x}, {cmd.y})"
    if v == "arrow":
        return f"Draw an arrow to ({cmd.x2}, {cmd.y2})"
    if v == "highlight":
        return f"Highlight {where}" if named else "Highlight an area"
    if v == "clear":
        return "Clear the drawings"
    if v == "do":
        try:
            name, args = skill_call(cmd)
        except CommandError:
            return "Use a skill"
        from ..skills.runner import describe_call  # the skill's own words for the call

        return describe_call(name, args)
    return v.capitalize()


def _grid_point(value: int, size: int) -> int:
    """0..GRID -> 0..size-1 pixels."""
    if not 0 <= value <= GRID:
        raise CommandError(f"coordinates must be 0-{GRID}, got {value}")
    return min(size - 1, value * size // GRID)


def _grid_length(value: int, size: int) -> int:
    """A width, height or radius on the grid -> pixels, at least 1."""
    if not 0 <= value <= GRID:
        raise CommandError(f"sizes must be 0-{GRID}, got {value}")
    return max(1, _round(value * size / GRID))


def to_frame_px(cmd: Command, space: str, frame_w: int, frame_h: int) -> Command:
    """Convert a command's coordinates to frame pixels.

    ``space`` is the provider's ``coordinate_space``. For ``"pixels"`` the
    command is returned unchanged. For ``"norm1000"`` x, y, x2, y2 (and w, h,
    r) are scaled from the 0..1000 grid; a value outside the grid raises
    ``CommandError``. Scroll amounts are notches and never scaled. ``raw``
    keeps the line as the model wrote it.
    """
    if space == "pixels":
        return cmd
    if space != "norm1000":
        raise ValueError(f"unknown coordinate space {space!r}")
    if frame_w <= 0 or frame_h <= 0:
        raise ValueError(f"norm1000 needs the frame size, got {frame_w}x{frame_h}")
    changes: dict[str, int] = {}
    if cmd.x is not None and cmd.y is not None:
        changes["x"], changes["y"] = _grid_point(cmd.x, frame_w), _grid_point(cmd.y, frame_h)
    if cmd.x2 is not None and cmd.y2 is not None:
        changes["x2"], changes["y2"] = _grid_point(cmd.x2, frame_w), _grid_point(cmd.y2, frame_h)
    if cmd.w or cmd.h:
        changes["w"], changes["h"] = _grid_length(cmd.w, frame_w), _grid_length(cmd.h, frame_h)
    if cmd.r:
        changes["r"] = _grid_length(cmd.r, (frame_w + frame_h) // 2)
    return replace(cmd, **changes) if changes else cmd


class LineBuffer:
    """Turns streamed text deltas into complete lines.

    ``feed`` returns the lines a delta completed (without their line ending,
    blank ones included: filter with ``is_noise``); an unfinished line stays
    buffered until its newline arrives or ``flush`` is called at end of stream.
    """

    def __init__(self) -> None:
        self._pending = ""

    @property
    def pending(self) -> str:
        """The unfinished line received so far."""
        return self._pending

    def feed(self, delta: str) -> list[str]:
        if not delta:
            return []
        self._pending += delta
        if "\n" not in self._pending:
            return []
        *lines, self._pending = self._pending.split("\n")
        return [line.rstrip("\r") for line in lines]

    def flush(self) -> list[str]:
        rest, self._pending = self._pending.rstrip("\r"), ""
        return [rest] if rest.strip() else []
