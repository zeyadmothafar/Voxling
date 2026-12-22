"""What a screen job of the benchmark did, step by step: who chose each press, on which control, how long it took.

``Trace(worker, client)`` wraps one screen worker (nothing in the worker knows about it) and collects a row per action
and the time that went into the model, the pictures, the settling and the check. With ``record`` each question to the
screen model is also written to that folder, so that another model can be asked the same ones later. The folder holds
pictures of the benchmark's own windows only.
"""
from __future__ import annotations

import pickle
import time
from pathlib import Path
from typing import Any


class Trace:
    def __init__(self, worker: Any, client: Any, task: Any, record: str = "") -> None:
        self.worker, self.task = worker, task
        self.folder = Path(record) if record else None
        self.steps: list[dict] = []
        self.seconds = {"model": 0.0, "fast": 0.0, "look": 0.0, "settle": 0.0, "check": 0.0}
        self.model_turns = 0
        self.fast_asked = 0
        self.fast_said: list[str] = []
        self._wrap(client, "next", "model", self._asked)
        self._wrap(worker, "shoot", "look")
        self._wrap(worker, "_settle", "settle")
        if worker.checker is not None:
            slow = getattr(worker.checker, "slow", None)
            self._wrap(worker, "checker", "check")
            if slow is not None:
                worker.checker.slow = slow
                self._wrap(worker.checker, "slow", "check")
        presser = getattr(worker, "presser", None)
        if presser is not None:
            self._wrap(presser, "pick", "fast", self._fast)
        do = worker.do

        async def spied(a: Any, shot: Any, ids: dict) -> Any:
            seen = worker._target(a, shot, ids)[0]
            result = await do(a, shot, ids)
            name = seen.name if seen is not None else ""
            pressed = a.name.endswith("click") or a.args.get("action") in ("invoke", "select", "toggle", "expand")
            self.steps.append({"by": getattr(a, "by", "") or "model", "do": a.args.get("action") or a.name,
                               "role": seen.role if seen is not None else "", "name": name[:80], "ok": result[0].ok,
                               "wrong": bool(pressed and name and task.wrong(name))})
            return result

        worker.do = spied

    def _wrap(self, owner: Any, name: str, part: str, told: Any = None) -> None:
        real = getattr(owner, name)

        async def timed(*args: Any, **kw: Any) -> Any:
            began = time.perf_counter()
            try:
                out = await real(*args, **kw)
            finally:
                self.seconds[part] += time.perf_counter() - began
            if told is not None:
                told(args, out)
            return out

        setattr(owner, name, timed)

    def _fast(self, _args: tuple, out: Any) -> None:
        self.fast_asked += 1
        self.fast_said.append(f"{out.why or 'press'} {out.sure:.2f}" + (" done" if out.done else ""))

    def _asked(self, args: tuple, turn: Any) -> None:
        self.model_turns += 1
        if self.folder is None:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        text, pictures = args[0], args[1]
        name = f"{self.task.id}-{int(time.time() * 1000)}.pkl"
        with open(self.folder / name, "wb") as fh:
            pickle.dump({"task": self.task.id, "text": text, "png": pictures[0].png,
                         "size": (pictures[0].width, pictures[0].height),
                         "actions": [(a.name, a.args) for a in turn.actions]}, fh)

    def row(self) -> dict:
        fast = [s for s in self.steps if s["by"] == "quick"]
        return {"did": self.steps, "fast_steps": len(fast), "fast_asked": self.fast_asked, "fast_said": self.fast_said,
                "model_turns": self.model_turns, "wrong_presses": sum(s["wrong"] for s in self.steps),
                "wrong_fast": sum(s["wrong"] for s in fast),
                "parts": {k: round(v, 2) for k, v in self.seconds.items()}}
