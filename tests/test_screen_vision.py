"""Seeing the screen better and faster (20 Dec 2026).

1. "Is it done?": the decision model first (yes only at P >= 0.97 for a done check and only when the text read back
   agrees; no at P(no) >= 0.9), the vision chat model as the second opinion, "unsure" when neither is sure.
2. look and check send the live model one sharp picture of the window in front, past the frame rate.
3. A window whose controls cannot be read is no longer withheld whole: its picture is read on this PC (OCR) and
   password fields are painted over; it is withheld only when that cannot run.

All fakes: no screen, no model, no network.
"""
from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from voxling.brain.decide import Answer, GoogleDecisions, _pictures
from voxling.brain.live import judge as J
from voxling.core.types import WindowInfo
from voxling.win import secret_ocr
from voxling.win.capture import SecretsUnknown
from voxling.win.secret_mask import SecretMask

from tests.test_live_check_vision import picture, started
from tests.test_live_session import call_tool
from tests.test_mask_pictures import ORANGE, PaintedCapture, SecretElements, Shell, masked, near, pixel, scan_result


def run(coro):
    return asyncio.run(coro)


def jpeg(colour=(200, 200, 200)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 48), colour).save(out, "JPEG")
    return out.getvalue()


class Decider:
    """A decision backend: P(yes) for the done question, and for the read-back question."""

    name = "fake:decision"
    last_ms = 0.0

    def __init__(self, yes, text=None, fail=False):
        self.yes, self.text, self.fail = yes, text, fail
        self.asked = []
        self.max_images = 4
        self.resolution = "low"

    async def ask(self, pictures, context, questions):
        self.asked.append((pictures, context, [q.key for q in questions], self.resolution))
        if self.fail:
            raise RuntimeError("down")
        out = {"answer": Answer("yes_no", yes=self.yes)}
        if "text" in [q.key for q in questions]:
            out["text"] = Answer("yes_no", yes=self.text if self.text is not None else self.yes)
        return out


class Vision:
    def __init__(self, reply="yes: it shows it", fail=False):
        self.reply, self.fail, self.calls = reply, fail, 0

    async def __call__(self, messages):
        self.calls += 1
        if self.fail:
            raise RuntimeError("the vision model did not answer")
        return self.reply


def verdict(dec, vision, *, strict=True, editor="", before=True, now=True):
    ev = J.Evidence(question="Does the screen show the body replaced?", now=jpeg() if now else None,
                    before=jpeg((10, 10, 10)) if before else None, state="field \"To\"", editor=editor)
    return run(J.judge(ev, decider=(lambda: dec) if dec is not None else None, ask_vision=vision, strict=strict))


# =========================================================================== 1: decision first


def test_a_sure_yes_from_the_decision_model_is_the_answer_and_the_vision_model_is_not_asked():
    dec, vision = Decider(0.98), Vision("no: never asked")
    v = verdict(dec, vision)
    assert (v.answer, v.path, vision.calls) == ("yes", "decision", 0)
    assert dec.resolution == "low", "the backend it was given keeps its own resolution"
    pictures, context, keys, resolution = dec.asked[0]
    assert isinstance(pictures, list) and len(pictures) == 2, "BEFORE and NOW, in one call"
    assert resolution == J.DECISION_RESOLUTION == "high" and "STATE" in context and keys == ["answer"]


def test_a_done_yes_needs_097_and_any_other_check_090():
    assert J.DONE_YES_AT == 0.97 and J.CHECK_YES_AT == 0.90 and J.NO_AT == 0.90
    assert verdict(Decider(0.969), Vision("unsure: small")).answer == "unsure"
    assert verdict(Decider(0.969), Vision("unsure: small")).path == "decision+vision"
    assert verdict(Decider(0.95), Vision("unsure: small"), strict=False).answer == "yes"


def test_a_sure_no_needs_090():
    v = verdict(Decider(0.10), Vision("yes: never asked"))
    assert (v.answer, v.path) == ("no", "decision")
    v = verdict(Decider(0.11), Vision("no: it still shows the old text"))
    assert (v.answer, v.path) == ("no", "decision+vision")


def test_a_yes_needs_the_text_read_back_to_agree():
    body = "Hi Sam, the figures are attached and the plan stays as it is."
    v = verdict(Decider(0.99, text=0.5), Vision("unsure: cannot tell"), editor=body)
    assert (v.answer, v.path) == ("unsure", "decision+vision"), "the text did not agree: the vision model was asked"
    dec = Decider(0.99, text=0.95)
    v = verdict(dec, Vision("no: never asked"), editor=body)
    assert (v.answer, v.path) == ("yes", "decision") and dec.asked[0][2] == ["answer", "text"]


def test_a_paragraph_read_twice_is_never_a_yes():
    para = "The quarterly figures are attached. Revenue grew 12% and costs fell 3%."
    twice = f"Hi Sam,\n\n{para}\n\n{para}\n\nBest,\nLee"
    assert J.repeated_paragraph(twice) == para and J.repeated_paragraph(f"Hi,\n\n{para}\n\nThanks\nThanks") == ""
    v = verdict(Decider(0.99, text=0.99), Vision("yes: one copy is visible"), editor=twice)
    assert v.answer == "no", "the vision model's yes cannot outvote the text read back"


def test_the_second_opinion_decides_when_the_decision_model_is_not_sure():
    assert verdict(Decider(0.8), Vision("yes: the body shows it")).answer == "yes"
    assert verdict(Decider(0.8), Vision("no: two copies")).answer == "no"
    v = verdict(Decider(0.3), Vision("yes: it shows it"))
    assert v.answer == "unsure" and "disagree" in v.why, "a yes against a decision model leaning to no is not done"


def test_both_unsure_is_unsure_never_done():
    v = verdict(Decider(0.6), Vision("unsure: too small to read"))
    assert v.answer == "unsure"
    v = verdict(Decider(0.6), Vision(fail=True))
    assert (v.answer, v.path) == ("unsure", "decision")
    v = verdict(Decider(0.6, fail=True), Vision("unsure: hidden"))
    assert (v.answer, v.path) == ("unsure", "vision")


def test_without_a_decision_model_the_vision_model_answers_alone():
    v = verdict(None, Vision("yes: it shows it"))
    assert (v.answer, v.path, v.calls) == ("yes", "vision", ["vision"])
    v = verdict(None, Vision(fail=True))
    assert v.path == "none", "nothing could answer: check says it could not check"


def test_no_picture_is_never_yes():
    v = verdict(Decider(0.99), Vision("yes: STATE shows it"), now=False, before=False)
    assert v.answer == "unsure" and "withheld" in v.why


def test_the_old_order_stays_for_the_benchmark():
    dec, vision = Decider(0.99), Vision("yes: it shows it")
    ev = J.Evidence(question="q", now=jpeg())
    v = run(J.judge(ev, decider=lambda: dec, ask_vision=vision, strict=True, order=J.ORDER_VISION))
    assert (v.answer, v.path, vision.calls, dec.asked) == ("yes", "vision", 1, [])


def test_the_verdict_logs_the_probability_and_the_path(caplog):
    caplog.set_level("INFO", logger="voxling.live")
    verdict(Decider(0.98), Vision())
    line = next(r.getMessage() for r in caplog.records if "check verdict" in r.getMessage())
    assert "yes via decision" in line and "P(yes)=0.980" in line


def test_google_decisions_takes_both_pictures_and_others_take_the_last():
    g = GoogleDecisions("k", resolution="high")
    body = g.body([b"before", b"now"], "ctx", [J._questions(J.Evidence("q", b"now"))[0]])
    images = [c for c in body["input"] if c["type"] == "image"]
    assert len(images) == 2 and all(i["resolution"] == "high" for i in images)
    assert _pictures([b"a", b"b"], 1) == b"b" and _pictures(b"a", 1) == b"a" and _pictures([], 4) is None


def test_the_live_check_goes_through_the_decision_model_first():
    async def main():
        h = await started(["no: never asked"])
        dec = Decider(0.99)
        h.deps.decider = lambda: dec
        out = await call_tool(h, "check", question="Is the request done?", strict=True)
        assert out["answer"] == "yes" and out["seen"].endswith("(decision model)") and h.provider.calls == 0
        await h.session.stop()

    run(main())


# =========================================================================== 2: one sharp picture


def test_look_sends_one_sharp_picture_of_the_window_past_the_frame_rate():
    async def main():
        h = await started(img=picture((10, 120, 200), size=(1280, 720)))
        out = await call_tool(h, "look")
        stills = h.session.deps.backend.stills
        assert len(stills) == 1 and "picture" in out
        img = Image.open(io.BytesIO(stills[0]))
        assert img.size == (800, 600), "cropped to the window in front (800 x 600 of the 1280 x 720 display), full size"
        await h.session.stop()

    run(main())


def test_check_sends_the_picture_it_looked_at():
    async def main():
        h = await started(["yes: fine"])
        await call_tool(h, "check", question="Is the Email field filled in?")
        assert len(h.session.deps.backend.stills) == 1
        await h.session.stop()

    run(main())


def test_a_backend_without_stills_and_the_camera_get_none():
    async def main():
        h = await started()
        h.session._camera = object()
        out = await call_tool(h, "look")
        assert "picture" not in out and h.session.deps.backend.stills == []
        h.session._camera = None
        await h.session.stop()

    run(main())


# =========================================================================== 3: never blind for privacy reasons


class Line:
    def __init__(self, text, box):
        self.text, self.box = text, box


def ocr_result(lines, size=(800, 600)):
    return SimpleNamespace(lines=[Line(t, b) for t, b in lines], width=size[0], height=size[1])


def ocr_way(lines, *, fail=None, seen=None):
    def grab(rect):
        if seen is not None:
            seen.append(rect)
        return Image.new("RGB", (rect[2], rect[3]))

    def recognize(image, *, timeout):
        if fail is not None:
            raise fail
        return ocr_result(lines, image.size)

    return secret_ocr.OcrSecrets(grab, recognize)


def unreadable_capture(fallback, title="Settings - Contoso"):
    shell = Shell(WindowInfo(hwnd=100, pid=7, app="fixture", title=title, rect=(0, 0, 800, 600)))
    from voxling.win import scoped

    cap, _, _ = scoped.wrap(None, PaintedCapture(), shell, SecretElements(answer=RuntimeError("UIA timed out")))
    cap.secrets.fallback = fallback
    return cap


def test_an_unreadable_window_is_read_by_ocr_and_its_password_field_painted_over_and_the_frame_still_goes_out():
    seen = []
    cap = unreadable_capture(ocr_way([("Email", (40, 100, 90, 116)), ("Password", (40, 200, 120, 216)),
                                      ("Remember me", (40, 400, 160, 416))], seen=seen))
    frame = cap.grab(None, max_edge=1280, quality=80)
    assert seen == [(0, 0, 800, 600)], "only the window in front is read"
    assert masked(pixel(frame, 300, 230)), "the field next to / under the Password label"
    assert masked(pixel(frame, 60, 208)), "the label's line"
    assert near(pixel(frame, 300, 110), ORANGE) and near(pixel(frame, 100, 420), ORANGE), "the rest is sent"
    assert cap.secrets.stats["by_ocr"] == 1


@pytest.mark.parametrize("label", ["Password", "PIN", "كلمة المرور", "Contraseña", "Mot de passe", "Wachtwoord",
                                   "Card number", "Verification code"])
def test_secret_labels_in_the_five_languages_paint_a_band(label):
    rects = secret_ocr.secret_rects(ocr_result([(label, (40, 200, 140, 216))]), (0, 0, 800, 600))
    assert len(rects) == 1
    x, y, w, h = rects[0]
    assert x == 0 and w == 800 and y < 200 and y + h > 216 + 3 * 16


def test_masking_dots_are_painted_over():
    rects = secret_ocr.secret_rects(ocr_result([("••••••••", (300, 300, 420, 316)), ("Hello there", (40, 40, 200, 56))]),
                                    (100, 50, 800, 600))
    assert rects == [(396, 346, 128, 24)], "screen px, padded"
    assert secret_ocr.masked_line("●●●●●") and secret_ocr.masked_line("* * * * *")
    assert not secret_ocr.masked_line("Total: 4 * 5") and not secret_ocr.masked_line("")


def test_the_frame_is_withheld_when_masking_cannot_run():
    cap = unreadable_capture(ocr_way([], fail=TimeoutError("OCR did not answer")))
    with pytest.raises(SecretsUnknown):
        cap.grab(None, max_edge=1280, quality=80)
    cap = unreadable_capture(None)
    with pytest.raises(SecretsUnknown):
        cap.grab(None, max_edge=1280, quality=80)


def test_a_sign_in_page_is_withheld_where_a_password_field_is_in_doubt():
    cap = unreadable_capture(ocr_way([("Email or phone", (40, 100, 200, 116))]), title="Sign in - Google Accounts")
    with pytest.raises(SecretsUnknown):
        cap.grab(None, max_edge=1280, quality=80)
    cap = unreadable_capture(ocr_way([("تسجيل الدخول", (40, 100, 200, 116))]))
    with pytest.raises(SecretsUnknown):
        cap.grab(None, max_edge=1280, quality=80)


def test_a_readable_window_never_needs_ocr():
    called = []
    shell = Shell(WindowInfo(hwnd=100, pid=7, app="fixture", title="Notes", rect=(0, 0, 800, 600)))
    mask = SecretMask(shell, lambda hwnd: scan_result([]), fallback=lambda w, why: called.append(w) or [])
    assert mask.areas((0, 0, 1920, 1080)) == [] and called == []


def test_an_elevated_window_is_still_masked_whole():
    shell = Shell(WindowInfo(hwnd=100, pid=7, app="fixture", title="Admin", rect=(0, 0, 800, 600), elevated=True))
    mask = SecretMask(shell, lambda hwnd: scan_result([]), fallback=lambda w, why: [])
    assert mask.areas((0, 0, 1920, 1080)) == [(0, 0, 800, 600)]


def test_the_ocr_way_is_only_for_the_real_screen():
    assert secret_ocr.for_screen(PaintedCapture()) is None


@pytest.mark.parametrize("misread", ["Nieuw wachtvvoord", "Contraseöa actual", "Passw0rd", "Pasword"])
def test_common_ocr_misreadings_of_a_secret_label_still_count(misread):
    assert secret_ocr.names_secret(misread)


@pytest.mark.parametrize("plain", ["Compose", "Quarterly figures are attached", "Subject", "Personal", "Description"])
def test_ordinary_words_are_not_secret_labels(plain):
    assert not secret_ocr.names_secret(plain)


def test_an_arabic_window_without_arabic_ocr_is_withheld():
    way = ocr_way([])
    way.scripts = lambda: {"latin"}
    with pytest.raises(SecretsUnknown):
        way(WindowInfo(hwnd=1, pid=1, app="chrome", title="الإعدادات - Contoso", rect=(0, 0, 800, 600)), "unread")
    way.scripts = lambda: {"latin", "arabic"}
    assert way(WindowInfo(hwnd=1, pid=1, app="chrome", title="الإعدادات - Contoso", rect=(0, 0, 800, 600)),
               "unread") == []
