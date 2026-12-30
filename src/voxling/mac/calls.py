"""What the assistant asked for, on its way to the Mac: checked, asked about where it matters, run, and told truthfully.

Everything here lives on the window's thread and goes one at a time. A call comes from a conversation (``talks``) or from a
typed request. ``tools.read`` turns it into a request or refuses it. What needs no yes runs at once and the call gets the
real result. What needs one is shown in the window's card:

* typed: the call waits for the button, and gets the result or the refusal;
* in a conversation the call is answered at once with ``needs_yes``, so that the voice can ask. The user says yes or presses
  the button, and the conversation goes on either way. The result reaches the model through its ``confirm`` call, or as a
  note when none comes.

Only the user's own words or the button are a yes. A spoken yes counts for the question the user was just asked: after any
other words in between, the model has to ask for the same thing again first.
"""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QFileDialog

from ..brain.live.answers import CHANGED, NO, YES, answer_kind
from ..core.text import N_, fmt, join
from ..ui.i18n import tr
from . import tools
from .actions import MacActionError, UserQuestion
from .browser import BrowserRequest
from .control import ControlError
from .jobs import Plan, StepResult, run_step
from .labels import own
from .logs import Plain
from .people import WhichPerson
from .plan import cost
from .stories import Stories
from .summaries import Summaries, context, make
from .tasks import LocalTask
from .videos import Video, opened

log = logging.getLogger("voxling.mac.calls")

ASK_S = 120.0  # an unanswered question in a conversation is taken back
CONFIRM_S = 2.5  # after a spoken yes: how long a finished result waits for the model's ``confirm``
RUNNING_S = 8.0  # ... and how long ``confirm`` waits for a result

SAID_NO = {"ok": False, "status": "refused", "error": "The user said no. Nothing ran."}
NOT_NOW = {"ok": False, "status": "refused", "error": "The conversation ended first. Nothing ran."}


@dataclass
class Call:
    """One tool call. ``reply`` answers it and ``tell`` gives the model news later; both may be called on this thread."""

    id: str
    name: str
    args: object
    reply: Callable[[dict], None]
    tell: Callable[[dict, str], None] | None = None  # only in a conversation: (the result, how the user answered)
    said: str = ""  # the user's own last words
    gone: bool = False  # the service takes no answer to it any more
    over: bool = False  # the conversation or the request it belongs to has ended

    @property
    def talks(self) -> bool:
        return self.tell is not None


@dataclass
class _Job:
    """A request ready to run: what the user is asked, and the work."""

    request: object
    question: str
    details: str
    work: Callable[[], object]  # on a worker
    end: Callable[[object], StepResult] = field(default=lambda result: result)  # on this thread
    before: Callable[[], bool] = field(default=lambda: True)  # on this thread, after the yes; False: the user gave up


class Calls(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self._waiting: deque[Call] = deque()
        self._task: LocalTask | None = None  # reading, or running
        self._approved: deque[tuple[Call, _Job, str]] = deque()  # a yes that came while something else ran
        self._call: Call | None = None  # the one being worked on
        self._asked: tuple[Call, _Job] | None = None  # the question on the card
        self._number = 0  # ... which one: a new number each time the voice is to ask
        self._moved = False  # the user said something else since: a yes counts when it was asked again
        self._unsure = 0  # how often a yes to it could not be told for sure
        self._confirm: list[Call] = []  # the model waits for the result
        self._news: tuple[Call, dict, str] | None = None  # what came of the last question, until the model knows
        self._push = False  # ... and it is told even when the model does not ask
        self._offered: tuple[str, tuple[str, ...]] = ("", ())  # the user's words, and the people Voxling then asked about
        self._began = 0.0
        self._expires, self._late, self._slow = (QTimer(self, singleShot=True) for _ in range(3))
        self._expires.timeout.connect(self._expired)
        self._late.timeout.connect(self._tell)
        self._slow.timeout.connect(self._still_running)

    # ------------------------------------------------------------------ from the model

    @property
    def asking(self) -> bool:
        return self._asked is not None

    @property
    def number(self) -> int:
        """The question on the window, 0 when there is none."""
        return self._number if self._asked is not None else 0

    @property
    def busy(self) -> bool:
        return self._task is not None

    def take(self, call: Call) -> None:
        if call.name == tools.CONFIRM and call.talks:
            self._wants_result(call)
            return
        self._waiting.append(call)
        self._next()

    def cancel(self, ids) -> None:
        """The service no longer wants these. What runs already can't be recalled; its result is told as news."""
        for call in list(self._waiting):
            if call.id in ids:
                self._waiting.remove(call)
        self._confirm = [call for call in self._confirm if call.id not in ids]
        if self._call is not None and self._call.id in ids:
            self._call.gone = True

    def close(self) -> None:
        """The conversation or the request is over: an open question is a no. What runs goes to its end."""
        waiting, self._waiting = list(self._waiting), deque()
        self._approved.clear()
        for call in waiting:
            call.reply(NOT_NOW)
        asked = self._take_back()
        if asked is not None and not asked.talks:
            asked.reply(NOT_NOW)
        if self._call is not None:
            self._call.over = True
        self._confirm, self._news = [], None
        self._push = False
        self._late.stop()
        self._slow.stop()

    def wait(self) -> None:
        if self._task is not None:
            self._task.wait()

    def _next(self) -> None:
        if self._task is not None or self._call is not None:
            return
        if self._approved:
            self._run(*self._approved.popleft())
            return
        if not self._waiting:
            return
        call = self._call = self._waiting.popleft()
        self._began = time.monotonic()
        try:
            request = tools.read(call.name, call.args, self._with_offered(call.said))
        except UserQuestion as exc:
            if isinstance(exc, WhichPerson):
                self._offered = call.said, exc.offered
            self._refuse(call, f"{exc} Ask the user, then call this tool again.")
            return
        except MacActionError as exc:
            self._refuse(call, str(exc))
            return
        except Exception:
            log.warning("a tool call could not be read", exc_info=True)
            self._refuse(call, "This call could not be read.")
            return
        if self._asked is not None and self._asked[1].request == request:
            self._asked = (call, self._asked[1])
            self._ask_model(call, self._asked[1])
            return
        try:
            self._prepare(call, request)
        except MacActionError as exc:
            self._refuse(call, str(exc))

    def _with_offered(self, said: str) -> str:
        """The user's words. When they answer "Which Sara do you mean?", the people it named belong to them, so that "the first
        one" or a yes is enough. Who was taken is still shown with the address, and waits for a yes of its own."""
        before, people = self._offered
        asked_at = before.splitlines()[-1:]
        return "\n".join((said, *people)) if people and asked_at and asked_at[0] in said.splitlines()[:-1] else said

    def _refuse(self, call: Call, why: str) -> None:
        self._log(call, "refused")
        self._answer(call, {"ok": False, "error": why})
        self._done()

    def _answer(self, call: Call, result: dict) -> None:
        if not call.gone:
            call.reply(result)
        elif call.tell is not None and "result" in result:
            call.tell(result, "")

    def _done(self) -> None:
        self._call = None
        self._next()

    def _log(self, call: Call, outcome: str) -> None:
        """As on Windows: which tool, how long and how it ended. Never the words in it."""
        log.info("tool %s: %s in %.1f s", Plain(call.name if call.name in tools.NAMES else "unknown"), Plain(outcome),
                 time.monotonic() - self._began)

    # ------------------------------------------------------------------ getting it ready

    def _prepare(self, call: Call, request) -> None:
        window = self.window
        if isinstance(request, (Stories, Summaries)):
            ready = self._links if isinstance(request, Stories) else self._pages
            self._work(request.read, lambda found: self._ready(call, ready(request, found)),
                       lambda why: self._refuse(call, why))
        elif isinstance(request, Video):
            if request.named_by(call.said):
                self._work(request.find, lambda found: self._ready(call, _Job(
                    request, request.ask(found), found.details, lambda: _show_video(found))), lambda why: self._refuse(call, why))
            else:  # words that are not the user's go nowhere before a yes
                self._ready(call, _Job(request, request.question, "", lambda: _show_video(request.find())))
        elif isinstance(request, (tools.Click, tools.Press)):
            target = window.native.previous_app()
            if target is None:
                raise MacActionError("No app is open behind Voxling, or macOS does not let Voxling see it. The user has to open "
                                     "it, and allow Voxling in System Settings > Privacy & Security > Accessibility.")
            tools.checked_name(target.name)
            if isinstance(request, tools.Press):
                self._ready(call, _Job(request, fmt("Use “{button}” in {app}?", button=request.key, app=target.name), "",
                                       lambda: None, lambda _: self._post(target, tools.KEYS[request.key], None)))
                return
            self._work(lambda: window._search(request.label, target.pid, True),
                       lambda found: self._button(call, request, target, found), lambda why: self._refuse(call, why))
        elif isinstance(request, Plan):
            details = join(*(fmt("{number}. {line}", number=i, line=line) for i, line in enumerate(request.details, 1)),
                           *_warnings(request), sep="\n")
            self._ready(call, _Job(request, own("Do these {n} steps?", n=len(request.steps)), details,
                                   lambda: tools.run_steps(request, window._cancel.is_set),
                                   lambda results: tools.plan_words(request, results)))
        else:
            self._ready(call, _Job(request, *window._question(request), lambda: run_step(request)))

    def _links(self, stories: Stories, found) -> _Job:
        request = BrowserRequest(tuple(url for _title, url in found))
        text = fmt("{title}?", title=request.title)
        if len(found) < stories.count:
            text = join(fmt("Voxling found {found} of {n} links on this page.", found=len(found), n=stories.count), text)
        return _Job(stories, text, _listed(found), lambda: run_step(request))

    def _pages(self, request: Summaries, found) -> _Job:
        window, n = self.window, len(found)
        code, service = window.provider.currentData(), window.provider.currentText()
        if n == 1:
            text = own("Read this web page, send its text to {service} for a summary and save it as a new Word file?",
                       service=service)
        elif request.separate:
            text = own("Read these web pages, send their text to {service} for summaries and save each one as a new Word file?",
                       service=service)
        else:
            text = own("Read these web pages, send their text to {service} for summaries and save them in one new Word file?",
                       service=service)
        text = join(text, own("You choose the folder next."), cost(code))
        if n < (request.count or n):
            text = join(fmt("Voxling found {found} of {n} links on this page.", found=n, n=request.count), text)
        chosen: list = []

        def choose() -> bool:
            key = window._key(code)
            folder = key and QFileDialog.getExistingDirectory(window, tr("Choose a folder for new Word documents"))
            if not folder or window._closing or window._cancel.is_set():
                return False
            chosen[:] = [Path(folder), context(window._limited(), code, key)]
            return True

        urls, language = tuple(url for _title, url in found), window.language.currentData()
        return _Job(request, text, _listed(found),
                    lambda: make(urls, chosen[0], chosen[1], language, request.separate, window._cancel.is_set),
                    lambda report: StepResult(report, True, True), choose)

    def _button(self, call: Call, request, target, found) -> None:
        if found is None:
            self._refuse(call, "Voxling found no such button in the app in front.")
            return
        if found.source != "accessibility" or not found.actionable or found.pid != target.pid:
            self._refuse(call, "Voxling found those words, but cannot tell that they are one button it can press.")
            return
        window = self.window
        try:
            words = tools.checked_label(found.label)
        except MacActionError as exc:
            self._refuse(call, str(exc))
            return

        def press(fresh) -> StepResult:
            if fresh != found:
                return StepResult(N_("The target changed. Nothing clicked."), False, False)
            return self._post(target, None, fresh.point)

        window.marker.mark(found.point)
        self._ready(call, _Job(request, fmt("Click “{button}” in {app}?", button=words, app=target.name), "",
                               lambda: window._search(found.label, target.pid, True), press))

    def _post(self, target, key, point) -> StepResult:
        """The one click or key press, on this thread, as in the Control task."""
        native, cancelled = self.window.native, self.window._cancel.is_set
        self.window.marker.hide()
        try:
            if point is not None:
                native.click(target, *point, restore_focus=True, cancelled=cancelled)
            else:
                native.navigate(target, key, restore_focus=True, cancelled=cancelled)
        except ControlError as exc:
            return StepResult(str(exc), False, False)
        return StepResult(join(N_("Input sent"), own("Voxling cannot see what it did. Look at the app."), sep=". "), True, False)

    def _ready(self, call: Call, job: _Job) -> None:
        if call.over or call.gone:  # nobody waits for it any more, and nothing has run
            self.window.marker.hide()
            self._done()
        elif tools.needs_yes(job.request, call.said):
            self._ask(call, job)
        else:
            self._run(call, job, "")

    # ------------------------------------------------------------------ the question

    def _ask(self, call: Call, job: _Job) -> None:
        if self._asked is not None:
            if not self._moved:  # two questions at once: one yes could not say which it means
                self._refuse(call, "Voxling already asks the user about something else. Wait for that answer first, then call "
                                   "this tool again. For several things together, use several_steps.")
                return
            self._take_back()
        self._asked, self._unsure = (call, job), 0
        self._log(call, "asks")
        self.window._show_question(job.question, job.details, self._pressed, call.talks)
        if call.talks:
            self._ask_model(call, job)

    def _ask_model(self, call: Call, job: _Job, why: str = "") -> None:
        """The voice is to ask the question, from the start. Only a yes after that counts (``LiveGuide._question_now``)."""
        self._number += 1
        self._moved = False
        self._expires.start(int(ASK_S * 1000))
        self.window._waits(True)
        told = {"ok": False, "status": "needs_yes", "question": str(job.question), "details": str(job.details)}
        if why:
            told["error"] = why
        if self._news is not None:  # what came of the question before this one
            told["earlier_result"], self._news, self._push = self._news[1], None, False
            self._late.stop()
        self._answer(call, told)
        if self._call is call:
            self._done()

    def _take_back(self) -> Call | None:
        """Take the question off the window. Nothing runs."""
        asked, self._asked = self._asked, None
        self._moved = False
        self._expires.stop()
        if asked is None:
            return None
        self.window.marker.hide()
        self.window._hide_question()
        if self._call is asked[0]:
            self._call = None
        return asked[0]

    def heard(self, line: str, sure: bool = True, answers: str = "") -> None:
        """A whole line of the user's. ``answers``: which question it can answer (``LiveGuide._question_now``): "7 asked"
        when it began after the voice had asked question 7, "7" when that was only on the screen, "" when that is not known.
        ``sure`` False: it may be Voxling's own voice.

        A yes counts only for the very question the user had just heard to its end. A no may come sooner."""
        if self._asked is None:
            return
        number, _, asked = answers.partition(" ")
        if number and number != str(self._number):
            return  # begun before this question: about something else, or the request itself, written down late
        kind = answer_kind(line, str(self._asked[1].question))
        if kind == NO:
            self._settle(False, "said")
        elif not sure or not number:
            return
        elif asked and not self._moved and kind == YES:
            self._settle(True, "said")
        elif asked and not self._moved and kind == CHANGED:
            call = self._take_back()
            self._keep(call, {"ok": False, "status": "changed", "error": "Not run: the user wants it different. Call the "
                              "tool again with the change."})
        elif kind != YES:
            self._moved = True

    def _pressed(self, yes: bool) -> None:
        self._settle(yes, "pressed")

    def _expired(self) -> None:
        call = self._take_back()
        if call is not None:
            self._keep(call, {"ok": False, "status": "refused", "error": "The user did not answer. Nothing ran."})

    def _keep(self, call: Call, result: dict, how: str = "", push: bool = False) -> None:
        """What came of a question. ``push``: the model is told now; else it finds it when it calls ``confirm``."""
        self._news, self._push = (call, result, how), push
        if push or self._confirm:
            self._tell()

    def _settle(self, yes: bool, how: str) -> None:
        if self._asked is None:
            return
        job = self._asked[1]
        call = self._take_back()
        if yes:
            self._approved.append((call, job, how))
            self._next()
            return
        self._log(call, "the user said no")
        self.window._show_result(N_("Cancelled"), "", False)
        if not call.talks:
            self._answer(call, SAID_NO)
            self._next()
        else:
            self._keep(call, SAID_NO, how, push=how == "pressed")

    # ------------------------------------------------------------------ running it

    def _run(self, call: Call, job: _Job, how: str) -> None:
        """``how`` the user agreed: said or pressed; empty when nothing had to be asked, and the call waits for the result."""
        self._call = call
        if self._push:
            self._tell()  # an earlier result that still waited
        self.window._cancel.clear()
        self.window._show_working()
        if not job.before() or call.over:  # the folder was chosen after the conversation had ended
            self._ended(call, StepResult(N_("Cancelled"), False, False), how)
            return
        self._work(job.work, lambda value: self._ended(call, job.end(value), how),
                   lambda why: self._ended(call, StepResult(why, False, False), how))

    def _ended(self, call: Call, result: StepResult, how: str) -> None:
        self._log(call, "ok" if result.verified else "ok, not checked" if result.ok else "failed")
        if result.tabs is not None:
            self.window._browser_result = result.tabs
        self.window._show_result(N_("Done") if result.verified else N_("Check the app"), result.text,
                                 bool(how) or not result.ok)
        if call.over:
            self._done()
            return
        told = {"ok": result.ok, "checked": result.verified, "result": str(result.text).replace(str(Path.home()), "~")}
        if how and call.talks:
            self._keep(call, told, how, push=how == "pressed")
            if self._news is not None:
                self._push = True
                self._late.start(int(CONFIRM_S * 1000))
        else:
            self._answer(call, told)
        self._done()

    def _wants_result(self, call: Call) -> None:
        """The model's ``confirm``."""
        if self._news is not None:
            self._confirm.append(call)
            self._tell()
        elif self._asked is not None:
            self._unsure += 1
            self._ask_model(call, self._asked[1], "Nothing ran: Voxling has heard no sure yes to this question. Ask it once more, as "
                            "a whole question, and wait for the answer." + (
                                " Tell them that they can also press Yes in the Voxling window." if self._unsure > 1 else ""))
        elif self._call is not None or self._approved:
            self._confirm.append(call)
            self._slow.start(int(RUNNING_S * 1000))
        else:
            call.reply({"ok": False, "error": "Nothing waits for an answer. Its result was already told."})

    def _tell(self) -> None:
        news, self._news = self._news, None
        push, self._push = self._push, False
        waiting, self._confirm = self._confirm, []
        self._late.stop()
        self._slow.stop()
        if news is None:
            return
        call, result, how = news
        for confirm in waiting:
            confirm.reply(result)
        if not waiting and push and call.tell is not None:
            call.tell(result, how)

    def _still_running(self) -> None:
        waiting, self._confirm = self._confirm, []
        for confirm in waiting:
            confirm.reply({"ok": False, "status": "running", "result": "It is still running. Voxling tells you when it ends."})

    def _work(self, fn: Callable[[], object], then: Callable[[object], None], failed: Callable[[str], None]) -> None:
        task = self._task = LocalTask(fn, partial=True)
        got: list = []
        task.result.connect(lambda value: got.append((True, value)))
        task.update.connect(lambda _kind, why: got.append((False, why)))

        def over() -> None:
            self._task = None
            task.deleteLater()
            fine, value = got[0] if got else (False, N_("Voxling could not tell whether this step worked. Check the app."))
            (then if fine else failed)(value)
            self.window._calls_rest()

        task.finished.connect(over)
        task.start()


def _show_video(found) -> StepResult:
    """On a worker: the video in a new tab of Safari, whose address is read back."""
    result = run_step(found.request)
    return replace(result, text=opened(found, result.text)) if result.ok else result


def _listed(found) -> str:
    return join(*(fmt("{number}. {line}", number=i, line=f"{title}\n    {url}" if title else url)
                  for i, (title, url) in enumerate(found, 1)), sep="\n")


def _warnings(plan: Plan) -> list[str]:
    """What the user has to look at in the steps, such as a time that was worked out."""
    return [line for step in plan.steps for line in getattr(step, "schedule", ())]
