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
    ("john smith at yahoo dot com", "johnsmith@yahoo.com"),
    ("john dot smith at yahoo dot co dot uk", "john.smith@yahoo.co.uk"),
    ("john underscore smith at gmail dot com", "john_smith@gmail.com"),
    ("john under score smith at gmail dot com", "john_smith@gmail.com"),
    ("john dash smith at gmail dot com", "john-smith@gmail.com"),
    ("john hyphen smith at my dash company dot org", "john-smith@my-company.org"),
    ("sam plus work at gmail dot com", "sam+work@gmail.com"),
    ("sam at sign example dot com", "sam@example.com"),
    ("look at me at gmail dot com", "lookatme@gmail.com"),  # the last "at" is the sign
    ("sam 23 at gmail dot com", "sam23@gmail.com"),
    ("sam two three at gmail dot com", "sam23@gmail.com"),
    ("sam one at gmail dot com", "sam1@gmail.com"),
    ("number one fan at gmail dot com", "numberonefan@gmail.com"),  # a word in the name stays a word
    ("uno at gmail dot com", "uno@gmail.com"),
    ("sam at gmail com", "sam@gmail.com"),  # a well-known provider without its "dot"
    ("sam at g mail dot com", "sam@gmail.com"),
    ("sam at hot mail dot com", "sam@hotmail.com"),
    ("sam at example dot com all lowercase", "sam@example.com"),
    ("sam at exam ple dot com", "sam@example.com"),  # a word cut in two is one
    ("sandy and co at gmail dot com", "sandyandco@gmail.com"),
    # Spanish, French, Dutch, Arabic
    ("sam arroba example punto com", "sam@example.com"),
    ("juan guion bajo perez arroba gmail punto com", "juan_perez@gmail.com"),
    ("juan guión perez arroba gmail punto es", "juan-perez@gmail.es"),
    ("juan dos santos arroba gmail punto com", "juandossantos@gmail.com"),
    ("marie arobase exemple point fr", "marie@exemple.fr"),
    ("marie tiret bas dupont arobase gmail point com", "marie_dupont@gmail.com"),
    ("marie tiret dupont a commercial orange point fr", "marie-dupont@orange.fr"),
    ("jan apenstaartje voorbeeld punt nl", "jan@voorbeeld.nl"),
    ("jan laag streepje de vries at gmail punt com", "jan_devries@gmail.com"),
    ("jan streepje piet apenstaartje gmail punt com", "jan-piet@gmail.com"),
    ("sam آت example دوت com", "sam@example.com"),
    ("sam ات جيميل دوت كوم", "sam@gmail.com"),
    ("sam شرطة سفلية lee آت ياهو نقطة كوم", "sam_lee@yahoo.com"),
    ("sam أندرسكور lee آت هوتميل دوت كوم", "sam_lee@hotmail.com"),
])
def test_what_was_said_is_written(said, address):
    assert written(said) == address


@pytest.mark.parametrize("said", [
    "", "sam", "sam example dot com", "sam at example", "at example dot com", "sam at dot com", "sam at example dot c",
    "sam@@example.com", "sam at example at dot",
    "sam twenty three at gmail dot com",  # 23 or 203?
    "sam nineteen ninety at gmail dot com",
    "sam veintitres arroba gmail punto com",
    "sam at example com",  # no "dot" is added to a domain that is not one of the well-known ones
    "سام آت جيميل دوت كوم",  # the name is not in letters an address has
    "sam dot dot lee at gmail dot com", "dot sam at gmail dot com",
    "sam at example dot com and kim at example dot com",  # two of them: ``read_all`` takes them apart
    "sam@example.com and my brother", "sam at example dot c om",
    "the one for work",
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


def test_capital_letters_make_no_other_address():
    assert same("Sam@Example.com", "sam@example.com ") and not same("sam@example.com", "sam@example.org")
