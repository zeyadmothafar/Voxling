"""A folder that opened is said to be open (27 Dec 2026: it opened, and the voice said it could not verify it).

``files.open`` looks for the File Explorer window that shows the folder; and when the voice did say that it could not
verify a change, a later reading that finds it is told to the user. Stand-ins only: no window, no Explorer, no model."""
from __future__ import annotations

import asyncio
import re

import pytest

from voxling.brain.evidence import CHECKED_LABEL, UNCONFIRMED_LABEL, skill_verdict
from voxling.brain.live import done_claim
from voxling.skills import end_state, files
from voxling.skills.runner import SkillRunner

from tests import test_live_session as live
from tests import test_verified_completion as contract


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "data"))
    for name in ("Desktop", "Documents", "Downloads", "Pictures"):
        (tmp_path / name).mkdir()
    (tmp_path / "Downloads" / "Holiday").mkdir()
    (tmp_path / "Documents" / "Holiday").mkdir()  # another folder of the same name
    return tmp_path


class Explorer:
    """File Explorer: the folders its windows show, and how many looks it takes until a new one shows."""

    def __init__(self, monkeypatch, *, shown=(), after: int | None = 0):
        self.windows, self.after, self.opened, self.looks = list(shown), after, [], 0
        monkeypatch.setattr(files, "OPENER", self.open)
        monkeypatch.setattr(files, "FOLDERS_SHOWN", self.folders)
        monkeypatch.setattr(files, "FOLDER_SHOWN_S", 0.5)

    def open(self, path):
        self.opened.append(path)
        return True, ""

    def folders(self, timeout_s):
        self.looks += 1
        if self.opened and self.after is not None and self.looks > self.after:
            return [*self.windows, *self.opened]
        return list(self.windows)


def _open(home, path="Downloads\\Holiday") -> dict:
    from voxling.core.config import Settings

    return asyncio.run(SkillRunner(Settings(), home=home).call("files.open", {"path": path}, mode="background"))


@pytest.mark.parametrize("after", [0, 2])
def test_a_folder_that_opens_and_is_shown_is_proved(home, monkeypatch, after):
    explorer = Explorer(monkeypatch, after=after)  # its window may take a moment
    out = _open(home)
    assert explorer.opened == [home / "Downloads" / "Holiday"]
    assert out["ok"] and out["verified"] is True and "Holiday" in out["seen"]
    assert "unconfirmed" not in out["data"]  # the note that made the voice say it could not verify it
    assert skill_verdict(out) is True


def test_a_folder_whose_window_never_shows_stays_unconfirmed(home, monkeypatch):
    explorer = Explorer(monkeypatch, after=None)
    out = _open(home)
    assert len(explorer.opened) == 1, "opened once, however long its window takes"
    assert out["ok"] and out.get("verified") is None and "unconfirmed" in out["data"]
    assert skill_verdict(out) is False


def test_another_folder_in_explorer_proves_nothing(home, monkeypatch):
    other = home / "Documents" / "Holiday"  # the same name, another place
    Explorer(monkeypatch, shown=[other, home / "Downloads"], after=None)
    assert _open(home).get("verified") is None
    Explorer(monkeypatch, shown=[other], after=0)
    assert _open(home)["verified"] is True  # ... and does not hide the one that opened


def test_the_spelling_of_the_folder_does_not_matter(home, monkeypatch):
    Explorer(monkeypatch, shown=[str(home / "Downloads" / "Holiday").upper() + "\\"], after=None)
    assert _open(home)["verified"] is True


def test_a_file_keeps_the_proof_it_had(home, monkeypatch):
    (home / "Documents" / "notes.txt").write_text("x")
    explorer = Explorer(monkeypatch)
    out = _open(home, "Documents\\notes.txt")
    assert out["ok"] and out.get("verified") is None and explorer.looks == 0


@pytest.mark.parametrize("where, there", [("Downloads", True), ("Documents", None)])
def test_the_reading_at_the_end_asks_which_folder_it_is(home, monkeypatch, where, there):
    """It looked for the name in any window's title: a web page or another folder of that name passed."""
    path = home / "Downloads" / "Holiday"
    Explorer(monkeypatch, shown=[home / where / "Holiday"])
    step = end_state.Step("files.open", {"path": str(path)}, {"ok": True, "status": "done", "data": {
        "path": str(path), "kind": "folder", "unconfirmed": "not read back"}})

    async def call(name, args):
        raise AssertionError("no window's title is needed for a folder")

    assert asyncio.run(end_state.read_again(step, call, 0.0)) is there


# --------------------------------------------------------------------------- the voice


@pytest.mark.parametrize("text", [
    "I've opened the folder, but I couldn't verify it on screen.", "I can\u2019t confirm that it opened.",
    "Abrí la carpeta, pero no pude verificarlo.", "J'ai ouvert le dossier, mais je n'ai pas pu le vérifier.",
    "Ik heb de map geopend, maar ik kon het niet controleren.", "فتحت المجلد بس ما قدرت أتأكد."])
def test_words_that_doubt_are_noticed(text):
    assert done_claim.may_doubt(text)


@pytest.mark.parametrize("text", ["I've opened the folder.", "La carpeta está abierta.", "Le dossier est ouvert.",
                                  "De map is open.", "المجلد مفتوح."])
def test_plain_words_ask_nothing_more(text):
    assert not done_claim.may_doubt(text)


class _Doubting:
    """The judge: the request is finished, and the voice said that it could not verify it."""

    def __init__(self, claims=0.9, doubted=0.9, unfinished=0.1):
        self.asked, self.yes = [], {"unfinished": unfinished, "claims_done": claims, "doubted": doubted}

    async def ask(self, jpeg, context, questions):
        from voxling.brain.decide import Answer

        self.asked.append([q.key for q in questions])
        return {q.key: Answer("yes_no", yes=self.yes.get(q.key, 0.5), confidence=0.9) for q in questions}


def _told(h) -> list[str]:
    return [t for t in h.backend.texts if t.startswith("(Voxling: you told the user you could not verify it.")]


def _opened(path, **more) -> dict:
    return {"ok": True, "status": "done", "skill": "files.open", "summary": 'Opened the folder "Holiday".',
            "data": {"path": str(path), "kind": "folder", "unconfirmed": "not read back"}, **more}


def _say_the_step(skills) -> None:
    """The step's own sentence, as the real runner makes it."""
    skills.describe = lambda name, args: "Open Downloads\\Holiday."


async def _voice(home, judge, result, said, screen="unsure"):
    h, _judge = contract._live()
    h.deps.decider = lambda: judge
    checks = []

    async def call(name, args):
        return result

    async def check(args):
        checks.append(args)
        return {"answer": screen, "why": "The folder is in front."}

    h.session.tools.call, h.session.tools.check = call, check
    _say_the_step(h.session.tools.skills)
    await h.session.start()
    await live.say_line(h, "Open the Holiday folder in my downloads")
    h.backend.push(live.LiveEvent("tool_call", call_id="s1", name="skill", args={
        "name": "files.open", "args": {"path": result["data"]["path"]}}))
    await live.until(lambda: h.backend.result("s1") is not None)
    await contract._claim_done(h, judge, said)
    return h, checks


DOUBT = "I've opened the Holiday folder, but I couldn't verify it on screen."


@pytest.mark.parametrize("claims", [0.9, 0.1])
def test_a_doubt_that_a_reading_settles_is_told_once(home, monkeypatch, claims):
    path = home / "Downloads" / "Holiday"
    Explorer(monkeypatch, shown=[path])

    async def main():
        judge = _Doubting(claims)
        h, checks = await _voice(home, judge, _opened(path), DOUBT)
        assert judge.asked[0] == ["unfinished", "claims_done", "doubted"]
        assert not checks, "it was read back: no picture is needed"
        assert len(_told(h)) == 1 and "Holiday" in _told(h)[0]
        assert ("done", CHECKED_LABEL) in contract._states(h.ev) and h.session._history.outcome == "done"
        await contract._claim_done(h, judge, "I couldn't verify it before; the folder is open.")
        assert len(_told(h)) == 1  # never a second time
        await h.session.stop()

    live.run(main())


def test_a_doubt_about_a_step_that_was_proved_is_put_right(home):
    async def main():
        result = _opened(home / "Downloads" / "Holiday", verified=True, seen="a File Explorer window shows it")
        del result["data"]["unconfirmed"]
        h, checks = await _voice(home, _Doubting(), result, DOUBT)
        assert len(_told(h)) == 1 and not checks
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("claims", [0.9, 0.1])
def test_what_nothing_can_prove_stays_said_as_it_was(home, monkeypatch, claims):
    path = home / "Downloads" / "Holiday"
    Explorer(monkeypatch, shown=[home / "Documents" / "Holiday"])

    async def main():
        h, checks = await _voice(home, _Doubting(claims), _opened(path), DOUBT)
        assert len(checks) == 1 and not _told(h)
        assert not contract._unconfirmed_texts(h), "the user has heard it already"
        assert ("done", CHECKED_LABEL) not in contract._states(h.ev)
        assert ("paused", UNCONFIRMED_LABEL) in contract._states(h.ev)
        assert h.session._history.outcome == "unconfirmed"
        await h.session.stop()

    live.run(main())


def test_no_doubt_no_note(home, monkeypatch):
    path = home / "Downloads" / "Holiday"
    Explorer(monkeypatch, shown=[path])

    async def main():
        judge = _Doubting()
        h, _checks = await _voice(home, judge, _opened(path), "The Holiday folder is open.")
        assert judge.asked[0] == ["unfinished", "claims_done"] and not _told(h)
        await h.session.stop()

    live.run(main())


def test_the_note_keeps_the_language():
    """Every note sent to the model in a conversation ends with the language to keep."""
    import inspect

    from voxling.brain.live import session

    source = inspect.getsource(session.LiveSession._tell_proven)
    assert re.search(r"PROVEN_AFTER_TEXT\.format\(.*\) \+ self\._language_reminder\(\)", source)
