"""How many of each thing a request asks for, and whether each item gets its own (``skills/counted.py``).

23 Dec 2026: "take the top six news articles, put summary for each one of them. In a Word document on my desktop" was
meant as six documents. The table below says what each wording gives, in English, Arabic, Spanish, French and Dutch:

* a number: that many Word documents, one for each item;
* "one": a single document with everything, never one each;
* None: the words leave it open. Nothing is counted, nothing is refused, and the model decides.
"""
from __future__ import annotations

import pytest

from voxling.skills.counted import EACH, ONE, OPEN, Spread, items_asked, names_one_file, one_or_each, spread, told

USERS_OWN = ("I want you to open Yahoo News and take the top six news articles, put summary for each one of them. In a Word "
             "document on my desktop.")
# 27 Dec 2026: one document with three summaries, refused twice as "3 documents are asked for".
TECH_NEWS = ("Find today's top three technology news stories, write a short summary of each in a new Word document, save it as "
             "Tech news in my Documents, Voxling demo folder, and leave it open.")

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


# "Each" near "a document", and what else is said of that document (27 Dec 2026).
ONE_FILE: list[tuple[str, int | str | None]] = [
    (TECH_NEWS, "one"),
    # "a summary of each in a new / one / a single document"
    ("Find the top three stories and write a short summary of each in a new Word document", "one"),
    ("Write a short summary of each of the top three stories in a new Word document", "one"),
    ("Find the top three stories and write a short summary of each in one Word document", "one"),
    ("Find the top three stories and write a short summary of each in a single Word document", "one"),
    ("Find the top three stories and put a summary of each, all in one document", "one"),
    # one name for the file
    ("Take the top three stories, put a summary for each one of them in a Word document called Tech news", "one"),
    ("Take the top three stories, put a summary for each one of them. In a Word document. Save it as Tech news.", "one"),
    ("Take the top three stories, write a summary of each and save it as Tech news in a Word document", "one"),
    ("Summarize the top three stories, each in a Word document, and name it Tech news", "one"),
    ("Take the top three stories, a summary of each in a Word document, save the document in my Documents as Tech news", "one"),
    # said both ways, or not at all: the model decides
    ("Take the top three stories, write a summary of each in a Word document and leave it open", None),
    ("Take the top three stories, put a summary for each one of them in a Word document and save it on my desktop", None),
    ("Summarize each of the top three stories in a new Word document", None),
    ("Take the top three stories, a summary for each one of them. In a new Word document on my desktop", None),
    # one each, whatever is said about names and saving
    ("Write a summary of each of the top three stories, a document for each", 3),
    ("Summarize the top three stories, a separate document for each, and save them on my desktop", 3),
    ("Summarize the top three stories, each in its own document, and save it as Tech news", 3),
    ("Summarize the top three stories, each in a separate document, and leave it open", 3),
    ("Summarize the top three stories, each one in a new document", 3),
    ("Summarize the top three stories, each in a Word document, and name it after the story", 3),
    ("Summarize the top three stories, each in a Word document, and save it as its headline", 3),
    ("Take the top three stories, a summary of each in a Word document called Story 1, Story 2 and Story 3", 3),
    ("Summarize each of the top three stories and put it in a Word document", 3),
    ("Take the top three stories, a summary for each one of them in a Word document, then make an Excel file and save it as Totals", 3),
    ("Make three Word documents about cats", 3),
    ("Read the six documents and make a shorter version of each in a new Word document", 6),
    ("Take the top three stories and write a translation of each in a new Word document", 3),
    ("Take the top six news articles, put a summary of each in a new Word document for each, and leave them open", 6),
    # Spanish, French, Dutch, Arabic
    ("Busca las tres noticias principales y escribe un breve resumen de cada una en un documento nuevo de Word", "one"),
    ("Toma las tres noticias principales, pon un resumen de cada una de ellas en un documento de Word y guárdalo como Noticias", "one"),
    ("Resume las tres noticias, cada una en su propio documento, y guárdalo como su título", 3),
    ("Trouve les trois premiers articles et écris un court résumé de chacun dans un nouveau document Word", "one"),
    ("Prends les trois premiers articles, un résumé pour chacun d'eux dans un document Word, et enregistre-le sous le nom Actualités", "one"),
    ("Résume les trois articles, chacun dans un document séparé, et enregistre-le sous Actualités", 3),
    ("Zoek de drie belangrijkste artikelen en schrijf een korte samenvatting van elk in een nieuw Word-document", "one"),
    ("Pak de drie belangrijkste artikelen, een samenvatting van elk van hen in een Word-document, en sla het op als Nieuws", "one"),
    ("Vat de drie artikelen samen, elk in een eigen document, en sla het op als Nieuws", 3),
    ("خذ أهم ثلاث أخبار واكتب ملخص قصير لكل واحد منهم في مستند وورد جديد", "one"),
    ("خذ أهم ثلاث أخبار وحط ملخص لكل واحد منهم في ملف وورد واحفظه باسم أخبار التقنية", "one"),
    ("خذ أهم ثلاث أخبار، كل خبر في ملف وورد منفصل، واحفظه باسم الخبر", 3),
]


@pytest.mark.parametrize("text, wanted", TABLE + ONE_FILE)
def test_one_document_each_or_one_for_all(text, wanted):
    got = items_asked(text).get("documents")
    said = spread(text).kind
    if wanted == "one":
        assert got is None and said == ONE, (got, said)
    elif wanted is None:
        assert got is None and said != ONE, (got, said)
    else:
        assert got == wanted and said == EACH, (got, said)


@pytest.mark.parametrize("text, loose", [
    (USERS_OWN, True), ("Summarize the top 6 articles, each in a Word document", True),
    ("Summarize the six articles, a separate document for each", False), ("Summarize the six articles, each in its own document", False),
    ("Make six Word documents about cats", False), (TECH_NEWS, False)])
def test_whether_one_each_was_said_or_only_worked_out(text, loose):
    assert spread(text).loose is loose


@pytest.mark.parametrize("answer, kind", [
    ("one", ONE), ("One document", ONE), ("just one please", ONE), ("all in one", ONE), ("all three in one", ONE), ("one for all of them", ONE),
    ("all together", ONE), ("en uno solo", ONE), ("un seul", ONE), ("alles in één", ONE), ("واحد فقط", ONE),
    ("one for each", EACH), ("separate", EACH), ("three separate ones, one each", EACH), ("a separate document for each", EACH), ("three", EACH),
    ("cada una en el suyo, por separado", EACH)])
def test_the_answer_to_one_or_each_decides(answer, kind):
    asked = ("Take the top three stories, put a summary for each one of them in a Word document\n(You asked: \"One Word document with all 3, or a "
             f"separate one for each?\" The user answered: \"{answer}\")")
    assert spread(asked).kind == kind, spread(asked)
    assert spread(asked.casefold()).kind == kind
    assert items_asked(asked).get("documents") == (3 if kind == EACH else None)


@pytest.mark.parametrize("line", ["open the first one", "yes, all of them", "what is one plus one", "make it bold", "one document", ""])
def test_other_lines_are_no_answer_to_it(line):
    assert one_or_each(line) == OPEN


def test_the_answer_to_another_question_leaves_the_count_alone():
    asked = USERS_OWN + '\n(You asked: "Which site should the articles come from?" The user answered: "the first one")'
    assert items_asked(asked)["documents"] == 6 and spread(asked).kind == EACH


@pytest.mark.parametrize("line, wanted", [
    ("Save it as Tech news", True), ("call it Tech news", True), ("save it on my desktop", False), ("save it as soon as you can", False),
    ("save it as a Word document", False), ("save them as Tech news", False), ("name it after the story", False)])
def test_one_name_for_one_document(line, wanted):
    assert names_one_file(line) is wanted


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
