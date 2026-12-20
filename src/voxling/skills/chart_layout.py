"""How the user wants several charts laid out: in a row (side by side) or in a column (one under another).

The user's case (20 Dec): the model kept saying "I'll put the debt and assets charts side by side", called
office.excel_charts_arrange without a layout, and the charts went one under another (the skill's default right of
the data). The words are read here, in one place: by the runner (the user's request), by the arrange skill (a
layout given in words) and by the screen check after a "done" (what done looks like).
"""
from __future__ import annotations

import re

ROW, COLUMN = "row", "column"

_ROW = (r"side[- ]by[- ]side|next to (?:each other|one another)|beside (?:each other|one another)|"
        r"alongside (?:each other|one another)|in (?:a|one|the same) row|horizontal(?:ly)?|from left to right|"
        r"left and right|"
        r"جنب(?:ا)? (?:إلى|الى|ل) ?جنب|جنب بعض|بجانب بعض|بجنب بعض|جنب بعضهم|بجانب بعضهم|في صف|بصف واحد|أفقي|افقي")
_COLUMN = (r"(?:above|below|under|underneath|over|on top of) (?:each other|one another)|"
           r"one (?:above|below|under|underneath|on top of|over) (?:the other|another)|stack(?:ed|ing)?|"
           r"in (?:a|one|the same) column|vertical(?:ly)?|from top to bottom|"
           r"فوق بعض|تحت بعض|واحد (?:فوق|تحت) (?:الثاني|الآخر|التاني|الاخر)|بعمود|في عمود|عمودي")
_PHRASE = re.compile(rf"(?P<row>{_ROW})|(?P<column>{_COLUMN})", re.I)
# "Not side by side" names no layout wanted. "They are on top of each other, fix it" names the problem (the charts
# overlap), not a column: words that say where the charts are now, just before a column's phrase.
_NEGATED = re.compile(r"(?:\bnot|n't|\bno longer|\bnever|ليس|ليست|مش|مو|ما)\s+(?:\w+\s+){0,2}$", re.I)
_DESCRIBES = re.compile(r"(?:\bare|\bis|\bwere|'re|\bit's|\bstill|\boverlap\w*|\bsitting|\bpiled)\s+(?:\w+\s+){0,2}$",
                        re.I)


def layout_in(text: str) -> str:
    """"row", "column" or "" from words such as "side by side", "next to each other", "in a row" (a row) or "above
    each other", "stacked", "one under another" (a column). The last layout named wins; words that are negated
    ("not side by side") or only describe where the charts are now ("they are on top of each other") name none."""
    found = ""
    for m in _PHRASE.finditer(" ".join(str(text or "").split())):
        before = m.string[max(0, m.start() - 40):m.start()]
        if _NEGATED.search(before) or (m.group("column") and _DESCRIBES.search(before)):
            continue
        found = ROW if m.group("row") else COLUMN
    return found


def layout_check(layout: str) -> str:
    """What the screen must show for a layout, for the screen check after a "done" ("" for none)."""
    if layout == ROW:
        return ("The charts must be side by side in one row (their tops level, one to the right of the other), "
                "not one above the other; charts one under another mean no.")
    if layout == COLUMN:
        return ("The charts must be one under another in one column (their left edges lined up), not side by "
                "side; charts next to each other mean no.")
    return ""


def layout_words(layout: str) -> str:
    return {ROW: "side by side", COLUMN: "one under another"}.get(layout, "")
