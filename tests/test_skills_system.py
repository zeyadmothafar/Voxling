"""System skills against a fake backend. Nothing on this PC changes.

The only real Windows calls are read-only (marked ``real``): they print that the
call worked and the type of what came back, never names or addresses.
"""
from __future__ import annotations

import asyncio
import base64
import json
import sys
from datetime import datetime, timedelta, timezone

import pytest

from vayke.skills import base
from vayke.skills import system
from vayke.skills.base import SkillContext


# --------------------------------------------------------------------------- fakes and guards


class FakeBackend:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.volume = (30, False)
        self.bright: list[dict] = [{"display": "built-in display", "level": 50}]
        self.theme = {"apps_light": True, "system_light": False}
        self.radio_state = {"access": "allowed", "radios": [{"kind": "wifi", "state": "off", "result": ""},
                                                             {"kind": "bluetooth", "state": "on", "result": ""}]}
        self.radio_error: Exception | None = None
        self.interfaces = WLAN_CONNECTED
        self.networks = WLAN_NETWORKS
        self.plans = POWERCFG
        self.batt = {"has_battery": True, "percent": 64, "plugged_in": False, "charging": False,
                     "minutes_left": 135, "battery_saver": False}
        self.fail_with: Exception | None = None

    def _rec(self, *call):
        self.calls.append(call)
        if self.fail_with is not None:
            raise self.fail_with

    def volume_get(self):
        self._rec("volume_get")
        return self.volume

    def volume_set(self, level):
        self._rec("volume_set", level)
        self.volume = (level, self.volume[1])

    def mute_set(self, muted):
        self._rec("mute_set", muted)
        self.volume = (self.volume[0], muted)

    def brightness_get(self):
        self._rec("brightness_get")
        return self.bright

    def brightness_set(self, level):
        self._rec("brightness_set", level)
        return [dict(d, level=level) for d in self.bright]

    def theme_get(self):
        self._rec("theme_get")
        return self.theme

    def theme_set(self, dark, scope):
        self._rec("theme_set", dark, scope)

    def radios(self, kind="", on=None):
        self._rec("radios", kind, on)
        if self.radio_error is not None:
            raise self.radio_error
        if kind and on is not None:
            for r in self.radio_state["radios"]:
                if r["kind"] == kind:
                    r["state"], r["result"] = ("on" if on else "off"), "allowed"
        return json.loads(json.dumps(self.radio_state))

    def wlan_interfaces(self):
        self._rec("wlan_interfaces")
        return self.interfaces

    def wlan_networks(self):
        self._rec("wlan_networks")
        return self.networks

    def power_plans(self):
        self._rec("power_plans")
        return self.plans

    def power_plan_set(self, guid):
        self._rec("power_plan_set", guid)

    def sleep(self):
        self._rec("sleep")

    def lock(self):
        self._rec("lock")

    def shutdown(self, action):
        self._rec("shutdown", action)

    def keep_awake(self, minutes, display=True):
        self._rec("keep_awake", minutes, display)

    def open_uri(self, uri):
        self._rec("open_uri", uri)

    def battery(self):
        self._rec("battery")
        return self.batt

    def drives(self):
        self._rec("drives")
        return [{"drive": "C:", "label": "", "removable": False, "free_bytes": 120 * 1024 ** 3,
                 "total_bytes": 476 * 1024 ** 3}]

    def system_summary(self):
        self._rec("system_summary")
        return {"windows": "Windows 10 Pro", "version": "22H2", "build": "19045.5000", "cpu": "Some CPU",
                "cpu_threads": 8, "ram_total_bytes": 16 * 1024 ** 3, "ram_free_bytes": 6 * 1024 ** 3,
                "uptime_seconds": 90061}

    def network_info(self):
        self._rec("network_info")
        return {"profiles": [{"name": "HomeNet", "adapter": "Wi-Fi", "internet": True}],
                "addresses": [{"adapter": "Wi-Fi", "address": "192.168.1.20"},
                              {"adapter": "vEthernet", "address": "172.20.0.1"}]}

    def now(self):
        self._rec("now")
        return datetime(2026, 12, 16, 14, 5, tzinfo=timezone(timedelta(hours=2), "Egypt Standard Time"))

    def displays(self):
        self._rec("displays")
        return [{"number": 1, "width": 2560, "height": 1440, "scale_percent": 125, "primary": True},
                {"number": 2, "width": 1920, "height": 1080, "scale_percent": 100, "primary": False}]

    def names(self):
        return [c[0] for c in self.calls]


_MUTATING = ("volume_set", "mute_set", "brightness_set", "_wmi_brightness", "_ddc_safe", "theme_set", "_broadcast",
             "power_plan_set", "sleep", "lock", "shutdown", "keep_awake", "open_uri")


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    """Every test runs on a fake; any real setting change raises instead of happening."""
    def forbidden(*a, **k):
        raise AssertionError("a test tried to change a real Windows setting")

    for name in _MUTATING:
        monkeypatch.setattr(system.SystemBackend, name, forbidden)
    monkeypatch.setattr(system.SystemBackend, "radios",
                        lambda self, kind="", on=None: forbidden() if on is not None else _real_radios(self))
    f = FakeBackend()
    old = system.set_backend(f)
    yield f
    system.set_backend(old)


_real_radios = system.SystemBackend.radios  # read-only use only (kind="", on=None)


def run(name: str, **args):
    skill = base.get(name)
    assert skill is not None, name
    return asyncio.run(skill.run(args, SkillContext(settings=None)))


def risk(name: str, **args):
    return base.get(name).risk(args, SkillContext(settings=None))


# --------------------------------------------------------------------------- sample tool output

WLAN_CONNECTED = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Intel(R) Wi-Fi 6 AX201 160MHz
    GUID                   : 0a1b2c3d-1111-2222-3333-444455556666
    Physical address       : aa:bb:cc:dd:ee:ff
    State                  : connected
    SSID                   : HomeNet
    BSSID                  : 11:22:33:44:55:66
    Network type           : Infrastructure
    Radio type             : 802.11ax
    Authentication         : WPA2-Personal
    Cipher                 : CCMP
    Connection mode        : Auto Connect
    Channel                : 44
    Receive rate (Mbps)    : 1201
    Transmit rate (Mbps)   : 960
    Signal                 : 87%
    Profile                : HomeNet

    Hosted network status  : Not available
"""

WLAN_DISCONNECTED = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Intel(R) Wi-Fi 6 AX201 160MHz
    GUID                   : 0a1b2c3d-1111-2222-3333-444455556666
    Physical address       : aa:bb:cc:dd:ee:ff
    State                  : disconnected
    Radio status           : Hardware On
                             Software Off

    Hosted network status  : Not available
"""

WLAN_GERMAN = """
Es ist 1 Schnittstelle auf dem System vorhanden:

    Name                   : WLAN
    Beschreibung           : Intel(R) Wireless-AC 9560
    GUID                   : 0a1b2c3d-1111-2222-3333-444455556666
    Physische Adresse      : aa:bb:cc:dd:ee:ff
    Status                 : Verbunden
    SSID                   : Heimnetz
    BSSID                  : 11:22:33:44:55:66
    Netzwerktyp            : Infrastruktur
    Funktyp                : 802.11ac
    Authentifizierung      : WPA2-Personal
    Signal                 : 72%
"""

WLAN_NONE = "There is no wireless interface on the system.\n"

WLAN_NETWORKS = """
Interface name : Wi-Fi
There are 3 networks currently visible.

SSID 1 : HomeNet
    Network type            : Infrastructure
    Authentication          : WPA2-Personal
    Encryption              : CCMP
    BSSID 1                 : 11:22:33:44:55:66
         Signal             : 60%
         Radio type         : 802.11ax
         Channel            : 44
    BSSID 2                 : 11:22:33:44:55:67
         Signal             : 91%
         Radio type         : 802.11ax
         Channel            : 6

SSID 2 : Cafe Free
    Network type            : Infrastructure
    Authentication          : Open
    Encryption              : None
    BSSID 1                 : 22:22:33:44:55:66
         Signal             : 40%

SSID 3 :
    Network type            : Infrastructure
    Authentication          : WPA2-Personal
    Encryption              : CCMP
    BSSID 1                 : 33:22:33:44:55:66
         Signal             : 20%
"""

POWERCFG = """
Existing Power Schemes (* Active)
-----------------------------------
Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced) *
Power Scheme GUID: 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c  (High performance)
Power Scheme GUID: a1841308-3538-4ab5-ab4c-c5a00b9b4d8f  (Power saver)
Power Scheme GUID: 11111111-2222-3333-4444-555555555555  (My gaming plan)
"""

POWERCFG_FRENCH = """
Modes de gestion de l'alimentation existants (* Actif)
-----------------------------------
GUID du mode de gestion de l'alimentation : 381b4222-f694-41f0-9685-ff5bb260df2e  (Utilisation normale) *
GUID du mode de gestion de l'alimentation : 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c  (Performances élevées)
"""


# --------------------------------------------------------------------------- registration and risk

EXPECTED = {
    "system.volume_get", "system.volume_set", "system.volume_change", "system.mute", "system.brightness_get",
    "system.brightness_set", "system.theme_get", "system.dark_mode", "system.wifi", "system.bluetooth",
    "system.wifi_status", "system.wifi_networks", "system.power_plans", "system.power_plan_set", "system.lock",
    "system.sleep", "system.shutdown", "system.restart", "system.sign_out", "system.keep_awake",
    "system.do_not_disturb", "system.open_settings", "system.battery", "system.storage", "system.info",
    "system.network", "system.datetime", "system.displays",
}


def test_every_skill_is_registered_with_a_valid_shape():
    mine = {n for n in base.REGISTRY if n.startswith("system.")}
    assert mine == EXPECTED
    for name in mine:
        s = base.get(name)
        assert s.group == "system"
        assert s.summary and "\n" not in s.summary and len(s.summary) < 200
        assert s.params["type"] == "object"
        for prop in s.params["properties"].values():
            assert prop["type"] == prop["type"].lower()
        assert isinstance(s.describe({}), str)


@pytest.mark.parametrize("name, kind", [("system.shutdown", "power"), ("system.restart", "power"),
                                        ("system.sign_out", "power"), ("system.sleep", "system")])
def test_power_actions_always_ask(name, kind):
    r = risk(name)
    # "power" is never skipped by turning off "Ask before risky actions": unsaved work is at stake
    assert r.level == "confirm" and r.kind == kind and r.reason


def test_radio_off_asks_but_on_does_not():
    assert risk("system.wifi", on=False).level == "confirm"
    assert risk("system.wifi", on=False).kind == "network"
    assert "Vayke" in risk("system.wifi", on=False).reason
    assert risk("system.bluetooth", on=False).level == "confirm"
    assert risk("system.wifi", on=True).level == "safe"
    assert risk("system.bluetooth", on=True).level == "safe"


@pytest.mark.parametrize("name,args", [
    ("system.volume_set", {"level": 40}), ("system.volume_change", {"step": -10}), ("system.mute", {"muted": True}),
    ("system.brightness_set", {"level": 70}), ("system.dark_mode", {"on": True}),
    ("system.open_settings", {"page": "bluetooth"}), ("system.lock", {}), ("system.battery", {}),
    ("system.power_plan_set", {"plan": "balanced"}), ("system.keep_awake", {"minutes": 30}),
])
def test_reads_and_reversible_changes_are_safe(name, args):
    assert risk(name, **args).level == "safe"


# --------------------------------------------------------------------------- volume


def test_volume_set_and_unmute(fake):
    fake.volume = (10, True)
    r = run("system.volume_set", level=40)
    assert r.ok and r.summary == "Volume is now 40% and unmuted." and r.data == {"level": 40, "muted": False}
    assert ("volume_set", 40) in fake.calls and ("mute_set", False) in fake.calls


def test_volume_get(fake):
    fake.volume = (55, True)
    r = run("system.volume_get")
    assert r.ok and r.summary == "Volume is 55%, muted." and r.data == {"level": 55, "muted": True}


def test_volume_change_clamps_and_reports_edges(fake):
    fake.volume = (95, False)
    r = run("system.volume_change", step=10)
    assert r.ok and r.data["level"] == 100 and "was 95%" in r.summary
    r = run("system.volume_change", step=10)
    assert r.ok and "already at the maximum" in r.summary
    assert fake.names().count("volume_set") == 1


def test_mute_and_unmute(fake):
    r = run("system.mute", muted=True)
    assert r.ok and r.summary == "Sound is muted." and ("mute_set", True) in fake.calls
    r = run("system.mute", muted=True)
    assert r.summary == "Sound is already muted."
    r = run("system.mute", muted=False)
    assert r.summary == "Sound is on, at 30%."


def test_backend_error_becomes_a_plain_sentence(fake):
    fake.fail_with = system.BackendError("No speakers or headphones are connected.")
    r = run("system.volume_get")
    assert not r.ok and r.error == "No speakers or headphones are connected."


def test_unexpected_error_never_leaks_details(fake):
    fake.fail_with = RuntimeError("secret detail C:\\Users\\someone")
    r = run("system.volume_set", level=20)
    assert not r.ok and "secret" not in r.error and "Users" not in r.summary


# --------------------------------------------------------------------------- brightness


def test_brightness_on_a_desktop_monitor_is_a_plain_no(fake):
    fake.bright = []
    r = run("system.brightness_set", level=70)
    assert not r.ok and "does not let Windows change its brightness" in r.error
    r = run("system.brightness_get")
    assert not r.ok and r.data == {"supported": False}


def test_brightness_set_and_step(fake):
    r = run("system.brightness_set", level=70)
    assert r.ok and r.summary == "Brightness is now 70%." and ("brightness_set", 70) in fake.calls
    r = run("system.brightness_set", step=-60)
    assert r.ok and ("brightness_set", 0) in fake.calls
    r = run("system.brightness_get")
    assert r.ok and r.summary == "Brightness is 50%."


# --------------------------------------------------------------------------- theme


def test_dark_mode(fake):
    r = run("system.dark_mode", on=True)
    assert r.ok and ("theme_set", True, "both") in fake.calls and "Dark mode is now on" in r.summary
    run("system.dark_mode", on=False, scope="apps")
    assert ("theme_set", False, "apps") in fake.calls


def test_theme_get(fake):
    fake.theme = {"apps_light": False, "system_light": False}
    r = run("system.theme_get")
    assert r.ok and r.data["dark_mode"] is True and "apps dark, Windows dark" in r.summary


# --------------------------------------------------------------------------- radios


def test_wifi_on(fake):
    r = run("system.wifi", on=True)
    assert r.ok and r.summary == "Wi-Fi is now on."
    assert ("radios", "wifi", True) in fake.calls


def test_radio_already_in_state_does_nothing(fake):
    r = run("system.bluetooth", on=True)
    assert r.ok and r.summary == "Bluetooth is already on."
    assert all(c[1:] == ("", None) for c in fake.calls if c[0] == "radios")


def test_radios_denied_opens_settings(fake):
    fake.radio_state["access"] = "deniedbyuser"
    r = run("system.bluetooth", on=False)
    assert not r.ok and ("open_uri", "ms-settings:bluetooth") in fake.calls
    assert "Bluetooth settings page" in r.error and r.data["opened"] == "ms-settings:bluetooth"


def test_radios_unreachable_opens_settings(fake):
    fake.radio_error = system.BackendError("no")
    r = run("system.wifi", on=True)
    assert not r.ok and ("open_uri", "ms-settings:network-wifi") in fake.calls


def test_no_radio_of_that_kind(fake):
    fake.radio_state["radios"] = [{"kind": "wifi", "state": "on", "result": ""}]
    r = run("system.bluetooth", on=True)
    assert not r.ok and "no Bluetooth radio" in r.error


def test_disabled_adapter(fake):
    fake.radio_state["radios"][0]["state"] = "disabled"
    r = run("system.wifi", on=True)
    assert not r.ok and "Device Manager" in r.error


# --------------------------------------------------------------------------- Wi-Fi status


def test_parse_interfaces_has_no_hardware_addresses():
    a = system.parse_wlan_interfaces(WLAN_CONNECTED)
    assert len(a) == 1
    a = a[0]
    assert a["connected"] and a["network"] == "HomeNet" and a["signal_percent"] == 87
    assert a["radio_type"] == "802.11ax" and a["receive_mbps"] == 1201 and a["transmit_mbps"] == 960
    text = json.dumps(a)
    assert "11:22:33" not in text and "aa:bb:cc" not in text and "0a1b2c3d" not in text


def test_parse_interfaces_other_language():
    a = system.parse_wlan_interfaces(WLAN_GERMAN)[0]
    assert a["connected"] and a["network"] == "Heimnetz" and a["signal_percent"] == 72 and a["radio_type"] == "802.11ac"


def test_parse_interfaces_none():
    assert system.parse_wlan_interfaces(WLAN_NONE) == []
    assert system.parse_wlan_interfaces("") == []


def test_wifi_status_connected(fake):
    r = run("system.wifi_status")
    assert r.ok and r.summary == 'Connected to Wi-Fi network "HomeNet", signal 87%.'
    assert "adapter" not in r.data


def test_wifi_status_off(fake):
    fake.interfaces = WLAN_DISCONNECTED
    r = run("system.wifi_status")
    assert r.ok and r.summary == "Wi-Fi is off."


def test_wifi_status_no_adapter(fake):
    fake.interfaces = WLAN_NONE
    r = run("system.wifi_status")
    assert r.ok and r.data == {"wifi_adapter": False}


def test_parse_networks():
    nets = system.parse_wlan_networks(WLAN_NETWORKS)
    assert [n["name"] for n in nets] == ["HomeNet", "Cafe Free", "(hidden network)"]
    assert nets[0]["signal_percent"] == 91 and nets[0]["secured"] is True
    assert nets[1]["secured"] is False
    assert "11:22:33" not in json.dumps(nets)


def test_wifi_networks(fake):
    r = run("system.wifi_networks")
    assert r.ok and r.summary.startswith("3 Wi-Fi networks in range: HomeNet (91%)")


def test_wifi_networks_location_off(fake):
    fake.networks = "Network shell commands need location permission to access WLAN information."
    r = run("system.wifi_networks")
    assert not r.ok and "location access" in r.error


def test_wlan_commands_never_ask_for_keys(monkeypatch):
    seen: list[list[str]] = []
    monkeypatch.setattr(system, "run_hidden", lambda args, **k: (seen.append(args), (0, "", ""))[1])
    real = system.SystemBackend()
    real.wlan_interfaces()
    real.wlan_networks()
    flat = " ".join(" ".join(a) for a in seen).lower()
    assert "key=clear" not in flat and "profile" not in flat and "key" not in flat
    assert seen[0][0].lower().endswith("netsh.exe")


# --------------------------------------------------------------------------- power


def test_parse_power_plans():
    plans = system.parse_power_plans(POWERCFG)
    assert len(plans) == 4 and plans[0]["active"] and not plans[1]["active"]
    assert system.match_plan(plans, "high performance")["guid"].startswith("8c5e7fda")
    assert system.match_plan(plans, "power saver plan")["guid"].startswith("a1841308")
    assert system.match_plan(plans, "gaming")["name"] == "My gaming plan"
    assert system.match_plan(plans, "nonsense") is None


def test_localized_plans_match_english_names():
    plans = system.parse_power_plans(POWERCFG_FRENCH)
    assert system.match_plan(plans, "high performance")["name"] == "Performances élevées"
    assert system.match_plan(plans, "balanced")["active"]


def test_power_plan_set(fake):
    r = run("system.power_plan_set", plan="High performance")
    assert r.ok and ("power_plan_set", "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c") in fake.calls
    r = run("system.power_plan_set", plan="balanced")
    assert r.ok and "already active" in r.summary
    r = run("system.power_plan_set", plan="turbo")
    assert not r.ok and "Balanced" in r.error


def test_power_plans_list(fake):
    r = run("system.power_plans")
    assert r.ok and "Active: Balanced" in r.summary and len(r.data["plans"]) == 4


@pytest.mark.parametrize("name,call", [
    ("system.sleep", ("sleep",)), ("system.lock", ("lock",)), ("system.shutdown", ("shutdown", "shutdown")),
    ("system.restart", ("shutdown", "restart")), ("system.sign_out", ("shutdown", "sign_out")),
])
def test_power_actions_go_to_the_backend(fake, name, call):
    assert run(name).ok and call in fake.calls


def test_shutdown_never_forces_apps_closed(monkeypatch):
    seen: list[list[str]] = []
    monkeypatch.setattr(system, "run_hidden", lambda args, **k: (seen.append(args), (0, "", ""))[1])
    monkeypatch.setattr(system.SystemBackend, "shutdown", _real_shutdown)
    for action in ("shutdown", "restart", "sign_out"):
        system.SystemBackend().shutdown(action)
    for args in seen:
        assert args[0].lower().endswith("shutdown.exe")
        assert "/f" not in args
        if "/t" in args:
            assert args[args.index("/t") + 1] == "0"  # a timeout above 0 implies /f


_real_shutdown = system.SystemBackend.shutdown


def test_keep_awake(fake):
    r = run("system.keep_awake", minutes=45)
    assert r.ok and ("keep_awake", 45, True) in fake.calls and "45 minutes" in r.summary
    r = run("system.keep_awake", minutes=0)
    assert r.ok and "sleep normally" in r.summary


# --------------------------------------------------------------------------- Settings


@pytest.mark.parametrize("page,uri", [
    ("bluetooth", "ms-settings:bluetooth"), ("Wi-Fi settings", "ms-settings:network-wifi"),
    ("default apps", "ms-settings:defaultapps"), ("Windows Update", "ms-settings:windowsupdate"),
    ("sound", "ms-settings:sound"), ("display", "ms-settings:display"), ("camera", "ms-settings:privacy-webcam"),
    ("microphone", "ms-settings:privacy-microphone"), ("power", "ms-settings:powersleep"),
    ("storage", "ms-settings:storagesense"), ("background", "ms-settings:personalization-background"),
    ("themes", "ms-settings:themes"), ("mouse", "ms-settings:mousetouchpad"), ("time", "ms-settings:dateandtime"),
    ("Date & time", "ms-settings:dateandtime"), ("language", "ms-settings:regionlanguage"),
    ("accounts", "ms-settings:yourinfo"), ("personalization", "ms-settings:personalization"),
    ("network", "ms-settings:network-status"), ("apps", "ms-settings:appsfeatures"),
    ("privacy", "ms-settings:privacy"), ("notifications", "ms-settings:notifications"),
    ("keyboard", "ms-settings:typing"), ("settings", "ms-settings:"), ("ms-settings:nightlight", "ms-settings:nightlight"),
    ("blueto", "ms-settings:bluetooth"),
])
def test_settings_names(page, uri):
    assert system.settings_uri(page) == uri


def test_settings_unknown_name_is_none():
    assert system.settings_uri("flux capacitor") is None
    assert system.settings_uri("ms-settings:x; calc") is None


def test_do_not_disturb_page_depends_on_windows(monkeypatch):
    monkeypatch.setattr(system, "_windows_build", lambda: 19045)
    assert system.settings_uri("focus assist") == "ms-settings:quiethours"
    monkeypatch.setattr(system, "_windows_build", lambda: 22631)
    assert system.settings_uri("do not disturb") == "ms-settings:notifications"


def test_open_settings(fake):
    r = run("system.open_settings", page="bluetooth")
    assert r.ok and ("open_uri", "ms-settings:bluetooth") in fake.calls
    r = run("system.open_settings", page="flux capacitor")
    assert not r.ok and "flux capacitor" in r.error and fake.names().count("open_uri") == 1


def test_do_not_disturb_opens_its_page(fake):
    r = run("system.do_not_disturb", on=True)
    assert r.ok and fake.names() == ["open_uri"] and "Settings page" in r.summary


# --------------------------------------------------------------------------- information


def test_battery_discharging(fake):
    r = run("system.battery")
    assert r.ok and r.summary == "Battery is at 64%, about 2 h 15 min left."


def test_battery_charging_and_none(fake):
    fake.batt = dict(fake.batt, charging=True, plugged_in=True, minutes_left=None)
    assert run("system.battery").summary == "Battery is at 64%, charging."
    fake.batt = {"has_battery": False, "percent": None, "plugged_in": True, "charging": False, "minutes_left": None,
                 "battery_saver": False}
    r = run("system.battery")
    assert r.ok and "no battery" in r.summary and r.data == {"has_battery": False}


def test_storage(fake):
    r = run("system.storage")
    assert r.ok and r.summary == "C: 120 GB free of 476 GB."


def test_info(fake):
    r = run("system.info")
    assert r.ok and r.summary.startswith("Windows 10 Pro 22H2 (build 19045.5000); Some CPU (8 threads); 16 GB RAM")
    assert "1 day, 1 h 1 min" in r.summary


def test_network_prefers_connected_adapters(fake):
    r = run("system.network")
    assert r.ok and r.summary == "Connected to HomeNet (Wi-Fi, internet). IP address: 192.168.1.20."
    assert r.data["addresses"] == [{"adapter": "Wi-Fi", "address": "192.168.1.20"}]


def test_datetime(fake):
    r = run("system.datetime")
    assert r.ok and r.summary == "It is Wednesday 16 December 2026, 14:05 (Egypt Standard Time, UTC+02:00)."
    assert r.data["date"] == "2026-12-16" and r.data["utc_offset"] == "+02:00"


def test_displays(fake):
    r = run("system.displays")
    assert r.ok and r.summary == "2 displays: 2560 x 1440 at 125% scaling (main); 1920 x 1080 at 100% scaling."


# --------------------------------------------------------------------------- plumbing


def test_powershell_json_decodes_base64_utf8(monkeypatch):
    payload = base64.b64encode(json.dumps({"title": "Café ☕"}).encode("utf-8")).decode()
    seen: dict = {}

    def fake_run(args, **kw):
        seen["args"] = args
        return 0, "noise\r\n" + payload + "\r\n", ""

    monkeypatch.setattr(system, "run_hidden", fake_run)
    assert system.powershell_json("Get-Thing") == {"title": "Café ☕"}
    assert "-EncodedCommand" in seen["args"] and "-NonInteractive" in seen["args"]
    script = base64.b64decode(seen["args"][-1]).decode("utf-16-le")
    assert "Get-Thing" in script


def test_powershell_json_failure(monkeypatch):
    monkeypatch.setattr(system, "run_hidden", lambda args, **kw: (1, "", "boom"))
    with pytest.raises(system.PowerShellError):
        system.powershell_json("x")


def test_run_hidden_never_shows_a_console(monkeypatch):
    seen: dict = {}

    class Done:
        returncode, stdout, stderr = 0, b"ok", b""

    def fake_run(args, **kw):
        seen.update(kw)
        return Done()

    monkeypatch.setattr(system.subprocess, "run", fake_run)
    assert system.run_hidden(["x"], timeout=3)[1] == "ok"
    assert seen["timeout"] == 3 and seen["stdin"] is system.subprocess.DEVNULL
    if sys.platform == "win32":
        assert seen["creationflags"] & system.CREATE_NO_WINDOW


# --------------------------------------------------------------------------- real, read-only

real = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@real
@pytest.mark.audio_output
def test_real_read_volume():
    level, muted = system.SystemBackend().volume_get()
    assert 0 <= level <= 100
    print(f"read volume worked: {type(level).__name__}, {type(muted).__name__}")


@real
def test_real_read_battery():
    b = system.SystemBackend().battery()
    assert isinstance(b["has_battery"], bool)
    print(f"read battery worked: has_battery is {type(b['has_battery']).__name__}")


@real
def test_real_read_storage():
    d = system.SystemBackend().drives()
    assert d and all(x["total_bytes"] >= x["free_bytes"] >= 0 for x in d)
    print(f"read storage worked: {type(d).__name__} of {len(d)}")


@real
def test_real_read_wifi_status():
    text = system.SystemBackend().wlan_interfaces()
    adapters = system.parse_wlan_interfaces(text)
    assert isinstance(adapters, list)
    print(f"read Wi-Fi status worked: {type(adapters).__name__} of {len(adapters)}")


@real
def test_real_read_theme():
    t = system.SystemBackend().theme_get()
    assert set(t) == {"apps_light", "system_light"}
    print(f"read theme worked: {type(t['apps_light']).__name__}")


@real
@pytest.mark.desktop
def test_real_read_system_summary_and_displays():
    s = system.SystemBackend().system_summary()
    assert s["ram_total_bytes"] > 0 and s["uptime_seconds"] >= 0
    d = system.SystemBackend().displays()
    assert d and all(x["width"] > 0 for x in d)
    print(f"read system summary worked: {type(s['windows']).__name__}; displays: {len(d)}")


@real
def test_real_read_radios():
    r = system.SystemBackend().radios()  # read only: no kind, no state
    assert isinstance(r["radios"], list)
    print(f"read radios worked: {type(r['access']).__name__}, {len(r['radios'])} radios")
