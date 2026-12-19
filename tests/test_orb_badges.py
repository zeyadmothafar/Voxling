"""The small badges on the orb's rim explain themselves.

The user saw an orange circle with a lightning bolt on the orb and could not tell what it meant. Each
badge (Allow everything, private, camera) now has a small click spot over it, like the orb and the mute
button: pointing at it shows what it means in a glass tooltip, screen readers hear its name, and a
click changes it (Settings > Safety for Allow everything; private and the camera offer to turn off).
The spots cover only the badge, so the rest of the overlay stays click-through and the orb still
takes its own clicks.

Offscreen only: no window reaches the user's screen.
"""
from __future__ import annotations

import math

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from voxling.core.config import Settings
from voxling.ui import i18n
from voxling.ui.bridge import AppContext, Bridge
from voxling.ui.overlay import Overlay
from voxling.ui.overlay_hit import BADGE_HIT_DIAMETER, BADGE_WORDS, BADGES, HIT_DIAMETER, BadgeSpot

from tests.test_ui_overlay import Clock, english, offscreen, qapp  # noqa: F401 - fixtures

TIPS = {
    "allow_all": "Allow everything is on: Voxling acts without asking. Money and passwords still ask. Click to change.",
    "private": "Private conversation: nothing is saved. Click to turn it off.",
    "camera": "Voxling can see your camera. Click to turn it off.",
}


def _overlay(**settings):
    clock = Clock()
    ctx = AppContext(settings=Settings(**settings), secrets=None, bridge=Bridge())  # type: ignore[arg-type]
    ctx.register_window = lambda hwnd: None
    ov = Overlay(ctx, clock=clock, pointer=lambda: (100.0, 100.0), animations=True)
    ov.start()

    def run(ms: float = 640.0) -> None:
        for _ in range(int(ms / 16)):
            clock.t += 16
            ov.tick()

    run()
    return ov, ctx.bridge, run


def _centre(w) -> QPoint:
    return QPoint(w.width() // 2, w.height() // 2)


def test_each_badge_spot_says_what_it_means_and_takes_only_a_left_click(offscreen):
    assert set(BADGES) == {"allow_all", "private", "camera"}
    for kind in BADGES:
        spot = BadgeSpot(kind)
        try:
            clicks: list[str] = []
            spot.clicked.connect(clicks.append)
            assert spot.toolTip() == TIPS[kind] and spot.accessibleDescription() == TIPS[kind]
            assert spot.accessibleName() == BADGE_WORDS[kind][0]
            assert spot.property("voxlingGlass"), "its tooltip is Voxling's thin glass, not Windows' yellow box"
            assert spot.testAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips), "the spot is never the active window"
            assert spot.focusPolicy() == Qt.FocusPolicy.NoFocus and spot.width() == BADGE_HIT_DIAMETER
            QTest.mouseClick(spot, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, _centre(spot))
            QTest.mouseClick(spot, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(1, 1))  # off the disc (QPoint(0, 0) means the centre to QTest)
            QTest.mouseClick(spot, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, _centre(spot))
            assert clicks == [kind]
        finally:
            spot.close()
            spot.deleteLater()
    assert "Allow everything is on: Voxling acts without asking" in TIPS["allow_all"]


def test_the_words_follow_the_interface_language(offscreen):
    spot = BadgeSpot("private")
    try:
        i18n.set_language("ar")
        spot.retranslate()
        assert spot.accessibleName() == i18n.tr("Private conversation") != "Private conversation"
        assert spot.toolTip() == i18n.tr(TIPS["private"]) != TIPS["private"]
    finally:
        i18n.set_language("en")
        spot.close()
        spot.deleteLater()


def test_a_click_on_allow_everything_opens_its_place_in_settings(offscreen):
    ov, b, run = _overlay(allow_all="always")
    pages: list[str] = []
    b.showSettingsRequested.connect(pages.append)
    try:
        spot = ov.badge_spot("allow_all")
        assert spot is not None and spot.isVisible()
        # The spot sits over the painted badge.
        mon = ov.home_monitor()
        x, y, w, h = ov.badge_placement("allow_all")[1]
        assert abs(spot.x() - (mon.qt_x + x + w / 2 - spot.width() / 2)) <= 1
        assert abs(spot.y() - (mon.qt_y + y + h / 2 - spot.height() / 2)) <= 1
        QTest.mouseClick(spot, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, _centre(spot))
        assert pages == ["safety"]
        b.allowAllChanged.emit("off")
        run(200)
        assert not spot.isVisible() and not ov.allow_all_shown()
    finally:
        ov.stop()
    assert ov.badge_spot("allow_all") is None, "closed with the overlay"


def test_private_and_camera_offer_to_turn_off(offscreen):
    ov, b, run = _overlay()
    asked: list[str] = []
    b.privateRequested.connect(asked.append)
    b.cameraOffRequested.connect(lambda: asked.append("camera off"))
    try:
        assert ov.badge_spot("private") is None and ov.badge_spot("camera") is None, "made only when one shows"
        b.liveState.emit("listening", "")
        b.privateChanged.emit(True, False)
        b.liveCamera.emit(True)
        run()
        for kind, item, said in (("private", "Turn off private conversation", "off"),
                                 ("camera", "Turn off the camera", "camera off")):
            spot = ov.badge_spot(kind)
            assert spot is not None and spot.isVisible()
            QTest.mouseClick(spot, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, _centre(spot))
            menu = ov._badge_menu
            assert menu is not None and menu.isVisible() and menu.property("voxlingGlass")
            assert [a.text() for a in menu.actions()] == [item]
            assert asked == [] or asked[-1] != said, "nothing is turned off by the click alone"
            menu.actions()[0].trigger()
            assert asked[-1] == said
            menu.close()
        b.liveCamera.emit(False)
        run(200)
        assert not ov.badge_spot("camera").isVisible()
    finally:
        ov.stop()


def test_the_spots_leave_the_orb_its_click_and_follow_the_orb(offscreen):
    ov, b, run = _overlay(allow_all="session")
    toggles: list[int] = []
    b.liveToggleRequested.connect(lambda: toggles.append(1))
    try:
        b.liveState.emit("listening", "")
        b.privateChanged.emit(True, False)
        b.liveCamera.emit(True)
        run()
        hit = ov._hit
        assert hit is not None and hit.isVisible()
        hc = (hit.x() + hit.width() / 2, hit.y() + hit.height() / 2)
        for kind in BADGES:
            spot = ov.badge_spot(kind)
            sc = (spot.x() + spot.width() / 2, spot.y() + spot.height() / 2)
            gap = math.dist(hc, sc)
            # Only a sliver of the orb's rim is under a badge's spot; the orb's middle never is.
            assert gap - BADGE_HIT_DIAMETER / 2 > HIT_DIAMETER / 2 * 0.55
        QTest.mouseClick(hit, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, _centre(hit))
        assert toggles == [1], "the orb still starts and ends a conversation"
        # The orb flies to act on something: the spots go with nothing to click.
        b.pointerTarget.emit(900, 400, "Save")
        run()
        assert all(not ov.badge_spot(k).isVisible() for k in BADGES)
        assert ov.allow_all_shown(), "the badge still rides on the orb"
        b.pointerRelease.emit()
        run(2000)
        assert all(ov.badge_spot(k).isVisible() for k in BADGES), "back home, they take clicks again"
    finally:
        ov.stop()


def test_right_to_left_the_spots_follow_the_mirrored_badges(offscreen):
    try:
        i18n.set_language("ar")
        ov, b, run = _overlay(allow_all="always")
        try:
            b.liveState.emit("listening", "")
            b.privateChanged.emit(True, False)
            run()
            hit = ov._hit
            orb_x = hit.x() + hit.width() / 2
            allow, private = ov.badge_spot("allow_all"), ov.badge_spot("private")
            assert allow.x() + allow.width() / 2 < orb_x, "Allow everything on the trailing side: the left"
            assert private.x() + private.width() / 2 > orb_x, "private on the leading side: the right"
            assert allow.accessibleName() == i18n.tr("Allow everything is on") != "Allow everything is on"
        finally:
            ov.stop()
    finally:
        i18n.set_language("en")


def test_the_language_changing_retranslates_the_spots(offscreen):
    ov, b, run = _overlay(allow_all="always")
    try:
        spot = ov.badge_spot("allow_all")
        i18n.set_language("fr")
        assert spot.toolTip() == i18n.tr(TIPS["allow_all"]) != TIPS["allow_all"]
    finally:
        i18n.set_language("en")
        ov.stop()


@pytest.mark.parametrize("lead", [False, True])
def test_turning_the_camera_off_from_the_badge(lead):  # lead: the camera was on
    """The controller's slot ends in the session: back to the screen, and the model is told."""
    import asyncio

    from tests.test_live_session import make, run, until
    from tests.test_live_voice_behaviour import FakeCamera

    async def main():
        h = make(camera_allowed=True)
        contexts: list[str] = []

        async def send_context(text):
            contexts.append(text)

        h.backend.send_context = send_context
        shown: list[bool] = []
        h.ev.live_camera = shown.append  # the badge by the orb follows this
        await h.session.start()
        if lead:
            await h.session.set_camera(FakeCamera())
            assert h.session.camera_on()
        await h.session.camera_off_by_user()
        assert not h.session.camera_on()
        assert shown[-1] is False, "the badge goes"
        if lead:
            await until(lambda: any("turned the camera off" in c for c in contexts))
        await h.session.stop()
        await asyncio.sleep(0)

    run(main())
