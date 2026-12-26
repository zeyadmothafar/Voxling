"""Voxling's service on this PC, for the app's tests: no network, no real key.

``FakeService`` answers what the app asks Voxling's service, for one key, and keeps what it
was asked. ``refuse`` makes every call end with one of the service's codes. ``calls`` is everything the app does
with a Voxling key, one function each.
"""
from __future__ import annotations

import asyncio
import gc
import base64
import json
import socket
import threading
import time
from types import SimpleNamespace
from typing import Any

KEY = "vox_" + "Test0000" * 5  # the shape of a Voxling key; it opens nothing
PNG = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC")
PCM = bytes([0, 16]) * 16000  # one second at 16 kHz, loud enough not to be trimmed as silence
LIVE_PATH = "/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
STATUS = {"voxling_key_unknown": 401, "voxling_key_inactive": 403, "voxling_allowance_used": 402, "voxling_first_days": 402, "voxling_too_fast": 429,
          "voxling_too_many_live": 429, "voxling_too_large": 413, "voxling_not_offered": 400, "voxling_not_found": 404,
          "voxling_video": 400, "voxling_video_long": 400, "voxling_busy": 503}


class FakeService:
    def __init__(self) -> None:
        self.seen: list[tuple[str, str, str]] = []  # (method, path, key)
        self.refuse = ""  # a code: every paid call is refused with it
        self.opens_at = ""  # said with a refusal
        self.page: tuple[int, str, str] | None = None  # (status, body, where to): what something in between answers instead
        self.bodies: list[str] = []  # what was sent with each call, as text
        self.emails = 0  # how often the links were emailed
        self.close_with: tuple[int, str] | None = None  # how the next conversation is closed after its reply
        self.plan: dict[str, Any] = {"plan": "Plus", "used_percent": 25, "resets_on": "2027-01-25",
                                     "active": True, "can_manage": True, "by_kind": {"conversation": 0.2}}
        self.url = ""

    # -- running

    def __enter__(self) -> "FakeService":
        import uvicorn

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        self._server = uvicorn.Server(uvicorn.Config(self._app, log_level="critical", lifespan="off", interface="asgi3", ws="websockets-sansio"))
        self._thread = threading.Thread(target=lambda: self._server.run(sockets=[sock]), daemon=True)
        self._thread.start()
        until = time.monotonic() + 10
        while not self._server.started and time.monotonic() < until:
            time.sleep(0.01)
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._server.should_exit = True
        self._server.force_exit = True
        self._thread.join(5)

    # -- answering

    async def _app(self, scope: dict, receive: Any, send: Any) -> None:
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers") or []}
        key, path = headers.get("x-goog-api-key", ""), scope["path"]
        if scope["type"] == "websocket":
            self.seen.append(("LIVE", path, key))
            return await self._live(key, receive, send)
        self.seen.append((scope["method"], path, key))
        body = b""
        while True:
            part = await receive()
            body += part.get("body", b"")
            if not part.get("more_body"):
                break
        self.bodies.append(body.decode("utf-8", "replace"))
        if self.page is not None:
            status, text, to = self.page
            await send({"type": "http.response.start", "status": status,
                        "headers": [(b"content-type", b"text/html"), *([(b"location", to.encode())] if to else [])]})
            return await send({"type": "http.response.body", "body": text.encode()})
        status, answer, kind = self._answer(scope["method"], path, key, json.loads(body or b"{}"))
        data = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", kind.encode())]})
        await send({"type": "http.response.body", "body": b"" if scope["method"] == "HEAD" else data})

    def _refusal(self, code: str) -> tuple[int, Any, str]:
        when = {"opens_at": self.opens_at} if self.opens_at else {}
        return STATUS[code], {"error": {"code": code, "status": code.upper(), "message": "No.", **when}}, "application/json"

    def _answer(self, method: str, path: str, key: str, body: dict) -> tuple[int, Any, str]:
        js = "application/json"
        if key != KEY:
            return self._refusal("voxling_key_unknown")
        if path == "/v1/status":
            return 200, self.plan, js
        if path == "/v1/manage" and method == "POST":
            self.emails += 1
            return 200, {"sent": True}, js
        if method != "POST":
            return 200, {"models": []}, js
        if self.refuse:
            return self._refusal(self.refuse)
        usage = {"promptTokenCount": 100, "candidatesTokenCount": 10}
        if path.endswith(":streamGenerateContent"):
            chunk = {"candidates": [{"content": {"role": "model", "parts": [{"text": "It works."}]}, "finishReason": "STOP"}],
                     "usageMetadata": usage}
            return 200, f"data: {json.dumps(chunk)}\r\n\r\n".encode(), "text/event-stream"
        if path.endswith(":generateContent"):
            sound = {"inlineData": {"mimeType": "audio/L16;codec=pcm;rate=24000", "data": base64.b64encode(PCM).decode()}}
            part = sound if "tts" in path else {"text": "It works."}
            return 200, {"candidates": [{"content": {"parts": [part]}, "finishReason": "STOP"}], "usageMetadata": usage}, js
        if path == "/v1beta/decisions":
            return 200, {"answers": {k: {"type": "noul", "noul": 0.98} for k in body.get("questions", {})}}, js
        if path.endswith("/interactions"):
            steps = ([{"type": "model_output", "content": [{"type": "image", "mime_type": "image/png", "data": PNG}]}]
                     if "banana" in str(body.get("model"))
                     else [{"type": "function_call", "id": "1", "name": "finish", "arguments": {"success": True, "summary": "Done."}}])
            return 200, {"status": "completed", "steps": steps, "usage": {}}, js
        return self._refusal("voxling_not_found")

    async def _live(self, key: str, receive: Any, send: Any) -> None:
        await receive()
        if self.page is not None:
            status, text, to = self.page
            await send({"type": "websocket.http.response.start", "status": status,
                        "headers": [(b"content-type", b"text/html"), *([(b"location", to.encode())] if to else [])]})
            return await send({"type": "websocket.http.response.body", "body": text.encode()})
        code = "voxling_key_unknown" if key != KEY else self.refuse
        if code:
            status, answer, kind = self._refusal(code)
            await send({"type": "websocket.http.response.start", "status": status,
                        "headers": [(b"content-type", kind.encode())]})
            await send({"type": "websocket.http.response.body", "body": json.dumps(answer).encode()})
            return
        await send({"type": "websocket.accept"})

        async def tell(message: dict) -> None:
            await send({"type": "websocket.send", "bytes": json.dumps(message).encode()})

        while (event := await receive())["type"] == "websocket.receive":
            self.bodies.append(str(event.get("text") or event.get("bytes") or b""))
            message = json.loads(event.get("text") or event.get("bytes") or b"{}")
            if "setup" in message:
                await tell({"setupComplete": {}})
            elif "text" in message.get("realtimeInput", {}) or "clientContent" in message:
                await tell({"serverContent": {"outputTranscription": {"text": "It works."}}})
                await tell({"serverContent": {"turnComplete": True}})
                if self.close_with:
                    (code_, reason), self.close_with = self.close_with, None
                    await send({"type": "websocket.close", "code": code_, "reason": reason})
                    return


# --------------------------------------------------------------------------- everything the app asks for


async def typed_request(settings: Any, secrets: Any) -> Any:
    from voxling.brain.providers import fast_spec_for, make_provider
    from voxling.core.types import ChatMessage

    said = []
    for spec in dict.fromkeys((settings.provider, fast_spec_for(settings.provider, settings))):
        provider = make_provider(spec, settings, secrets)
        said.append("".join([t async for t in provider.stream([ChatMessage("user", "Hello")])]))
        await provider.aclose()
    assert all("works" in s for s in said), said


async def decision(settings: Any, secrets: Any) -> Any:
    from voxling.brain.decide import Question, decision_backend

    decider = decision_backend(settings, secrets)
    answers = await decider.ask(base64.b64decode(PNG), "A window", [Question("ok", "yes_no", "Is it done?")])
    assert answers["ok"].yes > 0.9


async def hearing(settings: Any, secrets: Any) -> Any:
    from voxling.voice.stt import make_stt

    assert "works" in await make_stt(settings.stt, settings, secrets).transcribe(PCM, 16000, "en")


async def speaking(settings: Any, secrets: Any) -> Any:
    from voxling.voice.tts import _cloud_synth, speech_engine

    engine, voice = speech_engine(settings, secrets)
    assert engine == "gemini"
    synth, _key = _cloud_synth(engine, voice, settings, secrets)
    try:
        assert (await asyncio.to_thread(synth.synth, "Hello")).pcm
    finally:
        synth.close()


async def picture(settings: Any, secrets: Any) -> Any:
    from voxling.skills import images

    provider = images._provider({}, SimpleNamespace(settings=settings, secrets=secrets))
    assert await images._request("a boat", "1:1", provider, secrets.get(provider)) == PNG


async def video(settings: Any, secrets: Any) -> Any:
    from voxling.skills import video as v

    text, _model, _usage = await v.summarize(v.parse_youtube("https://www.youtube.com/watch?v=dQw4w9WgXcQ"), secrets.get("gemini"))
    assert "works" in text


async def screen_step(settings: Any, secrets: Any) -> Any:
    from voxling.brain.computer_use import make_client

    worker = make_client(settings, secrets)
    turn = await worker.next("Press OK", [])
    assert turn.actions[0].name == "finish"
    await worker.aclose()


async def job_step(settings: Any, secrets: Any) -> Any:
    from voxling.brain.live.job_worker import GeminiWorkerModel

    model = GeminiWorkerModel(secrets.get("gemini"), settings.job_model)
    try:
        await model.warm()
        content, _usage = await model.next("Do the job.", [], [{"role": "user", "parts": [{"text": "Go"}]}])
        assert content["parts"]
    finally:
        await model.aclose()


async def conversation(settings: Any, secrets: Any) -> Any:
    from voxling.brain.live.engines import make_conversation_backend

    backend = make_conversation_backend(settings, secrets)
    await backend.connect("Be kind.", [])
    await backend.send_text("Hello")
    async for event in backend.events():
        if event.kind == "error":
            raise AssertionError(event)
        if event.kind == "transcript_out" and "works" in event.text:
            break
    await backend.close()


calls = {f.__name__: f for f in (typed_request, decision, hearing, speaking, picture, video, screen_step, job_step, conversation)}


def run(coro: Any, seconds: float = 20) -> Any:
    """Run one call in a loop of its own, and close the connections it kept for the next one. The app has one loop for
    good; here a connection left behind would outlive its loop, and Python 3.11 on Windows crashes on it at the end."""
    async def main() -> Any:
        loop = asyncio.get_running_loop()
        try:
            return await asyncio.wait_for(coro, seconds)
        finally:
            for left in [o for o in gc.get_objects() if issubclass(type(o), asyncio.Transport)]:
                if getattr(left, "_loop", None) is loop:
                    left.abort()
            await asyncio.sleep(0.01)

    return asyncio.run(main())
