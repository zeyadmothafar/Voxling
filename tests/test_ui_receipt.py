"""The receipt on screen: under the last message in the panel (a typed job's task card, or its own card for a
Live request) and with the run in the History window. Offscreen Qt, a temporary VOXLING_HOME, English."""
from __future__ import annotations

import time

from voxling.brain.history import RunLog
from voxling.ui.history import HistoryWindow, receipts_from_rows
from voxling.ui.panel import Panel
from voxling.ui.receipt_view import MAX_ROWS, ReceiptView

from tests.test_ui_shell import Spy, app, ctx, english, home, is_shown, keep, pump, task  # noqa: F401 - fixtures

RECEIPT = {
    "id": "r1", "practice": False, "undo": "ready", "summary": "2 changes (1 checked), 1 not done.",
    "changed": [{"text": "Move report.pdf to Desktop.", "checked": True, "undo": True},
                {"text": 'Type "hello" into Notepad', "checked": False, "undo": False}],
    "not_done": [{"text": "Move notes to the Recycle Bin.", "why": "You did not allow this step.", "refused": True}],
    "would": [], "where": [r"C:\Users\Sam\Desktop"],
}
PRACTICE = {"id": "r2", "practice": True, "undo": "none", "changed": [], "not_done": [], "where": [],
            "would": [{"text": "Move report.pdf to Desktop."}, {"text": "Turn the volume up"}]}


def test_a_finished_job_shows_its_receipt_under_the_message_with_an_undo_button(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    undo = Spy(ctx.bridge.undoRequested)
    card = panel.task_card
    ctx.bridge.taskChanged.emit(task("running"))
    assert card.receipt.isHidden()
    ctx.bridge.taskChanged.emit(task("done", summary="Moved it.", receipt=RECEIPT))
    view = card.receipt
    assert is_shown(view) and view.heading.text() == "What changed"
    texts = view.texts()
    assert "Move report.pdf to Desktop." in texts and view.rows()[0].toolTip() == "Checked"
    assert texts[1] == 'Type "hello" into Notepad'  # a checked change that can be undone needs no note
    assert 'Type "hello" into Notepad' in texts and "Not confirmed  ·  Can't be undone" in texts
    assert "Not done, or still needs you" in texts and "You did not allow this step." in texts
    assert "Where to find it" in texts and r"C:\Users\Sam\Desktop" in texts
    assert is_shown(view._foot) and view.undo.isEnabled()
    assert is_shown(view.undo_note)  # some of it cannot be undone: said beside the button
    view.undo.click()
    assert undo.last == ("Undo that",) and not view.undo.isEnabled()


def test_a_job_with_nothing_to_undo_has_no_undo_button(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    receipt = dict(RECEIPT, undo="none", changed=[dict(RECEIPT["changed"][1])])
    ctx.bridge.taskChanged.emit(task("done", receipt=receipt))
    assert is_shown(panel.task_card.receipt) and panel.task_card.receipt._foot.isHidden()


def test_a_practice_receipt_says_would_have_and_offers_no_undo(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    ctx.bridge.taskChanged.emit(task("done", mode="dry-run", receipt=PRACTICE))
    view = panel.task_card.receipt
    assert view.heading.text() == "Practice: nothing was changed. Voxling would have:"
    assert view.texts() == ["Move report.pdf to Desktop.", "Turn the volume up"]
    assert view._foot.isHidden()


def test_an_undo_receipt_says_what_was_put_back(app, ctx, keep):
    view = ReceiptView()
    keep(view)
    view.set_receipt({"id": "u", "undo_run": True, "undo": "none", "would": [], "where": [], "not_done": [],
                      "changed": [{"text": "Move report.pdf back to Documents.", "checked": True, "undo": False}]})
    assert view.heading.text() == "What was put back"
    assert "Can't be undone" not in " ".join(view.texts()) and view._foot.isHidden()


def test_long_receipts_are_compact(app, ctx, keep):
    view = ReceiptView()
    keep(view)
    many = [{"text": f"Rename file {i}", "checked": True, "undo": True} for i in range(MAX_ROWS + 4)]
    view.set_receipt(dict(RECEIPT, changed=many, not_done=[], where=[]))
    assert sum(1 for r in view.rows() if r.toolTip() == "Checked") == MAX_ROWS and "and 4 more" in view.texts()
    view.set_receipt(dict(RECEIPT, changed=[{"text": "Turn the volume up", "checked": True, "undo": True,
                                             "count": 5}], not_done=[], where=[]))
    assert view.texts()[0] == "Turn the volume up (5 times)"


def test_a_live_requests_receipt_shows_in_its_own_card_until_a_newer_job(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    undo = Spy(ctx.bridge.undoRequested)
    assert panel.live_receipt.isHidden()
    ctx.bridge.receiptReady.emit(RECEIPT)
    pump(app)
    assert is_shown(panel.live_receipt) and "Move report.pdf to Desktop." in panel.live_receipt.view.texts()
    panel.live_receipt.view.undo.click()
    assert undo.last == ("Undo that",)
    ctx.bridge.taskChanged.emit(dict(task("running"), id="t-9"))
    assert panel.live_receipt.isHidden()


def test_the_history_window_shows_the_receipt_of_a_run(app, ctx, keep):
    log = RunLog("Move the report to the desktop", "background", "gemini:x")
    log.event("step", raw='do files.move {}', ok=True)
    log.event("receipt", **RECEIPT)
    log.close("done", "Moved it.", checked=True)
    hist = HistoryWindow(ctx)
    keep(hist)
    pump(app)
    assert len(hist.receipt_views) == 1
    view = hist.receipt_views[0]
    assert view.heading.text() == "What changed" and "Move report.pdf to Desktop." in view.texts()
    assert view._foot.isHidden(), "only the last job can be undone: never from History"
    assert hist.steps.texts() and all("receipt" not in t.casefold() for t in hist.steps.texts())


def test_a_conversation_run_shows_each_requests_receipt():
    rows = [{"kind": "start", "t": time.time()}, {"kind": "receipt", **RECEIPT},
            {"kind": "receipt", **dict(RECEIPT, id="r9")}, {"kind": "receipt", **dict(RECEIPT, where=["X"])}]
    out = receipts_from_rows(rows)
    assert [r["id"] for r in out] == ["r9", "r1"] and out[1]["where"] == ["X"]  # the newer of r1 replaces it
