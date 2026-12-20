"""A labelled set for the screen check: is the request done in this window, yes or no?

Each case is a synthetic window drawn by Qt off screen (``QT_QPA_PLATFORM=offscreen``: nothing is ever
shown), pictured BEFORE and NOW, with what Voxling would read exactly from it: the controls and their
values, and for an email body its whole text (UI Automation's Text pattern). The label is the truth.

Kinds: an email body replaced correctly, duplicated, with old text left, in the wrong language, right to
left versus left to right, partly done; a form, a toggle, a title, a sorted list, a slider, a canvas, a
change that never happened. ``python -m voxling.bench.done_check`` runs them.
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


def by_kind(cases: list[Case]) -> dict[str, list[Case]]:
    groups: dict[str, list[Case]] = {}
    for c in cases:
        groups.setdefault(c.kind, []).append(c)
    return groups


Builder = Callable[[], list[Case]]
