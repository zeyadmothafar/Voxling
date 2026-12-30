"""Windows settings and status (group "system").

Volume (Core Audio through comtypes), brightness (WMI for laptop panels,
DDC/CI for external monitors that support it), dark mode (HKCU registry plus a
WM_SETTINGCHANGE broadcast), Wi-Fi and Bluetooth radios (Windows.Devices.Radios
through Python WinRT when its package is installed, else through Windows
PowerShell's WinRT bridge; if neither works the right Settings page opens),
Wi-Fi status and networks in range (``netsh wlan``; never ``key=clear``, never
profiles, never passwords), power plans (``powercfg``), sleep, lock, shut down,
restart, sign out, keep-awake, Settings pages by name, and read-only facts
(battery, storage, system summary, network, date and time, displays).

Every Windows call goes through ``SystemBackend``. Tests swap it with
``set_backend(fake)`` so nothing on the real PC changes. Windows tools run
hidden (``CREATE_NO_WINDOW``) and with a timeout. Nothing here needs
administrator rights.

Helpers ``run_hidden``, ``powershell_json`` and ``winrt_wait`` are shared with
``media.py``.
"""
from __future__ import annotations

import asyncio
import base64
import ctypes
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from typing import Any, Awaitable, Callable

from ..core.text import N_, fmt
from ..win.jobs import run_in_job
from .base import FunctionSkill, Risk, SkillContext, SkillResult, register

log = logging.getLogger("voxling.skills.system")

CREATE_NO_WINDOW = 0x08000000
TOOL_TIMEOUT_S = 15.0
PS_TIMEOUT_S = 25.0


class BackendError(Exception):
    """A failure with a plain sentence for the user (already wrapped with N_()/fmt())."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


# --------------------------------------------------------------------------- hidden tools


def _sys32(name: str) -> str:
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.path.join(root, "System32", name)


def run_hidden(args: list[str], *, timeout: float = TOOL_TIMEOUT_S, encoding: str = "") -> tuple[int, str, str]:
    """Run a Windows tool without a console window. Returns (exit code, stdout, stderr).

    It runs in a Job Object: on a timeout (``subprocess.TimeoutExpired``) the tool and anything
    it started end together, and nothing it started outlives it."""
    enc = encoding or ("oem" if sys.platform == "win32" else "utf-8")
    if sys.platform != "win32":
        proc = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
        return proc.returncode, proc.stdout.decode(enc, "replace"), proc.stderr.decode(enc, "replace")
    code, out, err = run_in_job(args, timeout=timeout, stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
    return code, out.decode(enc, "replace"), err.decode(enc, "replace")


class PowerShellError(Exception):
    """PowerShell failed. ``detail`` is for code that classifies the failure; never log it."""

    def __init__(self, detail: str) -> None:
        super().__init__("PowerShell failed")
        self.detail = detail


_PS_PREAMBLE = (
    "Remove-TypeData System.Array -ErrorAction SilentlyContinue\n"  # PS 5.1 would wrap arrays as {value, Count}
    "$ErrorActionPreference = 'Stop'\n$ProgressPreference = 'SilentlyContinue'\n"
)
_PS_WINRT = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$script:asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
function Await($op, [Type]$type) {
  $t = $script:asTask.MakeGenericMethod($type).Invoke($null, @($op))
  if (-not $t.Wait(10000)) { throw 'timed out' }
  $t.Result
}
"""


def powershell_json(script: str, *, timeout: float = PS_TIMEOUT_S, winrt: bool = False) -> Any:
    """Run a Windows PowerShell 5.1 script hidden; whatever it returns comes back parsed from JSON.

    The result travels as base64 of UTF-8 JSON, so names in any language survive the console code page.
    ``winrt=True`` defines ``Await $op [ResultType]`` for WinRT async calls.
    """
    body = (
        _PS_PREAMBLE + (_PS_WINRT if winrt else "")
        + "$__r = & {\n" + script + "\n}\n"
        + "$__j = ConvertTo-Json -InputObject $__r -Compress -Depth 5\n"
        + "[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$__j))\n"
    )
    encoded = base64.b64encode(body.encode("utf-16-le")).decode("ascii")
    exe = _sys32(r"WindowsPowerShell\v1.0\powershell.exe")
    if not os.path.isfile(exe):
        exe = "powershell.exe"
    code, out, err = run_hidden(
        [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
        timeout=timeout,
    )
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if code != 0 or not lines:
        raise PowerShellError((err or out).strip()[:400])
    try:
        text = base64.b64decode(lines[-1]).decode("utf-8")
        return json.loads(text) if text.strip() else None
    except (ValueError, UnicodeDecodeError):
        raise PowerShellError("unreadable output") from None


def winrt_wait(op: Any, timeout: float = 10.0) -> Any:
    """Wait for a Python WinRT async operation (the pattern ``voxling.voice.tts`` uses)."""
    from winrt.windows.foundation import AsyncStatus

    op.wait(timeout)
    if op.status != AsyncStatus.COMPLETED:
        try:
            op.cancel()
        except Exception:
            pass
        raise BackendError(N_("Windows did not answer in time."))
    return op.get_results()


def as_list(value: Any) -> list[Any]:
    """PowerShell JSON: one item comes back bare, none comes back as null."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


# --------------------------------------------------------------------------- Core Audio (comtypes)

_audio_types: Any = None


def _com_init() -> None:
    import comtypes

    try:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    except OSError:
        pass  # this thread already has COM in another mode, which is fine


def _audio() -> Any:
    """(IMMDeviceEnumerator, IAudioEndpointVolume, CLSID) defined once, lazily."""
    global _audio_types
    if _audio_types is not None:
        return _audio_types
    from ctypes import POINTER, c_float, c_uint, c_void_p
    from ctypes.wintypes import BOOL, DWORD, LPWSTR

    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

    class IAudioEndpointVolume(IUnknown):
        _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _methods_ = [
            COMMETHOD([], HRESULT, "RegisterControlChangeNotify", (["in"], c_void_p, "pNotify")),
            COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", (["in"], c_void_p, "pNotify")),
            COMMETHOD([], HRESULT, "GetChannelCount", (["out"], POINTER(c_uint), "pnChannelCount")),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevel",
                      (["in"], c_float, "fLevelDB"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar",
                      (["in"], c_float, "fLevel"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], POINTER(c_float), "pfLevelDB")),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], POINTER(c_float), "pfLevel")),
            COMMETHOD([], HRESULT, "SetChannelVolumeLevel", (["in"], c_uint, "nChannel"),
                      (["in"], c_float, "fLevelDB"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar", (["in"], c_uint, "nChannel"),
                      (["in"], c_float, "fLevel"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetChannelVolumeLevel", (["in"], c_uint, "nChannel"),
                      (["out"], POINTER(c_float), "pfLevelDB")),
            COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar", (["in"], c_uint, "nChannel"),
                      (["out"], POINTER(c_float), "pfLevel")),
            COMMETHOD([], HRESULT, "SetMute", (["in"], BOOL, "bMute"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(BOOL), "pbMute")),
            COMMETHOD([], HRESULT, "GetVolumeStepInfo",
                      (["out"], POINTER(c_uint), "pnStep"), (["out"], POINTER(c_uint), "pnStepCount")),
            COMMETHOD([], HRESULT, "VolumeStepUp", (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "VolumeStepDown", (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "QueryHardwareSupport", (["out"], POINTER(DWORD), "pdwHardwareSupportMask")),
            COMMETHOD([], HRESULT, "GetVolumeRange", (["out"], POINTER(c_float), "pflVolumeMindB"),
                      (["out"], POINTER(c_float), "pflVolumeMaxdB"), (["out"], POINTER(c_float), "pflVolumeIncrementdB")),
        ]

    class IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [
            COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID), "iid"), (["in"], DWORD, "dwClsCtx"),
                      (["in"], c_void_p, "pActivationParams"), (["out"], POINTER(POINTER(IUnknown)), "ppInterface")),
            COMMETHOD([], HRESULT, "OpenPropertyStore", (["in"], DWORD, "stgmAccess"),
                      (["out"], POINTER(c_void_p), "ppProperties")),
            COMMETHOD([], HRESULT, "GetId", (["out"], POINTER(LPWSTR), "ppstrId")),
            COMMETHOD([], HRESULT, "GetState", (["out"], POINTER(DWORD), "pdwState")),
        ]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [
            COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], DWORD, "dataFlow"), (["in"], DWORD, "dwStateMask"),
                      (["out"], POINTER(c_void_p), "ppDevices")),
            COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], DWORD, "dataFlow"), (["in"], DWORD, "role"),
                      (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
        ]

    _audio_types = (IMMDeviceEnumerator, IAudioEndpointVolume, GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"))
    return _audio_types


def _endpoint_volume() -> Any:
    import comtypes

    _com_init()
    enum_t, vol_t, clsid = _audio()
    try:
        enum = comtypes.CoCreateInstance(clsid, enum_t, comtypes.CLSCTX_INPROC_SERVER)
        device = enum.GetDefaultAudioEndpoint(0, 0)  # eRender, eConsole: the default speakers
    except comtypes.COMError:
        raise BackendError(N_("No speakers or headphones are connected.")) from None
    return device.Activate(vol_t._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(vol_t)


# --------------------------------------------------------------------------- DDC/CI (external monitors)


def _ddc(level: int | None = None) -> list[dict[str, Any]]:
    """Read (level None) or set the brightness of every monitor that answers DDC/CI."""
    from ctypes import wintypes

    class PHYSICAL_MONITOR(ctypes.Structure):
        _fields_ = [("handle", wintypes.HANDLE), ("description", ctypes.c_wchar * 128)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    dxva2 = ctypes.WinDLL("dxva2", use_last_error=True)
    proc_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                wintypes.LPARAM)
    user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), proc_t, wintypes.LPARAM]
    dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR.argtypes = [wintypes.HMONITOR, ctypes.POINTER(wintypes.DWORD)]
    dxva2.GetPhysicalMonitorsFromHMONITOR.argtypes = [wintypes.HMONITOR, wintypes.DWORD,
                                                      ctypes.POINTER(PHYSICAL_MONITOR)]
    dxva2.GetMonitorBrightness.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.DWORD)] * 3
    dxva2.SetMonitorBrightness.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    dxva2.DestroyPhysicalMonitors.argtypes = [wintypes.DWORD, ctypes.POINTER(PHYSICAL_MONITOR)]

    hmons: list[int] = []

    def collect(hmon, _hdc, _rect, _lp):  # noqa: ANN001 - a C callback
        hmons.append(hmon)
        return True

    callback = proc_t(collect)
    user32.EnumDisplayMonitors(None, None, callback, 0)
    out: list[dict[str, Any]] = []
    number = 0
    for hmon in hmons:
        count = wintypes.DWORD(0)
        if not dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(hmon, ctypes.byref(count)) or not count.value:
            number += 1
            continue
        arr = (PHYSICAL_MONITOR * count.value)()
        if not dxva2.GetPhysicalMonitorsFromHMONITOR(hmon, count.value, arr):
            number += count.value
            continue
        try:
            for pm in arr:
                number += 1
                lo, cur, hi = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
                if not dxva2.GetMonitorBrightness(pm.handle, ctypes.byref(lo), ctypes.byref(cur), ctypes.byref(hi)):
                    continue
                span = max(1, hi.value - lo.value)
                if level is None:
                    out.append({"display": fmt("monitor {n}", n=number), "level": round((cur.value - lo.value) * 100 / span)})
                else:
                    value = lo.value + round(level * span / 100)
                    if dxva2.SetMonitorBrightness(pm.handle, value):
                        out.append({"display": fmt("monitor {n}", n=number), "level": level})
        finally:
            dxva2.DestroyPhysicalMonitors(count.value, arr)
    return out


# --------------------------------------------------------------------------- parsing (pure)

_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_KV = re.compile(r"^\s*([^:]+?)\s*:\s?(.*?)\s*$")
_PERCENT = re.compile(r"^(\d{1,3})\s*%$")


def _blocks(text: str) -> list[list[tuple[str, str]]]:
    """Groups of consecutive 'key : value' lines."""
    groups: list[list[tuple[str, str]]] = []
    current: list[tuple[str, str]] = []
    for line in text.splitlines():
        m = _KV.match(line) if line.strip() else None
        if m and not line.lstrip().lower().startswith("there "):
            current.append((m.group(1), m.group(2)))
        elif current:
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return groups


def _int(text: str) -> int | None:
    m = re.search(r"\d+", text or "")
    return int(m.group(0)) if m else None


def parse_wlan_interfaces(text: str) -> list[dict[str, Any]]:
    """``netsh wlan show interfaces`` -> one dict per Wi-Fi adapter. No BSSID, no MAC address.

    English labels are read by name; on other display languages the essentials (connected,
    network name, signal) are still found: "SSID" is not translated and the signal is the
    only value written as a percentage.
    """
    out: list[dict[str, Any]] = []
    for block in _blocks(text):
        if not any(_GUID.match(v) for _k, v in block):
            continue
        keys = {k.strip().lower(): v for k, v in block}
        signal = next((int(m.group(1)) for _k, v in block if (m := _PERCENT.match(v))), None)
        ssid = keys.get("ssid", "")
        rates = [v for k, v in block if "mbps" in k.lower()]
        state = keys.get("state", "")
        info: dict[str, Any] = {
            "adapter": block[1][1] if len(block) > 1 else block[0][1],
            "connected": bool(ssid) or state.lower() == "connected",
            "network": ssid,
            "signal_percent": signal,
        }
        for key, name in (("radio type", "radio_type"), ("authentication", "authentication"), ("band", "band"),
                          ("channel", "channel")):
            if keys.get(key):
                info[name] = keys[key]
        if not info.get("radio_type"):
            radio = next((v for _k, v in block if v.startswith("802.11")), "")
            if radio:
                info["radio_type"] = radio
        if len(rates) >= 2:
            info["receive_mbps"], info["transmit_mbps"] = _int(rates[0]), _int(rates[1])
        if state:
            info["state"] = state
        out.append(info)
    return out


_SSID_LINE = re.compile(r"^SSID\s+\d+\s*:\s?(.*?)\s*$")


def parse_wlan_networks(text: str) -> list[dict[str, Any]]:
    """``netsh wlan show networks mode=bssid`` -> networks in range, strongest first. No BSSIDs."""
    nets: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    current: dict[str, Any] | None = None
    fields = 0
    for line in text.splitlines():
        m = _SSID_LINE.match(line.strip())
        if m:
            name = m.group(1)
            key = name or f"\0hidden{len(order)}"
            current = nets.get(key)
            if current is None:
                current = {"name": name or "(hidden network)", "signal_percent": None, "secured": True}
                nets[key] = current
                order.append(key)
            fields = 0
            continue
        if current is None:
            continue
        kv = _KV.match(line)
        if not kv:
            continue
        label, value = kv.group(1).strip().lower(), kv.group(2)
        fields += 1
        pm = _PERCENT.match(value)
        if pm:
            sig = int(pm.group(1))
            if current["signal_percent"] is None or sig > current["signal_percent"]:
                current["signal_percent"] = sig
        elif label == "authentication" or (fields == 2 and "authentication" not in current):
            current["authentication"] = value
            current["secured"] = value.strip().lower() not in ("open", "offen", "ouvrir", "abierta", "aperta")
    out = [nets[k] for k in order]
    out.sort(key=lambda n: -(n["signal_percent"] or 0))
    return out


_PLAN = re.compile(
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\s+\(([^)]*)\)\s*(\*)?"
)
KNOWN_PLANS = {  # English names of the built-in plans, so localized Windows still matches them
    "381b4222-f694-41f0-9685-ff5bb260df2e": "balanced",
    "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c": "high performance",
    "a1841308-3538-4ab5-ab4c-c5a00b9b4d8f": "power saver",
    "e9a42b02-d5df-448d-aa00-03f14749eb61": "ultimate performance",
}


def parse_power_plans(text: str) -> list[dict[str, Any]]:
    """``powercfg /list`` -> [{"guid", "name", "active"}]."""
    return [
        {"guid": m.group(1).lower(), "name": m.group(2).strip(), "active": bool(m.group(3))}
        for m in _PLAN.finditer(text)
    ]


def match_plan(plans: list[dict[str, Any]], wanted: str) -> dict[str, Any] | None:
    w = " ".join(re.sub(r"[^\w ]", " ", (wanted or "").lower()).replace("plan", " ").split())
    if not w:
        return None
    w = {"performance": "high performance", "best performance": "high performance", "saver": "power saver",
         "battery saver": "power saver", "power saving": "power saver", "eco": "power saver",
         "ultimate": "ultimate performance", "normal": "balanced", "default": "balanced"}.get(w, w)
    for p in plans:
        if p["guid"] == w or p["name"].lower() == w or KNOWN_PLANS.get(p["guid"]) == w:
            return p
    hits = [p for p in plans if w in p["name"].lower() or w in KNOWN_PLANS.get(p["guid"], "")]
    return hits[0] if len(hits) == 1 else None


# --------------------------------------------------------------------------- Settings pages

SETTINGS_PAGES: dict[str, str] = {
    "settings": "ms-settings:", "home": "ms-settings:",
    "display": "ms-settings:display", "screen": "ms-settings:display", "resolution": "ms-settings:display",
    "scaling": "ms-settings:display", "night light": "ms-settings:nightlight", "brightness": "ms-settings:display",
    "multiple displays": "ms-settings:display",
    "sound": "ms-settings:sound", "audio": "ms-settings:sound", "volume": "ms-settings:sound",
    "volume mixer": "ms-settings:apps-volume",
    "bluetooth": "ms-settings:bluetooth", "devices": "ms-settings:bluetooth",
    "printers": "ms-settings:printers", "printer": "ms-settings:printers",
    "wifi": "ms-settings:network-wifi", "wi fi": "ms-settings:network-wifi", "wireless": "ms-settings:network-wifi",
    "network": "ms-settings:network-status", "internet": "ms-settings:network-status",
    "network status": "ms-settings:network-status", "ethernet": "ms-settings:network-ethernet",
    "vpn": "ms-settings:network-vpn", "airplane mode": "ms-settings:network-airplanemode",
    "flight mode": "ms-settings:network-airplanemode", "hotspot": "ms-settings:network-mobilehotspot",
    "mobile hotspot": "ms-settings:network-mobilehotspot", "proxy": "ms-settings:network-proxy",
    "radios": "ms-settings:privacy-radios",
    "apps": "ms-settings:appsfeatures", "apps and features": "ms-settings:appsfeatures",
    "installed apps": "ms-settings:appsfeatures", "uninstall": "ms-settings:appsfeatures",
    "default apps": "ms-settings:defaultapps", "startup apps": "ms-settings:startupapps",
    "startup": "ms-settings:startupapps", "optional features": "ms-settings:optionalfeatures",
    "notifications": "ms-settings:notifications",
    "focus assist": "ms-settings:quiethours", "do not disturb": "ms-settings:quiethours",
    "quiet hours": "ms-settings:quiethours", "focus": "ms-settings:quiethours",
    "power": "ms-settings:powersleep", "sleep": "ms-settings:powersleep", "power and sleep": "ms-settings:powersleep",
    "battery": "ms-settings:batterysaver", "battery saver": "ms-settings:batterysaver",
    "storage": "ms-settings:storagesense", "disk": "ms-settings:storagesense", "storage sense": "ms-settings:storagesense",
    "privacy": "ms-settings:privacy", "camera": "ms-settings:privacy-webcam", "webcam": "ms-settings:privacy-webcam",
    "microphone": "ms-settings:privacy-microphone", "mic": "ms-settings:privacy-microphone",
    "location": "ms-settings:privacy-location",
    "update": "ms-settings:windowsupdate", "updates": "ms-settings:windowsupdate",
    "windows update": "ms-settings:windowsupdate",
    "personalization": "ms-settings:personalization", "personalize": "ms-settings:personalization",
    "background": "ms-settings:personalization-background", "wallpaper": "ms-settings:personalization-background",
    "colors": "ms-settings:colors", "colours": "ms-settings:colors", "dark mode": "ms-settings:colors",
    "themes": "ms-settings:themes", "theme": "ms-settings:themes", "lock screen": "ms-settings:lockscreen",
    "start": "ms-settings:personalization-start", "start menu": "ms-settings:personalization-start",
    "taskbar": "ms-settings:taskbar", "fonts": "ms-settings:fonts",
    "mouse": "ms-settings:mousetouchpad", "touchpad": "ms-settings:devices-touchpad",
    "keyboard": "ms-settings:typing", "typing": "ms-settings:typing", "pen": "ms-settings:pen",
    "autoplay": "ms-settings:autoplay", "usb": "ms-settings:usb",
    "time": "ms-settings:dateandtime", "date": "ms-settings:dateandtime", "date and time": "ms-settings:dateandtime",
    "clock": "ms-settings:dateandtime", "time zone": "ms-settings:dateandtime",
    "language": "ms-settings:regionlanguage", "region": "ms-settings:regionformatting",
    "speech": "ms-settings:speech",
    "accounts": "ms-settings:yourinfo", "account": "ms-settings:yourinfo", "your info": "ms-settings:yourinfo",
    "sign in options": "ms-settings:signinoptions", "password": "ms-settings:signinoptions",
    "pin": "ms-settings:signinoptions", "email accounts": "ms-settings:emailandaccounts",
    "family": "ms-settings:family-group", "other users": "ms-settings:otherusers", "backup": "ms-settings:backup",
    "accessibility": "ms-settings:easeofaccess-display", "ease of access": "ms-settings:easeofaccess-display",
    "narrator": "ms-settings:easeofaccess-narrator", "magnifier": "ms-settings:easeofaccess-magnifier",
    "high contrast": "ms-settings:easeofaccess-highcontrast", "contrast themes": "ms-settings:easeofaccess-highcontrast",
    "text size": "ms-settings:easeofaccess-display", "captions": "ms-settings:easeofaccess-closedcaptioning",
    "about": "ms-settings:about", "system info": "ms-settings:about", "pc name": "ms-settings:about",
    "multitasking": "ms-settings:multitasking", "clipboard": "ms-settings:clipboard",
    "recovery": "ms-settings:recovery", "reset": "ms-settings:recovery", "activation": "ms-settings:activation",
    "troubleshoot": "ms-settings:troubleshoot", "security": "windowsdefender:", "windows security": "windowsdefender:",
    "antivirus": "windowsdefender:", "gaming": "ms-settings:gaming-gamebar", "game mode": "ms-settings:gaming-gamemode",
    "graphics": "ms-settings:display-advancedgraphics",
}


def _windows_build() -> int:
    try:
        return int(sys.getwindowsversion().build)  # type: ignore[attr-defined]
    except Exception:
        return 0


def settings_uri(page: str) -> str | None:
    """A page name ("bluetooth", "default apps", "Wi-Fi settings") -> its ms-settings: URI, or None."""
    raw = (page or "").strip()
    low = raw.lower()
    if re.fullmatch(r"ms-settings:[\w\-]*", low) or low == "windowsdefender:":
        return low
    words = re.sub(r"[^\w]+", " ", low.replace("wi-fi", "wifi").replace("&", " and ")).split()
    words = [w for w in words if w not in ("settings", "setting", "page", "the", "open", "my", "windows")] or (
        ["windows"] if "windows" in low else [])
    key = " ".join(words)
    if key in ("", "windows"):
        key = "settings"
    uri = SETTINGS_PAGES.get(key)
    if uri is None:
        hits = sorted({v for k, v in SETTINGS_PAGES.items() if key and (k.startswith(key) or key.startswith(k + " "))})
        uri = hits[0] if len(hits) == 1 else None
    if uri == "ms-settings:quiethours" and _windows_build() >= 22000:
        uri = "ms-settings:notifications"  # Windows 11 keeps Do not disturb on the Notifications page
    return uri


# --------------------------------------------------------------------------- the backend

_RADIO_KINDS = {0: "other", 1: "wifi", 2: "mobile", 3: "bluetooth", 4: "fm"}
_RADIO_STATES = {0: "unknown", 1: "on", 2: "off", 3: "disabled"}
_RADIO_ACCESS = {0: "unspecified", 1: "allowed", 2: "deniedbyuser", 3: "deniedbysystem"}
_PS_KIND = {"wifi": "wifi", "bluetooth": "bluetooth", "mobilebroadband": "mobile", "fm": "fm", "other": "other"}
_PS_RADIOS = r"""
$null = [Windows.Devices.Radios.Radio, Windows.System.Devices, ContentType=WindowsRuntime]
$null = [Windows.Devices.Radios.RadioState, Windows.System.Devices, ContentType=WindowsRuntime]
$access = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$want = '__KIND__'; $state = '__STATE__'
$out = @()
foreach ($r in $radios) {
  $res = ''
  if ($want -and ([string]$r.Kind).ToLower() -eq $want -and [string]$access -eq 'Allowed') {
    $res = [string](Await ($r.SetStateAsync([Windows.Devices.Radios.RadioState]$state)) ([Windows.Devices.Radios.RadioAccessStatus]))
  }
  $out += [pscustomobject]@{ kind = ([string]$r.Kind).ToLower(); state = ([string]$r.State).ToLower(); result = $res.ToLower() }
}
[pscustomobject]@{ access = ([string]$access).ToLower(); radios = $out }
"""
_PS_NETWORK = r"""
$p = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue | ForEach-Object {
  [pscustomobject]@{ name = [string]$_.Name; adapter = [string]$_.InterfaceAlias;
    internet = ([string]$_.IPv4Connectivity -eq 'Internet' -or [string]$_.IPv6Connectivity -eq 'Internet') } })
$a = @(Get-NetIPAddress -AddressFamily IPv4 -AddressState Preferred -ErrorAction SilentlyContinue |
  Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } | ForEach-Object {
  [pscustomobject]@{ adapter = [string]$_.InterfaceAlias; address = [string]$_.IPAddress } })
[pscustomobject]@{ profiles = $p; addresses = $a }
"""
_PS_BRIGHTNESS_GET = r"""
@(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | ForEach-Object { [int]$_.CurrentBrightness })
"""
_PS_BRIGHTNESS_SET = r"""
$m = @(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods)
foreach ($x in $m) { Invoke-CimMethod -InputObject $x -MethodName WmiSetBrightness -Arguments @{ Timeout = [uint32]0; Brightness = [byte]__LEVEL__ } | Out-Null }
$m.Count
"""


class SystemBackend:
    """Every Windows call the system skills make. Tests replace it with a fake (``set_backend``)."""

    WMI_RETRY_S = 300.0  # a desktop has no laptop panel: do not ask WMI again for this long

    def __init__(self) -> None:
        self._wmi_unsupported_until = 0.0
        self._awake_lock = threading.Lock()
        self._awake_stop: threading.Event | None = None
        self._awake_until = 0.0

    # ---- volume
    def volume_get(self) -> tuple[int, bool]:
        vol = _endpoint_volume()
        return round(float(vol.GetMasterVolumeLevelScalar()) * 100), bool(vol.GetMute())

    def volume_set(self, percent: int) -> None:
        _endpoint_volume().SetMasterVolumeLevelScalar(max(0, min(100, int(percent))) / 100.0, None)

    def mute_set(self, muted: bool) -> None:
        _endpoint_volume().SetMute(bool(muted), None)

    # ---- brightness: [{"display", "level"}]; empty means no display supports it
    def brightness_get(self) -> list[dict[str, Any]]:
        return self._wmi_brightness(None) + self._ddc_safe(None)

    def brightness_set(self, percent: int) -> list[dict[str, Any]]:
        level = max(0, min(100, int(percent)))
        return self._wmi_brightness(level) + self._ddc_safe(level)

    def _wmi_brightness(self, level: int | None) -> list[dict[str, Any]]:
        if time.monotonic() < self._wmi_unsupported_until:
            return []
        try:
            if level is None:
                found = [{"display": N_("built-in display"), "level": int(v)}
                         for v in as_list(powershell_json(_PS_BRIGHTNESS_GET))]
            else:
                n = int(powershell_json(_PS_BRIGHTNESS_SET.replace("__LEVEL__", str(level))) or 0)
                found = [{"display": N_("built-in display"), "level": level}] if n else []
        except (PowerShellError, subprocess.TimeoutExpired, ValueError, TypeError):
            found = []
        if not found:
            self._wmi_unsupported_until = time.monotonic() + self.WMI_RETRY_S
        return found

    def _ddc_safe(self, level: int | None) -> list[dict[str, Any]]:
        try:
            return _ddc(level)
        except Exception as exc:
            log.debug("DDC/CI brightness failed (%s)", type(exc).__name__)
            return []

    # ---- theme
    def theme_get(self) -> dict[str, bool | None]:
        import winreg

        out: dict[str, bool | None] = {"apps_light": None, "system_light": None}
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _PERSONALIZE) as key:
                for name, field in (("AppsUseLightTheme", "apps_light"), ("SystemUsesLightTheme", "system_light")):
                    try:
                        out[field] = bool(winreg.QueryValueEx(key, name)[0])
                    except OSError:
                        pass
        except OSError:
            pass
        return out

    def theme_set(self, dark: bool, scope: str) -> None:
        import winreg

        names = {"apps": ["AppsUseLightTheme"], "system": ["SystemUsesLightTheme"]}.get(
            scope, ["AppsUseLightTheme", "SystemUsesLightTheme"])
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _PERSONALIZE, 0, winreg.KEY_SET_VALUE) as key:
            for name in names:
                winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, 0 if dark else 1)
        self._broadcast("ImmersiveColorSet")

    @staticmethod
    def _broadcast(area: str) -> None:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        send = user32.SendMessageTimeoutW
        send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_wchar_p, wintypes.UINT,
                         wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        send.restype = ctypes.c_size_t
        result = ctypes.c_size_t(0)
        send(wintypes.HWND(0xFFFF), 0x001A, 0, area, 0x0002, 1000, ctypes.byref(result))  # SMTO_ABORTIFHUNG

    # ---- radios: {"access": "allowed"|..., "radios": [{"kind", "state", "result"}]}
    def radios(self, kind: str = "", on: bool | None = None) -> dict[str, Any]:
        try:
            import winrt.windows.devices.radios  # noqa: F401 - optional package
        except ImportError:
            return self._radios_ps(kind, on)
        return self._radios_winrt(kind, on)

    @staticmethod
    def _radios_winrt(kind: str, on: bool | None) -> dict[str, Any]:
        from winrt.windows.devices.radios import Radio, RadioState

        access = _RADIO_ACCESS.get(int(winrt_wait(Radio.request_access_async())), "unspecified")
        out = []
        for r in winrt_wait(Radio.get_radios_async()):
            k = _RADIO_KINDS.get(int(r.kind), "other")
            res = ""
            if kind and on is not None and k == kind and access == "allowed":
                res = _RADIO_ACCESS.get(int(winrt_wait(r.set_state_async(RadioState(1 if on else 2)))), "unspecified")
            out.append({"kind": k, "state": _RADIO_STATES.get(int(r.state), "unknown"), "result": res})
        return {"access": access, "radios": out}

    @staticmethod
    def _radios_ps(kind: str, on: bool | None) -> dict[str, Any]:
        ps_kind = {"wifi": "wifi", "bluetooth": "bluetooth"}.get(kind, "") if on is not None else ""
        script = _PS_RADIOS.replace("__KIND__", ps_kind).replace("__STATE__", "On" if on else "Off")
        try:
            data = powershell_json(script, winrt=True) or {}
        except (PowerShellError, subprocess.TimeoutExpired):
            raise BackendError(N_("Windows did not let Voxling read the radios.")) from None
        radios = [{"kind": _PS_KIND.get(str(r.get("kind", "")).lower(), "other"),
                   "state": str(r.get("state", "unknown")).lower(), "result": str(r.get("result") or "").lower()}
                  for r in as_list(data.get("radios"))]
        return {"access": str(data.get("access", "unspecified")).lower(), "radios": radios}

    # ---- Wi-Fi (netsh; never key=clear)
    def wlan_interfaces(self) -> str:
        return run_hidden([_sys32("netsh.exe"), "wlan", "show", "interfaces"])[1]

    def wlan_networks(self) -> str:
        return run_hidden([_sys32("netsh.exe"), "wlan", "show", "networks", "mode=bssid"])[1]

    # ---- power
    def power_plans(self) -> str:
        return run_hidden([_sys32("powercfg.exe"), "/list"])[1]

    def power_plan_set(self, guid: str) -> None:
        if not _GUID.match(guid):
            raise BackendError(N_("That is not a power plan."))
        code, _out, _err = run_hidden([_sys32("powercfg.exe"), "/setactive", guid])
        if code != 0:
            raise BackendError(N_("Windows did not switch the power plan."))

    def sleep(self) -> None:
        powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
        powrprof.SetSuspendState.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ubyte]
        if not powrprof.SetSuspendState(0, 0, 0):
            raise BackendError(N_("Windows did not go to sleep. Sleep may be turned off on this PC."))

    def lock(self) -> None:
        if not ctypes.WinDLL("user32", use_last_error=True).LockWorkStation():
            raise BackendError(N_("Windows did not lock the PC."))

    def shutdown(self, action: str) -> None:
        # /t 0 never forces apps closed: one with unsaved work can still ask the user (a timeout implies /f).
        flags = {"shutdown": ["/s", "/t", "0"], "restart": ["/r", "/t", "0"], "sign_out": ["/l"]}[action]
        code, _out, _err = run_hidden([_sys32("shutdown.exe"), *flags])
        if code != 0:
            raise BackendError(N_("Windows refused the request."))

    def keep_awake(self, minutes: int, display: bool = True) -> None:
        """Keep the PC (and the screen) awake for ``minutes``; 0 ends an earlier hold. Lasts while Voxling runs."""
        with self._awake_lock:
            if self._awake_stop is not None:
                self._awake_stop.set()
                self._awake_stop = None
                self._awake_until = 0.0
            if minutes <= 0:
                return
            stop = threading.Event()
            flags = 0x80000000 | 0x1 | (0x2 if display else 0)  # ES_CONTINUOUS | SYSTEM | DISPLAY

            def hold() -> None:
                kernel32 = ctypes.WinDLL("kernel32")
                kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
                kernel32.SetThreadExecutionState.restype = ctypes.c_uint32
                kernel32.SetThreadExecutionState(flags)
                try:
                    stop.wait(minutes * 60)
                finally:
                    kernel32.SetThreadExecutionState(0x80000000)

            self._awake_stop = stop
            self._awake_until = time.time() + minutes * 60
            threading.Thread(target=hold, name="voxling-keep-awake", daemon=True).start()

    # ---- Settings
    def open_uri(self, uri: str) -> None:
        os.startfile(uri)  # type: ignore[attr-defined]  # ShellExecute: no console window

    # ---- information
    def battery(self) -> dict[str, Any]:
        class SYSTEM_POWER_STATUS(ctypes.Structure):
            _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                        ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                        ("BatteryLifeTime", ctypes.c_uint32), ("BatteryFullLifeTime", ctypes.c_uint32)]

        status = SYSTEM_POWER_STATUS()
        if not ctypes.WinDLL("kernel32").GetSystemPowerStatus(ctypes.byref(status)):
            raise BackendError(N_("Windows did not report the battery."))
        has = not (status.BatteryFlag & 128) and status.BatteryFlag != 255
        return {
            "has_battery": has,
            "percent": status.BatteryLifePercent if has and status.BatteryLifePercent <= 100 else None,
            "plugged_in": status.ACLineStatus == 1 if status.ACLineStatus != 255 else None,
            "charging": bool(status.BatteryFlag & 8) if has else False,
            "minutes_left": status.BatteryLifeTime // 60 if has and status.BatteryLifeTime != 0xFFFFFFFF else None,
            "battery_saver": bool(status.SystemStatusFlag & 1),
        }

    def drives(self) -> list[dict[str, Any]]:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        old = ctypes.c_uint(0)
        kernel32.SetThreadErrorMode(0x0001, ctypes.byref(old))  # no "insert a disk" dialog
        try:
            mask = kernel32.GetLogicalDrives()
            out = []
            for i in range(26):
                if not mask & (1 << i):
                    continue
                root = f"{chr(65 + i)}:\\"
                kind = kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
                if kind not in (2, 3):  # removable, fixed (network drives can hang)
                    continue
                try:
                    usage = shutil.disk_usage(root)
                except OSError:
                    continue
                label = ctypes.create_unicode_buffer(261)
                kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), label, 261, None, None, None, None, 0)
                out.append({"drive": root[:2], "label": label.value, "removable": kind == 2,
                            "free_bytes": usage.free, "total_bytes": usage.total})
            return out
        finally:
            kernel32.SetThreadErrorMode(old.value, None)

    def system_summary(self) -> dict[str, Any]:
        import winreg

        def reg(path: str, name: str) -> Any:
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
                    return winreg.QueryValueEx(key, name)[0]
            except OSError:
                return None

        nt = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
        build = int(reg(nt, "CurrentBuildNumber") or reg(nt, "CurrentBuild") or _windows_build() or 0)
        product = str(reg(nt, "ProductName") or "Windows")
        if build >= 22000:
            product = product.replace("Windows 10", "Windows 11")  # Windows 11 still says 10 here

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32)] + [
                (n, ctypes.c_uint64) for n in ("total", "avail", "pagetotal", "pageavail", "virttotal", "virtavail",
                                               "extavail")]

        mem = MEMORYSTATUSEX()
        mem.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))
        kernel32.GetTickCount64.restype = ctypes.c_uint64
        return {
            "windows": product,
            "version": reg(nt, "DisplayVersion") or reg(nt, "ReleaseId"),
            "build": f"{build}.{reg(nt, 'UBR')}" if reg(nt, "UBR") is not None else str(build),
            "cpu": " ".join(str(reg(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "ProcessorNameString")
                                or "").split()) or None,
            "cpu_threads": os.cpu_count(),
            "ram_total_bytes": int(mem.total),
            "ram_free_bytes": int(mem.avail),
            "uptime_seconds": int(kernel32.GetTickCount64() // 1000),
        }

    def network_info(self) -> dict[str, Any]:
        try:
            data = powershell_json(_PS_NETWORK) or {}
            return {"profiles": as_list(data.get("profiles")), "addresses": as_list(data.get("addresses"))}
        except (PowerShellError, subprocess.TimeoutExpired):
            pass
        addresses = []
        try:  # a UDP "connect" sends nothing: it only asks Windows which address it would use
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("192.0.2.1", 9))
                addresses.append({"adapter": "", "address": s.getsockname()[0]})
        except OSError:
            pass
        return {"profiles": [], "addresses": addresses}

    def now(self) -> datetime:
        return datetime.now().astimezone()

    def displays(self) -> list[dict[str, Any]]:
        from ..win.capture import ScreenCapture

        return [{"number": d.id, "width": d.width, "height": d.height, "scale_percent": round(d.scale * 100),
                 "primary": d.primary} for d in ScreenCapture().displays()]


_PERSONALIZE = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"

_backend: Any = None


def backend() -> Any:
    global _backend
    if _backend is None:
        _backend = SystemBackend()
    return _backend


def set_backend(b: Any) -> Any:
    """Swap the backend (tests); returns the previous one. ``None`` goes back to the real one."""
    global _backend
    old, _backend = _backend, b
    return old


# --------------------------------------------------------------------------- skill plumbing


def _ok(summary: str, **data: Any) -> SkillResult:
    return SkillResult(True, summary, {k: v for k, v in data.items() if v is not None})


def _fail(message: str, **data: Any) -> SkillResult:
    return SkillResult(False, str(message), {k: v for k, v in data.items() if v is not None}, error=message)


async def _call(fn: Callable[..., Any], *args: Any) -> Any:
    return await asyncio.to_thread(fn, *args)


# The completion contract: after a change, read the setting back through the backend's own getter
# (``SkillResult.verified`` and ``seen``). A read-back that cannot run leaves the result unverified; it never
# fails the skill. Settings whose getter is slow (brightness: PowerShell/WMI and DDC/CI) or missing stay
# unverified.


async def _read_back(result: SkillResult, check: Callable[..., Awaitable[tuple[bool, str]]]) -> SkillResult:
    try:
        result.verified, result.seen = await check()
    except Exception as exc:  # noqa: BLE001 - a read-back never fails the skill
        log.info("read-back failed (%s)", type(exc).__name__)
        result.verified, result.seen = None, ""
    return result


def _with_undo(result: SkillResult, steps: list[dict[str, Any]]) -> SkillResult:
    """The earlier value comes back with these calls (``voxling.skills.undo``); not after a read-back that did
    not see the change."""
    if result.ok and result.verified is not False and steps:
        result.undo = steps
    return result


def _volume_undo(level: int, muted: bool) -> list[dict[str, Any]]:
    """Volume and mute as they were (setting the level unmutes, so mute comes second)."""
    from .undo import step

    return [step("system.volume_set", level=int(level)), step("system.mute", muted=bool(muted))]


def _volume_check(level: int, muted: bool) -> Callable[[], Awaitable[tuple[bool, str]]]:
    async def check() -> tuple[bool, str]:
        now, now_muted = await _call(backend().volume_get)
        seen = f"volume reads {now}%" + (", muted" if now_muted else "")
        return abs(int(now) - level) <= 1 and bool(now_muted) == muted, seen  # the scalar rounds to 1 point

    return check


def _obj(props: dict[str, Any] | None = None, required: list[str] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", "properties": props or {}, "additionalProperties": False}
    if required:
        out["required"] = required
    return out


def _confirm(reason: str, kind: str) -> Callable[[dict[str, Any], SkillContext], Risk]:
    def risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
        return Risk("confirm", reason, kind, permission="quit")  # sleep, shut down, restart, sign out

    return risk


def add(name: str, summary: str, params: dict[str, Any],
        run: Callable[[dict[str, Any], SkillContext], Awaitable[SkillResult]],
        describe: Callable[[dict[str, Any]], str],
        risk: Callable[[dict[str, Any], SkillContext], Risk] | None = None) -> None:
    """Register a skill whose failures always come back as a plain sentence."""

    async def do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        try:
            return await run(args, ctx)
        except BackendError as exc:
            return _fail(exc.message)
        except subprocess.TimeoutExpired:
            return _fail(N_("Windows took too long to answer."))
        except Exception as exc:  # noqa: BLE001 - the user gets a sentence, the log gets the kind
            log.warning("%s failed (%s)", name, type(exc).__name__)
            return _fail(N_("Windows did not do that. Try again, or do it in Settings."))

    register(FunctionSkill(name, summary, params, do, describe, risk))


# --------------------------------------------------------------------------- volume


async def _volume_get(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    level, muted = await _call(backend().volume_get)
    return _ok(f"Volume is {level}%" + (", muted." if muted else "."), level=level, muted=muted)


async def _volume_set(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    level = max(0, min(100, int(args["level"])))
    b = backend()
    old, muted = await _call(b.volume_get)
    await _call(b.volume_set, level)
    if muted and level > 0:
        await _call(b.mute_set, False)
    res = await _read_back(_ok(f"Volume is now {level}%" + (" and unmuted." if muted and level > 0 else "."),
                               level=level, muted=bool(muted and level == 0)),
                           _volume_check(level, bool(muted and level == 0)))
    return _with_undo(res, _volume_undo(old, muted) if (old, bool(muted)) != (level, bool(muted and level == 0))
                      else [])


async def _volume_change(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    step = int(args["step"])
    b = backend()
    old, muted = await _call(b.volume_get)
    level = max(0, min(100, old + step))
    if level != old:
        await _call(b.volume_set, level)
    unmuted = muted and step > 0
    if unmuted:
        await _call(b.mute_set, False)
    if level == old and not unmuted:
        edge = "maximum" if step > 0 else "minimum"
        return SkillResult(True, f"Volume is already at the {edge} ({level}%).", {"level": level, "muted": muted},
                           verified=True, seen=f"volume reads {level}%" + (", muted" if muted else ""))
    res = await _read_back(_ok(f"Volume is now {level}% (was {old}%)" + (" and unmuted." if unmuted else "."),
                               level=level, muted=bool(muted and not unmuted)),
                           _volume_check(level, bool(muted and not unmuted)))
    return _with_undo(res, _volume_undo(old, muted))


async def _mute(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    want = bool(args.get("muted", True))
    b = backend()
    level, muted = await _call(b.volume_get)
    if muted == want:
        return SkillResult(True, "Sound is already " + ("muted." if want else "on."), {"level": level, "muted": muted},
                           verified=True, seen="sound reads " + ("muted" if muted else "on"))
    await _call(b.mute_set, want)

    async def check() -> tuple[bool, str]:
        _now, now_muted = await _call(b.volume_get)
        return bool(now_muted) == want, "sound reads " + ("muted" if now_muted else "on")

    from .undo import step

    res = await _read_back(_ok("Sound is muted." if want else f"Sound is on, at {level}%.", level=level, muted=want),
                           check)
    return _with_undo(res, [step("system.mute", muted=bool(muted))])


# --------------------------------------------------------------------------- brightness

_NO_BRIGHTNESS = N_(
    "This display does not let Windows change its brightness. Use the buttons on the monitor, "
    "or turn on DDC/CI in the monitor's own menu."
)


def _levels(found: list[dict[str, Any]]) -> str:
    if len(found) == 1:
        return f"{found[0]['level']}%"
    return ", ".join(f"{d['display']} {d['level']}%" for d in found)


async def _brightness_get(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    found = await _call(backend().brightness_get)
    if not found:
        return _fail(_NO_BRIGHTNESS, supported=False)
    return _ok(f"Brightness is {_levels(found)}.", displays=[{"display": str(d["display"]), "level": d["level"]}
                                                              for d in found])


async def _brightness_set(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from .undo import step

    b = backend()
    found: list[dict[str, Any]] | None = None
    if "level" in args:
        level = max(0, min(100, int(args["level"])))
        try:  # the earlier level, for "Undo that"; a display that will not say leaves it without one
            found = await _call(b.brightness_get)
        except Exception:  # noqa: BLE001
            found = None
    elif "step" in args:
        found = await _call(b.brightness_get)
        if not found:
            return _fail(_NO_BRIGHTNESS, supported=False)
        level = max(0, min(100, int(found[0]["level"]) + int(args["step"])))
    else:
        return _fail(N_("Say a brightness level or how much to change it."))
    done = await _call(b.brightness_set, level)
    if not done:
        return _fail(_NO_BRIGHTNESS, supported=False)
    res = _ok(f"Brightness is now {level}%." if len(done) == 1 else f"Brightness is now {level}% on {len(done)} displays.",
              level=level, displays=len(done))
    levels = {int(d["level"]) for d in (found or []) if isinstance(d, dict) and "level" in d}
    if len(levels) == 1 and levels != {level}:  # one earlier level for every display: exact to put back
        res.undo = [step("system.brightness_set", level=levels.pop())]
    return res


def _describe_brightness(args: dict[str, Any]) -> str:
    if "level" in args:
        return f"Set the screen brightness to {args['level']}%."
    step = int(args.get("step", 0))
    return f"{'Raise' if step >= 0 else 'Lower'} the screen brightness by {abs(step)} points."


# --------------------------------------------------------------------------- theme


def _theme_words(apps_light: bool | None, system_light: bool | None) -> str:
    def w(v: bool | None) -> str:
        return "default" if v is None else ("light" if v else "dark")

    return f"apps {w(apps_light)}, Windows {w(system_light)}"


async def _theme_get(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    t = await _call(backend().theme_get)
    dark = t.get("apps_light") is False
    return _ok(f"Dark mode is {'on' if dark else 'off'} ({_theme_words(t.get('apps_light'), t.get('system_light'))}).",
               dark_mode=dark, apps_light=t.get("apps_light"), system_light=t.get("system_light"))


async def _dark_mode(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from .undo import step

    on = bool(args.get("on", True))
    scope = args.get("scope", "both")
    b = backend()
    try:
        before = await _call(b.theme_get)
    except Exception:  # noqa: BLE001 - only "Undo that" needs it
        before = {}
    await _call(b.theme_set, on, scope)
    part = {"apps": " for apps", "system": " for the taskbar and Start"}.get(scope, "")
    fields = {"apps": ["apps_light"], "system": ["system_light"]}.get(scope, ["apps_light", "system_light"])

    async def check() -> tuple[bool, str]:  # the registry values Windows reads (cheap)
        t = await _call(b.theme_get)
        return (all(t.get(f) is (not on) for f in fields),
                f"the setting reads {_theme_words(t.get('apps_light'), t.get('system_light'))}")

    res = await _read_back(_ok(f"Dark mode is now {'on' if on else 'off'}{part}. Some open apps change only when "
                               "restarted.", dark_mode=on, scope=scope), check)
    # Each part back as it was; a part Windows had no value for (its default) cannot be put back exactly.
    parts = {"apps": ["apps"], "system": ["system"]}.get(scope, ["apps", "system"])
    old = {"apps": before.get("apps_light"), "system": before.get("system_light")}
    if all(isinstance(old[p], bool) for p in parts):
        steps = [step("system.dark_mode", on=not old[p], scope=p) for p in parts if old[p] is on]
        return _with_undo(res, steps)
    return res


# --------------------------------------------------------------------------- radios

_RADIO_NAMES = {"wifi": "Wi-Fi", "bluetooth": "Bluetooth"}
_RADIO_PAGES = {"wifi": "ms-settings:network-wifi", "bluetooth": "ms-settings:bluetooth"}


async def _open_instead(kind: str, why: str) -> SkillResult:
    page = _RADIO_PAGES[kind]
    try:
        await _call(backend().open_uri, page)
    except Exception:
        return _fail(why)
    msg = fmt("{why} I opened the {radio} settings page so you can switch it there.", why=why,
              radio=_RADIO_NAMES[kind])
    return _fail(msg, opened=page)


def _radio_skill(kind: str) -> Callable[[dict[str, Any], SkillContext], Awaitable[SkillResult]]:
    name = _RADIO_NAMES[kind]

    async def run(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        on = bool(args["on"])
        b = backend()
        try:
            before = await _call(b.radios)
        except (BackendError, subprocess.TimeoutExpired):
            return await _open_instead(kind, fmt("Windows did not let Voxling switch {radio}.", radio=name))
        mine = [r for r in before["radios"] if r["kind"] == kind]
        if not mine:
            return await _open_instead(kind, fmt("Voxling found no {radio} radio that Windows lets apps switch.",
                                                 radio=name))
        if before["access"] != "allowed":
            return await _open_instead(kind, fmt(
                "Windows does not let apps switch {radio} (Settings, Privacy, Radios).", radio=name))
        want = "on" if on else "off"
        if all(r["state"] == want for r in mine):
            return SkillResult(True, f"{name} is already {want}.", {"on": on}, verified=True,
                               seen=f"the {name} radio reads {want}")
        if any(r["state"] == "disabled" for r in mine):
            return _fail(fmt("The {radio} adapter is disabled in Device Manager, so it cannot be switched on here.",
                             radio=name))
        after = await _call(b.radios, kind, on)
        now = [r for r in after["radios"] if r["kind"] == kind]
        if now and all(r["state"] == want or r["result"] == "allowed" for r in now):
            # The radios listed after the switch are the read-back; a radio that accepted the switch but
            # does not read the new state yet leaves it unconfirmed.
            res = _ok(f"{name} is now {want}.", on=on)
            if all(r["state"] == want for r in now):
                res.verified, res.seen = True, f"the {name} radio reads {want}"
            states = {r["state"] for r in mine}
            if states == {"off" if on else "on"}:  # every radio was the other way: switch them back
                from .undo import step

                res.undo = [step(f"system.{kind}", on=not on)]
            return res
        return await _open_instead(kind, fmt(N_("Windows did not switch {radio} on.") if on
                                             else N_("Windows did not switch {radio} off."), radio=name))

    return run


def _radio_risk(kind: str) -> Callable[[dict[str, Any], SkillContext], Risk]:
    reasons = {
        "wifi": N_("Turning Wi-Fi off can cut this PC's internet, including Voxling's own connection."),
        "bluetooth": N_("Turning Bluetooth off disconnects Bluetooth headphones, keyboards and mice."),
    }

    def risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
        return Risk.safe() if args.get("on") else Risk("confirm", reasons[kind], "network", permission="settings")

    return risk


# --------------------------------------------------------------------------- Wi-Fi status


async def _wifi_status(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    b = backend()
    text = await _call(b.wlan_interfaces)
    adapters = parse_wlan_interfaces(text)
    if not adapters and "location" in text.lower():  # Windows 11 24H2 and later hide Wi-Fi details without it
        return _fail(N_("Windows needs location access turned on before apps can read the Wi-Fi status."))
    if not adapters:
        return _ok("This PC has no Wi-Fi adapter (or the Wi-Fi service is off).", wifi_adapter=False)
    a = next((x for x in adapters if x["connected"]), adapters[0])
    data = {k: v for k, v in a.items() if k != "adapter"}
    if a["connected"] and a["network"]:
        sig = f", signal {a['signal_percent']}%" if a.get("signal_percent") is not None else ""
        return _ok(f"Connected to Wi-Fi network \"{a['network']}\"{sig}.", wifi_adapter=True, **data)
    if a["connected"]:
        return _ok("Wi-Fi is connected, but Windows hides the network name (location access is off).",
                   wifi_adapter=True, **data)
    radio = ""
    try:
        radios = await _call(b.radios)
        wifi = [r for r in radios["radios"] if r["kind"] == "wifi"]
        radio = wifi[0]["state"] if wifi else ""
    except Exception:
        pass
    if radio == "off":
        return _ok("Wi-Fi is off.", wifi_adapter=True, connected=False, radio="off")
    return _ok("Wi-Fi is on but not connected to a network.", wifi_adapter=True, connected=False, radio=radio or None)


async def _wifi_networks(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    text = await _call(backend().wlan_networks)
    nets = parse_wlan_networks(text)[:20]
    if not nets:
        if "location" in text.lower():
            return _fail(N_("Windows needs location access turned on before apps can list Wi-Fi networks."))
        if not parse_wlan_interfaces(await _call(backend().wlan_interfaces)):
            return _fail(N_("This PC has no Wi-Fi adapter, or the Wi-Fi service is off."))
        return _ok("No Wi-Fi networks are in range (or Wi-Fi is off).", networks=[])
    names = ", ".join(f"{n['name']} ({n['signal_percent']}%)" if n["signal_percent"] is not None else n["name"]
                      for n in nets[:8])
    return _ok(f"{len(nets)} Wi-Fi network{'s' if len(nets) != 1 else ''} in range: {names}.", networks=nets)


# --------------------------------------------------------------------------- power


async def _plans(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    plans = parse_power_plans(await _call(backend().power_plans))
    if not plans:
        return _fail(N_("Windows did not list any power plans."))
    active = next((p["name"] for p in plans if p["active"]), "")
    return _ok(f"Power plans: {', '.join(p['name'] for p in plans)}. Active: {active or 'unknown'}.",
               plans=[{"name": p["name"], "active": p["active"]} for p in plans])


async def _plan_set(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    b = backend()
    plans = parse_power_plans(await _call(b.power_plans))
    plan = match_plan(plans, args["plan"])
    if plan is None:
        names = ", ".join(p["name"] for p in plans) or "none"
        return _fail(fmt("There is no power plan called \"{plan}\". The plans are: {names}.", plan=args["plan"],
                         names=names))
    if plan["active"]:
        return SkillResult(True, f"The {plan['name']} power plan is already active.", {"plan": plan["name"]},
                           verified=True, seen=f"the active plan reads {plan['name']}")
    old = next((p for p in plans if p["active"]), None)
    await _call(b.power_plan_set, plan["guid"])

    async def check() -> tuple[bool, str]:  # powercfg /list again: fast, no PowerShell
        active = next((p for p in parse_power_plans(await _call(b.power_plans)) if p["active"]), None)
        if active is None:
            return False, "no power plan reads active"
        same = str(active.get("guid", "")).lower() == str(plan["guid"]).lower()
        return same, f"the active plan reads {active['name']}"

    res = await _read_back(_ok(f"The power plan is now {plan['name']}.", plan=plan["name"]), check)
    if old is not None and sum(1 for p in plans if p["name"].casefold() == old["name"].casefold()) == 1:
        from .undo import step

        return _with_undo(res, [step("system.power_plan_set", plan=old["name"])])
    return res


def _power_run(action: str) -> Callable[[dict[str, Any], SkillContext], Awaitable[SkillResult]]:
    async def run(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        b = backend()
        if action == "sleep":
            await _call(b.sleep)
            return _ok("The PC went to sleep.")
        if action == "lock":
            await _call(b.lock)
            return _ok("The PC is locked.")
        await _call(b.shutdown, action)
        return _ok({"shutdown": "Windows is shutting down.", "restart": "Windows is restarting.",
                    "sign_out": "Windows is signing out."}[action])

    return run


# Shutting down, restarting and signing out use kind "power", which the setting "Ask before risky
# actions" never skips: unsaved work in every app is at stake. Sleep keeps everything, so it stays "system".
_POWER_RISK = {
    "sleep": N_("The PC will go to sleep, and Voxling stops listening until it wakes."),
    "shutdown": N_("Shutting down closes every app. Work that is not saved may be lost."),
    "restart": N_("Restarting closes every app. Work that is not saved may be lost."),
    "sign_out": N_("Signing out closes every app. Work that is not saved may be lost."),
}


async def _keep_awake(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    minutes = max(0, min(720, int(args["minutes"])))
    display = bool(args.get("display", True))
    await _call(backend().keep_awake, minutes, display)
    if minutes == 0:
        return _ok("The PC can sleep normally again.", minutes=0)
    what = "The PC and the screen" if display else "The PC"
    return _ok(f"{what} will stay awake for {minutes} minute{'s' if minutes != 1 else ''} (while Voxling is running).",
               minutes=minutes)


# --------------------------------------------------------------------------- notifications and Settings


async def _dnd(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    uri = settings_uri("do not disturb") or "ms-settings:quiethours"
    await _call(backend().open_uri, uri)
    label = "Do not disturb" if uri.endswith("notifications") else "Focus assist"
    return _ok(f"Windows has no supported way for apps to switch {label}, so I opened its Settings page. "
               f"The user needs to switch it there.", opened=uri)


async def _open_settings(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    uri = settings_uri(args["page"])
    if uri is None:
        failed = _fail(fmt("Voxling does not know a Settings page called \"{page}\". Try a simpler name, such as "
                           "display, sound, Bluetooth, Wi-Fi or Windows Update.", page=args["page"]))
        # "Finish the setup in Connections" (20 Dec 2026) came here: Voxling's own Settings is another skill.
        failed.summary += (" This skill opens Windows Settings only. Voxling's own Settings (Connections, Your key, "
                           "Voice, Safety, Spending...) opens with voxling.settings; to set up a connection, call "
                           "connections.setup.")
        return failed
    await _call(backend().open_uri, uri)
    return _ok(f"Opened Settings ({uri}).", opened=uri)


# --------------------------------------------------------------------------- information


def _size(n: int) -> str:
    gb = n / 1024 ** 3
    if gb >= 1000:
        return f"{gb / 1024:.1f} TB"
    return f"{gb:.0f} GB" if gb >= 10 else f"{gb:.1f} GB"


def _duration(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    if h and m:
        return f"{h} h {m} min"
    return f"{h} h" if h else f"{m} min"


async def _battery(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    s = await _call(backend().battery)
    if not s["has_battery"]:
        return _ok("This PC has no battery; it runs on mains power.", has_battery=False)
    bits = [f"Battery is at {s['percent']}%" if s["percent"] is not None else "Battery level is unknown"]
    if s["charging"]:
        bits.append("charging")
    elif s["plugged_in"]:
        bits.append("plugged in")
    elif s["minutes_left"]:
        bits.append(f"about {_duration(s['minutes_left'])} left")
    if s.get("battery_saver"):
        bits.append("battery saver on")
    return _ok(", ".join(bits) + ".", **s)


async def _storage(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    drives = await _call(backend().drives)
    if not drives:
        return _fail(N_("Windows did not report any drives."))
    parts = [f"{d['drive']} {_size(d['free_bytes'])} free of {_size(d['total_bytes'])}" for d in drives]
    return _ok("; ".join(parts) + ".", drives=drives)


async def _info(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    s = await _call(backend().system_summary)
    up_min = s["uptime_seconds"] // 60
    days, rest = divmod(up_min, 1440)
    uptime = (f"{days} day{'s' if days != 1 else ''}, " if days else "") + _duration(rest)
    version = f" {s['version']}" if s.get("version") else ""
    cpu = f"{s['cpu']} ({s['cpu_threads']} threads)" if s.get("cpu") else f"{s['cpu_threads']} CPU threads"
    return _ok(f"{s['windows']}{version} (build {s['build']}); {cpu}; {_size(s['ram_total_bytes'])} RAM, "
               f"{_size(s['ram_free_bytes'])} free; up for {uptime}.", **s)


async def _network(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    n = await _call(backend().network_info)
    profiles, addresses = n["profiles"], n["addresses"]
    used = {p.get("adapter") for p in profiles}
    shown = [a for a in addresses if a.get("adapter") in used] or addresses
    if not profiles and not shown:
        return _ok("This PC is not connected to a network.", connected=False)
    nets = ", ".join(f"{p['name']} ({p['adapter']}{', internet' if p.get('internet') else ', no internet'})"
                     for p in profiles)
    ips = ", ".join(a["address"] for a in shown)
    summary = (f"Connected to {nets}." if nets else "Connected.") + (f" IP address: {ips}." if ips else "")
    return _ok(summary, connected=True, networks=profiles, addresses=shown)


async def _datetime(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    now = await _call(backend().now)
    off = now.strftime("%z")
    offset = f"{off[:3]}:{off[3:]}" if off else ""
    zone = now.tzname() or ""
    return _ok(f"It is {now.strftime('%A')} {now.day} {now.strftime('%B %Y')}, {now.strftime('%H:%M')}"
               f" ({zone}{', ' if zone and offset else ''}{'UTC' + offset if offset else ''}).",
               date=now.strftime("%Y-%m-%d"), time=now.strftime("%H:%M:%S"), weekday=now.strftime("%A"),
               time_zone=zone, utc_offset=offset)


async def _displays(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    ds = await _call(backend().displays)
    if not ds:
        return _fail(N_("Windows did not report any displays."))
    parts = [f"{d['width']} x {d['height']} at {d['scale_percent']}% scaling" + (" (main)" if d["primary"] else "")
             for d in ds]
    head = "1 display" if len(ds) == 1 else f"{len(ds)} displays"
    return _ok(f"{head}: {'; '.join(parts)}.", displays=ds)


# --------------------------------------------------------------------------- registration


def _register() -> None:
    nothing = _obj()
    add("system.volume_get", "Read the speaker volume (0-100) and whether sound is muted.", nothing, _volume_get,
        lambda a: "Read the volume.")
    add("system.volume_set", "Set the speaker volume to a level from 0 to 100 (unmutes if muted).",
        _obj({"level": {"type": "integer", "minimum": 0, "maximum": 100}}, ["level"]), _volume_set,
        lambda a: f"Set the volume to {a.get('level')}%.")
    add("system.volume_change", "Turn the volume up (positive step) or down (negative step) by points out of 100.",
        _obj({"step": {"type": "integer", "minimum": -100, "maximum": 100}}, ["step"]), _volume_change,
        lambda a: f"Turn the volume {'up' if int(a.get('step', 0)) >= 0 else 'down'} by {abs(int(a.get('step', 0)))}.")
    add("system.mute", "Mute (muted true) or unmute (muted false) the speakers.",
        _obj({"muted": {"type": "boolean"}}, ["muted"]), _mute,
        lambda a: "Mute the sound." if a.get("muted", True) else "Unmute the sound.")
    add("system.brightness_get", "Read the screen brightness of displays that report it (laptop panels, DDC/CI monitors).",
        nothing, _brightness_get, lambda a: "Read the screen brightness.")
    add("system.brightness_set", "Set screen brightness to a level 0-100, or change it by a step (+ or -).",
        _obj({"level": {"type": "integer", "minimum": 0, "maximum": 100},
              "step": {"type": "integer", "minimum": -100, "maximum": 100}}), _brightness_set, _describe_brightness)
    add("system.theme_get", "Read whether dark mode is on for apps and for Windows (taskbar, Start).", nothing,
        _theme_get, lambda a: "Read the dark mode setting.")
    add("system.dark_mode", "Turn dark mode on or off, for apps, for Windows (taskbar, Start), or both.",
        _obj({"on": {"type": "boolean"}, "scope": {"type": "string", "enum": ["both", "apps", "system"]}}, ["on"]),
        _dark_mode, lambda a: f"Turn dark mode {'on' if a.get('on', True) else 'off'}.")
    add("system.wifi", "Turn the Wi-Fi radio on or off.", _obj({"on": {"type": "boolean"}}, ["on"]),
        _radio_skill("wifi"), lambda a: f"Turn Wi-Fi {'on' if a.get('on') else 'off'}.", _radio_risk("wifi"))
    add("system.bluetooth", "Turn the Bluetooth radio on or off.", _obj({"on": {"type": "boolean"}}, ["on"]),
        _radio_skill("bluetooth"), lambda a: f"Turn Bluetooth {'on' if a.get('on') else 'off'}.",
        _radio_risk("bluetooth"))
    add("system.wifi_status", "Say whether Wi-Fi is connected, to which network, and the signal strength.", nothing,
        _wifi_status, lambda a: "Read the Wi-Fi status.")
    add("system.wifi_networks", "List the Wi-Fi networks in range with their signal strength (never passwords).",
        nothing, _wifi_networks, lambda a: "List the Wi-Fi networks in range.")
    add("system.power_plans", "List the power plans and which one is active.", nothing, _plans,
        lambda a: "List the power plans.")
    add("system.power_plan_set", "Switch the power plan (balanced, power saver, high performance, or a plan's name).",
        _obj({"plan": {"type": "string", "minLength": 1}}, ["plan"]), _plan_set,
        lambda a: f"Switch to the {a.get('plan')} power plan.")
    add("system.lock", "Lock the PC (the user signs back in to unlock; nothing closes).", nothing, _power_run("lock"),
        lambda a: "Lock the PC.")
    add("system.sleep", "Put the PC to sleep.", nothing, _power_run("sleep"), lambda a: "Put the PC to sleep.",
        _confirm(_POWER_RISK["sleep"], "system"))
    add("system.shutdown", "Shut the PC down.", nothing, _power_run("shutdown"), lambda a: "Shut the PC down.",
        _confirm(_POWER_RISK["shutdown"], "power"))
    add("system.restart", "Restart the PC.", nothing, _power_run("restart"), lambda a: "Restart the PC.",
        _confirm(_POWER_RISK["restart"], "power"))
    add("system.sign_out", "Sign the user out of Windows.", nothing, _power_run("sign_out"),
        lambda a: "Sign out of Windows.", _confirm(_POWER_RISK["sign_out"], "power"))
    add("system.keep_awake", "Keep the PC from sleeping for some minutes (0 ends it) while Voxling runs.",
        _obj({"minutes": {"type": "integer", "minimum": 0, "maximum": 720}, "display": {"type": "boolean"}},
             ["minutes"]), _keep_awake,
        lambda a: "Let the PC sleep normally again." if not a.get("minutes")
        else f"Keep the PC awake for {a.get('minutes')} minutes.")
    add("system.do_not_disturb", "Do not disturb / Focus assist: Windows lets no app switch it, so this opens its "
        "Settings page for the user.", _obj({"on": {"type": "boolean"}}), _dnd,
        lambda a: "Open the Do not disturb settings.")
    add("system.open_settings", "Open a Windows Settings page by name, e.g. display, sound, bluetooth, wifi, "
        "default apps, notifications, power, storage, privacy, camera, microphone, windows update, themes.",
        _obj({"page": {"type": "string", "minLength": 1}}, ["page"]), _open_settings,
        lambda a: f"Open the {a.get('page')} settings page.")
    add("system.battery", "Battery charge, whether it is charging, and time left.", nothing, _battery,
        lambda a: "Read the battery status.")
    add("system.storage", "Free and total space on each drive.", nothing, _storage, lambda a: "Read free disk space.")
    add("system.info", "Windows version, CPU, RAM and uptime.", nothing, _info,
        lambda a: "Read the system summary.")
    add("system.network", "Connected networks, whether they reach the internet, and this PC's IP addresses.", nothing,
        _network, lambda a: "Read the network status.")
    add("system.datetime", "The current date, time and time zone.", nothing, _datetime,
        lambda a: "Read the date and time.")
    add("system.displays", "Screen resolution and scaling of each display.", nothing, _displays,
        lambda a: "Read the display resolutions.")


_register()
