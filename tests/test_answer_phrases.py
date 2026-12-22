"""What counts as a yes, a no, a wait or a change while Voxling waits for an answer, in its five languages and the
Arabic dialects people speak to it in (``brain.live.answers``)."""
from __future__ import annotations

import pytest

from voxling.brain.live.answers import CHANGED, NO, YES, answer_kind, spoken_answer

SEND = "Send an email to Sam@example.com: Budget"

YES_LINES = {
    "en": ["yes", "Yes.", "yeah", "yep", "ok", "Okay!", "sure", "yes please", "yes please go ahead", "ok send it",
           "yes do it", "yes, send it", "Sure, go ahead", "ok do it", "yeah go for it", "yes you can send it",
           "okay thank you", "yes yes yes", "yesss", "of course", "go ahead and send it", "yes no problem",
           "that's fine", "sounds good", "alright, go ahead", "yes, that's right", "allow", "allow it", "approve",
           "please do", "I said yes", "yes that's what I want", "you have my permission", "yes, send the email",
           "yes, send it to Sam", "send it to Sam", "I approve", "yes send the email to Sam", "no problem, go ahead", "ok, just send it now",
           "yes send all of them", "let's do it", "go ahead please", "um, yes", "why not, go ahead", "yes, continue",
           "yes keep going", "yes I want you to send it", "works for me", "ok let's go ahead", "yes send it over"],
    "es": ["sí", "si", "claro", "claro que sí", "vale", "sí, envíalo", "sí por favor", "dale", "adelante", "hazlo",
           "envíalo", "sí, mándalo", "de acuerdo", "por supuesto", "sí, puedes enviarlo", "perfecto, envíalo",
           "ok, adelante", "sí, envía el correo", "sin problema, adelante", "sí, muchas gracias", "permitir",
           "sí, hazlo ya", "sí, dale, mándalo", "listo, envíalo", "sí, envíaselo", "sí señor", "sí, está bien"],
    "fr": ["oui", "ouais", "d'accord", "oui vas-y", "vas-y", "allez-y", "oui, envoie-le", "oui s'il te plaît",
           "bien sûr", "c'est bon", "ok envoie", "oui, envoyez-le", "pas de problème, vas-y", "oui tu peux l'envoyer",
           "fais-le", "oui, envoie l'e-mail", "oui merci", "je confirme", "autoriser", "oui, tout de suite",
           "oui, je veux bien", "oui c'est bon pour moi", "ok c'est parti", "oui, continue"],
    "nl": ["ja", "ja hoor", "ja, doe maar", "doe maar", "prima", "ja graag", "oké", "ga je gang", "stuur maar",
           "ja, stuur het maar", "ja verstuur het", "is goed", "ja dat is goed", "geen probleem, doe maar",
           "ja, stuur de e-mail", "ja alsjeblieft", "doe het maar", "toestaan", "ja je mag het versturen",
           "natuurlijk", "ja, dat is prima", "ja stuur hem maar", "ja, ik weet het zeker"],
    "ar": ["نعم", "أيوه", "ايوة", "ايوا", "اه", "آه", "أيوه ابعته", "ابعته", "ابعتها", "طيب ابعته", "تمام", "ماشي",
           "ماشي ابعته", "يلا", "يلا ابعته", "أكيد", "موافق", "نعم أرسله", "نعم، أرسلها من فضلك", "اي ابعته",
           "ايوه لو سمحت", "ايوه مفيش مشكلة", "ما في مشكلة، ابعته", "اوكي", "زين", "زين طرشه", "اي دزه", "واخا",
           "تفضل", "اتفضل ابعتها", "ايوه ابعت الايميل", "نعم إن شاء الله", "طيب يلا", "حاضر", "اه ابعته دلوقتي",
           "اي هلق", "اي نعم", "سماح", "كمل", "ايوه اعملها", "خلاص ابعته", "ايوه ابعتهولها",
           "نعم قم بإرسالها", "نعم أرسل الرسالة", "تقدر تبعته", "ايوه يا ريت", "اه طبعا", "قشطة ابعته", "واخا صيفطو",
           "اي ابعتلو", "نعم بالطبع", "ايوه متأكد", "ايوه عادي", "اجل"],
}
NO_LINES = {
    "en": ["no", "No.", "nope", "don't", "don't send it", "do not send it", "stop", "cancel", "wait", "hold on",
           "yes, no wait", "ok stop", "not yet", "no thanks", "yes but don't send it", "never mind",
           "no, change the subject first"],
    "es": ["no", "no lo envíes", "todavía no", "cancela", "no gracias", "nunca", "detente"],
    "fr": ["non", "non merci", "n'envoie pas", "pas encore", "pas maintenant", "annule", "arrête", "surtout pas"],
    "nl": ["nee", "nee dank je", "doe maar niet", "niet versturen", "ja maar stuur het niet", "annuleer", "stop"],
    "ar": ["لا", "لأ", "لا تبعته", "بلاش", "مش دلوقتي", "استنى", "استني شوية", "الغي", "متبعتوش", "متبعتهاش",
           "ماتبعتش", "لا شكرا", "مو هلق", "وقف", "كنسل", "ما بدي"],
}
WAIT_LINES = {
    "en": ["ok one second", "one second", "ok, just a moment", "hang on", "yes in a minute", "do it later",
           "okay give me a second", "yes, tomorrow", "sure, later"],
    "es": ["sí, un momento", "un segundo", "espera", "vale, más tarde", "sí mañana", "ok luego"],
    "fr": ["oui attends", "attends", "un instant", "oui, plus tard", "d'accord mais attends", "oui demain"],
    "nl": ["ja maar wacht even", "wacht even", "een momentje", "ja, straks", "ja even", "ja morgen"],
    "ar": ["طيب لحظة", "لحظة", "لحظه وحده", "اه ثانية واحدة", "طيب بعدين", "ايوه بكرة", "اصبر", "تمام بس دقيقة",
           "اي شوي", "طيب انتظر", "طيب خلاص", "اه ممكن"],
}
CHANGE_LINES = {
    "en": ["yes but change the subject first", "send it to Bob instead", "yes, but make it shorter",
           "ok but only to Sam", "yes if Sam agrees", "yes, after you fix the date", "send it to Bob",
           "yes, to Bob", "change the subject first", "can you change the subject first?", "yes but can you make it shorter?",
           "yes and add Bob", "yes, delete it", "ok, save it",
           "yes except the attachment", "yes send it at five", "sure, but add the file",
           "yes but before you send it please change the subject line to the budget review for January"],
    "es": ["sí pero cambia la fecha", "vale, pero envíalo a Bob", "cambia el asunto primero", "sí, solo a Sam",
           "sí, si Sam está de acuerdo", "envíalo a Bob"],
    "fr": ["oui mais change l'objet", "d'accord, mais envoie-le à Bob", "change la date d'abord",
           "oui, seulement à Sam", "oui si Sam est d'accord", "envoie-le plutôt à Bob"],
    "nl": ["ja maar verander de datum", "ja, maar stuur het naar Bob", "verander eerst het onderwerp",
           "ja, alleen naar Sam", "stuur het naar Bob", "ja maar"],
    "ar": ["ايوه بس غير الموضوع", "أيوه بس غيّر الموضوع الأول", "طيب ابعته لبوب", "نعم لكن غير التاريخ",
           "غير الموضوع الأول", "ممكن تغير الموضوع الأول؟", "ايوه لو سام موافق", "تمام بس عدل الوقت", "اي بس بدل الاسم"],
}
OTHER_LINES = ["", "hmm", "okay, so", "yes, um", "oui donc", "Are you sure?", "are you sure", "what do you mean ok", "هل أنت متأكد؟", "¿Estás seguro?",
               "est-ce que c'est ok", "open the file", "what's the weather", "no problem", "thanks",
               "the meeting went well", "ok, what is the address?", "can you read it to me?", "will it change anything?"]


def _cases(table):
    return [pytest.param(line, id=f"{lang}: {line}") for lang, lines in table.items() for line in lines]


@pytest.mark.parametrize("line", _cases(YES_LINES))
def test_a_plain_yes_is_a_yes_at_once(line):
    assert answer_kind(line, SEND) == YES


@pytest.mark.parametrize("line", _cases(NO_LINES))
def test_a_no_is_a_no(line):
    assert answer_kind(line, SEND) == NO
    assert spoken_answer(line) == "no"


@pytest.mark.parametrize("line", _cases(WAIT_LINES) + _cases(CHANGE_LINES))
def test_a_wait_or_a_change_is_never_a_yes(line):
    assert answer_kind(line, SEND) == CHANGED
    assert answer_kind(line, SEND, fresh=False) != YES
    assert spoken_answer(line) != "yes" or line in ("yes, delete it", "ok, save it")  # judged against the question


@pytest.mark.parametrize("line", OTHER_LINES)
def test_anything_else_is_no_answer(line):
    assert answer_kind(line, SEND) is None


def test_the_steps_own_verb_answers_only_the_question_that_asked_about_it():
    delete = 'Move "old report.docx" to the Recycle Bin'
    for line in ("yes, delete it", "delete it", "ok delete the file", "sí, bórralo", "oui, supprime-le",
                 "ja, verwijder het", "ايوه امسحه", "امسحه"):
        assert answer_kind(line, delete) == YES, line
        assert answer_kind(line, SEND) != YES, line
    for line in ("yes, use my mouse", "sí, usa el ratón", "oui, utilise la souris", "ja, gebruik mijn muis",
                 "ايوه استخدم الماوس", "yes you can use it"):
        assert answer_kind(line, "Use the mouse and keyboard for this job") == YES, line
    assert answer_kind("yes, save it", 'Click "OK"') == YES  # the question names no step of its own


def test_the_request_written_out_late_is_no_yes():
    for line in ("Okay send the email to Sam", "ok, send the email", "send the email to Sam"):
        assert answer_kind(line, SEND, fresh=False) != YES, line
    assert answer_kind("yes", SEND, fresh=False) == YES
    assert answer_kind("ok send it", SEND, fresh=False) == YES


def test_a_word_of_the_question_never_hides_a_condition():
    asked = 'Send a message to Sam: "wait until tomorrow, but first call Bob"'
    for line in ("yes but first call Bob", "yes, tomorrow", "yes wait until tomorrow", "yes, to"):
        assert answer_kind(line, asked) != YES, line
