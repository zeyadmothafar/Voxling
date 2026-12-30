"""Standing permissions, "Always allow" (``voxling.core.standing``): which questions may be allowed for good and
which never, how the user grants one (the button, or their own "yes, always"), what bounds it, where it is kept and
how it is taken away, and that nothing but the user can grant it. Stand-ins only: no real window, skill, model,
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


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    return tmp_path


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

ALWAYS_LINES = {
    "en": ["yes, always", "Always.", "always allow this", "Yes, always allow this", "allow this always",
           "ok and don't ask me again", "yes, every time", "sure, from now on", "Yes and always", "please always allow it"],
    "ar": ["نعم دائما", "دايماً", "أيوه، دايماً", "نعم، ولا تسألني مرة أخرى", "اسمح دائماً", "موافق من الآن فصاعداً",
           "أيوه ومتسألنيش تاني", "تمام كل مرة", "اسمح بهذا دائما"],
    "es": ["sí, siempre", "siempre", "sí, y no me preguntes más", "vale, de ahora en adelante", "permítelo siempre",
           "sí, siempre para esto"],
    "fr": ["oui, toujours", "toujours", "oui, et ne me demande plus", "d'accord, désormais", "autorise toujours",
           "oui toujours pour ça"],
    "nl": ["ja, altijd", "altijd", "ja, en vraag het niet meer", "sta dit altijd toe", "prima, voortaan",
           "altijd toestaan"],
}


@pytest.mark.parametrize("lang,line", [(lang, line) for lang, lines in ALWAYS_LINES.items() for line in lines])
def test_yes_always_in_five_languages(lang, line):
    assert always_answer(line, Q) == (YES, True), f"{lang}: {line!r} is a yes that says always"
    assert has_always(line)


NOT_ALWAYS = [
    # a plain yes or no, with no "always" in it
    ("yes", YES), ("ok", YES), ("نعم", YES), ("no, never", NO), ("never", NO),
    # "always" beside something that is not a plain yes
    ("always ask me first", None), ("not always", NO), ("no siempre", NO), ("pas toujours", NO), ("niet altijd", NO),
    ("مش دايما", NO), ("always wait", NO), ("yes, but always show me first", "changed"),
    ("yes always send it to Bob", "changed"), ("always delete it", None), ("always this", None),
    # these need a yes of their own: alone they may be an annoyed no
    ("don't ask me again", NO), ("no me preguntes más", NO), ("vraag het niet meer", NO), ("لا تسألني مرة أخرى", NO),
    ("ne me demande plus", None), ("every time", None), ("from now on", None),
    # a question is no answer
    ("do you always ask?", None), ("always?", None),
]


@pytest.mark.parametrize("line,plain", NOT_ALWAYS, ids=[n[0] for n in NOT_ALWAYS])
def test_lines_that_give_no_standing_permission(line, plain):
    answer, always = always_answer(line, Q)
    assert always is False, f"{line!r} must not give a standing permission"
    assert answer == plain == answer_kind(line, Q), "and it is judged as it always was"


def test_a_long_line_never_says_always():
    line = "yes always and also please make sure that every single one of them has a blue sky and a red kite"
    assert always_answer(line, Q)[1] is False


# =========================================================================== 3. the runner: stand-ins

# The stand-ins have names of their own: the runner treats the real image skill's name in ways that are not the point here.
class Asker:
    """The user at the question. ``always``: they press "Always allow" (as the controller notes it), or say it."""

    def __init__(self, answer=True, always: str = ""):
        self.answer, self.always = answer, always
        self.requests: list[dict] = []

    async def __call__(self, request):
        self.requests.append(request)
        if self.always:
            standing.accept(request, self.always)
        return self.answer


def _skill(name: str, risk: Risk | None = None, *, risk_fn=None, read_only: bool = False) -> FunctionSkill:
    async def go(args, ctx):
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


def make(*skills, gate=None, **settings):
    s = Settings()
    for k, v in settings.items():
        setattr(s, k, v)
    skills = skills or (_skill("pictures.make", risk_fn=images_risk),
                        _skill("clips.summary", VIDEO_RISK, read_only=True))
    return SkillRunner(s, gate=gate, registry={sk.name: sk for sk in skills}), s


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
    for how in ("button", "voice"):
        new_request(r)
        ask = Asker(always=how)
        out, _ = call(r, "thing.do", ask=ask)
        request = ask.requests[0]
        assert request["standing"]["offer"] is False, "the card has no Always allow button"
        assert out["status"] == "done", "their answer was a yes for this once"
        assert out.get("tell_user") == standing.ONCE_ONLY and standing.ONCE_ONLY in out["summary"]
        assert s.standing == {} and not standing.listed(s), "nothing is stored"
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
    out, ask = call(r, args={"count": 5}, ask=Asker(always=how))
    assert out["status"] == "done" and out["tell_user"] == standing.IMAGES.stops
    assert standing.IMAGES.stops in out["summary"], "whoever tells the user how it ended says it once"
    assert [(g.kind.id, g.scopes, g.how) for g in standing.listed(s)] == [("images", ("voxling",), how)]
    assert load_settings().standing == s.standing, "it is saved"

    new_request(r)
    out, ask = call(r, args={"count": 3})
    assert out["status"] == "done" and ask.requests == [], "the next time it runs without asking"
    assert out["standing"] == "images" and "tell_user" not in out, "and the sentence is said only once"

    out, ask = call(r, "clips.summary", {"url": "https://example.com/v"})
    assert len(ask.requests) == 1 and ask.requests[0]["standing"]["kind"] == "video_summary", \
        "another kind still asks: a permission never widens by itself"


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
    out, ask = call(r, args={"count": standing.IMAGES.most + 1}, ask=Asker(always="voice"))
    assert out["status"] == "done" and "tell_user" not in out, "always said there changes nothing and needs no sentence"
    assert standing.listed(s)[0].scopes == ("voxling",)
    new_request(r)
    call(r, args={"count": 5})
    out, ask = call(r, args={"count": 4})
    assert len(ask.requests) == 1, "and so does a request that adds up to more than 8"


def test_a_subscriber_whose_allowance_is_nearly_used_up_is_asked(monkeypatch):
    r, s = make(_skill("pictures.make", risk_fn=images_risk),
                _skill("pictures.own", risk_fn=lambda a, c: images_risk(a, c, "key:example")))
    standing.grant(s, standing.IMAGES, "voxling", "button")
    standing.grant(s, standing.IMAGES, "key:example", "button")
    share = {"used": 0.5}
    monkeypatch.setattr("voxling.core.subscription.subscription",
                        lambda: SimpleNamespace(cached=lambda secrets: SimpleNamespace(used_share=share["used"])))
    _out, ask = call(r)
    assert ask.requests == []
    share["used"] = standing.NEARLY_USED
    new_request(r)
    _out, ask = call(r)
    assert len(ask.requests) == 1 and standing.NEARLY in str(ask.requests[0]["detail"])
    new_request(r)
    _out, ask = call(r, "pictures.own")
    assert ask.requests == [], "the user's own key at a provider has no Voxling allowance to protect"
    monkeypatch.setattr("voxling.core.subscription.subscription", lambda: (_ for _ in ()).throw(RuntimeError()))
    assert standing.nearly_used(None) is False, "not known: nothing is held back for it"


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
    out, ask = call(r, "clips.summary", {"url": "https://example.com/v"}, ask=Asker(always="voice"))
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


# ------------------------------------------------------------------ fewer questions in one request

def test_one_request_asks_once_per_kind():
    r, s = make()
    new_request(r, "make six pictures for my slides")
    out, ask = call(r, args={"count": 2})
    assert len(ask.requests) == 1
    out, ask = call(r, args={"count": 3})
    assert ask.requests == [] and out["standing"] == "request", "the yes covers the same kind in the same request"
    out, ask = call(r, args={"count": 3})
    assert ask.requests == []
    out, ask = call(r, args={"count": 1})
    assert len(ask.requests) == 1, "up to the same bound as a standing permission (8 in all)"
    _out, ask = call(r, "clips.summary", {"url": "https://example.com/v"})
    assert len(ask.requests) == 1, "another kind is another question"
    new_request(r, "and now two more pictures")
    _out, ask = call(r, args={"count": 2})
    assert len(ask.requests) == 1, "a yes lasts for its request only"
    assert s.standing == {}


def test_a_request_that_goes_on_keeps_its_yes():
    r, _s = make()
    new_request(r, "make five pictures of kites")
    call(r, args={"count": 2})
    r.drafts = r.drafts.goes_on("and one more of a red kite")
    _out, ask = call(r, args={"count": 1})
    assert ask.requests == [], "the same request, said in two lines"


def test_what_a_job_is_known_to_need_is_asked_once():
    r, _s = make()
    new_request(r, "five pictures and a summary of that video")
    n = r.foresee([("pictures.make", {"count": 5}), ("clips.summary", {"url": "https://example.com/v"}),
                   ("no.such_skill", {}), ("pictures.make", "not json {")])
    assert n == 2
    out, ask = call(r, args={"count": 5})
    assert len(ask.requests) == 1
    assert standing.VIDEO.name in str(ask.requests[0]["detail"]), "the one question names the summary too"
    out, ask = call(r, "clips.summary", {"url": "https://example.com/v"})
    assert ask.requests == [] and out["standing"] == "request", "and the yes covered it"
    _out, ask = call(r, "clips.summary", {"url": "https://example.com/w"})
    assert len(ask.requests) == 1, "one that was not named asks"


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
    call(r, args={"count": 2}, ask=Asker(always="voice"))
    assert [g.kind.id for g in standing.listed(s)] == ["images"], "the summary was a yes for this request only"


# ------------------------------------------------------------------ only the user grants

def test_a_made_up_token_or_field_grants_nothing():
    assert standing.offered({"standing": {"token": "0" * 32, "kind": "images", "offer": True}}) is False
    assert standing.accept({"standing": {"token": "0" * 32, "kind": "images", "offer": True}}, "button") is False
    assert standing.accept({"kind": "risk", "title": "Click Send"}, "voice") is False, "a screen step carries no offer"
    part = standing.offer(standing.IMAGES, "voxling")
    assert standing.accept({"standing": part}, "model") is False, "only the button and the user's own line"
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
    ledger.skill("pictures.make", "Generate 2 images", {"ok": False, "status": "declined", "error": "No."}, None,
                 standing=("always", "images"))
    ledger.skill("clips.summary", "Summarize a video", {"ok": True, "status": "done"}, None, read_only=True,
                 standing=("always", "video_summary"))
    receipt = build_receipt(ledger.entries)
    assert "standing" not in receipt["changed"][0]
    assert receipt["allowed"] == [{"text": "Summarize a video", "standing": "always"}] and has_content(receipt)
    assert "allowed" not in build_receipt(ledger.entries, practice=True)
    assert has_content({"allowed": [{"text": "Summarize a video", "standing": "always"}]})


# =========================================================================== 4. the conversation

def _live(**kw):
    from tests.test_live_session import make as make_live

    skills = {"pictures.make": _skill("pictures.make", risk_fn=images_risk),
              "mail.send": _skill("mail.send", Risk("confirm", "This sends an email.", "send"))}
    return make_live(skills=skills, **kw)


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


@pytest.mark.parametrize("line", ["Yes, always", "نعم دائما", "sí, siempre", "oui, toujours", "ja, altijd"])
def test_the_users_own_yes_always_gives_the_permission_in_a_conversation(line):
    from tests.test_live_session import say_line, until

    async def main():
        h = _live()
        await h.session.start()
        out = await _skill_call(h, "s1", count=5)
        assert "needs_confirmation" in out, out
        assert "always" not in json.dumps(out).lower(), "the voice is not told to offer it"
        await say_line(h, line)
        await until(lambda: standing.granted(h.s, standing.IMAGES, "voxling"))
        assert standing.listed(h.s)[0].how == "voice"
        await until(lambda: any(standing.IMAGES.stops in t for t in h.backend.texts)
                    or any(standing.IMAGES.stops in str(n[1]) for n in h.ev.notices))
        await _answered(h)
        out = await _skill_call(h, "s2", count=2)
        assert out.get("ok") is True and "needs_confirmation" not in out, "the next one runs without a question"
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


def test_always_to_a_sensitive_question_in_a_conversation_is_a_yes_for_this_once():
    from tests.test_live_session import say_line, until

    async def main():
        h = _live()
        await h.session.start()
        out = await _skill_call(h, "s1", name="mail.send")
        assert "needs_confirmation" in out
        assert not standing.offered(h.ev.confirms[-1]), "no Always allow button on it"
        await say_line(h, "yes, always")
        await until(lambda: any(standing.ONCE_ONLY in t for t in h.backend.texts)
                    or any(standing.ONCE_ONLY in str(n[1]) for n in h.ev.notices))
        assert h.s.standing == {}
        await _answered(h)
        out = await _skill_call(h, "s2", name="mail.send")
        assert "needs_confirmation" in out, "and the next one asks again"
        await h.session.stop()

    run(main())


def test_always_to_a_step_on_the_screen_is_a_yes_for_this_once():
    from tests.test_live_session import call_tool, say_line, until
    from voxling.brain.live.tools import ALWAYS_ONCE

    async def main():
        h = _live()
        await h.session.start()
        out = await call_tool(h, "act", call_id="a1", lines=['click @"Send button"'])
        assert "needs_confirmation" in out
        assert "standing" not in h.ev.confirms[-1] and not standing.offered(h.ev.confirms[-1])
        await say_line(h, "yes, always")
        await until(lambda: any(ALWAYS_ONCE in t for t in h.backend.texts))
        await until(lambda: bool(h.els.acts))
        assert h.s.standing == {}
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
