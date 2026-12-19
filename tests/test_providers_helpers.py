"""Shared helpers for the provider tests. No network, no real keys."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Callable

import httpx

from voxling.core.types import ChatMessage

JPEG = b"\xff\xd8\xff\xe0fake-jpeg-bytes\xff\xd9"
KEY = "sk-test-SECRET-0123456789"

MESSAGES = [
    ChatMessage(role="system", text="SYSTEM PROMPT"),
    ChatMessage(role="user", text="Request: open notepad", images=[JPEG]),
]


def run(coro):
    return asyncio.run(coro)


def sse(*events: Any, done: bool = False, named: bool = False) -> bytes:
    """Encode events as server-sent events. Dicts are JSON-encoded."""
    out = []
    for ev in events:
        data = ev if isinstance(ev, str) else json.dumps(ev)
        if named and isinstance(ev, dict) and "type" in ev:
            out.append(f"event: {ev['type']}\n")
        out.append(f"data: {data}\n\n")
    if done:
        out.append("data: [DONE]\n\n")
    return "".join(out).encode("utf-8")


def split_bytes(data: bytes, size: int) -> list[bytes]:
    return [data[i : i + size] for i in range(0, len(data), size)]


class ChunkStream(httpx.AsyncByteStream):
    """A response body delivered in the given chunks; optionally hangs afterwards."""

    def __init__(self, chunks: list[bytes], *, hang: bool = False) -> None:
        self.chunks = chunks
        self.hang = hang
        self.closed = False
        self.sent = 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.sent += 1
            yield chunk
            await asyncio.sleep(0)
        if self.hang:
            await asyncio.Event().wait()  # never returns: only closing or cancelling ends it

    async def aclose(self) -> None:
        self.closed = True


class Recorder:
    """A mock-transport handler: records requests, answers each with the next queued response.

    A request with nothing queued fails the test, so an unexpected retry is caught.
    """

    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.responses:
            raise AssertionError("unexpected extra request")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(request)
        return item

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def body(self, i: int = -1) -> dict:
        return json.loads(self.requests[i].content)

    def headers(self, i: int = -1) -> httpx.Headers:
        return self.requests[i].headers


def ok_stream(payload: bytes | list[bytes], *, hang: bool = False) -> httpx.Response:
    chunks = payload if isinstance(payload, list) else [payload]
    body = ChunkStream(chunks, hang=hang)
    resp = httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body)
    resp.raw = body  # httpx wraps the stream; keep the original so tests can see it close
    return resp


def json_response(status: int, payload: Any, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json=payload, headers=headers or {})


async def collect(provider, messages=None, **kwargs) -> str:
    out = []
    async for delta in provider.stream(messages or MESSAGES, **kwargs):
        out.append(delta)
    return "".join(out)


async def deltas(provider, messages=None, **kwargs) -> list[str]:
    return [d async for d in provider.stream(messages or MESSAGES, **kwargs)]


class Secrets:
    """A dict-backed SecretStore."""

    def __init__(self, **values: str) -> None:
        self.values = dict(values)

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        self.values[name] = value

    def delete(self, name: str) -> None:
        self.values.pop(name, None)


def no_key_anywhere(exc: BaseException, key: str = KEY) -> bool:
    text = " ".join([str(exc), repr(exc), getattr(exc, "hint", "") or "", getattr(exc, "detail", "") or ""])
    return key not in text


def all_sleeps_instant(monkeypatch) -> Callable[[], None]:
    """Make retry back-off instant so tests stay fast."""
    real = asyncio.sleep

    async def fast(delay, *args, **kwargs):
        return await real(0)

    monkeypatch.setattr("voxling.brain.providers.base.asyncio.sleep", fast)
    return lambda: None
