from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from queue import SimpleQueue
from types import SimpleNamespace

import pytest

from voxling.mac.permissions import microphone_status, request_microphone


@pytest.fixture
def foundation(monkeypatch):
    native = SimpleNamespace(
        AVAuthorizationStatusNotDetermined=0,
        AVAuthorizationStatusRestricted=1,
        AVAuthorizationStatusDenied=2,
        AVAuthorizationStatusAuthorized=3,
        AVMediaTypeAudio="audio",
        AVCaptureDevice=SimpleNamespace(),
    )
    monkeypatch.setitem(sys.modules, "AVFoundation", native)
    return native


@pytest.fixture
def main_loop(monkeypatch):
    queue = SimpleQueue()
    helper = SimpleNamespace(callAfter=lambda callback, *args: queue.put((callback, args)))
    monkeypatch.setitem(sys.modules, "PyObjCTools", SimpleNamespace(AppHelper=helper))
    monkeypatch.setitem(sys.modules, "PyObjCTools.AppHelper", helper)
    return queue


@pytest.mark.parametrize("status, expected", [(0, "unknown"), (1, "restricted"), (2, "denied"), (3, "allowed"), (99, "unknown")])
def test_microphone_status_uses_avfoundation_audio(foundation, status, expected):
    def authorization(media_type):
        assert media_type == foundation.AVMediaTypeAudio
        return status

    foundation.AVCaptureDevice.authorizationStatusForMediaType_ = authorization
    assert microphone_status() == expected


@pytest.mark.parametrize("granted", [True, False])
def test_request_and_callback_run_on_main_thread(foundation, main_loop, granted):
    handlers = []
    results = []
    main_thread = threading.main_thread()

    def native_request(media_type, completed):
        assert media_type == foundation.AVMediaTypeAudio
        assert threading.current_thread() is main_thread
        handlers.append(completed)

    def receive(result):
        assert threading.current_thread() is main_thread
        results.append(result)

    foundation.AVCaptureDevice.requestAccessForMediaType_completionHandler_ = native_request
    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(request_microphone, receive).result(timeout=2)
        assert handlers == results == []
        callback, args = main_loop.get_nowait()
        callback(*args)
        assert len(handlers) == 1 and results == []
        executor.submit(handlers[0], granted).result(timeout=2)
        assert results == []
    callback, args = main_loop.get_nowait()
    callback(*args)
    assert results == [granted]


def test_unavailable_avfoundation_returns_unknown_and_completes(monkeypatch, main_loop):
    monkeypatch.setitem(sys.modules, "AVFoundation", None)
    results = []
    assert microphone_status() == "unknown"
    request_microphone(results.append)
    assert results == []
    callback, args = main_loop.get_nowait()
    callback(*args)
    callback, args = main_loop.get_nowait()
    callback(*args)
    assert results == [False]
