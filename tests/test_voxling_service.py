"""With a Voxling key saved, everything goes to Voxling's service and nowhere else (core.service); without one
nothing changes. The service here is a stand-in on this PC (voxling_service_fake); no network, no real key."""
from __future__ import annotations

import json
import logging
import logging.config
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

pytest.importorskip("uvicorn")

from voxling.core import config, private, service, subscription as S  # noqa: E402
from voxling.core.config import Settings  # noqa: E402
from voxling.core.redact import scrub  # noqa: E402
from voxling.core.types import ProviderError  # noqa: E402
from voxling.win.credentials import MemorySecretStore  # noqa: E402

from .voxling_service_fake import KEY, LIVE_PATH, STATUS, FakeService, calls, run  # noqa: E402

OWN = {"gemini": "AIza-own-google-key", "openai": "sk-own-openai-key", "groq": "gsk_own-groq-key",
       "anthropic": "sk-ant-own-key", "openrouter": "sk-or-own-key"}


@pytest.fixture(scope="module")
def running():
    with FakeService() as fake:
        yield fake


@pytest.fixture
def fake(running, monkeypatch):
    """The stand-in, in use, with every other address closed."""
    import socket

    running.seen.clear()
    running.bodies.clear()
    running.refuse, running.close_with, running.page, running.emails = "", None, None, 0
    running.opens_at = ""
    running.plan = {**{k: v for k, v in running.plan.items() if k != "first_days"}, "used_percent": 25, "active": True}
    real = socket.getaddrinfo

    def only_here(host, *args, **kw):
        name = host.decode() if isinstance(host, bytes) else host
        assert name in (None, "127.0.0.1", "localhost", "::1"), f"a call to {name}"
        return real(host, *args, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", only_here)
    service.configure(SimpleNamespace(base_urls={"voxling": running.url}))
    S.use_source(service.BackendSource())
    yield running
    service.configure(SimpleNamespace(base_urls={}))
    S.use_source(None)


def views(url: str = "", keys: dict | None = None, **settings):
    own = Settings(base_urls={"voxling": url} if url else {}, **settings)
    secrets = MemorySecretStore({**(OWN if keys is None else keys), "voxling": KEY})
    return service.engine_settings(own, secrets), service.engine_secrets(secrets)


# --------------------------------------------------------------------------- where the calls go


@pytest.mark.parametrize("name", list(calls))
def test_every_kind_of_call_goes_to_the_service_with_the_voxling_key(fake, name):
    run(calls[name](*views(fake.url)))
    assert fake.seen and {key for _m, _p, key in fake.seen} == {KEY}
    if name == "conversation":
        assert ("LIVE", LIVE_PATH, KEY) in fake.seen


@pytest.mark.parametrize("name", list(calls))
def test_a_saved_choice_of_another_service_changes_nothing(fake, name):
    """A person who used OpenAI, their own server and their own models before: with a Voxling key, all of it is Voxling."""
    settings, secrets = views(fake.url)
    own = service.own_settings(settings)
    for field, value in dict(provider="openai:gpt-6", fast_provider="groq:llama-4", decider="openai", stt="groq:whisper-1",
                             tts="openai:nova", live_engine="openai", live_model="gemini-old", live_hear="groq",
                             live_speak="openai").items():
        setattr(own, field, value)
    own.base_urls = {"voxling": fake.url, "gemini": "https://proxy.example.com/v1beta", "openai": "https://o.example.com"}
    run(calls[name](settings, secrets))
    assert fake.seen and {key for _m, _p, key in fake.seen} == {KEY}


def test_the_key_decides_the_address():
    google = "https://generativelanguage.googleapis.com/v1beta"
    assert service.base(KEY, google) == "https://api.voxling.app/v1beta"
    assert service.base("vox_cut-off", google) == "https://api.voxling.app/v1beta", "a cut-off key never goes to Google"
    for own in OWN.values():
        assert service.base(own, google) == google
    assert service.base("", google) == google


def test_only_voxlings_own_address_replaces_the_services(caplog):
    try:
        for bad in ("http://example.com", "ftp://example.com", "https://user:pw@voxling.app", "not an address", "https://example.com",
                    "https://voxling.app.example.com", "https://notvoxling.app", "https://voxling.app@example.com",
                    "https://example.com\\\\.voxling.app", "http://api.voxling.app", "https://example.com/?.voxling.app",
                    "https://example.com#.voxling.app", "http://127.0.0.1.example.com"):
            service.configure(SimpleNamespace(base_urls={"voxling": bad}))
            assert service.address() == service.DEFAULT_URL and service.address_ignored(), bad
            assert service.base(KEY, "https://x.example.com/v1beta").startswith(service.DEFAULT_URL)
        service.configure(SimpleNamespace(base_urls={"voxling": "https://staging.voxling.app/"}))
        assert service.address() == "https://staging.voxling.app" and not service.address_ignored()
        service.configure(SimpleNamespace(base_urls={"voxling": "http://localhost:8787"}))
        assert service.address() == "http://localhost:8787"
    finally:
        service.configure(SimpleNamespace(base_urls={}))


def test_a_persons_own_key_goes_where_it_always_went():
    from voxling.brain.computer_use import GEMINI_URL, GeminiComputerUse
    from voxling.brain.decide import GOOGLE_BASE_URL, GoogleDecisions
    from voxling.brain.live.gemini import DEFAULT_URL, make_live_backend
    from voxling.brain.live.job_worker import MODEL_URL, GeminiWorkerModel
    from voxling.brain.providers import make_provider
    from voxling.voice.stt import make_stt
    from voxling.voice.tts import GEMINI_BASE_URL, GeminiSynth

    own, keys = Settings(), MemorySecretStore({"gemini": OWN["gemini"]})
    settings, secrets = service.engine_settings(own, keys), service.engine_secrets(keys)
    for field in Settings.__dataclass_fields__:
        assert getattr(settings, field) == getattr(own, field), field
    assert secrets.get("gemini") == OWN["gemini"] and secrets.get("openai") is None
    assert make_provider(settings.provider, settings, secrets).base_url == GOOGLE_BASE_URL
    assert GoogleDecisions(OWN["gemini"]).base_url == GOOGLE_BASE_URL
    assert make_live_backend(settings, secrets)._url == DEFAULT_URL
    assert make_stt("auto", settings, secrets).base_url == GOOGLE_BASE_URL
    assert GeminiSynth(OWN["gemini"]).base_url == GEMINI_BASE_URL
    worker = GeminiWorkerModel(OWN["gemini"], "gemini-4-hydrogen")
    assert worker._at(MODEL_URL) == MODEL_URL.format(model="gemini-4-hydrogen") and not worker._cache_failed
    assert GEMINI_URL == "https://generativelanguage.googleapis.com/v1/interactions" and GeminiComputerUse("k").key == "k"


# --------------------------------------------------------------------------- what the engine sees


def test_no_other_key_is_there_and_the_users_settings_stay_theirs(tmp_path):
    settings, secrets = views(provider="anthropic:claude-opus-5-6", stt="local:small", tts="windows",
                              spend_limit_conversation=1.0, spend_limit_day=5.0)
    own = service.own_settings(settings)
    assert secrets.get("gemini") == KEY and [secrets.get(k) for k in ("openai", "groq", "anthropic", "openrouter")] == [None] * 4
    assert secrets.get("voxling") == KEY and service.own_secrets(secrets).get("openai") == OWN["openai"]
    assert settings.vendor() == "gemini" and settings.model() == Settings().model()
    assert settings.stt == "local:small" and settings.tts == "windows", "voices on this PC are the user's choice"
    assert settings.spend_limit_conversation == settings.spend_limit_day == 0, "a plan has its allowance, not dollar limits"
    settings.mode = "guide"
    assert own.mode == "guide"
    config.save_settings(settings, tmp_path / "settings.json")
    saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert saved["provider"] == "anthropic:claude-opus-5-6" and saved["spend_limit_day"] == 5.0
    assert KEY not in json.dumps(saved)
    secrets.delete("voxling")
    assert settings.vendor() == "anthropic" and secrets.get("openai") == OWN["openai"] and settings.spend_limit_day == 5.0


def test_a_skill_that_saves_the_settings_saves_the_users_own():
    from voxling.skills import browsers

    settings, _secrets = views(provider="openai:gpt-6")
    settings.web_browser = "firefox"
    browsers._save_settings(settings)
    saved = config.load_settings()
    assert saved.web_browser == "firefox" and saved.provider == "openai:gpt-6"


# --------------------------------------------------------------------------- what can go wrong


@pytest.mark.parametrize("code", ["voxling_key_unknown", "voxling_key_inactive", "voxling_allowance_used"])
@pytest.mark.parametrize("name", [n for n in calls if n != "speaking"])
def test_every_refusal_has_the_same_plain_sentence(fake, code, name):
    fake.refuse = code
    with pytest.raises(Exception) as caught:
        run(calls[name](*views(fake.url)))
    said = getattr(caught.value, "message", "") or str(caught.value)
    # A picture needs more left than the rest does, so for a picture that is not "all used".
    words = "There isn't enough of this month's Voxling allowance left to make a picture."
    assert (words if (name, code) == ("picture", "voxling_allowance_used") else service.PROBLEMS[code][0]) in said, said
    assert not re.search(r"Google|Gemini|quota|billing|\b40[0-9]\b", said), said


def test_other_work_still_going_on_is_not_called_too_many_requests():
    body = {"error": {"code": "voxling_too_fast", "message": "No.", "reason": "room"}}
    held = service.problem(body, 429)
    assert service.sentence(held) == "Voxling is still busy with your other requests. Try again in a moment."
    assert held.retryable and service.may_send_again(KEY, held), "it counted nothing, so it may be asked for again"
    del body["error"]["reason"]  # really too many, or a service from before this
    assert str(service.problem(body, 429)) == service.PROBLEMS["voxling_too_fast"][0]


def test_the_voice_says_why_it_fell_back(fake):
    fake.refuse = "voxling_allowance_used"
    with pytest.raises(ProviderError, match="all of this month's Voxling allowance"):
        run(calls["speaking"](*views(fake.url)))


def test_every_code_of_the_service_has_words():
    assert set(STATUS) == set(service.PROBLEMS) and set(service.CLOSE_CODES.values()) <= set(service.PROBLEMS)


def test_a_conversation_that_the_service_ends_says_why_and_does_not_come_back(fake):
    fake.close_with = (4402, "voxling_allowance_used")

    async def main():
        from voxling.brain.live.engines import make_conversation_backend

        backend = make_conversation_backend(*views(fake.url))
        await backend.connect("Be kind.", [])
        await backend.send_text("Hello")
        return [e async for e in backend.events()]

    events = run(main())
    errors = [e for e in events if e.kind == "error"]
    assert len(errors) == 1 and "all of this month's Voxling allowance" in errors[0].text and not errors[0].retryable
    assert events[-1].kind == "closed" and [m for m, _p, _k in fake.seen].count("LIVE") == 1


def test_a_busy_service_is_asked_again_and_the_conversation_goes_on(fake, monkeypatch):
    from voxling.brain.live.engines import make_conversation_backend
    from voxling.brain.live.gemini import GeminiLiveBackend

    monkeypatch.setattr(GeminiLiveBackend, "BACKOFF", (0.01, 0.01))
    fake.close_with = (1013, "voxling_busy")

    async def main():
        backend = make_conversation_backend(*views(fake.url))
        await backend.connect("Be kind.", [])
        await backend.send_text("Hello")
        kinds = []
        async for e in backend.events():
            kinds.append(e.kind)
            if e.kind == "ready" and "reconnecting" in kinds:
                break
        await backend.close()
        return kinds

    assert "error" not in run(main())


def test_an_answer_of_another_service_is_not_taken_for_the_services_own():
    assert service.problem(b'{"error":{"code":403,"message":"no"}}', 403) is None
    assert service.problem(b"<html>voxling_busy</html>", 502) is None
    assert service.problem({"error": {"code": "voxling_made_up"}}, 400) is None
    assert service.closed(1011, "internal") is None and service.closed(None) is None


# --------------------------------------------------------------------------- the first days of a new plan

FIRST = service.PROBLEMS["voxling_first_days"][0]


def iso(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def said_on(at: datetime) -> str:
    """What this PC's clock shows then, worked out apart from the app's own words for it."""
    here = at.astimezone()
    return f"The rest opens on {here.day} {here.strftime('%B')} {here.year} at {here.hour:02}:{here.minute:02}."


@pytest.fixture
def opens():
    return datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(days=2)


@pytest.mark.parametrize("name", list(calls))
def test_a_refusal_in_the_first_days_says_when_the_rest_opens(fake, opens, name):
    fake.refuse, fake.opens_at = "voxling_first_days", iso(opens)
    with pytest.raises(Exception) as caught:
        run(calls[name](*views(fake.url)))
    err = caught.value
    said = f"{err} {getattr(err, 'hint', '')}"
    first = "Voxling can't make more pictures in the first days of your plan." if name == "picture" else FIRST
    assert first in said and said_on(opens) in said, said
    assert not re.search(r"voxling_|Google|Gemini|quota|billing|credit|\b40[0-9]\b|\$", said), said
    if name != "speaking":
        paid = [p for m, p, _k in fake.seen if m in ("POST", "LIVE")]
        assert len(paid) == 1, "it is not asked again"


@pytest.mark.parametrize("held", ["in its first days", "nothing known", "opened since"])
def test_a_conversation_that_ends_in_the_first_days_takes_the_date_from_the_plan(fake, opens, held):
    settings, secrets = views(fake.url)
    if held != "nothing known":
        at = opens if held == "in its first days" else opens - timedelta(days=9)
        fake.plan = {**fake.plan, "first_days": {"share_percent": 30, "used_percent": 90, "opens_at": iso(at)}}
        S.subscription().refresh(secrets, wait=True)
    fake.close_with = (4405, "voxling_first_days" if held != "nothing known" else "")  # the reason may get lost on the way

    async def main():
        from voxling.brain.live.engines import make_conversation_backend

        backend = make_conversation_backend(settings, secrets)
        await backend.connect("Be kind.", [])
        await backend.send_text("Hello")
        return [e async for e in backend.events()]

    events = run(main())
    errors = [e for e in events if e.kind == "error"]
    assert len(errors) == 1 and not errors[0].retryable and errors[0].text == FIRST
    assert errors[0].hint == (said_on(opens) if held == "in its first days" else "Settings > Your key shows when the rest opens.")
    assert events[-1].kind == "closed" and [m for m, _p, _k in fake.seen].count("LIVE") == 1, "it does not come back"


def test_the_first_days_of_a_plan_are_read_defensively(opens):
    plan = {"plan": "Plus", "used_percent": 19, "active": True}
    st = S.SubscriptionStatus.from_json({**plan, "first_days": {"share_percent": 30, "used_percent": 63, "opens_at": iso(opens)}})
    first = st.held_back()
    assert (first.share, first.used_share, first.opens_at, first.used_up) == (0.3, 0.63, opens, False)
    assert st.held_back(opens - timedelta(seconds=1)) and st.held_back(opens) is None, "over the moment the rest opens"
    whole = {"share_percent": 30, "used_percent": 63, "opens_at": iso(opens)}
    for odd in (None, [], "soon", {}, {**whole, "opens_at": "soon"}, {**whole, "opens_at": 5}, {**whole, "opens_at": "0001-01-01T00:00:00+14:00"},
                {**whole, "opens_at": "9999-12-31T23:59:59Z"}, {**whole, "share_percent": float("nan")}, {**whole, "share_percent": 0}):
        st = S.SubscriptionStatus.from_json({**plan, "first_days": odd})
        assert st.plan == "Plus" and st.first_days is None and st.held_back() is None, odd
    for odd in ({"code": "voxling_first_days", "opens_at": x} for x in (None, 7, "", "9999-12-31T23:59:59Z")):
        assert service.problem({"error": odd}, 402).hint == "Settings > Your key shows when the rest opens."


def test_the_end_of_a_cancelled_plan_is_read_defensively():
    plan = {"plan": "Plus", "used_percent": 0, "resets_on": "2027-01-26", "active": True}
    at = datetime(2027, 1, 26, 22, 31, 5, tzinfo=timezone.utc)
    st = S.SubscriptionStatus.from_json({**plan, "ends_at": "2027-01-26T22:31:05.000Z"})
    assert st.ends_at == at and st.last_month
    assert not S.SubscriptionStatus.from_json({**plan, "ends_at": "2027-06-26T22:31:05.000Z"}).last_month, "months are left"
    assert not S.SubscriptionStatus.from_json({**plan, "active": False, "ends_at": iso(at)}).last_month
    for odd in (None, 0, 1800000000, "", "soon", [], {}, "0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59Z"):
        assert S.SubscriptionStatus.from_json({**plan, "ends_at": odd}) == S.SubscriptionStatus.from_json(plan), odd


def test_a_refusal_in_the_last_month_of_a_cancelled_plan_names_its_end():
    at = datetime(2027, 1, 26, 22, 31, 5, tzinfo=timezone.utc)
    sub, base = S.use_source(None), dict(plan="Plus", used_share=1.0, resets_on=at.date())
    try:
        usual = service.PROBLEMS["voxling_allowance_used"][1]
        for held, hint in ((None, usual), (S.SubscriptionStatus(**base), usual), (S.SubscriptionStatus(**base, ends_at=at + timedelta(days=90)), usual),
                           (S.SubscriptionStatus(**base, ends_at=at),
                            f"{service.plan_ends(at)} To keep it, open Settings > Your key and press Manage subscription.")):
            if held is not None:
                sub.remember("vox_" + "Test0000" * 5, held)
            assert service.problem({"error": {"code": "voxling_allowance_used"}}, 402).hint == hint
    finally:
        S.use_source(None)


def test_without_first_days_a_status_is_what_it_was():
    plan = {"plan": "Plus", "used_percent": 25, "resets_on": "2027-01-25", "active": True, "can_manage": True}
    st = S.SubscriptionStatus.from_json(plan)
    assert st == S.SubscriptionStatus("Plus", 0.25, datetime(2027, 1, 25).date(), True, True) and st.held_back() is None


def test_a_moment_is_told_on_the_users_clock_and_never_too_early():
    from voxling.core.date_words import moment_words

    at = datetime(2026, 12, 31, 22, 30, tzinfo=timezone.utc)
    assert moment_words(at, timezone(timedelta(hours=2))) == "1 January 2027 at 00:30"
    assert moment_words(at, timezone(timedelta(hours=-5))) == "31 December 2026 at 17:30"
    assert moment_words(at.replace(second=1), timezone.utc) == "31 December 2026 at 22:31"


# --------------------------------------------------------------------------- the plan


def test_the_plan_is_read_and_what_is_wrong_is_told_apart(fake):
    _settings, secrets = views(fake.url)
    plan = S.subscription()
    plan.refresh(secrets, wait=True)
    status = plan.cached(secrets)
    assert (status.plan, status.used_percent, status.active, status.can_manage) == ("Plus", 25, True, True)
    assert plan.problem(secrets) is None
    # The service cannot be reached: the last status stands, and why is known.
    service.configure(SimpleNamespace(base_urls={"voxling": "http://127.0.0.1:9"}))
    plan.refresh(secrets, wait=True, force=True)
    assert plan.cached(secrets) == status and str(plan.problem(secrets)) == service.UNREACHABLE[0]
    # A key it does not know has no plan.
    service.configure(SimpleNamespace(base_urls={"voxling": fake.url}))
    secrets.set("voxling", "vox_" + "z" * 40)
    plan.refresh(secrets, wait=True)
    assert plan.cached(secrets) is None and plan.problem(secrets).code == "voxling_key_unknown"


def test_a_refusal_makes_the_next_look_at_the_plan_a_fresh_one(fake):
    _settings, secrets = views(fake.url)
    plan = S.subscription()
    plan.refresh(secrets, wait=True)
    fake.plan = {**fake.plan, "used_percent": 100}
    plan.refresh(secrets, wait=True)
    assert plan.cached(secrets).used_percent == 25, "five minutes old at most"
    for code, used in (("voxling_allowance_used", 100), ("voxling_first_days", 30)):
        fake.plan = {**fake.plan, "used_percent": used}
        service.error(code)
        plan.refresh(secrets, wait=True)
        assert plan.cached(secrets).used_percent == used


def test_checking_a_key(fake):
    assert service.check_key(f"  {KEY}\n") == "It works. Your plan is Plus."
    for wrong in ("", "hello", KEY[:-3], "vox_" + "z" * 40, OWN["gemini"]):
        with pytest.raises(ProviderError, match="does not know this key"):
            service.check_key(wrong)
    assert {k for _m, _p, k in fake.seen} == {KEY, "vox_" + "z" * 40}, "text that is no Voxling key is not sent"
    fake.plan = {**fake.plan, "active": False}
    assert "not active" in service.check_key(KEY)
    service.configure(SimpleNamespace(base_urls={"voxling": "http://127.0.0.1:9"}))
    with pytest.raises(ProviderError, match="could not reach its service"):
        service.check_key(KEY)


def test_on_this_pc_only_the_plan_is_not_asked(fake, monkeypatch):
    monkeypatch.setattr(private, "local_only", lambda: True)
    service.configure(SimpleNamespace(base_urls={}))
    with pytest.raises(ProviderError):
        service.check_key(KEY)


def test_the_key_never_shows(fake, caplog):
    assert KEY not in scrub(f"a line with {KEY} in it")
    assert KEY not in repr(views()[1]) and KEY not in repr(MemorySecretStore({"voxling": KEY}))
    import voxling.brain.live.gemini  # noqa: F401 - its loggers are there before the line below

    caplog.set_level(logging.DEBUG)
    logging.config.dictConfig({"version": 1, "disable_existing_loggers": False})  # as uvicorn does: loggers are on again
    for name in ("typed_request", "job_step", "conversation"):
        fake.refuse = "voxling_allowance_used"
        with pytest.raises(Exception) as caught:
            run(calls[name](*views(fake.url)))
        assert KEY not in str(caught.value)
    with_key = [r.getMessage() for r in caplog.records if r.name.startswith("voxling") and KEY in r.getMessage()]
    assert not with_key


# --------------------------------------------------------------------------- the controller


def test_the_controller_checks_each_key_at_its_own_service(fake, monkeypatch):
    from voxling import controller as C
    from voxling.ui.bridge import Bridge

    own = Settings(provider="openai:gpt-6", base_urls={"voxling": fake.url}, tts_enabled=False)
    secrets = MemorySecretStore({**OWN, "voxling": KEY})
    bridge = Bridge()
    c = C.Controller(own, secrets, bridge)
    c.loop.close()
    results: list = []
    bridge.keyCheckResult.connect(lambda *a: results.append(a))
    asked: list = []

    class Provider:
        async def check(self):
            return True, "fine"

        async def aclose(self):
            pass

    import voxling.brain.providers as P

    monkeypatch.setattr(P, "make_provider", lambda spec, settings, keys: asked.append((spec, settings, keys.get("gemini"))) or Provider())
    try:
        assert c.settings.vendor() == "gemini" and c.secrets.get("gemini") == KEY
        run(c._key_check("voxling", "", ""))  # the saved one
        run(c._key_check("voxling", "", "vox_" + "z" * 40))
        run(c._key_check("gemini", "", "AIza-typed"))
    finally:
        c.deleteLater()
    assert results[0] == ("voxling", True, "It works. Your plan is Plus.")
    assert results[1][:2] == ("voxling", False) and "does not know this key" in results[1][2]
    assert results[2] == ("gemini", True, "fine") and asked == [("gemini:gemini-4-hydrogen", own, "AIza-typed")]


# --------------------------------------------------------------------------- the questions before a paid job


@pytest.mark.parametrize("name,args", [
    ("web.video_summary", {"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}),
    ("images.generate", {"prompt": "a red kite", "path": "kite.png"}),
    ("images.generate", {"prompt": "a red kite", "count": 3, "provider": "openai", "path": "kite.png"}),
])
def test_a_subscriber_is_asked_in_voxlings_name_only(name, args, tmp_path):
    from voxling.core.branding import names_vendor
    from voxling.skills.base import REGISTRY, SkillContext, load_all

    load_all()
    if "path" in args:
        args = {**args, "path": str(tmp_path / args["path"])}
    settings, secrets = views("http://localhost:1")
    skill, ctx = REGISTRY[name], SkillContext(settings=settings, secrets=secrets)
    if getattr(skill, "prepare_fn", None):
        args = run(skill.prepare_fn(args, ctx))
        assert isinstance(args, dict), args
    risk = skill.risk(args, ctx)
    assert risk.level == "confirm" and "Voxling" in str(risk.reason) and "allowance" in str(risk.reason)
    assert not names_vendor(str(risk.reason)) and not names_vendor(skill.describe(args)), (risk.reason, skill.describe(args))


def test_a_video_that_cannot_be_watched_is_said_without_a_service(monkeypatch):
    from voxling.core.branding import names_vendor
    from voxling.skills import video
    from voxling.skills.base import SkillContext

    settings, secrets = views("http://localhost:1")
    ctx = SkillContext(settings=settings, secrets=secrets)
    for problem in (video.VIDEO_UNAVAILABLE, video.TOO_LONG, video.TOO_SLOW, video.NETWORK, video.SERVICE, video.DECLINED,
                    video.NO_SUMMARY, video.FAILED, video.MODEL_UNAVAILABLE):
        async def refuse(*_a, **_k):
            raise video.Refused(problem)

        monkeypatch.setattr(video, "summarize", refuse)
        said = run(video._run_summary({"url": "https://youtu.be/dQw4w9WgXcQ"}, ctx))
        assert not said.ok and said.summary and not names_vendor(said.summary), said.summary
