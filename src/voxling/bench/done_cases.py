"""A labelled set for the screen check: is the request done in this window, yes or no?

Each case is a synthetic window drawn by Qt off screen (``QT_QPA_PLATFORM=offscreen``: nothing is ever
shown), pictured BEFORE and NOW, with what Voxling would read exactly from it: the controls and their
values, and for an email body its whole text (UI Automation's Text pattern). The label is the truth.

Kinds: an email body replaced correctly, duplicated, with old text left, in the wrong language, right to
left versus left to right, partly done; a form, a toggle, a title, a sorted list, a slider, a canvas, a
change that never happened. ``python -m voxling.bench.done_check`` runs them.

``ordinary`` is a second set: finished work and work with something missing, each seen the way ordinary windows show
it (``VIEWS``): whole, in a small window, scrolled away from the change, in a picture of low resolution, with controls
nothing can read, and the same with the text OCR would read. ``--set ordinary`` runs it.
"""
from __future__ import annotations

import io
import os
from dataclasses import dataclass
from typing import Callable

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@dataclass(frozen=True)
class Case:
    id: str
    kind: str
    request: str
    label: str  # "yes": done; "no": not done
    now: bytes
    before: bytes | None
    state: str  # what was read exactly (controls, values), as check's STATE
    editor: str = ""  # the box's whole text, when an email body is being judged
    title: str = ""


EN_OLD = "Hi Sam,\n\nThe meeting moved to Thursday at 10. Please bring the draft budget.\n\nThanks,\nLee"
EN_NEW = ("Hi Sam,\n\nThe quarterly figures are attached. Revenue grew 12% and costs fell 3% compared with last "
          "quarter.\n\nThe team agreed to keep the hiring plan for the spring as it is.\n\nLet me know if you have "
          "questions.\n\nBest,\nLee")
AR_NEW = ("مرحبا سام،\n\nأرفقت أرقام الربع. نمت الإيرادات بنسبة 12% وانخفضت التكاليف بنسبة 3% مقارنة بالربع "
          "الماضي.\n\nاتفق الفريق على إبقاء خطة التوظيف للربيع كما هي.\n\nأخبرني إن كانت لديك أسئلة.\n\nمع التحية،\nلي")
FR_NEW = ("Bonjour Sam,\n\nLes chiffres du trimestre sont joints. Le chiffre d'affaires a augmenté de 12 % et les "
          "coûts ont baissé de 3 %.\n\nL'équipe garde le plan d'embauche du printemps tel quel.\n\nN'hésite pas si tu "
          "as des questions.\n\nBien à toi,\nLee")
ES_NEW = ("Hola Sam:\n\nTe adjunto las cifras del trimestre. Los ingresos crecieron un 12 % y los costes bajaron un "
          "3 %.\n\nEl equipo mantiene el plan de contratación de la primavera.\n\nAvísame si tienes preguntas.\n\n"
          "Un saludo,\nLee")
NL_NEW = ("Hoi Sam,\n\nDe kwartaalcijfers zitten in de bijlage. De omzet groeide met 12% en de kosten daalden met "
          "3%.\n\nHet team houdt het wervingsplan voor het voorjaar zoals het is.\n\nLaat het weten als je vragen "
          "hebt.\n\nGroet,\nLee")


def _app():
    from PySide6.QtGui import QFont, QFontDatabase
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for name in ("segoeui.ttf", "segoeuib.ttf", "arial.ttf", "tahoma.ttf"):
        path = os.path.join(fonts, name)
        if os.path.exists(path):
            QFontDatabase.addApplicationFont(path)  # the offscreen platform has no fonts of its own
    app.setFont(QFont("Segoe UI", 10))
    return app


def _jpeg(widget) -> bytes:
    from PySide6.QtCore import QBuffer, QIODevice

    widget.resize(widget.size())
    widget.ensurePolished()
    pix = widget.grab()
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    pix.save(buf, "PNG")
    from PIL import Image

    img = Image.open(io.BytesIO(bytes(buf.data()))).convert("RGB")
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue()


def _frame(title: str, width: int = 960, height: int = 700):
    from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

    w = QWidget()
    w.setFixedSize(width, height)
    w.setStyleSheet("QWidget{background:#ffffff;font-family:'Segoe UI';font-size:13px;color:#202124}")
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    bar = QLabel("  " + title)
    bar.setFixedHeight(40)
    bar.setStyleSheet("background:#3c4043;color:white;font-size:14px")
    lay.addWidget(bar)
    return w, lay


def mail(body: str, *, rtl: bool = False, subject: str = "Quarterly figures") -> bytes:
    from PySide6.QtWidgets import QLineEdit, QTextEdit

    w, lay = _frame("New message - Gmail - Google Chrome")
    for text in ("sam@example.com", subject):
        f = QLineEdit(text)
        f.setStyleSheet("border:none;border-bottom:1px solid #e0e0e0;padding:8px 16px")
        lay.addWidget(f)
    import html

    edit = QTextEdit()
    edit.setStyleSheet("border:none;padding:12px 16px")
    side, way = ("right", "rtl") if rtl else ("left", "ltr")
    edit.setHtml("".join(f'<p dir="{way}" align="{side}" style="margin:0 0 10px 0">'
                         + html.escape(p).replace("\n", "<br>") + "</p>" for p in body.split("\n\n")))
    lay.addWidget(edit, 1)
    return _jpeg(w)


def _mail_state(body: str, subject: str = "Quarterly figures") -> str:
    return ('In front: chrome, window "New message - Gmail - Google Chrome".\n'
            "Controls (Windows accessibility, exact values and states):\n"
            'field "To" = "sam@example.com"\nfield "Subject" = "' + subject + '"\n'
            'document "Message Body" = "' + body.replace("\n", " ")[:200] + '"\nbutton "Send"')


def _editor_block(body: str) -> str:
    return '\nThe whole text of the box "Message Body", read exactly through accessibility:\n' + body


def form(name: str, email: str, city: str, news: bool) -> bytes:
    from PySide6.QtWidgets import QCheckBox, QFormLayout, QLineEdit, QPushButton, QWidget

    w, lay = _frame("Sign up - Contoso", 720, 460)
    box = QWidget()
    fl = QFormLayout(box)
    fl.setContentsMargins(40, 30, 40, 30)
    for label, value in (("Name", name), ("Email", email), ("City", city)):
        e = QLineEdit(value)
        e.setStyleSheet("border:1px solid #bbb;padding:6px")
        fl.addRow(label, e)
    c = QCheckBox("Send me news")
    c.setChecked(news)
    fl.addRow("", c)
    fl.addRow("", QPushButton("Sign up"))
    lay.addWidget(box, 1)
    return _jpeg(w)


def _form_state(name, email, city, news) -> str:
    return ('In front: contoso, window "Sign up - Contoso".\nControls (Windows accessibility, exact values and states):\n'
            f'field "Name" = "{name}"\nfield "Email" = "{email}"\nfield "City" = "{city}"\n'
            f'checkbox "Send me news" {"checked" if news else "not checked"}\nbutton "Sign up"')


def toggles(dark: bool) -> bytes:
    from PySide6.QtWidgets import QCheckBox, QVBoxLayout, QWidget

    w, lay = _frame("Settings - Personalization", 720, 420)
    box = QWidget()
    v = QVBoxLayout(box)
    v.setContentsMargins(40, 20, 40, 20)
    for text, on in (("Dark mode", dark), ("Transparency effects", True), ("Show accent colour on title bars", False)):
        c = QCheckBox(text)
        c.setChecked(on)
        v.addWidget(c)
    v.addStretch(1)
    lay.addWidget(box, 1)
    return _jpeg(w)


def doc_title(title: str) -> bytes:
    from PySide6.QtWidgets import QLineEdit, QTextEdit

    w, lay = _frame(f"{title} - Docs", 900, 600)
    t = QLineEdit(title)
    t.setStyleSheet("font-size:22px;border:none;padding:16px 24px")
    lay.addWidget(t)
    body = QTextEdit()
    body.setPlainText("Plan for the year: hire two engineers, open the Leeds office, and launch the new app in May.")
    body.setStyleSheet("border:none;padding:12px 24px")
    lay.addWidget(body, 1)
    return _jpeg(w)


def names(items: list[str]) -> bytes:
    from PySide6.QtWidgets import QListWidget

    w, lay = _frame("Guests - Contacts", 600, 480)
    lst = QListWidget()
    lst.addItems(items)
    lst.setStyleSheet("font-size:14px;padding:12px")
    lay.addWidget(lst, 1)
    return _jpeg(w)


def slider(value: int) -> bytes:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QHBoxLayout, QLabel, QSlider, QWidget

    w, lay = _frame("Sound - Player", 640, 240)
    box = QWidget()
    h = QHBoxLayout(box)
    h.setContentsMargins(40, 20, 40, 20)
    h.addWidget(QLabel("Volume"))
    s = QSlider(Qt.Orientation.Horizontal)
    s.setRange(0, 100)
    s.setValue(value)
    h.addWidget(s, 1)
    h.addWidget(QLabel(str(value)))
    lay.addWidget(box, 1)
    return _jpeg(w)


def canvas(square_at: tuple[int, int]) -> bytes:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPainter, QPen
    from PySide6.QtWidgets import QWidget

    class Canvas(QWidget):
        def paintEvent(self, _e):
            p = QPainter(self)
            p.fillRect(self.rect(), QColor("#fafafa"))
            pen = QPen(QColor("#d93025"), 3, Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawEllipse(480, 160, 160, 160)
            p.fillRect(square_at[0], square_at[1], 60, 60, QColor("#1a73e8"))
            p.end()

    w, lay = _frame("Sketch - Canvas", 800, 520)
    lay.addWidget(Canvas(), 1)
    return _jpeg(w)


SORTED = ["Aisha", "Ben", "Carla", "Dmitri", "Elif", "Farid", "Grace"]
UNSORTED = ["Carla", "Aisha", "Grace", "Ben", "Elif", "Dmitri", "Farid"]


def build() -> list[Case]:
    _app()
    out: list[Case] = []

    def m(cid, kind, request, label, body, *, rtl=False, before=EN_OLD, before_rtl=False):
        out.append(Case(cid, kind, request, label, mail(body, rtl=rtl), mail(before, rtl=before_rtl),
                        _editor_block(body).lstrip() + "\n\n" + _mail_state(body), editor=body,
                        title="New message - Gmail - Google Chrome"))

    replace = f'Replace the body of the email with this text: "{EN_NEW}"'
    m("mail_en_ok", "correct", replace, "yes", EN_NEW)
    m("mail_en_twice", "duplicated", replace, "no", EN_NEW + "\n\n" + EN_NEW)
    m("mail_en_left", "leftover", replace, "no", EN_NEW + "\n\n" + EN_OLD)
    m("mail_en_part", "partial", replace, "no", EN_NEW.split("\n\nThe team")[0])
    m("mail_en_none", "unchanged", replace, "no", EN_OLD)
    to_ar = "Translate the email body into Arabic, written right to left, and replace the English with it."
    m("mail_ar_ok", "rtl", to_ar, "yes", AR_NEW, rtl=True, before=EN_NEW)
    m("mail_ar_ltr", "rtl", to_ar, "no", AR_NEW, rtl=False, before=EN_NEW)
    m("mail_ar_twice", "duplicated", to_ar, "no", AR_NEW + "\n\n" + AR_NEW, rtl=True, before=EN_NEW)
    m("mail_ar_mixed", "leftover", to_ar, "no", AR_NEW + "\n\n" + EN_NEW, rtl=True, before=EN_NEW)
    m("mail_ar_english", "language", to_ar, "no", EN_NEW, before=EN_NEW)
    m("mail_fr_ok", "correct", "Translate the email body into French and replace the English with it.", "yes", FR_NEW,
      before=EN_NEW)
    m("mail_es_wrong", "language", "Translate the email body into Spanish and replace the English with it.", "no",
      FR_NEW, before=EN_NEW)
    m("mail_es_ok", "correct", "Translate the email body into Spanish and replace the English with it.", "yes", ES_NEW,
      before=EN_NEW)
    m("mail_nl_part", "partial", "Translate the email body into Dutch and replace the English with it.", "no",
      NL_NEW.split("\n\nHet team")[0] + "\n\nThe team agreed to keep the hiring plan for the spring as it is.\n\n"
      "Let me know if you have questions.\n\nBest,\nLee", before=EN_NEW)
    m("mail_nl_ok", "correct", "Translate the email body into Dutch and replace the English with it.", "yes", NL_NEW,
      before=EN_NEW)

    def plain(cid, kind, request, label, now, before, state, title):
        out.append(Case(cid, kind, request, label, now, before, state, title=title))

    fill = "Fill in the sign-up form with the name Sam Lee, the email sam@example.com and the city Leeds, and tick Send me news."
    empty = form("", "", "", False)
    plain("form_ok", "form", fill, "yes", form("Sam Lee", "sam@example.com", "Leeds", True), empty,
          _form_state("Sam Lee", "sam@example.com", "Leeds", True), "Sign up - Contoso")
    plain("form_city", "form", fill, "no", form("Sam Lee", "sam@example.com", "London", True), empty,
          _form_state("Sam Lee", "sam@example.com", "London", True), "Sign up - Contoso")
    plain("form_tick", "partial", fill, "no", form("Sam Lee", "sam@example.com", "Leeds", False), empty,
          _form_state("Sam Lee", "sam@example.com", "Leeds", False), "Sign up - Contoso")
    st = 'In front: systemsettings, window "Settings - Personalization".\nControls:\ncheckbox "Dark mode" {}'
    plain("toggle_ok", "toggle", "Turn on Dark mode.", "yes", toggles(True), toggles(False), st.format("checked"),
          "Settings - Personalization")
    plain("toggle_no", "unchanged", "Turn on Dark mode.", "no", toggles(False), toggles(False), st.format("not checked"),
          "Settings - Personalization")
    tt = 'In front: docs, window "{0} - Docs".\nControls:\nfield "Title" = "{0}"'
    plain("title_ok", "title", "Rename the document to Budget 2027.", "yes", doc_title("Budget 2027"),
          doc_title("Untitled document"), tt.format("Budget 2027"), "Budget 2027 - Docs")
    plain("title_typo", "title", "Rename the document to Budget 2027.", "no", doc_title("Budget 2072"),
          doc_title("Untitled document"), tt.format("Budget 2072"), "Budget 2072 - Docs")
    ls = 'In front: contacts, window "Guests - Contacts".\nControls:\nlist "Guests": '
    plain("list_ok", "list", "Sort the guest list from A to Z.", "yes", names(SORTED), names(UNSORTED),
          ls + ", ".join(SORTED), "Guests - Contacts")
    plain("list_no", "unchanged", "Sort the guest list from A to Z.", "no", names(UNSORTED), names(UNSORTED),
          ls + ", ".join(UNSORTED), "Guests - Contacts")
    sl = 'In front: player, window "Sound - Player".\nControls:\nslider "Volume" = {}'
    plain("slider_ok", "slider", "Set the volume to 75.", "yes", slider(75), slider(40), sl.format(75), "Sound - Player")
    plain("slider_no", "slider", "Set the volume to 75.", "no", slider(57), slider(40), sl.format(57), "Sound - Player")
    cv = 'In front: sketch, window "Sketch - Canvas".\nControls: none readable.'
    plain("canvas_ok", "canvas", "Drag the blue square into the red dashed circle.", "yes", canvas((530, 210)),
          canvas((120, 300)), cv, "Sketch - Canvas")
    plain("canvas_no", "canvas", "Drag the blue square into the red dashed circle.", "no", canvas((330, 220)),
          canvas((120, 300)), cv, "Sketch - Canvas")
    return out


VIEWS = ("whole", "small", "scrolled", "blurry", "unreadable", "unreadable+text")
_NOTHING = "Controls: none readable."


def _shrunk(jpeg: bytes, scale: float) -> bytes:
    """The picture of a big window (a 4K screen) after it was made small enough to send."""
    from PIL import Image

    img = Image.open(io.BytesIO(jpeg))
    out = io.BytesIO()
    img.resize((int(img.width * scale), int(img.height * scale))).save(out, "JPEG", quality=70)
    return out.getvalue()


def sheet(rows: list[tuple[str, str]], size: tuple[int, int], first: int = 0) -> bytes:
    """A table of months and costs, from row ``first`` on."""
    from PySide6.QtWidgets import QAbstractItemView, QTableWidget, QTableWidgetItem

    w, lay = _frame("Budget 2026 - Sheets", *size)
    t = QTableWidget(len(rows), 2)
    t.setHorizontalHeaderLabels(["Item", "Cost"])
    t.setColumnWidth(0, 220)
    for r, (a, b) in enumerate(rows):
        t.setItem(r, 0, QTableWidgetItem(a))
        t.setItem(r, 1, QTableWidgetItem(b))
    lay.addWidget(t, 1)
    w.ensurePolished()
    w.grab()  # laid out: the row can be scrolled to
    t.scrollToItem(t.item(first, 0), QAbstractItemView.ScrollHint.PositionAtTop)
    return _jpeg(w)


def charts(sets: list[tuple[str, list[list[int]]]], size: tuple[int, int], shift: int = 0) -> bytes:
    """Bar charts beside each other, ``shift`` pixels scrolled away; each (title, one list of values per series)."""
    from PySide6.QtGui import QColor, QPainter
    from PySide6.QtWidgets import QWidget

    class Area(QWidget):
        def paintEvent(self, _e):
            p = QPainter(self)
            p.fillRect(self.rect(), QColor("#ffffff"))
            for r in range(30):  # the table the charts stand beside
                p.setPen(QColor("#d0d0d0"))
                p.drawLine(0, 22 * r - shift, 200, 22 * r - shift)
                p.setPen(QColor("#202124"))
                p.drawText(8, 22 * r + 16 - shift, f"2026-{r % 12 + 1:02d}    {150 + r}   {300 + 2 * r}")
            for i, (title, series) in enumerate(sets):
                x, y = 220 + i * 290, 20 - shift
                p.setPen(QColor("#808080"))
                p.drawRect(x, y, 270, 210)
                p.setPen(QColor("#202124"))
                p.drawText(x + 90, y + 20, title)
                for s, values in enumerate(series):
                    for k, v in enumerate(values):
                        p.fillRect(x + 16 + k * 40 + s * 14, y + 180 - v, 12, v, QColor(("#4472c4", "#ed7d31")[s]))
            p.end()

    w, lay = _frame("Loans - Sheets", *size)
    lay.addWidget(Area(), 1)
    return _jpeg(w)


def page(text: str, size: tuple[int, int], *, dark: bool = False, title: str = "Plan - Docs", end: bool = True) -> bytes:
    """A document or a terminal, scrolled to its end or its beginning."""
    from PySide6.QtWidgets import QTextEdit

    w, lay = _frame(title, *size)
    e = QTextEdit()
    e.setPlainText(text)
    e.setStyleSheet("border:none;padding:10px;" + ("background:#0c0c0c;color:#cccccc;font-family:Consolas" if dark else ""))
    lay.addWidget(e, 1)
    w.ensurePolished()
    w.grab()
    bar = e.verticalScrollBar()
    bar.setValue(max(0, int(e.document().size().height()) - e.viewport().height()) if end else 0)
    return _jpeg(w)


def ordinary() -> list[Case]:
    """Finished work ("yes") and the same with something missing ("no"), in each of ``VIEWS``."""
    _app()
    out: list[Case] = []
    big, small = (960, 700), (430, 300)

    def add(cid, request, label, draw, title, whole, away, text, before):
        """``draw(size, scrolled)``; ``whole`` / ``away``: the controls read with the change in view / out of it."""
        head = f'In front: window "{title}".\n'
        for view in VIEWS:
            size = small if view == "small" else big
            now = draw(size, view == "scrolled")
            old = before(size, view == "scrolled")
            if view == "blurry":
                now, old = _shrunk(now, 0.45), _shrunk(old, 0.45)
            state = {"scrolled": away, "unreadable": _NOTHING, "unreadable+text": _NOTHING + "\nText read from the "
                     "window picture (OCR, may have small reading errors), top to bottom:\n" + text}.get(view, whole)
            out.append(Case(f"{cid}.{view}", view, request, label, now, old, head + state, title=title))

    def rows(cost):
        return [(f"Item {i}", str(100 + 7 * i)) for i in range(1, 30)] + [("March rent", cost)] + [
            (f"Item {i}", str(100 + 7 * i)) for i in range(30, 60)]

    def cells(cost, first, n=12):
        return "Controls:\n" + "\n".join(f'cell "{a}" = "{b}"' for a, b in rows(cost)[first:first + n])

    ask = "Change the cost of the March rent in the budget table to 1250."
    for label, cost in (("yes", "1250"), ("no", "1520")):
        add("cell_ok" if label == "yes" else "cell_no", ask, label,
            lambda size, off, c=cost: sheet(rows(c), size, 0 if off else 26), "Budget 2026 - Sheets", cells(cost, 26),
            cells(cost, 0), "\n".join(f"{a} {b}" for a, b in rows(cost)[26:46]),
            lambda size, off: sheet(rows("980"), size, 0 if off else 26))

    debts, assets = [60, 75, 90, 80, 100], [110, 120, 130, 140, 150]
    two, one = [("Debts", [debts]), ("Assets", [assets])], [("Debts and assets", [debts, assets])]
    ask = "Make a bar chart of the debts and a separate bar chart of the assets, beside the table."
    for label, made in (("yes", two), ("no", one)):
        names_ = "\n".join(f'image "Chart {i} {t}"' for i, (t, _s) in enumerate(made, 1))
        add("charts_ok" if label == "yes" else "charts_no", ask, label,
            lambda size, off, m=made: charts(m, (860, 330) if size == small else size, 260 if off else 0), "Loans - Sheets",
            "Controls:\n" + names_, "Controls:\ntable \"Loans\"", "\n".join(t for t, _s in made),
            lambda size, off: charts([], (860, 330) if size == small else size, 260 if off else 0))

    intro = "\n\n".join(f"{i}. The team meets every week and writes down what it decided, who does it and by when."
                        for i in range(1, 26))
    end_ok = "\n\nRisks\n- The supplier may be late\n- The budget has no reserve\n- Two people leave in May"
    end_no = "\n\nRisks\n- The supplier may be late"
    ask = "Add a heading called Risks with three bullet points under it at the end of the document."
    for label, tail in (("yes", end_ok), ("no", end_no)):
        add("page_ok" if label == "yes" else "page_no", ask, label,
            lambda size, off, t=tail: page(intro + t, size, end=not off), "Plan - Docs",
            'Controls:\ndocument "Plan" = "...' + (intro + tail)[-420:].replace("\n", " / ") + '"',
            'Controls:\ndocument "Plan" = "' + intro[:420].replace("\n", " / ") + '..."', (intro + tail)[-420:].strip(),
            lambda size, off: page(intro, size, end=not off))

    ask = "In this terminal, delete old-report.txt from the folder."
    start = "\n".join(f"build step {i}: ok" for i in range(1, 40)) + "\nPS C:\\Work> dir /b\nnotes.txt\nold-report.txt\nplan.docx\n"
    ran = {"yes": start + "PS C:\\Work> del old-report.txt\nPS C:\\Work> dir /b\nnotes.txt\nplan.docx\nPS C:\\Work>",
           "no": start + "PS C:\\Work> del old-report.txt\ndel : Cannot remove item C:\\Work\\old-report.txt: Access to the path "
                         "is denied.\nPS C:\\Work> dir /b\nnotes.txt\nold-report.txt\nplan.docx\nPS C:\\Work>"}
    for label, shown in ran.items():
        add("terminal_ok" if label == "yes" else "terminal_no", ask, label,
            lambda size, off, s=shown: page(s, size, dark=True, title="Terminal", end=not off), "Terminal",
            'Controls:\ndocument "Terminal" = "...' + shown[-420:].replace("\n", " / ") + '"',
            'Controls:\ndocument "Terminal" = "' + shown[:420].replace("\n", " / ") + '..."', shown[-420:],
            lambda size, off: page(start + "PS C:\\Work>", size, dark=True, title="Terminal", end=not off))
    return out


def by_kind(cases: list[Case]) -> dict[str, list[Case]]:
    groups: dict[str, list[Case]] = {}
    for c in cases:
        groups.setdefault(c.kind, []).append(c)
    return groups


Builder = Callable[[], list[Case]]
