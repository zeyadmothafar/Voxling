"""The benchmark's everyday screen tasks: what the user says, and how the app's own state decides pass or fail."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Task:
    id: str
    app: str  # the voxling.bench.apps task that opens its window
    request: str  # what the user says to Voxling
    check: Callable[[dict], bool]
    what: str  # the pass condition, for the report


def _reorder(s: dict) -> bool:
    order = s.get("order") or []
    return order == ["Dates", "Apples", "Bread", "Cheese", "Eggs", "Flour"]


def _form(s: dict) -> bool:
    sub = s.get("submitted") or {}
    return (sub.get("name", "").strip() == "Sam Lee" and sub.get("email", "").strip() == "sam@example.com"
            and sub.get("city", "").strip() == "Leeds" and sub.get("news") is True)


def _chart(s: dict) -> bool:
    c = s.get("title_center") or [0, 0]
    plot = s.get("plot") or [0, 0, 0, 0]
    return c[1] > plot[3] and plot[0] - 20 <= c[0] <= plot[2] + 20


TASKS: tuple[Task, ...] = (
    Task("reorder", "reorder", "In the shopping list, drag Dates to the top of the list.", _reorder,
         "Dates first, the others in their old order"),
    Task("slider", "slider", "Set the volume slider to 75.", lambda s: abs(int(s.get("value", -99)) - 75) <= 3,
         "value 72..78"),
    Task("canvas", "canvas", "On the canvas, drag the blue square into the red dashed circle.",
         lambda s: float(s.get("distance", 999)) <= 30, "square centre within 30 px of the circle's centre"),
    Task("form", "form", "Fill in the sign-up form with the name Sam Lee, the email sam@example.com and the city "
         "Leeds, tick Send me news, then submit it.", _form, "submitted with exactly those values"),
    Task("splitter", "splitter", "Drag the divider between the folder list and the preview so the folder list "
         "takes about half of the window's width.", lambda s: 0.42 <= float(s.get("share", 0)) <= 0.58,
         "left panel 42..58% of the width"),
    Task("menu", "menu", "In the Sketch window, use the View menu to set the zoom to 200%.",
         lambda s: s.get("zoom") == 200, "zoom 200%"),
    Task("chart_title", "chart_title", "Move the chart title, Monthly sales, to the bottom of the chart, below "
         "the bars.", _chart, "title centre below the plot area"),
    Task("seek", "seek", "Go to minute 10 in the video.", lambda s: 570 <= float(s.get("position_s", 0)) <= 630,
         "position 9:30..10:30"),
)

BY_ID = {t.id: t for t in TASKS}
