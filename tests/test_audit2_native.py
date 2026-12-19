"""Regression tests for the second audit's findings in Windows input, hooks, window events, capture,
UI Automation and the voice pipeline. Everything native is faked: no real input, hooks, windows or
audio devices."""
from __future__ import annotations

import asyncio
import logging
import os
import queue
import subprocess
import sys
import threading
import time

import pytest

from voxling.core.config import Settings
from voxling.core.types import Display, InputBlocked, InputEvent
from voxling.voice import mic
from voxling.voice import stream as st
from voxling.voice import stt, tts
from voxling.win import capture, events, hooks
from voxling.win import input as inp
from voxling.win.input import KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, MOUSEEVENTF_LEFTUP, SendInputBackend
from voxling.win.uia import looks_secret

from tests.test_voice_stream import FakeSD
from tests.test_win_input import VIRTUAL, FakeClipboard, Recorder, _VK

F9 = 0x78


def _wait(pred, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.005)


# --------------------------------------------------------------------------- input: held keys (H22)


@pytest.fixture
def rec(monkeypatch) -> Recorder:
    r = Recorder()
    monkeypatch.setattr(inp, "_send_input", r)
    monkeypatch.setattr(inp, "_virtual_screen", lambda: VIRTUAL)
    monkeypatch.setattr(inp, "_scan_code", lambda vk: (vk + 1) & 0xFF)
    monkeypatch.setattr(inp, "_vk_for_char", lambda ch: None)
    monkeypatch.setattr(inp, "ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(inp, "_focused_password_box", lambda: False)
    return r


@pytest.fixture
def clip(monkeypatch) -> FakeClipboard:
    c = FakeClipboard()
    monkeypatch.setattr(inp, "_clipboard_get_text", c.get)
    monkeypatch.setattr(inp, "_clipboard_set_text", c.set)
    monkeypatch.setattr(inp, "_clipboard_seq", lambda: c.seq)
    return c


def test_a_key_up_windows_refused_stays_held_and_release_all_lets_go_of_it(rec):
    backend = SendInputBackend(text_pause_s=0.0)
    backend.post([InputEvent("key_down", key="shift"), InputEvent("mouse_down", x=1, y=1)])
    rec.accept = 0  # an elevated window took the focus: Windows drops our input
    with pytest.raises(InputBlocked):
        backend.post([InputEvent("key_up", key="shift")])
    with pytest.raises(InputBlocked):
        backend.post([InputEvent("mouse_up", button="left")])
    assert backend.held() == (("shift",), ("left",))  # still down as far as Windows knows
    rec.accept = None
    rec.calls.clear()
    backend.release_all()
    evs = rec.events
    assert evs[0]["flags"] == MOUSEEVENTF_LEFTUP
    assert (evs[1]["vk"], evs[1]["flags"]) == (_VK["shift"], KEYEVENTF_KEYUP)
    assert backend.held() == ((), ())


def test_release_all_does_not_wait_for_a_post_stuck_in_sendinput(rec, monkeypatch):
    stuck = threading.Event()
    go_on = threading.Event()
    real = rec.__call__

    def send(inputs):
        if not stuck.is_set():
            stuck.set()
            go_on.wait(5.0)  # SendInput hangs (a slow hook in another program)
        return real(inputs)

    monkeypatch.setattr(inp, "_send_input", send)
    backend = SendInputBackend(text_pause_s=0.0)
    worker = threading.Thread(
        target=backend.post, args=([InputEvent("key_down", key="shift"), InputEvent("key_down", key="a")],), daemon=True
    )
    worker.start()
    assert stuck.wait(2.0)
    t0 = time.monotonic()
    backend.release_all()  # what Esc twice calls: it must not hang behind the stuck post
    assert time.monotonic() - t0 < inp.RELEASE_WAIT_S + 0.5
    assert (_VK["shift"], KEYEVENTF_KEYUP) in [(e["vk"], e["flags"]) for e in rec.events]
    go_on.set()
    worker.join(2.0)
    assert not worker.is_alive()
    # The post stopped: "a" was never pressed, and Shift ends up released whichever release went in first.
    assert (_VK["a"], 0) not in [(e["vk"], e["flags"]) for e in rec.events]
    assert [e["flags"] for e in rec.events if e["vk"] == _VK["shift"]][-1] == KEYEVENTF_KEYUP
    assert backend.held() == ((), ())


def test_our_tag_is_different_in_every_run():
    code = "from voxling.win.input import OUR_TAG; print(OUR_TAG)"
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
    tags = {int(subprocess.check_output([sys.executable, "-c", code], env=env, timeout=60)) for _ in range(2)}
    assert len(tags) == 2  # a fixed number could be copied by another program
    assert all(0 < t < 2**32 for t in tags) and 0 < inp.OUR_TAG < 2**32


# --------------------------------------------------------------------------- input: paste (H6.3, Medium)


def test_paste_into_a_password_box_types_and_never_touches_the_clipboard(rec, clip, monkeypatch):
    monkeypatch.setattr(inp, "_focused_password_box", lambda: True)
    backend = SendInputBackend(text_pause_s=0.0, paste_restore_s=0.01)
    backend.post([InputEvent("paste", text="pw")])
    assert clip.sets == [] and clip.content == ("text", "the user's text")
    typed = [chr(e["scan"]) for e in rec.events if e["flags"] == KEYEVENTF_UNICODE]
    assert typed == ["p", "w"]


def test_clipboard_without_an_owner_window_is_not_emptied(monkeypatch):
    calls: list[str] = []

    class U:
        def CreateWindowExW(self, *a):
            return 0  # Windows would not make the window

        def __getattr__(self, name):
            def f(*a):
                calls.append(name)
                return 1
            return f

    monkeypatch.setattr(inp, "_clip", lambda: (U(), U()))
    assert inp._clipboard_set_text("secret") is None
    assert "EmptyClipboard" not in calls and "OpenClipboard" not in calls


def test_a_paste_from_another_thread_does_not_take_voxlings_text_for_the_users(rec, clip, monkeypatch):
    first_in = threading.Event()
    go_on = threading.Event()
    real = rec.__call__

    def send(inputs):
        if not first_in.is_set():
            first_in.set()
            go_on.wait(5.0)  # the first paste's Ctrl+V is still on its way
        return real(inputs)

    monkeypatch.setattr(inp, "_send_input", send)
    backend = SendInputBackend(text_pause_s=0.0, paste_restore_s=0.05)
    a = threading.Thread(target=backend.post, args=([InputEvent("paste", text="first")],), daemon=True)
    a.start()
    assert first_in.wait(2.0)
    b = threading.Thread(target=backend.post, args=([InputEvent("paste", text="second")],), daemon=True)
    b.start()
    _wait(lambda: "second" in clip.sets)
    go_on.set()
    a.join(2.0)
    b.join(2.0)
    _wait(lambda: clip.content == ("text", "the user's text"))
    time.sleep(0.15)
    assert clip.content == ("text", "the user's text")  # not "first"


# --------------------------------------------------------------------------- hooks (H23)


def _monitor(log: list[str], **kw) -> hooks.InputMonitor:
    return hooks.InputMonitor(
        on_escape_twice=lambda: log.append("escape_twice"),
        on_user_input=lambda kind: None,
        on_talk_down=lambda: log.append("talk_down"),
        on_talk_up=lambda: log.append("talk_up"),
        on_panel=lambda: log.append("panel"),
        **kw,
    )


class _KeysUp:
    """user32 for _resync: Windows says every key is up."""

    def GetAsyncKeyState(self, vk):
        return 0


def test_a_swallowed_trigger_whose_key_up_was_lost_is_resynced(monkeypatch):
    monkeypatch.setattr(hooks, "_inject", lambda inputs: len(inputs))
    log: list[str] = []
    m = _monitor(log, talk_hotkey="f9", panel_hotkey="")
    t = time.monotonic() - 10  # held, then a UAC prompt took the key-up and nothing repeated since
    assert m._core.key_event(F9, True, False, t) == (True, ("talk_down",))
    m._run_actions(("talk_down",))
    m._resync(_KeysUp())
    m._resync(_KeysUp())
    assert log == ["talk_down", "talk_up"]  # the microphone is not left recording
    # The next press is a new press, not taken for auto-repeat and kept from the app.
    assert m._core.key_event(F9, True, False, time.monotonic()) == (True, ("talk_down",))


def test_a_swallowed_trigger_that_keeps_repeating_is_not_dropped(monkeypatch):
    monkeypatch.setattr(hooks, "_inject", lambda inputs: len(inputs))
    log: list[str] = []
    m = _monitor(log, talk_hotkey="f9", panel_hotkey="")
    m._core.key_event(F9, True, False, time.monotonic())
    for _ in range(3):
        m._core.key_event(F9, True, False, time.monotonic())  # auto-repeat: really held
        m._resync(_KeysUp())  # a swallowed key may never show as down to Windows
    assert log == [] and m._core.chords.talk_active


def test_the_mask_key_is_pressed_off_the_hook_thread(monkeypatch):
    threads: list[str] = []
    done = threading.Event()

    def inject(inputs):
        threads.append(threading.current_thread().name)
        done.set()
        return len(inputs)

    monkeypatch.setattr(hooks, "_inject", inject)
    m = _monitor([])
    m._masker = hooks._Dispatcher("voxling-hooks-mask")
    try:
        m._run_actions(("mask",))  # as the keyboard hook would, on its own thread
        assert done.wait(2.0)
        assert threads == ["voxling-hooks-mask"]
    finally:
        m._masker.stop()


# --------------------------------------------------------------------------- window events (H24)


class _FakeWinEvents:
    """user32 and kernel32 for ChangeWatcher, with a thread start slow enough to race."""

    def __init__(self):
        self.queues: dict[int, queue.Queue] = {}
        self.hooks: list[tuple] = []
        self.unhooked: list[int] = []
        self.lock = threading.Lock()

    # kernel32
    def GetCurrentThreadId(self):
        time.sleep(0.2)  # the window in which a second start() used to start a second thread
        tid = threading.get_ident()
        self.queues.setdefault(tid, queue.Queue())
        return tid

    # user32
    def PeekMessageW(self, *a):
        return 0

    def SetWinEventHook(self, lo, hi, mod, proc, pid, tid, flags):
        with self.lock:
            self.hooks.append((lo, hi, pid, proc))
            return len(self.hooks)

    def UnhookWinEvent(self, h):
        with self.lock:
            self.unhooked.append(h)
        return 1

    def PostThreadMessageW(self, tid, msg, wparam, lparam):
        self.queues.setdefault(tid, queue.Queue()).put((msg, wparam))
        return 1

    def GetMessageW(self, pmsg, *a):
        msg, wparam = self.queues.setdefault(threading.get_ident(), queue.Queue()).get()
        if msg == events.WM_QUIT:
            return 0
        pmsg._obj.message = msg
        pmsg._obj.wParam = wparam
        return 1


def test_starting_the_change_watcher_twice_at_once_makes_one_thread(monkeypatch):
    fake = _FakeWinEvents()
    monkeypatch.setattr(events, "_api", lambda: (fake, fake))
    monkeypatch.setattr(events, "_WINEVENTPROC", lambda fn: fn)
    monkeypatch.setattr(events.sys, "platform", "win32")
    w = events.ChangeWatcher()
    results: list[bool] = []
    starters = [threading.Thread(target=lambda: results.append(w.start())) for _ in range(4)]
    for t in starters:
        t.start()
    for t in starters:
        t.join(5.0)
    try:
        assert results == [True] * 4
        alive = [t for t in threading.enumerate() if t.name == "voxling-winevents" and t.is_alive()]
        assert len(alive) == 1
        assert len(fake.hooks) == 1  # one foreground hook, one callback kept alive
    finally:
        w.stop()
    assert fake.unhooked == [1]


# --------------------------------------------------------------------------- capture (Medium, user log)


class _FakeImpl:
    def __init__(self):
        self._srcdc = 1234
        self.closed_with: list[object] = []


class _FakeSct:
    def __init__(self):
        self._impl = _FakeImpl()

    def close(self):
        self._impl.closed_with.append(self._impl._srcdc)


def test_sweeping_a_finished_threads_capture_does_not_release_its_screen_dc():
    cap = capture.ScreenCapture()
    dead = threading.Thread(target=lambda: None)
    dead.start()
    dead.join()
    sct = _FakeSct()
    cap._sessions[12345] = (dead, sct)
    cap._sweep()
    # ReleaseDC works only on the thread that got the DC; that thread is gone and Windows freed it.
    assert sct._impl.closed_with == [None] and cap._sessions == {}
    own = _FakeSct()
    capture.ScreenCapture._close_quietly(own)  # this thread's own session is released normally
    assert own._impl.closed_with == [1234]


def test_a_secure_desktop_logs_one_warning_not_one_per_frame(monkeypatch, caplog):
    cap = capture.ScreenCapture()
    works = [False]

    class Sct:
        def grab(self, region):
            if not works[0]:
                raise OSError("gdi32.BitBlt() failed")
            return type("Shot", (), {"raw": b"\0" * 16})()

    monkeypatch.setattr(cap, "_session", lambda: Sct())
    monkeypatch.setattr(cap, "_drop_session", lambda: None)
    display = Display(id=1, x=0, y=0, width=2, height=2)
    caplog.set_level(logging.INFO, logger="voxling.capture")
    errors = []
    for _ in range(3):
        with pytest.raises(capture.CaptureError) as err:
            cap._grab_raw(display)
        errors.append(err.value)
    assert all(isinstance(e, capture.ScreenUnavailable) for e in errors)
    assert [e.repeated for e in errors] == [False, True, True]  # callers can stay quiet after the first
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1 and warnings[0].exc_info is None
    works[0] = True
    assert cap._grab_raw(display) == b"\0" * 16
    assert "works again" in caplog.text


# --------------------------------------------------------------------------- UI Automation (H6.4)


@pytest.mark.parametrize("name, automation_id", [
    ("Password", ""), ("Confirm password", ""), ("PIN", ""), ("Enter your PIN code", ""),
    ("One-time code", ""), ("Verification code", ""), ("CVV", ""), ("Security code", ""),
    ("API key", ""), ("Client secret", ""), ("", "txtPassword"), ("", "PasswordBox"), ("", "apiKeyInput"),
])
def test_fields_that_hold_secrets_are_recognised(name, automation_id):
    assert looks_secret(name, automation_id)


@pytest.mark.parametrize("name, automation_id", [
    ("Search", "SearchBox"), ("Name", ""), ("Email address", "email"), ("Spinner", ""), ("Pinterest", ""),
    ("Message", "footprint"), ("Subject", ""), ("", ""), (None, None),
])
def test_ordinary_fields_are_not_taken_for_secrets(name, automation_id):
    assert not looks_secret(name, automation_id)


# --------------------------------------------------------------------------- audio (H25, Medium)


class _HangingStream:
    def __init__(self):
        self.release = threading.Event()
        self.closed = False

    def start(self):
        pass

    def abort(self):
        self.release.wait(5.0)  # a Bluetooth headset that stopped answering

    def stop(self):
        self.abort()

    def close(self):
        self.closed = True


def test_a_hung_device_does_not_block_every_other_stream():
    before = mic._pa_open
    s = mic.open_stream(_HangingStream)
    closer = threading.Thread(target=mic.close_stream, args=(s,), daemon=True)
    closer.start()
    time.sleep(0.05)
    try:
        assert mic._pa_lock.acquire(timeout=1.0), "the shared audio lock was held while closing"
        try:
            assert mic._pa_open == before + 1  # still counted: PortAudio is not restarted under it
            assert mic.refresh_devices() is False
        finally:
            mic._pa_lock.release()
    finally:
        s.release.set()
        closer.join(2.0)
    assert s.closed and mic._pa_open == before


def test_the_recorder_callback_never_raises_into_portaudio():
    rec = mic.MicRecorder(sd=FakeSD())
    rec._callback(object(), 10, None, None)  # not a buffer: must not raise
    rec._callback(object(), 10, None, None)


def test_mic_stream_stop_closes_the_device_before_start_can_run_again():
    sd = FakeSD()
    m = st.MicStream(sd=sd, watch_s=0)
    m.start(lambda c: None)
    held = []
    stream = sd.streams[-1]
    real_close = stream.close

    def close():
        out = []
        t = threading.Thread(target=lambda: out.append(m._api.acquire(blocking=False)))
        t.start()
        t.join()
        held.append(not out[0])
        if out[0]:
            m._api.release()
        real_close()

    stream.close = close
    m.stop()
    assert held == [True]  # start() from another thread waits until the old stream is closed


def test_speaker_never_logs_while_the_audio_thread_waits_on_its_lock(monkeypatch):
    sd = FakeSD()
    sp = st.SpeakerStream(sd=sd, max_seconds=0.01)
    sp.start()
    seen = []
    monkeypatch.setattr(st.log, "warning", lambda *a, **k: seen.append(sp._q_lock.locked()))
    try:
        sp.play(b"\1\0" * 24000)  # far more than fits
        assert seen == [False]
    finally:
        sp.stop()


def test_a_lost_microphone_is_found_again_while_the_speaker_plays(monkeypatch):
    base = mic._pa_open
    sd = FakeSD()
    sp = st.SpeakerStream(sd=sd)
    sp.start()
    old_out = sd.streams[-1]
    sp.play(b"\1\0" * 2400)
    queued = sp.pending_ms()
    rescanned = [False]

    def refresh():
        if mic._pa_open != base:  # PortAudio cannot restart with a stream open
            return False
        rescanned[0] = True
        return True

    monkeypatch.setattr(st, "refresh_devices", refresh)
    m = st.MicStream(sd=sd, watch_s=0)
    m._may_refresh = True
    m.start(lambda c: None)
    try:
        sd.accept_in = lambda rate, ch: rescanned[0]  # the old device list no longer works
        sd.streams[-1].active = False  # headset unplugged
        assert m._check() is True and m.running
        assert rescanned[0]
        assert old_out.closed and sp._stream is not None and sp._stream is not old_out
        assert sp.pending_ms() == queued  # what it was saying is kept
    finally:
        m.stop()
        sp.stop()
    assert mic._pa_open == base


# --------------------------------------------------------------------------- speech (H26, Medium)


class _Op:
    def __init__(self, status, results=None, wait=True):
        self.status = status
        self._results = results
        self.cancelled = False
        if wait:
            self.wait = lambda timeout: None

    def get_results(self):
        return self._results

    def cancel(self):
        self.cancelled = True


class _Stream:
    size = 10
    closed = False

    def get_input_stream_at(self, pos):
        return self

    def close(self):
        self.closed = True


def _synth(load_op):
    s = tts.WinRTSynth()
    stream = _Stream()

    class Reader:
        def __init__(self, _input):
            self.read = False

        def load_async(self, size):
            return load_op

        def read_bytes(self, buf):
            raise AssertionError("read past what was loaded")

        def close(self):
            pass

    class Syn:
        def synthesize_text_to_stream_async(self, text):
            return _Op("done", stream)

    s._syn, s._reader, s._completed, s._started = Syn(), Reader, "done", "started"
    return s, stream


def test_winrt_synth_checks_the_read_before_using_it():
    s, stream = _synth(_Op("done", 4))  # only 4 of the 10 bytes arrived
    with pytest.raises(RuntimeError):
        s._render("Hello")
    assert stream.closed


def test_winrt_synth_works_without_wait_and_cancels_a_stuck_read(monkeypatch):
    monkeypatch.setattr(tts, "SYNTH_TIMEOUT_S", 0.05)
    load = _Op("started", wait=False)  # an older winrt-runtime has no wait()
    s, _stream = _synth(load)
    with pytest.raises(RuntimeError):
        s._render("Hello")
    assert load.cancelled


def test_winrt_synth_close_releases_the_engine():
    s = tts.WinRTSynth()
    closed = []
    s._syn = type("Syn", (), {"close": lambda self: closed.append(True)})()
    s.close()
    s.close()
    assert closed == [True] and s._syn is None


class _SlowSynth:
    name = "slow"

    def __init__(self):
        self.go = threading.Event()
        self.entered = threading.Event()
        self.closed_on: list[str] = []

    def synth(self, text):
        self.entered.set()
        self.go.wait(5.0)
        return tts.Audio(b"", 16000, 1)

    def close(self):
        self.closed_on.append(threading.current_thread().name)


class _Player:
    def play(self, pcm, rate, channels, cancelled):
        return True

    def halt(self):
        pass

    def close(self):
        pass


def test_speech_queue_is_capped_and_voices_are_closed_by_their_own_thread():
    synth = _SlowSynth()
    engine = tts.QueuedTTS([synth], _Player())
    try:
        long = " ".join(["word"] * 40)
        engine.speak(" ".join(f"Sentence {i} {long}." for i in range(tts.MAX_QUEUED + 50)))
        assert synth.entered.wait(2.0)
        assert tts.MAX_QUEUED - 2 <= len(engine._texts) <= tts.MAX_QUEUED
    finally:
        engine.close()  # the synth thread is still in its slow request
    assert synth.closed_on == []  # not pulled out from under it
    synth.go.set()
    _wait(lambda: synth.closed_on == ["voxling-tts-synth"])


class _Keys:
    def __init__(self, **keys):
        self.keys = keys

    def get(self, name):
        return self.keys.get(name)


def test_openai_voice_over_plain_http_to_another_machine_is_refused():
    settings = Settings(tts="openai:nova", base_urls={"openai": "http://192.168.1.20/v1"})
    engine = tts.make_tts(settings, _Keys(openai="sk-test"), player=_Player(), synth=_SlowSynth(), sapi=object())
    try:
        assert engine.name == "windows" and not any(isinstance(s, tts.OpenAISynth) for s in engine._synths)
    finally:
        engine._synths[0].go.set()
        engine.close()


@pytest.mark.parametrize("vendor, url, usable", [
    ("openai-compatible", "http://192.168.1.20:8000/v1", False),
    ("openai-compatible", "http://127.0.0.1:8000/v1", True),
    ("openai", "http://example.com/v1", False),
    ("openai", "https://example.com/v1", True),
])
def test_speech_to_text_refuses_plain_http_to_another_machine(vendor, url, usable, monkeypatch):
    monkeypatch.delenv("VOXLING_ALLOW_CLEARTEXT", raising=False)
    settings = Settings(stt=f"{vendor}:whisper-1", base_urls={vendor: url})
    ok, message = stt.stt_status(settings, _Keys(openai="sk-test", **{"openai-compatible": ""}))
    assert ok is usable, message
    assert (stt.make_stt(settings.stt, settings, _Keys(openai="sk-test")) is not None) is usable


def test_cancelling_local_transcription_stops_the_decoding():
    consumed = []

    class Seg:
        text = " word"

    class Model:
        def transcribe(self, audio, **kw):
            def segments():
                for _ in range(200):
                    consumed.append(1)
                    time.sleep(0.01)
                    yield Seg()
            return segments(), None

    whisper = stt.LocalWhisper("tiny")
    whisper._model, whisper.device = Model(), "cpu"
    pcm = b"\1\0" * 16000

    async def run():
        task = asyncio.ensure_future(whisper.transcribe(pcm, 16000))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    _wait(lambda: not whisper._lock.locked())  # the model is free for the next request
    assert len(consumed) < 100
