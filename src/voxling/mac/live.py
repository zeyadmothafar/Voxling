"""Conversations with the selected macOS voice provider. What the model asks for goes to ``calls.Calls`` as tool calls."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from typing import Callable

from ..brain.live import keep_language
from ..brain.live.base import LiveBackend, LiveUsage
from ..brain.live import gemini, openai_realtime
from ..brain.live.gemini import GeminiLiveBackend, language_code as gemini_language_code
from ..brain.live.openai_realtime import OpenAIRealtimeBackend
from ..brain.live.prompt import (
    LANGUAGE_NAMES, DialectTrack, asked_language, language_code, language_name, language_rule,
    named_languages, spoken_language,
)
from ..brain.live.spoken import SpokenWords
from ..brain.stall import look, run_blocking, within
from ..core import service as voxling_service, spending
from ..core.redact import remember_secret, scrub
from ..core.text import N_, fmt, join
from ..core.types import Frame, ProviderError
from ..voice.echo import EchoCanceller, SmartDetector
from ..voice.judge import make_judge
from ..voice.stream import EchoGuard, MicStream, SpeakerStream, SpeechDetector
from .capture import SecretsUnknown
from .logs import Plain, codes
from .plan import VOXLING, here, vendor as vendor_for
from .screen_mask import PERMISSION
from .sounds import Sounds, asks
from .tools import VOICE_PROMPT, specs
from .trust import checked

log = logging.getLogger("voxling.mac.live")

SILENCE_S = 120.0  # nobody speaks, no answer is due, nothing runs and no question waits for a yes
DURATION_S = 600.0
COST_LIMIT_USD = 1.00
CONNECT_S = 15.0
AUDIO_OPEN_S = 10.0
CLEANUP_S = 3.0
CAPTURE_S = 3.0
SLOW_PICTURES = 3  # so many in a row that took longer end the sharing
SEND_S = 3.0
RECONNECT_S = 35.0  # a backstop: the backend gives up after 30 s and says why
TRANSCRIPT_GAP_S = 0.75
TURN_END_S = 2.0  # words heard, none new for this long, yet the room still sounds like speech
TURN_END_HOLD_S = 6.0
REPLY_S = 8.0
REPLY_GRACE_S = 12.0
WORDS_WAIT_S = 1.0  # audio whose words have not come at all is let go after this long
TOOL_NUDGE = "[Voxling] Tell the user in a few words what the last tool answered. Do not call it again."
OWN_VOICE_S = 0.4  # a line that begins so soon after Voxling's voice may be that voice, from the speakers
LATE_WORDS_S = 3.0  # the words of a sound are not written down later than this, as on Windows
SHOWN, DUE, ASKED = "shown", "due", "asked"  # a question for the user: on the screen; the voice is to ask it; it has
LINE_WAIT_S = 1.5  # how long a tool call waits for the words it answers, when they are still being written down
REPLY_NUDGE = "[Voxling] Please answer the user's most recent request. If you did not hear it, ask them to repeat it."
STOPPED = N_("Conversation stopped.")
NO_ANSWER = N_("No answer yet. Check your internet connection and try again.")
WRONG_LANGUAGE = N_("Voxling kept answering in the wrong language, so you didn't hear it.")
NOT_HEARD = N_("I could not hear that. Please say it again.")
LIVE_PROVIDERS = {"gemini": "Gemini Live", "openai": "OpenAI Realtime", "voxling": "Voxling"}
LANGUAGE_CODES = {name.casefold(): code for code, name in LANGUAGE_NAMES.items()}
MIC_ERROR = (
    N_("The microphone is unavailable. Check System Settings > Sound > Input and "
    "Privacy & Security > Microphone, then start a new conversation.")
)
SPEAKER_ERROR = (
    N_("The speakers are unavailable. Check System Settings > Sound > Output, "
    "then start a new conversation.")
)
def _plain_words(text: str) -> list[str]:
    return "".join(c if c.isalnum() else " " for c in text.casefold()).split()


def own_voice(line: str, speech: str) -> bool:
    """``line`` is a piece of what Voxling said (``speech``), give or take a word that was heard wrongly."""
    words, spoken = _plain_words(line), _plain_words(speech)[-160:]
    n = len(words)
    if not n or n > 80:
        return False
    if n < 4:
        return any(spoken[i:i + n] == words for i in range(len(spoken) - n + 1))
    match = SequenceMatcher(None, spoken, words, autojunk=False)
    for start in range(max(1, len(spoken) - n + 1)):
        match.set_seq1(spoken[start:start + n + 1])
        if sum(block.size for block in match.get_matching_blocks()) >= 0.8 * n:
            return True
    return False


@dataclass
class _Sound:
    """The user (or the room) from the first sound to silence."""

    began: float
    question: str  # which question was on the screen when it began, and whether it had been asked: ``_question_now``
    ended: float | None = None


class _AudioError(RuntimeError):
    """An audio device could not open."""


class LiveGuide:
    """One conversation. Create a fresh instance to start another.

    Events are delivered on the thread running the asyncio loop. An optional
    capture callable runs on a worker and may return None to skip a frame.
    ``on_call(id, name, args)`` gets every tool call on that thread too; ``answer_call``, ``tell`` and ``wait_for_user``
    come back from any thread.

    A spoken line of Voxling's begins with a "line" event (its number) and grows with "reply" events. A whole line of the
    user's is "final_input", or "final_unsure" when it may be Voxling's own voice. "answers" comes right before it and says
    which question the line can answer (``_question_now``), as it was when the user began to speak: "" when that is not known.

    "error" ends the conversation. "trouble" does not: the service failed once and goes on.
    """

    def __init__(
        self,
        key: str,
        on_event: Callable[[str, str], None],
        capture: Callable[[], Frame | None] | None = None,
        language: str = "English",
        *,
        dialect: str = "match",
        provider: str = "gemini",
        on_call: Callable[[str, str, dict], None] | None = None,
        on_cancel: Callable[[tuple[str, ...]], None] | None = None,
    ) -> None:
        self._on_call, self._on_cancel = on_call, on_cancel
        self._loop: asyncio.AbstractEventLoop | None = None
        self._open_calls: dict[str, bool] = {}  # tool calls without an answer yet
        self._user_asked = False  # a question waits for the user's yes, or something runs
        # The question on the screen. A yes counts only when it begins after the voice has asked it, to the end.
        self._question_no = 0  # 0: none
        self._stage = SHOWN
        self._ask_words = ""  # what the voice says since it is to ask
        self._ask_voice = False  # ... and that it could be heard
        self._sounds_open: list[_Sound] = []  # sounds whose words have not come yet
        self._line_question = ""  # ``_question_now`` when the line that is being written down began
        self._gone_calls: set[str] = set()  # the service took these back
        self._trouble = ""  # the last failure, until something works again
        self._after_tool = False  # the answer that is due is about a tool's result
        self._key = key.strip()
        self._provider = provider
        self._service = LIVE_PROVIDERS.get(provider)
        self._on_event = on_event
        self._capture = capture
        language = language.strip().replace("_", "-")
        choice = LANGUAGE_CODES.get(language.casefold(), language)
        self._language_code = language_code(choice)
        self._language = language_name(choice)
        self._dialect = DialectTrack(dialect)
        self._spoken = ""
        self._asked_language = ""
        self._content_language = ""
        self._may_speak: frozenset[str] = frozenset()  # other languages the user asked to hear
        self._english_replies = 0
        self._stop_requested = threading.Event()
        self._wake_stop: Callable[[], None] | None = None
        self._started = False
        self._mic_failed = False
        self._connected = False
        self._connection_generation = 0
        self._chunks: deque[tuple[int, bytes]] = deque(maxlen=8)
        self._cost = 0.0
        self._last_activity = 0.0
        self._disconnected_at: float | None = None
        # What the user said, and whether an answer to it is still due.
        self._local_speech = False
        self._remote_speech = False
        self._talk_at = 0.0  # when the speech heard now began
        self._unheard_at: float | None = None  # speech ended here and no words came
        self._input = ""
        self._input_at: float | None = None  # words heard here, line not settled yet
        self._question = ""
        self._answered = ""  # the request before, for "you didn't answer my question"
        self._reply_at: float | None = None
        self._nudged = False
        self._turn_end_at: float | None = None
        # The model's turn.
        self._turn_open = False
        self._turn_said = ""
        self._spoken_over = False  # a new line was settled while this turn was open
        self._drop_audio = False
        self._drift_notes = 0  # turns in the wrong language since the last right answer
        self._renewed = self._renewing = False  # the session was (is being) started again with the language pinned
        self._words_late = False  # this turn's audio came without words
        self._owed = False  # the next turn must answer the question itself
        self._held: list[bytes] = []
        self._held_at: float | None = None
        self._reply = ""
        self._speaking = False
        self._listen_due = False  # the turn is over, but its voice still plays
        self._reply_line = 0  # number of the line being shown, for a speaker that can't tell what was heard
        self._shown_line = -1
        self._voice_at = float("-inf")  # when Voxling's voice was last heard
        self._line_end = float("-inf")
        self._over_voice = False  # the user's line began while Voxling spoke
        self._line_shown = False  # some of it is on the screen
        self._last_said = ""
        self._system = ""
        # Set for the conversation by ``_conversation``.
        self._backend: LiveBackend | None = None
        self._speaker: SpeakerStream | None = None
        self._echo: EchoGuard | None = None
        self._detector: SpeechDetector | SmartDetector | None = None
        self._judge = None
        self._voice_waits = False  # the voice is paused while a sound over it is judged
        self._notes: set[asyncio.Task] = set()
        self._sounds = Sounds(self)
        self._words = SpokenWords(None, self._show_words, lambda: asyncio.get_running_loop().time())

    def stop(self) -> None:
        """Request shutdown from any thread, including before run() starts."""
        self._stop_requested.set()
        wake = self._wake_stop
        if wake is not None:
            try:
                wake()
            except RuntimeError:
                pass  # the event loop has already closed

    # What the window says about tool calls, from any thread.

    def _from_window(self, fn: Callable, *args) -> None:
        loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(fn, *args)
            except RuntimeError:
                pass  # the conversation is over

    def answer_call(self, call_id: str, name: str, result: dict) -> None:
        self._from_window(self._answer_call, call_id, name, result)

    def tell(self, result: dict, how: str = "") -> None:
        """News about a call that was answered before: what came of it after the user's yes or no."""
        self._from_window(self._tell, result, how)

    def wait_for_user(self, waits: bool, question: int = 0) -> None:
        """Waiting for a yes, or for something that runs, is not silence. ``question``: the number of the one on the
        screen, a new one each time it is to be asked; 0 when there is none."""
        self._from_window(self._wait_for_user, waits, question)

    def _wait_for_user(self, waits: bool, question: int) -> None:
        self._user_asked = waits
        if question != self._question_no:
            self._question_no, self._stage = question, SHOWN

    def _question_now(self, now: float) -> str:
        """What a line that begins now can answer: "0" nothing, "7" question 7 is on the screen, "7 asked" the voice has
        asked it to the end, has said nothing else since, and is silent."""
        quiet = not self.voice_queued() and now >= self._voice_at + OWN_VOICE_S
        if self._question_no and self._stage == ASKED and quiet:
            return f"{self._question_no} {ASKED}"
        return str(self._question_no)

    def _asking(self, voice: bool = False, words: str = "") -> None:
        """The voice speaks. Once a question was asked, anything more that is heard is about something else; words alone
        are the end of the question, written down late."""
        if self._stage == ASKED:
            self._stage = SHOWN if voice else ASKED
        elif self._stage == DUE:
            self._ask_voice = self._ask_voice or voice
            self._ask_words = (self._ask_words + words)[-4000:]

    def _asked_it(self, whole: bool) -> None:
        """A turn of the voice ended. ``whole``: nobody cut it off."""
        if self._stage == DUE:
            if whole and self._ask_voice and asks(self._ask_words):
                self._stage = ASKED
            self._ask_voice, self._ask_words = False, ""

    def _answer_call(self, call_id: str, name: str, result: dict) -> None:
        if call_id in self._gone_calls and "result" in result and result.get("status") != "running":
            self._gone_calls.discard(call_id)
            self._tell(result, "")  # it was done before the window heard that nobody waits for the call
            return
        if self._open_calls.pop(call_id, None) is None or self._backend is None:
            return
        if result.get("status") == "needs_yes" and self._question_no:
            self._stage, self._ask_voice, self._ask_words = DUE, False, ""
        self._send_soon(self._backend.send_tool_result(call_id, name, result))
        self._report_due()

    def _tell(self, result: dict, how: str) -> None:
        if self._backend is None:
            return
        answer = {"pressed": "pressed Yes" if result.get("status") != "refused" else "pressed No", "said": "said yes"}.get(how)
        language = self._reply_language()
        self._send_soon(self._backend.send_text(
            f"[Voxling] {f'The user {answer}. ' if answer else ''}The result: {json.dumps(result, ensure_ascii=False)}. Tell them in "
            f"a few words{f', in {language}' if language else ''}. Do not call the tool again."))
        self._report_due()

    def _report_due(self) -> None:
        self._last_activity = now = self._loop.time()
        self._after_tool, self._nudged = True, False
        if not self._drop_audio:
            self._turn_open = False
        self._reply_at = now

    async def _pass_call(self, event, unheard: bool) -> None:
        """Hand a tool call to the window, after the words of the user's it answers. ``unheard``: they spoke, and none of
        their words had come when the call did."""
        called = self._loop.time()
        while (self._input_at is not None or unheard and self._line_end < called) and self._loop.time() < called + LINE_WAIT_S:
            await asyncio.sleep(0.03)
        if event.call_id in self._open_calls:
            self._on_call(event.call_id, event.name, dict(event.args or {}))

    async def run(self) -> None:
        if self._started:
            return
        self._started = True
        if self._stop_requested.is_set():
            self._on_event("status", STOPPED)
            return
        if not self._service:
            self._on_event("error", N_("Choose Gemini or OpenAI for voice conversations."))
            self._on_event("status", N_("Conversation ended."))
            return
        if not self._key:
            vendor = {"openai": "OpenAI", VOXLING: "Voxling"}.get(self._provider, "Gemini")
            self._on_event("error", fmt("Add a {service} API key before starting a conversation.", service=vendor))
            self._on_event("status", N_("Conversation ended."))
            return

        remember_secret(self._key)
        try:
            engine = vendor_for(self._provider, self._key)
        except ProviderError as exc:
            self._on_event("error", str(exc))
            self._on_event("status", N_("Conversation ended."))
            return
        loop = self._loop = asyncio.get_running_loop()
        stop_signal = asyncio.Event()
        self._wake_stop = lambda: loop.call_soon_threadsafe(stop_signal.set)
        if self._stop_requested.is_set():
            stop_signal.set()

        log.info("conversation starts (%s, screen: %s)", Plain(self._provider), self._capture is not None)
        self._on_event("status", fmt("Connecting to {service}.", service=self._service))
        if engine == "openai":
            backend = OpenAIRealtimeBackend(
                api_key=self._key, language=self._language_code, connect=checked(openai_realtime.ws_connect, self._service)
            )
        else:
            backend = GeminiLiveBackend(
                api_key=self._key, language=gemini_language_code(self._language_code), web_search=False,
                connect=checked(gemini.ws_connect, self._service),
            )
        mic = MicStream(on_error=self._on_mic_error)
        speaker = SpeakerStream()
        session = asyncio.create_task(self._conversation(backend, mic, speaker))
        stopping = asyncio.create_task(stop_signal.wait())
        reason = STOPPED
        try:
            done, _ = await asyncio.wait({session, stopping}, return_when=asyncio.FIRST_COMPLETED)
            if session in done and not self._stop_requested.is_set():
                reason = session.result()
        except ProviderError as exc:
            self._provider_error(str(exc), exc.hint)
            reason = N_("Conversation ended.")
        except _AudioError as exc:
            self._on_event("error", str(exc))
            reason = N_("Conversation ended.")
        except TimeoutError:
            self._on_event("error", fmt("{service} stopped responding. Check your connection and try again.", service=self._service))
            reason = N_("Conversation ended.")
        except Exception:
            log.warning("the conversation could not continue", exc_info=True)
            self._on_event("error", N_("The conversation could not continue. Start a new conversation to try again."))
            reason = N_("Conversation ended.")
        finally:
            self.stop()
            self._wake_stop = None
            session.cancel()
            stopping.cancel()
            results = await asyncio.gather(
                asyncio.wait({session, stopping}, timeout=CLEANUP_S),
                within(backend.close(), CLEANUP_S),
                run_blocking(mic.stop, limit_s=CLEANUP_S, name="mac-live-mic-stop"),
                run_blocking(speaker.stop, limit_s=CLEANUP_S, name="mac-live-speaker-stop"),
                return_exceptions=True,
            )
            for task in (session, stopping):
                task.add_done_callback(_consume_exception)
            self._chunks.clear()
            if self._mic_failed:
                self._on_event("error", MIC_ERROR)
                reason = N_("Conversation ended.")
            if any(isinstance(result, BaseException) for result in results) or (
                isinstance(results[0], tuple) and results[0][1]
            ):
                self._on_event("error", N_("Some conversation resources could not close promptly."))
            log.info("conversation ends: %s", Plain(reason))
            self._on_event("status", reason)

    def _on_mic_error(self, _message: str) -> None:
        if not self._stop_requested.is_set():
            self._mic_failed = True
            self.stop()

    def _on_chunk(self, pcm: bytes) -> None:
        generation = self._connection_generation
        if self._connected and not self._stop_requested.is_set():
            self._chunks.append((generation, pcm))

    def _open_audio(
        self, mic: MicStream, speaker: SpeakerStream
    ) -> tuple[EchoGuard, SpeechDetector | SmartDetector]:
        echo = EchoGuard()
        if echo.effective_mode == "speakers":
            canceller = EchoCanceller()
            if canceller.start():
                echo.canceller = mic.processor = speaker.echo_sink = canceller
        log.info("sound: %s, echo cancellation: %s", Plain(echo.effective_mode), echo.canceller is not None)
        echo.judge = make_judge()  # words or a cough
        try:
            detector = SmartDetector()
        except (OSError, ImportError, ValueError):
            detector = SpeechDetector()
        if not self._stop_requested.is_set():
            try:
                speaker.start()
                if self._stop_requested.is_set():
                    speaker.stop()
            except Exception as exc:
                raise _AudioError(SPEAKER_ERROR) from exc
        if not self._stop_requested.is_set():
            try:
                mic.start(self._on_chunk)
                if self._stop_requested.is_set():
                    mic.stop()
            except Exception as exc:
                raise _AudioError(MIC_ERROR) from exc
        return echo, detector

    async def _conversation(self, backend: LiveBackend, mic: MicStream, speaker: SpeakerStream) -> str:
        if self._stop_requested.is_set():
            return STOPPED
        spending.set_conversation(time.time())
        system = self._system = f"{VOICE_PROMPT}\nNow it is {datetime.now():%A %d %B %Y, %H:%M}.\n" + language_rule(
            self._language_code, self._dialect.fixed)
        if hasattr(backend, "restore_note"):
            backend.restore_note = self._restore_note
        try:
            await within(backend.connect(system, specs(confirm=True) if self._on_call else ()), CONNECT_S)
        except TimeoutError as exc:
            raise ProviderError(
                fmt("{service} took too long to connect.", service=self._service),
                hint=N_("Check your internet connection and try again."),
            ) from exc
        except ProviderError as exc:
            if self._provider == VOXLING and getattr(exc, "kind", "") == "network":  # nothing was open yet that could be lost
                raise ProviderError(voxling_service.UNREACHABLE[0], hint=voxling_service.UNREACHABLE[1]) from exc
            raise
        if self._stop_requested.is_set():
            return STOPPED
        try:
            echo, detector = await run_blocking(
                self._open_audio, mic, speaker, limit_s=AUDIO_OPEN_S, name="mac-live-audio-start"
            )
        except TimeoutError as exc:
            raise _AudioError(N_("The audio devices took too long to open. Check System Settings > Sound.")) from exc
        if self._stop_requested.is_set():
            return STOPPED

        self._backend, self._speaker, self._echo, self._detector = backend, speaker, echo, detector
        self._judge = getattr(echo, "judge", None)
        self._words.follow(getattr(speaker, "voice_position", None))
        started = self._last_activity = asyncio.get_running_loop().time()
        self._disconnected_at = started
        workers = {
            asyncio.create_task(self._send_audio(backend, speaker, echo, detector)),
            asyncio.create_task(self._receive(backend, speaker)),
            asyncio.create_task(self._watch(backend, speaker, started)),
        }
        if self._capture is not None:
            workers.add(asyncio.create_task(self._send_screen(backend, self._capture)))
        try:
            pending = workers
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for worker in done:
                    if reason := worker.result():
                        return reason
            return STOPPED
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.wait(workers, timeout=CLEANUP_S)
            for worker in workers:
                worker.add_done_callback(_consume_exception)

    async def _send_audio(
        self, backend: LiveBackend, speaker: SpeakerStream, echo: EchoGuard,
        detector: SpeechDetector | SmartDetector,
    ) -> None:
        loop = asyncio.get_running_loop()
        current_generation = 0
        while not self._stop_requested.is_set():
            if not self._chunks:
                await asyncio.sleep(0.02)
                continue
            generation, pcm = self._chunks.popleft()
            if self._connected and generation == self._connection_generation:
                if generation != current_generation:
                    current_generation = generation
                    echo.reset()
                    detector.reset()
                    if self._judge is not None:
                        self._judge.reset()
                audio = echo.process(pcm, *speaker.echo_reference())
                now = loop.time()
                judge = self._judge if self._judge is not None and self._judge.active else None
                held_back = False
                if judge is not None:
                    # Until it is known whether this is a voice or a cough, the service gets silence.
                    heard = judge.feed(audio, voice=self.voice_queued(), strict=self.answering)
                    audio, held_back = heard.out, heard.held_back
                    if heard.speech:
                        if not self._sounds.begin(now):
                            self._barge_in(speaker)
                    elif self._sounds.waits:
                        if judge.sounding:
                            self._sounds.still_sounding(now)
                    else:
                        if heard.other or (self._voice_waits and not heard.pause):
                            echo.shut()
                        if heard.pause:
                            self.hold_voice()
                        else:
                            self.resume_voice()
                change = None if held_back and not detector.speaking else detector.feed(audio)
                if judge is None and (echo.heard_user or change == "start"):
                    self._barge_in(speaker)
                if change in ("start", "end"):
                    self._speech(change == "start", now)
                if detector.speaking:
                    self._last_activity = now
                if self._turn_end_at is not None and now - self._turn_end_at < TURN_END_HOLD_S:
                    # Room noise would reopen the turn just ended, and the answer would never start.
                    audio = bytes(len(audio))
                await within(backend.send_audio(audio), SEND_S)

    async def _send_screen(self, backend: LiveBackend, capture: Callable[[], Frame | None]) -> None:
        fps = min(1.0, backend.max_fps)
        if fps <= 0:
            self._on_event("status", N_("Screen sharing is unavailable. Voice can continue."))
            return
        previous = None
        slow, told = 0, ""
        interval = 1.0 / fps
        while not self._stop_requested.is_set():
            if self._connected:
                generation = self._connection_generation
                try:
                    frame = await look(capture, limit_s=CAPTURE_S, name="mac-live-screen")
                    slow, told = 0, ""
                except Exception as error:
                    frame = None
                    slow = slow + 1 if isinstance(error, TimeoutError) else 0
                    hidden = str(error) if isinstance(error, SecretsUnknown) else ""
                    if hidden == PERMISSION or not hidden and not 0 < slow < SLOW_PICTURES:
                        stopped = N_("Screen sharing stopped. Voice can continue.")
                        self._on_event("status", join(stopped, hidden) if hidden else stopped)
                        return
                    if hidden and hidden != told:  # this one is left out; the next one may be fine
                        told = hidden
                        self._on_event("status", hidden)
                if (
                    frame and frame.jpeg and self._connected
                    and generation == self._connection_generation and not self._stop_requested.is_set()
                ):
                    signature = (generation, hashlib.blake2s(frame.jpeg).digest())
                    if signature != previous:
                        await within(backend.send_frame(frame.jpeg), SEND_S)
                        previous = signature
            await asyncio.sleep(interval)

    def _provider_error(self, message: str, hint: str = "", goes_on: bool = False) -> None:
        error = join(message, here(hint)) if message and hint else message or here(hint)  # each part is translated on its own
        error = scrub(error)
        if self._key:
            error = error.replace(self._key, "[redacted]")
        error = error or fmt("The {service} connection closed.", service=self._service)
        log.warning("the service: %s", Plain(codes(message)))
        self._trouble = error if goes_on else ""
        self._on_event("trouble" if goes_on else "error", error)

    def _reply_code(self) -> str:
        code = self._asked_language or self._language_code
        if code:
            return code
        if self._spoken == "en" and self._english_replies < keep_language.ENGLISH_REPLIES:
            return ""  # accented speech is often transcribed as English: not sure yet
        return self._spoken

    def _reply_language(self) -> str:
        code = self._reply_code()
        return self._dialect.speak() if code == "ar" else language_name(code)

    def _restore_note(self) -> str:
        parts = []
        if self._question:
            parts.append(f"The user is still waiting for an answer to: \"{self._question[:300].replace(chr(34), chr(39))}\".")
        language = self._reply_language()
        if language:
            parts.append(f"Keep speaking {language}, as before.")
            if self._content_language:
                parts.append(keep_language.content_note(self._content_language, language))
        return " ".join(("[Voxling] The connection was restored.", *parts)) if parts else ""

    def _note_input(self, line: str) -> str:
        if not line:
            return ""
        self._may_speak = keep_language.may_speak(line, self._may_speak)
        if not self._spoken:
            self._spoken = spoken_language(line)
        self._dialect.hear(line)
        requested = asked_language(line)
        if requested:
            self._asked_language = requested
            self._content_language = ""
            return f"[Voxling] The user asked to be spoken to in {self._reply_language()}. Keep speaking it."
        reply = self._reply_code()
        self._content_language = next((code for code in named_languages(line) if code != reply), "")
        if self._content_language and not keep_language.language_question(line):
            return keep_language.content_note(self._content_language, self._reply_language())
        return ""

    def _drifted(self, *, ended: bool = False) -> str:
        """The language this turn is wrongly spoken in, or an empty string."""
        if self._drop_audio:
            return ""
        return keep_language.wrong_language(self._turn_said, self._reply_code(), allowed=self._may_speak, ended=ended)

    def _language_unsure(self) -> bool:
        """The reply's audio waits: no words of it have come yet, or they may begin in the wrong language."""
        code = self._reply_code()
        if self._drop_audio or not code:
            return False
        if not self._turn_said.strip():
            return not self._words_late
        return keep_language.may_be_wrong(self._turn_said, code, allowed=self._may_speak)

    async def _correct_language(self, backend: LiveBackend, speaker: SpeakerStream, found: str, now: float) -> None:
        """A turn in the wrong language is never played. A note asks for the answer again; after a second such turn the
        session starts again with the language pinned, and if that fails too the user is told."""
        self._drift_notes += 1
        self._silence(speaker, cut=True)
        self._turn_said, self._reply = "", ""
        self._ask_voice, self._ask_words = False, ""
        self._owed = bool(self._question)
        self._reply_at, self._nudged = now, False
        unheard = getattr(backend, "drop_reply", None)
        if callable(unheard):
            unheard()  # a session started again is not told these words as something Voxling said
        code, language = self._reply_code(), self._reply_language()
        renew = getattr(backend, "renew", None)
        if self._drift_notes > keep_language.NOTES and not self._renewed and callable(renew):
            system = self._system.replace(language_rule(self._language_code, self._dialect.fixed),
                                          language_rule(code, self._dialect.fixed))
            if renew(system, code):
                self._renewed = self._renewing = True
                return
        if self._renewed or self._drift_notes > keep_language.NOTES_ONLY:
            self._reply_at = None
            self._on_event("status", WRONG_LANGUAGE)
            return
        stop = getattr(backend, "cut_reply", None)  # Gemini stops by itself when a note comes in
        if callable(stop):
            stop()
        await within(backend.send_text(keep_language.drift_note(found, language, self._question)), SEND_S)

    def _silence(self, speaker: SpeakerStream, *, cut: bool = False) -> None:
        """Stop the voice now, and drop what is left of the model's turn."""
        self._held, self._held_at = [], None
        self._voice_waits = False
        if cut or self.voice_queued():
            speaker.flush()
        self._words.finish(cut=True)
        if self._turn_open:
            self._drop_audio = True

    def _barge_in(self, speaker: SpeakerStream) -> None:
        """The user talks over the reply: stop it here, before the provider notices."""
        if self._held or self.voice_queued():
            self._silence(speaker)

    # What ``Sounds`` needs of the conversation.

    @property
    def answering(self) -> bool:
        """An answer is being made, or due: a cough must not cut it."""
        return self._turn_open or self._reply_at is not None

    @property
    def service_hears(self) -> bool:
        """The service says that somebody is speaking."""
        return self._remote_speech

    @property
    def question(self) -> str:
        return self._question

    def reply_code(self) -> str:
        return self._reply_code()

    def asked_something(self) -> bool:
        return asks(self._last_said + " " + self._turn_said)

    def voice_queued(self) -> bool:
        return self._speaker.playing or self._speaker.pending_ms() > 0

    def hold_voice(self) -> bool:
        """Pause the voice (again: a pause ends by itself after a while). False: this speaker can't."""
        hold = getattr(self._speaker, "hold", None)
        if hold is None:
            return False
        self._voice_waits = bool(hold()) or self._voice_waits
        return True

    def resume_voice(self) -> None:
        if self._voice_waits:
            self._voice_waits = False
            self._speaker.resume()

    def stop_voice(self) -> None:
        """There were words: the rest of the answer is dropped."""
        if self._turn_open or self.voice_queued():
            self._silence(self._speaker)

    def forget_sound(self) -> None:
        """It was not the user: the voice goes on, and nothing the user said waits for an answer."""
        self._echo.shut()
        if self._judge is not None:
            self._judge.forget()
        self._detector.reset()
        self._local_speech = self._remote_speech = False
        self._sounds_open = [sound for sound in self._sounds_open if sound.ended is not None]
        self._unheard_at = None
        self._voice_waits = False
        self._speaker.resume()

    def keep_heard(self) -> tuple[str, str]:
        """The service cut the answer, but the voice goes on to its last whole word: (heard, what came after it)."""
        full = " ".join(self._reply.split())
        kept = self._words.cut_off(getattr(self._speaker, "keep", None))
        if kept is None or not full.startswith(kept):
            return full[-160:], ""
        self._reply = kept + " "
        return kept[-160:], " ".join(full[len(kept):].split()[:12])

    def ask(self, note: str) -> None:
        """A note to the model, from a place that can't wait for it."""
        self._send_soon(self._backend.send_text(note))

    def _send_soon(self, sending) -> None:
        async def send() -> None:
            try:
                await within(sending, SEND_S)
            except Exception:
                pass  # the reply that does not come is noticed like any other

        task = asyncio.create_task(send())
        self._notes.add(task)
        task.add_done_callback(self._notes.discard)

    def _show_words(self, line: int, text: str, spoken: int, final: bool) -> None:
        """``SpokenWords``: this much of the line has been heard."""
        if line < 0:
            self._words.follow(None)  # it went wrong: whole sentences from now on
        elif text[:spoken].strip():
            self._show_reply(line, text[:spoken])

    def _show_reply(self, line: int, text: str) -> None:
        if line != self._shown_line:
            self._shown_line = line
            self._on_event("line", str(line))
        self._on_event("reply", " ".join(text.split()))

    def _speech(self, started: bool, now: float, local: bool = True) -> None:
        """A speech detector (this Mac's, or the provider's) heard the user start or stop."""
        if started and not (self._local_speech or self._remote_speech):
            self._talk_at = now
            self._sounds_open.append(_Sound(now, self._question_now(now)))
        if local:
            self._local_speech = started
        else:
            self._remote_speech = started
        if not (self._local_speech or self._remote_speech):
            for sound in self._sounds_open:
                sound.ended = now if sound.ended is None else sound.ended
        self._last_activity = now
        if started:
            self._unheard_at = None
            if local:
                self._turn_end_at = None  # new speech: the microphone goes out again
        elif not (self._local_speech or self._remote_speech) and not self._question and self._input_at is None:
            self._unheard_at = now

    def _heard(self, now: float) -> None:
        """Words of the user's came in: the answer is due after the last of them."""
        self._last_activity = self._input_at = now
        self._unheard_at = self._reply_at = self._turn_end_at = None
        self._nudged = self._after_tool = False

    def _settle(self, line: str, now: float) -> None:
        """The user's line seems whole: an answer to it is due from now on."""
        self._input_at = None
        if not line:
            return
        if keep_language.says_unanswered(line) and (self._question or self._answered):
            self._question = self._question or self._answered
            self._owed = True
        else:
            self._question, self._owed = line, False
        self._spoken_over = self._turn_open
        if self._reply_at is None and (not self._turn_open or self._drop_audio):
            self._reply_at = now

    def _replying(self, now: float) -> None:
        self._last_activity = now
        self._turn_open = True
        self._after_tool = False
        self._reply_at = self._unheard_at = self._turn_end_at = None

    def _play(self, pcm: bytes, speaker: SpeakerStream, now: float) -> bool:
        if self._language_unsure():
            self._held.append(pcm)
            if self._held_at is None:
                self._held_at = now
            # Words that look wrong are never let go by the clock: more of them, or the turn's end, decide.
            if self._turn_said.strip() or now - self._held_at < WORDS_WAIT_S:
                return False
            self._words_late = True
            return self._release(speaker)
        self._release(speaker)
        self._words.play(speaker, pcm)
        return True

    def _release(self, speaker: SpeakerStream) -> bool:
        held, self._held, self._held_at = self._held, [], None
        for pcm in held:
            self._words.play(speaker, pcm)
        if held and self._sounds.waits:
            self.hold_voice()
        return bool(held)

    def _turn_over(self, now: float, interrupted: bool) -> bool:
        """The model's turn ended. True when the question it owed an answer to still has none."""
        said = keep_language.spoken_part(self._turn_said)
        heard, spoken_over = self._turn_open and not self._drop_audio, self._spoken_over
        self._turn_open = self._drop_audio = self._spoken_over = self._words_late = False
        self._turn_said, self._last_said = "", said or self._last_said
        if interrupted and spoken_over and self._reply_at is None:
            self._reply_at = now  # the line that interrupted is still to be answered
        if self._reply_at is not None:
            return False
        if interrupted or not heard:
            self._answered, self._question = self._question or self._answered, ""
            return False
        if said:
            self._drift_notes, self._renewed = 0, False  # an answer in the right language
        if self._spoken == "en" and spoken_language(said) == "en":
            self._english_replies += 1
        owed, self._owed = self._owed, False
        if owed and self._question and keep_language.letters(said) < keep_language.DRIFT_LETTERS:
            self._reply_at, self._nudged = now, True  # asked for once
            return True
        if self._question:
            self._answered, self._question = self._question, ""
        return False

    @staticmethod
    def _book_usage(backend: LiveBackend, usage: LiveUsage, cost: float) -> None:
        if usage.booked:
            return
        tokens_in = (usage.in_text + usage.in_audio + usage.in_image +
                     usage.cached_text + usage.cached_audio + usage.cached_image)
        spending.record("conversation", backend.name, cost, tokens_in=tokens_in,
                        tokens_out=usage.out_text + usage.out_audio)

    async def _receive(self, backend: LiveBackend, speaker: SpeakerStream) -> str:
        loop = asyncio.get_running_loop()
        async for event in backend.events():
            if self._stop_requested.is_set():
                return STOPPED
            instead = self._sounds.event(event, loop.time())
            for each in [event] if instead is None else instead:
                if reason := await self._handle(each, backend, speaker, loop.time()):
                    return reason
            if event.kind == "closed":
                break
            if event.kind != "error":
                self._trouble = ""
        if self._trouble:
            self._on_event("error", self._trouble)  # it did not go on after all
        return fmt("The {service} connection closed.", service=self._service)

    def _said(self, piece: str) -> None:
        """More words of the reply: shown as they are heard, or at once when the speaker can't tell."""
        self._reply = (self._reply + piece)[-4000:]
        if self._words.follows:
            self._words.say(piece, sum(map(len, self._held)) / 48_000)
            if not self._language_unsure():
                self._words.allow()
        elif not self._language_unsure():
            self._show_reply(self._reply_line, self._reply)

    def _spoke(self) -> None:
        self._listen_due = False
        if not self._speaking:
            self._speaking = True
            self._on_event("status", N_("Speaking…"))

    def _is_own_voice(self, line: str) -> bool:
        """The microphone heard the speakers: the line began while Voxling spoke, and these are Voxling's words."""
        return self._over_voice and own_voice(line, f"{self._last_said} {self._turn_said}")

    def _line_begins(self, now: float) -> None:
        """The first words of a line came. They belong to the oldest sound that still has none, so a line is never taken
        for an answer to a question that came up, or was asked, after that sound began."""
        began = self._talk_at if self._talk_at > self._line_end else now
        self._over_voice = self.voice_queued() or began <= self._voice_at + OWN_VOICE_S
        self._sounds_open = [s for s in self._sounds_open if s.ended is None or now - s.ended <= LATE_WORDS_S]
        self._line_question = self._sounds_open[0].question if self._sounds_open else ""

    def _tool_call(self, event, now: float) -> None:
        unheard = self._unheard_at is not None
        self._replying(now)
        # The request is being done: neither a nudge nor a restored connection may ask for it a second time.
        self._answered, self._question = self._question or self._answered, ""
        self._owed = False
        self._open_calls[event.call_id] = True
        if self._on_call is None:
            self._answer_call(event.call_id, event.name, {"ok": False, "error": "There are no tools here."})
            return
        task = asyncio.create_task(self._pass_call(event, unheard))
        self._notes.add(task)
        task.add_done_callback(self._notes.discard)

    async def _handle(self, event, backend: LiveBackend, speaker: SpeakerStream, now: float) -> str:
        """One event from the service. Returns why the conversation ends, or nothing."""
        kind = event.kind
        if kind == "transcript_in":
            if event.text:
                if not self._input.strip():
                    self._line_begins(now)
                self._input = (self._input + event.text)[-4000:]
                line = " ".join(self._input.split())
                if not self._is_own_voice(line):
                    self._heard(now)
                    self._line_shown = True
                    self._on_event("heard", line)
                elif len(line.split()) < 3:
                    self._heard(now)  # too little to tell: it is shown when the line is whole
                else:
                    self._input_at = None
            if event.final:
                line, self._input, self._line_end = " ".join(self._input.split()), "", now
                question, self._line_question = self._line_question if line else "", ""
                self._sounds_open = [sound for sound in self._sounds_open if sound.ended is None]
                own = bool(line) and self._is_own_voice(line)
                if own and len(line.split()) >= 3:
                    log.info("a line that was Voxling's own voice is left out")
                    self._input_at = self._unheard_at = None
                    if self._line_shown:
                        self._on_event("unheard", "")
                    self._line_shown = False
                    return ""
                self._line_shown = False
                self._on_event("answers", question)
                self._on_event("final_unsure" if own else "final_input", line)
                note = self._note_input(line)
                self._settle(line, now)
                send_context = getattr(backend, "send_context", None)
                if note and send_context is not None and self._connected:
                    await within(send_context(note), SEND_S)
        elif kind == "transcript_out":
            if event.text and not self._drop_audio:
                self._replying(now)
                self._asking(words=event.text)
                self._turn_said = (self._turn_said + event.text)[-4000:]
                if found := self._drifted():
                    self._speaking = False
                    await self._correct_language(backend, speaker, found, now)
                    return ""
                self._said(event.text)
                if self._held and not self._language_unsure() and self._release(speaker):
                    self._spoke()
            if event.final and self._turn_said and not self._drop_audio:
                self._turn_said += " "
                self._reply += " "
        elif kind == "audio" and event.audio:
            if self._drop_audio:
                return ""
            self._replying(now)
            self._asking(voice=True)
            if self._play(event.audio, speaker, now):
                self._voice_at = now
                self._spoke()
        elif kind == "activity":
            if not self._sounds.waits:
                self._speech(event.active, now, local=False)
        elif kind == "tool_call":
            self._tool_call(event, now)
        elif kind == "tool_cancel":
            if self._on_cancel is not None:
                self._on_cancel(tuple(event.ids))
            for call_id in event.ids:
                if self._open_calls.pop(call_id, None) is not None:
                    self._gone_calls.add(call_id)
        elif kind in ("interrupted", "turn_complete"):
            interrupted, wrong = kind == "interrupted", ""
            dropped = self._drop_audio
            if interrupted:
                self._held, self._held_at = [], None
                self._voice_waits = False
                speaker.flush()
            elif not self._drop_audio and self._turn_said.strip():
                wrong = self._drifted(ended=True)
            if not interrupted and not wrong:
                self._release(speaker)
                self._words.allow()
                if self._reply and not self._words.follows and not self._drop_audio:
                    self._show_reply(self._reply_line, self._reply)
            self._words.finish(cut=interrupted or bool(wrong) or self._drop_audio)
            self._speaking = False
            self._asked_it(not (interrupted or wrong or dropped))
            if wrong:
                self._turn_open = self._spoken_over = self._words_late = False
                await self._correct_language(backend, speaker, wrong, now)
                return ""
            self._reply = ""
            self._reply_line += 1
            if self._turn_over(now, interrupted) and self._connected:
                note = keep_language.answer_note(self._question, self._reply_language())
                await within(backend.send_text(note), SEND_S)
            self._listen_due = self.voice_queued()
            if not self._listen_due:
                self._on_event("status", N_("Listening…"))
        elif kind == "usage" and event.usage is not None:
            cost = event.usage.cost_usd()
            self._book_usage(backend, event.usage, cost)
            if self._provider == VOXLING:  # a plan has its monthly allowance: no dollars to show or to stop at
                return ""
            self._cost = round(self._cost + cost, 12)
            self._on_event("usage", fmt("Estimated cost ${usd}", usd=f"{self._cost:.4f}"))
            if self._cost >= COST_LIMIT_USD:
                return fmt("Conversation ended at the ${usd} estimated cost limit.", usd=f"{COST_LIMIT_USD:.2f}")
        elif kind == "reconnecting":
            self._connected = False
            if self._disconnected_at is None:
                self._disconnected_at = now
            self._chunks.clear()
            self._speaking = False
            self._forget_turn()
            speaker.flush()
            self._on_event("status", fmt("Reconnecting to {service}.", service=self._service))
        elif kind == "ready":
            await self._ready(event, backend, now)
        elif kind == "error":
            self._provider_error(event.text, event.hint, goes_on=event.retryable)
            if not event.retryable:
                return N_("Conversation ended.")
        return ""

    async def _ready(self, event, backend: LiveBackend, now: float) -> None:
        restoring = self._connection_generation > 0 and not self._connected
        self._connection_generation += 1
        self._connected = True
        self._disconnected_at = None
        self._last_activity = now
        self._on_event("status", N_("Listening…"))
        if restoring and self._question:
            self._reply_at, self._nudged = now, False
        if self._renewing:  # started again with the language pinned: the user's question once more
            self._renewing = False
            speak = self._reply_language()
            note = (keep_language.answer_note(self._question, speak) if self._question
                    else keep_language.report_note(speak))
            await within(backend.send_text(note), SEND_S)
            return
        send_context = getattr(backend, "send_context", None)
        if restoring and not event.fresh and send_context is not None:
            note = self._restore_note()
            if note:
                await within(send_context(note), SEND_S)

    def _forget_turn(self) -> None:
        """The connection dropped: nothing half said or half heard belongs to the next turn."""
        line = " ".join(self._input.split())
        if line:
            self._question = line  # its words arrived whole or not at all; the restore note repeats them
        self._input, self._input_at = "", None
        self._held, self._held_at = [], None
        self._turn_open = self._drop_audio = self._local_speech = self._remote_speech = False
        self._after_tool = False
        self._voice_waits = self._words_late = False
        self._turn_said = self._reply = ""
        self._reply_line += 1
        self._listen_due = False
        self._sounds_open, self._line_question = [], ""
        self._stage = SHOWN
        self._words.finish(cut=True)
        self._reply_at = self._unheard_at = self._turn_end_at = None

    async def _watch(self, backend: LiveBackend, speaker: SpeakerStream, started: float) -> str:
        """Keep the limits, and notice a line that never settles, a noisy room and a missing answer."""
        loop = asyncio.get_running_loop()
        while True:
            now = loop.time()
            busy = speaker.playing or speaker.pending_ms() > 0
            if busy:
                self._voice_at = now
            elif self._listen_due:
                self._listen_due = False
                if self._connected:
                    self._on_event("status", N_("Listening…"))
            if busy or self._open_calls or self._user_asked or self._reply_at is not None:
                self._last_activity = now  # waiting for an answer, for a tool or for the user's yes is not silence
            if now - started >= DURATION_S:
                return N_("Conversation ended at the time limit.")
            if self._disconnected_at is not None:
                if now - self._disconnected_at >= RECONNECT_S:
                    self._on_event("error", fmt("{service} did not reconnect. Check your connection and try again.", service=self._service))
                    return N_("Conversation ended.")
            elif now - self._last_activity >= SILENCE_S:
                return N_("Conversation ended after a period of quiet.")
            else:
                if self._held and not self._turn_said.strip() and now - (self._held_at or now) >= WORDS_WAIT_S:
                    self._words_late = True  # audio with no words at all: nothing to tell its language by
                    self._release(speaker)
                for event in self._sounds.tick(now):
                    await self._handle(event, backend, speaker, now)
                if not self._sounds.waits:
                    await self._watch_reply(backend, busy, now)
            left = min(DURATION_S - (now - started), SILENCE_S - (now - self._last_activity))
            self._words.tick()
            await asyncio.sleep(max(0.01, min(0.05, left)))

    async def _watch_reply(self, backend: LiveBackend, busy: bool, now: float) -> None:
        if self._input_at is not None and now - self._input_at >= TRANSCRIPT_GAP_S:
            # Some providers end the line only when they answer. This is for the reply timer alone:
            # a yes still waits for the provider's own end of the line.
            self._settle(" ".join(self._input.split()), self._input_at)
        talking = self._local_speech or self._remote_speech
        if self._unheard_at is not None and not talking and now - self._unheard_at >= REPLY_S:
            self._unheard_at = None
            self._on_event("status", NOT_HEARD)
        if self._reply_at is None or busy or self._open_calls or (self._turn_open and not self._drop_audio):
            return
        waited = now - self._reply_at
        if talking and self._turn_end_at is None:
            # Speech that began before the line ended and brings no words is the room; later speech is the user.
            if self._talk_at <= self._reply_at and not self._nudged and waited >= TURN_END_S:
                self._turn_end_at = self._reply_at = now
                end = getattr(backend, "end_turn", None)
                await within(end() if callable(end) else backend.send_audio_end(), SEND_S)
        elif not self._nudged and waited >= REPLY_S:
            self._reply_at, self._nudged = now, True
            note = (TOOL_NUDGE if self._after_tool else keep_language.answer_note(self._question, self._reply_language())
                    if self._question else REPLY_NUDGE)
            await within(backend.send_text(note), SEND_S)
        elif self._nudged and waited >= REPLY_GRACE_S:
            self._reply_at = None
            self._on_event("status", NO_ANSWER)


def _consume_exception(task: asyncio.Task) -> None:
    if not task.cancelled():
        task.exception()
