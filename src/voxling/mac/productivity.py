"""Run only the built-in document and note creation scripts."""

from __future__ import annotations

import re
import subprocess

from ..core.text import N_, fmt


class ProductivityError(RuntimeError):
    """A native automation error safe to display to the user."""


_TIMEOUT_SECONDS = 30
# This mapping is the only source of scripts. Command text never reaches osascript.
_CREATE_COMMANDS = {
    "com.apple.iWork.Pages": "make new document",
    "com.apple.iWork.Numbers": "make new document",
    "com.apple.iWork.Keynote": "make new document",
    "com.microsoft.Word": "make new document",
    "com.microsoft.Excel": "make new workbook",
    "com.microsoft.Powerpoint": "make new presentation",
    "com.apple.Notes": (
        'if not (exists account "On My Mac") then error number -27001\n'
        '        set draftFolder to default folder of account "On My Mac"\n'
        '        make new note at draftFolder with properties {name:"Draft", body:"<p>Draft</p>"}'
    ),
}
_SCRIPTS = {
    bundle_id: (
        f'tell application id "{bundle_id}"\n'
        "    with timeout of 25 seconds\n"
        "        activate\n"
        f"        {command}\n"
        "    end timeout\n"
        "end tell\n"
        "return"
    )
    for bundle_id, command in _CREATE_COMMANDS.items()
}
_ERROR_NUMBER = re.compile(r"\((-?\d+)\)\s*$")


def create_in_app(bundle_id: str, app_name: str) -> None:
    """Create one item in the specified allowlisted app and wait for its reply."""
    script = _SCRIPTS.get(bundle_id)
    if script is None:
        raise ProductivityError("That app does not have a local creation action.")

    timeout_message = fmt("{app} took too long to reply. Check the app before trying again.", app=app_name)
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", script],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            timeout=_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ProductivityError(timeout_message) from None
    except OSError:
        raise ProductivityError(N_("Could not start macOS Automation.")) from None

    if result.returncode == 0:
        return

    error = _ERROR_NUMBER.search(result.stderr)
    number = int(error[1]) if error else None
    if number in {-1743, -1744}:
        raise ProductivityError(
            fmt("Allow Automation for {app} in System Settings under Privacy & Security.", app=app_name)
        )
    if number == -1712:
        raise ProductivityError(timeout_message)
    if number == -27001:
        raise ProductivityError(N_('Enable the "On My Mac" account in Notes Settings to create this draft.'))
    raise ProductivityError(fmt("{app} could not confirm creation. Check the app before trying again.", app=app_name))
