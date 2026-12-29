"""One cancellable operation at a time, always outside the Qt event loop."""
from __future__ import annotations

import asyncio
import logging
import threading

from PySide6.QtCore import QThread, Signal

from ..brain.stall import run_blocking
from ..core.redact import remember_secret, scrub
from ..core.text import N_, fmt
from ..core.types import Display, Frame, ProviderError
from .capture import CaptureError, MacCapture
from .guide import GUIDANCE_PROVIDERS, ask
from .live import CAPTURE_S, LIVE_PROVIDERS
from .logs import Plain, codes

log = logging.getLogger("voxling.mac.work")


class Request(QThread):
    update = Signal(str, str)
    answer = Signal(object)
    called = Signal(str, str, object)  # a tool call: (its id, the tool, the arguments)
    dropped = Signal(object)  # the ids of calls the service no longer wants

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
        past=(),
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
        self._past = tuple(past)
        self._guide = self._loop = None
        self._results: dict[str, asyncio.Future] = {}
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

    # The window's answers to tool calls. Safe after the request is over: they go nowhere then.

    def answer_call(self, call_id: str, name: str, result: dict) -> None:
        if self._guide is not None:
            self._guide.answer_call(call_id, name, result)
        elif self._loop is not None:
            try:
                self._loop.call_soon_threadsafe(self._result, call_id, result)
            except RuntimeError:
                pass

    def tell(self, result: dict, how: str = "") -> None:
        if self._guide is not None:
            self._guide.tell(result, how)

    def wait_for_user(self, waits: bool, question: int = 0) -> None:
        if self._guide is not None:
            self._guide.wait_for_user(waits, question)

    def _result(self, call_id: str, result: dict) -> None:
        future = self._results.pop(call_id, None)
        if future is not None and not future.done():
            future.set_result(result)

    async def _use(self, call_id: str, name: str, args: dict) -> dict:
        future = self._results[call_id] = asyncio.get_running_loop().create_future()
        self.called.emit(call_id, name, args)
        return await future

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
            log.warning("the request failed: %s", Plain(f"{type(error).__name__} {codes(message)}"))
            self.update.emit("error", message)
        except TimeoutError:
            log.warning("no answer in time")
            self.update.emit("error", fmt("{service} took too long to respond. Please try again.", service=self._service))
        except Exception:
            # Never display raw SDK errors, which may include request data.
            log.warning("the request failed", exc_info=True)
            self.update.emit("error", fmt("The request failed. Check your connection and API key for {service}.", service=self._service))
        finally:
            with self._lock:
                self._cancel = None
                self._key = ""
                self._context = ""
                self._attachment = None
                self._question = None
                self._past = ()

    async def _request(self):
        if self._attachment is not None:
            if self._question is None:
                raise ProviderError(N_("Attach images to a typed question."))
            if self._display is not None:
                raise ProviderError(N_("Choose either screen sharing or an attached image for this question."))
        loop, task = asyncio.get_running_loop(), asyncio.current_task()
        self._loop = loop
        capture = None
        if self._display is not None:
            backend = MacCapture()

            def capture():
                if self.stopped:
                    return None
                return backend.grab(self._display, max_edge=1280)

        if self._question is None:
            from .live import LiveGuide
            guide = self._guide = LiveGuide(
                key=self._key, on_event=self.update.emit, capture=capture,
                language=self._language, dialect=self._dialect, provider=self._provider,
                on_call=self.called.emit, on_cancel=self.dropped.emit,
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
                attachment=self._attachment, past=self._past, use=self._use,
            )
            if not self.stopped:
                self.answer.emit(result)
