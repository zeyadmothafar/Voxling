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
def _private_spending_ledger(tmp_path_factory):
    """Paid calls made in tests are booked in a throwaway ledger, never in the user's data folder."""
    from vayke.core import spending

    old = spending.use_ledger(spending.Ledger(tmp_path_factory.mktemp("spending")))
    yield
    spending.use_ledger(old)
