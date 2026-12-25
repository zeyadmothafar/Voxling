"""Temporary (diagnosis of one crash on the Macs): says which test window is freed where, and runs Qt after each test.
With KEEP set, closed test windows are left to Python, as before."""
import gc
import os
import threading
import weakref

import pytest
from PySide6.QtCore import QObject, QTimer, qInstallMessageHandler
from PySide6.QtWidgets import QApplication

from tests import mac_window

gc.set_threshold(200, 2, 2)
now = ["start"]
known = {}


def say(text):
    print(f"\nWATCH {text}", flush=True)


def handler(_kind, _context, message):
    if "propagateSizeHints" not in message and "raise()" not in message:
        say(f"Qt [{threading.current_thread().name}] {now[0]}: {message[:150]}")


qInstallMessageHandler(handler)
if os.environ.get("KEEP"):
    def away(w):
        if hasattr(w, "shutdown"):
            w.shutdown()
        w.close()
    mac_window.away = away


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_logstart(nodeid, location):
    now[0] = nodeid.split("/")[-1][:100]


@pytest.hookimpl(trylast=True)
def pytest_runtest_logfinish(nodeid, location):
    for o in gc.get_objects():
        kind = type(o)
        if issubclass(kind, QObject) and id(o) not in known and (
                issubclass(kind, QTimer) or getattr(kind, "__module__", "").startswith("voxling")):
            name, born, key = kind.__name__, now[0], id(o)

            def gone(_ref, name=name, born=born, key=key):
                known.pop(key, None)
                os.write(1, f"\nWATCH freed {name} of {born} in {now[0]} on {threading.current_thread().name}\n".encode())
            known[key] = weakref.ref(o, gone)
    app = QApplication.instance()
    if app is not None:
        os.write(1, f"\nWATCH events after {now[0]}".encode())
        app.processEvents()
