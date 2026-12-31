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

# Two shortcuts of the on-screen worker on a web page that end or carry out a job WITHOUT a model, by reading the
# job's own words. Both are built and tested, and both are off: whether a job has a second step cannot be told from
# a list of words ("Click File Open" and "Search this site for teapots sorted by price" ended as done after the
# first act, in all five languages: fourth review, 31 Dec 2026). Whether a job is finished is the decision model's
# call; the page's own proof AFTER a model said "finished" is not part of these switches and stays on.
# - The one-press ending: a job that is one press of a control it names ends right after that press, by the
#   control's own evidence (``ScreenWorker._one_press_before``). Off: the models are asked, as for any job.
WEB_ONE_PRESS_ENDING = False
# - "Search this site for X" as one flow: the worker finds the site's own search box, types the words, sends them
#   and ends by the page's address (``ScreenWorker._site_search``, ``_search_shows``). Off: the models do the search.
WEB_SITE_SEARCH_FLOW = False
