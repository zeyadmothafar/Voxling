"""Shared test set-up."""
import pytest


@pytest.fixture(autouse=True)
def _fresh_session_approvals():
    """A mouse approval "for the session" lives as long as the process; each test starts without one."""
    from vayke.brain.executor import forget_session_approvals

    forget_session_approvals()
    yield
    forget_session_approvals()
