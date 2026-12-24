"""Settings > People (``ui.people_page``): the user's own list of people and their email addresses.

On Qt's offscreen platform, with the list in a temporary folder: no file of the user's is read or written. Every address
is made up, at example.com.
"""
from __future__ import annotations

import json
import logging

import pytest
from PySide6.QtCore import Qt

from tests.test_ui_shell import app, ctx, english, home, keep  # noqa: F401 - the offscreen app, a context, a throwaway home
from voxling.core import people as P
from voxling.core.config import data_dir
from voxling.skills import connect
from voxling.skills import guests as G
from voxling.ui import i18n
from voxling.ui.people_page import LRI, PDI, ltr
from voxling.ui.settings import PAGES, SettingsWindow

SARA, OMAR = "sara@example.com", "omar@example.com"


@pytest.fixture
def page(app, ctx, keep, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(P, "store_path", lambda: tmp_path / "people.json")
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("people")
    win.people.file = tmp_path / "people.json"
    return win.people


def fill(page, name="", address="", also=""):
    page.new_button.click() if page.editing is None and not page.editor_card.isVisibleTo(page.win) else None
    page.name_field.setText(name)
    page.address_field.setText(address)
    page.also_field.setText(also)
    page.save_button.click()


def rows(page):
    return [(p.name, p.address, p.also) for p in page.store.all()]


def test_people_is_a_page_of_settings_and_opens_by_its_names(app, ctx, keep):  # noqa: F811
    assert dict(PAGES)["people"] == "People" and "people" in connect.SETTINGS_PAGES
    win = SettingsWindow(ctx)
    keep(win)
    for said in ("people", "People", "contacts", "people list", "guests"):
        win.open_page("about")
        win.open_page(said)
        assert win.page() == "people", said
    for said in ("people", "contacts", "People list", "guests"):
        assert connect._page(said) == "people", said  # "open the people page in Voxling's settings"


def test_the_list_is_a_file_of_its_own_in_voxlings_folder(tmp_path, monkeypatch):
    assert P.store_path() == data_dir() / "people.json" and tmp_path in P.store_path().parents
    P.PeopleStore().add(P.Person("Sara Ahmed", SARA))
    kept = json.loads(P.store_path().read_text(encoding="utf-8"))
    assert [(p["name"], p["address"]) for p in kept["people"]] == [("Sara Ahmed", SARA)]
    others = [f for f in data_dir().rglob("*") if f.is_file() and f.name != "people.json" and not f.name.startswith("people.")]
    assert not any(SARA.encode() in f.read_bytes() for f in others)  # in no other file of Voxling's


def test_a_person_is_added_and_shown_with_the_whole_address(page):
    assert page.empty.isVisibleTo(page.win) and not page.editor_card.isVisibleTo(page.win)
    page.new_button.click()
    assert page.editor_card.isVisibleTo(page.win) and page.editor_heading.text() == "Add a person"
    assert not page.remove_button.isVisibleTo(page.win)
    fill(page, "  Sara   Ahmed ", " sara@example.com ", "Sarah, سارة")
    assert rows(page) == [("Sara Ahmed", SARA, ("Sarah", "سارة"))]
    assert not page.editor_card.isVisibleTo(page.win) and not page.empty.isVisibleTo(page.win)
    (pid, row), = page.list_rows.items()
    assert row["about"] == f"{LRI}{SARA}{PDI}  ·  also: Sarah, سارة"
    assert page.message.isVisibleTo(page.win) and "Sara Ahmed is in your people list." in page.message.message_label.text()
    assert json.loads(page.file.read_text(encoding="utf-8"))["people"][0]["id"] == pid
    # What Voxling does with a name that is said: the address from here.
    sara, = G.resolve(["Sara"])
    assert (sara.address, sara.source) == (SARA, "list")
    arabic, = G.resolve(["سارة"])
    assert arabic.address == SARA


def test_what_is_no_name_or_no_address_is_not_kept_and_says_why(page):
    fill(page, "", SARA)
    assert page.error.text() == "Give a name." and page.error.isVisibleTo(page.win) and rows(page) == []
    fill(page, "Sara", "sara at example")
    assert page.error.text() == "That is not an email address." and page.address_field.error and rows(page) == []
    fill(page, "Sara", SARA)
    assert rows(page) == [("Sara", SARA, ())]
    fill(page, "Someone else", "SARA@example.com")  # an address is in the list once
    assert page.error.text() == "SARA@example.com is in your people list already." and len(rows(page)) == 1
    page.cancel_button.click()
    assert not page.editor_card.isVisibleTo(page.win) and len(rows(page)) == 1


def test_a_person_is_changed_and_removed(page):
    fill(page, "Sara Ahmed", SARA)
    (pid, row), = page.list_rows.items()
    row["edit"].click()
    assert page.editor_heading.text() == 'Edit "Sara Ahmed"' and page.address_field.text() == SARA
    assert page.remove_button.isVisibleTo(page.win)
    page.address_field.setText("sara.ahmed@example.org")
    page.also_field.setText("Sarah")
    page.save_button.click()
    assert rows(page) == [("Sara Ahmed", "sara.ahmed@example.org", ("Sarah",))] and list(page.list_rows) == [pid]
    page.list_rows[pid]["edit"].click()
    page.remove_button.trigger.click()
    assert len(rows(page)) == 1  # asked first, in place
    page.remove_button.cancel.click()
    assert len(rows(page)) == 1
    page.remove_button.trigger.click()
    page.remove_button.confirm.click()
    assert rows(page) == [] and page.empty.isVisibleTo(page.win) and not page.editor_card.isVisibleTo(page.win)
    assert G.resolve(["Sara"])[0].state == "unknown"


def test_several_lines_are_pasted_at_once(page):
    fill(page, "Omar Khan", OMAR)
    page.paste_box.setPlainText("\n".join([
        "Sara Ahmed <sara@example.com>",
        "Lee Park, lee@example.com",
        "Kim Park; Kimmy; kim@example.com",
        "Omar K <OMAR@example.com>",  # in the list already, by the address
        "just a name",
        "",
        "two@example.com three@example.com",
    ]))
    page.paste_button.click()
    assert rows(page) == [("Omar Khan", OMAR, ()), ("Sara Ahmed", SARA, ()), ("Lee Park", "lee@example.com", ()),
                          ("Kim Park", "kim@example.com", ("Kimmy",))]
    text = page.message.message_label.text() + " " + page.message.hint_label.text()
    assert "3 people added." in text and "1 was in your list already." in text
    assert "2 lines were not read, and stay in the box: just a name; two@example.com three@example.com" in text
    assert page.paste_box.toPlainText() == "just a name\ntwo@example.com three@example.com"
    page.paste_box.setPlainText("Zed Zed <zed@example.com>")
    page.paste_button.click()
    assert "1 person added." in page.message.message_label.text() and page.paste_box.toPlainText() == ""
    count = len(rows(page))
    page.paste_box.setPlainText("   \n")
    page.paste_button.click()
    assert len(rows(page)) == count


def test_the_page_shows_what_a_running_job_would_read(page):
    P.PeopleStore().add(P.Person("Lee Park", "lee@example.com"))  # added somewhere else
    assert page.list_rows == {}
    page.win.open_page("about")
    page.win.open_page("people")
    assert [r["about"] for r in page.list_rows.values()] == [ltr("lee@example.com")]


def test_a_list_another_program_holds_is_told_and_nothing_is_lost(page, monkeypatch):
    def held(self, person):
        raise P.PeopleError(P.NOT_READABLE)

    monkeypatch.setattr(P.PeopleStore, "add", held)
    fill(page, "Sara", SARA)
    assert page.error.text().startswith("Your people list can't be opened right now") and page.name_field.text() == "Sara"
    assert page.editor_card.isVisibleTo(page.win)


def test_nothing_of_the_list_is_logged(page, caplog):
    with caplog.at_level(logging.DEBUG):
        fill(page, "Sara Ahmed", SARA, "Sarah")
        page.paste_box.setPlainText("Lee Park, lee@example.com\nnot a line")
        page.paste_button.click()
        next(iter(page.list_rows.values()))["edit"].click()
        page.remove_button.trigger.click()
        page.remove_button.confirm.click()
    for private in ("example.com", "Sara", "Ahmed", "Lee", "Park", "not a line"):
        assert private not in caplog.text, private


def test_arabic_reads_right_to_left_and_an_address_left_to_right(app, ctx, keep, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(P, "store_path", lambda: tmp_path / "people.json")
    P.PeopleStore().add(P.Person("سارة أحمد", SARA, ("Sara",)))
    i18n.set_language("ar")
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    try:
        win = SettingsWindow(ctx)
        keep(win)
        win.open_page("people")
        people = win.people
        assert win.isRightToLeft() and win.nav.currentItem().text() != "People"
        row, = people.list_rows.values()
        assert row["row"].isRightToLeft()
        assert row["about"].startswith(f"{LRI}{SARA}{PDI}") and "also:" not in row["about"]
        assert people.address_field.layoutDirection() == Qt.LayoutDirection.LeftToRight
        assert people.address_field.alignment() & Qt.AlignmentFlag.AlignRight
        assert people.name_field.isRightToLeft()
        for text in (people.new_button.text(), people.paste_button.text(), people.empty.text(), people.save_button.text()):
            assert text and not any("a" <= ch.lower() <= "z" for ch in text.replace("Sara", "")), text
    finally:
        i18n.set_language("en")
        app.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
