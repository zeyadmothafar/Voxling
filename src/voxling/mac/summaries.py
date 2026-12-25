"""Summaries of web pages, written straight into new Word files.

The pages are fetched and read as on Windows (``skills.web_read``), summarized by the provider the user picked
(``skills.summarize``), and written without Word (``skills.docx_write``). Everything it will read, and where the text
goes, is reviewed first. A page that could not be read is named, never made up.
"""
from __future__ import annotations

import asyncio
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from ..core.branding import is_subscriber
from ..core.text import N_, fmt, fmt_n, join
from .actions import MacActionError
from .browser import BrowserError, BrowserRequest, browser_request_targets
from .plan import VOXLING, vendor
from .stories import _ARABIC_MARKS, _COUNT, _NUMBERS, _public_web_page, read_front_page, read_stories

MAX_PAGES = 10
TEXT_CHARS = 12_000
ALL_S = 240.0
# "in a word" and "in one word" ask for something short, not for Word: those need "file" or "document" after them.
_WORD = r" (?:in|into|to|as) (?P<files>word|(?:(?:a|an|one|new|separate|single|different)\s)*word (?:file|document)s?" \
        r"(?: (?:for )?each)?)"
_WORD_AR = r" (?:في|إلى|الى) (?P<files>(?:ملف |ملفات |مستند |مستندات )?(?:وورد|word)(?: (?:منفصلة|منفصل|لكل \S+))?)"
_START = r"(?:please )?(?:summari[sz]e|sum up) "
_COMMANDS = (
    rf"{_START}(?:the )?(?:top |first )?{_COUNT} (?:news(?: stor(?:y|ies)| articles?| headlines?)?|stories|articles)"
    rf"(?: (?:from|on) (?:this|the current) (?:page|tab))?{_WORD}",
    rf"{_START}(?P<page>this|the current) (?:web ?)?(?:page|tab|article){_WORD}",
    rf"(?:لخص|لخّص) (?:أول |اول |أهم |اهم )?{_COUNT} (?:أخبار|اخبار|الأخبار|خبر|مقالات|مقال)(?: من هذه الصفحة)?{_WORD_AR}",
    rf"(?:لخص|لخّص) (?P<page>هذه|هذا) (?:الصفحة|المقال|المقالة){_WORD_AR}",
)
_ADDRESSES = re.compile(rf"{_START}(?P<urls>https://\S+(?:(?:,? and |[\s,]+)https://\S+)*){_WORD}", re.I)
_SEPARATE = re.compile(r"\b(?:separate|different|each)\b|منفصل|لكل")


@dataclass(frozen=True)
class Summaries:
    count: int = 0  # that many stories of the page in front; 0: that page itself, or ``urls``
    urls: tuple[str, ...] = ()
    separate: bool = False  # one Word file for each

    @property
    def title(self) -> str:
        if self.count:
            return fmt_n("Summarize {n} story from this page in Word", "Summarize {n} stories from this page in Word",
                         self.count)
        return fmt_n("Summarize {n} web page in Word", "Summarize {n} web pages in Word", len(self.urls) or 1)

    def read(self) -> tuple[tuple[str, str], ...]:
        """(title, address) of every page that is meant. Safari is only read."""
        if self.urls:
            return tuple(("", url) for url in self.urls)
        return read_stories(self.count) if self.count else (read_front_page(),)


def match_summaries(text: str) -> Summaries | None:
    """An explicit request for summaries in Word. Without "Word" it stays a question for the assistant."""
    if len(text.splitlines()) != 1:
        return None
    text = " ".join(text.split()).rstrip(".!?؟")
    given = _ADDRESSES.fullmatch(text)
    if given:
        urls = tuple(dict.fromkeys(u.rstrip(",") for u in re.findall(r"https://\S+", given["urls"], re.I)))
        if len(urls) > MAX_PAGES:
            raise MacActionError(fmt("Choose up to {n} pages.", n=MAX_PAGES))
        try:
            browser_request_targets(BrowserRequest(urls))
        except BrowserError as exc:
            raise MacActionError(str(exc)) from None
        if not all(_public_web_page(url) for url in urls):
            raise MacActionError(N_("Voxling reads public web pages only, not mail, calendars or local addresses."))
        return Summaries(urls=urls, separate=bool(_SEPARATE.search(given["files"].casefold())))
    command = text.casefold().translate(_ARABIC_MARKS)
    for pattern in _COMMANDS:
        found = re.fullmatch(pattern, command)
        if found is None:
            continue
        separate = bool(_SEPARATE.search(found["files"]))
        if "page" in found.groupdict():
            return Summaries(separate=separate)
        value = found["count"]
        count = int(value) if value.isdecimal() else _NUMBERS[value]
        if not 1 <= count <= MAX_PAGES:
            raise MacActionError(fmt("Choose up to {n} pages.", n=MAX_PAGES))
        return Summaries(count, separate=separate)
    return None


# --------------------------------------------------------------------------- the work, after the user's yes


def fetch_pages(urls: tuple[str, ...]) -> list[dict]:
    """The readable text of each page, fetched without the browser (no sign-in, no cookies)."""
    from ..skills import web_read

    items = [web_read._Item(i, url) for i, url in enumerate(urls, 1)]
    client = web_read._client()
    try:
        with ThreadPoolExecutor(max_workers=web_read.PARALLEL) as pool:
            list(pool.map(lambda item: web_read._read_one(client, item, TEXT_CHARS, frozenset()), items))
    finally:
        client.close()
    return [item.page for item in items]


def context(settings, provider: str, key: str):
    """What the shared summary writer needs: the provider picked in the window, its key and the limits."""
    from ..brain.providers import fast_spec_for, info

    engine = vendor(provider, key)
    chosen = replace(settings, provider=f"{engine}:{info(engine).default_model}", fast_provider="")
    if provider == VOXLING:
        # The quick model alone: when it fails, a second model would get the same text, and both could count in the
        # person's month. A plan has its monthly allowance, not limits in dollars.
        chosen = replace(chosen, provider=fast_spec_for(chosen.provider, chosen) or chosen.provider, spend_limit_conversation=0.0, spend_limit_day=0.0, spend_limit_month=0.0)
    return SimpleNamespace(settings=chosen, secrets=SimpleNamespace(get=lambda name: key if name in (engine, provider) else None))


def _right_to_left(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return sum("\u0590" <= c <= "\u08ff" or "\ufb1d" <= c <= "\ufefc" for c in letters) * 2 > len(letters)


def _name(title: str) -> str:
    name = " ".join(re.sub(r'[\x00-\x1f/\\:*?"<>|\u202a-\u202e\u2066-\u2069]', " ", title).split()).strip(". ")
    return name[:80].strip() or "Voxling"


def _free(folder: Path, name: str) -> Path:
    for n in range(1, 1000):
        path = folder / f"{name}{f' {n}' if n > 1 else ''}.docx"
        if not path.exists() and not path.is_symlink():
            return path
    raise OSError("no free name")


def _save(folder: Path, name: str, parts: list[tuple[object, str]]) -> Path:
    """One new Word file. It counts as saved when its text was read back from it."""
    from ..skills import docx_write

    paras: list[tuple[int | str | None, str]] = []
    for summary, url in parts:
        paras.append(("Heading 1", summary.title))
        paras += [(p.get("style"), str(p.get("text") or "")) for p in summary.paragraphs]
        paras.append((None, url))
    path = _free(folder, _name(name))
    docx_write.write(path, paras, [_right_to_left(text) for _style, text in paras], name)
    if [text for _s, text, _r in docx_write.read_paragraphs(path)] != [docx_write.clean(t) for _s, t in paras]:
        raise OSError("the file holds something else")
    return path


async def _write(pages, ctx, language, cancelled, each):
    from ..brain.providers import close_shared_clients
    from ..skills import summarize

    items = [(page.get("title") or "", page["text"]) for page in pages]
    task = asyncio.ensure_future(summarize.summarize(items, ctx, language=language, each=each))
    try:
        async with asyncio.timeout(ALL_S):
            while not task.done():
                await asyncio.wait({task}, timeout=0.1)
                if cancelled():
                    return
        task.result()
    except TimeoutError:
        pass  # the ones that came are kept
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await close_shared_clients()


def make(urls: tuple[str, ...], folder: Path, ctx, language: str, separate: bool,
         cancelled: Callable[[], bool]) -> str:
    """Read, summarize and save. Says what was saved and what was not."""
    from ..skills import summarize

    pages = fetch_pages(urls)
    if cancelled():
        raise MacActionError(N_("Stopped. Nothing was sent or saved."))
    readable = [(i, page) for i, page in enumerate(pages) if page.get("text")]
    if not readable:
        raise MacActionError(N_("Voxling could not read any of these pages, so nothing was sent or saved. A site can refuse "
                                "automatic reading or ask for a sign-in."))
    made: dict[int, object] = {}
    try:
        asyncio.run(_write([page for _i, page in readable], ctx, language, cancelled,
                           lambda n, summary: made.__setitem__(readable[n][0], summary)))
        if not made and not cancelled() and is_subscriber(ctx.secrets):
            raise summarize.Unavailable("no summary came")  # most likely the plan: say where it can be seen
    except summarize.Unavailable:
        raise MacActionError(N_("No summary could be written now. Choose API key to check your Voxling plan.")  # tr: "API key" is a button; use its translation
                             if is_subscriber(ctx.secrets) else
                             N_("No summary could be written now. Check your key and your spending limits.")) from None
    saved: list[Path] = []
    unsaved = False
    written = [(made[i], urls[i]) for i in sorted(made)]
    try:
        if separate:
            for summary, url in written:
                saved.append(_save(folder, summary.title, [(summary, url)]))
        elif written:
            saved.append(_save(folder, f"Voxling summary {date.today():%Y-%m-%d}", written))
    except OSError:
        unsaved = True
    lines = [fmt("Summarized {done} of {n} pages.", done=len(made), n=len(urls))]
    if cancelled():
        lines.insert(0, N_("Stopped."))
    if saved:
        lines.append(fmt("Saved in {folder}: {names}", folder=folder, names=", ".join(p.name for p in saved)))
    if unsaved:
        lines.append(N_("Could not save every file. Check folder access and free space."))
    missing = [(N_("Not read: {address}") if not pages[i].get("text") else N_("No summary came for: {address}"), url)
               for i, url in enumerate(urls) if i not in made]
    lines += [fmt(why, address=url) for why, url in missing]
    lines.append(N_("A model wrote these summaries. Check important facts on the page itself."))
    return join(*lines, sep="\n")
