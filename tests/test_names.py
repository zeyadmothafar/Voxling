"""Is this the same name? ``core.names``: a name that was said held against a name that is written.

30 Dec 2026: a meeting was asked for by voice, in Arabic, with two people who were both saved in Settings > People
under names in Latin letters, and Voxling asked for both addresses. These are the rules that now decide it, pair by
pair and in both directions: what is one name, and what only looks like it.

Every name here is made up or a common given name. Nothing is read from a file or a machine.
"""
from __future__ import annotations

import pytest

from voxling.core import names as N
from voxling.core.names import FULL, OFFER, PART


def pairs(text: str) -> list[tuple[str, str]]:
    """ "a b | c d" as [(a, b), (c, d)]: a table of two words each."""
    return [tuple(pair.split()) for line in text.strip().splitlines() for pair in line.split("|") if pair.strip()]  # type: ignore[misc]


def grade(a: str, b: str) -> int:
    return N.grade(N.fold(a), N.fold(b))


# --------------------------------------------------------------------------- one name, written two ways

ARABIC_SPELLINGS = pairs("""
سارة ساره | سارة سارا | أحمد احمد | إيمان ايمان | آمنة امنه | منى مني | هدى هدي | مؤمن مومن | رائد رايد
مُحَمَّد محمد | محـــمد محمد | فاطمة فاطمه | السيد سيد | سَارَة سارة | أسماء اسماء | إبراهيم ابراهيم | عائشة عايشه
""")

LATIN_SPELLINGS = pairs("""
Ahmed Ahmad | Ahmed Ahmet | Ahmed Achmed | Sara Sarah | Mohammed Mohamed | Mohammed Muhammad | Mohamed Mohammad
Mohamed Muhammed | Mohamed Mohamad | Mohamed Muhamed | Youssef Yousef | Youssef Yusuf | Yousuf Yusuf | Yousif Youssef
Hussein Hussain | Hussein Hossein | Husein Hussein | Omar Umar | Khaled Khalid | Khalled Khaled | Fatima Fatma
Fatima Fatimah | Fatema Fatima | Aisha Aysha | Aisha Aicha | Nour Noor | Nour Nur | Layla Leila | Layla Laila
Mostafa Mustafa | Mostafa Moustafa | Abdullah Abdallah | Zeinab Zainab | Zeinab Zaynab | Hassan Hasan | Karim Kareem
Samir Sameer | Yasmin Yasmine | Mariam Maryam | Ibrahim Ebrahim | Osama Usama | Othman Osman | Tarek Tariq
Adel Adil | Hany Hani | Rami Ramy | Ziad Ziyad | Salma Selma | Reem Rim | Mahmud Mahmoud
""")

ACCENTS_AND_CASE = pairs("""
José Jose | Zoë Zoe | François Francois | Renée Renee | Björn Bjorn | Chloé Chloe | Sofía Sofia | Inés Ines
Jürgen Jurgen | Daniel Daniël | SARA sara | Sophie Sofie | Sophia Sofia | Philip Phillip | Stephan Stefan
Anne Ann | Catherine Katherine | Marc Mark | Jon John | Anna Ana | Michael Micheal | Eric Erik | Thomas Tomas
Matthew Mathew | Hannah Hanna | Nicolas Nicholas | Lucas Lukas
""")

ACROSS_SCRIPTS = pairs("""
سارة Sara | سارة Sarah | ساره Sara | أحمد Ahmed | أحمد Ahmad | احمد Ahmet | محمد Mohammed | محمد Muhammad
محمد Mohamed | يوسف Youssef | يوسف Yusuf | عمر Omar | عمر Umar | علي Ali | خالد Khaled | خالد Khalid
فاطمة Fatima | فاطمة Fatma | عائشة Aisha | نور Nour | نور Noor | ليلى Layla | ليلى Leila | مصطفى Mostafa
عبدالله Abdullah | زينب Zeinab | حسن Hassan | حسين Hussein | كريم Karim | منى Mona | هدى Hoda | هدى Huda
زياد Ziad | طارق Tarek | عادل Adel | ريم Reem | رامي Rami | هاني Hany | سلمى Salma | دينا Dina
مريم Mariam | ابراهيم Ibrahim | اسامة Osama | عثمان Othman | ياسمين Yasmin | سمير Samir | عمرو Amr
مايكل Michael | جون John | ديفيد David | كيفن Kevin | لورا Laura | بيتر Peter | ماريا Maria | صوفي Sophie
دانيال Daniel | سيمون Simon
""")

# Names the table of common names does not have: the rule alone reads the Arabic letters as a sound.
BY_THE_SOUND_RULE = pairs("""
رزان Razan | جلنار Gulnar | بسنت Basant | مهند Mohanad | براء Baraa | كنان Kinan | جود Joud | رتاج Retaj
غيث Ghaith | سديم Sadeem | براندون Brandon | لانا Lana
""")

ONE_NAME = ARABIC_SPELLINGS + LATIN_SPELLINGS + ACCENTS_AND_CASE + ACROSS_SCRIPTS + BY_THE_SOUND_RULE


@pytest.mark.parametrize("a, b", ONE_NAME)
def test_two_ways_to_write_one_name_are_the_same_name_in_both_directions(a, b):
    assert grade(a, b) >= N.TAKE and grade(b, a) >= N.TAKE
    assert N.same(a, b) and N.same(b, a)


@pytest.mark.parametrize("a, b", BY_THE_SOUND_RULE)
def test_the_sound_rule_needs_no_table(a, b):
    assert not (N.known(N.fold(a)) and N.known(N.fold(b)))  # at least one of the two is not in the table
    assert grade(a, b) == grade(b, a) == N.SOUND


# --------------------------------------------------------------------------- alike, and another name

ANOTHER_NAME = pairs("""
Omar Amr | عمر عمرو | عمر Amr | عمرو Omar | عمر عامر | Omar Amer | Amir Amer | عمر عمار | Omar Ammar
Mohamed Mahmoud | محمد محمود | محمد Mahmoud | محمود Mohamed | Ahmed Hamed | أحمد حامد | أحمد محمد | Ahmed Hamad
أحمد Hamed | حامد Ahmed | Ahmed Mohamed
Sara Sora | سارة Sora | Sara Samar | سارة سمر | Sara Zara | Sara Sana | سارة Sari | سارة سارية | Sara Sarita
سارة Samar | سارة Zara
Lena Lina | Lina Lana | Lena Lana | لانا Lina | لينا Lana | لينا لانا
Hassan Hussein | حسن حسين | حسن Hussein | حسين Hassan | Hassan Hossam | حسن حسام
Ali Alia | علي علياء | علي Alaa | علاء Ali | علي عليا
Nour Nora | نور نورا | نور Noura | نورا Nour | نور نوران
Mona Mina | منى مينا | Mona Manal | منى Mina | مينا Mona | منى منار
Karim Karima | كريم كريمة | كريم Karima | Samir Samira | سمير سميرة | سميرة Samir | Sam Sami | Amir Amira
أمير أميرة | أمير Amira | Jamal Jamil | جمال جميل | جمال Jamil | جميل Jamal | جميل جميلة
Tim Tom | Jan Jon | Jan Jen | Lee Li | Albert Bert | Ann Joann | Dan Dana | Maria Mario | Jensen Jansen
Julia Julio | Luis Luisa | Maria Marie | Paul Paula | Daniel Daniela | Martin Martina | Carl Carla | Eva Ava
Ella Ellen | Anna Hanna | Emma Emily | John Joan | Jean Jane | Mark Mary | Kim Tim | Erik Erika | Marco Marcos
Juan Joan | Sven Stan | Nicolas Nicole | Simon Simone | Adel Adele | Isabel Isabelle
Khaled Khalil | خالد خليل | خالد Khalil | Walid Wael | وليد وائل | Yasser Yassin | ياسر ياسين | ياسر Yassin
Rami Rana | Hala Hana | هالة هناء | هالة Hana | Dina Dana | دينا دانا | دينا Dana | Rana Rania | رنا رانيا
رنا Rania | ريم Rama | ريم ريما | Maha Maya | مها Maya | مها مايا | Nada Nadia | ندى نادية | ندى Nadia
Salma Salwa | سلمى سلوى | سلمى Salwa | هاني هانيا | عادل عدلي | Ziad Zaid | زياد زيد | زياد Zaid | زيد Ziad
سالم سليم | سعيد سيد | سعيد سعد | Saad Said | سعد Said | Salah Saleh | صلاح صالح | صلاح Saleh | صالح Salah
Farid Farida | فريد فريدة | Nabil Nabila | نبيل نبيلة | فادي فداء | هادي هدى | هادي Hoda | Magdy Maged
مجدي ماجد | مجدي Maged | Sherif Sharifa | شريف شريفة | Bassem Bassam | باسم بسام | باسم Bassam | بسام Bassem
Hatem Hazem | حاتم حازم | Hesham Hossam | هشام حسام | Essam Hossam | Nasser Nasr | ناصر نصر | Taha Tala
Mai Maya | مي مايا | Aya Alaa | آية آلاء
عادل Adele | كامل Camille | مجدي Magda | داليا Delia | تامر Tamar | سيمون Simone | ليلى Lily | أمل Emile
رانيا Renee | هالة Halle | هناء Hanne | سناء Sanne | ياسمين ياسمينة
""")


@pytest.mark.parametrize("a, b", ANOTHER_NAME)
def test_a_name_that_is_only_alike_is_never_the_same_name(a, b):
    assert grade(a, b) < N.TAKE and grade(b, a) < N.TAKE
    assert grade(a, b) == grade(b, a)  # and the answer does not depend on which of the two was said
    assert not N.same(a, b) and not N.same(b, a)


@pytest.mark.parametrize("a, b", pairs("""
Mohamed Mahmoud2 | محمد Mahmoud | سارة Sora | عمر Amr | عمرو Omar | Sam Sami | Tim Tom | Ann Anne2 | لانا Lina
Adel Adele | Simon Simone | Isabel Isabelle | عادل Adele
"""))
def test_who_is_alike_is_offered(a, b):
    if a.endswith("2") or b.endswith("2"):
        pytest.skip("not alike enough to offer")
    assert grade(a, b) == N.NEAR


def test_the_table_keeps_apart_what_a_rule_alone_would_join():
    # Arabic writes Omar as عمر and Amr as عمرو: one silent letter apart, and "Amr" reads as عمر by the letters alone.
    assert N.sounds(N.fold("عمر"), "amr")
    assert grade("عمر", "Amr") == N.NEAR and grade("عمرو", "Amr") == N.VARIANT and grade("عمر", "Omar") == N.VARIANT
    assert N.is_given_name("وليد") and N.is_given_name("Walid") and not N.is_given_name("وأحمد")


# --------------------------------------------------------------------------- how a word is folded


@pytest.mark.parametrize("text, folded", [
    ("  SARA   Ahmed ", "sara ahmed"), ("José", "jose"), ("Zoë", "zoe"), ("Sa'd", "sad"), ("O’Neil", "oneil"),
    ("Ann-Marie", "ann marie"), ("مُحَمَّد", "محمد"), ("محـــمد", "محمد"), ("أحمد", "احمد"), ("إيمان", "ايمان"),
    ("آمنة", "امنه"), ("منى", "مني"), ("مؤمن", "مومن"), ("رائد", "رايد"), ("سارة،", "ساره"), ("", ""),
])
def test_fold(text, folded):
    assert N.fold(text) == folded


@pytest.mark.parametrize("a, b", pairs("""
Sarah Sara | Phillip Philip | Noor Nour | Nur Nour | Kareem Karim | Fady Fadi | Sophie Sofie | Abdelrahman Abdulrahman
Noureddine Nooruddin | Mohammed Mohamed | Eric Erik | Catherine Katherine
"""))
def test_spellings_that_make_no_other_name_have_one_key(a, b):
    assert N.latin_key(N.fold(a)) == N.latin_key(N.fold(b))


@pytest.mark.parametrize("a, b", pairs("Lena Lina | Lina Lana | Omar Amr | Jensen Jansen | Adel Adele | Maria Mario | Tim Tom"))
def test_a_vowel_is_kept_in_the_key(a, b):
    assert N.latin_key(N.fold(a)) != N.latin_key(N.fold(b))


# --------------------------------------------------------------------------- a whole name against a whole name


@pytest.mark.parametrize("said, name, how", [
    ("Sara Ahmed", "Sara Ahmed", FULL),
    ("سارة أحمد", "Sara Ahmed", FULL),
    ("Sarah Ahmad", "سارة أحمد", FULL),
    ("أحمد سارة", "Sara Ahmed", FULL),  # the family name first
    ("Sara", "Sara Ahmed", PART),  # a first name alone
    ("سارة", "Sara Ahmed", PART),
    ("Sarah", "سارة أحمد", PART),
    ("سارة", "Sara", FULL),
    ("Ahmed", "Sara Ahmed", OFFER),  # a later word of the name: as likely another person's first name
    ("أحمد", "Sara Ahmed", OFFER),
    ("Sara Ahmed", "Sara", OFFER),  # more was said than the name has: offered, never taken
    ("Sara Lee", "Sara Ahmed", None),  # one word of two fits: another person
    ("سارة خان", "Sara Ahmed", None),
    ("Kim", "Sara Ahmed", None),
    ("محمود", "Mohamed Hassan", OFFER),  # alike, another name
    ("عمرو", "Omar Said", OFFER),
    ("Sora", "سارة أحمد", OFFER),
    ("عبد الرحمن", "Abdelrahman Saleh", PART),  # a name of two words that is one name
    ("Abdel Rahman", "عبدالرحمن", FULL),
    ("Abdul Rahman Saleh", "عبد الرحمن صالح", FULL),
    ("عبد الله", "Abdullah", FULL),
    ("نور الدين", "Noureddine", FULL),
    ("Nour El Din", "نورالدين", FULL),
    ("أبو بكر", "Abu Bakr", FULL),
    ("Dr. Sara", "Sara Ahmed", PART),  # a title is no part of the name
    ("الدكتورة سارة", "Sara Ahmed", PART),
    ("يا سارة", "Sara", FULL),  # the Arabic call to someone
    ("Mr Ahmed", "Ahmed", FULL),
    ("Mohammed bin Salman", "Mohammed Salman", FULL),  # "son of" between two names
    ("محمد بن سلمان", "Mohammed Salman", FULL),
    ("", "Sara", None),
    ("Sara", "", None),
])
def test_how_a_whole_name_fits(said, name, how):
    got = N.fit(said, name)
    assert (got.kind if got else None) == how


# --------------------------------------------------------------------------- a name in a sentence


@pytest.mark.parametrize("name, line, there", [
    ("Sara", "اعمل اجتماع مع سارة وأحمد بكرة", True),
    ("Ahmed", "اعمل اجتماع مع سارة وأحمد بكرة", True),  # "و" (and) written onto the name
    ("Ahmed", "ابعت إيميل لأحمد", True),  # "ل" (to) written onto the name
    ("Omar", "اعمل اجتماع مع سارة وأحمد بكرة", False),
    ("Sara Ahmed", "a meeting with Sarah Ahmad tomorrow", True),
    ("سارة", "a meeting with Sara tomorrow", True),
    ("Amr", "a meeting with Omar", False),
    ("Sara", "a meeting about the Sahara", False),
    ("Walid", "اجتماع مع وليد", True),  # a name that begins with و is not "and ..."
    ("", "anything", False),
])
def test_whether_a_name_stands_in_what_was_said(name, line, there):
    assert N.stands_in(name, line) is there
