"""An email address as it was said, written (``skills.spoken_address``). 24 Dec 2026: a guest's address came by voice."""
from __future__ import annotations

import pytest

from voxling.skills.spoken_address import read_all, same, written


@pytest.mark.parametrize("said, address", [
    ("sam@example.com", "sam@example.com"),
    ("Sam.Lee@Example.com", "Sam.Lee@Example.com"),  # written already: as it is
    (" sam@example.com. ", "sam@example.com"),
    ("Sam Lee <sam@example.com>", "sam@example.com"),
    ("mailto:sam@example.com", "sam@example.com"),
    ("sam at example dot com", "sam@example.com"),
    ("Sam at Example dot com.", "sam@example.com"),
    ("sam @ example . com", "sam@example.com"),
    ("sam@ example.com", "sam@example.com"),
    ("sam at example.com", "sam@example.com"),
    ("s a m at example dot com", "sam@example.com"),
    ("S, A, M at example dot com", "sam@example.com"),
    ("john smith at example dot com", "johnsmith@example.com"),
    ("john dot smith at mail dot example dot com", "john.smith@mail.example.com"),
    ("john underscore smith at example dot com", "john_smith@example.com"),
    ("john under score smith at example dot com", "john_smith@example.com"),
    ("john dash smith at example dot com", "john-smith@example.com"),
    ("john hyphen smith at my dash company dot example dot org", "john-smith@my-company.example.org"),
    ("sam plus work at example dot com", "sam+work@example.com"),
    ("sam at sign example dot com", "sam@example.com"),
    ("look at me at example dot com", "lookatme@example.com"),  # the last "at" is the sign
    ("sam 23 at example dot com", "sam23@example.com"),
    ("sam two three at example dot com", "sam23@example.com"),
    ("sam one at example dot com", "sam1@example.com"),
    ("uno at example dot com", "uno@example.com"),
    # A digit's name counts in the language the signs were said in: "dos" is letters after "at", and 2 after "arroba".
    ("ms dos at example dot com", "msdos@example.com"),
    ("sam un at example dot com", "samun@example.com"),
    ("sam dos arroba example punto com", "sam2@example.com"),
    ("sam deux arobase example point com", "sam2@example.com"),
    ("jan twee at example punt com", "jan2@example.com"),
    ("sam واحد ات example دوت com", "sam1@example.com"),
    # Written already: taken alone, whatever is said before it.
    ("to sam@example.com", "sam@example.com"),
    ("add sam@example.com please", "sam@example.com"),
    ("invite Sam.Lee@Example.com", "Sam.Lee@Example.com"),
    ("para sam@example.com", "sam@example.com"),
    ("sam at example dot com all lowercase", "sam@example.com"),
    ("sam at exam ple dot com", "sam@example.com"),  # a word cut in two is one
    ("sandy and co at example dot com", "sandyandco@example.com"),
    # A word that can begin a name is part of it, and so is one that only ends it; letters said one by one are letters.
    ("new man at example dot com", "newman@example.com"), ("the boss at example dot com", "theboss@example.com"),
    ("de vries at example punt com", "devries@example.com"), ("bob mail at example dot com", "bobmail@example.com"),
    ("a l i at example dot com", "ali@example.com"), ("y a n at example dot com", "yan@example.com"),
    ("to dot sam at example dot com", "to.sam@example.com"), ("mail at example dot com", "mail@example.com"),
    # Spanish, French, Dutch, Arabic
    ("sam arroba example punto com", "sam@example.com"),
    ("juan guion bajo perez arroba example punto com", "juan_perez@example.com"),
    ("juan guión perez arroba example punto org", "juan-perez@example.org"),
    ("marie arobase example point net", "marie@example.net"),
    ("marie tiret bas dupont arobase example point com", "marie_dupont@example.com"),
    ("marie tiret dupont a commercial example point org", "marie-dupont@example.org"),
    ("jan apenstaartje example punt net", "jan@example.net"),
    ("jan laag streepje de vries at example punt com", "jan_devries@example.com"),
    ("jan streepje piet apenstaartje example punt com", "jan-piet@example.com"),
    ("sam آت example دوت com", "sam@example.com"),
    ("sam شرطة سفلية lee آت example نقطة com", "sam_lee@example.com"),
    ("sam أندرسكور lee آت example دوت com", "sam_lee@example.com"),
])
def test_what_was_said_is_written(said, address):
    assert written(said) == address


@pytest.mark.parametrize("said, name, provider", [
    # A well-known provider said without its "dot", in two words, or in Arabic letters. The two halves are kept apart here,
    # so that no address at a real provider is written anywhere: every address in these tests is at example.com.
    ("sam at gmail com", "sam", "gmail.com"),
    ("sam at g mail dot com", "sam", "gmail.com"),
    ("sam at hot mail dot com", "sam", "hotmail.com"),
    ("sam ات جيميل دوت كوم", "sam", "gmail.com"),
    ("sam واحد ات جيميل دوت كوم", "sam1", "gmail.com"),
    ("sam شرطة سفلية lee آت ياهو نقطة كوم", "sam_lee", "yahoo.com"),
    ("sam أندرسكور lee آت هوتميل دوت كوم", "sam_lee", "hotmail.com"),
])
def test_a_well_known_provider_is_written_whole(said, name, provider):
    assert written(said).partition("@") == (name, "@", provider)


@pytest.mark.parametrize("said", [
    "", "sam", "sam example dot com", "sam at example", "at example dot com", "sam at dot com", "sam at example dot c",
    "sam@@example.com", "sam at example at dot",
    "sam twenty three at example dot com",  # 23 or 203?
    "sam nineteen ninety at example dot com",
    "sam veintitres arroba example punto com",
    "sam at example com",  # no "dot" is added to a domain that is not one of the well-known ones
    "سام آت جيميل دوت كوم",  # the name is not in letters an address has
    "sam dot dot lee at example dot com", "dot sam at example dot com",
    "sam at example dot com and kim at example dot com",  # two of them: ``read_all`` takes them apart
    "sam@example.com and my brother", "sam at example dot c om",
    "the one for work",
    # The review of 24 Dec 2026: nothing around a written address is written into it, and two are never one.
    "sam lee@example.com",  # samlee, or lee?
    "sam@example.com and kim at example dot com", "sam@example.com kim@example.com",
    "sam at example dot com and kim@example.com",
    "to sam at example dot com", "add sam at example dot com", "invite sam lee at example dot com",  # sam, or tosam?
    "sam two lee at example dot com",  # sam2lee, or samtwolee?
    "number one fan at example dot com", "juan dos santos arroba example punto com", "one fan at example dot com",
    "sam at example dot com dot",
    # The second review of 24 Dec 2026: every word that asks for a guest, not only "to", "add" and "invite", and wherever
    # it stands before the end of the name ("please add bob at ..." was written pleaseaddbob@...).
    "please add bob at example dot com", "with bob at example dot com", "and bob at example dot com",
    "new participant bob at example dot com", "the guest bob at example dot com", "could you add bob at example dot com",
    "also bob at example dot com", "a new attendee called bob at example dot com", "the address is bob at example dot com",
    "invitar a bob arroba example punto com", "y bob arroba example punto com", "et bob arobase example point com",
    "ajouter bob arobase example point com", "en bob at example punt com", "uitnodigen bob at example punt com",
    "bob for sam at example dot com",
])
def test_what_is_not_surely_an_address_is_none(said):
    assert written(said) == ""


def test_several_addresses_and_the_ones_that_are_not():
    assert read_all(["sam at example dot com", "kim@example.com", "SAM@example.com"]) == (["sam@example.com", "kim@example.com"], [])
    assert read_all(["sam@example.com, kim@example.com and lee@example.org"]) == (
        ["sam@example.com", "kim@example.com", "lee@example.org"], [])
    assert read_all(["sam at example dot com", "my brother", ""]) == (["sam@example.com"], ["my brother"])
    assert read_all("sam at example dot com") == (["sam@example.com"], [])
    assert read_all(["sam at example dot com and kim at example dot com"]) == (["sam@example.com", "kim@example.com"], [])
    assert read_all(None) == ([], []) and read_all([]) == ([], [])
    # A string with one that can't be read is not half taken.
    assert read_all(["sam@example.com and my brother"]) == ([], ["sam@example.com and my brother"])
    # One written and one spoken, and two written with nothing between them: each by itself.
    assert read_all(["sam@example.com and kim at example dot com"]) == (["sam@example.com", "kim@example.com"], [])
    assert read_all(["sam@example.com kim@example.com"]) == (["sam@example.com", "kim@example.com"], [])
    assert read_all(["add sam@example.com and kim@example.com"]) == (["sam@example.com", "kim@example.com"], [])
    assert read_all(["to sam at example dot com"]) == ([], ["to sam at example dot com"])
    assert read_all(["please add bob at example dot com"]) == ([], ["please add bob at example dot com"])
    # ... while the same words around an address that is written already are no part of it.
    assert read_all(["please add bob@example.com", "with kim@example.com"]) == (["bob@example.com", "kim@example.com"], [])


def test_capital_letters_make_no_other_address():
    assert same("Sam@Example.com", "sam@example.com ") and not same("sam@example.com", "sam@example.org")
