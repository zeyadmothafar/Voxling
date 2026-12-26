"""Audit C1 and M7: no password, PIN or secret a screen shows reaches a model or is saved.

C1: Live frames (and every other picture of the screen) had password fields painted over only on the
look and check paths. M7: when the controls of the window in front could not be read, nothing was
masked. Every picture now goes through the one capture wrapper (``voxling.win.scoped.ScopedCapture``),
which asks ``voxling.win.secret_mask.SecretMask`` what to paint over first.

Stand-ins only: no real screen, no real UI Automation, nothing sent to a model.
"""
from __future__ import annotations

import io
import logging
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PIL import Image

from voxling.core.types import Display, Frame, WindowInfo
from voxling.win import scoped
from voxling.win.capture import MASK_RGB

SCREEN = (0, 0, 1920, 1080)
ORANGE = (250, 120, 30)
PASSWORD = (100, 100, 300, 40)  # screen px of a password box in the window in front


class PaintedCapture:
    """A 1920x1080 display painted orange: masking shows up as the mask colour."""

    def __init__(self):
        self.grabs = 0

    def displays(self):
        return [Display(id=1, x=0, y=0, width=1920, height=1080, primary=True)]

    def display_at(self, sx, sy):
        return self.displays()[0]

    def cursor_pos(self):
        return (5, 5)

    def grab(self, display=None, *, max_edge=1280, quality=70):
        self.grabs += 1
        img = Image.new("RGB", (1280, 720), ORANGE)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=95)
        return Frame(jpeg=buf.getvalue(), width=1280, height=720, region=SCREEN, display_id=1, seq=self.grabs,
                     thumb=bytes([self.grabs % 250]) * (Frame.THUMB_W * Frame.THUMB_H))


def pixel_of(jpeg: bytes, frame_like, sx: int, sy: int) -> tuple[int, int, int]:
    img = Image.open(io.BytesIO(jpeg)).convert("RGB")
    rx, ry, rw, rh = frame_like.region
    fx, fy = int((sx - rx) * img.width / rw), int((sy - ry) * img.height / rh)
    return img.getpixel((fx, fy))


def pixel(frame: Frame, sx: int, sy: int) -> tuple[int, int, int]:
    return pixel_of(frame.jpeg, frame, sx, sy)


def near(c, want, tol=24) -> bool:
    return all(abs(a - b) <= tol for a, b in zip(c, want))


def masked(c) -> bool:
    return near(c, MASK_RGB)


def scan_result(rects=(), fields=None, ready=True):
    rects = list(rects)
    return SimpleNamespace(rects=rects, fields=len(rects) if fields is None else fields, ready=ready)


class SecretElements:
    """An elements backend that also answers ``secret_areas`` (the quick read of password-type fields)."""

    def __init__(self, inner=None, answer=None):
        from tests.test_brain_loop import FakeElements

        self.inner = inner if inner is not None else FakeElements()
        self.answer = answer if answer is not None else scan_result([PASSWORD])
        self.scans: list[int] = []
        self.delay = 0.0

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def secret_areas(self, hwnd):
        self.scans.append(hwnd)
        if self.delay:
            time.sleep(self.delay)
        answer = self.answer
        if isinstance(answer, BaseException):
            raise answer
        return answer


class Shell:
    def __init__(self, window=None, layers=None):
        self.window = window or WindowInfo(hwnd=100, pid=7, app="fixture", title="Sign in", rect=(0, 0, 800, 600))
        self._layers = layers

    def foreground(self):
        return self.window

    def __getattr__(self, name):
        if name == "layers" and self.__dict__.get("_layers") is not None:
            return lambda: list(self._layers)
        raise AttributeError(name)


def masked_capture(els=None, shell=None, inner=None, **mask):
    cap, shell2, els2 = scoped.wrap(None, inner or PaintedCapture(), shell or Shell(), els or SecretElements())
    if mask:
        for k, v in mask.items():
            setattr(cap.secrets, k, v)
    return cap, shell2, els2


# =========================================================================== C1: the picture itself


def test_c1_every_grab_through_the_capture_wrapper_paints_password_fields_over():
    cap, _, _ = masked_capture()
    frame = cap.grab(None, max_edge=1280, quality=80)
    assert masked(pixel(frame, 250, 120))  # inside the password box
    assert near(pixel(frame, 600, 400), ORANGE) and near(pixel(frame, 1500, 900), ORANGE)


def test_c1_a_live_frame_with_a_secure_field_is_painted_over_before_send_frame():
    from tests.test_live_session import make, run

    async def main():
        h = make()
        from voxling.brain.live.session import LiveSession

        els = SecretElements(h.els)
        cap, shell, els2 = scoped.wrap(None, PaintedCapture(), h.shell, els)
        session = LiveSession(replace(h.deps, capture=cap, shell=shell, elements=els2))
        await session.start()
        await session._send_frame_now()
        assert len(h.backend.frames) == 1
        region = SimpleNamespace(region=SCREEN)
        sx, sy = 250, 120
        assert masked(pixel_of(h.backend.frames[0], region, sx, sy))
        assert near(pixel_of(h.backend.frames[0], region, 1500, 900), ORANGE)
        await session.stop()

    run(main())


def test_c1_the_planners_screenshot_is_masked():
    from voxling.brain.providers.base import ChatMessage
    from tests.test_brain_loop import make, run

    brain, _cap, shell, els, _inp, _ev, planner, _checker = make([['done "nothing to do"']])
    cap, shell2, els2 = scoped.wrap(None, PaintedCapture(), shell, SecretElements(els))
    brain.d.capture, brain.d.shell, brain.d.elements = cap, shell2, els2
    run(brain.run("look at the sign in page", "background"))
    images = [img for msgs in planner.messages for m in msgs if isinstance(m, ChatMessage) for img in m.images]
    assert images, "the planner saw no screenshot"
    region = SimpleNamespace(region=SCREEN)
    for jpeg in images:
        assert masked(pixel_of(jpeg, region, 250, 120))
        assert near(pixel_of(jpeg, region, 1500, 900), ORANGE)


class RawScreen:
    """Stands in for ``ScreenCapture``'s pixels: an orange BGRX screen, never the real one."""

    @staticmethod
    def make():
        from voxling.win.capture import ScreenCapture

        class Raw(ScreenCapture):
            def __init__(self):
                self.raw_grabs = 0

            def _grab_raw(self, display):
                self.raw_grabs += 1
                return bytes([30, 120, 250, 0]) * (display.width * display.height)

        return Raw()


def test_c1_the_resolvers_sharp_crops_are_masked_too():
    raw = RawScreen.make()
    cap, _, _ = scoped.wrap(None, raw, Shell(), SecretElements())
    grab = cap.region_grabber()
    image = grab((0, 0, 800, 600), 1)
    assert masked(image.getpixel((250, 120))) and near(image.getpixel((600, 400)), ORANGE)
    crop = grab((200, 100, 300, 300), 1)  # a crop that starts inside the box
    assert masked(crop.getpixel((10, 10))) and near(crop.getpixel((250, 250)), ORANGE)


def test_c1_the_real_encoder_paints_secret_areas_before_it_encodes():
    from voxling.win.capture import encode_bgrx

    raw = bytes([30, 120, 250, 0]) * (400 * 300)
    jpeg, w, h, _thumb = encode_bgrx(raw, 400, 300, max_edge=400, quality=90, region=(1000, 0, 400, 300),
                                     blank=[(1100, 50, 100, 50)])
    img = Image.open(io.BytesIO(jpeg)).convert("RGB")
    assert masked(img.getpixel((150, 75))) and near(img.getpixel((350, 250)), ORANGE)


def test_c1_a_fresh_read_is_reused_for_the_same_window_and_read_again_after():
    clock = SimpleNamespace(t=100.0)
    els = SecretElements()
    cap, _, _ = masked_capture(els=els)
    cap.secrets.clock = lambda: clock.t
    cap.grab(None)
    cap.grab(None)
    assert len(els.scans) == 1  # one quick read serves a second frame
    clock.t += 1.6
    cap.grab(None)
    assert len(els.scans) == 2  # older than ~1.5 s: read again
    cap.secrets.shell.unscoped.window = WindowInfo(hwnd=200, pid=7, app="fixture", title="Other", rect=(0, 0, 800, 600))
    cap.grab(None)
    assert len(els.scans) == 3 and els.scans[-1] == 200  # another window in front: read again


def test_c1_the_windows_credential_dialogs_are_masked_whole_without_a_read():
    for app in ("credentialuibroker", "consent", "logonui"):
        window = WindowInfo(hwnd=300, pid=9, app=app, title="Windows Security", rect=(500, 300, 600, 400))
        els = SecretElements(answer=scan_result([]))
        cap, _, _ = masked_capture(els=els, shell=Shell(window))
        frame = cap.grab(None)
        assert masked(pixel(frame, 800, 500)), app
        assert near(pixel(frame, 100, 900), ORANGE)


def test_c1_a_credential_dialog_behind_the_window_in_front_is_masked_whole_too():
    from voxling.core.access import Layer

    layers = [Layer(hwnd=100, rect=(0, 0, 800, 600), pid=7, app="fixture", title="Sign in"),
              Layer(hwnd=300, rect=(1000, 300, 600, 400), pid=9, app="credentialuibroker", title="Windows Security")]
    cap, _, _ = masked_capture(els=SecretElements(answer=scan_result([])), shell=Shell(layers=layers))
    frame = cap.grab(None)
    assert masked(pixel(frame, 1300, 500))
    assert near(pixel(frame, 400, 300), ORANGE)


def test_c1_an_elevated_window_cannot_be_read_so_it_is_masked_whole():
    window = WindowInfo(hwnd=300, pid=9, app="regedit", title="Registry Editor", rect=(500, 300, 600, 400),
                        elevated=True)
    els = SecretElements()
    cap, _, _ = masked_capture(els=els, shell=Shell(window))
    frame = cap.grab(None)
    assert masked(pixel(frame, 800, 500)) and near(pixel(frame, 100, 900), ORANGE)
    assert els.scans == []  # UI Automation cannot read it, so it is not asked


def test_c1_a_backend_without_a_secret_read_on_a_real_screen_sends_nothing():
    from voxling.win.capture import CaptureError, ScreenCapture

    class Real(ScreenCapture):
        def __init__(self):  # never touches the real screen: grab must not be reached
            self.grabbed = 0

        def grab(self, *a, **kw):
            self.grabbed += 1
            raise AssertionError("captured without a way to find password fields")

    from tests.test_brain_loop import FakeElements

    real = Real()
    cap, _, _ = scoped.wrap(None, real, Shell(), FakeElements())
    with pytest.raises(CaptureError):
        cap.grab(None)
    assert real.grabbed == 0


def test_c1_the_screenshot_skill_masks_password_fields():
    from voxling.skills import clipboard

    class Raw:
        def displays(self):
            return [Display(id=0, x=0, y=0, width=1920, height=1080, primary=True)]

        def _grab_raw(self, display):
            return bytes([30, 120, 250, 0]) * (display.width * display.height)

        def close(self):
            pass

    grabber = clipboard.WindowsGrabber.__new__(clipboard.WindowsGrabber)
    grabber._cap = Raw()
    els = SecretElements()
    from voxling.win.secret_mask import SecretMask

    grabber._secrets = SecretMask(Shell(), els.secret_areas)
    image = grabber.grab((0, 0, 1920, 1080))
    assert masked(image.getpixel((250, 120))) and near(image.getpixel((1500, 900)), ORANGE)


# =========================================================================== M7: when nothing can be read


def test_m7_a_table_read_that_throws_sends_no_frame_and_logs_once_per_spell(caplog):
    from tests.test_live_session import make, run

    async def main():
        h = make()
        from voxling.brain.live.session import LiveSession

        els = SecretElements(h.els, answer=RuntimeError("the app's accessibility interface returned an error"))
        inner = PaintedCapture()
        cap, shell, els2 = scoped.wrap(None, inner, h.shell, els)
        session = LiveSession(replace(h.deps, capture=cap, shell=shell, elements=els2))
        await session.start()
        with caplog.at_level(logging.INFO, logger="voxling"):
            for _ in range(4):
                cap.secrets.forget()
                await session._send_frame_now()
        assert h.backend.frames == []
        assert inner.grabs == 0  # nothing was even captured
        skipped = [r for r in caplog.records if "live frame skipped" in r.getMessage()]
        assert len(skipped) == 1 and not [r for r in caplog.records if r.exc_info]
        els.answer = scan_result([PASSWORD])  # it answers again: frames go out, masked
        cap.secrets.forget()
        await session._send_frame_now()
        assert len(h.backend.frames) == 1
        assert masked(pixel_of(h.backend.frames[0], SimpleNamespace(region=SCREEN), 250, 120))
        await session.stop()

    run(main())


def test_m7_a_table_read_that_times_out_sends_no_frame():
    from tests.test_live_session import make, run

    async def main():
        h = make()
        from voxling.brain.live.session import LiveSession

        els = SecretElements(h.els)
        els.delay = 1.0
        cap, shell, els2 = scoped.wrap(None, PaintedCapture(), h.shell, els)
        cap.secrets.wait_s = 0.1
        session = LiveSession(replace(h.deps, capture=cap, shell=shell, elements=els2))
        await session.start()
        started = time.monotonic()
        await session._send_frame_now()
        assert time.monotonic() - started < 0.8  # the frame is skipped, the stream is not held up
        assert h.backend.frames == []
        await session.stop()

    run(main())


def test_m7_web_content_that_is_not_read_yet_sends_no_frame():
    cap, _, _ = masked_capture(els=SecretElements(answer=scan_result([], ready=False)))
    from voxling.win.capture import CaptureError

    with pytest.raises(CaptureError):
        cap.grab(None)


def test_m7_a_window_with_no_text_entry_controls_may_be_sent():
    els = SecretElements(answer=scan_result([], fields=0))
    cap, _, _ = masked_capture(els=els)
    frame = cap.grab(None)
    assert near(pixel(frame, 250, 120), ORANGE)


def test_m7_a_camera_frame_is_still_sent_when_the_table_cannot_be_read(monkeypatch):
    from tests.test_live_session import make, run

    class Camera:
        def grab(self):
            img = Image.new("RGB", (640, 480), (20, 200, 20))
            buf = io.BytesIO()
            img.save(buf, "JPEG")
            return Frame(jpeg=buf.getvalue(), width=640, height=480, region=(0, 0, 640, 480))

        def close(self):
            pass

    async def main():
        h = make(camera_allowed=True)
        from voxling.brain.live.session import LiveSession

        els = SecretElements(h.els, answer=RuntimeError("cannot read"))
        cap, shell, els2 = scoped.wrap(None, PaintedCapture(), h.shell, els)
        session = LiveSession(replace(h.deps, capture=cap, shell=shell, elements=els2))
        await session.start()
        session._camera = Camera()
        await session._send_frame_now()
        assert len(h.backend.frames) == 1  # the camera has no controls to read
        session._camera = None
        await session.stop()

    run(main())


# =========================================================================== M7: what counts as secure


@pytest.mark.parametrize("name", [
    # English
    "Password", "Enter your PIN", "Passcode", "One-time code", "OTP", "Verification code", "CVV", "CVC",
    "Security code", "Card number",
    # Arabic
    "كلمة المرور", "أدخل الرمز السري", "رمز التحقق", "رقم البطاقة", "رمز الأمان", "رقم التعريف الشخصي",
    # Spanish
    "Contraseña", "Código de verificación", "Código de seguridad", "Número de tarjeta", "PIN",
    # French
    "Mot de passe", "Code de vérification", "Code de sécurité", "Numéro de carte", "Code secret",
    # Dutch
    "Wachtwoord", "Verificatiecode", "Beveiligingscode", "Kaartnummer", "Pincode",
])
def test_m7_a_pin_or_code_named_edit_counts_as_secure_in_five_languages(name):
    from voxling.win.uia import looks_secret

    assert looks_secret(name)
    assert looks_secret("", "", f"{name}")  # said only by the help text (a placeholder)


@pytest.mark.parametrize("name", ["Search", "Address and search bar", "Palabra clave", "Code postal", "Postcode",
                                  "Name", "Pinned items", "Spinner", "بحث", "Message"])
def test_m7_ordinary_fields_are_not_secure(name):
    from voxling.win.uia import looks_secret

    assert not looks_secret(name) and not looks_secret("", "", name)


@pytest.mark.parametrize("automation_id", ["txtPassword", "pinInput", "otp-code", "cardNumber", "card_number",
                                           "cvc", "securityCode", "verificationCode"])
def test_m7_secret_automation_ids(automation_id):
    from voxling.win.uia import looks_secret

    assert looks_secret("", automation_id)


def test_m7_a_revealed_password_still_counts_as_secure():
    from voxling.win.uia import CT_EDIT, CT_DOCUMENT, secret_field

    # Chrome and Edge keep IsPassword on a field whose "show password" eye is on (or a password manager
    # filled it): it is masked like any password box.
    assert secret_field(CT_EDIT, True, "", "", "")
    # Firefox makes it a plain text box when it is revealed: its name still says what it is.
    assert secret_field(CT_EDIT, False, "Password", "", "")
    assert secret_field(CT_EDIT, False, "", "login-password", "")
    assert not secret_field(CT_EDIT, False, "Search", "", "")
    assert not secret_field(CT_DOCUMENT, False, "Password reset - Help", "", "")


def test_m7_widened_names_reach_the_snapshot_flag_too():
    """The snapshot marks secure with the same rule, so the executor never reads or pastes into such a field."""
    import inspect

    from voxling.win import uia

    source = inspect.getsource(uia.UIAElements._walk)
    assert "secret_field(" in source


# =========================================================================== what the user and the model hear


def test_m7_a_planner_turn_that_cannot_check_the_window_says_so_and_sends_nothing(monkeypatch):
    from voxling.brain import loop
    from tests.test_brain_loop import make, run

    monkeypatch.setattr(loop, "SECRET_WAIT_S", 0.3)
    brain, _cap, shell, els, _inp, ev, planner, _checker = make([['done "nothing to do"']])
    inner = PaintedCapture()
    cap, shell2, els2 = scoped.wrap(None, inner, shell, SecretElements(els, answer=RuntimeError("busy")))
    brain.d.capture, brain.d.shell, brain.d.elements = cap, shell2, els2
    outcome = run(brain.run("look at the sign in page", "background"))
    assert outcome.state == "failed" and outcome.summary == loop.SECRETS_UNKNOWN
    assert planner.calls == 0 and inner.grabs == 0  # no model call, no picture at all


def test_m7_a_live_look_that_cannot_check_the_window_tells_the_model_why():
    from voxling.brain.live import tools
    from voxling.brain.live.fake import FakeLiveBackend
    from tests.test_live_session import make, run, until

    async def main():
        h = make()
        from voxling.brain.live.session import LiveSession

        els = SecretElements(h.els, answer=RuntimeError("busy"))
        cap, shell, els2 = scoped.wrap(None, PaintedCapture(), h.shell, els)
        session = LiveSession(replace(h.deps, capture=cap, shell=shell, elements=els2))
        h.session = session
        await session.start()
        h.backend.push(FakeLiveBackend.tool_call("t1", "look"))
        await until(lambda: h.backend.result("t1") is not None, 20)  # the look itself tries again for almost 3 seconds
        assert h.backend.result("t1") == {"ok": False, "error": tools.SECRETS_UNKNOWN}
        await session.stop()

    run(main())


class FakeWindows:
    """Stands in for ``uia._Win32``: a classic dialog's child windows, never real ones."""

    def __init__(self, kids):
        self.kids = kids  # hwnd -> (class, style, password char, title, rect)
        self.order = list(kids)

    def children(self, hwnd, limit=2000):
        return list(self.order)

    def class_name(self, hwnd):
        return self.kids[hwnd][0]

    def is_visible(self, hwnd):
        return True

    def style(self, hwnd):
        return self.kids[hwnd][1]

    def password_char(self, hwnd):
        return self.kids[hwnd][2]

    def title(self, hwnd):
        return self.kids[hwnd][3]

    def rect(self, hwnd):
        return self.kids[hwnd][4]

    def previous_sibling(self, hwnd):
        i = self.order.index(hwnd)
        return self.order[i - 1] if i else 0


def test_m7_a_classic_dialog_is_answered_by_the_window_manager():
    from voxling.win.uia import ES_PASSWORD, _classic_secrets

    w32 = FakeWindows({
        1: ("Static", 0, 0, "User name", (10, 10, 80, 20)),
        2: ("Edit", 0, 0, "", (100, 10, 200, 20)),
        3: ("Static", 0, 0, "Password", (10, 40, 80, 20)),
        4: ("Edit", ES_PASSWORD, 0, "", (100, 40, 200, 20)),  # a password box by its style
        5: ("Static", 0, 0, "Code PIN", (10, 70, 80, 20)),
        6: ("Edit", 0, 0, "", (100, 70, 200, 20)),  # a PIN box by its label (French)
        7: ("WindowsForms10.EDIT.app.0.1a", 0, ord("*"), "", (100, 100, 200, 20)),  # a password character
        8: ("Button", 0, 0, "OK", (100, 130, 80, 24)),
    })
    found = _classic_secrets(w32, 99)
    assert found is not None and found.ready and found.fields == 4
    assert found.rects == [(100, 40, 200, 20), (100, 70, 200, 20), (100, 100, 200, 20)]


@pytest.mark.parametrize("cls", ["Chrome_RenderWidgetHostHWND", "DirectUIHWND", "HwndWrapper[app;;]",
                                 "Windows.UI.Core.CoreWindow", "Qt5152QWindowIcon", "TEdit"])
def test_m7_anything_not_classic_goes_to_ui_automation(cls):
    from voxling.win.uia import _classic_secrets

    w32 = FakeWindows({1: ("Button", 0, 0, "OK", (0, 0, 10, 10)), 2: (cls, 0, 0, "", (0, 0, 10, 10))})
    assert _classic_secrets(w32, 99) is None
    assert _classic_secrets(FakeWindows({}), 99) is None  # nothing but the window itself: ask UI Automation
