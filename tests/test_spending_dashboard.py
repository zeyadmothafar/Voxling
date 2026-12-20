"""The spending window and the subscriber's view: adding up the ledger (days, kinds, services, the
costliest conversations, the month-end estimate), the CSV export, the empty and local-only states,
a Voxling subscription seen through a fake status (shares, hours left, the reset date, no dollars),
and who counts as a subscriber. Offscreen only; every ledger lives in a temporary folder."""
from __future__ import annotations

import csv
import io
import re
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxling.core import spending, spending_report as R, subscription as S
from voxling.core.config import Settings
from voxling.win.credentials import MemorySecretStore


def at(y, mo, d, h=12, mi=0, s=0) -> float:
    return time.mktime((y, mo, d, h, mi, s, 0, 0, -1))


NOW = at(2026, 12, 20, 15)


class Clock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def folder(tmp_path):
    R.month_cache().clear()
    return tmp_path / "spending"


@pytest.fixture
def sample(folder):
    """A small December, and one November day: two conversations with ids, one older one without, a picture,
    checks and a typed task."""
    clock = Clock(at(2026, 11, 28, 10))
    book = spending.Ledger(folder, clock=clock)
    book.record("task", "gemini:gemini-3.5-flash-lite", 0.40)
    a = at(2026, 12, 2, 9, 0)  # 10 minutes, $1.00 in turns, a picture and a check inside it
    for i in range(5):
        clock.t = a + 120 * (i + 1)
        book.record("conversation", "gemini-live:gemini-4-live", 0.20, conversation=a)
    clock.t = a + 300
    book.record("image", "gemini:gemini-nano-banana-3", 0.04, conversation=a)
    book.record("check", "google:gemini-decision-2", 0.01, conversation=a)
    b = at(2026, 12, 10, 18, 0)  # 30 minutes, $0.60
    for i in range(3):
        clock.t = b + 600 * (i + 1)
        book.record("conversation", "gemini-live:gemini-4-live", 0.20, conversation=b)
    old = at(2026, 12, 15, 8, 0)  # an older line without "c": turns 1 minute apart, then a long pause
    for i, gap in enumerate((0, 60, 120, 3600)):
        clock.t = old + gap
        book.record("conversation", "gemini-live:gemini-4-live", 0.05, conversation=0)
    clock.t = at(2026, 12, 20, 11)
    book.record("task", "gemini:gemini-3.5-flash-lite", 0.10)
    return book


# --------------------------------------------------------------------------- adding up


def test_this_month_adds_up_days_kinds_services_and_conversations(sample, folder):
    rep = R.report(R.this_month(NOW), folder, NOW)
    assert rep.view == R.View("month", "2026-12") and rep.current
    assert rep.total == pytest.approx(1.00 + 0.05 + 0.60 + 0.20 + 0.10)
    assert rep.today_usd == pytest.approx(0.10)
    assert len(rep.days) == 31 and rep.elapsed_days == 20
    assert rep.days[1].usd == pytest.approx(1.05) and rep.days[19].usd == pytest.approx(0.10)
    assert all(d.ahead for d in rep.days[20:]) and not rep.days[19].ahead
    assert [p.key for p in rep.by_kind] == ["conversation", "task", "image", "check"]
    assert rep.by_kind[0].usd == pytest.approx(1.80) and rep.by_kind[0].share == pytest.approx(1.80 / rep.total)
    assert sum(p.share for p in rep.by_kind) == pytest.approx(1.0)
    top = rep.by_model[0]
    assert (top.service, top.model) == ("Google", "gemini-4-live") and top.usd == pytest.approx(1.80)
    assert {p.service for p in rep.by_model} == {"Google"}
    assert rep.per_day == pytest.approx(rep.total / 20)


def test_conversations_are_grouped_and_the_costliest_come_first(sample, folder):
    rep = R.report(R.this_month(NOW), folder, NOW)
    convs = rep.conversations
    assert len(convs) == 4  # two with ids, the older one split by its long pause into two
    first = convs[0]
    assert first.started == at(2026, 12, 2, 9, 0) and first.usd == pytest.approx(1.05) and first.seconds == 600
    assert convs[1].usd == pytest.approx(0.60) and convs[1].seconds == 1800
    old = sorted((c for c in convs if c.started >= at(2026, 12, 15, 0)), key=lambda c: c.started)
    assert [round(c.usd, 2) for c in old] == [0.15, 0.05] and old[0].seconds == 120
    assert rep.per_conversation == pytest.approx(rep.conversation_usd / 4)
    hours = (600 + 1800 + 120 + 0) / 3600
    assert rep.per_hour == pytest.approx(rep.conversation_usd / hours)
    assert rep.top_conversations(2) == convs[:2]


def test_the_month_end_estimate_follows_this_months_pace(sample, folder):
    rep = R.report(R.this_month(NOW), folder, NOW)
    assert rep.month_end == pytest.approx(rep.total + rep.per_day * 11)
    past = R.report(R.View("month", "2026-11"), folder, NOW)
    assert past.month_end is None and not past.current
    assert past.total == pytest.approx(0.40) and past.busiest.day == date(2026, 11, 28)
    assert past.elapsed_days == 30


def test_the_last_30_days_reach_into_last_month(sample, folder):
    rep = R.report(R.View("last30"), folder, NOW)
    assert rep.first == date(2026, 11, 21) and rep.last == date(2026, 12, 20) and len(rep.days) == 30
    assert rep.total == pytest.approx(0.40 + 1.05 + 0.60 + 0.20 + 0.10)
    assert rep.month_end is None


def test_views_list_this_month_the_last_30_days_and_earlier_months(sample, folder):
    assert [v.id for v in R.views(folder, NOW)] == ["month:2026-12", "last30", "month:2026-11"]
    assert R.months_on_disk(folder) == ["2026-12", "2026-11"]


def test_a_year_of_records_is_read_once_and_then_held(folder):
    folder.mkdir(parents=True)
    for month in range(1, 13):
        lines = []
        for day in range(1, 29):
            for k in range(40):
                t = at(2026, month, day, 9) + k * 30
                lines.append(spending.Charge(t, "conversation", "gemini-live:gemini-4-live", 0.01, conversation=t - k * 30).line())
        (folder / f"2026-{month:02d}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    cache = R.month_cache()
    reads = cache.reads
    started = time.perf_counter()
    for view in R.views(folder, NOW):
        R.report(view, folder, NOW)
    first = time.perf_counter() - started
    assert cache.reads - reads == 12, "each month's file is read once"
    started = time.perf_counter()
    for view in R.views(folder, NOW):
        R.report(view, folder, NOW)
    again = time.perf_counter() - started
    assert cache.reads - reads == 12, "nothing is read again while the files stay the same"
    assert first < 5.0 and again < 0.25, (first, again)
    rep = R.report(R.View("month", "2026-06"), folder, NOW)
    assert rep.calls == 28 * 40 and len(rep.conversations) == 28


def test_a_new_charge_is_seen_at_once(sample, folder):
    before = R.report(R.this_month(NOW), folder, NOW).total
    sample.clock.t = at(2026, 12, 20, 14)
    sample.record("image", "gemini:gemini-nano-banana-3", 0.04)
    assert R.report(R.this_month(NOW), folder, NOW).total == pytest.approx(before + 0.04)


def test_a_conversation_marks_its_charges_through_the_context(folder):
    import contextvars

    book = spending.Ledger(folder, clock=lambda: at(2026, 12, 20, 9, 1))

    def inside() -> None:
        spending.set_conversation(at(2026, 12, 20, 9))
        book.record("conversation", "gemini-live:gemini-4-live", 0.1)
        book.record("check", "google:gemini-decision-2", 0.01)

    contextvars.copy_context().run(inside)
    book.record("task", "gemini:gemini-3.5-flash-lite", 0.02)  # outside the conversation
    lines = (folder / "2026-12.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [spending.Charge.parse(t) for t in lines]
    assert [r.conversation for r in rows] == [at(2026, 12, 20, 9)] * 2 + [0.0]
    assert '"c":' in lines[0] and '"c":' not in lines[2]


def test_service_names_come_from_the_model_prefix():
    assert R.service_of("gemini-live:gemini-4-live") == ("Google", "gemini-4-live")
    assert R.service_of("openai-realtime:gpt-realtime-2") == ("OpenAI", "gpt-realtime-2")
    assert R.service_of("anthropic:claude-x") == ("Anthropic", "claude-x")
    assert R.service_of("somevendor:model-1") == ("somevendor", "model-1")
    assert R.service_of("live") == ("", "live")


# --------------------------------------------------------------------------- the export


def test_the_csv_export_has_a_row_for_each_call(sample, folder, tmp_path):
    rep = R.report(R.this_month(NOW), folder, NOW)
    headers = ["Date", "Time", "What", "Service", "Model", "Cost", "In", "Out", "Conversation"]
    path = tmp_path / "out.csv"
    R.write_csv(path, rep.charges, headers, {"conversation": "Conversations", "task": "Typed tasks"})
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "a byte-order mark, so Excel reads UTF-8"
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    assert rows[0] == headers and len(rows) == 1 + rep.calls
    first = rows[1]
    assert first[0] == "2026-12-02" and first[2] == "Conversations" and first[3] == "Google" and first[4] == "gemini-4-live"
    assert float(first[5]) == pytest.approx(0.20) and first[8] == "2026-12-02 09:00:00"
    assert sum(float(r[5]) for r in rows[1:]) == pytest.approx(rep.total)
    assert rows[-1][2] == "Typed tasks" and rows[-1][8] == ""


def test_the_csv_never_starts_a_cell_like_a_formula():
    c = spending.Charge(at(2026, 12, 1), "task", "=cmd:|calc", 0.01)
    text = R.csv_text([c], ["a"] * 9, {"task": "@sum"})
    row = list(csv.reader(io.StringIO(text)))[1]
    assert row[2] == "'@sum" and row[3] == "'=cmd"


# --------------------------------------------------------------------------- a subscription


def status(**kw) -> S.SubscriptionStatus:
    base = dict(plan="Everyday", used_usd=36.58, allowance_usd=59.0, resets_on=date(2027, 1, 1),
                manage_url="https://billing.example.test/portal")
    base.update(kw)
    return S.SubscriptionStatus(**base)


def test_a_status_says_the_share_used_and_what_is_left():
    st = status()
    assert st.used_percent == 62 and st.left_usd == pytest.approx(22.42)
    assert status(used_usd=0.001).used_percent == 1 and status(used_usd=0).used_percent == 0
    assert status(used_usd=58.99).used_percent == 99 and status(used_usd=80).used_percent == 100
    assert S.hours_left(st, 2.0) == pytest.approx(11.21) and S.hours_left(st, None) is None
    assert st.portal == "https://billing.example.test/portal"
    assert status(manage_url="http://billing.example.test/").portal == ""
    assert status(manage_url="javascript:alert(1)").portal == ""


def test_the_backends_reply_is_read_defensively():
    st = S.SubscriptionStatus.from_json({"plan": "Light", "used_usd": "4.5", "allowance_usd": 19, "resets_on": "2027-01-15",
                                         "active": True, "manage_url": "https://x.example.test/p",
                                         "by_kind": {"conversation": 0.2, "image": "bad"}})
    assert st is not None and st.plan == "Light" and st.used_usd == 4.5 and st.resets_on == date(2027, 1, 15)
    assert dict(st.by_kind) == {"conversation": 0.2}
    assert S.SubscriptionStatus.from_json({"plan": ""}) is None
    assert S.SubscriptionStatus.from_json(["nope"]) is None
    odd = S.SubscriptionStatus.from_json({"plan": "Heavy", "used_usd": float("nan"), "resets_on": "soon", "active": False})
    assert odd.used_usd == 0 and odd.resets_on is None and not odd.active


def test_who_is_a_subscriber_comes_from_the_saved_voxling_key():
    own = MemorySecretStore({"gemini": "AIza-own"})
    assert not S.is_subscriber(own) and not S.is_subscriber(None)
    sub = MemorySecretStore({"gemini": "AIza-own", S.KEY_NAME: "vx-key"})
    assert S.is_subscriber(sub) and S.voxling_key(sub) == "vx-key"
    assert S.KEY_NAME == "voxling"

    class Broken:
        def get(self, name):
            raise OSError("no store")

    assert not S.is_subscriber(Broken())


def test_the_status_is_fetched_once_and_kept(monkeypatch):
    clock = Clock(0.0)
    source = S.FixedSource(status())
    sub = S.Subscription(source, clock=clock)
    secrets = MemorySecretStore({S.KEY_NAME: "vx-key"})
    got: list = []
    sub.refresh(secrets, got.append, wait=True)
    sub.refresh(secrets, got.append, wait=True)
    assert source.calls == 1 and got == [source.status, source.status]
    clock.t = S.MAX_AGE_S + 1
    sub.refresh(secrets, got.append, wait=True)
    assert source.calls == 2
    assert sub.cached(secrets) == source.status
    assert sub.cached(MemorySecretStore({S.KEY_NAME: "another"})) is None
    sub.refresh(MemorySecretStore(), got.append, wait=True)
    assert got[-1] is None and sub.cached(secrets) is None, "no key: nothing held"


def test_until_the_backend_exists_nothing_is_known():
    sub = S.Subscription()
    got: list = []
    sub.refresh(MemorySecretStore({S.KEY_NAME: "vx"}), got.append, wait=True)
    assert got == [None] and isinstance(sub.source, S.NoBackend)


def test_a_subscribers_shares_add_up_to_the_services_figure(sample, folder):
    rep = R.report(R.this_month(NOW), folder, NOW)
    parts = R.allowance_shares(rep.by_kind, 0.62)
    assert sum(v for _k, v in parts) == pytest.approx(0.62)
    assert parts[0][0] == "conversation" and parts[0][1] == pytest.approx(0.62 * 1.80 / rep.total)
    own = R.allowance_shares(rep.by_kind, 0.62, {"conversation": 0.5, "image": 0.1})
    assert own == [("conversation", 0.5), ("image", 0.1)]


# --------------------------------------------------------------------------- the window (offscreen)


@pytest.fixture
def ui(folder):
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    if app.platformName() != "offscreen":
        pytest.skip("these tests open windows; they only run on Qt's offscreen platform")
    from voxling.ui import i18n
    from voxling.ui.bridge import AppContext, Bridge

    made: list = []

    def make(*, subscriber: bool = False, st: S.SubscriptionStatus | None = None, lang: str = "en",
             theme: str = "light", provider: str | None = None, limits: tuple = ()):
        i18n.set_language(lang)
        settings = Settings(theme=theme, onboarded=True, disclosure_accepted=True, motion="off")
        if provider:
            settings.provider = provider
        for name, value in limits:
            setattr(settings, name, value)
        secrets = MemorySecretStore({"gemini": "AIza-own"})
        if subscriber:
            secrets.set(S.KEY_NAME, "vx-test-key")
        sub = S.use_source(S.FixedSource(st))
        ctx = AppContext(settings=settings, secrets=secrets, bridge=Bridge())
        return ctx, sub

    def window(ctx, sub):
        from voxling.ui.spending_window import SpendingWindow

        win = SpendingWindow(ctx, folder=folder, clock=lambda: NOW, subscription=sub)
        made.append(win)
        sub.refresh(ctx.secrets, wait=True)
        win.reload()
        return win

    yield SimpleNamespace(app=app, make=make, window=window, keep=made.append)
    for w in made:
        w.close()
        w.deleteLater()
    app.processEvents()
    i18n.set_language("en")
    S.use_source(None)


def _texts(win) -> list[str]:
    from PySide6.QtWidgets import QAbstractButton, QLabel

    out = [lab.text() for lab in win.findChildren(QLabel) if lab.isVisibleTo(win) and lab.text()]
    out += [b.text() for b in win.findChildren(QAbstractButton) if b.isVisibleTo(win) and b.text()]
    for child in win.findChildren(object):
        rows = getattr(child, "rows", None)
        if isinstance(rows, list) and rows and isinstance(rows[0], tuple) and child.isVisibleTo(win):
            out += [" ".join(r[:3]) for r in rows]
    if win.chart.isVisibleTo(win):
        out += [win.chart.fmt(v) for v in win.chart.values] + [w for _v, w in win.chart.refs]
    return out


DOLLARS = re.compile(r"\$\s?\d")


def test_the_window_shows_this_month_in_dollars_for_an_own_key(ui, sample):
    ctx, sub = ui.make(limits=(("spend_limit_day", 1.0), ("spend_limit_month", 5.0)))
    win = ui.window(ctx, sub)
    assert not win.subscriber
    assert win.total.text() == spending.money(win.report.total) == "$1.95"
    today, per_day, end = win.figures
    assert today.value.text() == "$0.10" and per_day.value.text() == spending.money(win.report.per_day)
    assert end.value.text().startswith("about $") and "estimate" in end.note.text().lower()
    assert win.chart.selected == 19 and win.readout.text() == "Today, 20 Dec: $0.10"
    assert any(w.startswith("Average $") for _v, w in win.chart.refs)
    kinds = [r[0] for r in win.kinds.rows]
    assert kinds == ["Conversations", "Typed tasks", "Pictures", "Checks"]
    assert win.kinds.rows[0][2] == "$1.80" and win.kinds.rows[0][1] == "92%"
    assert win.models.rows[0][0] == "Google" and win.models.rows[0][1].startswith("gemini-4-live")
    assert len(win.conversation_rows) == 4
    first = win.conversation_rows[0]
    assert first.conversation.usd == pytest.approx(1.05)
    texts = _texts(win)
    assert "2 Dec 09:00" in texts and "10 min" in texts and "$1.05" in texts
    assert any(t.startswith("An hour of conversation costs about $") for t in win.plain_lines)
    assert win.limits_box.isVisibleTo(win) and set(win.limit_meters) == {"day", "month"}
    assert win.limit_meters["month"].value == pytest.approx(1.95 / 5)
    assert win.export.isVisibleTo(win) and win.open_folder.isVisibleTo(win)
    assert "bill from the service is what counts" in win.foot_note.text()
    # Picking another day reads it out; the arrow keys move the pick.
    win.chart.pick(1)
    assert win.readout.text() == "2 Dec: $1.05"


def test_the_window_switches_to_the_last_30_days_and_earlier_months(ui, sample):
    ctx, sub = ui.make()
    win = ui.window(ctx, sub)
    names = [win.period.itemText(i) for i in range(win.period.count())]
    assert names == ["This month", "Last 30 days", "November 2026"]
    win.period.setCurrentIndex(2)
    assert win.report.view == R.View("month", "2026-11") and win.total.text() == "$0.40"
    assert win.figures[0].name.text() == "The busiest day" and not win.figures[2].isVisibleTo(win)
    win.period.setCurrentIndex(1)
    assert win.report.view.kind == "last30" and len(win.chart.days) == 30
    win.reload()
    assert win.report.view.kind == "last30", "a reload keeps the days picked"


def test_show_in_history_opens_the_conversations_run(ui, sample):
    ctx, sub = ui.make()
    win = ui.window(ctx, sub)
    asked: list[float] = []
    ctx.bridge.showHistoryAtRequested.connect(asked.append)
    win.conversation_rows[0].show_button.click()
    assert asked == [at(2026, 12, 2, 9, 0)]


def test_history_selects_the_run_nearest_a_time(ui, monkeypatch):
    from voxling.ui import history as H

    runs = [SimpleNamespace(id=str(i), title=f"run {i}", state="done", mode="live", provider="gemini", started=t,
                            duration_s=60, steps=0, summary="", input_tokens=0, output_tokens=0,
                            path=Path(f"C:/nowhere/{i}.jsonl"), checked=False)
            for i, t in enumerate((at(2026, 12, 2, 8), at(2026, 12, 2, 8, 59, 30), at(2026, 12, 3)))]
    monkeypatch.setattr(H, "list_runs_cached", lambda limit=0: runs)
    monkeypatch.setattr(H.HistoryWindow, "_show_run", lambda self, run: setattr(self, "_current", run.path))
    ctx, _sub = ui.make()
    win = H.HistoryWindow(ctx)
    ui.keep(win)
    win.reload()
    assert win.show_run_near(at(2026, 12, 2, 9, 0)) and win.list.currentRow() == 1
    assert not win.show_run_near(at(2026, 12, 5)), "nothing that close"


def test_export_as_csv_saves_the_days_shown(ui, sample, tmp_path):
    ctx, sub = ui.make()
    win = ui.window(ctx, sub)
    target = tmp_path / "picked.csv"
    win._export_to = lambda name: (str(target) if name == "voxling-spending-2026-12.csv" else "")
    win.export.click()
    rows = list(csv.reader(io.StringIO(target.read_text(encoding="utf-8-sig"))))
    assert rows[0][0] == "Date" and len(rows) == 1 + win.report.calls


def test_nothing_paid_yet(ui, folder):
    ctx, sub = ui.make()
    win = ui.window(ctx, sub)
    assert win.empty.isVisibleTo(win) and win.empty_title.text() == "Nothing paid yet"
    for box in (win.days_box, win.kinds_box, win.models_box, win.convs_box, win.plain_box):
        assert not box.isVisibleTo(win)
    assert win.limits_box.isVisibleTo(win) and not win.limit_meters, "only the conversation limit (on by default)"
    assert win.total.text() == "$0.00" and not win.export.isVisibleTo(win)
    assert win.open_folder.isVisibleTo(win)


def test_models_on_this_pc_cost_nothing(ui, folder):
    ctx, sub = ui.make(provider="ollama:qwen3:8b")
    win = ui.window(ctx, sub)
    assert win.empty_title.text() == "Models on this PC cost nothing"
    assert "nothing to pay" in win.empty_body.text()


def test_private_mode_says_amounts_are_still_counted(ui, sample):
    from voxling.core import private

    ctx, sub = ui.make()
    private.start()
    win = ui.window(ctx, sub)
    assert win.notice.isVisibleTo(win) and "never what was said" in win.notice.text()
    private.end()
    win.show_view()
    assert not win.notice.isVisibleTo(win)


def test_a_subscriber_sees_the_allowance_and_no_dollars(ui, sample):
    st = status(used_usd=5.9)
    ctx, sub = ui.make(subscriber=True, st=st, theme="dark",
                       limits=(("spend_limit_day", 1.0),))
    win = ui.window(ctx, sub)
    assert win.subscriber and win.status == st
    assert win.total.text() == "Everyday" and win.heading.text() == "Your plan"
    assert win.meter.value == pytest.approx(st.used_share)
    assert win.meter_words.text() == "10% of this month's allowance used"
    assert "Resets on 1 January 2027." in win.left_words.text()
    assert re.search(r"About 6 hours of conversation left at your usual pace\.", win.left_words.text())
    assert win._manage_holder.isVisibleTo(win)
    opened: list[str] = []
    from voxling.ui import widgets as W

    W_open = W.open_url
    W.open_url = opened.append  # type: ignore[assignment]
    try:
        win.manage.click()
    finally:
        W.open_url = W_open  # type: ignore[assignment]
    assert opened == ["https://billing.example.test/portal"]
    shares = {r[0]: r[2] for r in win.kinds.rows}
    assert shares["Conversations"] == "9%" and all(v.endswith("%") for v in shares.values())
    assert not win.limits_box.isVisibleTo(win)
    texts = _texts(win)
    assert not [t for t in texts if DOLLARS.search(t)], [t for t in texts if DOLLARS.search(t)]
    assert win.readout.text().endswith("of your allowance")


def test_hours_left_follow_the_users_own_pace(ui, sample, folder):
    from voxling.ui.spending_window import plan_hours_left, plan_scale

    st = status()
    rep = R.report(R.View("last30"), folder, NOW)
    scale = plan_scale(st, folder, NOW)
    month = R.report(R.this_month(NOW), folder, NOW)
    assert scale == pytest.approx(st.used_share / month.total)
    hours = plan_hours_left(st, folder, NOW)
    assert hours == pytest.approx((1 - st.used_share) / (rep.per_hour * scale))


def test_a_subscriber_whose_plan_cannot_be_read_sees_no_dollars_either(ui, sample):
    ctx, sub = ui.make(subscriber=True, st=None)
    win = ui.window(ctx, sub)
    assert win.status is None and win.total.text() == "Voxling subscription"
    assert "can't show your allowance" in win.meter_words.text()
    assert not win._manage_holder.isVisibleTo(win)
    assert not [t for t in _texts(win) if DOLLARS.search(t)]


def test_an_inactive_subscription_says_so(ui, sample):
    ctx, sub = ui.make(subscriber=True, st=status(active=False))
    win = ui.window(ctx, sub)
    assert "isn't active" in win.notice.text()


# --------------------------------------------------------------------------- the Settings card


def _settings(ui, ctx):
    from voxling.ui.settings import SettingsWindow

    win = SettingsWindow(ctx)
    ui.keep(win)
    win.open_page("spending")
    return win, win.spending


def test_the_card_shows_dollars_for_an_own_key_and_opens_the_window(ui, sample, monkeypatch):
    spending.use_ledger(spending.Ledger(sample.folder, clock=lambda: NOW))
    ctx, sub = ui.make()
    win, page = _settings(ui, ctx)
    assert page.today_row.isVisibleTo(win) and not page.plan_row.isVisibleTo(win)
    assert page.month.text() == "$1.95" and not page.manage.isVisibleTo(win)
    assert page.open_record.text() == "See the details"
    from voxling.ui import spending_window

    shown: list = []
    monkeypatch.setattr(spending_window.SpendingWindow, "present", lambda self: shown.append(self))
    page.open_record.click()
    assert shown and isinstance(page.spending_window, spending_window.SpendingWindow)
    ui.keep(page.spending_window)
    page.open_record.click()
    assert shown[1] is shown[0], "one spending window"


def test_the_card_shows_the_plan_for_a_subscriber(ui, sample):
    spending.use_ledger(spending.Ledger(sample.folder, clock=lambda: NOW))
    ctx, sub = ui.make(subscriber=True, st=status())
    sub.refresh(ctx.secrets, wait=True)
    win, page = _settings(ui, ctx)
    assert not page.today_row.isVisibleTo(win) and not page.month_row.isVisibleTo(win)
    assert page.plan_row.isVisibleTo(win) and page.plan.text() == "Everyday"
    assert page.allowance_words.text() == "62% of this month's allowance used"
    assert "Resets on 1 January 2027." in page.allowance_left.text()
    assert page.breakdown.text().startswith("Where it went: conversations ")
    assert "%" in page.breakdown.text() and not DOLLARS.search(page.breakdown.text())
    assert page.manage.isVisibleTo(win)
    card = [page.plan.text(), page.allowance_words.text(), page.allowance_left.text(), page.breakdown.text(), page.note.text()]
    assert not [t for t in card if DOLLARS.search(t)]


# --------------------------------------------------------------------------- renders (offscreen, never on screen)


@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("who", ["own", "subscriber"])
def test_renders_fit_in_english_and_arabic(ui, sample, lang, who, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel

    from voxling.ui import widgets as W

    spending.use_ledger(spending.Ledger(sample.folder, clock=lambda: NOW))
    ctx, sub = ui.make(subscriber=who == "subscriber", st=status(), lang=lang, theme="dark" if lang == "ar" else "light",
                       limits=(("spend_limit_day", 1.0), ("spend_limit_month", 5.0)))
    win = ui.window(ctx, sub)
    assert win.isRightToLeft() == (lang == "ar")
    win.set_pane_size(780, 1900)
    W.settle_layouts(win)
    image = W.render(win, 1.0).toImage()
    assert not image.isNull() and image.width() > 700
    image.save(str(tmp_path / f"spending-window-{who}-{lang}.png"))
    for lab in win.findChildren(QLabel):
        if not lab.isVisibleTo(win) or not lab.text() or lab.wordWrap():
            continue
        need = lab.fontMetrics().horizontalAdvance(lab.text())
        assert need <= lab.width() + 1, (lab.text(), need, lab.width())
    sw, page = _settings(ui, ctx)
    card = W.render(sw, 1.0).toImage()
    assert not card.isNull()
    card.save(str(tmp_path / f"spending-card-{who}-{lang}.png"))
    assert win.layoutDirection() == (Qt.LayoutDirection.RightToLeft if lang == "ar" else Qt.LayoutDirection.LeftToRight)
