"""Saved people are found by the name that was said, and nobody is asked for an address Voxling already has.

30 Dec 2026, the user's words: "i asked for a meeting with sara and ahmed although i have them saved in the people
section with their emails but it asked me to enter emails again during the conversation". The request was spoken in
Arabic and the two saved names were in Latin letters, so each was only "like" a saved name and was asked about.

Here: who is taken from a list (``people.match``), a spoken list of names taken apart and looked up (``guests.resolve``),
and the questions that are left. The people are made up, every address is at example.com, and the list is a throwaway
file; the calendar is the made-up page of ``tests.google_page``.
"""
from __future__ import annotations

import pytest

from tests.test_guests import INVITES, fast, made, make, page_of, people, states  # noqa: F401
from voxling.core import people as P
from voxling.skills import guests as G

SARA, AHMED = "sara@example.com", "ahmed@example.com"


def listed(*entries: str) -> list[P.Person]:
    found, unread = P.parse_lines("\n".join(entries))
    assert not unread, unread
    return found


def taken(said: str, *entries: str) -> str | list[str] | None:
    """The address of the one person a name means; the names to ask about when it is not clear; None for nobody."""
    got = P.match(said, listed(*entries))
    if got.person is not None:
        assert not got.options
        return got.person.address
    return sorted(p.name for p in got.options) or None


# --------------------------------------------------------------------------- who is taken from the list

TWO = ("Sara <sara@example.com>", "Ahmed <ahmed@example.com>")  # one word each, in Latin letters


@pytest.mark.parametrize("said, address", [
    ("Sara", SARA), ("sara", SARA), ("Sarah", SARA), ("SARA", SARA), ("سارة", SARA), ("ساره", SARA), ("سارا", SARA),
    ("سَارَة", SARA), ("Ahmed", AHMED), ("Ahmad", AHMED), ("Ahmet", AHMED), ("Achmed", AHMED), ("أحمد", AHMED),
    ("احمد", AHMED), ("أحـمد", AHMED), ("Dr. Sara", SARA), ("يا أحمد", AHMED), ("الأستاذ أحمد", AHMED),
])
def test_a_saved_person_is_found_however_the_name_is_spelled(said, address):
    assert taken(said, *TWO) == address


@pytest.mark.parametrize("entry, said", [
    ("سارة أحمد <sara@example.com>", "Sara Ahmed"), ("سارة أحمد <sara@example.com>", "Sarah"),
    ("محمد علي <sara@example.com>", "Mohammed Ali"), ("محمد علي <sara@example.com>", "Muhammad"),
    ("عبد الرحمن صالح <sara@example.com>", "Abdelrahman"), ("Abdelrahman Saleh <sara@example.com>", "عبد الرحمن"),
    ("Noureddine Haddad <sara@example.com>", "نور الدين"), ("José García <sara@example.com>", "jose garcia"),
    ("Zoë de Vries <sara@example.com>", "Zoe"), ("François Martin <sara@example.com>", "Francois"),
    ("Youssef Nabil <sara@example.com>", "يوسف نبيل"), ("منى عادل <sara@example.com>", "Mona Adel"),
    ("Brandon Lee <sara@example.com>", "براندون"), ("Khaled Mansour <sara@example.com>", "خالد منصور"),
])
def test_a_name_saved_in_one_writing_is_found_when_said_in_the_other(entry, said):
    assert taken(said, entry) == SARA


@pytest.mark.parametrize("said, entries, asked", [
    # Two who both fit: neither is taken, and both are named.
    ("Sara", ("Sara Ahmed <a@example.com>", "Sara Omar <b@example.com>"), ["Sara Ahmed", "Sara Omar"]),
    ("سارة", ("Sara Ahmed <a@example.com>", "Sara Omar <b@example.com>"), ["Sara Ahmed", "Sara Omar"]),
    ("Sara", ("Sara Ali <a@example.com>", "Sarah Omar <b@example.com>"), ["Sara Ali", "Sarah Omar"]),  # a voice spells neither
    ("Mohamed", ("Mohamed Ali <a@example.com>", "Mohammed Hassan <b@example.com>"), ["Mohamed Ali", "Mohammed Hassan"]),
    ("محمد", ("Mohamed Ali <a@example.com>", "محمد حسن <b@example.com>"), ["Mohamed Ali", "محمد حسن"]),
    ("Sara", ("Sara <a@example.com>", "Sarah <b@example.com>"), ["Sara", "Sarah"]),  # two people of that very name
    # Only someone whose name is alike: offered, never taken.
    ("عمرو", ("Omar Said <a@example.com>",), ["Omar Said"]),
    ("Amr", ("Omar Said <a@example.com>",), None),  # in one script these two are not even alike
    ("محمود", ("Mohamed Ali <a@example.com>",), ["Mohamed Ali"]),
    ("Sora", ("سارة أحمد <a@example.com>",), ["سارة أحمد"]),
    ("Adele", ("Adel Samir <a@example.com>",), ["Adel Samir"]),
    ("Lina", ("Lana Haddad <a@example.com>",), ["Lana Haddad"]),
    ("لانا", ("Lina Haddad <a@example.com>",), ["Lina Haddad"]),
    # A later word of a name is as likely another person's first name: offered, never taken.
    ("Ahmed", ("Sara Ahmed <a@example.com>",), ["Sara Ahmed"]),
    ("أحمد", ("Sara Ahmed <a@example.com>",), ["Sara Ahmed"]),
    # More was said than the saved name has.
    ("Sara Khan", ("Sara <a@example.com>",), ["Sara"]),
    # Nobody.
    ("Kim", TWO, None), ("كريم", TWO, None), ("Sara Khan", ("Sara Ahmed <a@example.com>",), None), ("", TWO, None),
])
def test_nobody_is_taken_when_it_is_not_clear_who_is_meant(said, entries, asked):
    assert taken(said, *entries) == asked


@pytest.mark.parametrize("said, entries, address", [
    # A full name outranks a first name.
    ("Sara", ("Sara <one@example.com>", "Sara Ahmed <two@example.com>"), "one@example.com"),
    ("Sara Ahmed", ("Sara <one@example.com>", "Sara Ahmed <two@example.com>"), "two@example.com"),
    ("سارة أحمد", ("Sara Ahmed <two@example.com>", "Sara Omar <three@example.com>"), "two@example.com"),
    ("Ahmed", ("Sara Ahmed <one@example.com>", "Ahmed Ali <two@example.com>"), "two@example.com"),  # his first name
    ("أحمد", ("Sara Ahmed <one@example.com>", "Ahmed Ali <two@example.com>"), "two@example.com"),
    # A first name alone, when only one saved person has it.
    ("Sara", ("Sara Ahmed <one@example.com>", "Samar Ahmed <two@example.com>"), "one@example.com"),
    ("عمر", ("Omar Said <one@example.com>", "Amr Said <two@example.com>"), "one@example.com"),
    ("عمرو", ("Omar Said <one@example.com>", "Amr Said <two@example.com>"), "two@example.com"),
    ("محمود", ("Mohamed Ali <one@example.com>", "Mahmoud Ali <two@example.com>"), "two@example.com"),
])
def test_the_one_who_fits_best_is_taken(said, entries, address):
    assert taken(said, *entries) == address


def test_another_name_of_a_person_counts_as_their_name():
    sara = P.Person("Sara Ahmed", SARA, ("Soso", "أم علي"))
    assert P.match("soso", [sara]).person is sara and P.match("ام علي", [sara]).person is sara


# --------------------------------------------------------------------------- a spoken list of names


def addresses(values, lines=None):
    return [(g.state, g.address, g.source) for g in G.resolve(values, lines=lines)]


BOTH = [("ok", SARA, "list"), ("ok", AHMED, "list")]


@pytest.mark.parametrize("values", [
    ["سارة", "أحمد"], ["سارة وأحمد"], ["ساره واحمد"], ["سارة و أحمد"], ["سارة، أحمد"], ["سارة ثم أحمد"],
    "سارة وأحمد", "Sara and Ahmed", "Sara, Ahmed", ["Sara & Ahmed"], ["Sara y Ahmed"], ["Sara et Ahmed"],
    ["Sara en Ahmed"], ["Sarah", "Achmed"], ["مع سارة وأحمد"], ["يا سارة", "يا أحمد"], ["لسارة", "لأحمد"],
    ["with Sara and Ahmed"], ["Sara", "Ahmed", "sara"],  # the same person twice is one guest
])
def test_the_meeting_with_sara_and_ahmed_needs_no_address(values):
    people(*TWO)
    assert addresses(values) == BOTH


def test_and_written_onto_a_name_is_taken_off_and_a_name_that_begins_with_it_is_kept():
    people(*TWO)
    one, = G.resolve(["سارة وليد"])  # وليد is a name as it stands: Sara Walid, one person, and nobody of that name
    assert one.state == "which" and [o["address"] for o in one.options] == [SARA] and not one.address
    sara, walid = G.resolve(["سارة ووليد"])  # "and Walid", who is not saved: kept, by his own name
    assert sara.address == SARA and (walid.state, walid.said, walid.address) == ("unknown", "وليد", "")
    people("Walid Nasser <walid@example.com>")
    both = [("ok", SARA, "list"), ("ok", "walid@example.com", "list")]
    assert addresses(["سارة ووليد"]) == both
    assert addresses(["سارة وليد"]) == both  # a Sara and a Walid are saved and no Sara Walid: the two of them
    assert addresses(["وليد"]) == [("ok", "walid@example.com", "list")]  # never "and ليد"
    assert addresses(["وليد وأحمد"]) == [("ok", "walid@example.com", "list"), ("ok", AHMED, "list")]


def test_a_word_before_a_name_is_taken_off_and_a_name_or_an_initial_never_is():
    assert G.split(["con Sara", "avec Ahmed", "met Sara", "مع أحمد"]) == [("Sara", ""), ("Ahmed", ""), ("Sara", ""), ("أحمد", "")]
    assert G.split(["Con Murphy", "A Rahman", "En Lai", "Y Chen"]) == [("Con Murphy", ""), ("A Rahman", ""), ("En Lai", ""),
                                                                    ("Y Chen", "")]
    assert G.split(["John E Smith"]) == [("John E Smith", "")]  # a capital letter between two names is no "and"


def test_a_name_nobody_has_is_kept_as_it_was_said_and_never_merged_or_dropped():
    people(*TWO)
    sara, other = G.resolve(["سارة وبراندون"])
    assert (sara.state, sara.address) == ("ok", SARA) and (other.state, other.said, other.address) == ("unknown", "براندون", "")
    first, second = G.resolve(["ريم وأحمد"])
    assert (first.state, first.said) == ("unknown", "ريم") and second.address == AHMED


def test_two_names_the_model_ran_together_come_apart_only_when_the_user_said_them_apart():
    people(*TWO)
    assert addresses(["Sara Ahmed"], lines=("اعمل اجتماع مع سارة وأحمد بكرة الساعة عشرة",)) == BOTH
    assert addresses(["Sara Ahmed"], lines=("a meeting with Sara and Ahmed tomorrow at ten",)) == BOTH
    one, = G.resolve(["Sara Ahmed"], lines=("a meeting with Sara Ahmed tomorrow at ten",))  # one person was said
    assert one.state == "which" and not one.address and {o["address"] for o in one.options} == {SARA, AHMED}


def test_an_address_is_never_made_up_for_a_name():
    people(*TWO)
    for said in ("Kim", "كريم", "Sara Khan", "Sora", "Ahmed Ali Hassan"):
        guest, = G.resolve([said])
        assert not guest.address, said


# --------------------------------------------------------------------------- the questions that are left


def test_when_every_guest_is_saved_the_only_question_is_the_events_own_and_it_shows_each_address(monkeypatch):
    people(*TWO)
    page = page_of()
    desk, out = make(page, monkeypatch, words="اعمل اجتماع Budget review يوم الجمعة الساعة 7 مساء مع سارة وأحمد",
                     attendees=["سارة", "أحمد"])
    assert len(desk.asked) == 1  # nothing about addresses: the one yes question before the event is saved
    title, detail, _kind = desk.asked[0]
    assert "Sara (sara@example.com)" in title and "Ahmed (ahmed@example.com)" in title
    assert detail == INVITES  # nothing is open
    assert states(desk.cards[0]) == [("سارة", "ok", SARA, "list"), ("أحمد", "ok", AHMED, "list")]
    assert out["ok"] and made(page).people == (SARA, AHMED), out


def test_a_name_that_is_not_saved_is_asked_about_by_name_with_the_way_to_save_it(monkeypatch):
    people(*TWO)
    page = page_of()
    desk, out = make(page, monkeypatch, attendees=["Sara", "Brandon"])
    title, detail, _kind = desk.asked[0]
    assert "Sara (sara@example.com)" in title and "Brandon (not in your people list: no address yet)" in title
    assert detail.startswith("Not in your people list: Brandon. Type the email address on the card, or say it. Add them in "
                             "Settings > People and the name is enough next time.")
    assert "Sara" not in detail  # nothing is asked about the guest who is saved
    assert not out["ok"] and out["data"]["reason"] == "guest_address" and made(page) is None and not page.invited
    assert out["data"]["question"] == ("What is the email address of Brandon? Not in your people list yet: add them in "
                                       "Settings > People and the name is enough next time.")
    assert SARA not in out["summary"] and AHMED not in out["summary"]  # no saved address goes to the model


def test_two_who_fit_are_both_named_in_the_question(monkeypatch):
    people("Sara Ahmed <sara@example.com>", "Sara Omar <s.omar@example.com>")
    page = page_of()
    desk, out = make(page, monkeypatch, attendees=["سارة"])
    title, detail, _kind = desk.asked[0]
    assert "سارة (which one?)" in title
    assert "Which سارة: " in detail and "Sara Ahmed <sara@example.com>" in detail and "Sara Omar <s.omar@example.com>" in detail
    assert not out["ok"] and made(page) is None and not page.invited


def test_someone_whose_name_is_only_alike_is_offered_by_name_and_not_invited(monkeypatch):
    people("Omar Said <omar.said@example.com>")
    page = page_of()
    desk, out = make(page, monkeypatch, attendees=["عمرو"])
    _title, detail, _kind = desk.asked[0]
    assert detail.startswith("\"عمرو\" is not in your people list. Did you mean Omar Said <omar.said@example.com>? "
                             "Choose on the card, or say the address.")
    assert not out["ok"] and made(page) is None and not page.invited
