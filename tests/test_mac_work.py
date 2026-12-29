"""Test typed worker request boundaries with fake capture and guidance."""
import pytest

from voxling.core.types import Display, Frame
from voxling.mac import live, work
from voxling.mac.guide import Answer


ATTACHMENT = Frame(b"synthetic-jpeg", 100, 100, (0, 0, 100, 100))


def test_typed_worker_passes_only_explicit_request_data(monkeypatch):
    received, answers = [], []

    async def ask(*args, **kwargs):
        received.append((args, kwargs))
        return Answer("Here is the explanation.")

    monkeypatch.setattr(work, "ask", ask)
    monkeypatch.setattr(work, "MacCapture", lambda: pytest.fail("Unexpected screen capture"))
    request = work.Request(
        "test-key", "What is this?", None, "ar", provider="openai", context="My preference", attachment=ATTACHMENT
    )
    request.answer.connect(answers.append)
    request.run()
    assert received[0][1].pop("past") == () and callable(received[0][1].pop("use"))
    assert received == [
        (("test-key", "What is this?", None),
         {"provider": "openai", "language": "ar", "context": "My preference", "attachment": ATTACHMENT})
    ]
    assert answers == [Answer("Here is the explanation.")]
    assert request._key == request._context == ""
    assert request._question is request._attachment is None


@pytest.mark.parametrize(
    ("question", "display", "message"),
    [
        (None, None, "Attach images to a typed question."),
        ("Where?", Display(1, 0, 0, 100, 100), "Choose either screen sharing or an attached image for this question."),
    ],
)
def test_attachment_conflicts_never_start_capture_or_assistance(monkeypatch, question, display, message):
    monkeypatch.setattr(work, "ask", lambda *args, **kwargs: pytest.fail("Unexpected typed assistance"))
    monkeypatch.setattr(work, "MacCapture", lambda: pytest.fail("Unexpected screen capture"))
    monkeypatch.setattr(live, "LiveGuide", lambda *args, **kwargs: pytest.fail("Unexpected voice assistance"))
    updates = []
    request = work.Request("test-key", question, display, "en", attachment=ATTACHMENT)
    request.update.connect(lambda kind, text: updates.append((kind, text)))
    request.run()
    assert updates == [("error", message)]
