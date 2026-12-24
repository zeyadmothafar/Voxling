"""What a spoken (or typed) line means to a guest card. Since 25 Dec 2026 it is never an approval (``SPOKEN_YES``): only
the card's own Yes button invites anyone. The table below still tells a plain yes from a plain no and from anything else,
so that a yes leaves the card up (and Voxling says to press Yes), a no takes it away, and other words go to the model.

What the table was built for, and may be used for again once ``SPOKEN_YES`` can be turned on: a yes only when the whole
line is a line of one table. A yes to a guest card invites every guest on it, and an invitation emails a real person. Three reviews on 24 Dec 2026
each found a line that meant one guest and invited all of them, because the answer was worked out from its words: the
yes word was found, the step's verb and its object were taken out, polite words were skipped, and what was left over
decided. "Sí, invítala." ("yes, invite her") left nothing over. So nothing is worked out here any more:

* **Yes** is an exact list (``TABLE``). The line is folded (case, punctuation, accents, Arabic letter forms) and held
  against it whole. A line of the table is one phrase of ``yes``, or one of ``go``, ``everyone``, ``both`` (a card of two
  only) or ``counted`` (a card of that many only), or a ``yes`` phrase followed by one of those; and after any of them, one
  ``polite`` phrase. Nothing is taken out of a line, no verb is built from a stem, and no word is skipped: what is not a
  line of the table is not a yes. No phrase in it has a singular pronoun, "that one", a number that is not the card's, or
  a verb that asks for a change (``NEVER``, which a test holds every line of the table against).
* **A name of the card beats the list** (``collides``): a line with a word that may be what a guest of this card is
  called (their name, the name as it was said, the part of the address before the @) is not a yes for this card. "Dale."
  is "go ahead" in Spanish and a guest in the list. So that the user is never left without a spoken yes, such a card
  names one phrase that does not collide (``safe_yes``: the first of ``ORDER``), beside its Yes button.
* **No** is a short exact list too (``NO``).
* **Polite words alone** ("thanks", "um") say nothing: the card stays.
* **Anything else** is something said about the guests, the event or the time: the card is taken away, nothing is saved,
  and the voice gets the words (``brain.live.tools``).

Several lines said one after another (``tools`` holds a yes for a moment, so "Yes," + "just Sara." is judged as one) are
a yes when the whole is a line of the table, or when each of them is one.
"""
from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator

from voxling.core import people as P

YES, NO, CHANGED = "yes", "no", "changed"
QUIET = "quiet"  # polite words alone (inside this module; ``judge`` gives None for it)

# Does a spoken or typed yes approve a guest card? No: by decision, after four reviews (24 and 25 Dec 2026) each found a
# way to save an event with guests, and email real people, on words that were no yes to all of them. A guest card is
# approved only by its own Yes button (``ui.guest_card`` -> ``guest_card.press``), and the skill takes guests from no
# card without that press (``skills.guests.settle``). With this False a line of the table leaves the card up and
# Voxling says once to press Yes on it (``brain.live.tools._card_line``).
#
# It may be set to True only when every one of these findings of the fourth review is closed, each with a test that runs
# through the live conversation and the real skill:
#   1  a guest's name that is also a filler ("Ben", "Um", "Bon", "So", "Oh", "Tja") is judged as a filler first, so the
#      name rule never sees it: "Ben." left the card up and the next "Yes." invited both;
#   2  lines of the table that mean a change or fewer guests: Arabic "أجل" (also "postpone") and "الاثنين" (also
#      "Monday"), Spanish "a las dos" / "a las tres" (clock times), a feminine "invítalas" / "toutes" on a mixed card;
#   3  the hold looks only for speech that began after the yes line was written out: "Just Sara." said before that and
#      written out after the hold invited both;
#   4  a yes begun before the card came up can count (``_speech_at`` is the last start of any sound: a cough after the
#      card moves it), and "No wait, just Sara." said across the card is dropped while a later yes is taken;
#   6  ``guest_card.SHOWN_S`` (0.6 s): a yes to the question before approves the card that took its place;
#   7  a sound after the yes ends the hold after about 11 s with the wrong reason, and ``confirm`` waits only 6 s;
#   10 folding drops what changes the meaning: "Yes?!", a thumbs-down after "yes", "Si…";
#   11 names that sound like a yes within one script (Jess, Wes, Tess; نعيم, كمال) are not caught.
# (Findings 5, 8, 9 and 12 of that review were closed with this decision.) And two gaps in the tests of the hold that
# the review named: ``tools.CARD_HOLD_S`` set to 0 fails no test (the guest tests always replace it with a short one),
# and the check ``spoke >= pc.raised_at`` in ``tools._after_card`` can be taken out unnoticed.
SPOKEN_YES = False

# A line that takes a card away and says no, or that something is wrong: what was typed on that card is then not carried
# to the next one (``guest_card.withdraw``). Finding 12 of the fourth review: an address typed with a slip, then "No
# wait, use Sara's usual address", was named once more on the next card. Any word of these, in any of the languages:
# losing what was typed costs the user a few keys, and keeping an address they turned down names it to them again.
_WRONG = ("no nope nah not don't wrong mistake typo incorrect instead other another different usual "
          "mal equivocado equivocada incorrecto incorrecta error otro otra "
          "non pas faux fausse erreur mauvais mauvaise autre "
          "nee niet fout verkeerd andere ander "
          "لا لأ مش غلط خطأ ليس غير ثاني تاني")


@dataclass(frozen=True)
class Yes:
    """One language's plain yeses, as people write them; commas part the phrases."""

    yes: str  # a yes, alone
    polite: str  # after a yes, or alone (then it says nothing)
    go: str  # the step itself, with no object or a plural or neuter one: alone, or after a yes
    everyone: str  # every guest, in so many words: alone, or after a yes
    both: str  # ... which is every guest only on a card of two
    counted: dict[int, str] = field(default_factory=dict)  # ... and only on a card of that many
    no: str = ""  # a plain no
    quiet: str = ""  # sounds and fillers that say nothing yet
    order: str = ""  # the yes that a card names when a guest's name sounds like one: the first that does not collide


TABLE: dict[str, Yes] = {
    "en": Yes(
        yes="yes, yeah, yep, yup, yes yes, ok, okay, ok yes, okay yes, yes ok, yes okay, sure, yes sure, yeah sure, "
            "sure thing, of course, yes of course, absolutely, definitely, certainly, yes indeed, alright, all right, "
            "yes alright, yes all right, right, yes right, that's right, yes that's right, correct, yes correct, "
            "that's correct, yes that's correct, that is correct, yes that is correct, fine, that's fine, yes that's fine, "
            "it's fine, yes it's fine, exactly, yes exactly, perfect, perfect yes, yes perfect, great, sounds good, "
            "yes sounds good, looks good, all good, yes all good, confirm, confirmed, i confirm, i agree, agreed, "
            "approved, i approve, that works, works for me",
        polite="please, thanks, thank you, thank you very much",
        go="go ahead, go for it, do it, do that, please do, just do it, let's do it, let's go, please go ahead, "
           "go ahead and do it, go ahead and send it, go ahead and send them, go ahead and invite them, "
           "go ahead and save it, invite, send, save, invite them, send it, send them, save it, add them, send it out, "
           "send them out, just send it, save it and invite them, save it and send it, save and invite them, "
           "send it to them, send the invitation, send the invitations, send the invites, send out the invitations, "
           "send them the invitation, send them the invitations",
        everyone="all of them, everyone, everybody, them, them all, all the guests, to all of them, to everyone, "
                 "invite them all, invite all of them, invite everyone, invite everybody, send it to all of them, "
                 "send it to everyone",
        both="both, both of them, the two of them, the both of them, them both, both guests, those two, these two, "
             "the two, to both, to both of them, invite both, invite them both, invite both of them, send it to both, "
             "send it to both of them, add both, add them both",
        counted={3: "all three, all three of them, the three of them, those three, invite all three",
                 4: "all four, all four of them, the four of them, invite all four",
                 5: "all five, all five of them, the five of them", 6: "all six, all six of them, the six of them"},
        no="no, nope, nah, no no, no thanks, no thank you, cancel, cancel it, cancel that, stop, don't, do not, "
           "no don't, don't do it, don't send it, don't send anything, don't save it, don't invite them, "
           "don't invite anyone, no don't invite anyone, nobody, no one, none of them, never mind, forget it, not now",
        quiet="um, uh, uhm, er, hmm, hm, mm, well, so, oh, ah",
        order="yes, go ahead, okay, confirm, I agree",
    ),
    "es": Yes(
        yes="sí, sí sí, claro, sí claro, claro que sí, vale, sí vale, vale sí, de acuerdo, sí de acuerdo, por supuesto, "
            "sí por supuesto, desde luego, correcto, sí correcto, exacto, exactamente, eso es, así es, sí así es, "
            "perfecto, sí perfecto, genial, está bien, sí está bien, muy bien, todo bien, todo correcto, ok, okay, okey, "
            "sí ok, ok sí, listo, confirmo, confirmado",
        polite="por favor, gracias, muchas gracias",
        go="adelante, hazlo, hágalo, dale, venga, invítalos, invítalas, envíalo, envíala, mándalo, mándala, guárdalo, "
           "agrégalos, añádelos, envía la invitación, envía las invitaciones, envíales la invitación, "
           "envíales las invitaciones, mándales la invitación",
        everyone="todos, todas, a todos, a todas, todos ellos, a todos ellos, todo el mundo, a todo el mundo, ellos, "
                 "a ellos, ellas, a ellas, invita a todos, invítalos a todos, invítalas a todas",
        both="los dos, las dos, a los dos, a las dos, ambos, ambas, a ambos, a ambas, ellos dos, invita a los dos, "
             "invítalos a los dos, invita a ambos",
        counted={3: "los tres, las tres, a los tres, a las tres, invítalos a los tres", 4: "los cuatro, las cuatro, a los cuatro",
                 5: "los cinco, las cinco, a los cinco", 6: "los seis, las seis, a los seis"},
        no="no, no no, no gracias, cancela, cancelar, cancélalo, para, no lo hagas, no lo envíes, no los invites, "
           "no invites a nadie, nadie, a nadie, ninguno, déjalo, olvídalo, mejor no, ahora no",
        quiet="eh, em, mmm, pues, bueno, a ver",
        order="sí, adelante, de acuerdo, correcto, confirmo",
    ),
    "fr": Yes(
        yes="oui, oui oui, ouais, d'accord, oui d'accord, c'est d'accord, ok, okay, oui ok, ok oui, bien sûr, "
            "oui bien sûr, tout à fait, oui tout à fait, absolument, exactement, oui exactement, c'est ça, oui c'est ça, "
            "c'est bon, oui c'est bon, c'est correct, correct, parfait, oui parfait, très bien, entendu, ça marche, "
            "oui ça marche, ça me va, je confirme, confirmé",
        polite="s'il te plaît, s'il vous plaît, merci, merci beaucoup",
        go="vas-y, allez-y, fais-le, faites-le, envoie, envoyez, invite-les, invitez-les, envoie-le, envoyez-le, "
           "enregistre-le, ajoute-les, ajoutez-les, envoie l'invitation, envoyez l'invitation, envoie les invitations, "
           "envoyez les invitations, envoie-leur, envoyez-leur, envoie-leur l'invitation, envoyez-leur l'invitation",
        everyone="tous, toutes, tout le monde, à tous, à tout le monde, eux, à eux, eux tous, invite tout le monde, "
                 "invitez tout le monde, invite-les tous, invitez-les tous",
        both="les deux, tous les deux, toutes les deux, à tous les deux, aux deux, eux deux, invite les deux, "
             "invite-les tous les deux",
        counted={3: "les trois, tous les trois, toutes les trois", 4: "les quatre, tous les quatre",
                 5: "les cinq, tous les cinq", 6: "les six, tous les six"},
        no="non, non non, non merci, annule, annulez, annuler, arrête, arrêtez, ne le fais pas, n'envoie rien, "
           "ne les invite pas, n'invite personne, personne, aucun, laisse tomber, pas maintenant",
        quiet="euh, heu, hum, ben, bon, alors",
        order="oui, d'accord, vas-y, c'est bon, je confirme",
    ),
    "nl": Yes(
        yes="ja, ja ja, jawel, jazeker, ja zeker, ja hoor, zeker, oké, ok, okay, ja oké, ja ok, oké ja, prima, ja prima, "
            "is goed, ja is goed, dat is goed, ja dat is goed, goed, ja goed, akkoord, ja akkoord, natuurlijk, "
            "ja natuurlijk, tuurlijk, klopt, dat klopt, ja dat klopt, precies, ja precies, perfect, top, helemaal goed, "
            "correct, ik bevestig",
        polite="graag, alsjeblieft, alstublieft, dank je, dank je wel, dank u, dank u wel, bedankt, dankjewel",
        go="doe maar, doe het maar, doe het, ga je gang, ga uw gang, ga maar, uitnodigen, versturen, nodig ze uit, "
           "nodig hen uit, nodig ze maar uit, stuur maar, stuur het, stuur het maar, stuur ze, verstuur het, "
           "verstuur maar, sla het op, voeg ze toe, stuur de uitnodiging, stuur de uitnodigingen, "
           "verstuur de uitnodiging, verstuur de uitnodigingen",
        everyone="allemaal, iedereen, ze allemaal, hen allemaal, naar iedereen, aan iedereen, nodig ze allemaal uit, "
                 "nodig iedereen uit",
        both="allebei, beide, beiden, alle twee, ze allebei, hen allebei, die twee, nodig ze allebei uit, "
             "nodig beiden uit, nodig ze beiden uit",
        counted={3: "alle drie, ze alle drie, die drie, nodig ze alle drie uit", 4: "alle vier, ze alle vier",
                 5: "alle vijf, ze alle vijf", 6: "alle zes, ze alle zes"},
        no="nee, nee nee, nee bedankt, nee dank je, annuleer, annuleren, stop, niet doen, doe maar niet, doe het niet, "
           "niet versturen, nodig niemand uit, niemand, laat maar, toch niet, nu niet",
        quiet="eh, uh, uhm, hmm, nou, tja",
        order="ja, doe maar, akkoord, prima, is goed",
    ),
    "ar": Yes(
        yes="نعم, نعم نعم, اي نعم, ايوه, ايوا, أيوة, اه, آه, أجل, تمام, نعم تمام, تمام تمام, أكيد, نعم أكيد, بالتأكيد, طبعا, "
            "نعم طبعا, بالطبع, موافق, موافقة, نعم موافق, أنا موافق, أنا موافقة, أوافق, ماشي, طيب, زين, اوكي, أوكي, اوك, حاضر, "
            "صح, صحيح, نعم صحيح, مظبوط, بالضبط, بالظبط, ممتاز",
        polite="من فضلك, لو سمحت, شكرا, شكرا لك, شكرا جزيلا",
        go="تفضل, اتفضل, يلا, نفذ, كمل, استمر, ابعت, ارسل, احفظ, ادعهم, اعزمهم, ادعوهم, "
           "ضيفهم, اضفهم, ارسلها, ابعتها, احفظها, ارسل الدعوة, ابعت الدعوة, ارسل الدعوات, ابعت الدعوات, ارسل لهم, "
           "ابعت لهم, ابعتلهم, ارسلها لهم, ابعتها لهم, ارسل الدعوة لهم, ابعت الدعوة لهم",
        everyone="كلهم, الكل, الجميع, للجميع, للكل, لهم, هم, ادعهم كلهم, اعزمهم كلهم, ادع الجميع, اعزم الكل",
        both="الاثنين, الاتنين, التنين, كلاهما, هما, لهما, هما الاثنين, هم الاثنين, هما الاتنين, ادعهما, اعزمهما, "
             "ادع الاثنين, اعزم الاتنين",
        counted={3: "الثلاثة, التلاتة, هم الثلاثة, كلهم الثلاثة", 4: "الاربعة, هم الاربعة", 5: "الخمسة, هم الخمسة",
                 6: "الستة, هم الستة"},
        no="لا, لا لا, لأ, لاء, لا شكرا, الغ, الغي, الغيها, الغاء, كنسل, وقف, توقف, بلاش, لا ترسل, لا تبعت, لا تدعهم, "
           "لا تعزمهم, لا تدع احدا, لا تعزم حد, لا احد, ولا حد, لا اريد, مش عايز, خلاص لا, انس الموضوع, مش دلوقتي, ليس الان",
        quiet="امم, اممم, يعني, اا",
        order="نعم, موافق, ايوه, تمام, أكيد",
    ),
}

# Words that no line of the table may hold: they point at one guest, or ask for something else than the card does. A
# test holds every line of the table against them, so a phrase added later can not bring one in.
NEVER = {
    "en": "him, her, he, she, his, hers, that one, this one, one, first, second, third, last, other, others, only, except, "
          "but, not, without, instead, also, plus, move, rename, replace, copy, forward, share, post, reply, draft, mail, "
          "email, book, delete, remove, cancel, change, edit, update, reschedule, postpone, later, tomorrow",
    "es": "le, a él, ella, ese, esa, esto, uno, una, primero, primera, segundo, "
          "último, solo, solamente, salvo, excepto, pero, sin, invítalo, invítala, invítale, agrégala, agrégalo, "
          "añádela, añádelo, envíale, envíaselo, mándasela, mueve, muévelo, cambia, borra, quita",
    "fr": "lui, elle, il, la, celui, celle, premier, première, dernier, seulement, sauf, mais, sans, invite-la, "
          "invite-le, invitez-la, invitez-le, ajoute-la, ajoute-le, envoie-lui, déplace, remplace, change, supprime, annule",
    "nl": "hem, haar, hij, zij, die ene, deze, dit, dat ene, ene, eerste, tweede, laatste, alleen, behalve, maar niet, zonder, "
          "verplaats, vervang, wijzig, verwijder",
    "ar": "له, لها, هو, هي, ده, دي, هذا, هذه, ذلك, تلك, الاول, الاولى, الثاني, الاخير, فقط, بس, الا, ماعدا, بدون, لكن, "
          "ادعه, ادعها, اعزمه, اعزمها, ضيفه, ضيفها, اضفه, اضفها, ابعتله, ابعتلها, انقله, استبدله, غير, احذف",
}

_APOSTROPHES = re.compile("['\u2019\u2018\u02bc`\u00b4]")


def fold(text: Any) -> str:
    """A line to compare: as ``people.fold`` folds a name (small letters, no accents, no Arabic vowel marks, one form of
    each Arabic letter, letters and digits only), with apostrophes gone first ("that's" and "thats" are one) and a letter
    said three times or more written once ("yesss")."""
    flat = P.fold(_APOSTROPHES.sub("", str(text or "")))
    return re.sub(r"([^\W\d_])\1{2,}", r"\1", flat)


WRONG = frozenset(fold(w) for w in _WRONG.split())  # folded as a line is


def _phrases(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(p for p in (fold(part) for part in text.split(",")) if p))


@dataclass(frozen=True)
class _Folded:
    yes: frozenset[str]
    polite: frozenset[str]
    step: dict[int, frozenset[str]]  # guests on the card -> go, everyone, and both or counted for that many
    no: frozenset[str]  # a plain no, alone or with a polite phrase after it
    quiet: frozenset[str]  # single words
    order: tuple[str, ...]
    words: frozenset[str]  # every word of every column


def _folded(lang: str) -> _Folded:
    t = TABLE[lang]
    base = frozenset(_phrases(t.go)) | frozenset(_phrases(t.everyone))
    step = {0: base, 2: base | frozenset(_phrases(t.both))}
    for n, text in t.counted.items():
        step[n] = base | frozenset(_phrases(text))
    polite = frozenset(_phrases(t.polite))
    columns = (t.yes, t.polite, t.go, t.everyone, t.both, *t.counted.values())
    no = frozenset(_phrases(t.no))
    return _Folded(frozenset(_phrases(t.yes)), polite, step, no | frozenset(f"{n} {p}" for n in no for p in polite),
                   frozenset(w for p in (*_phrases(t.quiet), *polite) for w in p.split()), _phrases(t.order),
                   frozenset(w for text in columns for p in _phrases(text) for w in p.split()))


_LANGS: dict[str, _Folded] = {lang: _folded(lang) for lang in TABLE}
MAX_WORDS = max(len(p.split()) for f in _LANGS.values() for p in (*f.yes, *f.polite, *(q for s in f.step.values() for q in s)))


def _is_yes_line(words: list[str], guests: int) -> bool:
    """The folded line is a line of the table for a card of so many guests: [yes] [go | everyone | both | counted],
    then at most one polite phrase; one of the first two at least. Each part is a whole phrase of its column."""
    n = len(words)
    if not 0 < n <= 3 * MAX_WORDS:
        return False
    for f in _LANGS.values():
        step = f.step.get(guests, f.step[0])
        for end in range(n, 0, -1):  # where the polite phrase begins (``n``: there is none)
            if end < n and " ".join(words[end:]) not in f.polite:
                continue
            head = " ".join(words[:end])
            if head in f.yes or head in step:
                return True
            if any(" ".join(words[:cut]) in f.yes and " ".join(words[cut:end]) in step for cut in range(1, end)):
                return True
    return False


def lines(lang: str, guests: int = 0) -> Iterator[str]:
    """Every line of one language's table for a card of so many guests, folded: the whole list, for a test or a reader."""
    f = _LANGS[lang]
    step = sorted(f.step.get(guests, f.step[0]))
    heads = [*sorted(f.yes), *step, *(f"{y} {s}" for y in sorted(f.yes) for s in step)]
    for head in heads:
        yield head
        for polite in sorted(f.polite):
            yield f"{head} {polite}"


# --------------------------------------------------------------------------- a name of the card beats the list

_ARABIC_SOUND = {"ب": "b", "پ": "b", "ت": "t", "ث": "t", "ج": "j", "ح": "h", "خ": "k", "د": "d", "ذ": "d", "ر": "r", "ز": "z",
                 "س": "s", "ش": "S", "ص": "s", "ض": "d", "ط": "t", "ظ": "z", "غ": "j", "ف": "f", "ڤ": "f", "ق": "k", "ك": "k",
                 "گ": "j", "ل": "l", "م": "m", "ن": "n", "ه": "h"}
_LATIN_PAIRS = (("sh", "S"), ("ch", "S"), ("ph", "f"), ("kh", "k"), ("gh", "j"), ("th", "t"), ("dh", "d"), ("ck", "k"))
_LATIN_ONE = str.maketrans({"c": "k", "q": "k", "g": "j", "v": "f", "p": "b"})
_FITS = {"a": "ae", "u": "ouw", "i": "iye"}  # an Arabic long vowel, and the Latin letters that can write it


def _arabic_sound(word: str) -> tuple[list[str], list[str]] | None:
    """(the consonants, what stands between them: before the first, between each two, after the last) of a word in
    Arabic letters. Between: "a", "u", "i" for a long vowel, "c" for a letter that carries a short one (ع, a hamza).
    و and ي are consonants at the start of a word only; after a first ا they are one vowel with it ("اوكي" is "okay")."""
    cons: list[str] = []
    gaps = [""]
    for i, c in enumerate(word):
        after = word[i + 1] if i + 1 < len(word) else ""
        if c == "ا":
            gaps[-1] += "a"
        elif c in "عء":
            gaps[-1] += "c"
        elif c in "وي":
            if i == 0 and after:
                cons.append("w" if c == "و" else "y")
                gaps.append("")
            elif not (i == 1 and word[0] == "ا"):
                gaps[-1] += "u" if c == "و" else "i"
        elif c == "ه" and not after:
            gaps[-1] += "h"  # a last ه (and ة): an "a", an "ah" or nothing
        elif c in _ARABIC_SOUND:
            cons.append(_ARABIC_SOUND[c])
            gaps.append("")
        else:
            return None
    return cons, gaps


def _latin_sound(word: str) -> tuple[list[str], list[str]] | None:
    """The same of a word in Latin letters: the consonants, and the vowel letters between them."""
    if not word.isalpha() or not word.isascii():
        return None
    for pair, one in _LATIN_PAIRS:
        word = word.replace(pair, one)
    word = re.sub(r"([^aeiou])\1+", r"\1", word.translate(_LATIN_ONE).replace("x", "ks"))
    cons: list[str] = []
    gaps = [""]
    for i, c in enumerate(word):
        before, after = word[i - 1] if i else "", word[i + 1] if i + 1 < len(word) else ""
        if c in "aeiou" or (c in "yw" and i):
            gaps[-1] += c  # y and w are consonants at the start of a word only ("Zayn", "Marwan", "Toby")
        elif c == "h" and not after and before in "aeiouyw":
            continue  # "Sarah"
        else:
            cons.append(c)
            gaps.append("")
    return cons, gaps


def _sounds_like(arabic: str, latin: str) -> bool:
    """Could a word in Arabic letters and one in Latin letters be the same name? The same consonants in the same order,
    every long vowel of the Arabic word written in the Latin one where it stands, and a vowel at the start or the end of
    one only where the other has one too. Arabic writes no short vowels, so the Latin word's other vowels are free.

    Tighter than the consonants alone (``people.may_be``), which made "sure" a way to say سارة, "yes" عيسى, and نعم, تمام
    and يلا the names Naomi, Tom and Ali: a card with such a guest took none of those for a yes."""
    a, b = _arabic_sound(arabic), _latin_sound(latin)
    if a is None or b is None or a[0] != b[0] or not a[0]:
        return False
    last = len(a[1]) - 1
    for i, (ours, theirs) in enumerate(zip(a[1], b[1])):
        left = theirs
        for vowel in (v for v in ours if v in _FITS):
            fits = "aeiouyw" if (i == 0 and vowel == "a") else _FITS[vowel] + ("a" if i == last and vowel == "i" else "")
            at = next((k for k, c in enumerate(left) if c in fits), -1)
            if at < 0:
                return False
            left = left[at + 1:]
        if i in (0, last) and bool(ours) != bool(theirs):
            return False  # "Omar" begins with a vowel and عمر with its carrier; "Naomi" ends in one and نعم does not
    return True


def called_like(word: str, mark: str) -> bool:
    """Could ``word`` of a spoken line be ``mark``, a word a guest is called by? In one script: the same word or one
    letter apart (``people.may_be``, never looser than that), a short form or the name inside the word ("Vale" for
    Valentina, "all" for Al, "okay" for Kay, "right" for Wright). In two scripts: ``_sounds_like``."""
    a, b = P.fold(word), P.fold(mark)
    if not a or not b:
        return False
    if a == b:
        return True
    arabic = [any("\u0600" <= c <= "\u06ff" for c in w) for w in (a, b)]
    if arabic[0] != arabic[1]:
        if min(len(a), len(b)) < 3:
            return False
        return _sounds_like(a, b) if arabic[0] else _sounds_like(b, a)
    if P.may_be(a, b):
        return True
    if (len(a) >= 3 and b.startswith(a)) or (len(b) >= 2 and a.startswith(b)):
        return True
    return (len(b) >= 3 and a.endswith(b)) or (len(a) >= 4 and b.endswith(a))


def marks(card: Any) -> frozenset[str]:
    """The words a guest of this card may be called by: of the name, of what was said, of the part of the address before
    the @, and of each person the name could be. One letter alone is no name, and two letters are one only as the first
    word ("Al Green", "Jo"): "de" in "Jan de Vries" is what nobody is called, and it made a card of its own of every
    such name ("definitely", "les deux")."""
    out: set[str] = set()
    for guest in (card.get("guests") if isinstance(card, dict) else None) or ():
        if not isinstance(guest, dict):
            continue
        texts = [guest.get("name"), str(guest.get("said") or "").partition("@")[0], str(guest.get("address") or "").partition("@")[0]]
        for option in guest.get("options") or ():
            if isinstance(option, dict):
                texts += [option.get("name"), str(option.get("address") or "").partition("@")[0]]
        for text in texts:
            for at, word in enumerate(P.words(re.sub(r"[._+\-\d]+", " ", str(text or "")))):
                if len(word) > 2 or (len(word) == 2 and at == 0):
                    out.add(word)
                if word.startswith("ال") and len(word) > 4:
                    out.add(word[2:])  # "الطيب" is called "طيب" too
    return frozenset(out)


def collides(text: Any, card: Any) -> bool:
    """A word of this line may be what a guest of the card is called: the line is no yes for this card."""
    names = marks(card)
    return any(called_like(word, mark) for word in fold(text).split() for mark in names)


@functools.lru_cache(maxsize=64)
def _safe(names: frozenset[str]) -> tuple[bool, tuple[tuple[str, str], ...]]:
    special = any(called_like(word, mark) for f in _LANGS.values() for word in f.words for mark in names)
    safe = []
    for lang, f in _LANGS.items():
        written = [p.strip() for p in TABLE[lang].order.split(",")]
        free = next((w for w, p in zip(written, f.order) if not any(called_like(x, m) for x in p.split() for m in names)), "")
        safe.append((lang, free))
    return special, tuple(safe)


def safe_yes(card: Any) -> dict[str, str]:
    """For a card with a guest whose name sounds like a way to say yes: per language, the one phrase to say (the first of
    ``ORDER`` that does not collide; "" when none is left, and only the Yes button approves). {} for any other card."""
    special, safe = _safe(marks(card))
    return dict(safe) if special else {}


# --------------------------------------------------------------------------- the answer


def _guests(card: Any) -> int:
    return sum(1 for g in (card.get("guests") if isinstance(card, dict) else None) or () if isinstance(g, dict))


def rejects(said: Any) -> bool:
    """Does this line say no, or that something is wrong (``WRONG``)?"""
    return any(w in WRONG for w in fold(said).split())


def _one(text: str, card: Any, names: bool = True) -> str:
    raw = str(text or "").strip()
    words = fold(raw).split()
    if not words:
        return QUIET
    if raw.endswith(("?", "\u061f")) or raw.startswith("\u00bf"):
        return CHANGED  # a question about the card is no answer to it ("Yes?", "Both?")
    line = " ".join(words)
    if any(line in f.no for f in _LANGS.values()):
        return NO
    if any(all(w in f.quiet for w in words) for f in _LANGS.values()):
        return QUIET
    if _is_yes_line(words, _guests(card)):
        # A name of the card beats the list (only where a yes can approve: ``names``).
        return CHANGED if names and collides(line, card) else YES
    return CHANGED


def judge(said: Any, card: Any, *, names: bool = True) -> str | None:
    """What the user said to a guest card: ``YES``, ``NO``, ``CHANGED`` (anything else that says something: the card is
    taken away), or None (polite words alone: the card stays). ``said``: the line, or the lines said one after another
    while a yes was held (``tools``): they are a yes when the whole is a line of the table or each of them is one, and a
    no when the newest is one. ``names`` False: a word that may be a guest's name does not turn a yes into a change.
    That rule guards a yes that approves; where none does (``SPOKEN_YES``), it would only take a card away for "okay"
    because a guest is called Okan."""
    pieces = [said] if isinstance(said, str) else [str(p) for p in said or ()]
    pieces = [p for p in pieces if fold(p)]
    if not pieces:
        return None
    kinds = [_one(p, card, names) for p in pieces]
    whole = _one(" ".join(pieces), card, names) if len(pieces) > 1 else kinds[0]
    if kinds[-1] == NO or whole == NO:
        return NO
    if whole == YES or (YES in kinds and all(k in (YES, QUIET) for k in kinds)):
        return YES
    if all(k == QUIET for k in kinds):
        return None
    return CHANGED


def beaten(said: Any, card: Any) -> bool:
    """The line is a line of the table and no yes for this card, because a word of it may be a guest's name."""
    line = fold(said)
    return _is_yes_line(line.split(), _guests(card)) and collides(line, card)


def unsafe(lang: str, guests: int = 0) -> Iterable[tuple[str, str]]:
    """(a line of the table, the word of ``NEVER`` it holds): what a test must find empty."""
    never = [f" {p} " for p in _phrases(NEVER[lang])]
    for line in lines(lang, guests):
        for bad in never:
            if bad in f" {line} ":
                yield line, bad.strip()


__all__ = ["CHANGED", "NO", "TABLE", "NEVER", "YES", "beaten", "called_like", "collides", "fold", "judge", "lines", "marks",
           "safe_yes", "unsafe"]
