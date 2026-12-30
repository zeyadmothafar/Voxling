"""Rules the live model reads when it needs them, instead of on every turn.

Gemini Live re-reads (and bills) the whole system instruction on every model reply. Most of the
instruction was the rules for one kind of work: decks, drawing, email, calendar, YouTube, installs... A request uses one or two of them.

So the live instruction keeps the rules every request needs, plus a list of these topics. The model
calls ``rules`` with a topic before its first skill call of that kind, and gets them once per
conversation. As a safety net, the first result of a skill whose topic the model has not read yet
carries that topic's rules (``with_rules``), and a screen note for an app (PowerPoint, Excel...) can
carry them too.

The bullets come from ``brain.prompt.DOCUMENT_WORKFLOW`` and ``INSTALLS_RULE`` (shared with the typed
chat prompt, which still sends them whole), plus a few live-only ones that used to sit in the live
instruction. ``tests/test_live_topics.py`` checks that every one of them lands in a topic.
"""
from __future__ import annotations

from typing import Any, Iterable

from voxling.core import features

from .base import ToolSpec
from ..prompt import DOCUMENT_WORKFLOW, INSTALLS_RULE

RULES_TOOL = "rules"

# topic -> what it covers, as the instruction lists it (also the order of the list)
TOPICS: dict[str, str] = {
    "decks": "PowerPoint decks: making, changing, translating, themes, pictures on slides",
    "word": "a new Word document with text you wrote, opening and reading documents",
    "office": "any other change to an open Excel, Word or PowerPoint file: charts, sorting, totals, formatting",
    "email": "Gmail and Outlook drafts, changing them, attachments",
    "calendar": "calendar events and meetings: Teams, Outlook, Google Calendar",
    "draw": "drawing a picture in Paint",
    "pictures": "generated pictures",
    "youtube": "going to a time in a YouTube video, video summaries",
    "web": "opening web pages and tabs, browsers, reading articles",
    "files": "finding, counting, opening and reading files and folders",
    "installs": "installing programs, commands, terminals, copying text",
    "apps": "asking ChatGPT, Claude, Grok Build or Antigravity on this PC",
    "code": "code for an editor (VS Code, Notepad++)",
}

# Live-only rules that used to be in the live instruction itself. WEB_OPEN and HOW_MANY stay there too (see
# CORE): short and needed often. Without the web.open rule in the instruction the model opened two sites by
# typing addresses with act (bench, 21 Dec 2026).
OFFICE_OBJECTS = (
    "- Office objects that already exist change through a skill, never by dragging them or clicking through the "
    "ribbon. Pick the skill by what changes, again on every request: a chart's place, size, colors, type, title (its "
    "text, where it sits, its size), axis titles, legend or data labels: office.excel_chart_update; several charts "
    "separated, side by side or below the data (\"move them right and separate them\"): office.excel_charts_arrange, "
    "never office.excel_chart again, always with layout: row for \"side by side\", \"next to each other\" or \"in a "
    "row\", column for \"above each other\", \"stacked\" or \"one under another\" (unsure: the user's own words as "
    "layout); make only as many charts as the user asked for, and never say they are side by side before the result "
    "does; a new chart of some columns: office.excel_chart with series (their headers, no cells); \"a chart for X and "
    "one for Y\", \"separately\" or \"each its own chart\": one call, series [X, Y] and separate true, then check the "
    "result's series against the request; a deck's text, pictures or theme: office.ppt_update; new text you wrote (a summary, notes, a letter) in a "
    "new Word document: office.word_new with title and paragraphs, never office.word_replace or office.do; a total row "
    "under the data: office.excel_total_row (never office.excel_fill; a new chart leaves the total out); sorting rows: "
    "office.excel_sort (column: the header, the letter, or the place, 2 for \"the second column\"; then_by for ties), "
    "never by dragging, the ribbon or office.do; anything else (an axis title's font, a heading's color, a header "
    "row's fill, a shape's fill, column widths, number formats): office.do, in one call. A request with several parts "
    "(\"make the header bold and orange and sort by the second column\") is one job: call the skill for each part "
    "straight after the last, then say it is done once. Tell the user what changed, not how.")
ASK_APPS = (
    "- \"Ask ChatGPT …\", \"ask Claude …\", \"ask Grok Build …\" (also \"ask Grok …\" or \"ask Cursor …\", its old "
    "name), \"have Antigravity …\": apps on this PC the user connected, asked with their mcp.<app>.ask skill (in the "
    "list under [apps on this PC]) with the user's words as the question; say the answer as that app's answer, "
    "briefly. When the app is not in that list, tell the user it is not set up yet and they can add it in Settings > "
    "Connections; never open it on the screen instead.")
CODE_EDITOR = (
    "- Code for an editor (\"write a landing page in VS Code\", a script in Notepad++) is one skill call: "
    "files.write_code with the whole file as text, a file name with its extension, and editor as the user named it. "
    "It saves the file and opens it in that editor. Never open the editor first, and never type code into an editor: "
    "auto-indent and closing brackets mangle it. Only when the user insists on typing it there: type it, press ctrl+s, "
    "type the full path (folder and file name) into the Save As dialog's File name box, press enter, and if it asks to "
    "replace a file, ask the user.")
WEB_READ = (
    "- Web pages and articles are read with web.read, several in one call: urls (their addresses) or tabs true (the "
    "tabs this job opened, or the user's own when they ask about their open tabs). Never select all and copy a page, and never read the clipboard for it. \"Summarise "
    "each article and put each in its own document\" is two calls: web.read for all of them, then office.word_many "
    "once, with one {title, paragraphs} per article in the user's language (never office.word_new one by one). When "
    "fewer articles are open than the user asked for, open them first with web.open, then web.read their addresses. A "
    "result with made_before already has those documents: say so, never make them again. One part of a page (\"the "
    "section about its fall\"): web.read with section (its heading's words), and scroll true when the user asked to "
    "scroll there or see it; never scroll and look for it.")
WEB_OPEN = (
    "- Web pages and tabs: one web.open call: url for one page, urls for several (\"open these 5 websites\"), count "
    "for new empty tabs (\"open 5 tabs\"). It opens them all as new tabs and checks the tab strip: say they are open "
    "only when it returns verified. To continue after a stop, call it again with the same arguments: it opens only "
    "what is missing. Never type addresses into the address bar and never press ctrl+t for this (if you ever must "
    "type into an address bar, Voxling replaces its text).")
ARTICLES = (
    "- Articles on a page (\"open the six news at the top of this page, each in its own tab, summarise each in its own "
    "Word document\"): web.articles_to_docs with count and language (the user's). In one call it finds them with "
    "web.links, opens them as tabs, reads them, summarises each and makes the documents: never write the summaries "
    "yourself. only_read true when the user asked only to open or read them. Only when its result asks for it, write "
    "one summary per page it lists and call it again with documents (one {title, paragraphs} per page, in order) and "
    "the same count. To open or read the articles on a page any other way, get their addresses with "
    "web.links first (kind articles, count). If web.read cannot read a page, open it with web.open and call web.read "
    "again with the same urls, then tell the user which ones failed, by headline. A result with count_check says how many were asked and "
    "how many made: when fewer were made, make the missing ones or tell the user, and never say all of them are done.")
# Short and needed before the first web call (the full rule above comes with the web topic).
NO_GUESSED_ADDRESSES = (
    "- Articles or links on a page: web.articles_to_docs (stories into Word documents: all of it in one call, no "
    "web.links first) or web.links give their real addresses. A page whose address you lack (\"open the Wikipedia "
    "page for X\", \"the official site of Y\"): one web.search with open \"first\", plus section (its heading's "
    "words) and scroll true when the user also asked about one part of it; a plain web.search lists its results' "
    "addresses. Never make up or guess a page's or an article's address.")
# 30 Dec 2026: "open the first video" was clicked by picture and hit the browser's own tab; before that a search
# opened the advert above the results.
# Two wordings: pressing and typing by the page's structure (web.press, web.type) are named only while they are
# switched on (``core.features.WEB_PRESS_AND_TYPE``); off, a button or a field on a page is the on-screen worker's.
ON_A_PAGE_ALL = (
    "- Something ON a web page is never clicked, typed or scrolled with act or a screen job: a frame cannot tell it "
    "from an advert or a browser tab. A result, video, story, link or the next page: web.pick (which: the user's "
    "words); to find and open it, one web.search with open \"first\" or \"latest\"; then web.video_summary with "
    "no url. To scroll: web.scroll. A button, tab or checkbox: web.press. A field: web.type.")
ON_A_PAGE_OPEN_AND_SCROLL = (
    "- A result, video, story, link or the next page ON a web page is never clicked, and a page never scrolled, "
    "with act or a screen job: a frame cannot tell a result from an advert or a browser tab. Call web.pick (which: "
    "the user's words); to find and open it, one web.search with open \"first\" or \"latest\"; then "
    "web.video_summary with no url. To scroll: web.scroll. A button or a field on a page: a screen job.")
ON_A_PAGE = ON_A_PAGE_ALL if features.WEB_PRESS_AND_TYPE else ON_A_PAGE_OPEN_AND_SCROLL
HOW_MANY = (
    "- \"How many\" files (\"how many PDFs in Downloads\"): one files.find with count true, folder and extensions or "
    "name; it counts subfolders too (scope current_folder: that folder only). Answer with data.total, never the number "
    "listed, and say \"at least\" when the result does.")

# Each DOCUMENT_WORKFLOW bullet by how it starts -> its topics.
_WORKFLOW_TOPICS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Create a PowerPoint once", ("decks",)),
    ("For translation, read missing content", ("decks",)),
    ("Style the entire deck", ("decks",)),
    ("To draw something", ("draw",)),
    ("YouTube:", ("youtube",)),
    ("Browsers:", ("web",)),
    ("Email with a file attached", ("email",)),
    ("Changing an email Voxling already opened", ("email",)),
    ("Any other change to an open Excel workbook", ("office",)),
    ("Picture layout in decks", ("decks",)),
    ("When the user wants generated pictures", ("pictures", "decks")),
    ("New calendar events and meetings", ("calendar",)),
    ("Is an event on the calendar", ("calendar",)),
    ("Corrections to an event", ("calendar",)),
    ("For \"the presentation in this folder\"", ("files", "decks")),
    ("Opening and reading are separate goals", ("files", "decks", "word")),
    ("To put text you write", ("word",)),
    ("Who an email is for", ("email",)),
    ("For an Outlook summary draft", ("email",)),
)

_EXTRA: tuple[tuple[str, tuple[str, ...]], ...] = (
    (OFFICE_OBJECTS, ("office",)),
    (ASK_APPS, ("apps",)),
    (CODE_EDITOR, ("code",)),
    (WEB_READ, ("web", "word")),
    (ARTICLES, ("web", "word")),
    (INSTALLS_RULE, ("installs", "apps")),
)


# Rules that stay in the live instruction itself (brain.live.prompt puts them there).
CORE = (WEB_OPEN, HOW_MANY, NO_GUESSED_ADDRESSES, ON_A_PAGE)


def say_press(on: bool) -> None:
    """Which of the two wordings is in the instruction (``skills.web_act.switch`` calls this): what this module
    said when it was first loaded is not what holds once the switch is moved (a test, the real check)."""
    global ON_A_PAGE, CORE
    ON_A_PAGE = ON_A_PAGE_ALL if on else ON_A_PAGE_OPEN_AND_SCROLL
    CORE = (WEB_OPEN, HOW_MANY, NO_GUESSED_ADDRESSES, ON_A_PAGE)


def workflow_bullets() -> list[str]:
    """``DOCUMENT_WORKFLOW`` as its bullets, each starting with "- "."""
    text = DOCUMENT_WORKFLOW.strip()
    parts = text.split("\n- ")
    return [p if p.startswith("- ") else "- " + p for p in parts]


def _build() -> dict[str, str]:
    found: dict[str, list[str]] = {t: [] for t in TOPICS}
    for bullet in workflow_bullets():
        body = bullet[2:]
        topics = next((t for start, t in _WORKFLOW_TOPICS if body.startswith(start)), None)
        if topics is None:
            raise RuntimeError(f"a DOCUMENT_WORKFLOW bullet has no topic: {body[:60]!r}")
        for t in topics:
            found[t].append(bullet)
    for text, topics in _EXTRA:
        for t in topics:
            found[t].append(text)
    return {t: "\n".join(lines) for t, lines in found.items()}


RULES: dict[str, str] = _build()


def topic_of(skill: str) -> str:
    """The topic whose rules a skill needs ("" for none)."""
    s = (skill or "").strip().lower()
    if s.startswith("office.ppt_"):
        return "decks"
    if s.startswith("office.word_"):
        return "word"
    if s in ("web.calendar", "office.calendar_event", "office.calendar_check"):
        return "calendar"
    if s.startswith("office.outlook_") or s.startswith("web.mail") or s == "web.email":
        return "email"
    if s == "office.add_image" or s.startswith("images."):
        return "pictures"
    if s.startswith("office."):
        return "office"
    if s.startswith("web.video_"):
        return "youtube"
    if s.startswith("web."):
        return "web"
    if s.startswith("draw."):
        return "draw"
    if s == "files.write_code":
        return "code"
    if s.startswith("files."):
        return "files"
    if s.startswith(("apps.", "command.", "clipboard.")) or s in ("connections.setup", "voxling.settings"):
        return "installs"
    if s.startswith("mcp."):
        return "apps"
    return ""


def topic_list() -> str:
    return "; ".join(f"{name} ({about})" for name, about in TOPICS.items())


# Asking for rules first costs a reply of its own (in the bench, every request of a new kind paid one, and the
# model sometimes asked several times), so it is required only where the first call itself needs them: a drawing's
# objects and a deck's slides and theme. Other rules come with the first result of their kind, or with the screen
# note of their app, at no extra reply.
POINTER = (
    "- Rules for some kinds of work are not in this instruction. They come with the first result of a skill of that "
    "kind (under rules), or with the screen note of its app: follow them from then on. Before your first "
    "draw.picture, and before your first new or changed deck, in this conversation, call rules with draw or decks "
    "in the same reply as your first words, since that call needs them. Call rules for another kind only when you "
    "are unsure how to do it. A topic you have read needs no second call. The kinds: {topics}.")


def pointer() -> str:
    """The line of the live instruction that lists the topics."""
    return POINTER.format(topics=topic_list())


RULES_SPEC = ToolSpec(
    RULES_TOOL,
    "The rules for one or more kinds of work (the topics listed in the instructions). Call it before your first "
    "skill call of a kind in this conversation; it changes nothing.",
    {"type": "object", "properties": {"topics": {"type": "string", "description": "topic names, e.g. decks, email"}},
     "required": ["topics"]},
)


def _names(raw: Any) -> list[str]:
    if isinstance(raw, (list, tuple)):
        words: Iterable[Any] = raw
    else:
        words = str(raw or "").replace(",", " ").replace(";", " ").split()
    out: list[str] = []
    for word in words:
        w = str(word).strip().strip("\"'").lower()
        if w and w not in out:
            out.append(w)
    return out


def rules_result(args: Any, sent: set[str] | None = None) -> dict[str, Any]:
    """The ``rules`` tool's answer. ``sent``: topics this conversation already has (updated here)."""
    raw = args.get("topics", args.get("topic")) if isinstance(args, dict) else args
    asked = _names(raw)
    known = [t for t in asked if t in RULES]
    unknown = [t for t in asked if t not in RULES]
    if not known:
        return {"ok": False, "error": "Name one or more topics: " + ", ".join(TOPICS) + "."}
    out: dict[str, Any] = {"ok": True}
    fresh = [t for t in known if sent is None or t not in sent]
    if fresh:
        out["rules"] = "\n".join(RULES[t] for t in fresh)
    if len(fresh) < len(known):
        out["already_read"] = [t for t in known if t not in fresh]
    if unknown:
        out["unknown"] = unknown
    # Said plainly: without it the model sometimes asked for the same topic again before acting.
    out["next"] = ("You have these rules now; never call rules again for " + ", ".join(known) +
                   ". Go on with the request at once.")
    if sent is not None:
        sent.update(known)
    return out


# The app in front -> the topic its rules belong to: a screen note about that app carries them once.
APP_TOPICS = {"powerpnt": "decks", "excel": "office", "winword": "word", "outlook": "email", "olk": "email",
              "mspaint": "draw", "ms-teams": "calendar"}


def app_rules(app: str, sent: set[str]) -> tuple[str, str]:
    """(topic, text to add to a screen note) for the app in front, when its rules are not read yet; else ("", "")."""
    topic = APP_TOPICS.get((app or "").strip().lower(), "")
    if not topic or topic in sent:
        return "", ""
    return topic, f"\nRules for {topic}, since this app is in front (no need to call rules for it):\n{RULES[topic]}"


def with_rules(out: Any, sent: set[str]) -> Any:
    """A skill result, with the rules of its topic when the model has not read them yet in this conversation."""
    if not isinstance(out, dict) or "rules" in out:
        return out
    topic = topic_of(str(out.get("skill") or ""))
    if not topic or topic in sent:
        return out
    sent.add(topic)
    return {**out, "rules": f"Rules for {topic} (you had not read them; follow them from now on):\n{RULES[topic]}"}
