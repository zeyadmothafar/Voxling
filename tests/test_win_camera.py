"""The webcam source, against a fake ``cv2`` (the real camera is never touched)."""
from __future__ import annotations

import asyncio
import gc
import io
import sys
import types

import numpy as np
import pytest
from PIL import Image

from voxling.core.types import Frame
from voxling.win import camera
from voxling.win.camera import CameraError, CameraSource

MSMF, DSHOW = 1400, 700


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def img(value, w=1280, h=720, bgr=None):
    a = np.empty((h, w, 3), dtype=np.uint8)
    a[:] = bgr if bgr is not None else value
    return a


class FakeCapture:
    """A camera: ``frames`` is a list of ``(seconds the grab takes, image or None)``; after them it fails."""

    def __init__(self, clock: Clock, opened: bool = True, frames=(), repeat=None, raise_on=()) -> None:
        self.clock = clock
        self.opened = opened
        self.frames = list(frames)
        self.repeat = repeat  # served forever (each grab takes 1/30 s) once ``frames`` is used up
        self.raise_on = set(raise_on)
        self.current = None
        self.released = 0
        self.props: dict[int, float] = {}
        self.grabs = 0

    def isOpened(self):
        return self.opened and not self.released

    def set(self, prop, value):
        if "set" in self.raise_on:
            raise RuntimeError("cv2.error: set")
        self.props[prop] = value
        return True

    def grab(self):
        if "grab" in self.raise_on:
            raise RuntimeError("cv2.error: grab")
        self.grabs += 1
        if self.frames:
            delay, image = self.frames.pop(0)
        elif self.repeat is not None:
            delay, image = 1 / 30, self.repeat
        else:
            delay, image = 1 / 30, None
        self.clock.now += delay
        self.current = image
        return image is not None

    def retrieve(self):
        return (self.current is not None), self.current

    def read(self):
        ok = self.grab()
        return self.retrieve() if ok else (False, None)

    def release(self):
        self.released += 1


@pytest.fixture
def clock(monkeypatch):
    c = Clock()

    def pause(seconds):
        c.now += seconds

    monkeypatch.setattr(camera, "_pause", pause)
    return c


@pytest.fixture
def fake(monkeypatch, clock):
    """Installs a fake cv2; ``fake.cams[(index, api)]`` is the capture each open returns (else: not opened)."""
    mod = types.ModuleType("cv2")
    mod.CAP_MSMF, mod.CAP_DSHOW = MSMF, DSHOW
    mod.CAP_PROP_FRAME_WIDTH, mod.CAP_PROP_FRAME_HEIGHT, mod.CAP_PROP_BUFFERSIZE = 3, 4, 38
    mod.cams = {}
    mod.made = []

    def video_capture(index, api):
        cap = mod.cams.get((index, api)) or FakeCapture(clock, opened=False)
        mod.made.append(cap)
        return cap

    mod.VideoCapture = video_capture
    mod.videoio_registry = types.SimpleNamespace(enumerateDevices=lambda api=0: ())
    monkeypatch.setitem(sys.modules, "cv2", mod)
    monkeypatch.setattr(camera, "_mf_cameras", lambda timeout=2.0: ["Front camera"])
    monkeypatch.setattr(camera, "_privacy_blocked", lambda: False)
    return mod


def decode(frame: Frame) -> Image.Image:
    im = Image.open(io.BytesIO(frame.jpeg))
    im.load()
    return im


def test_frames_are_scaled_and_jpeg_encoded(fake, clock):
    blue = img(0, 1920, 1080, bgr=(255, 0, 0))  # BGR: pure blue
    fake.cams[(0, MSMF)] = cap = FakeCapture(clock, repeat=blue)
    src = CameraSource(0, max_edge=640, quality=80, clock=clock)
    src.open()
    assert cap.props == {3: 1280, 4: 720, 38: 1}
    first = src.grab()
    second = src.grab()
    src.close()

    assert isinstance(first, Frame)
    assert (first.width, first.height) == (640, 360)
    assert first.region == (0, 0, 1920, 1080) and first.display_id == 0
    assert len(first.thumb) == Frame.THUMB_W * Frame.THUMB_H
    assert second.seq == first.seq + 1
    im = decode(first)
    assert im.format == "JPEG" and im.size == (640, 360)
    r, g, b = im.convert("RGB").getpixel((320, 180))
    assert b > 200 and r < 50 and g < 50  # channels swapped from BGR correctly


def test_small_frames_are_not_enlarged(fake, clock):
    fake.cams[(0, MSMF)] = FakeCapture(clock, repeat=img(128, 320, 240))
    with CameraSource(0, max_edge=1280, clock=clock) as src:
        frame = src.grab()
    assert (frame.width, frame.height) == (320, 240)


def test_stale_buffered_frames_are_skipped(fake, clock):
    cap = FakeCapture(clock, frames=[(1 / 30, img(200))])  # the warm-up frame
    fake.cams[(0, MSMF)] = cap
    src = CameraSource(0, clock=clock)
    src.open()
    src.grab()  # served by the warm-up frame
    clock.now += 5  # later: the camera has buffered old pictures meanwhile
    cap.frames = [(0.0, img(40)), (0.0, img(40)), (0.0, img(40)), (1 / 30, img(220)), (1 / 30, img(90))]
    frame = src.grab()
    src.close()
    mean = np.asarray(decode(frame).convert("L")).mean()
    assert abs(mean - 220) < 5  # the first frame the camera had to wait for, not a buffered one
    assert len(cap.frames) == 1  # the newer frame after it was left for the next grab


def test_a_stale_warm_up_frame_is_not_reused(fake, clock):
    cap = FakeCapture(clock, frames=[(1 / 30, img(200))], repeat=img(60))
    fake.cams[(0, MSMF)] = cap
    src = CameraSource(0, clock=clock)
    src.open()
    clock.now += 10  # the first grab comes much later
    frame = src.grab()
    src.close()
    assert abs(np.asarray(decode(frame).convert("L")).mean() - 60) < 5


def test_dark_warm_up_frames_are_skipped(fake, clock):
    dark = [(1 / 30, img(0)) for _ in range(10)]
    cap = FakeCapture(clock, frames=[(0.5, None)] + dark + [(1 / 30, img(150))], repeat=img(150))
    fake.cams[(0, MSMF)] = cap
    src = CameraSource(0, clock=clock)
    src.open()
    frame = src.grab()
    src.close()
    assert abs(np.asarray(decode(frame).convert("L")).mean() - 150) < 5


def test_a_dark_room_is_accepted_after_the_warm_up(fake, clock):
    cap = FakeCapture(clock, repeat=img(3))  # always dark: a dark room or a closed shutter
    fake.cams[(0, MSMF)] = cap
    src = CameraSource(0, clock=clock, warmup=1.5)
    start = clock.now
    src.open()
    assert src.is_open
    assert clock.now - start < 1.6 + 1 / 30
    assert cap.grabs <= 50
    src.close()


def test_falls_back_to_directshow(fake, clock):
    fake.cams[(0, MSMF)] = msmf = FakeCapture(clock, opened=True)  # opens, but never sends a picture
    fake.cams[(0, DSHOW)] = dshow = FakeCapture(clock, repeat=img(120))
    src = CameraSource(0, clock=clock)
    src.open()
    assert msmf.released == 1
    assert src._backend == DSHOW
    src.close()
    assert dshow.released == 1


def test_busy_or_blocked_when_no_backend_opens(fake, clock):
    src = CameraSource(0, clock=clock)
    with pytest.raises(CameraError) as e:
        src.open()
    assert e.value.message == camera.BUSY_OR_BLOCKED
    assert "another app" in str(e.value).lower() and "Let desktop apps access your camera" in str(e.value)
    assert [c.released for c in fake.made] == [1, 1]  # both attempts let the device go
    assert not src.is_open


def test_privacy_block_is_named_when_windows_denies_the_camera(fake, clock, monkeypatch):
    monkeypatch.setattr(camera, "_privacy_blocked", lambda: True)
    with pytest.raises(CameraError) as e:
        CameraSource(0, clock=clock).open()
    assert e.value.message == camera.BLOCKED
    assert "Privacy & security > Camera" in str(e.value)


def test_no_camera(fake, clock, monkeypatch):
    monkeypatch.setattr(camera, "_mf_cameras", lambda timeout=2.0: [])
    with pytest.raises(CameraError) as e:
        CameraSource(0, clock=clock).open()
    assert e.value.message == camera.NO_CAMERA
    assert fake.made == []


def test_a_camera_that_is_not_there(fake, clock):
    with pytest.raises(CameraError) as e:
        CameraSource(3, clock=clock).open()
    assert e.value.message == camera.CAMERA_MISSING
    assert fake.made == []


def test_without_opencv(monkeypatch, clock):
    monkeypatch.setitem(sys.modules, "cv2", None)  # import cv2 -> ImportError
    with pytest.raises(CameraError) as e:
        CameraSource(0, clock=clock).open()
    assert e.value.message == camera.NO_OPENCV


def test_open_releases_the_device_when_setting_up_fails(fake, clock):
    fake.cams[(0, MSMF)] = cap = FakeCapture(clock, repeat=img(100), raise_on={"grab"})
    with pytest.raises(CameraError):
        CameraSource(0, clock=clock).open()
    assert cap.released == 1


def test_a_lost_camera_is_released(fake, clock):
    cap = FakeCapture(clock, frames=[(1 / 30, img(100))])  # one frame, then nothing
    fake.cams[(0, MSMF)] = cap
    src = CameraSource(0, clock=clock)
    src.open()
    clock.now += 5
    with pytest.raises(CameraError) as e:
        src.grab()
    assert e.value.message == camera.LOST
    assert cap.released == 1 and not src.is_open
    src.close()
    assert cap.released == 1


def test_close_releases_after_an_error_mid_way(fake, clock):
    cap = FakeCapture(clock, repeat=img(100))
    fake.cams[(0, MSMF)] = cap
    src = CameraSource(0, clock=clock)
    src.open()
    clock.now += 5
    cap.raise_on.add("grab")  # OpenCV throws while reading
    with pytest.raises(CameraError):
        src.grab()
    src.close()
    src.close()
    assert cap.released == 1


def test_close_is_idempotent_and_grab_after_close_is_clear(fake, clock):
    fake.cams[(0, MSMF)] = cap = FakeCapture(clock, repeat=img(100))
    src = CameraSource(0, clock=clock)
    with pytest.raises(CameraError) as e:
        src.grab()  # not opened yet
    assert e.value.message == camera.CAMERA_OFF
    src.close()  # closing a camera that was never on
    src.open()
    src.open()  # already on: nothing happens
    src.close()
    src.close()
    assert cap.released == 1
    with pytest.raises(CameraError) as e:
        src.grab()
    assert e.value.message == camera.CAMERA_OFF


def test_dropping_the_source_turns_the_camera_off(fake, clock):
    fake.cams[(0, MSMF)] = cap = FakeCapture(clock, repeat=img(100))
    src = CameraSource(0, clock=clock)
    src.open()
    del src
    gc.collect()
    assert cap.released == 1


def test_usable_from_asyncio(fake, clock):
    fake.cams[(0, MSMF)] = cap = FakeCapture(clock, repeat=img(100))

    async def run():
        src = CameraSource(0, max_edge=320, clock=clock)
        await asyncio.to_thread(src.open)
        try:
            return await asyncio.to_thread(src.grab)
        finally:
            await asyncio.to_thread(src.close)

    frame = asyncio.run(run())
    assert frame.width == 320 and cap.released == 1


def test_list_cameras_from_windows(monkeypatch):
    monkeypatch.setattr(camera, "_mf_cameras", lambda timeout=2.0: ["Integrated Camera", "", "Integrated Camera"])
    assert camera.list_cameras() == [(0, "Integrated Camera"), (1, "Camera 2"), (2, "Integrated Camera (2)")]


def test_list_cameras_without_windows_names_probes_and_releases(fake, clock, monkeypatch):
    monkeypatch.setattr(camera, "_mf_cameras", lambda timeout=2.0: None)
    fake.cams[(0, DSHOW)] = a = FakeCapture(clock)
    fake.cams[(1, DSHOW)] = b = FakeCapture(clock)
    assert camera.list_cameras() == [(0, "Camera 1"), (1, "Camera 2")]
    assert a.released == 1 and b.released == 1
    assert all(c.released == 1 for c in fake.made)


def test_list_cameras_uses_opencv_names_when_it_has_them(fake, monkeypatch):
    monkeypatch.setattr(camera, "_mf_cameras", lambda timeout=2.0: None)
    fake.videoio_registry = types.SimpleNamespace(
        enumerateDevices=lambda api=0: (types.SimpleNamespace(cam_name="USB Cam", cam_idx=0, backend=api),))
    assert camera.list_cameras() == [(0, "USB Cam")]
    assert fake.made == []


def test_messages_are_plain_sentences():
    for message in (camera.NO_OPENCV, camera.NO_CAMERA, camera.CAMERA_MISSING, camera.BLOCKED,
                    camera.BUSY_OR_BLOCKED, camera.LOST, camera.CAMERA_OFF):
        assert message.endswith(".") and message[0].isupper()


def test_close_from_another_thread_stops_an_open(fake, clock):
    import threading

    src = CameraSource(0, clock=clock)
    closer = threading.Thread(target=src.close)

    class Slow(FakeCapture):
        def grab(self):
            if not closer.is_alive() and self.grabs == 2:
                closer.start()  # waits for the lock, but the close is already requested
                closer.join(0.2)
            return super().grab()

    fake.cams[(0, MSMF)] = cap = Slow(clock, repeat=img(0))  # dark: the warm-up keeps reading
    with pytest.raises(CameraError) as e:
        src.open()
    closer.join(5)
    assert e.value.message == camera.CAMERA_OFF
    assert cap.released == 1 and not src.is_open
    assert len(fake.made) == 1  # it did not go on to DirectShow
