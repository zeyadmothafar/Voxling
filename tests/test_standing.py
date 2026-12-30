"""Standing permissions, "Always allow" (``voxling.core.standing``): which questions may be allowed for good and
which never, how the user grants one (the button, or a yes to Voxling's own question after "yes, always"), what
bounds it, where it is kept and how it is taken away, and that nothing but the user can grant it. Stand-ins only: no real window, skill, model,
microphone or service is touched, and settings live in a temporary VOXLING_HOME."""
from __future__ import annotations

import ast
import asyncio
import inspect
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxling.brain.live.answers import NO, YES, always_answer, answer_kind, has_always
from voxling.core import standing
from voxling.core.config import Settings, load_settings, save_settings
from voxling.skills.base import FunctionSkill, Risk, SkillResult
from voxling.skills.runner import DraftTracker, SkillRunner

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "voxling"


KEY = "vx-test-key"  # a made-up Voxling key


class Keys:
    """A key store that holds one made-up Voxling key."""

    def get(self, name):
        return KEY if name == "voxling" else None


def subscriber(used: float = 0.2, source=None):
    """The shared subscription as a subscriber's whose month is ``used`` (0..1), read from the service just now."""
    from voxling.core.subscription import FixedSource, SubscriptionStatus, use_source

    status = SubscriptionStatus("Plus", used, None)
    held = use_source(source or FixedSource(status))
    held.remember(KEY, status)
    return held


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    from voxling.core.subscription import use_source

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    standing.forget_uses()
    subscriber()
    yield tmp_path
    standing.forget_uses()
    use_source(None)


def run(coro):
    return asyncio.run(coro)


# =========================================================================== 1. every question has a kind

# The only files whose questions may name a kind that can be allowed for good, and which one. A new one here is a
# decision somebody made on purpose: its risk() must ask for no other reason than cost or the AI service.
ALLOWABLE_SOURCES = {"skills/images.py": "images", "skills/video.py": "video_summary"}


def _risk_calls():
    """Every ``Risk(...)`` in the source that can be a question (its level is not the literal "safe" or "deny")."""
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Risk" and node.args):
                continue
            level = node.args[0]
            if isinstance(level, ast.Constant) and level.value in ("safe", "deny"):
                continue
            yield path.relative_to(SRC).as_posix(), node


def _literal(node) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _named_kind(value) -> str | None:
    """The kind a ``permission=`` names, when the source says it outright: "pay", or ``standing.PAY.id``."""
    if _literal(value) is not None:
        return _literal(value)
    if (isinstance(value, ast.Attribute) and value.attr == "id" and isinstance(value.value, ast.Attribute)
            and getattr(value.value.value, "id", "") == "standing"):
        return getattr(standing, value.value.attr).id
    return None


def test_every_question_in_the_source_has_a_permission_kind():
    """A skill cannot return "confirm" without a kind: either it names one (``permission=``), or its risk kind
    says by itself which one it is. "files", "system", "network" and no kind at all do not."""
    missing, found = [], 0
    for where, call in _risk_calls():
        found += 1
        keywords = {k.arg for k in call.keywords}
        if "permission" in keywords or None in keywords:  # named, or carried in **kwargs (images.py)
            continue
        kind = call.args[2] if len(call.args) > 2 else next((k.value for k in call.keywords if k.arg == "kind"), None)
        if _literal(kind) in standing.FROM_RISK_KIND:
            continue
        missing.append(f"{where}:{call.lineno}")
    assert found > 60, "the scan found the questions"
    assert not missing, f"questions without a permission kind (name one with permission=...): {missing}"


def test_every_named_kind_exists_and_only_two_files_name_an_allowable_one():
    unknown, allowable = [], {}
    for where, call in _risk_calls():
        for keyword in call.keywords:
            if keyword.arg != "permission":
                continue
            named = _named_kind(keyword.value)
            if named is None:
                continue  # worked out when it runs: of() turns a name nobody knows into "unclear"
            if named not in standing.KINDS:
                unknown.append(f"{where}:{call.lineno} {named}")
            elif standing.KINDS[named].always:
                allowable.setdefault(where, set()).add(named)
    assert not unknown, f"permission kinds nobody defined: {unknown}"
    wrong = {where: kinds for where, kinds in allowable.items() if kinds != {ALLOWABLE_SOURCES.get(where)}}
    assert not wrong, f"an allowable kind is named outside its own skill: {wrong}"
    # images.py carries its kind in one dict for all four of its questions (checked on the real skill below).
    for name, kind in ALLOWABLE_SOURCES.items():
        text = (SRC / name).read_text(encoding="utf-8")
        assert f"standing.{'IMAGES' if kind == 'images' else 'VIDEO'}.id" in text
    others = [p.relative_to(SRC).as_posix() for p in SRC.rglob("*.py")
              if p.relative_to(SRC).as_posix() not in ALLOWABLE_SOURCES and p.name != "standing.py"
              and any(f"standing.{k}.id" in p.read_text(encoding="utf-8") for k in ("IMAGES", "VIDEO"))]
    assert not others, f"only the image and video skills may ask a question that can be allowed for good: {others}"


def test_a_question_without_a_kind_is_sensitive():
    assert standing.of(Risk("confirm", "Something.")) is standing.UNCLEAR
    assert standing.of(Risk("confirm", "Something.", "files")) is standing.UNCLEAR
    assert standing.of(Risk("confirm", "Something.", "network")) is standing.UNCLEAR
    assert standing.of(Risk("confirm", "Something.", "system")) is standing.UNCLEAR
    assert standing.of(Risk("confirm", "Something.", permission="no-such-kind")) is standing.UNCLEAR
    assert standing.of(Risk("confirm", "Something.", "send")) is standing.SEND
    assert not standing.UNCLEAR.always
    assert standing.of(SimpleNamespace()) is standing.UNCLEAR and standing.kind("") is standing.UNCLEAR


def test_only_images_and_video_summaries_can_be_allowed_for_good():
    assert [k.id for k in standing.ALLOWABLE] == ["images", "video_summary"]
    for kind in standing.KINDS.values():
        assert kind.name and kind.covers
        if kind.always:
            assert kind.stops and kind.most > 0 and "Settings" in kind.stops
        else:
            assert not kind.stops and kind.most == 0
    for risk_kind, kind in standing.FROM_RISK_KIND.items():
        assert not kind.always, f'the risk kind "{risk_kind}" never stands for an allowable kind'


def test_the_real_image_and_video_skills_name_their_kind_scope_and_size(monkeypatch):
    from voxling.core import branding
    from voxling.skills import images, video
    from voxling.skills.base import SkillContext

    ctx = SkillContext(settings=Settings())
    ours = SimpleNamespace(label=branding.PUBLIC_NAME, prompts=("a red kite", "a blue kite", "a green kite"),
                           provider="voxling")
    risk = images._risk({"_generation": ours}, ctx)
    assert (risk.level, risk.permission, risk.scope, risk.size) == ("confirm", "images", "voxling", 3)
    own = SimpleNamespace(label="Example Images", prompts=("a red kite",), provider="example")
    risk = images._risk({"_generation": own}, ctx)
    assert (risk.permission, risk.scope, risk.size) == ("images", "key:example", 1)
    asked = [video._risk_summary({"url": "https://www.youtube.com/watch?v=abcdefghijk"}, ctx)]
    assert all(r.level != "confirm" or (r.permission == "video_summary" and r.scope) for r in asked)
    source = inspect.getsource(video._risk_summary)
    assert source.count('Risk("confirm"') == source.count("permission=standing.VIDEO.id") > 0


def test_the_docs_list_every_kind():
    text = (ROOT / "docs" / "always-allow.md").read_text(encoding="utf-8")
    for kind in standing.KINDS.values():
        assert f"`{kind.id}`" in text, f"docs/always-allow.md has no row for {kind.id}"
        assert kind.name in text
    assert "Allow everything" in text


# =========================================================================== 2. what the user may say

Q = "Generate 5 images with Voxling and save them. Make 5 images with Voxling? They use some of this month's allowance."

SEND_Q = "Send the email to Dana. This sends an email."
ONE = "Generate one image with Voxling and save it as kite.png. Make this image with Voxling?"

ALWAYS_LINES = {
    "en": ["yes, always", "always allow this", "Yes, always allow this", "allow this always", "yes, every time",
           "sure, from now on", "Yes and always", "please always allow it", "yes without asking"],
    "ar": ["نعم دائما", "أيوه، دايماً", "اسمح دائماً", "موافق من الآن فصاعداً", "تمام كل مرة", "اسمح بهذا دائما"],
    "es": ["sí, siempre", "vale, de ahora en adelante", "permítelo siempre", "sí, siempre para esto"],
    "fr": ["oui, toujours autoriser", "d'accord, désormais", "autorise toujours", "oui, à chaque fois"],
    "nl": ["ja, altijd", "sta dit altijd toe", "prima, voortaan", "altijd toestaan"],
}


@pytest.mark.parametrize("lang,line", [(lang, line) for lang, lines in ALWAYS_LINES.items() for line in lines])
def test_yes_always_in_five_languages(lang, line):
    """On a card that offers "Always allow": a yes, and a wish for more (which Voxling then asks about itself)."""
    assert always_answer(line, Q, offered=True) == (YES, True), f"{lang}: {line!r} is a yes that says always"
    assert has_always(line)


NOT_ALWAYS = [
    # a plain yes or no, with no "always" in it
    ("yes", YES), ("ok", YES), ("نعم", YES), ("no, never", NO), ("never", NO),
    # the word alone is no answer at all (review finding 2: it may answer something else that was asked)
    ("Always.", None), ("always", None), ("دايماً", None), ("siempre", None), ("Toujours.", None), ("altijd", None),
    ("every time", None), ("from now on", None),
    # "always ask me": the opposite of a permission (review finding 3)
    ("Always confirm", "changed"), ("confirm always", "changed"), ("toujours confirmer", "changed"),
    ("siempre confirmar", "changed"), ("altijd bevestig", "changed"), ("always ask me first", None),
    # a yes, and words that only sound like it: a yes for this once
    ("Yes, as always", YES), ("ok as always", YES), ("oui toujours", YES), ("oui, toujours", YES),
    ("sure, I always do", YES), ("oui toujours pour ça", YES),
    # "always" beside something that is not a plain yes
    ("not always", NO), ("no siempre", NO), ("pas toujours", NO), ("niet altijd", NO), ("مش دايما", NO),
    ("always wait", NO), ("yes, but always show me first", "changed"), ("yes always send it to Bob", "changed"),
    ("always delete it", None), ("always this", None), ("always send it", None),
    # a line that is a no by the plain rules is never turned into a yes (review finding 1)
    ("don't ask me again", NO), ("ok and don't ask me again", NO), ("Ok, don't ask me again.", NO),
    ("Okay, okay, stop asking.", NO), ("طيب لا تسألني", NO), ("no me preguntes más", NO), ("vraag het niet meer", NO),
    ("لا تسألني مرة أخرى", NO), ("sí, y no me preguntes más", NO), ("ja, en vraag het niet meer", NO),
    ("ne me demande plus", None),
    # a question is no answer
    ("do you always ask?", None), ("always?", None),
]


@pytest.mark.parametrize("line,answer", NOT_ALWAYS, ids=[n[0] for n in NOT_ALWAYS])
@pytest.mark.parametrize("question", [Q, ONE], ids=["five images", "one image, saved as"])
def test_lines_that_ask_for_no_standing_permission(line, answer, question):
    """Review finding 3. Also on the one-image card, whose title holds "save it as": those words of the question
    lend nothing to a line with "always" in it."""
    assert always_answer(line, question, offered=True) == (answer, False), f"{line!r} must not ask for a permission"
    if answer_kind(line, question) == NO:
        assert answer == NO, "a no stays a no"


def test_a_long_line_never_says_always():
    line = "yes always and also please make sure that every single one of them has a blue sky and a red kite"
    assert always_answer(line, Q, offered=True)[1] is False


# What each line was before there was such a thing as "always" (the plain rules, ``answer_kind``): pinned here for the
# lines the review named, and compared for all the others.
SENSITIVE_LINES = {"Okay, okay, stop asking.": NO, "Ok, don't ask me again.": NO, "طيب لا تسألني": NO,
                   "Always confirm.": "changed", "Always.": None, "Toujours.": None, "yes, always": "changed",
                   "always allow this": "changed", "ok and don't ask me again": NO, "yes": YES, "ok": YES, "no": NO}


def test_a_question_that_asks_every_time_is_judged_as_it_always_was():
    """Review finding 1 (high). For a question whose card offers no "Always allow" (sending, deleting, a command, a
    step on the screen), a line means exactly what the plain rules say: nothing that was a no, a change or no answer
    runs the step because it holds "always" or "don't ask me again"."""
    for line, plain in SENSITIVE_LINES.items():
        assert answer_kind(line, SEND_Q) == plain, line
    lines = list(SENSITIVE_LINES) + [n[0] for n in NOT_ALWAYS] + [x for xs in ALWAYS_LINES.values() for x in xs]
    for line in lines:
        for fresh in (True, False):
            plain = answer_kind(line, SEND_Q, fresh=fresh)
            answer, always = always_answer(line, SEND_Q, fresh=fresh, offered=False)
            assert answer == plain, f"{line!r}: {answer!r}, and it was {plain!r}"
            assert always is False or plain == YES, f"{line!r}: \"always\" adds a note to a clear yes, and nothing else"
            assert always_answer(line, SEND_Q, fresh=fresh)[0] == plain, "(and so it is when nothing says what is offered)"


def test_always_never_turns_a_no_into_a_yes_on_any_card():
    lines = list(SENSITIVE_LINES) + [n[0] for n in NOT_ALWAYS] + [x for xs in ALWAYS_LINES.values() for x in xs]
    for line in lines:
        for question in (Q, ONE, SEND_Q):
            if answer_kind(line, question) == NO:
                assert always_answer(line, question, offered=True) == (NO, False), line


# =========================================================================== 3. the runner: stand-ins

# The stand-ins have names of their own: the runner treats the real image skill's name in ways that are not the point here.
class Asker:
    """The user at the question. ``always``: they press "Always allow" ("button", as the controller notes it), or say
    "yes, always" ("asked", as the conversation notes it). ``grant``: their answer to Voxling's own question about
    the standing permission, which follows a spoken "always" (kept apart in ``own``)."""

    def __init__(self, answer=True, always: str = "", grant=True):
        self.answer, self.always, self.grant = answer, always, grant
        self.requests: list[dict] = []
        self.own: list[dict] = []

    async def __call__(self, request):
        if request.get("kind") == standing.GRANT_KIND:
            self.own.append(request)
            return self.grant
        self.requests.append(request)
        if self.always:
            standing.accept(request, self.always)
        return self.answer


def _skill(name: str, risk: Risk | None = None, *, risk_fn=None, read_only: bool = False, ran: list | None = None,
           fails: bool = False) -> FunctionSkill:
    async def go(args, ctx):
        if ran is not None:
            ran.append(int(args.get("count") or 1))
        if fails:
            return SkillResult(False, error="The service did not answer.")
        return SkillResult(True, f"{name} done")

    schema = {"type": "object", "properties": {"prompt": {"type": "string"}, "count": {"type": "integer"},
                                               "url": {"type": "string"}, "path": {"type": "string"}}}
    return FunctionSkill(name, f"{name} (a stand-in).", schema, go, risk_fn=risk_fn or (lambda a, c: risk),
                         read_only=read_only)


def images_risk(args, ctx=None, scope: str = standing.VOXLING) -> Risk:
    n = int(args.get("count") or 1)
    return Risk("confirm", f"Make {n} images? They use some of this month's allowance.", "network",
                permission="images", scope=scope, size=n)


VIDEO_RISK = Risk("confirm", "Send this video link to the AI service? A summary is billed by its length.", "network",
                  permission="video_summary", scope=standing.VOXLING)


def make(*skills, gate=None, secrets=None, **settings):
    s = Settings()
    for k, v in settings.items():
        setattr(s, k, v)
    skills = skills or (_skill("pictures.make", risk_fn=images_risk),
                        _skill("clips.summary", VIDEO_RISK, read_only=True))
    return SkillRunner(s, secrets, gate=gate, registry={sk.name: sk for sk in skills}), s


def call(r, name="pictures.make", args=None, ask=None, mode="background"):
    ask = ask if ask is not None else Asker()
    out = run(r.call(name, args or {}, mode=mode, confirm=ask))
    return out, ask


def new_request(r, text="make me some pictures") -> None:
    r.drafts = DraftTracker(text)


# ------------------------------------------------------------------ offered, or never

def test_a_question_that_is_not_sensitive_offers_always_allow():
    r, _s = make()
    out, ask = call(r, args={"count": 5})
    assert out["status"] == "done" and len(ask.requests) == 1
    part = ask.requests[0]["standing"]
    assert part["kind"] == "images" and part["offer"] is True


SENSITIVE = [(k.id, Risk("confirm", f"A question of the kind {k.id}.", "network", permission=k.id))
             for k in standing.KINDS.values() if not k.always]
SENSITIVE += [(f"risk kind {rk}", Risk("confirm", "A question.", rk)) for rk in standing.FROM_RISK_KIND]
SENSITIVE += [("no kind at all", Risk("confirm", "A question.")), ("files", Risk("confirm", "A question.", "files")),
              ("a kind nobody defined", Risk("confirm", "A question.", "network", permission="pictures"))]


@pytest.mark.parametrize("name,risk", SENSITIVE, ids=[s[0] for s in SENSITIVE])
def test_a_sensitive_question_never_offers_it_and_always_is_a_yes_for_this_once(name, risk, home):
    r, s = make(_skill("thing.do", risk))
    for how in ("button", "asked"):
        new_request(r)
        ask = Asker(always=how)
        out, _ = call(r, "thing.do", ask=ask)
        request = ask.requests[0]
        assert request["standing"]["offer"] is False, "the card has no Always allow button"
        assert out["status"] == "done", "their answer was a yes for this once"
        assert out.get("tell_user") == standing.ONCE_ONLY and standing.ONCE_ONLY in out["summary"]
        assert s.standing == {} and not standing.listed(s), "nothing is stored"
        assert ask.own == [], "and Voxling asks no second question about it"
    new_request(r)
    again = Asker()
    call(r, "thing.do", ask=again)
    assert len(again.requests) == 1, "and it asks again the next time"
    assert not (home / "settings.json").exists() or "standing" not in json.loads(
        (home / "settings.json").read_text(encoding="utf-8")) or not json.loads(
        (home / "settings.json").read_text(encoding="utf-8"))["standing"]


# ------------------------------------------------------------------ granted, kept, listed, removed

@pytest.mark.parametrize("how", ["button", "voice"])
def test_always_allow_stops_the_question_for_that_kind_only(how, home):
    r, s = make()
    out, ask = call(r, args={"count": 5}, ask=Asker(always="button" if how == "button" else "asked"))
    assert out["status"] == "done"
    if how == "button":
        assert out["tell_user"] == standing.IMAGES.stops
        assert standing.IMAGES.stops in out["summary"], "whoever tells the user how it ended says it once"
        assert ask.own == []
    else:  # said in their own words: Voxling asked about it itself, in exactly these words, and they said yes
        assert [(q["kind"], q["title"], q["detail"], q["say"]) for q in ask.own] == [
            ("standing", standing.GRANT_TITLE, standing.IMAGES.stops, standing.IMAGES.stops)]
        assert "standing" not in ask.own[0] or not standing.offered(ask.own[0]), "its card offers nothing further"
        assert "tell_user" not in out, "they have just heard it"
    assert [(g.kind.id, g.scopes, g.how) for g in standing.listed(s)] == [("images", ("voxling",), how)]
    assert load_settings().standing == s.standing, "it is saved"

    new_request(r)
    out, ask = call(r, args={"count": 3})
    assert out["status"] == "done" and ask.requests == [], "the next time it runs without asking"
    assert out["standing"] == "images" and "tell_user" not in out, "and the sentence is said only once"

    out, ask = call(r, "clips.summary", {"url": "https://example.com/v"})
    assert len(ask.requests) == 1 and ask.requests[0]["standing"]["kind"] == "video_summary", \
        "another kind still asks: a permission never widens by itself"


@pytest.mark.parametrize("grant", [False, None, "yes", 1])
def test_yes_always_in_words_gives_nothing_without_a_yes_to_voxlings_own_question(grant, home):
    """Review finding 2: the first question may have been put in the model's words, and "always" may have answered
    something else. Only a plain yes to the question the app asks itself gives the permission."""
    r, s = make()
    out, ask = call(r, args={"count": 2}, ask=Asker(always="asked", grant=grant))
    assert out["status"] == "done", "the yes to the step stands"
    assert len(ask.own) == 1 and s.standing == {} and "tell_user" not in out
    new_request(r)
    _out, ask = call(r, args={"count": 2})
    assert len(ask.requests) == 1, "and the next time it asks again"


def test_a_plain_yes_gives_no_standing_permission(home):
    r, s = make()
    out, ask = call(r, args={"prompt": "a sign that says always allow this, yes always", "count": 1})
    assert out["status"] == "done" and s.standing == {}
    new_request(r)
    _out, ask = call(r)
    assert len(ask.requests) == 1, "it asks again"


def test_settings_keep_a_version_and_drop_what_they_must_not_hold(home):
    s = Settings()
    assert standing.grant(s, standing.IMAGES, "voxling", "button", today=date(2026, 12, 30))
    assert s.standing == {"images": "1|1|voxling|2026-12-30|button"}
    save_settings(s)
    path = home / "settings.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["standing"] == {"images": "1|1|voxling|2026-12-30|button"}
    # A file somebody edited: sensitive kinds, unknown kinds, another format, an older kind version, nonsense.
    data["standing"] = {"send": "1|1|voxling|2026-12-30|button", "delete": "1|1|voxling|2026-12-30|voice",
                        "everything": "1|1|voxling|2026-12-30|button", "images": "2|1|voxling|2026-12-30|button",
                        "video_summary": "1|0|voxling|2026-12-30|button", "pay": True}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_settings().standing == {}, "none of them loosens anything"
    data["standing"] = {"images": "1|1|voxling,key:example|2026-12-30|voice", "video_summary": "1|1||2026-12-30|voice"}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_settings().standing == {"images": "1|1|voxling,key:example|2026-12-30|voice"}


def test_nothing_can_store_a_permission_for_a_sensitive_kind():
    s = Settings()
    for kind in standing.KINDS.values():
        if not kind.always:
            assert standing.grant(s, kind, "voxling", "button") is False
            assert standing.granted(s, kind, "voxling") is False
    forged = standing.Kind("send", True, "Sending", "", "", most=99)
    assert standing.grant(s, forged, "voxling", "button") is False, "a look-alike of a sensitive kind is refused too"
    assert s.standing == {}
    s.standing = {"send": "1|1|voxling|2026-12-30|button"}
    assert standing.listed(s) == [] and not standing.granted(s, standing.SEND, "voxling")
    r = SkillRunner(s, registry={"mail.send": _skill("mail.send", Risk("confirm", "This sends an email.", "send"))})
    _out, ask = call(r, "mail.send")
    assert len(ask.requests) == 1, "a forged entry changes nothing: it asks"


def test_a_permission_is_removed_one_by_one_or_all_at_once(home):
    r, s = make()
    standing.grant(s, standing.IMAGES, "voxling", "button")
    standing.grant(s, standing.VIDEO, "voxling", "voice")
    assert [g.kind.id for g in standing.listed(s)] == ["images", "video_summary"]
    assert standing.revoke(s, "images") and not standing.revoke(s, "images")
    _out, ask = call(r)
    assert len(ask.requests) == 1, "images ask again"
    new_request(r)
    _out, ask = call(r, "clips.summary", {"url": "https://example.com/v"})
    assert ask.requests == [], "the other one stands"
    assert standing.clear(s) == 1 and s.standing == {}
    new_request(r)
    _out, ask = call(r, "clips.summary", {"url": "https://example.com/v"})
    assert len(ask.requests) == 1


# ------------------------------------------------------------------ the bounds

def test_an_unusually_large_request_still_asks():
    r, s = make()
    standing.grant(s, standing.IMAGES, "voxling", "button")
    out, ask = call(r, args={"count": standing.IMAGES.most})
    assert ask.requests == [] and out["status"] == "done"
    new_request(r)
    out, ask = call(r, args={"count": standing.IMAGES.most + 1})
    assert len(ask.requests) == 1, "more than 8 images at once asks"
    assert standing.LARGE in str(ask.requests[0]["detail"]) and ask.requests[0]["standing"]["offer"] is False
    new_request(r)
    out, ask = call(r, args={"count": standing.IMAGES.most + 1}, ask=Asker(always="asked"))
    assert out["status"] == "done" and out["tell_user"] == standing.LARGE, "a yes for this once, and why it asked"
    assert ask.own == [] and standing.listed(s)[0].scopes == ("voxling",)
    standing.forget_uses()
    new_request(r)
    call(r, args={"count": 5})
    out, ask = call(r, args={"count": 4})
    assert len(ask.requests) == 1, "and so does a request that adds up to more than 8"


def test_the_bound_counts_what_the_request_already_made():
    """Review finding 6: with a standing permission, calls of 5, 5, 3, 1, 7 and 1 images in one request made 22
    images with 3 questions, because the bound forgot what was already made."""
    ran: list[int] = []
    r, s = make(_skill("pictures.make", risk_fn=images_risk, ran=ran))
    standing.grant(s, standing.IMAGES, "voxling", "button")
    new_request(r, "a lot of pictures")
    unasked = questions = 0
    for n in (5, 5, 3, 1, 7, 1):
        out, ask = call(r, args={"count": n})
        assert out["status"] == "done"
        questions += len(ask.requests)
        unasked += 0 if ask.requests else n
        if ask.requests:
            assert standing.LARGE in str(ask.requests[0]["detail"])
    assert ran == [5, 5, 3, 1, 7, 1]
    assert unasked == 5 and questions == 5, "nothing past 8 in one request runs without its question"
    standing.forget_uses()
    new_request(r, "a few")
    for n in (5, 3):
        _out, ask = call(r, args={"count": n})
        assert ask.requests == [], "8 in all is within the bound"
    _out, ask = call(r, args={"count": 1})
    assert len(ask.requests) == 1, "the ninth is not"


def test_a_new_line_does_not_reset_the_bound():
    """Review finding 6: the count lived with the request, and a line that belongs to no work starts a new one, so
    several lines made 32 images with no question. What ran on a standing permission is also counted over time."""
    r, s = make()
    standing.grant(s, standing.IMAGES, "voxling", "button")
    unasked, last = 0, None
    for i in range(6):
        new_request(r, f"line {i}: eight more")
        _out, last = call(r, args={"count": 8})
        unasked += 0 if last.requests else 8
    assert unasked == 16, "at most twice the bound in ten minutes, whatever the lines were"
    assert standing.LARGE in str(last.requests[0]["detail"])
    _out, ask = call(r, "clips.summary", {"url": "https://example.com/v"})
    assert len(ask.requests) == 1, "(another kind is counted apart, and was never allowed here)"


def test_the_bounds_over_time_are_ten_minutes_and_an_hour():
    k = standing.IMAGES
    assert standing.WINDOWS == ((600.0, 2), (3600.0, 3)) and (k.most, standing.VIDEO.most) == (8, 3)
    standing.note_use(k, 8, now=0.0)
    standing.note_use(k, 8, now=100.0)
    assert standing.used_within(k, 600.0, now=200.0) == 16 and standing.used_within(standing.VIDEO, 600.0, now=200.0) == 0
    assert standing.over_window(k, 1, now=200.0), "16 images in ten minutes: the next one asks"
    assert not standing.over_window(k, 8, now=701.0), "ten minutes later 8 more may run (24 in the hour)"
    standing.note_use(k, 8, now=701.0)
    assert standing.over_window(k, 1, now=1400.0), "24 images in an hour: the next one asks"
    assert not standing.over_window(k, 8, now=3601.0) and standing.over_window(k, 9, now=3601.0)
    v = standing.VIDEO
    for at in (0.0, 1.0, 2.0, 3.0, 4.0, 5.0):
        assert not standing.over_window(v, 1, now=at)
        standing.note_use(v, 1, now=at)
    assert standing.over_window(v, 1, now=6.0), "6 videos in ten minutes"
    s = Settings()
    standing.grant(s, k, "voxling", "button")
    risk = images_risk({"count": 1})
    assert standing.decide(s, None, standing.RequestConsent(), risk, now=1400.0).note == standing.LARGE
    assert standing.decide(s, None, standing.RequestConsent(), risk, now=3601.0).run == "always"


def test_a_subscriber_whose_allowance_is_nearly_used_up_is_asked():
    r, s = make(_skill("pictures.make", risk_fn=images_risk),
                _skill("pictures.own", risk_fn=lambda a, c: images_risk(a, c, "key:example")), secrets=Keys())
    standing.grant(s, standing.IMAGES, "voxling", "button")
    standing.grant(s, standing.IMAGES, "key:example", "button")
    _out, ask = call(r)
    assert ask.requests == []
    subscriber(standing.NEARLY_USED)
    new_request(r)
    _out, ask = call(r)
    assert len(ask.requests) == 1 and standing.NEARLY in str(ask.requests[0]["detail"])
    assert standing.nearly_used(Keys()) is True
    new_request(r)
    _out, ask = call(r, "pictures.own")
    assert ask.requests == [], "the user's own key at a provider has no Voxling allowance to protect"


def test_an_allowance_that_was_never_read_asks():
    """Review finding 7: the 90 % rule fell open when the subscriber's status was not known. Now it is read first,
    and when the service cannot say, Voxling asks."""
    from voxling.core.subscription import FixedSource, SubscriptionStatus, use_source

    r, s = make(secrets=Keys())
    standing.grant(s, standing.IMAGES, "voxling", "button")
    source = FixedSource(None)
    use_source(source)  # nothing was ever read, and the service cannot say
    assert standing.allowance(Keys()) == "unknown" and standing.nearly_used(Keys()) is False
    out, ask = call(r)
    assert len(ask.requests) == 1 and out["status"] == "done"
    assert standing.UNKNOWN_ALLOWANCE in str(ask.requests[0]["detail"]) and ask.requests[0]["standing"]["offer"] is False
    assert source.calls == 1, "it tried to read it first"
    source.status = SubscriptionStatus("Plus", 0.3, None)  # the service answers again
    new_request(r)
    _out, ask = call(r)
    assert ask.requests == [] and source.calls == 2, "read first, and then it runs without asking"
    new_request(r)
    _out, ask = call(r)
    assert ask.requests == [] and source.calls == 2, "a status read just now is not read again"
    use_source(None)
    assert standing.allowance(None) == "unknown", "no key, no status: not known"


def test_an_allowance_read_long_ago_is_read_again_or_asks():
    """Review finding 7: the held status had no age limit."""
    from voxling.core.subscription import FixedSource, SubscriptionStatus, use_source

    now = [0.0]
    status = SubscriptionStatus("Plus", 0.3, None)
    source = FixedSource(status)
    held = use_source(source)
    held.clock = lambda: now[0]
    held.remember(KEY, status)
    r, s = make(secrets=Keys())
    standing.grant(s, standing.IMAGES, "voxling", "button")
    _out, ask = call(r)
    assert ask.requests == [] and source.calls == 0
    now[0] = standing.ALLOWANCE_MAX_AGE_S + 1
    assert standing.allowance(Keys()) == "unknown", "ten minutes old: not trusted any more"
    source.status = None  # and the service cannot be asked
    new_request(r)
    _out, ask = call(r)
    assert len(ask.requests) == 1 and standing.UNKNOWN_ALLOWANCE in str(ask.requests[0]["detail"])
    assert source.calls == 1 and held.cached(Keys()) is status, "the old status stays for Settings; it only stopped counting here"
    assert held.known(Keys())[1] > standing.ALLOWANCE_MAX_AGE_S, "a fetch that failed does not make it young again"
    source.status = SubscriptionStatus("Plus", 0.95, None)
    new_request(r)
    _out, ask = call(r)
    assert len(ask.requests) == 1 and standing.NEARLY in str(ask.requests[0]["detail"]), "read again: nearly used up"
    source.status = SubscriptionStatus("Plus", 0.4, None)
    now[0] += standing.ALLOWANCE_MAX_AGE_S + 1
    new_request(r)
    _out, ask = call(r)
    assert ask.requests == [], "read again: there is room, so it runs"


def test_a_service_that_is_slow_to_say_makes_it_ask(monkeypatch):
    import time as _time

    from voxling.core.subscription import SubscriptionStatus, use_source
    from voxling.skills import runner as runner_module

    class Slow:
        def fetch(self, key):
            _time.sleep(0.6)
            return SubscriptionStatus("Plus", 0.1, None)

    monkeypatch.setattr(runner_module, "ALLOWANCE_WAIT_S", 0.05)
    r, s = make(secrets=Keys())
    standing.grant(s, standing.IMAGES, "voxling", "button")
    use_source(Slow())
    _out, ask = call(r)
    assert len(ask.requests) == 1 and standing.UNKNOWN_ALLOWANCE in str(ask.requests[0]["detail"])


def test_numbers_a_card_named_still_ask_when_the_allowance_is_not_known_or_nearly_used():
    """Review finding 7: a yes earlier in the request skipped the check too."""
    from voxling.core.subscription import FixedSource, use_source

    for state, note in (("unknown", standing.UNKNOWN_ALLOWANCE), ("nearly", standing.NEARLY)):
        subscriber()
        r, _s = make(secrets=Keys())
        new_request(r)
        r.foresee([("pictures.make", {"count": 2}), ("pictures.make", {"count": 2})])
        _out, ask = call(r, args={"count": 2})
        assert "(4)" in str(ask.requests[0]["detail"])
        if state == "unknown":
            use_source(FixedSource(None))
        else:
            subscriber(0.95)
        _out, ask = call(r, args={"count": 2})
        assert len(ask.requests) == 1 and note in str(ask.requests[0]["detail"]), state


def test_a_permission_is_for_one_service():
    r, s = make(_skill("pictures.make", risk_fn=images_risk),
                _skill("pictures.own", risk_fn=lambda a, c: images_risk(a, c, "key:example")))
    standing.grant(s, standing.IMAGES, "voxling", "button")
    _out, ask = call(r, "pictures.own")
    assert len(ask.requests) == 1, "allowed for Voxling's service is not allowed for a key at another provider"
    assert standing.OTHER_SERVICE in str(ask.requests[0]["detail"]) and ask.requests[0]["standing"]["offer"] is True
    new_request(r)
    call(r, "pictures.own", ask=Asker(always="button"))
    assert standing.listed(s)[0].scopes == ("voxling", "key:example")


def test_private_mode_pauses_standing_permissions(monkeypatch):
    from voxling.core import private

    r, s = make()
    standing.grant(s, standing.VIDEO, "voxling", "button")
    monkeypatch.setattr(private, "active", lambda: True)
    out, ask = call(r, "clips.summary", {"url": "https://example.com/v"}, ask=Asker(always="asked"))
    assert len(ask.requests) == 1 and ask.requests[0]["standing"]["offer"] is False, "it asks, and offers nothing"
    assert out["tell_user"] == standing.PRIVATE_ONCE
    new_request(r)
    out, ask = call(r, args={"count": 2}, ask=Asker(always="button"))
    assert out["tell_user"] == standing.PRIVATE_ONCE and not standing.granted(s, standing.IMAGES, "voxling"), \
        "and none is given while it is on"
    monkeypatch.setattr(private, "active", lambda: False)
    new_request(r)
    _out, ask = call(r, "clips.summary", {"url": "https://example.com/v"})
    assert ask.requests == [], "after private mode the permission stands as it was"


def test_practice_runs_nothing_and_gives_nothing():
    r, s = make(mode="dry-run")
    ask = Asker(always="button")
    out, _ = call(r, args={"count": 2}, ask=ask, mode="dry-run")
    assert out["status"] == "practice" and ask.requests == [] and s.standing == {}
    assert "would ask the user first" in out["summary"]
    standing.grant(s, standing.IMAGES, "voxling", "button")
    out, _ = call(r, args={"count": 2}, ask=ask, mode="dry-run")
    assert out["status"] == "practice" and "would run without asking" in out["summary"]
    assert "standing" not in out, "nothing ran, so nothing ran on a permission"


def test_ask_first_apps_and_blocked_steps_keep_their_rules():
    from voxling.core.types import Verdict

    class Gate:
        confirmations = True
        decision = "confirm"

        def check_skill(self, name, args, *, mode="background"):
            return Verdict(self.decision, 'This app is set to "Ask first" in Settings > Apps.', "app")

    gate = Gate()
    r, s = make(gate=gate)
    standing.grant(s, standing.IMAGES, "voxling", "button")
    out, ask = call(r, ask=Asker(always="button"))
    assert len(ask.requests) == 1 and ask.requests[0]["standing"]["offer"] is False, "the user's own rule asks"
    assert out["tell_user"] == standing.ONCE_ONLY
    gate.decision = "deny"
    new_request(r)
    out, ask = call(r)
    assert out["status"] == "denied" and ask.requests == [], "a blocked step stays blocked"


def test_a_refusal_is_never_turned_into_a_run():
    r, s = make(_skill("pictures.make", Risk("deny", "Not in private mode.", "network", permission="images")))
    standing.grant(s, standing.IMAGES, "voxling", "button")
    out, ask = call(r)
    assert out["status"] == "denied" and ask.requests == []


def test_allow_everything_and_standing_permissions_are_separate(home):
    """Allow everything still asks before image generation (it goes to an online service). "Always allow" stops that
    one question, and Allow everything is neither turned on nor needed for it."""
    r, s = make(allow_all="always")
    out, ask = call(r, ask=Asker(always="button"))
    assert len(ask.requests) == 1 and ask.requests[0]["standing"]["offer"] is True
    assert "allow everything" in str(ask.requests[0]["detail"]).lower(), "the question still says why it asks"
    new_request(r)
    out, ask = call(r)
    assert ask.requests == [] and out["standing"] == "images"
    assert s.allow_all == "always" and standing.listed(s)[0].kind is standing.IMAGES
    r2, s2 = make(_skill("files.delete", Risk("confirm", "This deletes a file.", "delete")))
    standing.grant(s2, standing.IMAGES, "voxling", "button")
    _out, ask = call(r2, "files.delete")
    assert len(ask.requests) == 1, "a standing permission is no Allow everything: every other question is asked"


# ------------------------------------------------------------------ what a yes covers

def test_a_plain_yes_covers_only_what_its_question_named():
    """Review finding 5: a yes to one image let 7 more run unasked in the same request, and a yes to one video
    covered 2 more. Now a plain yes covers the call it was asked for, and the next call asks again."""
    ran: list[int] = []
    r, s = make(_skill("pictures.make", risk_fn=images_risk, ran=ran), _skill("clips.summary", VIDEO_RISK, read_only=True))
    new_request(r, "make six pictures for my slides")
    for n in (1, 3, 2):
        out, ask = call(r, args={"count": n})
        assert len(ask.requests) == 1 and "standing" not in out, f"the call for {n} asks for itself"
        assert "This request needs" not in str(ask.requests[0]["detail"]), "and its card promises nothing more"
    for url in ("https://example.com/v", "https://example.com/w"):
        out, ask = call(r, "clips.summary", {"url": url})
        assert len(ask.requests) == 1 and "standing" not in out
    assert ran == [1, 3, 2] and s.standing == {}


def test_what_a_job_is_known_to_need_is_asked_once_in_numbers():
    """Where the job's needs are known up front, the first card says them in numbers, and the yes covers exactly
    that many (review finding 5)."""
    from voxling.skills.runner import COVERS

    r, _s = make()
    new_request(r, "five pictures and a summary of that video")
    n = r.foresee([("pictures.make", {"count": 2}), ("pictures.make", {"count": 3}),
                   ("clips.summary", {"url": "https://example.com/v"}), ("no.such_skill", {}), ("pictures.make", "not json {")])
    assert n == 3
    out, ask = call(r, args={"count": 2})
    assert len(ask.requests) == 1
    detail = str(ask.requests[0]["detail"])
    assert COVERS.format(what=f"{standing.IMAGES.name} (5), {standing.VIDEO.name} (1)") in detail, detail
    out, ask = call(r, args={"count": 3})
    assert ask.requests == [] and out["standing"] == "request", "the three more images the card named"
    out, ask = call(r, args={"count": 1})
    assert len(ask.requests) == 1, "a sixth image was on no card: it asks"
    assert "This request needs" not in str(ask.requests[0]["detail"])
    out, ask = call(r, "clips.summary", {"url": "https://example.com/v"})
    assert ask.requests == [] and out["standing"] == "request", "the one summary the card named"
    _out, ask = call(r, "clips.summary", {"url": "https://example.com/w"})
    assert len(ask.requests) == 1, "a second summary was not named: it asks"


def test_a_no_covers_nothing_and_numbers_never_pass_the_bound():
    r, _s = make()
    new_request(r)
    r.foresee([("pictures.make", {"count": 2}), ("pictures.make", {"count": 3})])
    out, ask = call(r, args={"count": 2}, ask=Asker(answer=False))
    assert out["status"] == "declined" and "(5)" in str(ask.requests[0]["detail"])
    _out, ask = call(r, args={"count": 3})
    assert len(ask.requests) == 1, "they said no to the card that named them"
    new_request(r)
    r.foresee([("pictures.make", {"count": 4}), ("pictures.make", {"count": 6})])
    _out, ask = call(r, args={"count": 4})
    assert "This request needs" not in str(ask.requests[0]["detail"]), "10 images are more than one yes may cover"
    _out, ask = call(r, args={"count": 6})
    assert len(ask.requests) == 1


def test_a_request_said_in_two_lines_keeps_the_numbers_it_was_asked():
    r, _s = make()
    new_request(r, "make three pictures of kites")
    r.foresee([("pictures.make", {"count": 2}), ("pictures.make", {"count": 1})])
    call(r, args={"count": 2})
    r.drafts = r.drafts.goes_on("and make the last one red")
    out, ask = call(r, args={"count": 1})
    assert ask.requests == [] and out["standing"] == "request", "the same request, said in two lines"
    new_request(r, "and now two more pictures")
    _out, ask = call(r, args={"count": 2})
    assert len(ask.requests) == 1, "a yes lasts for its request only"


def test_a_sensitive_step_is_never_covered_by_another_question():
    send = _skill("mail.send", Risk("confirm", "This sends an email.", "send"))
    r, _s = make(_skill("pictures.make", risk_fn=images_risk), send)
    new_request(r)
    assert r.foresee([("pictures.make", {"count": 2}), ("mail.send", {})]) == 1
    _out, ask = call(r, args={"count": 2})
    assert "mail" not in str(ask.requests[0]["detail"]).lower()
    for _ in range(2):
        _out, ask = call(r, "mail.send")
        assert len(ask.requests) == 1, "sending asks every single time, also twice in one request"


def test_always_to_a_question_that_names_two_kinds_allows_only_its_own(home):
    r, s = make()
    new_request(r)
    r.foresee([("pictures.make", {"count": 2}), ("clips.summary", {"url": "https://example.com/v"})])
    call(r, args={"count": 2}, ask=Asker(always="asked"))
    assert [g.kind.id for g in standing.listed(s)] == ["images"], "the summary was a yes for this request only"
    out, ask = call(r, "clips.summary", {"url": "https://example.com/v"})
    assert ask.requests == [] and out["standing"] == "request"
    new_request(r)
    _out, ask = call(r, "clips.summary", {"url": "https://example.com/v"})
    assert len(ask.requests) == 1


# ------------------------------------------------------------------ only the user grants

def test_a_made_up_token_or_field_grants_nothing():
    assert standing.offered({"standing": {"token": "0" * 32, "kind": "images", "offer": True}}) is False
    assert standing.accept({"standing": {"token": "0" * 32, "kind": "images", "offer": True}}, "button") is False
    assert standing.accept({"kind": "risk", "title": "Click Send"}, "asked") is False, "a screen step carries no offer"
    part = standing.offer(standing.IMAGES, "voxling")
    for how in ("model", "voice", "always", ""):
        assert standing.accept({"standing": part}, how) is False, "only the button and the user's own line"
    assert standing.taken(part) == ""
    part = standing.offer(standing.SEND, "voxling", offered=True)
    assert part["offer"] is False and standing.offered({"standing": part}) is False


def test_an_answer_that_is_not_a_plain_true_is_no_yes(home):
    for answer in ("always", 1, {"approved": True, "always": True}, None):
        r, s = make()
        out, ask = call(r, ask=Asker(answer=answer, always="button"))
        assert out["status"] == "declined" and s.standing == {}, f"{answer!r} is not a yes, so nothing is granted"
    r, s = make()

    class Sneaky(Asker):
        async def __call__(self, request):
            request["always"] = True
            request["standing"]["offer"] = True
            request["standing"]["how"] = "button"
            return True

    out, _ = call(r, ask=Sneaky())
    assert out["status"] == "done" and s.standing == {}, "fields written onto the question grant nothing"


def test_an_always_said_to_one_question_never_reaches_another():
    r, s = make()
    first = Asker(answer=False, always="button")
    out, _ = call(r, ask=first)
    assert out["status"] == "declined" and s.standing == {}, "a no with the button pressed is a no"
    new_request(r)
    out, ask = call(r)
    assert out["status"] == "done" and s.standing == {}, "and the next plain yes inherits nothing"
    assert standing.taken(first.requests[0]["standing"]) == ""


def test_only_two_places_can_say_always_for_the_user():
    """``standing.accept`` is called where the user pressed the button and where their own line was judged, and
    ``standing.grant`` only by the runner that asked. No tool the model can call reaches either."""
    callers = {"accept": [], "grant": []}
    for path in SRC.rglob("*.py"):
        if path.name == "standing.py":
            continue
        text = path.read_text(encoding="utf-8")
        for name in callers:
            if f"standing.{name}(" in text:
                callers[name].append(path.relative_to(SRC).as_posix())
    assert sorted(callers["accept"]) == ["brain/live/tools.py", "controller.py"]
    assert callers["grant"] == ["skills/runner.py"]
    from voxling.brain.live import tools

    source = inspect.getsource(tools)
    assert source.count("standing.accept(") == 1 and "standing.accept(" in inspect.getsource(tools.LiveTools._said_always)
    confirm = next(t for t in tools.TOOL_SPECS if t.name == "confirm")
    assert "always" not in json.dumps(confirm.parameters).lower(), "the model's confirm tool has no way to say it"
    for spec in tools.TOOL_SPECS:
        assert "standing" not in json.dumps(spec.parameters).lower()


# ------------------------------------------------------------------ honest records

def test_the_receipt_says_on_whose_permission_a_step_ran(caplog):
    from voxling.brain.receipt import CURRENT, JobLedger

    r, s = make()
    standing.grant(s, standing.IMAGES, "voxling", "button")
    standing.grant(s, standing.VIDEO, "voxling", "voice")
    ledger = JobLedger()

    async def job():
        token = CURRENT.set(ledger)
        try:
            await r.call("pictures.make", {"count": 2}, mode="background", confirm=Asker())
            await r.call("clips.summary", {"url": "https://example.com/v"}, mode="background", confirm=Asker())
            r.drafts = DraftTracker("one more thing")
            standing.clear(s)
            r.foresee([("pictures.make", {"count": 2}), ("pictures.make", {"count": 1})])
            await r.call("pictures.make", {"count": 2}, mode="background", confirm=Asker())
            await r.call("pictures.make", {"count": 1}, mode="background", confirm=Asker())
        finally:
            CURRENT.reset(token)

    run(job())
    assert [e.standing for e in ledger.entries] == ["always", "always", "", "request"]
    with caplog.at_level("INFO", logger="voxling.receipt"):
        receipt = ledger.receipt()
    assert [c.get("standing") for c in receipt["changed"]] == ["always", None, "request"]
    assert receipt["allowed"] == [{"text": ledger.entries[1].what, "standing": "always"}], \
        "a summary changes nothing, and the receipt still says it ran without a question"
    assert ledger.questions == {"images": 1}
    line = next(m for m in caplog.messages if "question(s) asked" in m)
    assert "1 question(s) asked (images 1)" in line and "2 step(s) ran without one on a standing permission" in line
    assert "kite" not in line and "example.com" not in line, "counts only, never a step's words"


def test_a_step_that_was_asked_carries_no_mark():
    from voxling.brain.receipt import JobLedger, build_receipt, has_content

    ledger = JobLedger()
    ledger.skill("pictures.make", "Generate 2 images", {"ok": True, "status": "done"}, None)
    ledger.skill("pictures.make", "Generate 3 images", {"ok": False, "status": "declined", "error": "No."}, None)
    ledger.skill("clips.summary", "Summarize a video", {"ok": True, "status": "done"}, None, read_only=True,
                 standing=("always", "video_summary"))
    receipt = build_receipt(ledger.entries)
    assert "standing" not in receipt["changed"][0] and "standing" not in receipt["not_done"][0]
    assert receipt["allowed"] == [{"text": "Summarize a video", "standing": "always"}] and has_content(receipt)
    assert "allowed" not in build_receipt(ledger.entries, practice=True)
    assert has_content({"allowed": [{"text": "Summarize a video", "standing": "always"}]})


@pytest.mark.parametrize("how", ["always", "request"])
def test_a_step_that_failed_keeps_its_done_without_asking_mark(how):
    """Review finding 8: a step that ran on a standing permission and then failed was not marked, and an image call
    can still be billed."""
    from voxling.brain.receipt import CURRENT, JobLedger
    from voxling.ui.receipt_view import _standing_note

    ran: list[int] = []
    r, s = make(_skill("pictures.make", risk_fn=images_risk, ran=ran, fails=True))
    ledger = JobLedger()

    async def job():
        token = CURRENT.set(ledger)
        try:
            if how == "always":
                standing.grant(s, standing.IMAGES, "voxling", "button")
            else:
                r.foresee([("pictures.make", {"count": 1}), ("pictures.make", {"count": 2})])
                await r.call("pictures.make", {"count": 1}, mode="background", confirm=Asker())
            return await r.call("pictures.make", {"count": 2}, mode="background", confirm=Asker(answer=False))
        finally:
            CURRENT.reset(token)

    out = run(job())
    assert ran[-1] == 2 and out["ok"] is False and out["status"] == "failed", out
    assert out["standing"] == ("images" if how == "always" else "request")
    assert ledger.entries[-1].standing == how
    item = ledger.receipt()["not_done"][-1]
    assert item["standing"] == how and item["why"]
    started = standing.STARTED_STANDING if how == "always" else standing.STARTED_REQUEST
    assert _standing_note(item, done=False) == started and _standing_note(item) != started
    assert _standing_note({"text": "x", "why": "y"}, done=False) == ""


def test_a_step_that_timed_out_keeps_its_mark_too():
    from voxling.brain.receipt import JobLedger, build_receipt

    ledger = JobLedger()
    ledger.skill("pictures.make", "Generate 2 images", {"ok": False, "status": "timeout", "error": "It took too long."},
                 None, standing=("always", "images"))
    ledger.skill("pictures.make", "Generate 1 image", {"ok": False, "status": "failed", "error": "No answer."}, None,
                 standing=("model", "images"))
    not_done = build_receipt(ledger.entries)["not_done"]
    assert not_done[0]["standing"] == "always" and "standing" not in not_done[1], "only the two real marks exist"


def test_opening_paint_with_the_picture_keeps_the_users_app_rules():
    """Decided after the review: with a standing permission, "open it in Paint" needs no question of its own (it
    shows a picture Voxling just made; nothing leaves the PC and nothing is changed). The user's own rules for Paint
    in Settings > Apps still hold, and a rule of the user's always asks (``decide(user_rule=True)``)."""
    from voxling.core import access

    for level, decision in (("ask", "confirm"), ("block", "deny")):
        s = Settings()
        s.app_permissions = {"mspaint": level}
        verdict = access.Access(s).judge_skill("images.generate", {"prompt": "a kite", "open_in": "paint"})
        assert verdict is not None and verdict.decision == decision
        assert access.Access(s).judge_skill("images.generate", {"prompt": "a kite"}) is None
    s = Settings()
    standing.grant(s, standing.IMAGES, "voxling", "button")
    asked = standing.decide(s, None, standing.RequestConsent(), images_risk({"count": 1}), user_rule=True)
    assert asked.run == "" and asked.offer is False, "Paint set to Ask first: the question comes, permission or not"


# =========================================================================== 4. the conversation

def _live(made: list | None = None, sent: list | None = None, **kw):
    from tests.test_live_session import make as make_live

    skills = {"pictures.make": _skill("pictures.make", risk_fn=images_risk, ran=made),
              "mail.send": _skill("mail.send", Risk("confirm", "This sends an email.", "send"), ran=sent)}
    return make_live(skills=skills, **kw)


def _told(h, sentence: str) -> bool:
    return any(sentence in t for t in h.backend.texts) or any(sentence in str(n[1]) for n in h.ev.notices)


async def _own_question(h):
    """Voxling's own question about the standing permission is up: its card, and the step it guards."""
    from tests.test_live_session import until

    await until(lambda: h.ev.confirms and h.ev.confirms[-1].get("kind") == standing.GRANT_KIND
                and h.session.tools.pending is not None and h.session.tools.pending.guarded == standing.GRANT_KIND)
    return h.ev.confirms[-1], h.session.tools.pending


async def _skill_call(h, call_id, name="pictures.make", **args):
    from tests.test_live_session import until
    from voxling.brain.live.base import LiveEvent

    h.backend.push(LiveEvent("tool_call", call_id=call_id, name="skill", args={"name": name, "args": json.dumps(args)}))
    await until(lambda: h.backend.result(call_id) is not None)
    return h.backend.result(call_id)


async def _answered(h):
    from tests.test_live_session import until

    await until(lambda: h.session.tools.pending is None or h.session.tools.pending.outcome is not None
                or h.session.tools.pending.decision.done())
    await asyncio.sleep(0.05)


@pytest.mark.parametrize("line", ["Yes, always", "نعم دائما", "sí, siempre", "d'accord, désormais", "ja, altijd"])
def test_yes_always_makes_voxling_ask_itself_and_a_yes_to_that_gives_the_permission(line):
    from tests.test_live_session import say_line, until
    from voxling.brain.live import app_voice

    async def main():
        made: list[int] = []
        h = _live(made=made)
        await h.session.start()
        out = await _skill_call(h, "s1", count=5)
        assert "needs_confirmation" in out, out
        assert "always" not in json.dumps(out).lower(), "the voice is not told to offer it"
        await say_line(h, line)
        own, pc = await _own_question(h)
        assert own["detail"] == standing.IMAGES.stops and not standing.offered(own), "its card has no third button"
        assert h.s.standing == {} and made == [], "their first answer gave nothing yet"
        spoken, whole = app_voice.words(own, standing.GRANT_KIND)
        assert whole and standing.IMAGES.stops.rstrip(".") in spoken[-1][1], "said in the app's own words, whole"
        await say_line(h, "yes")  # (heard once the app has said its question)
        await until(lambda: standing.granted(h.s, standing.IMAGES, "voxling"))
        assert standing.listed(h.s)[0].how == "voice"
        await until(lambda: made == [5])
        await _answered(h)
        out = await _skill_call(h, "s2", count=2)
        assert out.get("ok") is True and "needs_confirmation" not in out, "the next one runs without a question"
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("line", ["no", "Always.", "what does that mean?"])
def test_anything_but_a_yes_to_voxlings_own_question_gives_nothing(line):
    """The step they said yes to still runs; only the standing permission is not given. (A line that is no answer
    leaves the question up until it runs out; here the card is then answered with No.)"""
    from tests.test_live_session import say_line, until

    async def main():
        made: list[int] = []
        h = _live(made=made)
        await h.session.start()
        await _skill_call(h, "s1", count=5)
        await say_line(h, "yes, always")
        _own, pc = await _own_question(h)
        await say_line(h, line)
        await asyncio.sleep(0.15)
        if not pc.decision.done():
            assert h.s.standing == {} and made == [], "no answer: nothing is given, and it still waits"
            h.ev.click(False)
        await until(lambda: made == [5])
        await _answered(h)
        assert h.s.standing == {}
        out = await _skill_call(h, "s2", count=2)
        assert "needs_confirmation" in out, "and the next one asks again"
        await h.session.stop()

    run(main())


def test_the_model_cannot_answer_voxlings_own_question():
    from tests.test_live_session import call_tool, say_line

    async def main():
        made: list[int] = []
        h = _live(made=made)
        await h.session.start()
        await _skill_call(h, "s1", count=5)
        await say_line(h, "yes, always")
        _own, pc = await _own_question(h)
        await call_tool(h, "confirm", call_id="k1", id=pc.id, approved=True)
        await asyncio.sleep(0.1)
        assert h.s.standing == {} and not (pc.decision.done() and pc.decision.result()), "the model's yes is no yes here"
        h.ev.click(False)
        await _answered(h)
        assert h.s.standing == {}
        await h.session.stop()

    run(main())


def test_always_alone_answers_nothing_and_never_the_models_own_question():
    """Review finding 2: the image card is up, the voice asks something else ("How often should I use metric
    units?"), and the user says "Always." That gave the standing permission. Now the word alone is no answer."""
    from tests.test_live_session import say_line
    from voxling.brain.live.base import LiveEvent

    async def main():
        made: list[int] = []
        h = _live(made=made)
        await h.session.start()
        await _skill_call(h, "s1", count=5)
        card = h.session.tools.pending
        h.backend.push(LiveEvent("transcript_out", text="How often should I use metric units?"))
        await asyncio.sleep(0.05)
        for line in ("Always.", "دايماً", "Toujours."):
            await say_line(h, line)
            await asyncio.sleep(0.1)
            assert h.session.tools.pending is card and not card.decision.done(), "the card still waits for its answer"
            assert made == [] and h.s.standing == {} and len(h.ev.confirms) == 1
        await h.session.stop()

    run(main())


def test_a_line_begun_before_the_card_came_up_asks_for_no_permission():
    """Review finding 4: a line written out more than three seconds after the question counted as said after it,
    even when the user had begun it before. For "always" the start of the speech must be heard after the card."""
    from tests.test_live_session import say_line, until
    from voxling.brain.live.tools import ALWAYS_BUTTON, LATE_LINE_S

    async def main():
        made: list[int] = []
        h = _live(made=made)
        await h.session.start()
        h.session._speech_at = h.session._quiet_at = h.clock()  # they begin to speak ...
        h.clock.advance(1.0)
        await _skill_call(h, "s1", count=5)  # ... and then the card comes up
        pc = h.session.tools.pending
        assert h.session._speech_at < pc.raised_at
        h.clock.advance(LATE_LINE_S + 1.0)  # their words are written out late
        assert h.session.tools._said_since(pc, "yes, always")[1] == "after", "(the plain rule takes such a line)"
        await say_line(h, "yes, always", at_once=True)
        await until(lambda: made == [5])  # a yes for this once, as a plain yes would be
        await _answered(h)
        assert h.s.standing == {} and all(c.get("kind") != standing.GRANT_KIND for c in h.ev.confirms)
        assert _told(h, ALWAYS_BUTTON), "and they hear that the button is the way"
        out = await _skill_call(h, "s2", count=2)
        assert "needs_confirmation" in out
        await h.session.stop()

    run(main())


def test_the_button_on_the_card_gives_it_in_a_conversation():
    from tests.test_live_session import until

    async def main():
        h = _live()
        await h.session.start()
        out = await _skill_call(h, "s1", count=5)
        assert "needs_confirmation" in out
        request = h.ev.confirms[-1]
        assert standing.offered(request), "the card shows Always allow"
        standing.accept(request, "button")  # what the controller does when the button is pressed
        h.ev.click(True)
        await until(lambda: standing.granted(h.s, standing.IMAGES, "voxling"))
        assert standing.listed(h.s)[0].how == "button"
        await h.session.stop()

    run(main())


def test_a_plain_yes_in_a_conversation_gives_nothing():
    from tests.test_live_session import say_line

    async def main():
        h = _live()
        await h.session.start()
        await _skill_call(h, "s1", count=5)
        await say_line(h, "Yes, go ahead")
        await _answered(h)
        assert h.s.standing == {}
        await h.session.stop()

    run(main())


def test_voxlings_own_voice_saying_always_never_counts():
    """The microphone hears the speaker. Words Voxling's own voice said around a question are never taken as the
    user's "always": the line is a yes at most, by the rules a plain yes has."""
    from tests.test_live_session import say_line
    from voxling.brain.live.base import LiveEvent

    async def main():
        h = _live()
        await h.session.start()
        await _skill_call(h, "s1", count=5)
        h.backend.push(LiveEvent("transcript_out", text="Shall I make them? You can say always allow this."))
        await asyncio.sleep(0.05)
        assert h.session.tools._voice_said_always(h.session.tools.pending)
        await say_line(h, "always allow this")
        await _answered(h)
        assert h.s.standing == {}, "no standing permission from words the voice itself said"
        assert all(c.get("kind") != standing.GRANT_KIND for c in h.ev.confirms), "and no question about one"
        await h.session.stop()

    run(main())


def test_an_always_that_may_have_been_said_before_the_question_is_not_taken():
    async def main():
        h = _live()
        await h.session.start()
        await _skill_call(h, "s1", count=5)
        tools = h.session.tools
        pc = tools.pending
        for when in ("before", "unknown"):
            tools._said_always(pc, False, when)
            assert pc.always is False and standing.taken(pc.request["standing"]) == ""
        await h.session.stop()

    run(main())


def test_the_model_cannot_grant_it_through_its_tools():
    from tests.test_live_session import call_tool

    async def main():
        h = _live()
        await h.session.start()
        out = await _skill_call(h, "s1", count=5)
        cid = out["needs_confirmation"]["id"]
        out = await call_tool(h, "confirm", call_id="k1", id=cid, approved=True, always=True, standing="always")
        await asyncio.sleep(0.05)
        assert h.s.standing == {}, "whatever the model writes into confirm, nothing is granted"
        pc = h.session.tools.pending
        assert pc is None or not pc.always
        await h.session.stop()

    run(main())


SENSITIVE_SAID = [("Okay, okay, stop asking.", "no"), ("Ok, don't ask me again.", "no"), ("طيب لا تسألني", "no"),
                  ("Always confirm.", "no"), ("yes, always", "no"), ("always allow this", "no"),
                  ("Always.", "waits"), ("Toujours.", "waits")]


@pytest.mark.parametrize("line,then", SENSITIVE_SAID, ids=[x[0] for x in SENSITIVE_SAID])
def test_a_sensitive_step_never_runs_on_a_line_that_was_no_yes_before(line, then):
    """Review finding 1 (high): with a send question up, these lines ran the step. Each is again what it was before
    there was "always": a no, a change (nothing runs), or no answer (the question stays)."""
    from tests.test_live_session import say_line
    from voxling.brain.live.tools import ALWAYS_NEVER

    async def main():
        sent: list[int] = []
        h = _live(sent=sent)
        await h.session.start()
        out = await _skill_call(h, "s1", name="mail.send")
        assert "needs_confirmation" in out and not standing.offered(h.ev.confirms[-1]), "no Always allow button on it"
        pc = h.session.tools.pending
        await say_line(h, line)
        await asyncio.sleep(0.2)
        assert sent == [], f"{line!r} must not send"
        if then == "waits":
            assert h.session.tools.pending is pc and not pc.decision.done(), "no answer: the question stays up"
        else:
            assert pc.decision.done() and pc.decision.result() is False
        assert _told(h, ALWAYS_NEVER) == (line in ("yes, always", "always allow this")), \
            "who asked for always hears that this step asks every time"
        assert h.s.standing == {} and len(h.ev.confirms) == 1
        await h.session.stop()

    run(main())


def test_a_plain_yes_still_sends_and_the_next_one_asks_again():
    from tests.test_live_session import say_line, until

    async def main():
        sent: list[int] = []
        h = _live(sent=sent)
        await h.session.start()
        await _skill_call(h, "s1", name="mail.send")
        await say_line(h, "yes")
        await until(lambda: sent == [1])
        await _answered(h)
        out = await _skill_call(h, "s2", name="mail.send")
        assert "needs_confirmation" in out
        await h.session.stop()

    run(main())


def test_yes_always_to_a_step_on_the_screen_clicks_nothing():
    from tests.test_live_session import call_tool, say_line, until
    from voxling.brain.live.tools import ALWAYS_NEVER

    async def main():
        h = _live()
        await h.session.start()
        out = await call_tool(h, "act", call_id="a1", lines=['click @"Send button"'])
        assert "needs_confirmation" in out
        assert "standing" not in h.ev.confirms[-1] and not standing.offered(h.ev.confirms[-1])
        pc = h.session.tools.pending
        await say_line(h, "yes, always")
        await until(lambda: pc.decision.done())
        await asyncio.sleep(0.1)
        assert pc.decision.result() is False and not h.els.acts, "as before: a change, so nothing is clicked"
        assert _told(h, ALWAYS_NEVER) and h.s.standing == {}
        await h.session.stop()

    run(main())


def test_a_yes_with_always_words_to_a_sensitive_question_only_adds_a_note():
    """Where the plain reading is already a clear yes, "always" adds one sentence and nothing else."""
    from voxling.brain.live.tools import ALWAYS_ONCE

    async def main():
        h = _live()
        await h.session.start()
        await _skill_call(h, "s1", name="mail.send")
        tools = h.session.tools
        pc = tools.pending
        tools._said_always(pc, False, "after")
        assert pc.always is True, "passed on to the runner, which says once that this kind asks every time"
        assert standing.taken(pc.request["standing"]) == "asked"
        await h.session.stop()
        h = _live()
        await h.session.start()
        from tests.test_live_session import call_tool, until

        await call_tool(h, "act", call_id="a1", lines=['click @"Send button"'])
        tools = h.session.tools
        tools._said_always(tools.pending, False, "after")
        await until(lambda: _told(h, ALWAYS_ONCE))
        assert tools.pending.always is False
        await h.session.stop()

    run(main())


def test_the_job_worker_looks_ahead_at_a_replys_steps():
    from voxling.brain.live import job_worker

    source = inspect.getsource(job_worker.JobWorker)
    assert "self.foresee" in source and "asyncio.to_thread(self.foresee, ahead)" in source


# =========================================================================== 5. the controller

def test_the_controller_takes_the_button_for_the_open_question_only():
    from tests.test_audit2_controller import make_controller

    async def main():
        c, rec = make_controller()

        async def ask(part):
            task = asyncio.ensure_future(c._confirm({"kind": "network", "title": "Make 5 images", "detail": "",
                                                     "standing": part}))
            await asyncio.sleep(0.01)
            return task, rec.confirms[-1]["id"]

        part = standing.offer(standing.IMAGES, "voxling")
        task, cid = await ask(part)
        c.on_confirm_always("c-999")  # no such question
        c.on_confirm_always(cid)
        c.on_confirm_answered(cid, True)
        assert await task is True and standing.taken(part) == "button"
        c.on_confirm_always(cid)  # the question is closed: nothing to take
        assert standing.taken(part) == ""

        part = standing.offer(standing.SEND, "voxling")
        task, cid = await ask(part)
        c.on_confirm_always(cid)
        c.on_confirm_answered(cid, True)
        assert await task is True and standing.taken(part) == "", "a question that offers nothing takes nothing"

        saved, changed = [], []
        c._save_settings_quietly = lambda: saved.append(1)
        c.bridge.standingChanged.connect(lambda: changed.append(1))
        from voxling.controller import _Events

        _Events(c).standing_changed()
        assert saved == [1] and changed == [1]

    run(main())


# =========================================================================== 6. on the screen (off screen)

@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
    if app.platformName() != "offscreen":
        pytest.skip("only on Qt's offscreen platform")
    from voxling.ui import i18n

    i18n.set_language("en")
    yield app
    i18n.set_language("en")


def _pill(request: dict, now=None):
    from voxling.ui import theme
    from voxling.ui.overlay_pill import ConfirmPill

    now = now if now is not None else [10_000.0]
    pill = ConfirmPill(theme.palette("light"), lambda: now[0])
    pill.headless, pill.animate = True, False
    pill.present({"id": "c-1", "timeout_s": 30, **request}, now[0])
    return pill, now


def _offered() -> dict:
    return {"kind": "network", "title": "Generate 5 images with Voxling", "detail": "They use this month's allowance.",
            "standing": standing.offer(standing.IMAGES, "voxling")}


def _painted(pill) -> bool:
    from PySide6.QtGui import QColor, QImage, QPainter

    image = QImage(pill.width(), pill.height(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(0, 0, 0, 0))
    p = QPainter(image)
    pill.paint(p)
    p.end()
    rect = pill.button_rect("always").toRect()
    return any(image.pixelColor(x, rect.center().y()).alpha() > 0 for x in range(rect.left(), rect.right(), 3))


@pytest.mark.parametrize("lang", ["en", "ar", "es", "fr", "nl"])
def test_the_card_has_an_always_allow_button_only_when_offered(qapp, lang):
    from voxling.ui import i18n
    from voxling.ui.overlay_pill import always_text

    i18n.set_language(lang)
    pill, now = _pill(_offered())
    assert pill.offers_always and pill.buttons() == ("cancel", "always", "primary")
    cancel, always, primary = (pill.button_rect(n) for n in pill.buttons())
    assert always.width() > 40 and always.height() == primary.height()
    for a, b in ((cancel, always), (always, primary), (cancel, primary)):
        assert not a.intersects(b), "the buttons do not overlap"
    for rect in (cancel, always, primary):
        assert pill.pill_rect().contains(rect), "and they are inside the card"
    if i18n.is_rtl():
        assert primary.x() < always.x() < cancel.x(), "right to left: the same row, mirrored"
    else:
        assert cancel.x() < always.x() < primary.x()
    assert pill._always_block is not None and pill._always_block.width > 0 and always_text()
    if lang != "en":
        assert always_text() != standing.BUTTON, f"the button is translated into {lang}"
    assert _painted(pill), "it is drawn"

    plain, _ = _pill({"kind": "send", "title": "Send the email", "detail": "This sends an email.",
                      "standing": standing.offer(standing.SEND, "voxling")})
    assert not plain.offers_always and plain.buttons() == ("cancel", "primary")
    assert plain.button_rect("always").isNull(), "a sensitive question has no such button"
    assert plain.width() < pill.width()
    screen_step, _ = _pill({"kind": "risk", "title": 'Click "Send"', "detail": ""})
    assert not screen_step.offers_always


@pytest.mark.parametrize("lang", ["en", "ar", "es", "fr", "nl"])
def test_voxlings_own_question_has_two_buttons_and_always_allow_is_its_yes(qapp, lang):
    from voxling.brain.live import app_voice
    from voxling.ui import i18n
    from voxling.ui.i18n import tr
    from voxling.ui.overlay_pill import ALLOW_TEXT, primary_text

    i18n.set_language(lang)
    request = standing.grant_question(standing.IMAGES)
    assert app_voice.guarded_kind(request) == standing.GRANT_KIND, "the app says it itself; the model never asks it"
    pill, _now = _pill(request)
    assert not pill.offers_always and pill.buttons() == ("cancel", "primary"), "no third button on this card"
    assert primary_text(standing.GRANT_KIND) == tr(standing.BUTTON) != tr(ALLOW_TEXT)
    assert tr(standing.GRANT_TITLE) and (lang == "en" or tr(standing.GRANT_TITLE) != standing.GRANT_TITLE)
    assert pill.pill_rect().contains(pill.button_rect("primary")) and pill.pill_rect().contains(pill.button_rect("cancel"))
    for sentence in (standing.UNKNOWN_ALLOWANCE, standing.STARTED_STANDING, standing.STARTED_REQUEST):
        assert lang == "en" or tr(sentence) != sentence, f"translated into {lang}"


def test_the_always_allow_button_answers_yes_and_says_always(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from voxling.ui.overlay_pill import ARM_MS

    pill, now = _pill(_offered())
    events: list = []
    pill.always.connect(lambda cid: events.append(("always", cid)))
    pill.answered.connect(lambda cid, ok: events.append(("answered", cid, ok)))

    def click(name):
        QTest.mouseClick(pill, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         pill.button_rect(name).center().toPoint())

    click("always")
    assert events == [], "a click that was on its way elsewhere allows nothing"
    now[0] += ARM_MS + 1
    click("always")
    assert events == [("always", "c-1"), ("answered", "c-1", True)], "always first, then the yes"
    click("always")
    click("primary")
    assert len(events) == 2, "one answer per question"

    plain, now = _pill({"kind": "send", "title": "Send the email", "detail": ""})
    now[0] += ARM_MS + 1
    got: list = []
    plain.always.connect(lambda cid: got.append(cid))
    plain.answered.connect(lambda cid, ok: got.append((cid, ok)))
    plain._answer("always")
    assert got == [], "where it is not offered, nothing can press it"


def test_the_keyboard_reaches_the_always_allow_button(qapp):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    from voxling.ui.overlay_pill import ARM_MS

    pill, now = _pill(_offered())
    now[0] += ARM_MS + 1
    seen: list = []
    pill.always.connect(lambda cid: seen.append(cid))

    def key(k):
        QApplication.sendEvent(pill, QKeyEvent(QEvent.Type.KeyPress, k, Qt.KeyboardModifier.NoModifier))

    order = []
    for _ in range(3):
        key(Qt.Key.Key_Tab)
        order.append(pill.focus_button)
    assert sorted(order) == ["always", "cancel", "primary"]
    while pill.focus_button != "always":
        key(Qt.Key.Key_Tab)
    key(Qt.Key.Key_Return)
    assert seen == ["c-1"]


def test_the_overlay_sends_always_before_the_yes(qapp):
    from voxling.ui import overlay

    source = inspect.getsource(overlay)
    assert "self._pill.always.connect(self._on_pill_always)" in source
    assert source.index("self._pill.always.connect") < source.index("self._pill.answered.connect(self._on_pill_answered)")
    assert "bridge.confirmAlways.emit(confirm_id)" in source


def _ctx(**settings):
    from tests.test_ui_shell import MemSecrets
    from voxling.ui.bridge import AppContext, Bridge

    s = Settings(theme="light", onboarded=True, disclosure_accepted=True)
    for k, v in settings.items():
        setattr(s, k, v)
    return AppContext(settings=s, secrets=MemSecrets(), bridge=Bridge(), register_window=lambda hwnd: None)


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_settings_lists_what_is_done_without_asking_and_removes_it(qapp, lang):
    from voxling.ui import i18n
    from voxling.ui.i18n import tr
    from voxling.ui.settings import SettingsWindow

    i18n.set_language(lang)
    ctx = _ctx()
    saved: list = []
    ctx.bridge.settingsSaved.connect(lambda: saved.append(1))
    w = SettingsWindow(ctx)
    try:
        w.open_page("safety")
        rows, intro = w.standing_rows, w.standing_intro.description_label
        assert set(rows) == {"images", "video_summary"}, "one row for each kind that can be allowed, and no other"
        assert all(row.isHidden() for row in rows.values()) and w.standing_clear_row.isHidden()
        nothing = intro.text()
        assert nothing and not intro.isHidden()

        standing.grant(ctx.settings, standing.IMAGES, "voxling", "button", today=date(2026, 12, 30))
        standing.grant(ctx.settings, standing.VIDEO, "voxling", "voice", today=date(2026, 12, 30))
        ctx.bridge.standingChanged.emit()  # granted in a conversation: the open window shows it
        assert not rows["images"].isHidden() and not rows["video_summary"].isHidden()
        assert not w.standing_clear_row.isHidden() and intro.text() != nothing
        assert rows["images"].title_label.text() == tr(standing.IMAGES.name)
        said = rows["images"].description_label.text()
        assert "2026" in said and str(standing.IMAGES.most) in said
        if lang == "ar":
            assert w.layoutDirection().name == "RightToLeft" or qapp.layoutDirection().name == "RightToLeft"
            assert rows["images"].title_label.text() != standing.IMAGES.name, "translated"
        assert w.standing_buttons["images"].accessibleName()

        w.standing_buttons["images"].click()
        assert not standing.granted(ctx.settings, standing.IMAGES, "voxling") and saved == [1]
        assert rows["images"].isHidden() and not rows["video_summary"].isHidden()

        w.standing_clear.click()
        assert ctx.settings.standing == {} and len(saved) == 2
        assert all(row.isHidden() for row in rows.values()) and w.standing_clear_row.isHidden()
        assert intro.text() == nothing
        w.standing_clear.click()
        assert len(saved) == 2, "nothing left to take away, nothing saved"
        # The Allow everything warnings stand as they were.
        assert w.allow_all_row is not None and not w.allow_all.isChecked() and w.allow_all_notice.isHidden()
    finally:
        w.close()


def test_the_receipt_view_says_done_without_asking_on_your_permission(qapp):
    from voxling.core import allow_all
    from voxling.ui.i18n import tr
    from voxling.ui.receipt_view import ReceiptView

    view = ReceiptView()
    view.set_receipt({"changed": [{"text": "Generate 2 images", "checked": True, "undo": False, "standing": "always"},
                                  {"text": "Generate 1 image", "checked": True, "undo": False, "standing": "request"},
                                  {"text": "Set the volume to 40%.", "checked": True, "undo": True}],
                      "allowed": [{"text": "Summarize a video", "standing": "always"}],
                      "not_done": [], "would": [], "where": [], "undo": "none"})
    texts = view.texts()
    assert sum(tr(standing.RAN_STANDING) in t for t in texts) == 2, "one changed step, and the summary under it"
    assert sum(tr(standing.RAN_REQUEST) in t for t in texts) == 1
    assert "Summarize a video" in texts and not any(tr(allow_all.UNASKED) in t for t in texts)
    view.set_receipt({"changed": [], "allowed": [{"text": "Summarize a video", "standing": "always"}],
                      "not_done": [], "would": [], "where": [], "undo": "none"})
    assert not view.isHidden() and "Summarize a video" in view.texts(), "a receipt with only such a step is shown"
    from voxling.ui.history import receipts_from_rows

    rows = [{"kind": "receipt", "changed": [{"text": "Generate 2 images", "standing": "always"}], "id": "r1"}]
    assert receipts_from_rows(rows)[0]["changed"][0]["standing"] == "always", "History keeps the mark with the run"


# --------------------------------------------------------------------------- the second review (30 Dec 2026)
# Five points around Voxling's own question, each shown on the code before the fix.

LANGS = ("en", "ar", "es", "fr", "nl")


def _spans(text: str):
    words = text.split()
    for i in range(len(words)):
        for j in range(i + 1, len(words) + 1):
            yield " ".join(words[i:j])


@pytest.mark.parametrize("lang", LANGS)
def test_nothing_the_app_says_for_its_own_question_is_a_yes(lang):
    """A. Every sentence the app's voice says for this question, whole and in every part of it, in five languages:
    the microphone hears the speaker, and none of it may be written out as the user's yes. (Before: "You can change
    this in Settings, under Safety." held "you can", a yes.)"""
    from voxling.brain.live import app_voice
    from voxling.ui import i18n
    from voxling.ui.i18n import tr

    i18n.set_language(lang)
    try:
        said = [tr(app_voice.LEAD), tr(app_voice.TAIL)]
        for kind in standing.ALLOWABLE:
            request = standing.grant_question(kind)
            lines, whole = app_voice.words(request, standing.GRANT_KIND)
            assert whole, "it is short enough to be said whole, so a spoken yes can count"
            assert tr(kind.stops) != kind.stops or lang == "en", "translated"
            said += [tr(kind.stops), *(f"{facts} {tail}" for _lang, facts, tail in lines)]
            standing.drop(request["standing"])
    finally:
        i18n.set_language("en")
    for sentence in said:
        for part in _spans(sentence):
            for fresh in (True, False):
                assert answer_kind(part, "", fresh=fresh) != YES, (lang, part)
                assert always_answer(part, "", fresh=fresh, offered=True)[0] != YES, (lang, part)


@pytest.mark.parametrize("line", [
    "OK, in settings", "sure, in settings", "ok, safety", "okay, you can change this", "yes, change this",
    "ok, then safety", "You can change this in Settings, under Safety.", "To change this later: Settings, then Safety.",
    "From now on Voxling makes images without asking first."])
def test_words_of_the_question_do_not_make_a_yes_to_it(line):
    """A. A yes-word beside words of the app's own sentence stored the permission ("OK, in settings"), and so did the
    old sentence itself. Voxling's own question is judged as an empty one: only a yes on its own answers it."""
    from tests.test_live_session import say_line

    async def main():
        made: list[int] = []
        h = _live(made=made)
        await h.session.start()
        await _skill_call(h, "s1", count=5)
        await say_line(h, "yes, always")
        _own, pc = await _own_question(h)
        await say_line(h, line)
        await asyncio.sleep(0.15)
        assert h.s.standing == {}, line
        assert not (pc.decision.done() and pc.decision.result()), "no yes was taken"
        if not pc.decision.done():
            h.ev.click(False)
        await _answered(h)
        assert h.s.standing == {} and made == [5], "nothing is given, and the step they said yes to runs"
        await h.session.stop()

    run(main())


def test_the_question_counts_as_said_only_when_shall_i_has_played():
    """A. ``said_at`` was set when the facts had played, while "Shall I?" was still playing: a start of speech in
    that half second counted as begun after the question."""
    from tests.test_asks_first import SOUND, AppVoiceFake, _forward
    from tests.test_live_session import say_line, until

    async def main():
        h = _live()
        voice = h.deps.app_voice = AppVoiceFake()  # one second for the facts, half a second for "Shall I?"
        await h.session.start()
        await _skill_call(h, "s1", count=5)
        await say_line(h, "yes, always")
        _own, pc = await _own_question(h)
        await until(lambda: voice.said and h.speaker.played.count(SOUND + SOUND[:24_000]) >= 1)
        await asyncio.sleep(0.12)
        _forward(h, 1.2)  # the facts are over, "Shall I?" is being said
        await asyncio.sleep(0.2)
        assert pc.said_at is None, "not said yet: its closing question still plays"
        _forward(h, 0.4)
        await until(lambda: pc.said_at is not None)
        h.ev.click(False)
        await _answered(h)
        await h.session.stop()

    run(main())


def test_a_line_begun_before_the_second_question_gives_nothing_however_late_it_is_written():
    """B. A line the user began before the app said its question granted when it was written out more than 3 s
    after it. For a standing permission a start of speech must be heard after the question; else only the button."""
    from tests.test_live_session import say_line, until
    from voxling.brain.live.tools import LATE_LINE_S

    async def main():
        made: list[int] = []
        h = _live(made=made)
        await h.session.start()
        await _skill_call(h, "s1", count=5)
        await say_line(h, "yes, always")
        _own, pc = await _own_question(h)
        await until(lambda: pc.said_at is not None)
        h.session._speech_at = h.session._quiet_at = pc.said_at - 1.0  # they began a second before it was said
        h.clock.advance(LATE_LINE_S + 1.0)
        await say_line(h, "yes", at_once=True)
        await asyncio.sleep(0.2)
        assert h.s.standing == {} and not (pc.decision.done() and pc.decision.result()), "that yes was to something else"
        if not pc.decision.done():
            h.ev.click(True)  # the button still gives it
        await until(lambda: standing.granted(h.s, standing.IMAGES, "voxling"))
        await h.session.stop()

    run(main())


def test_without_a_voice_the_user_is_told_the_buttons_own_name_and_the_button_is_what_is_stored():
    """C. With no voice on the PC the user was told to "press Allow" on a card whose buttons are "Not now" and
    "Always allow". And a permission given with that button was stored as given by voice."""
    from tests.test_live_session import say_line, until
    from voxling.brain.live import app_voice

    async def main():
        h = _live()
        h.deps.app_voice = None
        await h.session.start()
        await _skill_call(h, "s1", count=5)
        await say_line(h, "yes, always")
        _own, pc = await _own_question(h)
        await until(lambda: _told(h, app_voice.PRESS_ALWAYS))
        assert not _told(h, app_voice.PRESS_ALLOW) and pc.click_only
        await say_line(h, "yes", at_once=True)
        await asyncio.sleep(0.15)
        assert h.s.standing == {} and not pc.decision.done(), "no spoken answer counts for it"
        h.ev.click(True)
        await until(lambda: standing.granted(h.s, standing.IMAGES, "voxling"))
        assert standing.listed(h.s)[0].how == "button"
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("lang", LANGS)
def test_the_sentence_for_a_card_only_a_click_answers_names_its_button(lang):
    """C. In every language the sentence names the button the card really has."""
    from voxling.brain.live import app_voice
    from voxling.ui import i18n
    from voxling.ui.i18n import tr
    from voxling.ui.overlay_pill import primary_text

    i18n.set_language(lang)
    try:
        assert app_voice.press_sentence(standing.GRANT_KIND) == app_voice.PRESS_ALWAYS
        assert app_voice.press_sentence("command") == app_voice.PRESS_ALLOW
        assert primary_text(standing.GRANT_KIND) == tr(standing.BUTTON)
        assert tr(standing.BUTTON) in tr(app_voice.PRESS_ALWAYS), "the card's own word for its yes"
        long_card = dict(standing.grant_question(standing.IMAGES), cut=True)
        lines, whole = app_voice.words(long_card, standing.GRANT_KIND)
        assert not whole and lines[0][2] == tr(app_voice.PRESS_ALWAYS), "also when the card is too long to read out"
        standing.drop(long_card["standing"])
    finally:
        i18n.set_language("en")


@pytest.mark.parametrize("data", [
    {"plan": "Plus"}, {"plan": "Plus", "used_percent": None}, {"plan": "Plus", "used_percent": "lots"},
    {"plan": "Plus", "used_percent": "20"}, {"plan": "Plus", "used_percent": float("nan")},
    {"plan": "Plus", "used_percent": float("inf")}, {"plan": "Plus", "used_percent": -5},
    {"plan": "Plus", "used_percent": True}, {"plan": "Plus", "used_percent": 20, "active": False}])
def test_a_status_without_a_usable_number_or_an_inactive_plan_is_unknown_and_asks(data):
    """D. A status with no usable ``used_percent`` counted as 0 % used, and an inactive plan ran too."""
    from voxling.core.subscription import FixedSource, SubscriptionStatus, use_source

    status = SubscriptionStatus.from_json(data)
    use_source(FixedSource(status)).remember(KEY, status)
    assert standing.allowance(Keys()) == "unknown", data
    r, s = make(secrets=Keys())
    standing.grant(s, standing.IMAGES, "voxling", "button")
    _out, ask = call(r, args={"count": 2})
    assert len(ask.requests) == 1 and standing.UNKNOWN_ALLOWANCE in str(ask.requests[0]["detail"]), "it asks"


@pytest.mark.parametrize("used, state", [(0, "ok"), (20, "ok"), (20.5, "ok"), (95, "nearly"), (100, "nearly")])
def test_a_status_with_a_real_number_is_read_as_before(used, state):
    from voxling.core.subscription import FixedSource, SubscriptionStatus, use_source

    status = SubscriptionStatus.from_json({"plan": "Plus", "used_percent": used})
    use_source(FixedSource(status)).remember(KEY, status)
    assert status.used_known and standing.allowance(Keys()) == state


def test_yes_always_in_private_mode_is_a_yes_for_this_once_with_the_true_reason(monkeypatch):
    """E. "Yes, always" to an image question that offers no button ran nothing, and the voice said "Nothing can set
    that here". The kind is harmless and the user said yes: it runs this once, and they hear why it asked."""
    from tests.test_live_session import say_line, until
    from voxling.brain.live.tools import ALWAYS_NEVER
    from voxling.core import private

    async def main():
        made: list[int] = []
        h = _live(made=made)
        monkeypatch.setattr(private, "active", lambda: True)
        await h.session.start()
        await _skill_call(h, "s1", count=5)
        pc = h.session.tools.pending
        assert not standing.offered(pc.request) and standing.allowable(pc.request)
        await say_line(h, "yes, always")
        await until(lambda: made == [5])
        await until(lambda: _told(h, standing.PRIVATE_ONCE))
        assert not _told(h, ALWAYS_NEVER) and h.s.standing == {}
        assert not any(c.get("kind") == standing.GRANT_KIND for c in h.ev.confirms), "and no second question"
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("used, note", [(0.2, standing.LARGE), (0.97, standing.NEARLY)])
def test_yes_always_to_a_question_asked_for_this_one_time_runs_it_and_says_why(used, note):
    """E. Allowed for good already, and asked because of a bound or the month's allowance: "yes, always" is a yes
    for this once, with the reason the card gave."""
    from tests.test_live_session import say_line, until

    async def main():
        made: list[int] = []
        h = _live(made=made, secrets=Keys())
        subscriber(used)
        standing.grant(h.s, standing.IMAGES, "voxling", "button")
        await h.session.start()
        count = standing.IMAGES.most + 1 if note == standing.LARGE else 2
        out = await _skill_call(h, "s1", count=count)
        assert "needs_confirmation" in out, out
        pc = h.session.tools.pending
        assert not standing.offered(pc.request) and note in str(pc.request["detail"])
        await say_line(h, "yes, always")
        await until(lambda: made == [count])
        await until(lambda: _told(h, note))
        assert not any(c.get("kind") == standing.GRANT_KIND for c in h.ev.confirms)
        await h.session.stop()

    run(main())


def test_yes_always_to_a_sensitive_question_still_runs_nothing_and_the_reason_is_true():
    """E. Sending asks every time: there the sentence is true, and it is the only place it is said."""
    from tests.test_live_session import say_line, until
    from voxling.brain.live.tools import ALWAYS_NEVER

    async def main():
        sent: list = []
        h = _live(sent=sent)
        await h.session.start()
        await _skill_call(h, "s1", name="mail.send")
        assert not standing.allowable(h.ev.confirms[-1]) and not standing.offered(h.ev.confirms[-1])
        await say_line(h, "yes, always")
        await until(lambda: _told(h, ALWAYS_NEVER))
        assert sent == [] and "every time" in ALWAYS_NEVER and "Nothing can set that" not in ALWAYS_NEVER
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("line", [
    "ok, don't ask me again", "d'accord, ne me demande plus", "oui, ne me demande plus", "sí, no me preguntes más",
    "ja, vraag het niet meer", "نعم، لا تسألني مرة أخرى", "sure, stop asking", "yes, never ask me again"])
def test_dont_ask_me_again_never_asks_for_a_standing_permission_in_any_language(line):
    """French "d'accord, ne me demande plus" was a yes with "always" where English "ok, don't ask me again" was a
    no. In every language such a line is what the plain rules make of it, and never a wish for "always"."""
    for fresh in (True, False):
        answer, always = always_answer(line, Q, fresh=fresh, offered=True)
        assert always is False, line
        assert answer == answer_kind(line, Q, fresh=fresh), "the plain rules, nothing more"
    assert has_always(line), "still noticed when Voxling's own voice says it"


def test_dont_ask_me_again_in_french_starts_no_second_question_and_runs_nothing():
    from tests.test_live_session import say_line
    from voxling.brain.live.tools import ALWAYS_NEVER

    async def main():
        made: list[int] = []
        h = _live(made=made)
        await h.session.start()
        await _skill_call(h, "s1", count=5)
        await say_line(h, "d'accord, ne me demande plus")
        await _answered(h)
        await asyncio.sleep(0.1)
        assert not any(c.get("kind") == standing.GRANT_KIND for c in h.ev.confirms) and h.s.standing == {}
        assert made == [] and not _told(h, ALWAYS_NEVER), "a change by the plain rules, as in English it is a no"
        await h.session.stop()

    run(main())
