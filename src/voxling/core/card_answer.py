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


# --------------------------------------------------------------------------- what a line does, now that none approves


WHERE = "where"  # the user asks where the card or its button is: they are told, once, and the card stays

# Since the fourth review nothing said approves a card, so leaving a card up is always safe. The fifth review (25 Dec
# 2026) ran the answers people give to "press Yes on the card" through ``judge``: "ok I will", "I pressed it", "one
# second", "where is it?" each took the card away, the model then showed a new one, and that can go round for ever. So
# a card is taken away only by a plain no, or by a line that asks for a change: it names a guest of the card, an email
# address, a day or a time, or has a word of change or of limit. Every other line leaves the card up.
#
# Said while one finds the card: the card stays and nothing is said.
_WAIT = {
    "en": "wait, wait a second, wait a sec, wait a moment, wait a minute, wait one second, wait please, please wait, hold on, "
          "hold on a second, hold on a sec, hold on a moment, hold on please, hang on, hang on a second, hang on a sec, "
          "one second, one sec, one moment, one minute, a second, a sec, a moment, just a second, just a sec, just a moment, "
          "just a minute, just one second, just one moment, give me a second, give me a sec, give me a moment, "
          "give me a minute, give me one second, let me see, let me look, let me check, let me find it, i'm looking, "
          "i am looking, looking, checking, one second please, one moment please, just a second please, "
          "just a moment please, ok one second, okay one second, ok wait, okay wait, ok hold on, okay hold on, "
          "ok one moment, okay one moment, ok just a second, okay just a second",
    "es": "espera, espere, espérate, un momento, un momentito, un segundo, un segundito, un minuto, dame un segundo, "
          "dame un momento, dame un minuto, espera un momento, espera un segundo, déjame ver, a ver, ya voy, voy, "
          "un momento por favor, un segundo por favor, estoy mirando, lo estoy buscando, vale un momento, ok un momento",
    "fr": "attends, attendez, une seconde, une minute, un instant, un moment, deux secondes, deux minutes, "
          "attends une seconde, attendez une seconde, attends un instant, attendez un instant, laisse-moi voir, "
          "laissez-moi voir, je regarde, je cherche, une seconde s'il te plaît, une seconde s'il vous plaît, "
          "un instant s'il vous plaît, ok une seconde, d'accord une seconde",
    "nl": "wacht, wacht even, wacht eens, even wachten, momentje, een momentje, een moment, een seconde, even, eventjes, "
          "heel even, ogenblik, een ogenblik, laat me kijken, even kijken, ik kijk, ik zoek, momentje graag, "
          "ok momentje, oké momentje, ok even, oké even",
    "ar": "لحظة, لحظة واحدة, لحظة من فضلك, لحظة لو سمحت, ثانية, ثانية واحدة, دقيقة, دقيقة واحدة, استنى, استنى شوية, "
          "استنى لحظة, انتظر, انتظر لحظة, شوية, شوي, خليني أشوف, أنا بدور, ثواني, طيب لحظة, تمام لحظة",
}
# Asked when the card is not found: by a phrase of the line.
_WHERE = {
    "en": "where, which card, what card, which button, what button, i don't see, i dont see, i do not see, i can't see, "
          "i cant see, i cannot see, can't find, cant find, cannot find, there is no, there's no, no card, no button, "
          "nothing here, nothing there, not there, not here, isn't there, not showing, doesn't show, how do i, how can i",
    "es": "dónde, cuál tarjeta, qué tarjeta, cuál botón, qué botón, no la veo, no lo veo, no veo, no la encuentro, "
          "no lo encuentro, no encuentro, no hay, cómo lo, cómo la, cómo hago, cómo puedo",
    "fr": "où est, où ça, où se trouve, c'est où, elle est où, il est où, quelle carte, quel bouton, je ne vois, "
          "je ne la vois, je la vois pas, je vois pas, je ne trouve, je trouve pas, il n'y a pas, y a pas, comment je, "
          "comment faire",
    "nl": "waar, welke kaart, welke knop, zie geen, zie ik niet, zie het niet, zie hem niet, zie niets, zie niks, "
          "niet vinden, er is geen, hoe doe ik, hoe kan ik",
    "ar": "وين, أين, فين, أي بطاقة, أي كارت, أي زر, مش شايف, مش شايفة, مو شايف, ما أشوف, لا أرى, ما في, مفيش, كيف, ازاي",
}
# A word that only says no to something ("I don't see it"): with a question where the card is, it is no change.
_NEGATION = {
    "en": "no, not, don't, dont, can't, cant, cannot, isn't, isnt, doesn't, doesnt, won't, wont, never, nope, nothing",
    "es": "no, tampoco, nunca, nada, ninguno, ninguna, ningún", "fr": "non, pas, ne, n, jamais, rien, aucun, aucune",
    "nl": "nee, niet, geen, nooit, niets, niks",
    "ar": "لا, مش, مو, ليس, مفيش",
}
# Words of change and of limit: whoever says one wants another card, or none.
_CHANGE = {
    "en": "just, only, without, except, excluding, exclude, instead, remove, delete, drop, add, include, also, too, plus, "
          "as well, change, move, rename, cancel, replace, swap, switch, edit, update, fix, wrong, mistake, incorrect, "
          "different, another, other, else, actually, but, rather, reschedule, postpone, later, earlier, sooner, shorter, "
          "longer, him, her, hers, his, alone, neither, nobody, someone, somebody, the first, first one, the second, "
          "second one, the third, third one, the last, last one, that one, this one, one of them, use, make it, set it, "
          "skip, leave out, take out, take off, address, spelling, spelled, spelt, misspelled, typo, call it, name it, "
          "put it, changed, changed my mind, change my mind, scrap, scrap that, scrap it",
    "es": "solo, solamente, únicamente, nada más, sin, excepto, salvo, menos, en vez, en lugar, quita, quitar, quítala, "
          "quítalo, elimina, eliminar, borra, borrar, añade, añadir, agrega, agregar, incluye, también, además, cambia, "
          "cambiar, cámbialo, mueve, mover, renombra, cancela, reemplaza, corrige, corregir, edita, mal, equivocado, "
          "equivocada, incorrecto, incorrecta, error, otro, otra, diferente, distinto, distinta, pero, mejor, más tarde, "
          "después, antes, ella, ese, esa, el primero, la primera, el segundo, la segunda, el último, la última, "
          "dirección, correo, usa, pon, ponle, nadie, alguien",
    "fr": "juste, seulement, uniquement, sans, sauf, excepté, à la place, plutôt, enlève, enlever, retire, retirer, "
          "supprime, supprimer, ajoute, ajouter, aussi, en plus, change, changer, modifie, modifier, déplace, déplacer, "
          "renomme, remplace, corrige, faux, fausse, erreur, mauvais, mauvaise, autre, différent, différente, mais, "
          "plus tard, plus tôt, après, avant, lui, celui, celle, le premier, la première, le deuxième, la deuxième, "
          "le dernier, la dernière, adresse, utilise, mets, personne d'autre, quelqu'un",
    "nl": "alleen, enkel, slechts, zonder, behalve, in plaats, liever, verwijder, verwijderen, haal, weg, voeg, toevoegen, "
          "erbij, ook, wijzig, wijzigen, verander, veranderen, verplaats, verplaatsen, hernoem, vervang, corrigeer, fout, "
          "verkeerd, verkeerde, ander, andere, anders, maar, later, eerder, hem, haar, die ene, de eerste, de tweede, "
          "de laatste, adres, gebruik, zet, niemand, iemand",
    "ar": "فقط, بس, بدون, من غير, ما عدا, ماعدا, إلا, بدل, بدلا, شيل, احذف, امسح, أضف, ضيف, زيد, كمان, أيضا, برضه, غير, "
          "غيّر, عدل, انقل, صحح, غلط, خطأ, ثاني, تاني, آخر, أخرى, لكن, بعدين, قبل, الأول, الثاني, الأخير, العنوان, "
          "الإيميل, البريد, استخدم, خلي, ولا واحد, ولا أحد",
}
# A day or a time, by a word of it (a digit is one too): another time is another event.
_TIME = {
    "en": "monday, tuesday, wednesday, thursday, friday, saturday, sunday, january, february, march, april, june, july, "
          "august, september, october, november, december, today, tomorrow, tonight, yesterday, morning, afternoon, "
          "evening, noon, midnight, am, pm, o'clock, oclock, weekend, week, hour, hours, at one, at two, at three, at four, "
          "at five, at six, at seven, at eight, at nine, at ten, at eleven, at twelve",
    "es": "lunes, martes, miércoles, jueves, viernes, sábado, domingo, enero, febrero, marzo, abril, mayo, junio, julio, "
          "agosto, septiembre, octubre, noviembre, diciembre, hoy, mañana, noche, tarde, mediodía, medianoche, semana, "
          "a las, a la una, hora, horas",
    "fr": "lundi, mardi, mercredi, jeudi, vendredi, samedi, dimanche, janvier, février, mars, avril, juin, juillet, août, "
          "septembre, octobre, novembre, décembre, aujourd'hui, demain, ce soir, soir, matin, après-midi, midi, minuit, "
          "semaine, heure, heures",
    "nl": "maandag, dinsdag, woensdag, donderdag, vrijdag, zaterdag, zondag, januari, februari, maart, april, mei, juni, "
          "juli, augustus, september, oktober, november, december, vandaag, morgen, vanavond, ochtend, middag, avond, "
          "middernacht, uur, week",
    "ar": "السبت, الأحد, الاثنين, الثلاثاء, الأربعاء, الخميس, الجمعة, يناير, فبراير, مارس, أبريل, مايو, يونيو, يوليو, "
          "أغسطس, سبتمبر, أكتوبر, نوفمبر, ديسمبر, اليوم, بكرة, بكرا, غدا, الليلة, الصبح, الظهر, العصر, المساء, الساعة, أسبوع",
}
# An address said aloud ("sam at example dot com"), by a word of it.
_SPOKEN_ADDRESS = "dot com, dot org, dot net, arroba, punto com, arobase, point com, apenstaartje, punt com, دوت كوم"
# Who else comes too: a line that begins with "and".
_AND = "and, y, e, et, en, و"


# Said about the card or its button, with a word in it that elsewhere asks for a change ("just", "wrong") or says no
# ("not", "doesn't", "nothing"): the user reports, asks or is not there yet. The card stays. Whatever else the line
# holds is still judged ("not yet, make it 5 pm" asks for a change).
_STAY = {
    "en": "i just pressed it, i just pressed yes, i just clicked it, i just clicked yes, i just did, just pressed it, "
          "just clicked it, just did, it doesn't work, it does not work, it isn't working, it is not working, "
          "doesn't work, does not work, not working, the button doesn't work, nothing happens, nothing happened, "
          "nothing is happening, i can't click it, i cannot click it, i can't press it, i cannot press it, "
          "can't you press it for me, can you press it for me, just press it for me, press it for me, click it for me, "
          "will it email them, will it email, will they get an email, will they get an invitation, does it send an email, "
          "does it email them, does it send emails, i am not at the computer, i'm not at the computer, "
          "not at my computer, not at the computer, no problem, no worries, not yet, i pressed the wrong button, "
          "the wrong button, wrong button",
    "es": "todavía no, aún no, no funciona, no pasa nada, no hay problema, sin problema, lo acabo de pulsar",
    "fr": "pas encore, ça ne marche pas, ca ne marche pas, il ne se passe rien, pas de problème, pas de souci, "
          "je viens de cliquer",
    "nl": "nog niet, het werkt niet, er gebeurt niets, er gebeurt niks, geen probleem, ik heb net geklikt",
    "ar": "لسه, ليس بعد, مش شغال, لا يعمل, مفيش مشكلة, لا مشكلة, ما في مشكلة",
}
# Of those, the ones that say the card or its button can't be used: the user is told where the card is.
_TROUBLE = ("it doesn't work, it does not work, it isn't working, it is not working, doesn't work, does not work, "
            "not working, the button doesn't work, nothing happens, nothing happened, nothing is happening, "
            "i can't click it, i cannot click it, i can't press it, i cannot press it, no funciona, no pasa nada, "
            "ça ne marche pas, ca ne marche pas, il ne se passe rien, het werkt niet, er gebeurt niets, er gebeurt niks, "
            "مش شغال, لا يعمل")
# A guest's name that is also an everyday word: "ok I will" names nobody on a card with Will on it. Such a word names
# the guest where it is written with a capital inside the line, or stands where a name stands ("only will", "not may").
_ALSO_WORDS = frozenset("will may mark bill rose grace hope joy faith sue pat art don rob jack frank miles april june "
                        "august dawn summer max ray rich christian victor guy dean earl gene bob".split())
_BEFORE_A_VERB = frozenset("i we you they it he she that this who ok okay yes sure and".split())
_AFTER_A_VERB = frozenset("do it they i you we he she be the this that press click try look check not".split())


def _all(table: dict[str, str]) -> frozenset[str]:
    return frozenset(p for text in table.values() for p in _phrases(text))


# Words of ``NEVER`` that alone are no change: an article, a word that can mean the card or its button ("où est la
# carte", "elle est où", "ik zie hem niet", "this card"), and a bare ordinal ("give me a second", "let me read it
# first"; "the second" and "second one" are words of change).
_NO_CHANGE = ("one, first, second, third, last, la, le, il, elle, primero, primera, segundo, último, premier, première, "
              "dernier, dit, deze, hem, hij, zij, eerste, tweede, laatste, esto, uno, una, ده, دي, هذا, هذه, هو, هي")
WAIT, WHERE_ASKED, NEGATION, TIME = _all(_WAIT), _all(_WHERE), _all(_NEGATION), _all(_TIME)
STAY, TROUBLE = _all(_STAY), frozenset(_phrases(_TROUBLE))
_NUMBER_WORDS = frozenset("one two three four five six seven eight nine ten eleven twelve".split())
# ... and every word that no line of the table may hold is a word of change too ("invítala": invite her, one guest).
# A word that only says no is its own kind (``changes``): it takes a card away too, but not in a question where the card is.
CHANGE = (_all(_CHANGE) | _all(NEVER)) - frozenset(_phrases(_NO_CHANGE)) - NEGATION
SPOKEN_ADDRESS, AND = frozenset(_phrases(_SPOKEN_ADDRESS)), frozenset(_phrases(_AND))
YES_WORDS = frozenset(p for f in _LANGS.values() for p in f.yes if " " not in p)  # a yes of one word, in any language


def _has(line: str, phrases: frozenset[str]) -> set[str]:
    """The phrases of a list that the folded line holds, as whole words."""
    padded = f" {line} "
    return {p for p in phrases if f" {p} " in padded}


def guest_words(card: Any) -> frozenset[str]:
    """The words that name someone on the card: of what was said for each guest, of their name, of the people the card
    offers for a name, and the part of an address before the @."""
    out: set[str] = set()
    for g in (card.get("guests") if isinstance(card, dict) else None) or ():
        if not isinstance(g, dict):
            continue
        texts = [g.get("said"), g.get("name"), str(g.get("address") or "").partition("@")[0]]
        for option in g.get("options") or ():
            if isinstance(option, dict):
                texts += [option.get("name"), str(option.get("address") or "").partition("@")[0]]
        for text in texts:
            out.update(w for w in fold(text).split() if len(w) > 1)
    return frozenset(out)


def _arabic(word: str) -> bool:
    return any("\u0600" <= c <= "\u06ff" for c in word)


def names_guest(words: list[str], card: Any) -> bool:
    """A word of the line names someone on the card: the very word (``guest_words``), or, in the other script, a word
    that sounds like it ("سارة" for Sara, ``called_like``). Within one script only the very word counts here: the looser
    match is for a yes that approves, and it would take a card with Okan on it away for every "ok I will"."""
    named = set(words) & guest_words(card)
    if named - _ALSO_WORDS:
        return True
    names = [fold(m) for m in marks(card)]
    return any(_arabic(w) != _arabic(m) and called_like(w, m) for w in words if len(w) > 2 for m in names if m)


# Words that are written with a capital inside a line and name nobody: the card's own button, a key, the apps.
_NO_PERSON = frozenset(fold(w) for w in "I Yes No OK Okay Enter Esc Voxling Google Calendar Gmail Teams Outlook Microsoft".split())
_WORD_OR_STOP = re.compile(r"[^\W\d_][^\W\d_'\u2019-]*|[.!?\u2026:;\u00bf\u00a1]")


def names_someone(raw: str, card: Any = None) -> bool:
    """A word inside the line that is written with a capital, is no word of the table and names no guest of the card:
    someone else's name ("I don't see Kim on it", "yes, Kim"). Only inside a sentence: its first word has a capital
    anyway. Typed in small letters, a name is told by the words around it ("add kim") or not at all, and the card then
    stays, which approves nothing."""
    table = {w for f in _LANGS.values() for w in f.words} | guest_words(card) | TIME  # a day's name is a time
    first = True
    for m in _WORD_OR_STOP.finditer(str(raw or "")):
        word = m.group(0)
        if len(word) == 1 and not word.isalpha():
            first = True  # the end of a sentence (or the mark that opens a Spanish one): the next word begins one
            continue
        begins, first = first, False
        if begins or len(word) < 2 or not word[0].isupper() or word[0].lower() == word[0] or word.isupper():
            continue
        flat = fold(word)
        if flat and flat not in _NO_PERSON and flat not in table:
            return True
    return False


def _everyday(raw: str, word: str) -> bool:
    """Is this word of the line, which is also a guest's name, used as the everyday word it is ("ok I will", "will it
    email them", "may I")? Not where it is written with a capital inside the line, and not where a name stands."""
    first = True
    tokens: list[tuple[str, bool]] = []  # (the word folded, written with a capital inside a sentence)
    for m in _WORD_OR_STOP.finditer(str(raw or "")):
        text = m.group(0)
        if len(text) == 1 and not text.isalpha():
            first = True
            continue
        tokens.append((fold(text), not first and text[0].isupper() and not text.isupper()))
        first = False
    used = False
    for at, (flat, capital) in enumerate(tokens):
        if flat != word:
            continue
        before = tokens[at - 1][0] if at else ""
        after = tokens[at + 1][0] if at + 1 < len(tokens) else ""
        if capital or not (before in _BEFORE_A_VERB or after in _AFTER_A_VERB):
            return False
        used = True
    return used


def _names_an_also_word(raw: str, words: list[str], card: Any) -> bool:
    return any(not _everyday(raw, w) for w in set(words) & guest_words(card) & _ALSO_WORDS)


def changes(said: Any, card: Any) -> set[str]:
    """Why a line asks for a change, as a set of kinds: "guest" (it names someone on the card), "person" (it names
    someone else, by a word with a capital inside the line), "address", "time", "word"
    (a word of change or of limit), "and" (it begins with "and"), "no" (a word that says no). Empty: it asks for none."""
    raw = str(said or "")
    line = fold(raw)
    words = line.split()
    out: set[str] = set()
    if names_guest(words, card) or _names_an_also_word(raw, words, card):
        out.add("guest")
    if names_someone(raw, card):
        out.add("person")
    if "@" in raw or _has(line, SPOKEN_ADDRESS) or (" at " in f" {line} " and " dot " in f" {line} "):
        out.add("address")
    times = _has(line, TIME)
    if "am" in times and not any(a.isdigit() or a in _NUMBER_WORDS for a, b in zip(words, words[1:]) if b == "am"):
        times.discard("am")  # "I am not at the computer": no time of day
    if any(ch.isdigit() for ch in line) or times:
        out.add("time")
    if _has(line, CHANGE):
        out.add("word")
    if len(words) > 1 and words[0] in AND:
        out.add("and")  # who else comes too ("and Kim")
    if _has(line, NEGATION):
        out.add("no")
    return out


def _names_everyone(words: list[str], card: Any) -> bool:
    """Does the line name every guest of the card, and nobody and nothing else but a yes and the words between?"""
    said, everyone = set(words), True
    for g in (card.get("guests") if isinstance(card, dict) else None) or ():
        if not isinstance(g, dict):
            continue
        own = {w for text in (g.get("said"), g.get("name"), str(g.get("address") or "").partition("@")[0])
               for w in fold(text).split() if len(w) > 1}
        everyone = everyone and bool(own & said)
    rest = said - guest_words(card) - YES_WORDS - AND - frozenset("invite to both of them all please".split())
    return everyone and not rest


def reply(said: Any, card: Any) -> str | None:
    """What a line said (or typed) to a guest card does, while nothing spoken approves one (``SPOKEN_YES`` False):

    * ``NO``: a plain no. The card is taken away.
    * ``CHANGED``: the line asks for a change (``changes``). The card is taken away, and the words go to the model.
    * ``YES``: a line of the table, or a line with a yes in it and no change ("ok I will", "I already said yes"). The
      card stays, and the user hears once that only its Yes button invites.
    * ``WHERE``: the user asks where the card is. It stays, and they hear once where it is.
    * None: anything else ("one second", "got it", "thank you", a filler). The card stays and nothing is said."""
    raw = str(said or "").strip()
    line = fold(raw)
    words = line.split()
    if not words:
        return None
    if any(line in f.no for f in _LANGS.values()):
        return NO
    if line in WAIT or any(all(w in f.quiet for w in words) for f in _LANGS.values()):
        return None
    if _is_yes_line(words, _guests(card)):
        return YES
    why = changes(raw, card)
    if _has(line, WHERE_ASKED) and why <= {"no", "and"}:
        return WHERE
    held = _has(line, STAY)
    if why and held:
        # What the line says about the card or its button is no change; what is left of it is judged by itself.
        rest = f" {line} "
        for phrase in sorted(held, key=len, reverse=True):
            rest = rest.replace(f" {phrase} ", " ")
        if not rest.split() or not (changes(rest, card) - {"and"}):
            return WHERE if held & TROUBLE else YES if set(rest.split()) & YES_WORDS else None
    if why == {"guest"} and set(words) & YES_WORDS and _names_everyone(words, card):
        return YES  # "yes, Sara and Will" with Sara and Will on the card: everyone, and no change
    if why:
        return CHANGED
    if set(words) & YES_WORDS:
        return YES
    return None


__all__ = ["CHANGED", "NO", "TABLE", "NEVER", "WHERE", "YES", "beaten", "called_like", "changes", "collides", "fold", "guest_words",
           "judge", "lines", "marks", "reply", "safe_yes", "unsafe"]
