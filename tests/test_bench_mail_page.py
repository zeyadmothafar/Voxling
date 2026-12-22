"""The bench's email tasks (``scripts/bench_mail_page.py``) without a model: what a right job leaves passes, and a
flattened or half-done one does not."""
from __future__ import annotations

import asyncio
import importlib
import sys
from pathlib import Path

import pytest

from tests.test_browser_tasks import fast, settings  # noqa: F401
from voxling.skills import browsers, office, webmail
from voxling.skills.base import SkillContext


@pytest.fixture
def bench(monkeypatch, fast, tmp_path):  # noqa: F811
    for name in ("INSTALLED", "DEFAULT", "WINDOWS", "LAUNCH"):
        monkeypatch.setattr(browsers, name, getattr(browsers, name))  # put back afterwards
    monkeypatch.setattr(webmail, "MAIL_UI", webmail.MAIL_UI)
    monkeypatch.setattr(office, "ATTACH_COM", office.ATTACH_COM)
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "home"))
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    path = list(sys.path)
    module = importlib.import_module("job_brain_bench")  # it sets VOXLING_HOME to a folder of its own when first read
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "home"))
    yield module
    sys.path[:] = path


def call(bench, world, name, **args):
    return asyncio.run(bench.handle(world, name, args, SkillContext(settings=settings())))


async def _quick(_lines):
    return None


def test_the_two_requests_of_22_december(bench, monkeypatch):
    monkeypatch.setattr(bench, "_steps", _quick)
    task, world = bench.BY_KEY["mail_six_rtl"], bench.World()
    task.setup(world)
    files = [f"C:\\Users\\Test\\desktop\\{t}.docx" for t, *_ in bench.mail_page.REPORTS]
    out = call(bench, world, "web.mail_with_files", service="gmail", attachments=files, summary=True, language="ar")
    assert out.ok and out.verified is True and task.first(world, ""), (out.summary, world.desk.report())
    assert office.ATTACH_COM() is None, "the user's own Office is never asked"
    world.desk.second_request()
    assert not task.ok(world, ""), "not right to left yet"
    out = call(bench, world, "web.mail_draft", edit=True, rtl=True)
    assert out.ok and task.ok(world, ""), (out.summary, world.desk.report())
    assert str(world.desk.folder) not in out.summary + str(out.data)


def test_a_flattened_body_does_not_pass(bench, monkeypatch):
    monkeypatch.setattr(bench, "_steps", _quick)
    task, world = bench.BY_KEY["mail_six_rtl"], bench.World()
    task.setup(world)
    files = [t for t, *_ in bench.mail_page.REPORTS]
    flat = " ".join(line.strip("#- ") for line in bench.mail_page.summaries("ar").split("\n") if line)
    call(bench, world, "web.mail_draft", service="gmail", body=flat, attachments=files)
    assert world.desk.report()["attached"] == 6 and not task.first(world, "")


def test_an_open_email_is_translated_where_it_is(bench, monkeypatch):
    task, world = bench.BY_KEY["mail_open_arabic"], bench.World()
    task.setup(world)
    body = ("## خطة الرحلة\n\nمرحبا دانا،\n\nاقرئي [الخطة](https://example.com/x) و**ردي قبل 5**.\n\n- الرحلة 9:40\n"
            "- الفندق 3 ليال\n\n## ما تحضرينه\n\n1. جواز السفر\n2. ملابس دافئة\n\nنلتقي يوم الاثنين.")
    assert not task.ok(world, "")
    out = call(bench, world, "web.mail_draft", edit=True, body=body)
    assert out.ok and task.ok(world, ""), (out.summary, world.desk.report())
    call(bench, world, "web.mail_draft", edit=True, body="خطة الرحلة. مرحبا دانا، اقرئي الخطة.")
    assert not task.ok(world, "")
