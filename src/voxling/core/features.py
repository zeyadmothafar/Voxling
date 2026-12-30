"""Parts of Voxling that are written but not switched on in a release.

These are constants in the code, not settings: no user, no file and no model can change them. A part is switched on
here, in a commit, once it is proven on real apps."""
from __future__ import annotations

# Pressing a control and typing into a field of a web page by the page's structure: the skills ``web.press`` and
# ``web.type``, and the "press" action of ``web.pick``. Off: the two skills do not exist (not registered, not in the
# catalogue, not in the model's instructions), and ``web.pick`` presses nothing: it hands a press to the on-screen
# worker, which has its own questions. Scrolling (``web.scroll``) and opening things (``web.pick``) are not part of
# this switch. Off since 0.6.9: on a real page a press was not seen to change anything and a search was not typed.
# Tests and the real check switch it for their own process with ``voxling.skills.web_act.switch``.
WEB_PRESS_AND_TYPE = False
