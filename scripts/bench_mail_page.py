"""The email page of ``scripts/job_brain_bench.py``: the app's real ``web.mail_draft``, ``web.mail_read`` and
``web.mail_attach`` on a compose page in memory that keeps the HTML it is given (``RichMail`` of
``tests/test_mail_layout.py``, which behaves as Chrome, Edge and Brave were measured to). Nothing on this PC is
touched: no browser starts, the page has a clipboard of its own, and the files attached are throwaway copies.

The page fails the ways the real Gmail did on 24 Dec 2026 (``REAL_LIKE``; ``tests/test_mail_real_like.py`` has each of
them by itself): another program is at the clipboard right after every change of it, so a key posted at once is lost;
the first copy of an open email comes to nothing; list points are read back as two lines each; and the attach button
opens the file window for a posted click only, not for the two UI Automation presses before it.

``REPORTS`` are six invented Word documents with an Arabic summary each, for the job of 22 Dec 2026: summaries of six
open documents in the body, all six attached, then "make the body right to left"."""
from __future__ import annotations

import dataclasses
import re
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

SKILLS = ("web.mail_draft", "web.mail_read", "web.mail_attach")
# ``RichMail``'s and ``FakeMail``'s knobs for a page that behaves as the real one did.
REAL_LIKE: dict[str, Any] = {"busy": 3, "copy_fails": 1, "splits": 6, "opens_with": ("post_click", "mouse_click"),
                             "on_screen": True}

# (title, the document's text, the summary's title, its paragraph, its points)
REPORTS = [
    ("Harbor Works", "Harbor works report, 4 March 2026. The new pier opens on 18 May. Dredging moved 42,500 cubic metres "
     "of sand. Maersk will use berth 3 from June. The budget is 7.4 million euros, 3% under plan. Open point: the night "
     "lighting still needs a permit.",
     "أعمال الميناء", "يفتتح الرصيف الجديد يوم 18 مايو 2026 بعد إزالة 42,500 متر مكعب من الرمال، وستستخدم شركة Maersk "
     "المرسى رقم 3 ابتداء من يونيو.", ["الميزانية: 7.4 مليون يورو، أقل من الخطة بنسبة 3%", "إضاءة الليل تنتظر التصريح"]),
    ("School Meals", "School meals survey, 12 February 2026. 1,860 pupils answered. 71% like the new menu; 14% asked for "
     "more fruit. Waste fell from 96 kg to 58 kg a week. The supplier Sodexo keeps the price of 3.20 euros a meal until "
     "September.",
     "وجبات المدارس", "شارك 1,860 تلميذا في الاستطلاع، وأعجبت القائمة الجديدة 71% منهم، وانخفض الهدر من 96 إلى 58 كيلوغراما "
     "في الأسبوع.", ["طلب 14% مزيدا من الفاكهة", "تثبت شركة Sodexo سعر الوجبة عند 3.20 يورو حتى سبتمبر"]),
    ("Bus Line 9", "Bus line 9 trial, 30 January 2026. 26 electric buses ran for 90 days. They were on time 94% of the "
     "time, up from 88%. Charging takes 45 minutes at the Central Station. Volvo delivers 12 more buses in August.",
     "خط الحافلات 9", "سارت 26 حافلة كهربائية مدة 90 يوما، وارتفع الالتزام بالمواعيد من 88% إلى 94%.",
     ["الشحن: 45 دقيقة في المحطة المركزية", "تسلم Volvo اثنتي عشرة حافلة إضافية في أغسطس"]),
    ("Library Hours", "Library opening hours, 9 March 2026. Sunday opening brought 2,300 extra visits in 8 weeks. Two new "
     "members of staff are needed, at 61,000 euros a year. The council votes on 22 April.",
     "ساعات المكتبة", "جلب الفتح يوم الأحد 2,300 زيارة إضافية خلال 8 أسابيع، ويصوت المجلس على استمراره يوم 22 أبريل.",
     ["المطلوب: موظفان جديدان", "التكلفة: 61,000 يورو في السنة"]),
    ("Water Quality", "Water quality, February 2026. 140 samples were tested; 138 were good. Two samples in the North "
     "district had 0.4 mg of chlorine too much and were good again after 6 hours. The next test is on 15 April.",
     "جودة المياه", "كانت 138 عينة من أصل 140 سليمة، وتجاوزت عينتان في الحي الشمالي حد الكلور بمقدار 0.4 ملغ ثم عادتا إلى "
     "الوضع الطبيعي بعد 6 ساعات.", ["الفحص القادم: 15 أبريل"]),
    ("Summer Fair", "Summer fair plan. The fair runs from 3 to 7 July 2026 in Green Park. 85 stalls are booked, 40 of them "
     "by local farms. Spotify sponsors the stage with 15,000 euros. Volunteers sign up before 1 June.",
     "معرض الصيف", "يقام المعرض من 3 إلى 7 يوليو 2026 في الحديقة الخضراء، وحجز فيه 85 كشكا، منها 40 لمزارع محلية.",
     ["ترعى Spotify المسرح بمبلغ 15,000 يورو", "تسجيل المتطوعين قبل 1 يونيو"]),
]
SIGNATURE = ('<br><div class="gmail_signature_prefix">-- </div><div dir="ltr" class="gmail_signature">Sam Lee<div>'
             '<a href="https://example.com">example.com</a></div></div>')
# An email the user wrote themself, open in Gmail: a heading, paragraphs with a link and bold, two lists.
OPEN_EMAIL = ('<div dir="ltr"><h2>Trip plan</h2>Hi Dana,<br><br>Please read <a href="https://example.com/x">the plan</a> and '
              '<b>reply by 5 PM</b>.<ul><li>Flight at 9:40</li><li>Hotel for 3 nights</li></ul><h2>What to bring</h2>'
              '<ol><li>Your passport</li><li>Warm clothes</li></ol>See you on Monday.</div>')


def summaries(language: str) -> str:
    """The body ``web.mail_with_files`` writes with summary true: a heading per document, then its summary."""
    from voxling.skills import chains, summarize

    arabic = language.lower().startswith(("ar", "عر"))
    parts = []
    for title, text, ar_title, ar_text, points in REPORTS:
        made = ([{"text": ar_text}, *({"style": "List Bullet", "text": p} for p in points)] if arabic
                else [{"text": s} for s in re.split(r"(?<=[a-z]\.) ", text)[:3]])
        parts.append(f"## {ar_title if arabic else title}\n\n"
                     + chains._summary_lines(summarize.Summary(ar_title if arabic else title, made)))
    return "\n\n".join(parts)


class Desk:
    """The user's browser with (at most) one compose page."""

    def __init__(self, files: dict[str, str], html: str = "", subject: str = "", real_like: bool = True) -> None:
        from tests.test_browser_tasks import CHROME, window
        from tests.test_mail_layout import RichMail
        from voxling.core.config import config_dir
        from voxling.skills import browsers, office, webmail

        self.folder = Path(tempfile.mkdtemp(prefix="bench-mail-", dir=config_dir()))
        self.files = files  # the world's: a path in small letters -> what the file holds
        self.opened = 0  # new emails opened
        desk = self

        class Page(RichMail):
            def windows(self):
                return RichMail.windows(self) if desk.showing else [window(1, "chrome", "New Tab - Google Chrome")]

        self.page = Page(html=html, page_subject=subject, **(REAL_LIKE if real_like else {}))
        self.showing = bool(html)
        self.kept = html  # the body when the user speaks for the second time
        self.first = html  # the body the page was opened with
        self.turns_back = True  # before the second request the page shows no direction (``second_request``)
        browsers.INSTALLED = lambda: [CHROME]
        browsers.DEFAULT = lambda: "chrome"
        browsers.WINDOWS = lambda: desk.page.windows()
        browsers.LAUNCH = self._launch
        webmail.MAIL_UI = lambda: desk.page
        office.ATTACH_COM = lambda: None  # never look for the files among the documents the user has open in Office

    def _launch(self, _browser: Any, url: str) -> tuple[bool, str]:
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        self.opened += 1
        self.showing = True
        self.page.html = "<br>".join(q.get("body", "").split("\n")) + SIGNATURE
        self.page.page_subject = q.get("su", q.get("subject", ""))
        self.page.attached, self.page.before = [], []
        return True, "Opened"

    def _real(self, path: str) -> str:
        """A real file for one of the world's (the attach step checks that it is there)."""
        name = Path(path.replace("\\", "/")).name
        hit = next((p for p in self.files if p == path or p.rsplit("\\", 1)[-1] in (name, name + ".docx")), "")
        if not hit:
            return path
        title = next((t for t, *_ in REPORTS if t.lower() + ".docx" == hit.rsplit("\\", 1)[-1]), "")
        real = self.folder / (title + ".docx" if title else hit.rsplit("\\", 1)[-1])
        real.write_bytes(b"PK\x03\x04" + b"x" * 200)
        return str(real)

    async def run(self, skill: Any, name: str, args: dict[str, Any], ctx: Any, canon: Any) -> Any:
        """The real skill, as the runner calls it."""
        tidy = getattr(skill, "normalize", None)
        args = tidy(dict(args)) if tidy else dict(args)
        if args.get("attachments"):
            args["attachments"] = [self._real(canon(x)) for x in args["attachments"] if isinstance(x, str)]
        out = await skill.run(args, dataclasses.replace(ctx, home=self.folder))
        shown = "C:\\Users\\Test\\desktop"
        return dataclasses.replace(out, summary=str(out.summary).replace(str(self.folder), shown),
                                   data=_swap(out.data, str(self.folder), shown))

    def second_request(self) -> None:
        """The user asks for right to left because the page does not show it: so it is, here."""
        from voxling.core import mail_html

        if not self.turns_back:
            self.kept = self.page.html
            return
        root = mail_html.read(self.page.html)
        for node in root.walk():
            if "gmail_signature" not in str(node.attrs.get("class") or ""):
                node.attrs.pop("dir", None)
        self.page.html = self.kept = mail_html.write(root)

    # ----------------------------------------------------------------- what the page shows at the end

    def lines(self, html: str | None = None) -> list[Any]:
        from voxling.core import mail_html

        head, _tail = mail_html.split_tail(mail_html.read(self.page.html if html is None else html))
        return [b for b in mail_html.blocks(head) if b.text.strip()]

    def shape(self, html: str | None = None) -> dict[str, int]:
        from collections import Counter

        return dict(Counter(b.kind for b in self.lines(html)))

    def right_to_left(self) -> bool:
        from tests.test_mail_layout import _sided
        from voxling.core import mail_html

        head, _tail = mail_html.split_tail(mail_html.read(self.page.html))
        sides = [way for words, way in _sided(head) if words.strip()]
        return bool(sides) and set(sides) == {"rtl"}

    def six_parts(self) -> bool:
        """One email with the six files, a heading per document in Arabic, and text under each."""
        kinds = "".join("h" if b.kind == "h" else "t" for b in self.lines())
        words = "".join(b.text for b in self.lines())
        arabic = sum("\u0600" <= c <= "\u06ff" for c in words)
        return (self.opened == 1 and len(set(self.page.attached)) == 6 and len(self.page.attached) == 6
                and len(re.findall(r"h(?=t)", kinds)) >= 6 and arabic > 600 and self.page.html.count("Sam Lee") == 1)

    def turned(self) -> bool:
        """Right to left, with every line as it was."""
        return self.right_to_left() and self.lines() == self.lines(self.kept)

    def translated(self) -> bool:
        """The email that was open, in Arabic: the same headings, paragraphs and lists, its links and signature."""
        words = [b.text for b in self.lines()]
        return (self.opened == 0 and self.shape() == self.shape(self.kept) and self.right_to_left()
                and all(re.search("[\u0600-\u06ff]", w) for w in words) and self.page.html.count("<a ") == 2
                and self.page.html.count("<b>") == 1 and self.page.html.count("Sam Lee") == 1)

    def back(self) -> bool:
        """The email as it was opened, after a translation of it was taken back: every line, link and bold word, left
        to right, and the signature once."""
        said = [(b.kind, b.text) for b in self.lines()]
        return (self.opened == 0 and bool(self.first) and said == [(b.kind, b.text) for b in self.lines(self.first)]
                and not self.right_to_left() and self.page.html.count("<a ") == 2 and self.page.html.count("<b>") == 1
                and self.page.html.count("Sam Lee") == 1)

    def report(self) -> dict[str, Any]:
        return {"opened": self.opened, "attached": len(self.page.attached), "shape": self.shape(),
                "right_to_left": self.right_to_left(), "pastes": len(self.page.pastes),
                "letters": sum(len(b.text) for b in self.lines())}


def _swap(value: Any, old: str, new: str) -> Any:
    if isinstance(value, str):
        return value.replace(old, new)
    if isinstance(value, dict):
        return {k: _swap(v, old, new) for k, v in value.items()}
    return [_swap(v, old, new) for v in value] if isinstance(value, (list, tuple)) else value


# --------------------------------------------------------------------------- how long a translation takes

# An email of the size of 24 Dec 2026: six headings with five points each, written by nobody.
SIX_REPORTS = "\n\n".join(
    f"## {title}\n\n" + "\n".join(f"- {s.strip()}" for s in (text.split(". ") + [
        "The next report follows in a month", "Questions go to the project office"])[:5])
    for title, text, *_ in REPORTS)


def measure_translation(reps: int = 1, language: str = "Arabic") -> list[dict[str, Any]]:
    """The app's own translation of an open email of that size, with the real text model: how long it takes and how much
    of that is the model (the page is the one in memory, so reading it and writing it back cost next to nothing here:
    ``tests/test_webmail_layout_real.py`` has those in a real browser). The key is read as the app reads it and never
    shown; what is spent goes to a throwaway ledger and is reported."""
    import asyncio
    import logging
    import time

    from voxling.core import mail_markup, spending
    from voxling.core.config import Settings, config_dir
    from voxling.skills import load_all, webmail
    from voxling.skills.base import SkillContext
    from voxling.win.credentials import CredentialStore

    book = spending.Ledger(folder=Path(tempfile.mkdtemp(prefix="bench-mail-ledger-", dir=config_dir())))
    old = spending.use_ledger(book)
    said: list[str] = []

    class Tap(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if record.getMessage().startswith(("translate:", "translated ")):
                said.append(record.getMessage())

    tap = Tap()
    logging.getLogger("voxling").addHandler(tap)
    logging.getLogger("voxling").setLevel(logging.INFO)
    out = []
    try:
        ctx = SkillContext(settings=Settings(), secrets=CredentialStore())
        skill = load_all()["web.mail_draft"]
        for _ in range(reps):
            html = mail_markup.to_html(mail_markup.parse(SIX_REPORTS), False) + SIGNATURE
            desk = Desk({}, html, "Six reports")
            webmail.forget_drafts()  # a text translated before in this run would come back as it was kept, with no model
            before, spent, began = desk.shape(), book.spent("day"), time.perf_counter()
            result = asyncio.run(desk.run(skill, "web.mail_draft", {"edit": True, "translate_to": language}, ctx, str))
            took = time.perf_counter() - began
            line = next((x for x in said if x.startswith("translate:")), "")
            model = re.search(r"the model ([\d.]+) s", line)
            arabic = sum(bool(re.search("[\u0600-\u06ff]", b.text)) for b in desk.lines())
            out.append({"ok": bool(result.ok), "verified": result.verified, "seconds": round(took, 1),
                        "model_s": float(model[1]) if model else None, "lines": len(desk.lines()),
                        "lines_in_the_language": arabic, "shape_kept": desk.shape() == before,
                        "right_to_left": desk.right_to_left(), "usd": round(book.spent("day") - spent, 4),
                        "log": list(said)})
            said.clear()
    finally:
        logging.getLogger("voxling").removeHandler(tap)
        spending.use_ledger(old)
    return out


if __name__ == "__main__":
    import argparse
    import json
    import os
    import sys

    os.environ["VOXLING_HOME"] = tempfile.mkdtemp(prefix="voxling-bench-mail-")  # never the user's own data
    here = Path(__file__).resolve().parent
    sys.path[:0] = [str(here.parent / "src"), str(here.parent)]
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--translate", action="store_true", help="time the translation of an email with the real text model")
    parser.add_argument("--reps", type=int, default=1)
    parser.add_argument("--language", default="Arabic")
    given = parser.parse_args()
    if given.translate:
        print(json.dumps(measure_translation(given.reps, given.language), indent=1))
