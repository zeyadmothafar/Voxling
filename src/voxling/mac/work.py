"""One cancellable operation at a time, always outside the Qt event loop."""
from __future__ import annotations

import asyncio
import threading

from PySide6.QtCore import QThread, Signal

from ..brain.stall import run_blocking
from ..core.redact import remember_secret, scrub
from ..core.text import N_, fmt
from ..core.types import Display, Frame, ProviderError
from .capture import CaptureError, MacCapture
from .guide import GUIDANCE_PROVIDERS, ask
from .live import CAPTURE_S, LIVE_PROVIDERS


class Request(QThread):
    update = Signal(str, str)
    answer = Signal(object)

    def __init__(
        self,
        key: str,
        question: str | None,
        display: Display | None,
        language: str,
        *,
        provider: str = "gemini",
        dialect: str = "match",
        context: str = "",
        attachment: Frame | None = None,
    ):
        super().__init__()
        self._key = key
        self._question = question  # None starts a live session
        self._display = display
        self._language = language
        self._provider = provider
        self._dialect = dialect
        self._context = context if question is not None else ""
        self._attachment = attachment
        vendors = LIVE_PROVIDERS if question is None else GUIDANCE_PROVIDERS
        self._service = vendors.get(provider, "the selected provider")
        self._lock = threading.Lock()
        self._cancel = None
        self.stopped = False

    def stop(self):
        with self._lock:
            self.stopped = True
            if self._cancel is not None:
                try:
                    self._cancel()
                except RuntimeError:
                    pass  # the loop already closed between completion and this click
                self._cancel = None

    def run(self):
        remember_secret(self._key)
        try:
            asyncio.run(self._request())
        except asyncio.CancelledError:
            pass
        except (ProviderError, CaptureError) as error:
            message = scrub(str(error))
            key = self._key.strip()
            if key:
                message = message.replace(key, "[redacted]")
            self.update.emit("error", message)
        except TimeoutError:
            self.update.emit("error", fmt("{service} took too long to respond. Please try again.", service=self._service))
        except Exception:
            # Never display raw SDK errors, which may include request data.
            self.update.emit("error", fmt("The request failed. Check your connection and API key for {service}.", service=self._service))
        finally:
            with self._lock:
                self._cancel = None
                self._key = ""
                self._context = ""
                self._attachment = None
                self._question = None

    async def _request(self):
        if self._attachment is not None:
            if self._question is None:
                raise ProviderError(N_("Attach images to a typed question."))
            if self._display is not None:
                raise ProviderError(N_("Choose either screen sharing or an attached image for this question."))
        loop, task = asyncio.get_running_loop(), asyncio.current_task()
        capture = None
        if self._display is not None:
            backend = MacCapture()

            def capture():
                if self.stopped:
                    return None
                return backend.grab(self._display, max_edge=1280)

        if self._question is None:
            from .live import LiveGuide
            guide = LiveGuide(
                key=self._key, on_event=self.update.emit, capture=capture,
                language=self._language, dialect=self._dialect, provider=self._provider,
            )
            with self._lock:
                if self.stopped:
                    return
                self._cancel = guide.stop
            await guide.run()
        else:
            with self._lock:
                if self.stopped:
                    return
                self._cancel = lambda: loop.call_soon_threadsafe(task.cancel)
            try:
                frame = await run_blocking(capture, limit_s=CAPTURE_S, name="mac-guide-screen") if capture else None
            except TimeoutError:
                raise CaptureError(N_("Capturing the shared screen took too long. Please try again.")) from None
            if self.stopped:
                return
            result = await ask(
                self._key, self._question, frame,
                provider=self._provider, language=self._language, context=self._context,
                attachment=self._attachment,
            )
            if not self.stopped:
                self.answer.emit(result)
