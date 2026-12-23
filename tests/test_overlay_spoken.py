"""The orb's caption while Voxling speaks: calm, in place, right to left too, and only words that were heard.

The overlay is headless with a clock the test moves; no window is shown. The fonts are whatever the test run has: the
real Windows fonts are never loaded here, since that would change them for the tests that run after.
"""
from __future__ import annotations

import pytest
from PySide6.QtGui import QColor, QImage, QPainter

from voxling.core.config import Settings
from voxling.ui.overlay_paint import CAPTION_MAX_W, CAPTION_PAD_X
from voxling.ui.overlay_spoken import SETTLE_MS, lay_out

from tests.test_ui_overlay import PRIMARY, Rig, desk_source, english, qapp  # noqa: F401 (fixtures)

LONG = ("I opened your mail and started a new message to Sara. I attached the report from Monday and wrote that the "
        "numbers are final, so tell me if you want to change anything before I send it. Then I can plan the meeting "
        "and put it in your calendar for the week after the holidays.")
ARABIC = ("فتحت بريدك في Google Chrome وبدأت رسالة جديدة إلى سارة. أرفقت تقرير يوم الاثنين الساعة 10:30 وكتبت أن "
          "الأرقام نهائية، أخبرني إن أردت تغيير شيء قبل أن أرسلها.")


@pytest.fixture
def rig(qapp):  # noqa: F811
    r = Rig(pointer=(400.0, 300.0))
    begin(r)
    yield r
    r.close()


def begin(r) -> None:
    r.bridge.liveState.emit("connecting", "")
    r.bridge.liveState.emit("speaking", "")
    r.run(300)
    r.bridge.voiceCaption.emit(-1, "", 0, False)


def words_of(r):
    """What is on the glass: {(row's first character, word's first character): (left edge, strength, height on the glass)}"""
    block, place = r.overlay.caption_block("voxling"), r.overlay.caption_placement("voxling")
    if block is None or place is None:
        return {}
    x, _, w, _ = place[1]
    return {(r.overlay.spoken.lines[-1].n, row.start, word.start): ((x + w if rtl else x) + word.x0, alpha, y)
            for y, row, rtl, words in block.rows for word, alpha in words}


def talk(r, text: str, *, line: int = 0, ahead: int = 4, ms: float = 320.0, watch=None, final: bool = True) -> None:
    """The voice says ``text`` a word at a time; the caption knows ``ahead`` words more than were heard."""
    words = text.split(" ")
    for i in range(1, len(words) + 1):
        known, heard = " ".join(words[: i + ahead]), " ".join(words[:i])
        r.bridge.voiceCaption.emit(line, known, len(heard), final and i == len(words))
        for _ in range(round(ms / 16)):
            r.run(16, step=16)
            if watch is not None:
                watch()


# --------------------------------------------------------------------------- calm


@pytest.mark.parametrize("text", [LONG, ARABIC], ids=["english", "arabic"])
def test_words_on_the_screen_stay_where_they_are(rig, text):
    before: dict = {}
    widths, rows, rolls = set(), set(), 0

    def watch() -> None:
        nonlocal before, rolls
        now = words_of(rig)
        if not now:
            return
        widths.add(round(rig.overlay.caption_placement("voxling")[1][2], 1))
        rows.add(len({k[1] for k in now if now[k][2] > -1.0}))
        for key, (x, alpha, y) in before.items():
            if key in now:
                assert abs(now[key][0] - x) < 0.6, "no word moves sideways"
                assert now[key][1] >= alpha - 1e-6, "no word gets fainter"
                assert now[key][2] <= y + 0.01, "rows only go up"
                rolls += now[key][2] < y - 0.01
            else:
                assert y < 1.0, "a word leaves only over the top"
        before = now

    talk(rig, text, watch=watch)
    assert widths == {CAPTION_MAX_W}, "the glass keeps its width"
    assert max(rows) <= 3 and rolls, "two rows, and a third while one rolls out"


def test_only_words_that_were_heard_are_on_the_glass(rig):
    rig.bridge.voiceCaption.emit(0, "The password for the guest network is on the back.", 12, False)
    rig.run(600)
    assert rig.overlay.caption_block("voxling").text == "The password"
    everything = lay_out("The password for the guest network is on the back.", 524.0)
    assert len(everything.rows[0].words) == 10 and len(words_of(rig)) == 2


def test_a_word_fades_in_and_reaches_full_strength(rig):
    rig.bridge.voiceCaption.emit(0, "Your mail is open now.", 4, False)
    rig.run(600)
    rig.bridge.voiceCaption.emit(0, "Your mail is open now.", 9, False)
    seen = []
    for _ in range(14):
        rig.run(16, step=16)
        seen.append(sorted(words_of(rig).items())[1][1][1])
    assert 0.0 < seen[0] < 1.0 and seen == sorted(seen) and seen[-1] == 1.0
    assert sorted(words_of(rig).items())[0][1][1] == 1.0, "the first word is not drawn anew"


def test_a_short_sentence_gets_a_short_glass_and_the_next_one_widens_it_in_the_pause(rig):
    text = "Your mail is open. I am looking for the last message from Sara about the"
    rig.bridge.voiceCaption.emit(0, "Your mail is open.", 4, False)
    rig.run(400)
    short = rig.overlay.caption_placement("voxling")[1][2]
    assert short < 260.0
    for heard in (9, 12):
        rig.bridge.voiceCaption.emit(0, text, heard, False)
        rig.run(300)
        assert rig.overlay.caption_placement("voxling")[1][2] == short, "not while the sentence is spoken"
    rig.bridge.voiceCaption.emit(0, text, 18, False)
    rig.run(400)
    assert rig.overlay.caption_placement("voxling")[1][2] == CAPTION_MAX_W, "ready before the next word"


def test_the_caption_waits_a_moment_to_know_how_wide_it_must_be(rig):
    rig.bridge.voiceCaption.emit(0, "Opening your", 7, False)
    rig.run(SETTLE_MS * 0.6)
    assert rig.overlay.caption_block("voxling") is None
    rig.bridge.voiceCaption.emit(0, "Opening your mail now.", 7, False)
    rig.run(250)
    assert rig.overlay.caption_placement("voxling")[1][2] < 300.0
    rig.bridge.voiceCaption.emit(0, "Opening your mail now.", 22, True)
    rig.run(2000)
    assert rig.overlay.caption_block("voxling").text == "Opening your mail now."
    rig.run(1500)
    assert rig.overlay.caption_block("voxling") is None, "it lingers, then fades"


def test_the_next_line_goes_on_below_the_last_one(rig):
    talk(rig, "Opening your mail.", ahead=9)
    first = rig.overlay.caption_placement("voxling")[1]
    talk(rig, "The draft is ready.", line=1, ahead=9)
    rig.run(300)
    block = rig.overlay.caption_block("voxling")
    assert block.text == "Opening your mail. The draft is ready." and len(block.rows) == 2
    box = rig.overlay.caption_placement("voxling")[1]
    assert box[3] > first[3] and box[1] + box[3] == pytest.approx(first[1] + first[3], abs=1.0), "it grows up"


def test_words_that_were_shown_in_a_caption_that_has_gone_do_not_come_back(rig):
    text = "Opening your mail. It is open now."
    rig.bridge.voiceCaption.emit(0, text, 18, False)
    rig.run(500)
    rig.overlay.spoken.settle(rig.clock.t)
    rig.run(4000)
    assert rig.overlay.caption_block("voxling") is None
    rig.bridge.voiceCaption.emit(0, text, 21, False)
    rig.run(500)
    assert rig.overlay.caption_block("voxling").text == "It"


# --------------------------------------------------------------------------- right to left


def test_arabic_grows_from_the_right_edge(rig):
    talk(rig, ARABIC, final=False, ms=64)
    rig.run(400)
    block, (_, box) = rig.overlay.caption_block("voxling"), rig.overlay.caption_placement("voxling")
    assert block.rtl
    for _, row, rtl, words in block.rows:
        assert rtl and max(w.x1 for w, _ in words) == pytest.approx(0.0, abs=0.01), "every row starts at the right"
    first, *_ = rig.overlay.spoken._lay(rig.overlay.spoken.lines[0], CAPTION_MAX_W - 2 * CAPTION_PAD_X).rows
    by_text = {ARABIC[w.start: w.end]: w for w in first.words}
    assert by_text["Google"].x1 < by_text["Chrome"].x0, "an English name reads left to right"
    assert by_text["Chrome"].x1 < by_text["في"].x0 and by_text["وبدأت"].x1 < by_text["Google"].x0


def test_an_english_name_in_arabic_is_in_place_before_its_second_word_is_heard(rig):
    text = "افتح Google Chrome الآن."
    end = text.index("Google") + 6
    rig.bridge.voiceCaption.emit(0, text, end, False)
    rig.run(600)
    google = {k: v for k, v in words_of(rig).items() if k[2] == text.index("Google")}
    rig.bridge.voiceCaption.emit(0, text, end + 7, False)
    rig.run(600)
    for key, (x, _, _) in google.items():
        assert words_of(rig)[key][0] == pytest.approx(x, abs=0.01)


# --------------------------------------------------------------------------- settings, and the captions of before


def test_captions_off_show_nothing_and_turning_them_on_shows_only_what_comes(qapp):  # noqa: F811
    settings = Settings()
    settings.live_captions = False
    r = Rig(settings=settings)
    try:
        begin(r)
        r.bridge.voiceCaption.emit(0, "Nobody should read this.", 14, False)
        r.run(600)
        assert r.overlay.caption_block("voxling") is None and not r.overlay.spoken.lines
        settings.live_captions = True
        r.bridge.settingsChanged.emit()
        r.bridge.voiceCaption.emit(0, "Nobody should read this.", 24, True)
        r.run(600)
        assert r.overlay.caption_block("voxling").text == "read this."
        settings.live_captions = False
        r.bridge.settingsChanged.emit()
        r.run(600)
        assert r.overlay.caption_block("voxling") is None
    finally:
        r.close()


def test_whole_sentences_do_not_show_beside_the_spoken_words(rig):
    rig.bridge.caption.emit("voxling", "A whole sentence that nobody has heard yet.", False)
    rig.run(400)
    assert rig.overlay.caption_block("voxling") is None
    rig.bridge.caption.emit("you", "open my mail", True)
    rig.run(400)
    assert rig.overlay.caption_block("you").text == "open my mail"


def test_a_conversation_whose_speaker_cannot_tell_has_whole_sentences(rig):
    rig.bridge.liveState.emit("off", "")
    rig.bridge.liveState.emit("connecting", "")
    rig.bridge.caption.emit("voxling", "Your mail is open.", False)
    rig.run(400)
    assert rig.overlay.caption_block("voxling").text == "Your mail is open."


def test_whole_sentences_come_back_when_the_words_can_no_longer_follow(rig):
    rig.bridge.voiceCaption.emit(0, "Your mail is open now.", 9, False)
    rig.run(400)
    rig.bridge.voiceCaption.emit(-1, "", 0, True)
    rig.bridge.caption.emit("voxling", "Sara wrote twice today.", False)
    rig.run(1000)
    assert rig.overlay.caption_block("voxling").text == "Sara wrote twice today."


def test_the_end_of_the_conversation_lets_the_caption_fade(rig):
    rig.bridge.voiceCaption.emit(0, LONG, 11, False)
    rig.run(8000)
    assert rig.overlay.caption_block("voxling") is not None, "the voice may still go on"
    rig.bridge.liveState.emit("off", "")
    rig.run(3500)
    assert rig.overlay.caption_block("voxling") is None


def test_without_animations_words_are_simply_there(qapp):  # noqa: F811
    r = Rig(animations=False)
    try:
        begin(r)
        heights = set()

        def watch() -> None:
            block = r.overlay.caption_block("voxling")
            if block is not None:
                assert all(alpha == 1.0 for *_, words in block.rows for _, alpha in words)
                assert not r.overlay.spoken.moving(r.clock.t)
                heights.add(round(r.overlay.caption_placement("voxling")[1][3]))

        talk(r, LONG, ms=64, watch=watch)
        assert len(heights) == 2, "one row, then two: nothing in between"
    finally:
        r.close()


# --------------------------------------------------------------------------- cost


@pytest.mark.parametrize("animations", [True, False])
def test_a_new_word_repaints_only_itself(qapp, animations):  # noqa: F811
    r = Rig(animations=animations)
    try:
        begin(r)
        r.bridge.liveState.emit("listening", "")
        r.bridge.voiceCaption.emit(0, LONG, 8, False)
        r.settle(3000)
        r.bridge.voiceCaption.emit(0, LONG, 13, False)
        boxes = []
        for _ in range(16):
            r.run(16, step=16)
            boxes += [b for b in r.overlay.dirty_log.get(PRIMARY.key, []) if b[1] < 1000 and b[2] > 0 and b[3] < 60]
        _, glass = r.overlay.caption_placement("voxling")
        mine = [b for b in boxes if b[0] >= glass[0] - 4 and b[0] + b[2] <= glass[0] + glass[2] + 4 and b[2] != glass[2]]
        whole = [b for x in (r.overlay.dirty_log.get(PRIMARY.key, []),) for b in x if b[2] >= glass[2]]
        assert mine and max(b[2] for b in mine) < 90.0 and not whole
        assert len(mine) <= 14, "a few steps, not every frame"
    finally:
        r.close()


def test_the_newest_word_is_painted_at_full_strength(qapp):  # noqa: F811
    """What is on the window after the small repaints is what a whole repaint gives."""
    r = Rig(source=desk_source)
    try:
        begin(r)
        r.bridge.liveState.emit("listening", "")
        window = _canvas()
        for heard, steps in ((1, 30), (8, 14), (13, 14)):
            r.bridge.voiceCaption.emit(0, LONG, heard, False)
            for _ in range(steps):
                r.run(16, step=16)
                for box in r.overlay.dirty_log.get(PRIMARY.key, []):
                    _paint(r, window, box)
        whole = _canvas()
        _paint(r, whole, None)
        _, (x, y, w, h) = r.overlay.caption_placement("voxling")
        d = PRIMARY.dpr
        area = [round(v * d) for v in (x + CAPTION_PAD_X - 4, y + 4, w - 2 * CAPTION_PAD_X + 8, h - 8)]
        a, b = window.copy(*area), whole.copy(*area)
        assert r.overlay.caption_block("voxling").text == "I opened your"
        worst = max(abs(p - q) for p, q in zip(bytes(a.constBits()), bytes(b.constBits())))
        assert worst <= 2, worst
    finally:
        r.close()


def _canvas() -> QImage:
    img = QImage(PRIMARY.w, PRIMARY.h, QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(PRIMARY.dpr)
    img.fill(QColor(0, 0, 0, 0))
    return img


def _paint(r, window: QImage, box) -> None:
    """Repaint this box as a window does: what is outside it stays as it was."""
    from voxling.ui.overlay import _qbox

    clip = _qbox(box) if box is not None else None
    fresh = _canvas()
    p = QPainter(fresh)
    r.overlay.paint(p, PRIMARY, clip)
    p.end()
    p = QPainter(window)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
    if clip is not None:
        p.setClipRect(clip)
    p.drawImage(0, 0, fresh)
    p.end()
