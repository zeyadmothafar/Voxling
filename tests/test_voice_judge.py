"""Words or a cough (``voxling.voice.judge``): what goes on to the service, what is dropped, and when the voice waits.

Most tests script what each window sounds like, so they check the rules. The last ones run the real network and
weights on sounds made here from noise and tones: no recording of anybody."""
from __future__ import annotations

import json
import logging

import numpy as np
import pytest

from voxling.voice import judge as jd
from voxling.voice.judge import CHUNK, Heard, SpeechJudge, make_judge

RATE = 16000
WORD, COUGH, UNSURE, ROOM = 9000, 6000, 3000, 20  # the loudest sample of a chunk says what the scripted ear hears
SAYS = {WORD: (0.95, 2.5), COUGH: (0.8, -2.0), UNSURE: (0.7, 0.35), 4500: (0.02, -2.0)}
KNOCK = 4500


class ScriptedVad:
    """Silero's place: the score and the memory follow from the window's loudest sample."""

    def __init__(self) -> None:
        self.memory = np.zeros(1, "float32")
        self.resets = 0

    def reset(self) -> None:
        self.resets += 1
        self.memory = np.zeros(1, "float32")

    def __call__(self, win) -> float:
        peak = float(np.max(np.abs(win))) * 32768
        score, words = SAYS[min(SAYS, key=lambda k: abs(k - peak))] if peak > 500 else (0.01, -2.0)
        self.memory = np.array([words], "float32")
        return score


def judge(vad=None) -> SpeechJudge:
    return SpeechJudge(vad=vad or ScriptedVad(), weights=[1.0], bias=0.0)


_serial = [0]


def piece(kind: int) -> bytes:
    """40 ms of one kind of sound; every piece is different, so a lost or repeated one shows."""
    _serial[0] += 1
    x = np.random.default_rng(_serial[0]).uniform(-1, 1, CHUNK // 2) * kind * 0.98
    x[0] = kind
    return x.astype("<i2").tobytes()


def sound(kind: int, ms: int) -> list[bytes]:
    return [piece(kind) for _ in range(ms // 40)]


def feed(j: SpeechJudge, pieces: list[bytes], **how) -> list[Heard]:
    return [j.feed(p, **how) for p in pieces]


def sent(heard: list[Heard]) -> bytes:
    """What the service gets that is not silence."""
    out = b"".join(h.out for h in heard)
    return b"".join(out[i : i + CHUNK] for i in range(0, len(out), CHUNK) if any(out[i : i + CHUNK]))


def quiet_room(j: SpeechJudge, ms: int = 1000, **how) -> list[bytes]:
    pieces = sound(ROOM, ms)
    feed(j, pieces, **how)
    return pieces


# --------------------------------------------------------------------------- over Voxling's voice


def test_a_word_over_the_voice_is_speech_and_goes_out_whole_from_just_before_it_began():
    j = judge()
    room = quiet_room(j, voice=True)
    word = sound(WORD, 400)
    heard = feed(j, word, voice=True)
    first = next(i for i, h in enumerate(heard) if h.speech)
    assert (first + 1) * 40 <= 120, "decided within 120 ms of the word's start"
    assert [h.speech for h in heard].count(True) == 1 and not any(h.other for h in heard)
    lead = b"".join(room[-SpeechJudge.LEAD :])
    assert sent(heard) == lead + b"".join(word), "every sample of the word once, with the breath before it"
    assert all(h.held_back and not any(h.out) for h in heard[:first])
    assert j.speaking


@pytest.mark.parametrize("ms", [120, 400, 1000])
def test_a_cough_over_the_voice_never_goes_out_and_the_voice_waits_only_for_a_moment(ms):
    j = judge()
    quiet_room(j, voice=True)
    during = feed(j, sound(COUGH, ms), voice=True)
    after = feed(j, sound(ROOM, 600), voice=True)
    assert sent(during + after) == b"" and not any(h.speech for h in during + after)
    assert during[-1].pause, "it may be the user: the voice waits"
    waited = [h.pause for h in after]
    assert not waited[-1] and waited.count(True) * 40 <= SpeechJudge.WAIT_ON_MS + 40, "and soon goes on"
    assert [h.other for h in after].count(True) == 1 and j.counts == {"speech": 0, "other": 1}
    assert all(len(h.out) == CHUNK for h in during + after), "the service's stream of audio goes on without a gap"


def test_a_knock_or_typing_does_not_even_pause_the_voice():
    j = judge()
    quiet_room(j, voice=True)
    heard = []
    for _ in range(6):
        heard += feed(j, sound(KNOCK, 80), voice=True) + feed(j, sound(ROOM, 120), voice=True)
    assert not any(h.pause or h.speech for h in heard) and sent(heard) == b""


def test_a_word_right_after_a_cough_is_heard():
    j = judge()
    quiet_room(j, voice=True)
    heard = feed(j, sound(COUGH, 240) + sound(WORD, 320), voice=True)
    assert any(h.speech for h in heard)
    assert sent(heard).endswith(b"".join(h.out for h in heard[-2:]))


def test_a_long_laugh_does_not_keep_the_voice_silent():
    j = judge()
    quiet_room(j, voice=True)
    heard = feed(j, sound(COUGH, 4000), voice=True)
    paused = [h.pause for h in heard]
    assert paused.count(True) * 40 == SpeechJudge.WAIT_MOST_MS and not any(paused[-20:])
    assert any(h.speech for h in feed(j, sound(WORD, 200), voice=True)), "still listening for words in it"


def test_a_sound_that_was_nearly_a_word_makes_the_second_try_easier_for_a_while():
    def tries(gap_ms: int) -> tuple[bool, bool]:
        j = judge()
        quiet_room(j, voice=True)
        first = feed(j, sound(UNSURE, 280) + sound(ROOM, gap_ms), voice=True)  # evidence between CLOSE and SURE
        second = feed(j, sound(UNSURE, 280), voice=True)
        return any(h.speech for h in first), any(h.speech for h in second)

    assert tries(1000) == (False, True), "the user says it again"
    assert tries(SpeechJudge.AGAIN_MS + 1000) == (False, False)


def test_the_second_cough_of_a_series_does_not_pass_on_one_window():
    """23 Dec 2026: a cough with evidence 2.3 was dropped, and two seconds later the next one passed for speech after
    80 ms, with evidence 2.5 and a single window like a voice."""
    j = judge()
    quiet_room(j, voice=True)
    first = feed(j, sound(UNSURE, 280) + sound(ROOM, 1000), voice=True)
    assert j.counts["other"] == 1 and not any(h.speech for h in first)
    for _ in range(2):
        burst = np.frombuffer(piece(COUGH), "<i2").copy()
        burst[300] = WORD  # one window like a voice
        heard = feed(j, [burst.tobytes(), *sound(COUGH, 240), *sound(ROOM, 600)], voice=True)
        assert not any(h.speech for h in heard) and sent(heard) == b""
    assert any(h.speech for h in feed(j, sound(UNSURE, 280), voice=True)), "a soft word said again still does"


def test_a_sound_without_words_is_forgotten():
    """The service wrote no words down: what comes next is not the rest of what the user says."""
    j = judge()
    quiet_room(j, voice=True)
    feed(j, sound(WORD, 200), voice=True)
    assert j.speaking and j.sounding
    feed(j, sound(ROOM, 80), voice=True)
    assert j.speaking and not j.sounding
    j.forget()
    assert not j.speaking
    cough = feed(j, sound(COUGH, 280) + sound(ROOM, 400), voice=True)
    assert sent(cough) == b"" and not any(h.speech for h in cough)
    assert any(h.speech for h in feed(j, sound(WORD, 200), voice=True))


def test_the_pauses_between_the_users_words_go_on_as_they_are():
    j = judge()
    quiet_room(j, voice=True)
    feed(j, sound(WORD, 200), voice=True)
    rest = sound(ROOM, 400) + sound(UNSURE, 80) + sound(ROOM, 200) + sound(WORD, 200)
    assert [h.out for h in feed(j, rest, strict=True)] == rest


def test_voxling_starting_to_speak_judges_whoever_goes_on_speaking():
    j = judge()
    quiet_room(j)
    feed(j, sound(WORD, 300))
    assert j.speaking
    cough = feed(j, sound(COUGH, 200), voice=True)  # its answer began: a cough now is not the user's next word
    assert sent(cough) == b"" and not any(h.speech for h in cough)
    feed(j, sound(ROOM, 400), voice=True)
    assert any(h.speech for h in feed(j, sound(WORD, 200), voice=True))


def test_the_chunks_the_echo_guard_held_back_come_in_one_piece():
    j = judge()
    feed(j, [bytes(CHUNK)] * 25, voice=True)  # the guard's silence while only Voxling speaks
    held = sound(ROOM, 80) + sound(WORD, 200)
    heard = j.feed(b"".join(held), voice=True)
    assert heard.speech and sent([heard]) == b"".join(held), "each once, and nothing of the guard's silence"


def test_the_network_hears_as_much_before_every_sound():
    """Its memory differs when a sound begins out of nothing, and then the weights don't fit: 81 of 369 coughs, laughs
    and noises were taken for speech instead of 46."""
    class Counting(ScriptedVad):
        def __init__(self) -> None:
            super().__init__()
            self.heard: list[float] = []

        def reset(self) -> None:
            super().reset()
            self.heard = []

        def __call__(self, win) -> float:
            self.heard.append(float(np.max(np.abs(win))) * 32768)
            return super().__call__(win)

    def before(pieces: list[bytes]) -> int:
        vad = Counting()
        j = judge(vad)
        feed(j, pieces + sound(COUGH, 80), voice=True)
        return next(i for i, peak in enumerate(vad.heard) if peak > 500)

    whole = SpeechJudge.LEAD * 40 // 32
    assert before([bytes(CHUNK)] * 30) == before(sound(ROOM, 1200)) == before([]) == whole


# --------------------------------------------------------------------------- Voxling is quiet, or works


def test_a_quiet_room_goes_on_untouched_while_voxling_waits_for_the_user():
    j = judge()
    pieces = sound(ROOM, 2000)
    heard = feed(j, pieces)
    assert [h.out for h in heard] == pieces and not any(h.held_back or h.pause for h in heard)


@pytest.mark.parametrize("kind", [COUGH, KNOCK])
def test_a_cough_or_a_knock_in_the_quiet_opens_nothing(kind):
    j = judge()
    quiet_room(j)
    heard = feed(j, sound(kind, 480))
    assert sent(heard) == b"" and all(h.held_back for h in heard) and not any(h.pause for h in heard)


def test_a_word_in_the_quiet_goes_on_sooner_than_over_the_voice():
    j = judge()
    quiet_room(j)
    word = sound(WORD, 320)
    heard = feed(j, word)
    assert any(h.speech for h in heard[:2]) and sent(heard).endswith(b"".join(word))


def test_what_it_cannot_tell_goes_on_when_voxling_waits_for_the_user_but_not_while_it_works():
    soft = sound(UNSURE, 120)  # a soft, short "yes"
    waiting, working = judge(), judge()
    quiet_room(waiting)
    quiet_room(working, strict=True)
    after = sound(ROOM, 400)
    assert b"".join(soft) in sent(feed(waiting, soft + after))
    heard = feed(working, soft + after, strict=True)
    assert sent(heard) == b"" and not any(h.pause for h in heard), "there is no voice to pause"


def test_a_sound_that_goes_on_and_on_is_left_to_the_service():
    j = judge()
    quiet_room(j)
    heard = feed(j, sound(COUGH, 3000))
    assert sent(heard) and not any(h.speech for h in heard)


def test_a_fan_that_starts_becomes_the_room():
    j = judge()
    quiet_room(j)
    feed(j, sound(KNOCK, 5000))
    fan = sound(KNOCK, 400)
    assert [h.out for h in feed(j, fan)] == fan


# --------------------------------------------------------------------------- when something is wrong


def test_if_judging_fails_everything_is_heard_as_before(caplog):
    class Broken(ScriptedVad):
        def __call__(self, win):
            if np.max(np.abs(win)) * 32768 > 8000:
                raise RuntimeError("broken")
            return super().__call__(win)

    j = judge(Broken())
    quiet_room(j, voice=True)
    start, rest = sound(COUGH, 40), sound(WORD, 200)
    with caplog.at_level(logging.WARNING, logger="voxling.voice.judge"):
        heard = feed(j, start + rest, voice=True)
    assert not j.active and sent(heard).endswith(b"".join(start + rest)), "what was held back goes out with the rest"
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


def test_muting_forgets_the_sound_under_way():
    j = judge()
    quiet_room(j, voice=True)
    feed(j, sound(COUGH, 120), voice=True)
    j.reset()
    assert not j.speaking and j.evidence == 0.0 and sent(feed(j, sound(ROOM, 400), voice=True)) == b""


def test_without_its_files_there_is_no_judge(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(jd, "WEIGHTS_PATH", tmp_path / "gone.json")
    with caplog.at_level(logging.WARNING, logger="voxling.voice.judge"):
        assert make_judge() is None
    assert "not available" in caplog.text


# --------------------------------------------------------------------------- the real network and weights


def _pcm(x: np.ndarray, peak: float = 0.35) -> list[bytes]:
    x = x / np.max(np.abs(x)) * peak * 32767
    x = np.concatenate([x, np.zeros(-len(x) % (CHUNK // 2))])
    raw = np.rint(x + np.random.default_rng(0).standard_normal(len(x)) * 15).astype("<i2").tobytes()
    return [raw[i : i + CHUNK] for i in range(0, len(raw), CHUNK)]


def _band(x: np.ndarray, lo: float, hi: float) -> np.ndarray:
    f = np.fft.rfft(x)
    k = np.fft.rfftfreq(len(x), 1 / RATE)
    return np.fft.irfft(f / (1 + (lo / np.maximum(k, 1)) ** 4) ** 0.5 / (1 + (k / hi) ** 4) ** 0.5, len(x))


def _formants(x: np.ndarray) -> np.ndarray:
    """Through a mouth: resonances of an open vowel."""
    out = np.zeros(len(x))
    for freq, width, gain in ((650, 110, 1.0), (1150, 140, 0.7), (2500, 220, 0.3)):
        n = np.arange(int(0.05 * RATE))
        ring = np.exp(-np.pi * width * n / RATE) * np.sin(2 * np.pi * freq * n / RATE)
        out += gain * np.convolve(x, ring)[: len(x)]
    return out


def _dry_cough(rng) -> np.ndarray:
    n = int(0.28 * RATE)
    t = np.arange(n) / RATE
    return _band(rng.standard_normal(n), 400, 3500) * np.minimum(1, t / 0.003) * np.exp(-t / 0.07)


def _knocks(rng) -> np.ndarray:
    t = np.arange(int(0.2 * RATE)) / RATE
    one = (np.sin(2 * np.pi * 135 * t) + 0.6 * np.sin(2 * np.pi * 350 * t)) * np.exp(-t / 0.03)
    return np.concatenate([one + rng.standard_normal(len(t)) * 0.2 * np.exp(-t / 0.004) for _ in range(3)])


def _typing(rng) -> np.ndarray:
    x = np.zeros(int(1.2 * RATE))
    for at in np.cumsum(rng.uniform(0.09, 0.2, 7)):
        i = int(at * RATE)
        n = min(600, len(x) - i)
        if n > 0:
            x[i : i + n] += _band(rng.standard_normal(600), 900, 7000)[:n] * np.exp(-np.arange(n) / 90)
    return x + 1e-6


def _cup(rng) -> np.ndarray:
    t = np.arange(int(0.4 * RATE)) / RATE
    return sum(g * np.sin(2 * np.pi * f * t) for f, g in ((2200, 1), (3900, 0.7), (5800, 0.4))) * np.exp(-t / 0.08)


def _syllables(rng) -> np.ndarray:
    """Speech-like: a gliding voice through a mouth, four syllables without words."""
    n = int(0.8 * RATE)
    t = np.arange(n) / RATE
    phase = np.cumsum(125 + 25 * np.sin(2 * np.pi * 1.1 * t)) / RATE
    glottis = (phase % 1 < 0.12).astype(float) - 0.12
    return _formants(glottis + 0.02 * rng.standard_normal(n)) * (0.35 + 0.65 * np.sin(np.pi * 5 * t) ** 2)


@pytest.mark.parametrize("make", [_dry_cough, _knocks, _typing, _cup])
@pytest.mark.parametrize("seed", [1, 2])
def test_real_weights_drop_a_cough_knocks_typing_and_a_cup(make, seed):
    rng = np.random.default_rng(seed)
    for how in ({"voice": True}, {}):
        j = make_judge()
        assert j is not None
        heard = []
        for p in _pcm(np.full(RATE, 1e-9) + rng.standard_normal(RATE) * 1e-9, 0.0005) + _pcm(make(rng)):
            heard.append(j.feed(p, **how))
        assert not any(h.speech for h in heard), f"{make.__name__} was taken for speech"


def test_real_weights_hear_a_voice():
    rng = np.random.default_rng(4)
    j = make_judge()
    heard = [j.feed(p, voice=True) for p in _pcm(_syllables(rng))]
    said = next((i for i, h in enumerate(heard) if h.speech), None)
    assert said is not None and (said + 1) * 40 <= 480


def test_the_shipped_weights_are_whole():
    data = json.loads(jd.WEIGHTS_PATH.read_text(encoding="utf-8"))
    assert len(data["weights"]) == 128 and isinstance(data["bias"], float) and "speech_judge_bench" in data["about"]
