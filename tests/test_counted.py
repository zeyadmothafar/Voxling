"""How many of each thing a request asks for, and whether each item gets its own (``skills/counted.py``).

23 Dec 2026: "take the top six news articles, put summary for each one of them. In a Word document on my desktop" was
meant as six documents. The table below says what each wording gives, in English, Arabic, Spanish, French and Dutch:

* a number: that many Word documents, one for each item;
* "one": a single document with everything, never one each;
* None: the words leave it open. Nothing is counted, nothing is refused, and the model decides.
"""
from __future__ import annotations

import pytest

from voxling.skills.counted import EACH, ONE, OPEN, Spread, items_asked, spread, told

USERS_OWN = ("I want you to open Yahoo News and take the top six news articles, put summary for each one of them. In a Word "
             "document on my desktop.")

TABLE: list[tuple[str, int | str | None]] = [
    # ------------------------------------------------------------------ English: one each
    (USERS_OWN, 6),
    ("Take the top six news articles, put a summary for each one of them in a Word document on my desktop", 6),
    ("Summarize the top 6 articles, each in a Word document", 6),
    ("Summarize each of the top six articles and put it in a Word document", 6),
    ("Summarize each one of the six articles and put each summary in a new Word document", 6),
    ("Open the top six stories and make a Word document for each one", 6),
    ("Open the top six stories and make a Word document on my desktop for each one", 6),
    ("Take the top five news and make one Word document per article", 5),
    ("Take the top five news and make one Word document for each", 5),
    ("Take the top five news, one Word document each", 5),
    ("Open the six news at the top, each in its own tab, summarize them, and put them in separate Word documents", 6),
    ("Open the six news at the top, summarize them, and put them in a separate Word document", 6),
    ("Take the top six news articles and put the summaries in Word documents", 6),
    ("I said six Word documents", 6),
    ("make six separate Word documents, not one document", 6),
    ("Summarize the six articles, don't put them all in one Word document, each in its own", 6),
    ("Make a Word document for each of these three people: Anna, Ben and Carla", 3),
    ("Write a one page Word document for each of my 4 clients", 4),
    ("Open the top six stories, summarize each in its own Word file and save the documents on my desktop", 6),
    ("Put the top five news into Word, one each", 5),
    ("Open the six news articles in new tabs and make Word documents", 6),
    # ------------------------------------------------------------------ English: one for all
    ("Take the top six news articles, summarize each one of them and put them all in a Word document", "one"),
    ("Summarize the top six articles in one Word document", "one"),
    ("Take the top six articles, a summary for each one of them, all in a single document", "one"),
    ("Take the top six articles and give me a summary for each of them in one Word document", "one"),
    ("Take the top six articles and make a Word document with the six summaries", "one"),
    ("Make a Word document with all the summaries of the top six articles", "one"),
    ("Open each of the top six stories in its own tab and put all the summaries in a Word document", "one"),
    ("Summarize each of the six articles and put everything together in a Word document", "one"),
    ("Summarize each of the six articles, all of them in the same Word document", "one"),
    ("Put the six summaries in one Word document", "one"),
    ("Summarize the six articles, not a separate document for each, one Word document", "one"),
    # ------------------------------------------------------------------ English: left open, or no document to make
    ("Summarize each one of the six articles and put them in a Word document", None),
    ("Take the top six articles and make a Word document with a summary of each one", None),
    ("Take the top six articles and make a Word document with a summary for each one", None),
    ("Take the top six articles and put each summary in one Word document", None),
    ("Summarize each of the six articles and save them in my Documents", None),
    ("Summarize each of these six open Word documents and put the summaries in the body of an email", None),
    ("Open each of the six articles in a tab and write a Word document about the economy", None),
    ("Open the top six news in separate tabs and summarize them in Word", None),
    ("Put three text files in the Test folder, then move it into Documents", None),
    ("Make the five Word documents longer with more detail", None),
    ("put it in a Word document", None),
    ("open the top six stories in new tabs", None),
    ("Summarize the first five pages of this Word document", None),
    # ------------------------------------------------------------------ Arabic
    ("افتح ياهو نيوز وخذ أهم ست أخبار وحط ملخص لكل واحد منهم. في ملف وورد على سطح المكتب", 6),
    ("افتح ستة أخبار كل واحد في تبويب منفصل ولخص كل واحد في مستند وورد", 6),
    ("لخص أهم خمس أخبار، كل خبر في ملف وورد لحاله على سطح المكتب", 5),
    ("خذ أهم ست مقالات واعمل مستند وورد لكل مقال", 6),
    ("خذ أهم ست مقالات ولخصها في مستندات منفصلة", 6),
    ("لخص أهم ست مقالات وحطهم كلهم في ملف وورد واحد", "one"),
    ("لخص كل واحد من أهم ست أخبار واجمع كل الملخصات في مستند وورد", "one"),
    ("لخص أهم ست أخبار في ملف وورد واحد", "one"),
    ("خذ أهم ست أخبار واعمل ملف وورد فيه ملخص لكل خبر", None),
    # ------------------------------------------------------------------ Spanish
    ("Abre Yahoo Noticias, toma las seis noticias principales y pon un resumen de cada una de ellas. En un documento de "
     "Word en mi escritorio.", 6),
    ("Resume las seis noticias principales, cada una en un documento de Word", 6),
    ("Toma las seis noticias principales y haz un documento de Word para cada una", 6),
    ("Resume las seis noticias y ponlas en documentos de Word separados", 6),
    ("Haz seis documentos de Word", 6),
    ("Resume cada una de las seis noticias y ponlas todas en un documento de Word", "one"),
    ("Resume las seis noticias en un solo documento de Word", "one"),
    ("Haz un documento de Word con los seis resúmenes", "one"),
    ("Resume cada una de las seis noticias y ponlas en un documento de Word", None),
    # ------------------------------------------------------------------ French
    ("Ouvre Yahoo Actualités, prends les six premiers articles et fais un résumé pour chacun d'eux. Dans un document Word "
     "sur mon bureau.", 6),
    ("ouvre six articles, chacun dans un onglet, un document Word pour chacun", 6),
    ("Résume les six articles, chaque résumé dans un document Word", 6),
    ("Résume les six articles dans des documents Word séparés", 6),
    ("Résume chacun des six articles et mets-les tous dans un document Word", "one"),
    ("Résume les six articles dans un seul document Word", "one"),
    ("Fais un document Word avec les six résumés", "one"),
    ("Résume chacun des six articles et mets-les dans un document Word", None),
    # ------------------------------------------------------------------ Dutch
    ("Open Yahoo Nieuws, pak de zes belangrijkste artikelen en maak een samenvatting van elk van hen. In een Word-document "
     "op mijn bureaublad.", 6),
    ("Vat de zes artikelen samen, elk in een eigen Word-document", 6),
    ("Pak de top zes artikelen en maak voor elk artikel een Word-document", 6),
    ("Vat de zes artikelen samen in aparte Word-documenten", 6),
    ("Vat elk van de zes artikelen samen en zet ze allemaal in een Word-document", "one"),
    ("Vat de zes artikelen samen in één Word-document", "one"),
    ("Maak een Word-document met de zes samenvattingen", "one"),
    ("Vat elk van de zes artikelen samen en zet ze in een Word-document", None),
]


@pytest.mark.parametrize("text, wanted", TABLE)
def test_one_document_each_or_one_for_all(text, wanted):
    got = items_asked(text).get("documents")
    said = spread(text).kind
    if wanted == "one":
        assert got is None and said == ONE, (got, said)
    elif wanted is None:
        assert got is None and said != ONE, (got, said)
    else:
        assert got == wanted and said == EACH, (got, said)


@pytest.mark.parametrize("text, more", [
    ("Make a Word document for each of the six articles, and one more document with all of them together", True),
    ("Make a Word document for each of the six articles and also one document with all the summaries", True),
    (USERS_OWN, False)])
def test_one_each_and_one_with_everything_as_well(text, more):
    assert items_asked(text)["documents"] == 6 and spread(text).also_one is more


@pytest.mark.parametrize("text, kind, n", [
    ("Make a presentation with five slides about cats", "slides", 5),
    ("Make a five-slide deck about cats", "slides", 5),
    ("Haz una presentación de cinco diapositivas", "slides", 5),
    ("Fais une présentation de cinq diapositives", "slides", 5),
    ("Maak een presentatie met vijf dia's", "slides", 5),
    ("اعمل عرض من خمس شرائح", "slides", 5),
    ("Make an Excel workbook with three sheets", "sheets", 3),
    ("Crea un libro de Excel con tres hojas", "sheets", 3),
    ("Write an email to each of these three people", "emails", 3),
    ("Draft three emails, one for each client", "emails", 3),
    ("اكتب ثلاث ايميلات", "emails", 3),
    ("Escribe tres correos", "emails", 3),
])
def test_other_things_a_request_counts(text, kind, n):
    assert items_asked(text).get(kind) == n


@pytest.mark.parametrize("text", [
    "Summarize my last five emails", "Read the first three slides", "Reply to these three emails with one email",
    "Summarize the first five slides of this deck", "What is on these three sheets?", "Delete the last two slides",
    "Send one email to all three of them", "Email the six documents to Sam", "Add two slides to this deck"])
def test_things_that_are_there_already_are_not_counted_as_things_to_make(text):
    asked = items_asked(text)
    assert not {"emails", "slides", "sheets", "documents"} & set(asked), asked


@pytest.mark.parametrize("text, tabs", [
    ("Open the top six stories, each in its own tab", 6), ("open all six articles in new tabs", 6), ("open 5 tabs", 5),
    ("Open Yahoo News, the top six in tabs, and summarize them in Word", 6), ("Open 5 pages in new tabs", 5),
    ("Summarize each of the six stories, and open the first one in a new tab", None),
    ("Open the six stories one after another in the same tab", None)])
def test_a_tab_for_each_or_not(text, tabs):
    assert items_asked(text).get("tabs") == tabs


def test_what_the_worker_is_told_at_the_start():
    line = told(items_asked(USERS_OWN), spread(USERS_OWN), USERS_OWN)
    assert "6 Word documents, one for each article" in line and "not one document with all of them" in line
    one = "Summarize the top six articles in one Word document"
    assert "ONE Word document" in told(items_asked(one), spread(one), one)
    assert told({}, Spread(), "How many PDFs are in Downloads?") == ""
    both = "Make a Word document for each of the six articles, and one more document with all of them together"
    assert "and one more" in told(items_asked(both), spread(both), both)
