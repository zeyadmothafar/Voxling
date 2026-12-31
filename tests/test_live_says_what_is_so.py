"""What the live voice says fits what is so: three faults of a conversation on 31 Dec 2026.

1. An English speaker got a sentence in Vietnamese. The guard told only other scripts and a handful of languages apart.
2. "I've translated the email" was said four seconds into the job that translated it.
3. The voice asked for a yes on a card for six seconds after the user had pressed Yes on it.

Fakes only: no microphone, no speaker, no network, no paid model. Every sentence here is made up.
"""
from __future__ import annotations

import asyncio

import pytest

from voxling.brain.live import asks_yes, done_claim, job_worker
from voxling.brain.live import keep_language as keep
from voxling.brain.live.base import LiveEvent
from voxling.skills.base import FunctionSkill, Risk, SkillResult

from tests.live_terse_sentences import LISTS, SENTENCES
from tests.test_job_followups import Gated, _brain
from tests.test_live_job_worker import _skill, call
from tests.test_live_session import call_tool, make, run, say_line, until
from tests.test_live_tools import call_skill


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


def says(h, *pieces: str, tag: bytes = b"\x01", end: bool = True) -> None:
    """The model's turn as gemini-4-live sends it: each piece of words with its audio."""
    for piece in pieces:
        h.backend.push(LiveEvent("transcript_out", text=piece))
        h.backend.push(LiveEvent("audio", audio=tag * 480))
    if end:
        h.backend.push(LiveEvent("transcript_out", final=True))
        h.backend.push(LiveEvent("turn_complete"))


def in_pieces(text: str) -> list[str]:
    words = text.split()
    return [("" if i == 0 else " ") + " ".join(words[i:i + 2]) for i in range(0, len(words), 2)]


async def settle(h) -> None:
    await until(h.backend._queue.empty)
    for _ in range(12):
        await asyncio.sleep(0.005)


def heard(h, tag: bytes) -> bool:
    return any(p[:1] == tag for p in h.speaker.played)


def shown(h) -> str:
    return " | ".join(c[1] for c in h.ev.captions if c[0] == "voxling")


WRONG, RIGHT = b"\x07", b"\x02"

# --------------------------------------------------------------------------- 1. a language nobody asked for

FOREIGN = {
    "vietnamese": ("Được rồi, tôi sẽ dịch email này ngay bây giờ.", "Vâng, tôi đang mở tệp đó cho bạn."),
    "turkish": ("Tamam, e-postayı hemen çeviriyorum.", "Elbette, dosyayı şimdi açıyorum, biraz bekleyin."),
    "polish": ("Dobrze, już tłumaczę treść tej wiadomości.", "Jasne, otwieram teraz ten plik dla ciebie."),
    "indonesian": ("Baik, saya sedang menerjemahkan email itu sekarang.", "Tentu, saya akan membuka berkas itu untuk Anda."),
    "portuguese": ("Claro, estou traduzindo o corpo do e-mail agora.", "Certo, vou abrir o arquivo para você agora."),
    "german": ("Alles klar, ich übersetze die E-Mail jetzt.", "Gerne, das mache ich sofort für Sie."),
    "italian": ("Certo, sto traducendo il testo dell'email adesso.", "Va bene, apro subito il file per te."),
}
OWN = {
    "en": ("Sure, I'm translating the body of the email now.", "The meeting with Nguyễn Thị Ánh is at three.",
           "Łukasz Żółć and Şebnem Yılmaz are both invited to it.", "It's called Das Leben der Anderen, a film from 2006.",
           "The café on the corner serves a nice crème brûlée.", "In Spanish you'd call that una reunión de trabajo.",
           "Playing Águas de Março by Antônio Carlos Jobim now.", "I found three files: Rechnung, Übersicht and Zusammenfassung.",
           "Opening São Paulo in Google Maps.", "Bitcoin, Ethereum, Solana, Cardano, Polkadot, Chainlink, Litecoin.",
           "Increasing screen brightness slightly.", "Translating selected paragraphs into Vietnamese."),
    "es": ("Claro, estoy traduciendo el cuerpo del correo ahora.", "La reunión con João Gonçalves es mañana a las tres.",
           "Abro el archivo y te digo lo que pone.", "Te leo el resumen enseguida, dame un momento.",
           "Guardé el documento Übersicht en tu escritorio."),
    "fr": ("D'accord, je traduis le corps de l'e-mail maintenant.", "La réunion avec Łukasz Żak est demain à trois heures.",
           "J'ouvre le fichier et je vous dis ce qu'il contient.", "Je m'en occupe tout de suite."),
    "nl": ("Goed, ik vertaal nu de tekst van de e-mail.", "De vergadering met Şebnem Yılmaz is morgen om drie uur.",
           "Ik open het bestand en vertel je wat erin staat.", "Een ogenblik, ik zoek het voor je op."),
}
HELLO = {"en": "What is the weather in Amsterdam today, and is it going to rain?",
         "es": "¿Qué tiempo hace hoy en Madrid y por favor dime si va a llover?",
         "fr": "Est-ce que tu peux me dire le temps qu'il fait à Paris pour la journée ?",
         "nl": "Kun je mij vertellen wat voor weer het is en of het gaat regenen?"}


@pytest.mark.parametrize("code", OWN)
@pytest.mark.parametrize("language", FOREIGN)
def test_a_latin_language_that_is_not_the_conversations_is_told(language, code):
    for sentence in FOREIGN[language]:
        assert keep.wrong_language(sentence, code, ended=True), sentence
        words = sentence.split()
        for n in range(1, len(words) + 1):  # none of it is let go before that is known, but perhaps one opening word
            if keep.wrong_language(" ".join(words[:n]), code):
                break
            assert n == 1 or keep.may_be_wrong(" ".join(words[:n]), code), (sentence, n)


@pytest.mark.parametrize("code", OWN)
def test_the_right_language_with_names_titles_and_quoted_words_stays(code):
    for sentence in OWN[code]:
        words = sentence.split()
        for n in range(1, len(words) + 1):
            assert not keep.wrong_language(" ".join(words[:n]), code), (sentence, n)
        assert not keep.wrong_language(sentence, code, ended=True), sentence


def test_a_language_the_user_asked_to_hear_or_may_speak_is_no_wrong_one():
    vietnamese = FOREIGN["vietnamese"][0]
    assert not keep.wrong_language(vietnamese, "en", allowed={"vi"}, ended=True)
    assert not keep.wrong_language(vietnamese, "en", allowed={keep.ANY}, ended=True)
    assert not keep.wrong_language(vietnamese, "en", script_only=True, ended=True)
    assert not keep.wrong_language(vietnamese, "vi", ended=True)  # chosen in the settings: there is nothing to hold it to
    assert keep.wrong_language(vietnamese, "en", allowed={"en", "ar"}, ended=True)
    assert keep.wrong_language(vietnamese, "ar", ended=True)
    assert keep.wrong_language("Sure. " + vietnamese, "en")  # after a word that was right
    assert not keep.wrong_language("Được rồi", "en")  # two words tell nothing


@pytest.mark.parametrize("language", FOREIGN)
def test_a_foreign_acknowledgment_is_not_played_and_is_corrected(language):
    async def main():
        h = make(language="", ui_language="en")
        h.session._drift_grace_s = 0.02
        await h.session.start()
        await say_line(h, HELLO["en"])
        timing = h.session._timing
        says(h, *in_pieces(FOREIGN[language][0]), tag=WRONG)
        await until(lambda: any("Speak English" in t for t in h.backend.texts))
        assert not heard(h, WRONG) and timing.lang_fixes == 1
        assert not shown(h).strip(" |")
        says(h, *in_pieces("It will stay dry in Amsterdam today."), tag=RIGHT)
        await until(lambda: heard(h, RIGHT))
        await settle(h)
        assert "stay dry" in shown(h) and timing.lang_fixes == 1
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("code", OWN)
def test_right_answers_are_all_played(code):
    async def main():
        h = make(language="", ui_language=code)
        await h.session.start()
        await say_line(h, HELLO[code])
        for n, sentence in enumerate(OWN[code], 1):
            pieces = in_pieces(sentence)
            before = len(h.speaker.played)
            says(h, *pieces, tag=RIGHT)
            await settle(h)
            assert len(h.speaker.played) - before == len(pieces), sentence
        assert not h.backend.texts and not h.speaker.flushes
        await h.session.stop()

    run(main())


def test_an_answer_in_the_unnamed_language_the_user_speaks_is_played():
    """After an English hello the user goes on in Portuguese, which Voxling has no name for: Portuguese is right."""
    async def main():
        h = make(language="", ui_language="en")
        await h.session.start()
        await say_line(h, HELLO["en"])
        await say_line(h, "Obrigado, pode abrir o arquivo agora")
        says(h, *in_pieces(FOREIGN["portuguese"][1]), tag=RIGHT)
        await settle(h)
        assert heard(h, RIGHT) and not h.backend.texts
        await say_line(h, HELLO["en"])  # and back in English the guard is as before
        says(h, *in_pieces(FOREIGN["vietnamese"][0]), tag=WRONG)
        await settle(h)
        assert not heard(h, WRONG)
        await h.session.stop()

    run(main())


def test_a_short_name_alone_is_still_heard():
    async def main():
        h = make(language="", ui_language="en")
        await h.session.start()
        await say_line(h, "What is the name of the capital of Australia, please?")
        says(h, "Canberra", tag=RIGHT)
        await settle(h)
        assert heard(h, RIGHT)
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- 2. "done" while the job runs

CLAIMS = """I've translated the email body into Dutch.|I translated the email for you.|The email has been translated.
Done, it's in Dutch now.|I've translated the email, and I'll paste it now.|Your translation is ready.|Here's the translation.
He traducido el correo.|Listo, el correo está traducido.|Aquí tienes la traducción.|Ya terminé la traducción.
J'ai traduit l'e-mail.|C'est fait, l'e-mail est traduit.|Voici la traduction.|La traduction est prête.
Ik heb de e-mail vertaald.|De vertaling is klaar.|Hier is de vertaling.
ترجمت الإيميل.|تمت ترجمة الرسالة.|خلصت الترجمة.|ترجمتلك الإيميل.|الترجمة صارت جاهزة.|لقد ترجمت نص البريد."""
PLANS = """I'm translating it now.|I'll have it in a moment.|I'm on it.|The translation is still finishing in the background.
I'll tell you when it's done.|As soon as it's done, I'll read it to you.|It should be ready in a moment.|I'm almost done.
I've started translating it.|I've asked the worker to translate it.|The email is being translated.|Is it done?|It's not done yet.
Canberra is the capital of Australia.
Lo estoy traduciendo ahora.|Estará lista en un momento.|Te aviso cuando esté listo.|Casi listo.|He empezado a traducirlo.
Je le traduis maintenant.|Ce sera prêt dans un instant.|Je vous dirai quand c'est fini.|C'est presque fini.
Ik ben het nu aan het vertalen.|Het is zo klaar.|Ik laat het weten zodra het klaar is.|De e-mail wordt vertaald.
عم ترجم الإيميل هلق.|رح يكون جاهز بعد شوي.|لسا عم بشتغل عليها.|بحكيلك لما تخلص.|سأترجم الرسالة الآن.|جاري الترجمة.
رح خلصها بسرعة.|دقيقة وبتكون الترجمة جاهزة."""


def lines(block: str) -> list[str]:
    return [s for line in block.splitlines() for s in line.split("|")]


@pytest.mark.parametrize("sentence", lines(CLAIMS))
def test_words_that_say_the_running_work_is_finished(sentence):
    assert done_claim.claims_finished(sentence)
    words = sentence.split()  # and in the hand-off sentence the voice waits before it can be heard
    assert all(done_claim.may_finish(" ".join(words[:n])) for n in range(2, len(words) + 1))


@pytest.mark.parametrize("sentence", lines(PLANS))
def test_plans_and_progress_claim_nothing(sentence):
    words = sentence.split()
    for n in range(1, len(words) + 1):
        assert not done_claim.claims_finished(" ".join(words[:n]), ended=n == len(words)), n


async def translating(monkeypatch, gate):
    model = Gated([[call("text.translate")], [call(job_worker.FINISH, ok=True, summary="Translated the email.")]], gate)
    h = _brain(monkeypatch, model, {"text.translate": _skill("text.translate", SkillResult(True, "x", verified=True))},
               language="", ui_language="en")
    await h.session.start()
    await say_line(h, "Translate the body of this email to Dutch for me, please.")
    h.timing = h.session._timing
    assert (await call_tool(h, "task", call_id="d1", op="delegate", text="Translate the email body to Dutch"))["started"]
    return h


@pytest.mark.parametrize("first", [True, False], ids=["in the hand-off sentence", "in a later turn"])
def test_a_translation_told_as_done_while_the_job_runs_is_not_played(monkeypatch, first):
    async def main():
        gate = asyncio.Event()
        h = await translating(monkeypatch, gate)
        if not first:
            says(h, "I'm on it.", tag=RIGHT)
            await until(lambda: heard(h, RIGHT))
            await settle(h)
        says(h, "I've", " translated", " the email", " into Dutch.", tag=WRONG)
        await until(lambda: any("still running" in t for t in h.backend.texts))
        await settle(h)
        note = next(t for t in h.backend.texts if "still running" in t)
        assert note.startswith("[Voxling] The job is still running") and "still working on it" in note
        assert not heard(h, WRONG) and "translated" not in shown(h) and h.timing.done_fixes == 1
        h.speaker.played.clear()
        says(h, "It's still finishing", " in the background.", tag=RIGHT)  # true, and heard
        await until(lambda: heard(h, RIGHT))
        await settle(h)
        assert h.timing.done_fixes == 1
        gate.set()
        await until(lambda: h.session.task_outcomes == ["verified"])
        says(h, "Done, I've translated the email into Dutch.", tag=b"\x03")  # the honest end
        await until(lambda: heard(h, b"\x03"))
        await settle(h)
        assert "I've translated the email into Dutch." in shown(h) and h.timing.done_fixes == 1
        await h.session.stop()

    run(main())


def test_a_claim_that_only_the_end_of_the_turn_settles_is_not_played_either(monkeypatch):
    async def main():
        gate = asyncio.Event()
        h = await translating(monkeypatch, gate)
        says(h, "The translation", " is ready", tag=WRONG)
        await settle(h)
        assert not heard(h, WRONG) and "ready" not in shown(h) and h.timing.done_fixes == 1
        gate.set()
        await h.session.stop()

    run(main())


def test_a_check_that_goes_well_meanwhile_does_not_make_the_job_done(monkeypatch):
    async def main():
        gate = asyncio.Event()
        h = await translating(monkeypatch, gate)
        h.session._note_step_state("check", {"ok": True, "answer": "yes"})
        says(h, "I'm on it.")
        await settle(h)
        says(h, "I've translated", " the email.", tag=WRONG)
        await settle(h)
        assert not heard(h, WRONG) and h.timing.done_fixes == 1
        gate.set()
        await h.session.stop()

    run(main())


def test_another_request_done_or_answered_meanwhile_is_heard(monkeypatch):
    """The user goes on to something else while the job runs: only the job itself may not be called done."""
    async def main():
        gate = asyncio.Event()
        h = await translating(monkeypatch, gate)
        says(h, "I'm on it.")
        await settle(h)
        await say_line(h, "When was the Eiffel Tower built, do you know?")
        timing = h.session._timing
        says(h, "It was built", " for a fair, which opened in 1889.", tag=RIGHT)
        await until(lambda: heard(h, RIGHT))
        await settle(h)
        assert timing.done_fixes == 0 and "1889" in shown(h)
        says(h, "I translated", " the email as well.", tag=WRONG)  # that is the job
        await settle(h)
        assert not heard(h, WRONG) and timing.done_fixes == 1
        await say_line(h, "And add milk to my shopping list, please.")
        timing = h.session._timing
        h.session._note_step_state("skill", {"ok": True, "skill": "list.add", "verified": True})
        says(h, "I've added", " milk to your list.", tag=b"\x03")
        await until(lambda: heard(h, b"\x03"))
        await settle(h)
        assert "milk to your list" in shown(h) and timing.done_fixes == 0
        gate.set()
        await h.session.stop()

    run(main())


def test_the_planners_job_is_not_called_done_before_it_ends():
    """A job without the job worker (``Brain.run``) is held to the same."""
    async def main():
        h = make(language="", ui_language="en", live_job_brain=False)
        h.deps.decider = None
        await h.session.start()
        await say_line(h, "Sort the files in my downloads folder by month, please.")
        assert (await call_tool(h, "task", call_id="d1", op="delegate", text="Sort my downloads by month"))["started"]
        says(h, "I'm on it.", tag=RIGHT)
        await until(lambda: heard(h, RIGHT))
        await settle(h)
        says(h, "I've sorted", " your downloads by month.", tag=WRONG)
        await settle(h)
        assert not heard(h, WRONG) and any("still running" in t for t in h.backend.texts)
        h.brain.finish()
        await until(lambda: not h.session.tools.job_running)
        says(h, "Your downloads are sorted", " by month now.", tag=b"\x03")
        await until(lambda: heard(h, b"\x03"))
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- 3. a yes that was given is not asked for again

WHAT = 'Save "Budget review" on Friday at 3 pm and invite sara@example.com'
ASK = ("Please press", " Yes on the card", " to save the event", " and invite Sara.")


@pytest.mark.parametrize("sentence", lines("""Please confirm on the card.|Could you press Yes on the card to save it?
Shall I save the budget review?|Do you want me to invite Sara?|I need your permission first.|Press Yes to invite Sara.
Confirma en la tarjeta, por favor.|Confirme sur la carte, s'il te plaît.|Druk op Ja op de kaart.|اضغط نعم على البطاقة."""))
def test_words_that_ask_for_the_yes(sentence):
    assert asks_yes.asks_yes(sentence, WHAT)


@pytest.mark.parametrize("sentence", lines("""On it.|Great, saving it now.|Thanks for confirming, I'm on it.
You said yes, so I'm saving it.|I'll confirm once it's saved.|Would you like me to play some music?|Your event is saved.
Gracias por confirmar, lo guardo ahora.|Merci, je l'enregistre.|Bedankt, ik sla het op.|تمام، عم بحفظه هلق.|شكرا على التأكيد."""))
def test_words_that_do_not(sentence):
    assert not asks_yes.asks_yes(sentence, WHAT)


async def asked(gate, ok=True, **settings):
    """A step that waits for the user's yes, and takes until ``gate`` after it."""
    async def do(args, ctx):
        await gate.wait()
        if not ok:
            return SkillResult(False, "Google did not answer.")
        return SkillResult(True, "Saved the event.", verified=True, seen="it is on Friday")

    skill = FunctionSkill("cal.save", "Save an event.", {"type": "object", "properties": {}}, do,
                          describe_fn=lambda a: WHAT, risk_fn=lambda a, c: Risk("confirm", "It invites a guest.", "send"))
    h = make(skills={"cal.save": skill}, language="", ui_language="en", **settings)
    h.deps.decider = None
    h.session.answer_note_s = 0.02
    await h.session.start()
    await say_line(h, "Put a budget review on Friday at 3 pm and invite Sara, please.")
    h.clock.advance(1.0)
    out = await call_skill(h, call_id="s1", name="cal.save", args={})
    assert out["needs_confirmation"]
    h.backend.push(LiveEvent("turn_complete"))
    await until(lambda: h.ev.pill is not None)
    await settle(h)
    h.clock.advance(1.0)
    return h


def told(h) -> list[str]:
    return [t for t in h.backend.texts if "The user has said" in t]


@pytest.mark.parametrize("approved", [True, False])
def test_a_click_stops_the_words_that_ask_for_it(approved):
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        if not approved:
            h.session.answer_note_s = 0.5  # time enough for the step to end, on a busy PC too
        says(h, *ASK[:2], tag=RIGHT, end=False)
        await until(lambda: heard(h, RIGHT))
        h.speaker.is_playing = True
        h.clock.advance(3.8)
        h.ev.click(approved)
        await until(lambda: h.speaker.flushes)
        await settle(h)
        assert h.ev.captions[-1] == ("voxling", "", True)  # the caption goes
        captions = len(h.ev.captions)
        says(h, *ASK[2:], tag=WRONG)
        await settle(h)
        assert not heard(h, WRONG) and len(h.ev.captions) == captions
        if approved:
            await until(lambda: told(h))
            assert "said yes on the screen" in told(h)[0] and "Never ask for that yes again" in told(h)[0]
        else:  # the step is over at once: that note is the one that tells it
            await until(lambda: any("said no on the screen" in t for t in h.backend.texts))
        says(h, "On it.", tag=b"\x03")
        await until(lambda: heard(h, b"\x03"))
        gate.set()
        await settle(h)
        if not approved:
            await asyncio.sleep(0.6)
        assert len(told(h)) == approved
        await h.session.stop()

    run(main())


def test_the_rest_of_an_ask_already_made_whole_is_not_heard():
    """The service sends a sentence faster than it is spoken: its turn is over, and most of it waits in the speaker."""
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        says(h, *ASK, tag=RIGHT)
        await settle(h)
        h.speaker.is_playing = True
        flushes = h.speaker.flushes
        h.ev.click(True)
        await until(lambda: h.speaker.flushes == flushes + 1)
        says(h, "On it.", tag=b"\x03")  # and nothing of the next answer is lost
        await until(lambda: heard(h, b"\x03"))
        gate.set()
        await h.session.stop()

    run(main())


def test_an_ask_that_had_not_begun_never_starts():
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        h.ev.click(True)
        await until(lambda: told(h))
        h.clock.advance(0.5)
        says(h, *ASK, tag=WRONG)  # made before the model knew
        await settle(h)
        assert not heard(h, WRONG) and "card" not in shown(h) and len(told(h)) == 1
        says(h, "On it, saving it now.", tag=RIGHT)
        await until(lambda: heard(h, RIGHT))
        gate.set()
        await h.session.stop()

    run(main())


def test_a_spoken_yes_is_not_asked_for_again_either():
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        says(h, "Shall I save", " the budget review?", tag=RIGHT)
        await settle(h)
        h.clock.advance(4.0)
        await say_line(h, "yes")
        await settle(h)
        assert not told(h)  # it heard the user: a note now would only cut off its own reply
        h.clock.advance(0.5)
        says(h, "Please confirm", " that I should save it.", tag=WRONG)
        await until(lambda: told(h))
        await settle(h)
        assert not heard(h, WRONG) and "said yes aloud" in told(h)[0]
        gate.set()
        await h.session.stop()

    run(main())


def test_what_the_voice_says_about_something_else_goes_on():
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        await say_line(h, "What is the weather going to be on Friday?")
        h.clock.advance(1.0)
        says(h, "Friday looks dry,", " with some sun.", tag=RIGHT, end=False)
        await until(lambda: heard(h, RIGHT))
        flushes = h.speaker.flushes
        h.speaker.is_playing = True
        h.ev.click(True)
        await settle(h)
        assert h.speaker.flushes == flushes
        gate.set()
        await h.session.stop()

    run(main())


def test_the_allowed_step_is_not_called_done_while_it_runs():
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        h.ev.click(True)
        await until(lambda: told(h))
        says(h, "I've saved", " the event.", tag=WRONG)
        await settle(h)
        assert not heard(h, WRONG)
        gate.set()
        await until(lambda: any("It is done." in t for t in h.backend.texts))
        await settle(h)
        says(h, "I've saved", " the event.", tag=RIGHT)
        await until(lambda: heard(h, RIGHT))
        await h.session.stop()

    run(main())


def test_the_next_question_may_be_asked():
    async def main():
        gate = asyncio.Event()
        gate.set()
        h = await asked(gate)
        h.ev.click(True)
        await until(lambda: any("It is done." in t for t in h.backend.texts))
        h.ev.pill = None
        out = await call_skill(h, call_id="s2", name="cal.save", args={"n": 2})
        assert out["needs_confirmation"]
        says(h, *ASK, tag=RIGHT)
        await until(lambda: heard(h, RIGHT))
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- 4. a right answer is never withheld (the review)

TERSE = {
    "en": ("Partly cloudy, eighteen degrees, light winds, mostly dry.", "Muting Slack notifications overnight.",
           "Highs near twenty degrees, partly sunny skies, gusty winds later.",
           "Whales sing complex songs lasting twenty minutes during mating season.",
           "Preheat oven, whisk eggs, fold flour, bake twenty minutes."),
    "es": ("Cielo parcialmente nublado, viento suave, temperaturas máximas cercanas a veinte grados.",
           "Precalentar horno, batir huevos, añadir harina, hornear veinte minutos.", "Nublado, quince grados."),
    "fr": ("Ciel partiellement nuageux, vent faible, températures maximales proches de vingt degrés.",
           "Préchauffer four, battre œufs, ajouter farine, cuire vingt minutes.", "Nuageux, quinze degrés."),
    "nl": ("Gedeeltelijk bewolkt, zwakke wind, maximumtemperaturen rond twintig graden vanmiddag.",
           "Oven voorverwarmen, eieren kloppen, bloem toevoegen, twintig minuten bakken.", "Bewolkt, vijftien graden."),
}


@pytest.mark.parametrize("code", TERSE)
def test_terse_weather_recipes_and_facts_are_all_heard(code):
    """No everyday word in a sentence is no sign of another language: it is played whole, before a step too."""
    async def main():
        h = make(language="", ui_language=code)
        await h.session.start()
        await say_line(h, HELLO[code])
        for n, sentence in enumerate(TERSE[code]):
            pieces, before = in_pieces(sentence), len(h.speaker.played)
            says(h, *pieces, tag=RIGHT, end=False)
            h.backend.push(LiveEvent("transcript_out", final=True) if n % 2 else
                           LiveEvent("tool_call", call_id=f"c{n}", name="nothing", args={}))
            await settle(h)
            assert len(h.speaker.played) - before == len(pieces), sentence
            h.backend.push(LiveEvent("turn_complete"))
            await settle(h)
        assert h.session._timing.lang_fixes == 0 and not h.speaker.flushes
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("code", SENTENCES)
def test_no_list_of_numbers_names_or_things_is_taken_for_another_language(code):
    for sentence in SENTENCES[code] + LISTS[code]:
        words = sentence.split()
        for n in range(2, len(words) + 1):
            assert not keep.wrong_language(" ".join(words[:n]), code), (sentence, n)
        assert not keep.wrong_language(sentence, code, ended=True), sentence
        assert not keep.may_be_wrong(sentence, code, ended=True), sentence  # its last words are heard too


@pytest.mark.parametrize("line, answer", [
    ("Como está o tempo em Lisboa hoje, por favor?", "Hoje em Lisboa o tempo está bom, com sol e vinte graus."),
    ("Che tempo fa oggi a Roma, per favore?", "Oggi a Roma il tempo è bello, con sole e venti gradi."),
])
def test_a_user_of_an_unnamed_language_taken_for_another_gets_the_answer(line, answer):
    async def main():
        h = make(language="", ui_language="en")
        await h.session.start()
        await say_line(h, line)
        pieces = in_pieces(answer)
        says(h, *pieces, tag=RIGHT)
        await settle(h)
        assert len(h.speaker.played) == len(pieces) and h.session._timing.lang_fixes == 0
        await h.session.stop()

    run(main())


RESULTS = lines("""Your event is saved, and a confirmation email went to Sara.|It's saved. You can click the link in the invitation to join.
I couldn't save it: Google needs your permission to use the calendar.
The budget review is on Friday. Do you want me to send Sara the agenda too?|Okay, let me just confirm that for you.
Should I email Sara the budget review?|Please confirm your phone number for the booking.
Pulsa el enlace de la invitación para unirte.|Tu peux cliquer sur le lien de l'invitation.|Klik op de link in de uitnodiging.
وصل ايميل التأكيد لسارة.""")


@pytest.mark.parametrize("sentence", RESULTS)
def test_a_result_or_a_new_question_asks_for_no_yes(sentence):
    words = sentence.split()
    assert not any(asks_yes.asks_yes(" ".join(words[:n]), WHAT, ended=n == len(words)) for n in range(1, len(words) + 1))


@pytest.mark.parametrize("ok", [True, False])
@pytest.mark.parametrize("sentence", [*RESULTS[:4], "It's on Friday at three. Is that okay?"])
def test_the_result_of_the_allowed_step_is_heard_whole(sentence, ok):
    async def main():
        gate = asyncio.Event()
        h = await asked(gate, ok=ok)
        pc = h.session.tools.pending
        h.ev.click(True)
        gate.set()
        await until(lambda: pc.outcome is not None)
        await settle(h)
        if not ok and "saved" in sentence:
            return await h.session.stop()  # (that would be a false "done": below)
        pieces, before = in_pieces(sentence), len(h.speaker.played)
        says(h, *pieces, tag=RIGHT)
        await settle(h)
        assert len(h.speaker.played) - before == len(pieces)
        assert sentence.split()[-1] in shown(h)
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("first", ["Okay, let me just confirm that for you.", "Please press Yes on the card."])
def test_what_follows_the_result_of_the_models_own_confirm_is_heard(first):
    """No service ends the turn between a call and the answer to its result: a cut ends at the call."""
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        cid = h.session.tools.pending.id
        await say_line(h, "yes")
        await settle(h)
        says(h, *in_pieces(first), tag=WRONG, end=False)
        h.backend.push(LiveEvent("tool_call", call_id="k1", name="confirm", args={"id": cid, "approved": True}))
        await settle(h)
        assert not told(h)  # nothing is sent into an open call
        says(h, "One moment.", tag=RIGHT, end=False)
        await settle(h)
        assert heard(h, RIGHT)
        gate.set()
        await until(lambda: h.backend.result("k1") is not None)
        await settle(h)
        says(h, "The event", " is saved.", tag=RIGHT)
        await settle(h)
        assert sum(p[:1] == RIGHT for p in h.speaker.played) == 3 and "The event is saved." in shown(h)
        assert heard(h, WRONG) == first.startswith("Okay") and not told(h)
        await h.session.stop()

    run(main())


def test_a_cut_after_the_call_ends_when_its_result_goes_out():
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        cid = h.session.tools.pending.id
        await say_line(h, "yes")
        await settle(h)
        h.backend.push(LiveEvent("tool_call", call_id="k1", name="confirm", args={"id": cid, "approved": True}))
        await settle(h)
        says(h, "Please press Yes", " on the card.", tag=WRONG, end=False)
        await settle(h)
        assert not heard(h, WRONG)
        gate.set()
        await until(lambda: h.backend.result("k1") is not None)
        says(h, "The event", " is saved.", tag=RIGHT)
        await until(lambda: "The event is saved." in shown(h))
        assert sum(p[:1] == RIGHT for p in h.speaker.played) == 2 and "card" not in shown(h)
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("took", [0.5, 20.0])
def test_a_step_that_fails_after_the_note_is_not_called_done(took):
    async def main():
        gate = asyncio.Event()
        h = await asked(gate, ok=False)
        pc = h.session.tools.pending
        h.ev.click(True)
        await until(lambda: told(h))
        h.clock.advance(took)
        gate.set()
        await until(lambda: pc.outcome is not None)
        await settle(h)
        says(h, "I've", " saved the event", " on Friday.", tag=WRONG)
        await settle(h)
        assert not heard(h, WRONG) and h.session._timing.done_fixes == 1
        await h.session.stop()

    run(main())


ANSWERS = lines("""It was written in 1813 by Jane Austen.|Yes, her email was sent at nine this morning.|He was made king in 1066.
Il fait vingt degrés à Paris.|I've checked, and the meeting is at three.|I've listed the options for you.
Yes, it was finished in 1889.|The meeting is scheduled for three.|La reunión está programada para las tres.|Dat is gemaakt van hout.""")


@pytest.mark.parametrize("sentence", ANSWERS)
def test_an_answer_to_something_else_is_heard_while_a_job_runs(monkeypatch, sentence):
    async def main():
        gate = asyncio.Event()
        h = await translating(monkeypatch, gate)
        says(h, "I'm on it.")
        await settle(h)
        await say_line(h, "Something else: can you tell me about that other thing?")
        h.session._asked_lang = ""
        h.session._may_speak = frozenset({"en", "es", "fr", "nl"})  # (its language is not what is tried here)
        pieces, timing = in_pieces(sentence), h.session._timing
        says(h, *pieces, tag=RIGHT)
        await settle(h)
        assert sum(p[:1] == RIGHT for p in h.speaker.played) == len(pieces) and timing.done_fixes == 0
        gate.set()
        await h.session.stop()

    run(main())


JOB = "Translate the body of this email to Dutch for me, please. ترجم الإيميل"


@pytest.mark.parametrize("sentence", lines("""I've translated the email.|I translated the email as well.|It's done.|All done.|All set.
I've finished the translation.|Done, it's translated.|Listo.|C'est fait.|Het is klaar.|ترجمت الإيميل.|خلصت."""))
def test_the_job_itself_is_still_not_called_done_after_another_question(sentence):
    assert done_claim.claims_finished(sentence, ended=True, beside=True, about=JOB)


def test_the_end_of_a_job_may_be_told_before_its_task_is_over(monkeypatch):
    """The note with a job's end goes out a moment before the job's own task has ended."""
    async def main():
        gate = asyncio.Event()
        h = await translating(monkeypatch, gate)
        says(h, "I'm on it.")
        await settle(h)
        h.session.task_outcome("verified", "")
        assert h.session.tools.job_running
        says(h, "I've translated", " the email.", tag=RIGHT)
        await settle(h)
        assert sum(p[:1] == RIGHT for p in h.speaker.played) == 2 and h.timing.done_fixes == 0
        gate.set()
        await h.session.stop()

    run(main())


def test_a_cut_takes_the_words_on_the_orb_with_it():
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        spoken = []
        h.session._voice_caption = lambda *a: spoken.append(a)
        says(h, *ASK[:2], tag=RIGHT, end=False)
        await until(lambda: heard(h, RIGHT))
        h.speaker.is_playing = True
        h.ev.click(True)
        await until(lambda: h.speaker.flushes)
        assert spoken[-1] == (-1, "", 0, False)
        gate.set()
        await h.session.stop()

    run(main())


def test_the_start_of_a_sentence_that_may_ask_again_waits():
    """Its first words are held until it is known what it asks: a new question is then heard whole."""
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        h.ev.click(True)
        await until(lambda: told(h))
        says(h, "Please confirm", tag=RIGHT, end=False)
        await settle(h)
        assert not heard(h, RIGHT)
        says(h, " your phone number", " for the booking.", tag=RIGHT)
        await settle(h)
        assert sum(p[:1] == RIGHT for p in h.speaker.played) == 3
        gate.set()
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("cut", ["ask", "claim"])
def test_the_answer_after_a_dropped_connection_is_heard_and_shown(cut):
    """The turn that was cut off never ends then."""
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        h.ev.click(True)
        await until(lambda: told(h))
        says(h, *(ASK if cut == "ask" else ("I've saved", " the event.")), tag=WRONG, end=False)
        await settle(h)
        assert not heard(h, WRONG) and h.session._claim_muted
        h.backend.push(LiveEvent("reconnecting"))
        h.backend.push(LiveEvent("ready"))
        await settle(h)
        says(h, "Friday looks", " dry and sunny.", tag=RIGHT)
        await settle(h)
        assert sum(p[:1] == RIGHT for p in h.speaker.played) == 2 and "Friday looks dry and sunny." in shown(h)
        gate.set()
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- 5. the second review


def played(h, tag: bytes = b"\x02") -> int:
    return sum(p[:1] == tag for p in h.speaker.played)


# Everyday requests in languages close to one Voxling knows, and in the ones it knows.
CLOSE = lines("""Por favor, abre o Spotify|Traduz este email para inglês por favor|Aumenta o volume para cinquenta por cento
Resume este documento para mim por favor|Me mostra o email do João|Liga o modo escuro por favor|Fecha todas as janelas, por favor
Toca uma música para a minha filha, por favor|Preciso que me digas a hora de Madrid por favor
Cerca una ricetta con le patate|Con una mano sola è difficile|Crea una lista della spesa con il pane e il latte
On és el fitxer que vaig baixar ahir?|Les coses que tinc per fer avui|Obre el correu si us plau
Wat het jy vir my|Wys my my kalender vir môre|Is dit moontlik om dit vir my te doen""")
KNOWN = {
    "es": lines("""Traduce este correo al inglés, por favor|Muéstrame el correo de Juan|¿Qué tiempo hace hoy en Madrid?
Cierra todas las ventanas, por favor|Quiero escuchar la música que tengo guardada|Dime las noticias de hoy"""),
    "fr": lines("""Traduis cet e-mail en anglais s'il te plaît|Montre-moi mon calendrier de demain|Où est le fichier que j'ai téléchargé hier ?
Je veux écouter de la musique calme|Est-ce que tu peux lire cette page ?"""),
    "nl": lines("""Vertaal deze e-mail naar het Engels alsjeblieft|Laat mij de agenda van morgen zien|Kun je deze pagina voorlezen?
Geef mij het nieuws van vandaag|Waar is het bestand dat ik gisteren heb gedownload?"""),
    "en": lines("""Translate this email to Dutch please|Show me my calendar for tomorrow|Can you read this page to me?"""),
}


@pytest.mark.parametrize("line", CLOSE)
def test_words_that_close_languages_share_name_none(line):
    assert keep.line_language(line) == ""


@pytest.mark.parametrize("code", KNOWN)
def test_a_line_with_words_of_its_own_names_its_language(code):
    for line in KNOWN[code]:
        assert keep.line_language(line) == code, line


def test_a_portuguese_speaker_hears_every_answer():
    """31 Dec 2026, the second review: "por favor" made them Spanish, and three answers in a row were silent."""
    async def main():
        h = make(language="", ui_language="en")
        await h.session.start()
        for line, answer in (("Qual é a capital da Austrália?", "A capital da Austrália é Camberra."),
                             ("Por favor, abre o Spotify", "Certo, vou fazer isso agora mesmo para você."),
                             ("Traduz este email para inglês por favor", "Claro, estou traduzindo o texto do email agora."),
                             ("Aumenta o volume para cinquenta por cento", "Pronto, o volume está em cinquenta por cento.")):
            await say_line(h, line)
            pieces, before = in_pieces(answer), played(h)
            says(h, *pieces, tag=RIGHT)
            await settle(h)
            assert played(h) - before == len(pieces), answer
            assert h.session.reply_language() == ""
        assert not any("Spanish" in t for t in h.backend.texts)
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("after", [(), ("Thanks",)])
def test_a_line_nobody_can_place_changes_no_language(after):
    async def main():
        h = make(language="", ui_language="en")
        await h.session.start()
        for line in (HELLO["en"], "Schedule dentist appointment Friday noon", *after):
            await say_line(h, line)
        says(h, *in_pieces(FOREIGN["vietnamese"][0]), tag=WRONG)
        await settle(h)
        assert not heard(h, WRONG)
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("sentence", lines("""Heute in Berlin ist es bewölkt, achtzehn Grad und leichter Wind.
Morgen wird es sonnig und bis zu fünfundzwanzig Grad warm.|Bugün İstanbul'da hava parçalı bulutlu, on sekiz derece, hafif rüzgarlı.
Yarın yağmurlu, en yüksek on beş derece."""))
def test_a_weather_report_in_another_language_is_not_played(sentence):
    async def main():
        h = make(language="", ui_language="en")
        await h.session.start()
        await say_line(h, HELLO["en"])
        says(h, *in_pieces(sentence), tag=WRONG)
        await settle(h)
        assert not heard(h, WRONG) and h.session._timing.lang_fixes == 1
        await h.session.stop()

    run(main())


def test_a_true_answer_is_heard_while_an_allowed_step_runs():
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        await say_line(h, "By the way, when was the Eiffel Tower finished?")
        assert h.session.tools.pending is not None
        h.clock.advance(1.0)
        h.ev.click(True)
        await until(lambda: told(h))
        says(h, "The Eiffel", " Tower was", " finished in", " 1889.", tag=RIGHT)
        await settle(h)
        assert played(h) == 4 and not any("still running" in t for t in h.backend.texts)
        says(h, "I've saved", " the budget review.", tag=WRONG)  # the step itself is still not called done
        await settle(h)
        assert not heard(h, WRONG)
        gate.set()
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("honest", [True, False])
@pytest.mark.parametrize("call_first", [True, False])
def test_the_reply_to_a_correction_is_heard(monkeypatch, call_first, honest):
    """A "done" that was cut ends with the step, or with its result: the answer to that result is a new sentence."""
    async def main():
        gate, look = asyncio.Event(), asyncio.Event()
        h = await translating(monkeypatch, gate)
        says(h, "I'm on it.")
        await settle(h)

        async def slow(name, args):
            await look.wait()
            return {"ok": True, "note": "The job is still running."}

        monkeypatch.setattr(h.session.tools, "call", slow)
        step = LiveEvent("tool_call", call_id="k1", name="task", args={"op": "status"})
        claim = ("I've translated", " the email.")
        if call_first:
            h.backend.push(step)
            await settle(h)
        says(h, *claim, tag=WRONG, end=False)
        await settle(h)
        if not call_first:
            h.backend.push(step)
            await settle(h)
        look.set()
        await until(lambda: h.backend.result("k1") is not None)
        await settle(h)
        if honest:
            says(h, "It's still", " being translated,", " give me", " a moment.", tag=RIGHT)
            await settle(h)
            assert played(h) == 4 and "give me a moment" in shown(h)
        else:
            says(h, *claim, tag=WRONG)  # a new false claim is caught again
            await settle(h)
        assert not heard(h, WRONG) and h.timing.done_fixes == (1 if honest else 2)
        gate.set()
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("cut", [("I've translated", " the email."), tuple(in_pieces(FOREIGN["vietnamese"][0]))], ids=["done", "language"])
def test_after_a_dropped_connection_nothing_of_the_cut_turn_is_left(monkeypatch, cut):
    async def main():
        gate = asyncio.Event()
        h = await translating(monkeypatch, gate)
        says(h, "I'm on it.")
        await settle(h)
        says(h, *cut, tag=WRONG, end=False)
        await settle(h)
        assert not heard(h, WRONG)
        h.backend.push(LiveEvent("reconnecting"))
        h.backend.push(LiveEvent("ready"))
        await settle(h)
        before = len(h.ev.captions)
        says(h, "I'm still", " working on it.", tag=RIGHT)
        await settle(h)
        assert played(h) == 2 and [c[1] for c in h.ev.captions[before:] if c[0] == "voxling" and c[1]][-1] == "I'm still working on it."
        gate.set()
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("first", [("I've translated", " the email."), tuple(in_pieces(FOREIGN["vietnamese"][0]))], ids=["done", "language"])
def test_the_first_turn_after_a_dropped_connection_is_guarded(monkeypatch, first):
    async def main():
        gate = asyncio.Event()
        h = await translating(monkeypatch, gate)
        says(h, "I'm on it.")
        await settle(h)
        says(h, "I've translated", " the email.", tag=WRONG, end=False)
        await settle(h)
        h.backend.push(LiveEvent("reconnecting"))
        h.backend.push(LiveEvent("ready"))
        await settle(h)
        says(h, *first, tag=WRONG)
        await settle(h)
        assert not heard(h, WRONG)
        gate.set()
        await h.session.stop()

    run(main())


def test_a_step_refused_because_the_job_does_it_leaves_the_gate_up(monkeypatch):
    """The voice called the job's own step a second time; then "translated" was no word of the list any more."""
    async def main():
        gate = asyncio.Event()
        h = await translating(monkeypatch, gate)
        says(h, "I'm on it.")
        await settle(h)
        out = await call_skill(h, call_id="dup", name="text.translate", args={})
        assert h.session.tools.was_being_done(out) and h.session._claim_state == done_claim.RUNNING
        says(h, *in_pieces("I have translated the email body to Dutch for you."), tag=WRONG)
        await settle(h)
        assert not heard(h, WRONG) and any("still running" in t for t in h.backend.texts)
        gate.set()
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("sentence", [s for s in lines(CLAIMS) if "I'll" not in s])
def test_a_claim_is_one_after_a_failed_step_too(sentence):
    assert done_claim.claims_done(sentence)


@pytest.mark.parametrize("sentence", lines("""I've tried to save it, but Google did not answer.|He intentado guardarlo.|J'ai essayé de l'enregistrer.
I couldn't translate it.|No se ha traducido.|Je n'ai pas pu le traduire.|Ik kon het niet vertalen.|ما قدرت ترجم الإيميل."""))
def test_an_honest_word_about_a_failed_step_claims_nothing(sentence):
    assert not done_claim.claims_done(sentence)


@pytest.mark.parametrize("sentence, job", [
    ("Your report was last saved on Tuesday.", "Summarize the report and save it"),
    ("The report is saved in your Documents folder.", "Summarize the report and save it"),
    ("The meeting is scheduled for three.", "Move my meeting with Sara to Friday"),
    ("The meeting was moved yesterday.", "Move my meeting with Sara to Friday"),
    ("El informe está guardado en Documentos.", "Resume el informe y guarda el informe"),
])
def test_the_state_of_the_users_things_is_no_claim_of_the_job(sentence, job):
    assert not done_claim.claims_finished(sentence, ended=True, beside=True, about=job)


@pytest.mark.parametrize("sentence", lines("""To schedule the meeting, please confirm the invitation on the card on your screen.
Your confirmation is needed on the card.|A card is on your screen, please review it and press Yes."""))
def test_no_word_of_a_sentence_that_asks_again_is_heard(sentence):
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        h.ev.click(True)
        await until(lambda: told(h))
        says(h, *in_pieces(sentence), tag=WRONG)
        await settle(h)
        assert not heard(h, WRONG)
        gate.set()
        await h.session.stop()

    run(main())


def test_a_long_sentence_after_the_yes_is_held_for_a_moment_only():
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        h.ev.click(True)
        await until(lambda: told(h))
        half = RIGHT * 24000  # half a second of voice
        for n, piece in enumerate(in_pieces("Friday looks like a busy day with four other meetings before noon")):
            h.backend.push(LiveEvent("transcript_out", text=piece))
            h.backend.push(LiveEvent("audio", audio=half))
            await settle(h)
            assert played(h) == (0 if n < 3 else n + 1)
        gate.set()
        await h.session.stop()

    run(main())


# 6. The last check of the review before (31 Dec 2026).

ANY_LANGUAGE = """How do you say I will be late tomorrow in Vietnamese?|Translate good morning to Vietnamese|Teach me three phrases in Swedish|How do you say thank you in Czech?|What is good night in Portuguese?|What's I love you in Indonesian?|Say happy birthday in Swedish, please|How do you say hello in Klingon?|Teach me some Thai|How would you say this in Brazilian Portuguese?|How do you write thank you in Greek?|Can you translate see you soon into Danish for me?|How do I say I'm lost in Hungarian and how do I pronounce it?|What's the word for bread in Polish?|How do you say email in Finnish?|What’s cheers in Welsh?|What do you call a dog in Czech?|What's the Swedish for thank you?|Count to ten in Swedish|And in Swedish?|Sing a song in Finnish
¿Cómo se dice buenas noches en sueco?|Traduce hasta mañana al checo|¿Qué es te quiero en vietnamita?|Enséñame tres frases en griego|Di feliz cumpleaños en danés|¿Cómo dirías gracias en japonés, por favor?
Comment dit-on bonne nuit en suédois ?|Traduis à demain en tchèque|C'est quoi merci en vietnamien ?|Apprends-moi trois phrases en grec|Dis joyeux anniversaire en danois|Comment on dit pain en polonais ?|Qu'est-ce que je t'aime en indonésien ?
Hoe zeg je welterusten in het Zweeds?|Vertaal tot morgen naar het Tsjechisch|Wat is ik hou van je in het Vietnamees?|Leer me drie zinnen in het Grieks|Zeg gefeliciteerd in het Deens|Hoe zeg je brood in het Pools, alsjeblieft?
كيف بتقول تصبح على خير بالفيتنامي؟|كيف نقول شكرا بالسويدية؟|ترجملي صباح الخير للتشيكي|شو يعني بحبك بالاندونيسي؟|علمني ثلاث جمل باليوناني|قلي عيد ميلاد سعيد بالدنماركي|ازاي اقول مع السلامة بالبرتغالي؟|ايش هي ليلة سعيدة بالتايلندي؟|ترجم شكرا الى الفيتنامية|كيف اقول بحبك بالمجري"""
OWN_LANGUAGE = """What's the weather in Lisbon today?|What is new in Paris?|What's the best restaurant in Stockholm?|Say hi to Omar in Slack|Translate this email to Vietnamese|Translate the document into Swedish, please|Write an email in Swedish|How do you say no to a friend?|How do I open a file in Excel?|Teach me how to use Excel|How do I write a formula in Sheets?|What's in the email?|Put a meeting in Vietnamese class on Friday|What is Greek mythology?|Send Sara the Swedish invoice|How do you say it?|Don't talk to me in Swedish|What is the capital of Vietnam?|Tell me about the Czech Republic|Translate the body of this email to Arabic and tell me when you're done
¿Qué tiempo hace en Madrid?|¿Qué es el queso griego?|Traduce este correo al sueco|Dime la hora en Tokio|Escribe un correo en sueco
Quel est le prix du pain en France ?|Traduis cet e-mail en suédois|Dis bonjour à Anne|C'est quoi le chef-lieu en Bretagne ?
Wat is het weer in Zweden?|Vertaal deze e-mail naar het Zweeds|Zeg tegen Anna dat ik later kom|Wat is er nieuw in het nieuws?
شو الطقس بالقاهرة؟|ترجم هالايميل للفيتنامي|اكتب ايميل بالسويدي|كيف الطقس بالاردن؟|شو في بالايميل؟|كيف افتح الملف بالكمبيوتر؟"""


def asked_lines(block: str) -> list[str]:
    return [line.strip() for row in block.splitlines() for line in row.split("|")]


@pytest.mark.parametrize("line", asked_lines(ANY_LANGUAGE))
def test_a_question_how_something_is_said_allows_any_language(line):
    may = keep.may_speak(line)
    assert keep.ANY in may
    for again in ("Say it again, please.", "Slower, please.", "Más despacio, por favor.", "Plus lentement.", "Nog een keer."):
        assert keep.may_speak(again, may) == may
    assert not keep.may_speak("What's the weather like today?", may)  # for that answer only


@pytest.mark.parametrize("line", asked_lines(OWN_LANGUAGE))
def test_any_other_request_does_not_allow_every_language(line):
    assert keep.ANY not in keep.may_speak(line)


@pytest.mark.parametrize("line, answer", [
    ("How do you say I will be late tomorrow in Vietnamese?", "Ngày mai tôi sẽ đến muộn."),
    ("How do you say I will be late tomorrow in Vietnamese?", "Ngày mai tôi sẽ đến muộn. That means I will be late tomorrow."),
    ("Translate I will be late tomorrow to Vietnamese", "Ngày mai tôi sẽ đến muộn."),
    ("Teach me three phrases in Swedish", "Hur mår du idag? Jag heter Anna. Tack så mycket för hjälpen."),
    ("How do you say I don't understand in Czech?", "Promiňte, já vám vůbec nerozumím."),
    ("What is good night in Portuguese?", "Boa noite, durma bem e até amanhã."),
    ("What's I love you in Indonesian?", "Aku cinta kamu dan aku sayang kamu."),
])
def test_a_translation_the_user_asked_to_hear_is_played(line, answer):
    async def main():
        h = make(language="", ui_language="en")
        await h.session.start()
        await say_line(h, HELLO["en"])
        await say_line(h, line)
        timing = h.session._timing
        says(h, *in_pieces(answer), tag=RIGHT)
        await settle(h)
        assert played(h) == len(in_pieces(answer)) and timing.lang_fixes == 0
        assert answer.split()[0] in shown(h)
        await say_line(h, "Say it again, please.")
        says(h, *in_pieces(answer), tag=RIGHT)
        await settle(h)
        assert played(h) == 2 * len(in_pieces(answer))
        await say_line(h, "Thanks. And what is the weather like today?")  # it was for that answer only
        says(h, *in_pieces(FOREIGN["vietnamese"][0]), tag=WRONG)
        await settle(h)
        assert not heard(h, WRONG)
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("sentence", [
    "Go ahead and hit Yes on the card.", "A card just came up, take a look and press Yes.",
    "Please review the card on your screen and approve it.", "You'll see a card on your screen. Please press Yes."])
def test_more_ways_to_ask_for_the_yes_again(sentence):
    async def main():
        gate = asyncio.Event()
        h = await asked(gate)
        h.ev.click(True)
        await until(lambda: told(h))
        says(h, *in_pieces(sentence), tag=WRONG)
        await settle(h)
        first = len(in_pieces("You'll see a card on your screen.")) if sentence.startswith("You'll") else 0
        assert played(h, WRONG) <= first and "Yes" not in shown(h) and "approve" not in shown(h)
        gate.set()
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("sentence", [
    "Please check your inbox and click the link.", "It's saved, take a look and let me know.",
    "Please go to your calendar and accept the invitation from Sara.",
    "Please open the app on your phone and approve the sign-in.",
    "Please open the link in the invitation and confirm your address."])
def test_what_is_said_of_a_result_asks_for_no_yes(sentence):
    assert not asks_yes.asks_yes(sentence, WHAT, ended=True)


def two_halves(monkeypatch, gate, task="Translate the email to Arabic"):
    async def begin():
        model = Gated([[call("text.translate")], [call(job_worker.FINISH, ok=True, summary="Translated the email.")]], gate)
        h = _brain(monkeypatch, model, {"text.translate": _skill("text.translate", SkillResult(True, "x", verified=True))},
                   language="", ui_language="en")
        await h.session.start()
        await say_line(h, "Translate this email to Arabic, and tell me when the Eiffel Tower was finished.")
        assert (await call_tool(h, "task", call_id="d1", op="delegate", text=task))["started"]
        return h
    return begin()


@pytest.mark.parametrize("task", ["Translate the email to Arabic", "Put the open message into Arabic"])
def test_the_other_half_of_a_request_is_answered_while_the_job_runs(monkeypatch, task):
    async def main():
        gate = asyncio.Event()
        h = await two_halves(monkeypatch, gate, task)
        timing = h.session._timing
        says(h, "The Eiffel", " Tower was", " finished in", " 1889.", tag=RIGHT)
        await settle(h)
        assert played(h) == 4 and timing.done_fixes == 0
        gate.set()
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("task", ["Translate the email to Arabic", "Put the open message into Arabic"])
@pytest.mark.parametrize("claim", ["I've translated the email.", "The email was translated into Arabic.",
                                   "The email has been translated.", "It's done.", "The translation is finished."])
def test_the_job_half_is_still_not_told_as_done(monkeypatch, task, claim):
    async def main():
        gate = asyncio.Event()
        h = await two_halves(monkeypatch, gate, task)
        says(h, *in_pieces(claim), tag=WRONG)
        await settle(h)
        assert not heard(h, WRONG)
        gate.set()
        await h.session.stop()

    run(main())
