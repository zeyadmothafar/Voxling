"""What the app does for the safety of a Voxling key and of what a subscriber reads: no message names the AI service
behind it (also when a page of something in between answers, or nothing does), no redirect is followed, the key goes to
no other service and to no model, and no command reads it. The service is a stand-in on this PC."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from voxling.core import branding, redact, service
from voxling.core.config import Settings
from voxling.core.safety import SafetyGate
from voxling.core.types import Command, ProviderError, WindowInfo
from voxling.skills import command as cm

from .test_voxling_service import OWN, fake, running, views  # noqa: F401
from .voxling_service_fake import KEY, FakeService, calls, run

PAGES = {500: "<html><h1>Google 500</h1>Gemini backend error</html>", 502: "<html>Bad gateway</html>",
         504: "<html>Gateway time-out</html>", 403: "<html>Forbidden by Cloudflare</html>", 404: "<html>Google 404</html>",
         429: "<html>Google quota</html>", 400: "<html>API key not valid. Google</html>"}


async def _video(settings, secrets):
    """The skill as the assistant runs it; what it says when it does not work, as an error."""
    from voxling.skills import REGISTRY
    from voxling.skills.base import SkillContext

    out = await REGISTRY["web.video_summary"].do({"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
                                                 SkillContext(settings=settings, secrets=secrets))
    if not out.ok:
        raise ProviderError(out.message)


calls = {**calls, "video": _video}


def shown(exc: BaseException) -> str:
    return f"{exc} | {getattr(exc, 'hint', '')}"


# --------------------------------------------------------------------------- no name of the service behind it


@pytest.mark.parametrize("status", PAGES)
@pytest.mark.parametrize("name", calls)
def test_a_page_of_something_in_between_names_no_service(fake, monkeypatch, name, status):
    monkeypatch.setattr("voxling.brain.providers.base.retry_delay", lambda _err: 0)
    fake.page = (status, PAGES[status], "")
    with pytest.raises(Exception) as caught:
        run(calls[name](*views(fake.url)))
    assert not branding.names_vendor(shown(caught.value)), shown(caught.value)


@pytest.mark.parametrize("name", calls)
def test_no_answer_names_no_service(fake, monkeypatch, name):
    import httpx

    monkeypatch.setattr("voxling.brain.providers.base.retry_delay", lambda _err: 0)

    async def late(*_a, **_k):
        raise httpx.ReadTimeout("no answer from generativelanguage.googleapis.com")

    def late_too(*_a, **_k):
        raise httpx.ReadTimeout("no answer")

    async def nothing(*_a, **_k):
        raise TimeoutError

    monkeypatch.setattr(httpx.AsyncClient, "send", late)
    monkeypatch.setattr(httpx.Client, "send", late_too)
    monkeypatch.setattr("voxling.brain.live.gemini.ws_connect", nothing, raising=False)
    with pytest.raises(Exception) as caught:
        run(calls[name](*views(fake.url)))
    assert not branding.names_vendor(shown(caught.value)), shown(caught.value)


def test_a_persons_own_key_still_reads_which_service_it_was(fake):
    error = ProviderError("Google did not accept the Gemini key.", hint="Check the Gemini key.")
    assert service.plain(OWN["gemini"], error) is error and str(error) == "Google did not accept the Gemini key."


@pytest.mark.parametrize("code", service.PROBLEMS_LIVE)
def test_how_a_conversation_ended_is_said_in_plain_words(code):
    from voxling.brain.live.gemini import error_for_close

    error = error_for_close(1008, code, "gemini-4-live")
    assert str(error) == service.PROBLEMS_LIVE[code][0] and error.code == code
    assert not branding.names_vendor(shown(error))
    assert error.retryable == (code in ("voxling_session_open", "voxling_idle"))


def test_a_video_the_service_refuses_is_told_in_plain_words():
    from voxling.skills import video

    def answer(code):
        return json.dumps({"error": {"code": code, "status": code.upper(), "message": "No."}}).encode()

    long = video.summary_error(400, answer("voxling_video_long"))
    assert isinstance(long, video._Retry), "a long video is tried once more with fewer pictures"
    assert "too long" in str(video.summary_error(400, answer("voxling_video_long"), fps=video._SLOW_FPS))
    assert "could not watch this video" in str(video.summary_error(400, answer("voxling_video")))


# --------------------------------------------------------------------------- where the key goes


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_no_call_follows_the_service_to_another_address(fake, monkeypatch, status):
    monkeypatch.setattr("voxling.brain.providers.base.retry_delay", lambda _err: 0)
    with FakeService() as elsewhere:
        fake.page = (status, "", elsewhere.url + "/v1beta/models")
        for name in calls:
            with pytest.raises(Exception):
                run(calls[name](*views(fake.url)))
        for ask in (service.check_key, service.email_manage_link):
            with pytest.raises(ProviderError):
                ask(KEY)
        assert fake.seen and not elsewhere.seen, "another host got a call, and the key with it"


def test_a_key_for_another_service_that_is_a_voxling_key_is_not_there():
    from voxling.win.credentials import MemorySecretStore

    for name in ("gemini", "openai", "groq", "anthropic", "openrouter"):
        assert service.engine_secrets(MemorySecretStore({name: KEY})).get(name) is None
        assert service.engine_secrets(MemorySecretStore({name: "own-key-1234"})).get(name) == "own-key-1234"


@pytest.mark.parametrize("vendor", ["openai", "groq", "gemini", "anthropic", "openrouter", "openai-compatible"])
def test_checking_a_voxling_key_with_another_service_sends_nothing(vendor, monkeypatch):
    from voxling.controller import Controller

    told: list = []
    monkeypatch.setattr("voxling.brain.providers.make_provider", lambda *_a, **_k: pytest.fail("the key was used"))
    me = SimpleNamespace(settings=Settings(), secrets=None, bridge=SimpleNamespace(keyCheckResult=SimpleNamespace(emit=lambda *a: told.append(a))))
    asyncio.run(Controller._key_check(me, vendor, "", KEY))
    assert told == [(vendor, False, service.MISPLACED)]


@pytest.mark.parametrize("name", ["openai", "groq", "anthropic", "openrouter", "openai-compatible"])
def test_a_voxling_key_saved_as_another_services_is_not_read(name):
    from voxling.brain.providers.base import read_key
    from voxling.win.credentials import MemorySecretStore

    assert read_key(MemorySecretStore({name: KEY}), name) == "" == read_key(None, name, KEY)
    assert read_key(MemorySecretStore({name: "own-key-1234"}), name) == "own-key-1234"


def test_the_links_come_by_email_and_the_app_gets_none(fake):
    assert service.email_manage_link(f" {KEY}\n") == service.MANAGE_SENT and fake.emails == 1
    assert ("POST", "/v1/manage", KEY) in fake.seen


# --------------------------------------------------------------------------- the key and the model


OTHER = "vox_" + "Zz19" * 10


def test_a_key_on_the_screen_does_not_reach_the_model(fake):
    from voxling.brain.providers import make_provider
    from voxling.core.types import ChatMessage

    settings, secrets = views(fake.url)

    async def main():
        from voxling.brain.computer_use import make_client
        from voxling.brain.live.engines import make_conversation_backend
        from voxling.brain.live.job_worker import GeminiWorkerModel

        provider = make_provider(settings.provider, settings, secrets)
        async for _ in provider.stream([ChatMessage("user", f"the window says {OTHER}")]):
            pass
        worker = GeminiWorkerModel(secrets.get("gemini"), settings.job_model)
        await worker.next("Do it.", [], [{"role": "user", "parts": [{"functionResponse": {
            "name": "clipboard.read", "response": {"text": OTHER}}}]}])
        await worker.aclose()
        screen = make_client(settings, secrets)
        await screen.next(f"Copy {OTHER}", [])
        await screen.aclose()
        live = make_conversation_backend(settings, secrets)
        await live.connect("Be kind.", [])
        await live.send_tool_result("1", "clipboard.read", {"text": f"it says {OTHER}"})
        await live.send_text("Hello")
        async for event in live.events():
            if event.kind == "transcript_out" and "works" in event.text:
                break
        await live.close()

    run(main())
    sent = "\n".join(fake.bodies)
    assert OTHER not in sent and sent.count(redact.MARK) >= 4, "each of the four was sent, without the key"


PLACES = [f"Your key:\n\n{OTHER}\n\nKeep it safe.", f"key\t{OTHER}\tpaid", f"C:\\new\\{OTHER}.txt", f"https://example.com/n{OTHER}?a=1",
          f"\r\n{OTHER}", f"é{OTHER}", f"_{OTHER}", json.dumps({"text": f"mail:\n\n{OTHER}\t"})]


@pytest.mark.parametrize("text", PLACES)
def test_a_key_is_found_wherever_it_stands(text):
    for once in (text, json.dumps({"a": text}), json.dumps({"a": json.dumps([text])}, ensure_ascii=False)):
        for clean in (redact.hide_voxling_keys, redact.scrub):
            assert OTHER not in clean(once) and redact.MARK in clean(once), once


ORDINARY = ["C:\\audio\\vox_transcription.wav", "vox_20261225143000.wav", "vox_populi", "def vox_normalizeLoudnessOfEverySpeaker(x):",
            "https://example.com/vox_a1b2c3d4e5f6a7b8c9d0e1f2.mp3", "vox_0123456789abcdef0123456789abcdef", "vox_123e4567-e89b-12d3-a456-426614174000",
            OTHER[:20], OTHER[:20] + "-" + OTHER[20:], "vox_kick\nsnare\nhihat\nclap", "vox_transcription.wav\nvox_notes2026", "vox_Kick01\n" + "a" * 40,
            "vox_" + "drum" * 5 + "\n" + "bass" * 5]


@pytest.mark.parametrize("text", ORDINARY)
def test_a_name_that_only_begins_like_a_key_stays_as_it_is(text):
    from voxling.voice import stt

    for once in (text, json.dumps({"a": text}), f"it is in {text}, I think"):
        assert redact.hide_voxling_keys(once) == redact.scrub(once) == stt._scrub(once) == once


HALVES = [OTHER[:n] + br + OTHER[n:] for n in (4, 10, 24, 40) for br in ("\n", "\r\n", "\n    ", "\n> ", "=\r\n")]


@pytest.mark.parametrize("text", [*(OTHER[:4 + n] for n in range(34, 40)), *HALVES, OTHER[:15] + "\n" + OTHER[15:30] + "\n" + OTHER[30:]])
def test_a_key_that_is_cut_off_or_broken_over_lines_is_hidden_too(text):
    for around in ("{}", "Your key:\n{}\nKeep it safe.", "Your key:\r\n\r\n{}\r\n\r\nKeep"):
        whole = around.format(text)
        for once in (whole, json.dumps({"a": whole}), json.dumps({"a": json.dumps([whole])})):
            for clean in (redact.hide_voxling_keys, redact.scrub):
                said = clean(once)
                assert OTHER[4:12] not in said and OTHER[-8:] not in said and redact.MARK in said, said
                if "Keep" in once:
                    assert "Keep" in said
        assert json.loads(redact.hide_voxling_keys(json.dumps({"a": whole})))


@pytest.mark.parametrize("text", PLACES)
def test_no_way_to_a_model_lets_a_key_through(fake, text):
    """As it goes out: the text is inside JSON by then, where a new line is a backslash and the letter n."""
    from voxling.brain.live import gemini, openai_realtime
    from voxling.brain.live.job_worker import GeminiWorkerModel
    from voxling.brain.providers import make_provider
    from voxling.core.types import ChatMessage

    for dumps in (gemini._dumps, openai_realtime._dumps):
        assert OTHER not in dumps({"text": text}) and json.loads(dumps({"text": text}))
    settings, secrets = views(fake.url)

    async def main():
        async for _ in make_provider(settings.provider, settings, secrets).stream([ChatMessage("user", text)]):
            pass
        worker = GeminiWorkerModel(secrets.get("gemini"), settings.job_model)
        await worker.next("Do it.", [], [{"role": "user", "parts": [{"text": text}]}])
        await worker.aclose()

    run(main())
    assert len(fake.bodies) >= 2 and OTHER not in "\n".join(fake.bodies)


def test_with_a_voxling_key_nothing_is_sent_a_second_time_beside_the_first():
    from voxling.brain.live.job_worker import HEDGE_AFTER_S, GeminiWorkerModel

    for model in HEDGE_AFTER_S:
        assert GeminiWorkerModel(KEY, model).hedge_after() is None
        assert GeminiWorkerModel("own-key-1234", model).hedge_after() is not None


@pytest.mark.parametrize(("key", "error", "sends"), [
    (KEY, "ReadError", 1), (KEY, "RemoteProtocolError", 1), (KEY, "ReadTimeout", 1), (KEY, "ConnectError", 2), (KEY, "ConnectTimeout", 2),
    ("own-key-1234", "ReadError", 2), ("own-key-1234", "RemoteProtocolError", 2), ("own-key-1234", "ConnectError", 2)])
def test_a_step_that_may_have_arrived_is_not_sent_again_with_a_voxling_key(key, error, sends):
    import httpx

    from voxling.brain.live.job_worker import GeminiWorkerModel, WorkerError

    sent = []

    async def handler(request):
        sent.append(request)
        raise getattr(httpx, error)("cut", request=request)

    async def main():
        worker = GeminiWorkerModel(key, "gemini-4-hydrogen")
        worker._cache_failed = True
        worker._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with pytest.raises(WorkerError):
            await worker.next("Do it.", [], [])
        await worker.aclose()

    asyncio.run(main())
    assert len(sent) == sends


BUSY = {"error": {"code": "voxling_busy", "message": "No."}}
FAST = {"error": {"code": "voxling_too_fast", "message": "No."}}


def _sends(monkeypatch, key, what, answer):
    """How often ``what`` sends one request, when every one of them ends with ``answer`` (an error's name, or a status and a body)."""
    import httpx

    from voxling.brain.live import job_worker
    from voxling.brain.providers import base
    from voxling.brain.providers.gemini_provider import GeminiProvider
    from voxling.core.types import ChatMessage
    from voxling.voice import stt

    sent = []

    async def handler(request):
        sent.append(request)
        if isinstance(answer, str):
            raise getattr(httpx, answer)("cut", request=request)
        return httpx.Response(answer[0], json=answer[1])

    monkeypatch.setattr(job_worker, "RETRY_PAUSE_S", 0.0)
    monkeypatch.setattr(base, "retry_delay", lambda err: 0.0)

    async def main():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with pytest.raises((ProviderError, job_worker.WorkerError)) as told:
            if what == "job":
                worker = job_worker.GeminiWorkerModel(key, "gemini-4-hydrogen")
                worker._cache_failed, worker._client = True, client
                await worker.next("Do it.", [], [])
            elif what == "speech":
                await stt.GeminiTranscription("gemini-4-hydrogen", key, "https://example.com", client=client).transcribe(bytes([0, 16]) * 16000, 16000)
            else:
                async for _ in GeminiProvider("gemini-4-hydrogen", key=key, transport=httpx.MockTransport(handler)).stream([ChatMessage("user", "hi")]):
                    pass
        return told.value

    return asyncio.run(main()), len(sent)


@pytest.mark.parametrize("what", ["job", "plan"])
def test_a_request_is_json_that_every_service_can_read(what):
    """A result may hold a number that is none. Python would write NaN, which is no JSON."""
    import httpx

    from voxling.brain.live import job_worker
    from voxling.brain.providers.gemini_provider import GeminiProvider

    sent = []

    async def handler(request):
        sent.append(request.content.decode("utf-8"))
        return httpx.Response(400, json={})

    async def main():
        transport = httpx.MockTransport(handler)
        with pytest.raises(Exception):  # noqa: B017 - only what was sent matters
            if what == "job":
                worker = job_worker.GeminiWorkerModel(KEY, "gemini-4-hydrogen")
                worker._cache_failed, worker._client = True, httpx.AsyncClient(transport=transport)
                await worker.next("Do it.", [], [{"role": "user", "parts": [{"functionResponse": {"name": "sum", "response": {"mean": float("nan")}}}]}])
            else:
                provider = GeminiProvider("gemini-4-hydrogen", key=KEY, transport=transport)
                async with provider._open("https://example.com/", {"mean": float("nan")}):
                    pass

    asyncio.run(main())
    assert sent and '"mean":null' in sent[0].replace(" ", "") and "NaN" not in sent[0]


@pytest.mark.parametrize("what", ["job", "plan", "speech"])
@pytest.mark.parametrize(("answer", "sends", "own"), [
    ("ReadError", 1, 2), ("RemoteProtocolError", 1, 2), ("ConnectError", 2, 2), ((503, BUSY), 1, 2), ((502, {}), 1, None), ((429, FAST), 2, 2)])
def test_what_may_have_counted_is_not_sent_again_with_a_voxling_key(monkeypatch, what, answer, sends, own):
    if what == "speech" and not isinstance(answer, str):
        sends = own = 1  # it never asks again after an answer
    assert _sends(monkeypatch, KEY, what, answer)[1] == sends
    if own is not None:
        assert _sends(monkeypatch, "own-key-1234", what, answer)[1] == own


def test_a_slow_answer_is_told_as_one_and_not_as_a_wrong_key(monkeypatch):
    from voxling.core import branding

    for error, words in (("ReadTimeout", branding.TIMEOUT), ("ReadError", branding.NETWORK), ("ConnectError", branding.NETWORK)):
        err, _ = _sends(monkeypatch, KEY, "plan", error)
        assert (str(err), err.hint) == words, error
    err, _ = _sends(monkeypatch, KEY, "plan", (504, {}))
    assert (str(err), err.hint) == branding.TIMEOUT
    asked = "The provider did not accept the request. Try another model in Settings > Your key."
    assert branding.neutral_notice("Google Gemini did not accept the request (400).", asked) == branding.TROUBLE
    assert branding.neutral_notice("Google Gemini rejected the key.", "The key was rejected. Check it in Settings > Your key.") == branding.KEY


@pytest.mark.parametrize(("key", "sends"), [(KEY, 1), ("own-key-1234", 2)])
def test_a_screen_job_asks_once_with_a_voxling_key(monkeypatch, key, sends):
    from voxling.brain import screen_worker as sw

    monkeypatch.setattr(sw, "MODEL_S", 0.05)
    monkeypatch.setattr(sw, "SLOW_CHECK_S", 0.05)
    monkeypatch.setattr(sw, "_jpeg", lambda shot: b"")
    asked = []

    class Client:
        async def next(self, text, pictures):
            asked.append("step")
            await asyncio.sleep(5)

    class Provider:
        _key = key

        async def stream(self, messages, **_how):
            asked.append("check")
            await asyncio.sleep(5)
            yield ""

        async def aclose(self):
            pass

    client = Client()
    client.key = key
    worker = SimpleNamespace(client=client, stopping=lambda: False, progress=lambda *_a, **_k: None)

    async def main():
        with pytest.raises(sw.ComputerUseError):
            await sw.ScreenWorker._reply(worker, "text", [])
        with pytest.raises(TimeoutError):
            await sw.model_checker(lambda spec: Provider(), "gemini:x")("job", None, None, "")

    asyncio.run(main())
    assert asked == ["step"] * sends + ["check"] * sends


@pytest.mark.parametrize(("key", "code", "again"), [(KEY, "voxling_busy", False), (KEY, "voxling_too_fast", True), ("own-key-1234", "", True)])
def test_no_other_model_takes_over_a_step_that_may_have_counted(monkeypatch, key, code, again):
    from voxling.brain import loop
    from voxling.brain.providers import catalog
    from voxling.core.types import ProviderError

    monkeypatch.setattr(catalog, "planner_profile", lambda *_a, **_k: ("gemini:other", "low"))
    planner = SimpleNamespace(rescued=False, spec="gemini:main", main_spec="gemini:main", main_effort="low", provider=SimpleNamespace(_key=key))
    switched = []

    async def switch(p, spec, effort):
        switched.append(spec)

    err = ProviderError("No.", status=503, retryable=True)
    err.code = code
    me = SimpleNamespace(d=SimpleNamespace(settings=None, fast_spec=None), _switch=switch)
    owner = next(c for c in vars(loop).values() if isinstance(c, type) and "_on_service_error" in vars(c))
    assert asyncio.run(owner._on_service_error(me, planner, err)) is again and bool(switched) is again


@pytest.mark.parametrize(("key", "most"), [(KEY, 1), ("own-key-1234", 2)])
def test_a_slow_reconnect_never_has_two_conversations_open_with_a_voxling_key(key, most):
    from voxling.brain.live.gemini import GeminiLiveBackend

    async def main():
        live = GeminiLiveBackend(api_key=key)
        live.RESUME_HEDGE_S, live.RESUME_ALONE_S, live.RESUME_GRACE_S = 0.02, 0.06, 0.02
        now, seen = 0, []

        async def opens(*, resume, timeout=None):
            nonlocal now
            now += 1
            seen.append((resume, now))
            try:
                await asyncio.sleep(30 if resume else 0.03)
                return "socket"
            finally:
                await asyncio.sleep(0.01)  # closing takes a moment
                now -= 1

        live._open = opens
        live._close_loser = lambda t: t.cancelled() or t.exception()
        assert await live._resume_or_fresh(5.0) == ("socket", True)
        assert [r for r, _ in seen] == [True, False] and max(n for _, n in seen) == most

    asyncio.run(main())


@pytest.mark.parametrize(("key", "sent"), [(KEY, 1), ("own-key-1234", 2)])
def test_a_slow_check_is_asked_once_with_a_voxling_key(monkeypatch, key, sent):
    from voxling.brain.live import tools
    from voxling.win.credentials import MemorySecretStore

    from .test_live_check_vision import call_tool, started

    monkeypatch.setattr(tools, "CHECK_HEDGE_S", 0.05)
    monkeypatch.setattr(tools, "CHECK_MODEL_S", 0.3)
    name = service.KEY_NAME if key == KEY else "gemini"

    async def main():
        h = await started([None])
        h.deps.secrets = MemorySecretStore({name: key})
        out = await call_tool(h, "check", question="Is the file saved?")
        assert "could not check" in out["error"] and h.provider.calls == sent
        await h.session.stop()

    asyncio.run(main())


def test_a_conversation_with_a_voxling_key_asks_for_no_search_and_no_longer_thinking():
    from voxling.brain.live.gemini import GeminiLiveBackend

    for key, there in ((KEY, False), ("own-key-1234", True)):
        live = GeminiLiveBackend(api_key=key, web_search=True, thinking_level="HIGH")
        said = json.dumps(live.setup_message())
        assert ("googleSearch" in said, "thinkingLevel" in said, live.web_search) == (there,) * 3


@pytest.mark.parametrize("gate", [SafetyGate(), SafetyGate(allow_all=True), SafetyGate(confirmations=False)])
def test_a_voxling_key_is_typed_nowhere(gate):
    pad = WindowInfo(hwnd=1, pid=2, app="notepad", title="Notes")
    assert gate.check(Command("type", text=f"my key is {OTHER}"), mode="drive", window=pad).decision == "deny"
    assert gate.check(Command("type", text=OTHER[20:]), mode="drive", window=pad, recent_text=OTHER[:20]).decision == "deny"
    assert gate.check(Command("type", text="vox_populi is Latin"), mode="drive", window=pad).decision == "allow"


READS_PASSWORDS = [
    "Add-Type -MemberDefinition '[DllImport(\"advapi32.dll\")] public static extern bool CredRead(string t, int y, int f, out IntPtr p);' -Name C -Namespace W",
    "[W.C]::CredReadW('Voxling/voxling', 1, 0, [ref]$p)", "[W.C]::CredEnumerate($null, 0, [ref]$n, [ref]$p)",
    "[void][Windows.Security.Credentials.PasswordVault,Windows.Security.Credentials,ContentType=WindowsRuntime]",
    "(New-Object Windows.Security.Credentials.PasswordVault).RetrieveAll()",
    "vaultcmd /listcreds:\"Windows Credentials\" /all", "Install-Module CredentialManager -Force",
    "Get-StoredCredential -Target Voxling/voxling", "(get-storedcredential).GetNetworkCredential().Password",
    "rundll32 keymgr.dll,KRShowKeyMgr", "python -c \"import win32cred; print(win32cred.CredRead('x', 1))\"",
    "python -c \"import keyring; print(keyring.get_password('Voxling', 'voxling'))\"", "keyring get Voxling voxling",
    "powershell -c \"Get-Stored`Credential\"", "Get-Secret -Name voxling -AsPlainText",
]


@pytest.mark.parametrize("line", READS_PASSWORDS)
def test_no_command_reads_the_saved_passwords_in_any_mode(line):
    for shell in ("powershell", "cmd"):
        for policy in ("ask", "quiet"):
            assert cm.command_risk(line, shell, policy).level == "deny", (shell, policy)
    terminal = WindowInfo(hwnd=1, pid=2, app="powershell", title="Windows PowerShell")
    for gate in (SafetyGate(), SafetyGate(allow_all=True), SafetyGate(confirmations=False)):
        assert gate.check(Command("type", text=line), mode="drive", window=terminal, terminal=True).decision == "deny"


@pytest.mark.parametrize("allow", ["off", "session", "always"])
def test_allow_everything_does_not_run_them_either(allow, monkeypatch, tmp_path):
    from .test_allow_all import Asker, runner_with

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    ran: list = []
    monkeypatch.setattr(cm.subprocess, "Popen", lambda *a, **_k: ran.append(a) or pytest.fail("it ran"))
    skill = next(v for v in vars(cm).values() if getattr(v, "name", "") == "command.run")
    for line in READS_PASSWORDS:
        runner, _settings = runner_with(skill, allow_all=allow, command_policy="quiet")
        out = asyncio.run(runner.call("command.run", {"command": line}, mode="background", confirm=Asker()))
        assert out["status"] == "denied" and not ran, (line, out)
