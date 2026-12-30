"""The user's people list (``core.people``): names held against names, pasted lines, and the file.

Every name here is made up and every address is at example.com. The file is a throwaway one (``tmp_path``).
"""
from __future__ import annotations

import json

import pytest

from voxling.core import people as P
from voxling.core.people import FULL, NEAR, PART, PeopleError, PeopleStore, Person


def person(name, address, *also):
    return Person(name, address, tuple(also))


def found(said, *people):
    return [(p.name, how) for p, how in P.find(said, people)]


# --------------------------------------------------------------------------- one name against another


@pytest.mark.parametrize("said, name, how", [
    ("Sara Ahmed", "Sara Ahmed", FULL),
    ("sara ahmed", "SARA  Ahmed", FULL),
    ("Ahmed Sara", "Sara Ahmed", FULL),  # the family name first
    ("José", "Jose", FULL),  # an accent is no other name
    ("Sara", "Sara Ahmed", PART),  # a first name alone
    ("Ahmed", "Sara Ahmed", NEAR),  # a word that is not the first of the name: offered, never taken (review, 24 Dec 2026)
    ("Omar", "Sara Omar", NEAR),  # ... as likely another person's first name
    ("Ali", "Mohammed Ali", NEAR),
    ("Sara Omar", "Sara Omar Khan", PART),  # a part that begins the name
    ("Omar Khan", "Sara Omar Khan", NEAR),
    ("Ann", "Joann", ""),  # never a part of a word
    ("Ann", "Joann Smith", ""),
    ("Ann", "Ann-Marie Lee", PART),  # a hyphen parts two words
    ("Sara Lee", "Sara Ahmed", ""),  # one word of two fits: that is another person
    ("Mohamed", "Mohammed Hassan", PART),  # speech-to-text writes either: one name (30 Dec 2026)
    ("Mohamed", "Mohamed Hassan", PART),
    ("Mohammed Hassan", "Mohamed Hassan", FULL),
    ("Ann", "Anne Lee", PART),  # Ann and Anne sound the same
    ("Sam", "Sami Khan", NEAR),
    ("Sam", "Tim Khan", ""),
    ("Omar", "Amr Said", ""),  # the same consonants, another first letter: another name
    ("Lee", "Li", ""),  # too short to call alike
    ("", "Sara", ""),
    ("Sara", "", ""),
])
def test_how_a_name_that_was_said_fits_a_name(said, name, how):
    assert P.fits(said, name) == how


@pytest.mark.parametrize("said, name, how", [
    ("سارة أحمد", "سارة أحمد", FULL),
    ("ساره احمد", "سارة أحمد", FULL),  # the spellings of Arabic letters
    ("سَارَة", "سارة أحمد", PART),  # vowel marks
    ("سارة", "Sara Ahmed", PART),  # Arabic writing and the Latin spelling of one name (30 Dec 2026)
    ("محمد", "Mohamed Hassan", PART),
    ("Mohammed", "محمد حسن", PART),
    ("عمر", "Omar Said", PART),
    ("عمرو", "Omar Said", NEAR),  # Amr, another name: offered, never taken
    ("محمود", "Mohamed Hassan", NEAR),
    ("سارة", "Sam Lee", ""),
])
def test_a_name_in_arabic_writing(said, name, how):
    assert P.fits(said, name) == how


def test_the_other_names_of_a_person_count_as_their_name():
    sara = person("Sara Ahmed", "sara@example.com", "سارة أحمد", "Soso")
    assert found("سارة", sara) == [("Sara Ahmed", PART)]  # her Arabic spelling is in the list: no longer only near
    assert found("soso", sara) == [("Sara Ahmed", FULL)]
    assert found("Sara", sara) == [("Sara Ahmed", PART)]


def test_everyone_whom_a_name_fits_is_found_and_how():
    people = (person("Mohamed Ali", "mohamed.ali@example.com"), person("Mohamed Salah", "m.salah@example.com"),
              person("Mohammed Hassan", "mohammed.hassan@example.com"), person("Joann Smith", "joann@example.com"),
              person("Ann Lee", "ann@example.com"))
    # A voice cannot tell Mohamed from Mohammed: all three fit, so the user is asked which.
    assert found("Mohamed", *people) == [("Mohamed Ali", PART), ("Mohamed Salah", PART), ("Mohammed Hassan", PART)]
    assert found("Mohamed Ali", *people) == [("Mohamed Ali", FULL)]
    assert found("Ann", *people) == [("Ann Lee", PART)]  # not Joann
    assert found("Kim", *people) == []


# --------------------------------------------------------------------------- addresses


@pytest.mark.parametrize("text, ok", [
    ("sara@example.com", True), ("Sara.Ahmed+work@mail.example.com", True), ("sara@example", False),
    ("sara example.com", False), ("sara@example.com, omar@example.com", False), ("sara@@example.com", False),
    ("sara@example..com", False), ("<sara@example.com>", False), ("sara@example.c", False), ("", False),
    ("sara @example.com", False),
])
def test_what_an_address_is(text, ok):
    assert P.is_address(text) is ok


# --------------------------------------------------------------------------- pasted lines


def test_lines_are_read_in_the_two_forms_and_more():
    text = """
        Sara Ahmed <sara@example.com>
        "Omar Said" <omar@example.com>
        kim park, kim@example.com
        lee@example.com; Lee Chen
        Ann Lee\tann@example.com
        Mona Adel, منى عادل, mona@example.com
        Sam Lee sam@example.com
        # a note
    """
    people, unread = P.parse_lines(text)
    assert unread == []
    assert [(p.name, p.address, p.also) for p in people] == [
        ("Sara Ahmed", "sara@example.com", ()), ("Omar Said", "omar@example.com", ()), ("kim park", "kim@example.com", ()),
        ("Lee Chen", "lee@example.com", ()), ("Ann Lee", "ann@example.com", ()),
        ("Mona Adel", "mona@example.com", ("منى عادل",)), ("Sam Lee", "sam@example.com", ())]


def test_a_line_that_names_nobody_or_two_addresses_is_not_read_and_is_told():
    people, unread = P.parse_lines("sara@example.com\nSara Ahmed\nSara <sara@example.com>, <s2@example.com>\n"
                                   "Sara, sara@example\nOmar Said <omar@example.com>")
    assert [p.name for p in people] == ["Omar Said"]
    assert len(unread) == 4


# --------------------------------------------------------------------------- the file


def test_the_list_is_kept_in_a_file_of_its_own_in_voxlings_data_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    from voxling.skills.base import is_voxling_data

    store = PeopleStore()
    sara = store.add(person("Sara Ahmed", "sara@example.com", "Soso"))
    assert store.path == tmp_path / "data" / "people.json" and store.path.is_file()
    assert is_voxling_data(store.path)  # no file skill reads or writes it
    kept = json.loads(store.path.read_text(encoding="utf-8"))
    assert kept == {"version": 1, "people": [{"id": sara.id, "name": "Sara Ahmed", "also": ["Soso"], "address": "sara@example.com"}]}
    assert [p.name for p in PeopleStore().all()] == ["Sara Ahmed"]  # another reader sees it at once


def test_add_change_and_remove(tmp_path):
    store = PeopleStore(tmp_path / "people.json")
    sara = store.add(person("Sara Ahmed", "sara@example.com"))
    omar = store.add(person("Omar Said", "omar@example.com"))
    store.add(Person("Sara A. Ahmed", "sara.ahmed@example.com", ("Soso",), sara.id))  # the same id: she is changed
    assert [(p.name, p.address, p.also) for p in store.all()] == [("Sara A. Ahmed", "sara.ahmed@example.com", ("Soso",)),
                                                                  ("Omar Said", "omar@example.com", ())]
    assert store.remove(omar.id) is True and store.remove(omar.id) is False
    assert [p.name for p in store.all()] == ["Sara A. Ahmed"]


def test_two_people_may_have_one_name_and_an_address_is_there_once(tmp_path):
    store = PeopleStore(tmp_path / "people.json")
    store.add(person("Mohamed Ali", "mohamed.ali@example.com"))
    store.add(person("Mohamed Ali", "m.ali@example.com"))  # two people of one name: asked about when it is said
    with pytest.raises(PeopleError):
        store.add(person("Someone Else", "Mohamed.Ali@example.com"))  # capital letters make no other mailbox
    assert len(store.all()) == 2


@pytest.mark.parametrize("name, address", [("", "sara@example.com"), ("  ", "sara@example.com"), ("Sara", "sara"),
                                           ("Sara", "sara@example.com omar@example.com"), ("…", "sara@example.com")])
def test_a_person_needs_a_name_and_one_address(tmp_path, name, address):
    with pytest.raises(PeopleError):
        PeopleStore(tmp_path / "people.json").add(person(name, address))


def test_pasted_people_are_added_once(tmp_path):
    store = PeopleStore(tmp_path / "people.json")
    store.add(person("Sara Ahmed", "sara@example.com"))
    people, _unread = P.parse_lines("Sara <SARA@example.com>\nOmar Said <omar@example.com>\nOmar S, omar@example.com")
    assert store.add_many(people) == (1, 2)
    assert [(p.name, p.address) for p in store.all()] == [("Sara Ahmed", "sara@example.com"), ("Omar Said", "omar@example.com")]


def test_an_entry_of_the_file_that_is_no_person_is_left_out(tmp_path):
    path = tmp_path / "people.json"
    path.write_text(json.dumps({"version": 1, "people": [{"name": "Sara", "address": "sara@example.com"}, {"name": "x"}, "y",
                                                         {"name": "Omar", "address": "not one"}]}), encoding="utf-8")
    assert [(p.name, p.address) for p in PeopleStore(path).all()] == [("Sara", "sara@example.com")]


def test_a_damaged_file_gives_an_empty_list_and_is_kept_aside(tmp_path):
    path = tmp_path / "people.json"
    path.write_text("{not json", encoding="utf-8")
    assert PeopleStore(path).all() == []
    assert any(p.name.startswith("people.json.damaged-") for p in tmp_path.iterdir())


def test_nothing_of_the_list_is_logged(tmp_path, caplog):
    import logging

    with caplog.at_level(logging.DEBUG):
        store = PeopleStore(tmp_path / "people.json")
        store.add(person("Sara Ahmed", "sara@example.com"))
        store.add_many(P.parse_lines("Omar Said <omar@example.com>\nnobody")[0])
        P.find("Sara", store.all())
        store.remove(store.all()[0].id)
    assert "example.com" not in caplog.text and "Sara" not in caplog.text and "Omar" not in caplog.text
