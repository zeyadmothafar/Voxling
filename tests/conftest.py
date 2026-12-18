"""Shared test set-up."""
import pytest


@pytest.fixture(autouse=True)
def _fresh_session_approvals():
    """A mouse approval "for the session" lives as long as the process; each test starts without one."""
    from vayke.brain.executor import forget_session_approvals

    forget_session_approvals()
    yield
    forget_session_approvals()


@pytest.fixture(autouse=True)
def _never_drive_the_real_paint(monkeypatch):
    """draw.picture draws live in a Paint window that is open: no test may drive the user's real Paint.
    Tests of the live route set their own fake on top of this one."""
    from vayke.skills import draw

    def no_live_paint(args, picture, stop):
        raise RuntimeError("tests never draw in a real Paint")

    monkeypatch.setattr(draw, "_live_route", no_live_paint)
    monkeypatch.setattr(draw, "_launch_paint", lambda path: False)
    yield


@pytest.fixture(autouse=True)
def _never_the_real_undo(monkeypatch, tmp_path):
    """Undo (vayke.skills.undo) never reaches the real Recycle Bin or desktop, Office snapshots go to the
    test's own folder, and each test starts with no job to undo."""
    from vayke.brain.undo import JOURNAL
    from vayke.skills import undo

    def no_real_bin(paths, since, until=None):
        raise RuntimeError("tests never restore from the real Recycle Bin")

    def no_real_desktop(positions, sort):
        raise RuntimeError("tests never move the real desktop icons")

    monkeypatch.setattr(undo, "RESTORER", no_real_bin)
    monkeypatch.setattr(undo, "DESKTOP_RESTORER", no_real_desktop)
    folder = tmp_path / "_undo_snapshots"

    def test_undo_dir():
        folder.mkdir(exist_ok=True)
        return folder

    monkeypatch.setattr(undo, "undo_dir", test_undo_dir)
    JOURNAL.clear()
    yield
    JOURNAL.clear()
