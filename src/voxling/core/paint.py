"""Painting over the secret parts of a picture of the screen: one way for Windows and the Mac. Pure Python and PIL."""
from __future__ import annotations

import math

MASK_RGB = (38, 38, 42)  # what a masked part of the screen shows: a flat dark grey
SECRET_PAD = 3  # screen px around a secret area that are painted over too (its border, a caret, a glow)


def blank_image(img, rects, region, fill=MASK_RGB):
    """``img`` (PIL, showing the screen-px ``region``) with the ``rects`` (screen px: password fields,
    a credential dialog) painted ``fill``, in place. Rounded outwards, so no edge of one shows."""
    if not rects:
        return img
    from PIL import ImageDraw

    rx, ry, rw, rh = region
    sx, sy = img.width / max(1, rw), img.height / max(1, rh)
    draw = ImageDraw.Draw(img)
    colour = fill if img.mode != "L" else fill[0]
    for bx, by, bw, bh in rects:
        if bw <= 0 or bh <= 0:
            continue
        left = max(0, math.floor((bx - SECRET_PAD - rx) * sx))
        top = max(0, math.floor((by - SECRET_PAD - ry) * sy))
        right = min(img.width, math.ceil((bx + bw + SECRET_PAD - rx) * sx))
        bottom = min(img.height, math.ceil((by + bh + SECRET_PAD - ry) * sy))
        if right > left and bottom > top:
            draw.rectangle((left, top, right - 1, bottom - 1), fill=colour)
    return img
