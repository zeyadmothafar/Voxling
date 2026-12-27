"""Every Mac module, and every shared module it uses, loads with no Windows module to be found.

The Mac bundle leaves ``voxling.win`` out (packaging/macos/voxling.spec), so an import of it anywhere on
the Mac's way is a crash that the other tests, run on Windows, would never show.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

# Third-party packages and the standard library load first, as the machine they run on. From then on it is
# "a Mac": the platform says so and nothing of Windows, or of the Windows app, can be imported.
_CHECK = """
import importlib, pkgutil, sys
import asyncio, concurrent.futures, ctypes, httpx, mcp, multiprocessing, numpy, PIL.Image, platform, sounddevice
import ssl, subprocess, tempfile, urllib.request, uuid, webbrowser, websockets, zipfile
import PySide6.QtWidgets

GONE = {"winreg", "msvcrt", "_winapi", "winsound", "comtypes", "winrt", "pythoncom", "pywintypes", "win32api", "win32com"}

class NoWindows:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in GONE or name.startswith(("voxling.win", "voxling.app", "voxling.doctor", "voxling.bench")):
            raise ImportError(f"{name} is not part of the Mac app")

for name in [n for n in sys.modules if n.split(".")[0] in GONE]:
    del sys.modules[name]
sys.meta_path.insert(0, NoWindows())
sys.platform = "darwin"
import voxling.mac
names = [m.name for m in pkgutil.iter_modules(voxling.mac.__path__)]
for name in names:
    importlib.import_module("voxling.mac." + name)
print(len(names), "modules")
# A permission question on a Mac is shown, never spoken: the voice that asks on Windows is no part of the app.
assert "voxling.brain.live.app_voice" not in sys.modules and "voxling.brain.live.tools" not in sys.modules

# What these load only when used: the shared date words, documents, key hints and settings.
import pathlib
from voxling.core import config
from voxling.mac import calendar_event, documents, jobs, pages
from voxling.ui import first_run
assert calendar_event.match_event("schedule an event tomorrow at 4pm called Review").subject == "Review"
file = pathlib.Path(sys.argv[1], "source.docx")
file.write_bytes(pages._document("Title", "https://example.com/", "One line"))
assert "One line" in documents.read_document(file).text
assert documents.export_word(documents.read_document(file), file.with_name("copy.docx"), "Another").exists()
assert len(jobs.match_local("open Notes then open Safari").steps) == 2
# Guests by name, email drafts, and summaries written into a Word file.
from voxling.core import people
from voxling.mac import summaries
from voxling.skills import summarize
people.PeopleStore().add(people.Person("Sara Ahmed", "sara@example.com"))
event = "schedule a meeting with Sara tomorrow at 4pm in Google Calendar called Review"
assert jobs.match_local(event).compose_url.endswith("add=sara@example.com")
assert "view=cm" in jobs.match_local("email Sara about lunch in Gmail").url
assert jobs.match_local("summarize the top 3 news stories into Word").count == 3
summaries.fetch_pages(())
from voxling.skills import web_tabs  # which tabs a job on Windows may look at
assert web_tabs.reach([], "read this", 0.0).how == web_tabs.NONE
assert not [name for name in sys.modules if name.startswith("voxling.win")]
from voxling.mac import plan
from voxling.ui import spending_window  # the plan's dates and percents
assert plan.vendor("voxling", "vox_x") == "gemini" and plan.plan_words(None) == ""
ctx = summaries.context(config.Settings(), "gemini", "fake")
assert summarize.provider_for(ctx) and summarize.fast_provider_for(ctx)
summary = summarize.Summary("Title", [{"style": "Normal", "text": "One line"}])
assert summaries._save(file.parent, "Summary", [(summary, "https://example.com/")]).exists()
assert first_run.looks_like_key("AIza" + "a" * 35, "gemini")
config.save_settings(config.Settings(ui_language="fr"))
assert config.load_settings().ui_language == "fr"
"""


def test_mac_modules_load_without_any_windows_module(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(SRC), "QT_QPA_PLATFORM": "offscreen", "VOXLING_HOME": str(tmp_path)}
    done = subprocess.run([sys.executable, "-c", _CHECK, str(tmp_path)], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-3000:]
    assert int(done.stdout.split()[0]) >= 32
