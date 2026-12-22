from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from voxling.mac import browser


@pytest.mark.parametrize("text, count", [
    ("Open 5 tabs", 5),
    ("open five new blank tabs in Safari.", 5),
    ("open a new tab", 1),
    ("open 20 tabs", 20),
])
def test_parses_exact_tab_counts(text, count):
    request = browser.match_browser_request(text)
    assert request is not None
    assert browser.browser_request_targets(request) == (None,) * count


@pytest.mark.parametrize("text", [
    "open Safari",
    "open Pages",
    "open Pages.",
    "open the Pages?",
    "what are these links?",
    "please tell me about open tabs",
])
def test_leaves_unrelated_requests_available(text):
    assert browser.match_browser_request(text) is None


def test_parses_pasted_and_inline_urls_and_keeps_address_text():
    request = browser.match_browser_request(
        "Open these three URLs:\n"
        "1. https://EXAMPLE.com/a?search=One%20Two&tag=a,b#A\n"
        "2. example.org:445/x\n"
        "3. https://example.net/p"
    )
    assert request is not None
    assert browser.browser_request_targets(request) == (
        "https://example.com/a?search=One%20Two&tag=a,b#A",
        "https://example.org:445/x",
        "https://example.net/p",
    )
    request = browser.match_browser_request("open https://example.net, and https://example.com?")
    assert request is not None
    assert request.targets == ("https://example.net/", "https://example.com/?")


@pytest.mark.parametrize("text", [
    "open 0 tabs",
    "open 21 tabs",
    "open -1 tabs",
    "open 5 tabs and open Mail",
    "open these URLs",
    "open 5 websites: https://example.com/",
    "open these URLs: https://example.com/ and paste text somewhere",
    "open these URLs: https://example.com/ javascript:alert(1)",
    "open URLs: file:///tmp/test.txt",
    "open https:example.com",
    "open //example.com/",
    "open javascript:alert(1)",
    "open https://[::1]malformed/",
    "open URL: http://example.com/",
    "open URL: https://name:password@example.com/",
    "open URL: https://example.com:99999/",
    "open URL: https://example.com\\@example.net/",
    "open URL: https://example.com/\x00x",
    "open URL: https://example.com/%QQ",
    'open URL: https://example.com/"&say',
    "open URLs: " + " ".join(["https://example.com/"] * 21),
])
def test_refuses_invalid_browser_requests(text):
    with pytest.raises(browser.BrowserError):
        browser.match_browser_request(text)


def test_runs_one_fixed_script_with_positional_arguments_and_checks_receipt(monkeypatch):
    calls = []

    def run(args, **options):
        calls.append((args, options))
        return SimpleNamespace(returncode=0, stdout="ok|3|0\n")

    monkeypatch.setattr(browser.subprocess, "run", run)
    request = browser.BrowserRequest(("https://example.com/a?x=1&y=2", None, "https://example.org"))
    outcome = browser.open_browser_tabs(request)
    assert outcome.verified
    assert not outcome.remaining
    assert not outcome.can_resume
    (args, options), = calls
    assert args[:3] == ["/usr/bin/osascript", "-e", browser._OPEN_TABS]
    assert args[3:] == ["https://example.com/a?x=1&y=2", "about:blank", "https://example.org/"]
    assert "example.com" not in args[2]
    assert "count of tabs" in args[2]
    assert "URL of newTab" in args[2]
    assert "do shell script" not in args[2]
    assert options["stdin"] == subprocess.DEVNULL
    assert not options.get("shell", False)
    assert options["timeout"] <= 40


def test_resume_reviews_and_opens_only_known_untouched_targets(monkeypatch):
    replies = iter(["ready|2|-1712\n", "ok|2|0\n"])
    opens = []

    def run(args, **options):
        opens.append(args[3:])
        return SimpleNamespace(returncode=0, stdout=next(replies))

    monkeypatch.setattr(browser.subprocess, "run", run)
    request = browser.BrowserRequest((None, "https://example.org", "https://example.net", None))
    first = browser.open_browser_tabs(request)
    assert not first.verified and first.checked == 2 and first.can_resume
    assert first.remaining == ("https://example.net/", None)
    resume = browser.match_browser_request("continue opening the remaining Safari tabs")
    assert resume is not None and resume.is_resume
    assert browser.browser_request_targets(resume, first) == first.remaining

    assert browser.open_browser_tabs(resume, first).verified
    assert opens == [
        ["about:blank", "https://example.org/", "https://example.net/", "about:blank"],
        ["https://example.net/", "about:blank"],
    ]


@pytest.mark.parametrize("receipt", ["uncertain|1|0", "ok|1|0", "ready|9|0", "bad"])
def test_unverified_mutation_cannot_be_repeated_as_a_resume(monkeypatch, receipt):
    monkeypatch.setattr(browser.subprocess, "run", lambda *_, **__: SimpleNamespace(
        returncode=0, stdout=receipt,
    ))
    outcome = browser.open_browser_tabs(browser.BrowserRequest((None,) * 3))
    assert not outcome.verified
    assert not outcome.can_resume
    with pytest.raises(browser.BrowserError, match="no Safari tabs ready"):
        browser.open_browser_tabs(browser.BrowserRequest(is_resume=True), outcome)


def test_timeout_is_uncertain_and_does_not_echo_targets(monkeypatch):
    def run(args, **_):
        raise subprocess.TimeoutExpired(args, 38)

    monkeypatch.setattr(browser.subprocess, "run", run)
    outcome = browser.open_browser_tabs(browser.BrowserRequest(("https://example.org/private",)))
    assert not outcome.verified
    assert not outcome.can_resume
    assert "Look at its tab bar" in outcome.summary
    assert "private" not in outcome.summary


def test_permission_failure_before_opening_can_be_retried(monkeypatch):
    monkeypatch.setattr(browser.subprocess, "run", lambda *_, **__: SimpleNamespace(
        returncode=0, stdout="ready|0|-1743\n",
    ))
    outcome = browser.open_browser_tabs(browser.BrowserRequest((None,)))
    assert outcome.can_resume
    assert "Allow Automation for Safari" in outcome.summary


def test_native_entry_validates_all_targets_before_mutation(monkeypatch):
    monkeypatch.setattr(browser.subprocess, "run", lambda *_, **__: pytest.fail("Must validate all targets"))
    with pytest.raises(browser.BrowserError):
        browser.open_browser_tabs(browser.BrowserRequest(("https://example.org", "about:blank")))
