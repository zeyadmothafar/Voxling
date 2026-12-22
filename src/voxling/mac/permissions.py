"""Check and request macOS microphone access through AVFoundation."""
from __future__ import annotations

from collections.abc import Callable
from typing import Literal

MicrophoneStatus = Literal["allowed", "denied", "restricted", "unknown"]


def microphone_status() -> MicrophoneStatus:
    """Return the current authorization state without prompting or opening the mic."""
    try:
        import AVFoundation as av

        status = av.AVCaptureDevice.authorizationStatusForMediaType_(av.AVMediaTypeAudio)
        states: dict[int, MicrophoneStatus] = {
            av.AVAuthorizationStatusAuthorized: "allowed",
            av.AVAuthorizationStatusDenied: "denied",
            av.AVAuthorizationStatusRestricted: "restricted",
        }
        return states.get(status, "unknown")
    except Exception:
        return "unknown"


def request_microphone(callback: Callable[[bool], None]) -> None:
    """Schedule the request and its callback on the macOS main run loop."""
    try:
        from PyObjCTools.AppHelper import callAfter
    except ImportError:
        callback(False)
        return

    def request() -> None:
        try:
            import AVFoundation as av

            def completed(granted: bool) -> None:
                callAfter(callback, bool(granted))

            av.AVCaptureDevice.requestAccessForMediaType_completionHandler_(av.AVMediaTypeAudio, completed)
        except Exception:
            callAfter(callback, False)

    callAfter(request)
