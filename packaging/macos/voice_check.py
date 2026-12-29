"""Let the built app knock at Voxling's real voice service with a made-up key: it must answer that it does not know the key.

A build machine has Python, and with it the certificates that a user's Mac lacks: voice worked here and failed there. So
the app runs without access to that Python, and the connection without the app's own certificates must fail: if it does
not, this machine cannot show whether voice works on a user's Mac.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import tempfile
import time
from pathlib import Path

# Where the Pythons of a build machine keep their certificates. The app has all it needs inside itself.
AS_ON_A_USERS_MAC = ('(version 1) (allow default) (deny file-read* (subpath "/Library/Frameworks/Python.framework") '
                     '(subpath "/usr/local") (subpath "/opt/homebrew"))')
TRIES = 3


def voice_check(bundle: Path) -> None:
    executable = bundle.resolve() / "Contents" / "MacOS" / "Voxling"
    for left in reversed(range(TRIES)):
        with tempfile.TemporaryDirectory(prefix="voxling-voice-check-") as profile:
            env = {"HOME": profile, "PATH": os.defpath, "QT_QPA_PLATFORM": "offscreen", "VOXLING_HOME": profile,
                   "PYTHONUNBUFFERED": "1"}
            run = subprocess.run(["/usr/bin/sandbox-exec", "-p", AS_ON_A_USERS_MAC, executable, "--voice-check"],
                                 cwd=profile, env=env, capture_output=True, text=True, timeout=120)
        print(run.stdout + run.stderr, flush=True)
        if "Without them: SSLCertVerificationError" not in run.stdout:
            why = "This machine still has certificates of its own, so the check shows nothing."
        elif run.returncode:
            why = "The built app got no proper answer from the voice service."
        else:
            print(f"Voice reaches Voxling's service from {bundle}")
            return
        if left:
            time.sleep(20)  # the service or the network may only have been slow
    raise SystemExit(why)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    voice_check(parser.parse_args().app)


if __name__ == "__main__":
    main()
