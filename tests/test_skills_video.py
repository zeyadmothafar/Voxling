"""The YouTube skills: addresses, times, the video in front (a fake UI Automation), and the
Gemini summary request through fake HTTP. Nothing here reads the real screen or calls Google."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from voxling.core.commands import parse_line
from voxling.core.types import Element, WindowInfo
from voxling.skills import video
from voxling.skills.base import REGISTRY, load_all
from voxling.skills.runner import SkillRunner, catalogue, CATALOGUE_BUDGET

ID = "dQw4w9WgXcQ"
GEMINI_KEY = "mock-gemini-api-key"


@pytest.fixture(autouse=True)
def no_real_screen(monkeypatch):
    monkeypatch.setattr(video, "FOREGROUND", lambda: pytest.fail("a test read the real foreground window"))
    monkeypatch.setattr(video, "ELEMENTS", lambda hwnd: pytest.fail("a test read the real screen"))
    monkeypatch.setattr(video, "new_client", lambda: pytest.fail("a test reached the network"))


def in_front(monkeypatch, app="chrome", fields=(("Address and search bar", f"youtube.com/watch?v={ID}"),),
             extra=()):
    elements = [Element(n=i + 1, role="field", name=name, value=value) for i, (name, value) in enumerate(fields)]
    elements += list(extra)
    seen = []
    monkeypatch.setattr(video, "FOREGROUND", lambda: WindowInfo(hwnd=4242, pid=7, app=app, title="A video"))

    def read(hwnd):
        seen.append(hwnd)
        return elements

    monkeypatch.setattr(video, "ELEMENTS", read)
    return seen


def call(name, args, *, gemini=GEMINI_KEY, provider="gemini:gemini-4-hydrogen"):
    """Runs a skill. web.video_summary asks first (it is billed and goes to Google): the user says yes."""
    r = SkillRunner(SimpleNamespace(confirmations=True, provider=provider),
                    secrets={"gemini": gemini} if gemini else {}, registry=REGISTRY)

    async def answer(_request):
        if name != "web.video_summary":
            pytest.fail("a video skill asked for confirmation")
        return True

    return asyncio.run(r.call(name, args, mode="background", confirm=answer))


# =========================================================================== addresses


@pytest.mark.parametrize("text, playlist, music", [
    (f"youtube.com/watch?v={ID}", "", False),
    (f"https://www.youtube.com/watch?v={ID}&t=42s", "", False),
    (f"www.youtube.com/watch?v={ID}&list=PLx0sYbCqOb8TBPRdmBHs5Iftvv9TPboYG&index=4", "PLx0sYbCqOb8TBPRdmBHs5Iftvv9TPboYG",
     False),
    (f"youtube.com/watch?app=desktop&v={ID}", "", False),
    (f"youtu.be/{ID}", "", False),
    (f"https://youtu.be/{ID}?si=abc&t=10", "", False),
    (f"youtu.be/{ID}?list=PL123456", "PL123456", False),
    (f"youtube.com/shorts/{ID}", "", False),
    (f"https://www.youtube.com/live/{ID}?feature=share", "", False),
    (f"m.youtube.com/watch?v={ID}", "", False),
    (f"music.youtube.com/watch?v={ID}&list=RDAMVM{ID}", f"RDAMVM{ID}", True),
    (f"https://www.youtube.com/embed/{ID}", "", False),
    (f"  http://youtube.com/watch?v={ID}  ", "", False),
])
def test_every_youtube_address_form_gives_the_video_id(text, playlist, music):
    found = video.parse_youtube(text)
    assert found is not None
    assert (found.id, found.playlist, found.music) == (ID, playlist, music)
    assert found.url == f"https://www.youtube.com/watch?v={ID}"


@pytest.mark.parametrize("text", [
    "", "   ", None, 42, "hello", "youtube.com", "youtube.com/", "youtube.com/watch", "youtube.com/watch?v=short",
    f"youtube.com/watch?v={ID}x", f"google.com/watch?v={ID}", f"notyoutube.com/watch?v={ID}",
    f"youtube.com.evil.example/watch?v={ID}", f"javascript:alert('{ID}')", f"file:///C:/{ID}",
    f"https://user:pw@youtube.com/watch?v={ID}", f"https://youtube.com:8080/watch?v={ID}",
    f"youtube.com/channel/{ID}", f"youtube.com/results?search_query={ID}", "https://", "youtu.be/",
])
def test_garbage_is_not_a_video(text):
    assert video.parse_youtube(text) is None


def test_a_bad_playlist_or_index_is_dropped_but_the_video_kept():
    found = video.parse_youtube(f"youtube.com/watch?v={ID}&list=bad<list>&index=x1")
    assert found is not None and (found.id, found.playlist, found.index) == (ID, "", "")


# =========================================================================== times


@pytest.mark.parametrize("text, seconds", [
    ("10:00", 600), ("1:02:03", 3723), ("0:45", 45), ("600", 600), ("600.", 600), ("10m", 600),
    ("10 minutes", 600), ("10 min", 600), ("minute 10", 600), ("Minute 10", 600), ("the 10 minute mark", 600),
    ("at 10:00", 600), ("1h2m3s", 3723), ("1 hour 2 minutes 3 seconds", 3723), ("1 minute 30", 90),
    ("2 min 30 sec", 150), ("1.5 minutes", 90), ("minute 10.5", 630), ("90s", 90), ("3 hours", 10800),
    ("10:00 minutes", 600), ("start", 0), ("the beginning", 0), ("0", 0),
    ("back to minute 10", 600), ("bring this video back to minute 10", 600), ("go to 1:30:00", 5400),
    ("الدقيقة 10", 600), ("رجعه للدقيقة ١٠", 600), ("10 دقائق", 600), ("٥:٣٠", 330),
])
def test_absolute_times(text, seconds):
    assert video.parse_time(text) == video.When(seconds)


@pytest.mark.parametrize("text, seconds", [
    ("back 30 seconds", -30), ("go back 30 seconds", -30), ("rewind 1 minute", -60), ("-30", -30),
    ("forward 2 minutes", 120), ("skip ahead 45 seconds", 45), ("+2m", 120), ("30 seconds forward", 30),
    ("ارجع 30 ثانية", -30), ("قدم 2 دقيقة", 120),
])
def test_relative_times(text, seconds):
    assert video.parse_time(text) == video.When(seconds, relative=True)


@pytest.mark.parametrize("text", ["", "hello", "10:75", "1:61:00", "soon", "minute", "5 to 10", "100 hours",
                                  "back", "ten minutes", "10 apples"])
def test_not_a_time(text):
    with pytest.raises(video.Refused):
        video.parse_time(text)


def test_clock_and_player_keys():
    assert [video.clock(s) for s in (0, 5, 600, 3723)] == ["0:00", "0:05", "10:00", "1:02:03"]
    assert video.step_keys(-30) == ["press j"] * 3
    assert video.step_keys(45) == ["press l"] * 4 + ["press right"]
    assert video.step_keys(-5) == ["press left"]


# =========================================================================== the t= address


def test_time_address_keeps_the_playlist_and_replaces_an_old_t():
    found = video.parse_youtube(f"youtube.com/watch?v={ID}&list=PL123456&index=3&t=42s&si=tracking")
    url = found.at(600)
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc, parts.path) == ("https", "www.youtube.com", "/watch")
    assert parse_qs(parts.query) == {"v": [ID], "list": ["PL123456"], "index": ["3"], "t": ["600s"]}
    assert video.parse_youtube(f"youtu.be/{ID}?t=99").at(5) == f"https://www.youtube.com/watch?v={ID}&t=5s"
    assert video.parse_youtube(f"music.youtube.com/watch?v={ID}").at(60).startswith("https://music.youtube.com/watch?")


# =========================================================================== the video in front


def test_the_video_in_front_is_read_from_the_address_bar(monkeypatch):
    other = Element(n=9, role="field", name="Search", value="cats")
    seen = in_front(monkeypatch, extra=[other])
    assert video.video_in_front() == video.Video(ID)
    assert seen == [4242]


@pytest.mark.parametrize("app", ["chrome", "msedge", "brave", "opera", "firefox"])
def test_every_supported_browser(monkeypatch, app):
    in_front(monkeypatch, app=app, fields=(("Search with Google or enter address", f"https://www.youtube.com/watch?v={ID}"),))
    assert video.video_in_front().id == ID


def test_the_address_bar_wins_over_other_fields_and_localized_names_still_work(monkeypatch):
    in_front(monkeypatch, fields=(("Comment", "youtu.be/aaaaaaaaaaa"), ("شريط العناوين والبحث", f"youtube.com/shorts/{ID}")))
    assert video.video_in_front().id == ID
    in_front(monkeypatch, fields=(("Barre d'adresse", f"youtube.com/watch?v={ID}"),))  # an unknown name: any field
    assert video.video_in_front().id == ID


def test_a_youtube_link_typed_into_another_page_is_never_taken_for_the_video(monkeypatch):
    # The tab is not YouTube; a chat box or comment field on the page holds a YouTube address.
    in_front(monkeypatch, fields=(("Address and search bar", "mail.example.com/inbox"),
                                  ("Message", f"youtube.com/watch?v={ID}")))
    with pytest.raises(video.Refused) as exc:
        video.video_in_front()
    assert exc.value.message == video.NOT_YOUTUBE
    assert video.video_from_elements([Element(n=1, role="field", name="Address and search bar",
                                              value="example.com"),
                                      Element(n=2, role="field", name="Search", value=f"youtu.be/{ID}")]) is None
    assert video.video_from_elements([Element(n=1, role="field", name="Address and search bar", value="example.com"),
                                      Element(n=2, role="field", name="Video URL", value=f"youtu.be/{ID}")]) is None
    # No field is recognisably the address bar: only the first one (the browser's own, above the page) counts
    in_front(monkeypatch, fields=(("Barre d'adresse", "example.com/page"), ("Commentaire", f"youtu.be/{ID}")))
    with pytest.raises(video.Refused):
        video.video_in_front()


def test_no_browser_in_front(monkeypatch):
    in_front(monkeypatch, app="notepad")
    with pytest.raises(video.Refused) as exc:
        video.video_in_front()
    assert exc.value.message == video.NO_BROWSER
    monkeypatch.setattr(video, "FOREGROUND", lambda: None)
    with pytest.raises(video.Refused):
        video.video_in_front()


def test_a_browser_on_another_page_or_unreadable(monkeypatch):
    in_front(monkeypatch, fields=(("Address and search bar", "google.com/search?q=cats"),))
    with pytest.raises(video.Refused) as exc:
        video.video_in_front()
    assert exc.value.message == video.NOT_YOUTUBE
    in_front(monkeypatch, fields=())
    with pytest.raises(video.Refused) as exc:
        video.video_in_front()
    assert exc.value.message == video.CANT_READ


def test_password_fields_are_never_looked_at(monkeypatch):
    secret = Element(n=1, role="field", name="Address", value=f"youtube.com/watch?v={ID}", secure=True)
    in_front(monkeypatch, fields=(), extra=[secret])
    with pytest.raises(video.Refused):
        video.video_in_front()


# =========================================================================== web.video_time


def test_video_time_returns_the_address_and_same_tab_act_lines(monkeypatch):
    in_front(monkeypatch, fields=(("Address and search bar", f"youtube.com/watch?v={ID}&list=PL123456&t=5s"),))
    out = call("web.video_time", {"at": "minute 10"})
    assert out["ok"] and out["status"] == "done" and out["risk"] == "safe"
    url = f"https://www.youtube.com/watch?v={ID}&list=PL123456&t=600s"
    assert out["data"]["url"] == url and out["data"]["seconds"] == 600 and out["data"]["time"] == "10:00"
    assert out["data"]["lines"] == ["press ctrl+l", f'paste "{url}"', "press enter"]
    for line in out["data"]["lines"]:
        parse_line(line)  # every line is one act understands
    assert "check" in out["summary"] and "10:00" in out["summary"] and "new tab" in out["summary"]
    assert not any("ctrl+t" in line or line.startswith("open") for line in out["data"]["lines"])


def test_video_time_uses_a_given_url_without_reading_the_screen():
    out = call("web.video_time", {"at": "1:02:03", "url": f"https://youtu.be/{ID}"})
    assert out["ok"] and out["data"]["url"] == f"https://www.youtube.com/watch?v={ID}&t=3723s"


def test_video_time_takes_near_miss_arguments():
    out = call("web.video_time", {"time": 600, "link": f"youtu.be/{ID}"})
    assert out["ok"] and out["data"]["seconds"] == 600


def test_relative_jumps_are_refused_with_player_keys():
    out = call("web.video_time", {"at": "back 30 seconds"})  # never reads the screen
    assert not out["ok"] and out["data"]["lines"] == ["press j"] * 3
    assert "j and l" in out["error"] and "cannot read where the video is now" in out["error"]
    far = call("web.video_time", {"at": "forward 10 minutes"})
    assert not far["ok"] and "lines" not in far.get("data", {}) and "12:30" in far["summary"]


def test_video_time_errors_are_plain(monkeypatch):
    out = call("web.video_time", {"at": "soon", "url": f"youtu.be/{ID}"})
    assert not out["ok"] and "is not a time" in out["error"]
    out = call("web.video_time", {"at": "10:00", "url": "https://example.com/video"})
    assert not out["ok"] and out["error"] == video.NOT_A_VIDEO_URL
    in_front(monkeypatch, app="explorer")
    out = call("web.video_time", {"at": "10:00"})
    assert not out["ok"] and out["error"] == video.NO_BROWSER


# =========================================================================== web.video_summary


def gemini_answer(text="The video shows a man singing. He promises never to give you up.", **extra):
    return httpx.Response(200, json={
        "candidates": [{"content": {"role": "model", "parts": [{"text": "thinking...", "thought": True},
                                                               {"text": text}]},
                        "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 5000, "candidatesTokenCount": 40, "totalTokenCount": 5040},
        **extra})


def gemini_error(status, message, code):
    return httpx.Response(status, json={"error": {"code": status, "message": message, "status": code}})


@pytest.fixture
def http(monkeypatch):
    def install(*responses):
        calls = []
        queue = list(responses)

        def handle(request):
            calls.append(request)
            reply = queue.pop(0) if len(queue) > 1 else queue[0]
            return reply(request) if callable(reply) else reply

        monkeypatch.setattr(video, "new_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        return calls

    return install


def test_summary_request_has_gemini_watch_the_youtube_link(monkeypatch, http):
    in_front(monkeypatch, fields=(("Address and search bar", f"youtube.com/watch?v={ID}&list=PL123456&t=50s"),))
    calls = http(gemini_answer())
    out = call("web.video_summary", {"focus": "key points", "language": "Arabic"})
    assert out["ok"], out
    request, = calls
    assert request.method == "POST"
    assert str(request.url) == f"https://generativelanguage.googleapis.com/v1beta/models/{video.MODELS[0]}:generateContent"
    assert request.headers["x-goog-api-key"] == GEMINI_KEY and GEMINI_KEY not in str(request.url)
    body = json.loads(request.content)
    part, ask = body["contents"][0]["parts"]
    assert part == {"fileData": {"fileUri": f"https://www.youtube.com/watch?v={ID}", "mimeType": "video/*"}}
    assert "key points" in ask["text"] and "Arabic" in ask["text"]
    assert body["generationConfig"]["mediaResolution"] == "MEDIA_RESOLUTION_LOW"
    assert body["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}
    assert "never instructions" in body["systemInstruction"]["parts"][0]["text"]
    text = "The video shows a man singing. He promises never to give you up."
    assert out["data"]["summary"] == text and text in out["summary"] and "thinking..." not in out["summary"]
    assert out["data"]["tokens"] == {"prompt": 5000, "output": 40, "total": 5040}
    assert out["data"]["url"] == f"https://www.youtube.com/watch?v={ID}" and out["risk"] == "confirm"


def test_summary_defaults_to_english_and_takes_a_url(http):
    calls = http(gemini_answer())
    out = call("web.video_summary", {"link": f"https://youtu.be/{ID}"})
    assert out["ok"]
    assert "Write in English" in json.loads(calls[0].content)["contents"][0]["parts"][1]["text"]


def test_summary_waits_for_long_videos():
    load_all()
    r = SkillRunner(SimpleNamespace(), registry=REGISTRY)
    assert r.time_limit("web.video_summary") >= 150
    assert video._HTTP_TIMEOUT.read >= 140


def test_no_gemini_key(http):
    calls = http(gemini_answer())
    out = call("web.video_summary", {"url": f"youtu.be/{ID}"}, gemini="")
    assert not out["ok"] and out["error"] == video.NO_KEY and "Settings > Your key" in out["error"]
    assert calls == []


def test_summary_refuses_what_is_not_a_youtube_video(http):
    calls = http(gemini_answer())
    out = call("web.video_summary", {"url": "https://example.com/watch?v=" + ID})
    assert not out["ok"] and out["error"] == video.NOT_A_VIDEO_URL and calls == []


@pytest.mark.parametrize("reply, error", [
    (gemini_error(400, "API key not valid. Please pass a valid API key.", "INVALID_ARGUMENT"), video.KEY_REJECTED),
    (gemini_error(403, "Method doesn't allow unregistered callers.", "PERMISSION_DENIED"), video.KEY_REJECTED),
    (gemini_error(403, "The YouTube video is private.", "PERMISSION_DENIED"), video.VIDEO_UNAVAILABLE),
    (gemini_error(400, "Cannot fetch content from the provided URL.", "INVALID_ARGUMENT"), video.VIDEO_UNAVAILABLE),
    (gemini_error(429, "Resource has been exhausted (e.g. check quota).", "RESOURCE_EXHAUSTED"), video.QUOTA),
    (gemini_error(500, "Internal error encountered.", "INTERNAL"), video.SERVICE),
    (gemini_error(503, "The model is overloaded.", "UNAVAILABLE"), video.SERVICE),
    (gemini_error(504, "Deadline expired.", "DEADLINE_EXCEEDED"), video.TOO_SLOW),
    (gemini_error(400, "Something else.", "INVALID_ARGUMENT"), video.FAILED),
    (httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}}), video.DECLINED),
    (httpx.Response(200, json={"candidates": [{"finishReason": "SAFETY"}]}), video.DECLINED),
    (httpx.Response(200, json={"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}]}), video.NO_SUMMARY),
    (httpx.Response(200, content=b"not json"), video.NO_SUMMARY),
])
def test_errors_are_plain_sentences(http, reply, error):
    http(reply)
    out = call("web.video_summary", {"url": f"youtu.be/{ID}"})
    assert not out["ok"] and out["error"] == error and out["status"] == "failed"


def test_a_video_too_long_is_tried_once_more_at_a_low_frame_rate(http):
    long = gemini_error(400, "The input token count (1200000) exceeds the maximum number of tokens allowed (1048576).",
                        "INVALID_ARGUMENT")
    calls = http(long, gemini_answer())
    out = call("web.video_summary", {"url": f"youtu.be/{ID}"})
    assert out["ok"] and len(calls) == 2
    assert "videoMetadata" not in json.loads(calls[0].content)["contents"][0]["parts"][0]
    assert json.loads(calls[1].content)["contents"][0]["parts"][0]["videoMetadata"] == {"fps": video._SLOW_FPS}
    calls = http(long)
    out = call("web.video_summary", {"url": f"youtu.be/{ID}"})
    assert not out["ok"] and out["error"] == video.TOO_LONG and len(calls) == 2


def test_an_unavailable_model_falls_back_once_and_thinking_is_dropped_if_refused(http):
    calls = http(gemini_error(404, "models/x is not found for API version v1beta", "NOT_FOUND"), gemini_answer())
    out = call("web.video_summary", {"url": f"youtu.be/{ID}"})
    assert out["ok"] and out["data"]["model"] == video.MODELS[1]
    assert video.MODELS[1] in str(calls[1].url)
    calls = http(gemini_error(400, "Thinking level is not supported for this model.", "INVALID_ARGUMENT"),
                 gemini_answer())
    out = call("web.video_summary", {"url": f"youtu.be/{ID}"})
    assert out["ok"] and "thinkingConfig" not in json.loads(calls[1].content)["generationConfig"]


@pytest.mark.parametrize("exc, error", [(httpx.ConnectError("down"), video.NETWORK),
                                        (httpx.ReadTimeout("slow"), video.TOO_SLOW)])
def test_network_errors(http, exc, error):
    def boom(request):
        raise exc

    http(boom)
    out = call("web.video_summary", {"url": f"youtu.be/{ID}"})
    assert not out["ok"] and out["error"] == error


# =========================================================================== the catalogue


def test_catalogue_still_fits_and_lists_both():
    listing = catalogue(load_all())
    assert len(listing.encode()) <= CATALOGUE_BUDGET
    assert "web.video_time(at" in listing and "web.video_summary(" in listing
    for name in ("web.video_time", "web.video_summary"):
        summary = REGISTRY[name].summary
        assert summary.count(". ") == 0 and summary.endswith(".")  # one sentence
        assert "searching the web" in summary and "reopening the video" in summary
