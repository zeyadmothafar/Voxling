"""Draw a picture from ready-made objects and simple vector shapes and show it in Paint.

The live model cannot draw with the mouse (a drag between two points is a straight line), but it
can describe a picture: ready-made objects (a car, a house, a tree, a person, a road...) placed in
boxes, and simple shapes for anything else. This skill renders them cleanly with Pillow (at three
times the size, then reduced, for smooth edges). It saves a PNG only when the user asked for a file
(``core.save_place``: "draw a cat and save it"; ``open_in`` "none"), where ``images.generate`` saves its
pictures, with the same path checks; drawn on Paint's canvas it saves nothing. Then, by default, it draws the same
picture live in Paint, stroke by stroke, while the user watches (``trace`` turns it into vector parts,
voxling.win.paint draws them with Paint's own tools); or it opens the PNG in Paint, or puts it on the
clipboard to be pasted into a Paint canvas that is already open.

Every object is drawn in one flat-illustration style: a darker outline of its own colour, a darker
lower side, a light highlight, a soft shadow on the ground. It fits its box keeping its proportions,
centred at the bottom of the box (it stands on the box's bottom edge); "facing" mirrors it.

Coordinates are on a 0-1000 by 0-1000 grid covering the whole canvas (x right, y down): a point's
x is scaled by width/1000 and its y by height/1000. Lengths that must stay round (a circle's or a
star's radius, corner radius, line width, text size) are measured in units of the shorter side, so
a circle stays a circle on a wide canvas.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import math
import ntpath
import os
import re
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path, PureWindowsPath
from typing import Any, Callable

from PIL import Image, ImageColor, ImageDraw, ImageFont, features

from voxling.core.text import N_

from .base import SAFE, FunctionSkill, Risk, SkillContext, SkillResult, register
from .files import Refused, _check_name, _fail, _resolve
from .images import _BAD_PATH, _MAX_PIXELS, _SAVE_ERROR, _check_destination, _Generation, _save

log = logging.getLogger("voxling.skills.draw")

MAX_SHAPES = 200
MAX_POINTS = 500  # per shape
MAX_SIDE = 4096
DEFAULT_SIZE = (1600, 1000)
_SUPERSAMPLE = 3
_MAX_WORK_PIXELS = 40_000_000  # of the enlarged canvas the shapes are drawn on

# Bounds on what one shape may ask for (on the 0-1000 grid), so that no shape can make the work explode
# (a radius of 50000, a sky of about 144 GB, a font a million units tall).
_REACH = 250.0  # an object's box may reach this far past the canvas's edges
_MAX_RADIUS = 1500.0  # from anywhere on the canvas, past its far corner
_MAX_WIDTH = 250.0  # outline and line widths
_MAX_TEXT = 1000.0  # text size: the canvas's height
_MAX_STRETCH = 16.0  # a stretchy object (road, grass...) is drawn at most this many times longer than tall
_MAX_ARC_POINTS = 720
MAX_PARTS_PER_SHAPE = 400  # Paint parts one shape may become (a taxi is about 100)
MAX_PARTS = 3000  # Paint parts in the whole picture (a busy street is about 300)

# Reused, already translated: shown when no shape could be drawn.
_NOTHING_DRAWN = N_("Voxling could not do that as it was asked.")
# Reused, already translated: the live drawing stopped because the user took over.
_STOPPED = N_("Stopped.")
# Asked before new_canvas clears the picture in a Paint window that is open (Select all, Delete).
_CLEARS_PAINT = N_("This clears the picture in the open Paint window. Anything not saved there is lost.")

TYPES = ("rect", "rounded_rect", "ellipse", "circle", "polygon", "line", "polyline", "arc", "text", "star")
_TYPE_ALIASES = {
    "rectangle": "rect", "square": "rect", "box": "rect", "bar": "rect",
    "rounded": "rounded_rect", "roundrect": "rounded_rect", "round_rect": "rounded_rect",
    "rounded_rectangle": "rounded_rect", "roundedrect": "rounded_rect", "rounded_box": "rounded_rect",
    "rounded_square": "rounded_rect", "pill": "rounded_rect",
    "oval": "ellipse", "ellipse": "ellipse", "disc": "circle", "disk": "circle", "dot": "circle",
    "poly": "polygon", "triangle": "polygon", "shape": "polygon", "closed_path": "polygon",
    "segment": "line", "path": "polyline", "lines": "polyline", "stroke": "polyline", "open_path": "polyline",
    "curve": "polyline", "pie": "arc", "pieslice": "arc", "chord": "arc",
    "label": "text", "words": "text", "title": "text", "caption": "text",
}
_LINE_TYPES = ("line", "polyline")

# Near-miss keys inside a shape -> the key this skill reads.
_KEY_ALIASES = {
    "type": ("kind", "shape", "shape_type", "type_", "tool"),
    "fill": ("color", "colour", "fill_color", "fill_colour", "fillcolor", "background", "bg", "shirt",
             "shirt_color", "shirt_colour", "body_color", "body_colour", "main_color", "main_colour", "primary",
             "primary_color", "primary_colour", "paint_color", "fur", "fur_color", "wall_color", "walls"),
    "outline": ("stroke", "outline_color", "outline_colour", "border", "border_color", "border_colour",
                "line_color", "line_colour", "stroke_color", "stroke_colour", "edge", "edge_color"),
    "width": ("outline_width", "stroke_width", "line_width", "linewidth", "thickness", "border_width", "weight"),
    "points": ("coords", "coordinates", "vertices", "path_points", "pts"),
    "box": ("bbox", "rect", "bounds", "xy", "area"),
    "center": ("centre", "c", "position", "pos", "at", "origin", "anchor", "point", "xy_center"),
    "radius": ("r", "rad", "corner_radius", "corner", "rounding", "border_radius"),
    "text": ("label", "content", "string", "value", "caption", "words"),
    "size": ("font_size", "fontsize", "text_size", "textsize", "font_height"),
    "z": ("z_index", "zindex", "layer", "order", "depth", "z_order"),
    "start": ("start_angle", "from_angle", "angle_start", "begin"),
    "end": ("end_angle", "to_angle", "angle_end", "stop"),
    "spikes": ("arms", "tips", "num_points", "star_points"),
    # ready-made objects
    "secondary": ("secondary_color", "secondary_colour", "color2", "colour2", "second_color", "second_colour",
                  "accent", "accent_color", "accent_colour", "roof", "roof_color", "roof_colour", "trousers",
                  "trouser_color", "trousers_color", "trousers_colour", "pants", "pants_color", "pants_colour",
                  "jeans", "legs_color", "trim", "trim_color", "stripe", "stripe_color", "awning", "awning_color",
                  "cargo", "cargo_color", "sail", "sails", "sail_color", "trunk", "trunk_color", "belly",
                  "belly_color", "markings", "lane_color", "line_color2", "bottom_color", "horizon_color",
                  "centre_color", "center_color", "windows_color", "window_color", "detail_color"),
    "facing": ("direction", "face", "faces", "dir", "orientation", "heading", "facing_direction", "pointing",
               "points_to", "towards", "toward"),
    "skin": ("skin_color", "skin_colour", "skin_tone", "skintone", "complexion"),
    "hair": ("hair_color", "hair_colour", "haircolor"),
    "hair_style": ("hairstyle", "hair_length", "hair_type"),
    "state": ("light", "lit", "signal", "lamp", "light_on", "on"),
    "lanes": ("lane_count", "lanes_count", "number_of_lanes", "num_lanes"),
    "sidewalks": ("sidewalk", "pavement", "pavements", "with_sidewalks", "footpaths", "sidewalk_both_sides"),
    "wheels": ("wheel_color", "wheel_colour", "wheels_color", "wheels_colour", "tyres", "tires", "tyre_color",
               "tire_color", "tyre_colour", "tire_colour"),
}

_HELP = ('Each shape: {"type": rect|rounded_rect|ellipse|circle|polygon|line|polyline|arc|text|star, '
         '"box": [x1,y1,x2,y2] or "center": [x,y] with "radius", or "points": [[x,y],...], '
         '"fill", "outline", "width", text with "text", "size", "color"} on a 0-1000 grid (x right, y down). '
         'Ready-made objects: {"type": car|truck|bus|house|tree|person|road|sky|ground|..., "box": [x1,y1,x2,y2], '
         '"color", "secondary", "facing": "left"|"right", "text"}, each drawn whole inside its box, standing '
         'on its bottom edge.')

# Near-miss names of the ready-made objects (spaces and dashes become "_"; plurals are taken too).
_OBJECT_ALIASES = {
    "automobile": "car", "auto": "car", "sedan": "car", "saloon": "car", "vehicle": "car", "hatchback": "car",
    "coupe": "car", "suv": "car", "family_car": "car", "motorcar": "car", "police_car": "car",
    "sportscar": "sports_car", "sport_car": "sports_car", "race_car": "sports_car", "racecar": "sports_car",
    "racing_car": "sports_car", "supercar": "sports_car", "convertible": "sports_car",
    "cab": "taxi", "taxicab": "taxi", "taxi_cab": "taxi", "yellow_cab": "taxi",
    "lorry": "truck", "van": "truck", "delivery_truck": "truck", "box_truck": "truck", "pickup": "truck",
    "pickup_truck": "truck", "lorries": "truck", "trailer": "truck",
    "coach": "bus", "school_bus": "bus", "minibus": "bus", "autobus": "bus", "city_bus": "bus",
    "bike": "bicycle", "cycle": "bicycle", "push_bike": "bicycle", "pushbike": "bicycle",
    "motorbike": "motorcycle", "motor_bike": "motorcycle", "motor_cycle": "motorcycle", "scooter": "motorcycle",
    "moped": "motorcycle",
    "ship": "boat", "sailboat": "boat", "sail_boat": "boat", "sailing_boat": "boat", "yacht": "boat",
    "plane": "airplane", "aeroplane": "airplane", "aircraft": "airplane", "jet": "airplane",
    "airliner": "airplane", "air_plane": "airplane",
    "home": "house", "cottage": "house", "hut": "house", "cabin": "house", "villa": "house", "bungalow": "house",
    "tower": "building", "skyscraper": "building", "office": "building", "office_building": "building",
    "apartment": "building", "apartments": "building", "apartment_building": "building", "block": "building",
    "high_rise": "building", "highrise": "building", "flats": "building", "hotel": "building",
    "store": "shop", "cafe": "shop", "market": "shop", "bakery": "shop", "storefront": "shop",
    "shopfront": "shop", "shop_front": "shop", "supermarket": "shop", "restaurant": "shop", "kiosk": "shop",
    "oak": "tree", "round_tree": "tree", "deciduous_tree": "tree", "apple_tree": "tree", "maple": "tree",
    "pine_tree": "pine", "fir": "pine", "fir_tree": "pine", "christmas_tree": "pine", "conifer": "pine",
    "spruce": "pine", "evergreen": "pine",
    "shrub": "bush", "hedge": "bush", "shrubbery": "bush",
    "rose": "flower", "tulip": "flower", "daisy": "flower", "blossom": "flower", "sunflower": "flower",
    "grass_strip": "grass", "lawn": "grass", "turf": "grass", "grass_border": "grass",
    "hill": "mountain", "peak": "mountain", "mountain_range": "mountain", "volcano": "mountain",
    "crescent": "moon", "crescent_moon": "moon", "full_moon": "moon", "half_moon": "moon",
    "human": "person", "man": "person", "woman": "person", "boy": "person", "girl": "person", "men": "person",
    "women": "person", "people": "person", "child": "person", "children": "person", "kid": "person",
    "figure": "person", "pedestrian": "person", "lady": "person", "guy": "person", "adult": "person",
    "stick_figure": "person", "character": "person",
    "kitten": "cat", "kitty": "cat", "puppy": "dog", "doggy": "dog", "pup": "dog",
    "sparrow": "bird", "robin": "bird", "goldfish": "fish",
    "street": "road", "lane": "road", "highway": "road", "asphalt": "road", "avenue": "road", "roadway": "road",
    "motorway": "road", "freeway": "road",
    "pavement": "sidewalk", "footpath": "sidewalk", "walkway": "sidewalk", "side_walk": "sidewalk",
    "zebra_crossing": "crosswalk", "pedestrian_crossing": "crosswalk", "zebra": "crosswalk",
    "cross_walk": "crosswalk",
    "traffic_lights": "traffic_light", "stoplight": "traffic_light", "stop_light": "traffic_light",
    "traffic_signal": "traffic_light", "trafficlight": "traffic_light", "signal_light": "traffic_light",
    "lamp": "street_lamp", "lamppost": "street_lamp", "lamp_post": "street_lamp", "streetlight": "street_lamp",
    "street_light": "street_lamp", "streetlamp": "street_lamp", "light_pole": "street_lamp",
    "park_bench": "bench", "picket_fence": "fence", "railing": "fence",
    "love": "heart", "love_heart": "heart",
    "bubble": "speech_bubble", "speech_balloon": "speech_bubble", "callout": "speech_bubble",
    "speech": "speech_bubble", "thought_bubble": "speech_bubble", "speechbubble": "speech_bubble",
    "signpost": "sign", "sign_post": "sign", "signboard": "sign", "road_sign": "sign", "board": "sign",
    "street_sign": "sign", "billboard": "sign",
    "gradient_sky": "sky", "floor": "ground", "land": "ground", "earth": "ground", "field": "ground",
    "terrain": "ground",
}
_LONG_HAIR = ("woman", "women", "girl", "lady", "girls", "ladies")
_PINE_WORDS = ("pine", "fir", "conifer", "spruce", "christmas", "evergreen", "triangle", "pointed")


# --------------------------------------------------------------------------- forgiving input

def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            out = float(value.strip().rstrip("px").strip())
        except ValueError:
            return None
        return out if math.isfinite(out) else None
    return None


def _pair(value: Any) -> list[float] | None:
    if isinstance(value, dict):
        x, y = _number(value.get("x")), _number(value.get("y"))
        return [x, y] if x is not None and y is not None else None
    if isinstance(value, (list, tuple)) and len(value) == 2:
        x, y = _number(value[0]), _number(value[1])
        return [x, y] if x is not None and y is not None else None
    return None


def _points(value: Any) -> list[list[float]] | None:
    """[[x,y],...], [{x,y},...] or a flat [x1,y1,x2,y2,...]."""
    if not isinstance(value, (list, tuple)) or not value:
        return None
    if all(_number(v) is not None for v in value):
        if len(value) % 2:
            return None
        flat = [_number(v) for v in value]
        return [[flat[i], flat[i + 1]] for i in range(0, len(flat), 2)][:MAX_POINTS]
    pairs = [_pair(v) for v in value]
    if any(p is None for p in pairs):
        return None
    return pairs[:MAX_POINTS]  # type: ignore[return-value]


def _box(value: Any) -> list[float] | None:
    """[x1,y1,x2,y2], [[x1,y1],[x2,y2]], {x1,y1,x2,y2} or {x,y,w|width,h|height}."""
    if isinstance(value, dict):
        low = {str(k).lower(): v for k, v in value.items()}
        if all(k in low for k in ("x1", "y1", "x2", "y2")):
            value = [low["x1"], low["y1"], low["x2"], low["y2"]]
        else:
            x, y = _number(low.get("x", low.get("left"))), _number(low.get("y", low.get("top")))
            w, h = _number(low.get("w", low.get("width"))), _number(low.get("h", low.get("height")))
            if None in (x, y, w, h):
                return None
            return [x, y, x + w, y + h]  # type: ignore[operator]
    if isinstance(value, (list, tuple)) and len(value) == 2:
        a, b = _pair(value[0]), _pair(value[1])
        return a + b if a and b else None
    if isinstance(value, (list, tuple)) and len(value) == 4:
        nums = [_number(v) for v in value]
        return None if None in nums else nums  # type: ignore[return-value]
    return None


def _colour_text(value: Any) -> Any:
    """RGB(A) lists, with 0-255 or 0-1 values, become "#RRGGBB"; text is left for ``parse_colour``."""
    if isinstance(value, (list, tuple)) and len(value) in (3, 4):
        nums = [_number(v) for v in value[:3]]
        if None not in nums:
            if all(0 <= n <= 1 for n in nums) and any(n != int(n) for n in nums):  # type: ignore[operator]
                nums = [n * 255 for n in nums]  # type: ignore[operator]
            r, g, b = (max(0, min(255, round(n))) for n in nums)  # type: ignore[arg-type]
            return f"#{r:02x}{g:02x}{b:02x}"
    if isinstance(value, dict) and all(k in value for k in ("r", "g", "b")):
        return _colour_text([value["r"], value["g"], value["b"]])
    return value


def _known(text: str) -> str:
    """A shape type or object name for ``text`` (already in snake case), or ""."""
    text = _TYPE_ALIASES.get(text) or _OBJECT_ALIASES.get(text) or text
    return text if text in TYPES or text in _OBJECTS else ""


def _type_name(value: Any) -> str:
    text = re.sub(r"[\s\-]+", "_", str(value or "").strip().lower()).strip("_")
    found = _known(text)
    if not found:
        for cut in ("es", "s"):  # "cars", "buses"
            if text.endswith(cut) and len(text) > len(cut) + 2:
                found = _known(text[:-len(cut)])
                if found:
                    break
    if not found and "_" in text:  # "red_car", "big_house": the last word names it
        found = _type_name(text.rsplit("_", 1)[1])
        found = found if found in _OBJECTS or found in TYPES else ""
    return found or text


def _facing(value: Any) -> str:
    text = str(value or "").strip().lower().replace("-", " ").replace("_", " ")
    for word, side in (("left", "left"), ("west", "left"), ("right", "right"), ("east", "right"),
                       ("up", "up"), ("north", "up"), ("down", "down"), ("south", "down")):
        if re.search(rf"\b{word}", text):
            return side
    if text in ("l", "<", "back", "backward", "backwards", "reverse"):
        return "left"
    if text in ("r", ">", "forward", "forwards", "ahead"):
        return "right"
    return ""


def tidy_shape(raw: Any) -> Any:
    """One shape with near-miss keys and values put right; anything unrecognisable is left as it is."""
    if not isinstance(raw, dict):
        return raw
    shape = {str(k).strip().lower(): v for k, v in raw.items()}
    asked_type = str(shape.get("type") or shape.get("kind") or shape.get("shape") or "").strip().lower()
    # x, y, width, height on the shape itself mean a box, before "width" can be taken for a line width
    if "box" not in shape and all(k in shape for k in ("x", "y")) and \
            any(k in shape for k in ("w", "width")) and any(k in shape for k in ("h", "height")):
        box = _box({k: shape.pop(k) for k in ("x", "y", "w", "width", "h", "height") if k in shape})
        if box:
            shape["box"] = box
    if "box" not in shape and all(k in shape for k in ("x1", "y1", "x2", "y2")):
        shape["box"] = [shape.pop("x1"), shape.pop("y1"), shape.pop("x2"), shape.pop("y2")]
    if all(k in shape for k in ("cx", "cy")):
        shape.setdefault("center", [shape.pop("cx"), shape.pop("cy")])
    pre = _type_name(shape.get("type") or shape.get("kind") or shape.get("shape"))
    pie = asked_type in ("pie", "pieslice", "chord")
    for alias in ("color", "colour", "stroke_color", "stroke_colour"):
        # a line's or an arc's one colour is its line colour; a pie's is its fill
        if alias in shape and (pre in _LINE_TYPES or pre == "arc"):
            shape.setdefault("fill" if pie else "outline", shape.pop(alias))
    for key, aliases in _KEY_ALIASES.items():
        for alias in aliases:
            if alias in shape and key not in shape:
                shape[key] = shape.pop(alias)
    kind = _type_name(shape.get("type"))
    if not kind:  # guess from what is there
        if "text" in shape:
            kind = "text"
        elif "points" in shape:
            pts = _points(shape["points"])
            kind = "line" if pts and len(pts) == 2 else "polygon"
        elif "radius" in shape:
            kind = "circle"
        elif "box" in shape:
            kind = "rect"
    shape["type"] = kind
    if kind in _LINE_TYPES and "outline" not in shape and "fill" in shape:
        shape["outline"] = shape.pop("fill")  # a line has one colour
    if kind == "arc" and pie and "fill" not in shape:
        shape["fill"] = shape.pop("outline", None) or "black"
    if kind in _LINE_TYPES and "points" not in shape:
        for a, b in (("start", "end"), ("from", "to"), ("p1", "p2"), ("a", "b")):
            if _pair(shape.get(a)) and _pair(shape.get(b)):
                shape["points"] = [shape.pop(a), shape.pop(b)]
                break
        else:
            box = _box(shape.get("box")) if "box" in shape else None
            if box is not None:  # x1, y1, x2, y2 of a line are its ends
                shape.pop("box")
                shape["points"] = [box[:2], box[2:]]
    if "radius" not in shape and _number(shape.get("diameter")) is not None:
        shape["radius"] = _number(shape.pop("diameter")) / 2  # type: ignore[operator]
    if kind == "star" and "spikes" not in shape and _number(shape.get("points")) is not None:
        shape["spikes"] = shape.pop("points")
    if "x" in shape and "y" in shape and "center" not in shape:
        shape["center"] = [shape.pop("x"), shape.pop("y")]
    for key in ("fill", "outline"):
        if key in shape:
            shape[key] = _colour_text(shape[key])
    if "points" in shape:
        pts = _points(shape["points"])
        if pts is not None:
            shape["points"] = pts
    if "box" in shape:
        box = _box(shape["box"])
        if box is not None:
            shape["box"] = box
    if "center" in shape:
        c = _pair(shape["center"])
        if c is not None:
            shape["center"] = c
    if kind == "polygon" and asked_type == "triangle" and "points" not in shape and isinstance(shape.get("box"), list):
        x1, y1, x2, y2 = shape["box"]
        shape["points"] = [[(x1 + x2) / 2, y1], [x2, y2], [x1, y2]]
    if kind in _OBJECTS:
        _tidy_object(shape, asked_type)
    return shape


def _tidy_object(shape: dict[str, Any], asked_type: str) -> None:
    words = re.split(r"[\s_\-]+", asked_type)
    if len(words) > 1 and "fill" not in shape:  # "red car": the colour is in the name
        colour = " ".join(words[:-1])
        if parse_colour(colour) is not None:
            shape["fill"] = colour
    if words and words[-1] in _LONG_HAIR:
        shape.setdefault("hair_style", "long")
    if str(shape.get("hair", "")).strip().lower() in ("long", "short", "bald", "none"):
        shape.setdefault("hair_style", shape.pop("hair").strip().lower())
    if any(w in _PINE_WORDS for w in words) and shape["type"] == "tree":
        shape["type"] = "pine"
    flip = [shape.pop(k) for k in ("flip", "flipped", "mirror", "mirrored") if k in shape]
    side = _facing(shape.get("facing")) if "facing" in shape else ""
    if side:
        shape["facing"] = side
    if any(v is True or str(v).lower() in ("true", "yes", "1") for v in flip):
        shape["facing"] = "right" if side == "left" else "left"
    for key in ("secondary", "skin", "hair"):
        if key in shape:
            shape[key] = _colour_text(shape[key])


def _canvas_size(value: Any) -> tuple[int, int] | None:
    if isinstance(value, str):
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[x×*,:]\s*(\d+(?:\.\d+)?)\s*", value.lower())
        if m:
            return round(float(m.group(1))), round(float(m.group(2)))
        return None
    if isinstance(value, dict):
        value = [value.get("width", value.get("w")), value.get("height", value.get("h"))]
    if isinstance(value, (list, tuple)) and len(value) == 2:
        w, h = _number(value[0]), _number(value[1])
        if w and h:
            return round(w), round(h)
    return None


def _open_choice(value: Any) -> str:
    if value is True:
        return "paint"
    if value is False or value is None:
        return "none"
    text = str(value).strip().lower()
    if not text or text in ("none", "no", "false", "nothing", "off", "0", "dont", "don't", "save", "save_only"):
        return "none"
    if any(w in text for w in ("clip", "paste", "copy")):  # "paste into paint" too
        return "clipboard"
    if any(w in text for w in ("live", "draw", "stroke", "watch", "sketch")):
        return "paint_live"
    if any(w in text for w in ("file", "png", "image", "picture", "open", "show")) or \
            text in ("paint", "mspaint", "ms_paint", "yes", "true", "1"):
        return "paint"
    if "paint" in text or "canvas" in text:  # "in paint", "paint canvas"
        return "paint_live"
    return text


def normalize(args: dict[str, Any]) -> dict[str, Any]:
    """Near-misses the live model makes, fixed before the arguments are checked."""
    args = {str(k).strip().lower(): v for k, v in args.items()}
    for alias in ("elements", "objects", "items", "parts", "drawing", "shape", "shape_list", "picture"):
        if alias in args and "shapes" not in args and isinstance(args[alias], list):
            args["shapes"] = args.pop(alias)
    if isinstance(args.get("shapes"), dict):
        inner = args["shapes"].get("shapes")
        args["shapes"] = inner if isinstance(inner, list) else [args["shapes"]]
    if isinstance(args.get("shapes"), list):
        args["shapes"] = [tidy_shape(s) for s in args["shapes"]]
    for alias in ("size", "canvas", "canvas_size", "resolution", "dimensions"):
        if alias in args:
            size = _canvas_size(args[alias])
            if size is not None:
                args.pop(alias)
                args.setdefault("width", size[0])
                args.setdefault("height", size[1])
    for key, aliases in (("width", ("w", "canvas_width")), ("height", ("h", "canvas_height")),
                         ("background", ("bg", "background_color", "background_colour", "canvas_color",
                                         "canvas_colour", "backdrop")),
                         ("title", ("name", "filename", "file_name", "subject")),
                         ("open_in", ("open", "app", "open_with", "show_in", "open_app", "show")),
                         ("path", ("folder", "save_to", "output", "file", "save_as", "destination"))):
        for alias in aliases:
            if alias in args and key not in args:
                args[key] = args.pop(alias)
    for key in ("width", "height"):
        if key in args:
            n = _number(args[key])
            if n is not None:
                args[key] = max(64, min(MAX_SIDE, round(n)))
    if "background" in args:
        args["background"] = _colour_text(args["background"])
        if not isinstance(args["background"], str):
            args.pop("background")
    for flag in ("clipboard", "copy", "copy_to_clipboard", "paste"):
        if flag in args and args[flag] is True:
            args.pop(flag)
            args.setdefault("open_in", "clipboard")
    if "open_in" in args:
        args["open_in"] = _open_choice(args["open_in"])
    if isinstance(args.get("title"), str) and args["title"].lower().endswith(".png"):
        args["title"] = args["title"][:-4]
    for unused in ("description", "prompt", "caption", "notes", "units", "coordinate_system", "grid"):
        if unused in args and unused not in _PARAMS["properties"]:
            args.pop(unused)
    return args


_COLOUR_WORDS = {"grey": "gray", "violet": "violet", "golden": "gold", "silvery": "silver", "skin": "peachpuff",
                 "beige": "beige", "sky": "skyblue", "navyblue": "navy", "lightgrey": "lightgray"}


def parse_colour(value: Any) -> tuple[int, int, int] | None:
    """A colour name ("dark gray", "sky blue"), #RGB/#RRGGBB(AA), rgb(...) or an RGB list; None if unknown.
    "none" and "transparent" are not colours here either: callers treat them as "no colour"."""
    value = _colour_text(value)
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if not text:
        return None
    if re.fullmatch(r"[0-9a-f]{6}|[0-9a-f]{3}", text):
        text = "#" + text
    if re.fullmatch(r"#[0-9a-f]{8}", text):
        text = text[:7]
    candidates = [text, re.sub(r"[\s_\-]+", "", text)]
    words = re.split(r"[\s_\-]+", text)
    if len(words) > 1:
        candidates.append(words[0])  # "navy blue" -> navy
    for c in candidates:
        c = _COLOUR_WORDS.get(c, c)
        try:
            rgb = ImageColor.getrgb(c)
        except ValueError:
            continue
        return rgb[:3]  # type: ignore[return-value]
    # "dark yellow", "light brown": shade a known colour
    if len(words) >= 2 and words[0] in ("dark", "deep", "light", "pale", "bright"):
        base = parse_colour(" ".join(words[1:]))
        if base is not None:
            if words[0] in ("dark", "deep"):
                return tuple(round(v * 0.6) for v in base)  # type: ignore[return-value]
            return tuple(round(v + (255 - v) * 0.45) for v in base)  # type: ignore[return-value]
    return None


def _no_colour(value: Any) -> bool:
    return value is None or value is False or (isinstance(value, str) and value.strip().lower() in
                                                ("", "none", "transparent", "no", "null", "clear"))


# --------------------------------------------------------------------------- coordinates

def _positions(shape: dict[str, Any]) -> list[float]:
    out: list[float] = []
    for key in ("box",):
        if isinstance(shape.get(key), list) and len(shape[key]) == 4:
            out.extend(v for v in shape[key] if isinstance(v, (int, float)))
    for key in ("center",):
        if isinstance(shape.get(key), list) and len(shape[key]) == 2:
            out.extend(v for v in shape[key] if isinstance(v, (int, float)))
    if isinstance(shape.get("points"), list):
        for p in shape["points"]:
            if isinstance(p, list) and len(p) == 2:
                out.extend(v for v in p if isinstance(v, (int, float)))
    return out


def _scale_shape(shape: dict[str, Any], sx: float, sy: float, sr: float, sizes: float | None) -> None:
    if isinstance(shape.get("box"), list) and len(shape["box"]) == 4:
        x1, y1, x2, y2 = shape["box"]
        shape["box"] = [x1 * sx, y1 * sy, x2 * sx, y2 * sy]
    if isinstance(shape.get("center"), list) and len(shape["center"]) == 2:
        shape["center"] = [shape["center"][0] * sx, shape["center"][1] * sy]
    if isinstance(shape.get("points"), list):
        shape["points"] = [[p[0] * sx, p[1] * sy] if isinstance(p, list) and len(p) == 2 else p
                           for p in shape["points"]]
    for key in ("radius", "rx", "ry"):
        n = _number(shape.get(key))
        if n is not None:
            shape[key] = n * {"rx": sx, "ry": sy}.get(key, sr)
    if sizes is not None:  # fractions: only lengths that were given as fractions too
        for key in ("width", "size"):
            n = _number(shape.get(key))
            if n is not None and 0 < n < 1:
                shape[key] = n * sizes


def to_grid(shapes: list[dict[str, Any]], width: int, height: int) -> str:
    """Bring coordinates given in other units onto the 0-1000 grid, in place: all 0-1 fractions are
    multiplied by 1000; pixel coordinates of this canvas are mapped back; anything else larger than
    1000 is scaled down to fit, keeping its proportions. Returns which ("" when already on the grid)."""
    values = [v for s in shapes if isinstance(s, dict) for v in _positions(s)]
    if not values:
        return ""
    biggest = max(abs(v) for v in values)
    if 0 < biggest <= 1.0:
        for s in shapes:
            if isinstance(s, dict):
                _scale_shape(s, 1000, 1000, 1000, 1000)
        return "fractions"
    if biggest <= 1150:  # on the grid, perhaps a little past its edge
        return ""
    xs = [v for s in shapes if isinstance(s, dict) for v in _positions(s)[0::2]]
    ys = [v for s in shapes if isinstance(s, dict) for v in _positions(s)[1::2]]
    if max(xs, default=0) <= width * 1.02 and max(ys, default=0) <= height * 1.02:
        sx, sy, sr = 1000 / width, 1000 / height, 1000 / min(width, height)
        how = "pixels"
    else:
        sx = sy = sr = 1000 / biggest
        how = "scaled"
    for s in shapes:
        if isinstance(s, dict):
            _scale_shape(s, sx, sy, sr, None)
    return how


# --------------------------------------------------------------------------- text

_ARABIC = re.compile(r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]")
# Base letters in Unicode order with how many contextual forms each has in Presentation Forms-B
# (isolated, final[, initial, medial]); the forms follow each other from U+FE80.
_LETTERS = ("\u0621", 1), *((chr(c), n) for c, n in zip(range(0x0622, 0x063B), (
    2, 2, 2, 2, 4, 2, 4, 2, 4, 4, 4, 4, 4, 2, 2, 2, 2, 4, 4, 4, 4, 4, 4, 4, 4))), *(
    (chr(c), n) for c, n in zip(range(0x0641, 0x064B), (4, 4, 4, 4, 4, 4, 4, 2, 2, 4)))


def _forms() -> dict[str, tuple[str, ...]]:
    out, code = {}, 0xFE80
    for letter, n in _LETTERS:
        out[letter] = tuple(chr(code + i) for i in range(n))
        code += n
    return out


_FORMS = _forms()
_LAM_ALEF = {"\u0622": "\uFEF5", "\u0623": "\uFEF7", "\u0625": "\uFEF9", "\u0627": "\uFEFB"}  # isolated; +1 final
_TRANSPARENT = re.compile(r"[\u064B-\u065F\u0670]")
_MIRROR = str.maketrans("()[]{}<>«»", ")(][}{><»«")


def _shape_arabic(text: str) -> str:
    """Contextual letter forms (and lam-alef) for Arabic, for fonts drawn without a shaping engine."""
    chars = list(text)

    def joins(i: int, step: int) -> str | None:  # the next letter that is not a mark, either way
        i += step
        while 0 <= i < len(chars) and _TRANSPARENT.match(chars[i]):
            i += step
        return chars[i] if 0 <= i < len(chars) else None

    out: list[str] = []
    i = 0
    while i < len(chars):
        ch = chars[i]
        forms = _FORMS.get(ch)
        if forms is None:
            out.append(ch)
            i += 1
            continue
        prev = joins(i, -1)
        joined_before = prev is not None and len(_FORMS.get(prev, ())) == 4
        nxt_i = i + 1
        while nxt_i < len(chars) and _TRANSPARENT.match(chars[nxt_i]):
            nxt_i += 1
        nxt = chars[nxt_i] if nxt_i < len(chars) else None
        if ch == "\u0644" and nxt in _LAM_ALEF and nxt_i == i + 1:
            out.append(chr(ord(_LAM_ALEF[nxt]) + (1 if joined_before else 0)))
            i += 2
            continue
        joins_after = len(forms) == 4 and nxt is not None and nxt in _FORMS
        if joined_before and joins_after:
            out.append(forms[3])
        elif joined_before:
            out.append(forms[1])
        elif joins_after:
            out.append(forms[2])
        else:
            out.append(forms[0])
        i += 1
    return "".join(out)


def _visual_line(line: str) -> str:
    """Right-to-left display order for a line with Arabic: Latin words and numbers keep their order."""
    shaped = _shape_arabic(line)
    runs = re.findall(r"[A-Za-z0-9](?:[A-Za-z0-9 .,:%+/\-]*[A-Za-z0-9])?|[^A-Za-z0-9]+", shaped)
    return "".join(r if re.match(r"[A-Za-z0-9]", r) else r[::-1].translate(_MIRROR) for r in reversed(runs))


def display_text(text: str) -> tuple[str, bool]:
    """(text to draw, right-to-left?). With a shaping engine (raqm) Pillow orders and joins by itself."""
    if not _ARABIC.search(text):
        return text, False
    if features.check("raqm"):
        return text, True
    return "\n".join(_visual_line(line) for line in text.split("\n")), True


def _font_dir() -> Path:
    return Path(os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows") / "Fonts"


@lru_cache(maxsize=64)
def font(size: int, bold: bool = False, arabic: bool = False) -> Any:
    """Segoe UI, Tahoma or Arial (Tahoma first for Arabic: it has every joined letter form)."""
    plain = ["segoeui.ttf", "tahoma.ttf", "arial.ttf"]
    heavy = ["segoeuib.ttf", "tahomabd.ttf", "arialbd.ttf"]
    names = heavy + plain if bold else plain
    if arabic:
        names = sorted(names, key=lambda n: 0 if n.startswith("tahoma") else 1)
    for name in names:
        path = _font_dir() / name
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size)
    except TypeError:  # Pillow before 10.1
        return ImageFont.load_default()


# --------------------------------------------------------------------------- drawing

class _Canvas:
    def __init__(self, width: int, height: int, ss: int):
        self.w, self.h, self.ss = width, height, ss
        self.kx, self.ky = width * ss / 1000, height * ss / 1000
        self.ku = min(width, height) * ss / 1000

    def x(self, v: float) -> float:
        return v * self.kx

    def y(self, v: float) -> float:
        return v * self.ky

    def u(self, v: float) -> float:
        return v * self.ku

    def pt(self, p: list[float]) -> tuple[float, float]:
        return (self.x(p[0]), self.y(p[1]))

    def box(self, b: list[float]) -> list[float]:
        x1, y1, x2, y2 = self.x(b[0]), self.y(b[1]), self.x(b[2]), self.y(b[3])
        return [min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)]


def _chaikin(points: list[tuple[float, float]], closed: bool, rounds: int = 3) -> list[tuple[float, float]]:
    for _ in range(rounds):
        out: list[tuple[float, float]] = [] if closed else [points[0]]
        n = len(points)
        for i in range(n if closed else n - 1):
            (ax, ay), (bx, by) = points[i], points[(i + 1) % n]
            out += [(ax * 0.75 + bx * 0.25, ay * 0.75 + by * 0.25), (ax * 0.25 + bx * 0.75, ay * 0.25 + by * 0.75)]
        if not closed:
            out.append(points[-1])
        points = out
    return points


class _Skip(Exception):
    pass


def _length(shape: dict[str, Any], key: str, default: float) -> float:
    n = _number(shape.get(key))
    return default if n is None or n < 0 else n


def _colours(shape: dict[str, Any], index: int, warnings: list[str], line: bool = False
             ) -> tuple[tuple[int, int, int] | None, tuple[int, int, int] | None]:
    """(fill, outline) of a closed shape, or (None, line colour) of a line."""
    def one(key: str, fallback: tuple[int, int, int], name: str) -> tuple[int, int, int] | None:
        raw = shape.get(key)
        if _no_colour(raw):
            return None
        rgb = parse_colour(raw)
        if rgb is None:
            warnings.append(f"shape {index}: unknown colour {str(raw)[:30]!r} for {key}, used {name}")
            return fallback
        return rgb

    if line:
        return None, one("outline", (0, 0, 0), "black") or one("fill", (0, 0, 0), "black") or (0, 0, 0)
    fill = one("fill", (128, 128, 128), "gray")
    outline = one("outline", (0, 0, 0), "black")
    if fill is None and outline is None:
        outline = (0, 0, 0)  # no colour at all: a black outline, so the shape is still seen
    return fill, outline


def _draw_shape(d: ImageDraw.ImageDraw, c: _Canvas, shape: dict[str, Any], index: int, warnings: list[str],
                img: Image.Image | None = None) -> None:
    kind = shape.get("type")
    if isinstance(kind, str) and kind in _OBJECTS and img is not None:
        _draw_object(img, d, c, shape, index, warnings)
        return
    if kind not in TYPES:
        raise _Skip(f"unknown type {str(kind)[:30]!r}; use one of {', '.join(TYPES)} or an object: "
                    f"{', '.join(OBJECT_TYPES)}")
    line = kind in _LINE_TYPES or (kind == "arc" and _no_colour(shape.get("fill")))
    fill, outline = _colours(shape, index, warnings, line=line)
    width = max(1, round(c.u(_length(shape, "width", 4 if line else 3))))
    box = _box(shape.get("box")) if "box" in shape else None
    center = _pair(shape.get("center")) if "center" in shape else None
    radius = _number(shape.get("radius"))

    if kind in ("rect", "rounded_rect"):
        if box is None:
            raise _Skip("needs box [x1,y1,x2,y2]")
        b = c.box(box)
        if kind == "rect":
            d.rectangle(b, fill=fill, outline=outline, width=width if outline else 0)
        else:
            r = c.u(radius) if radius is not None else 0.2 * min(b[2] - b[0], b[3] - b[1])
            r = min(r, (b[2] - b[0]) / 2, (b[3] - b[1]) / 2)
            d.rounded_rectangle(b, radius=max(0, r), fill=fill, outline=outline, width=width if outline else 0)
    elif kind in ("ellipse", "circle"):
        if center is not None and (radius is not None or kind == "ellipse"):
            cx, cy = c.pt(center)
            if kind == "ellipse" and (_number(shape.get("rx")) is not None or _number(shape.get("ry")) is not None):
                rx = c.x(_length(shape, "rx", radius or 50))
                ry = c.y(_length(shape, "ry", radius or 50))
            elif radius is not None:
                rx = ry = c.u(radius)
            else:
                raise _Skip("needs box [x1,y1,x2,y2] or center [x,y] with radius")
        elif box is not None:
            b = c.box(box)
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            if kind == "circle":
                rx = ry = min(b[2] - b[0], b[3] - b[1]) / 2
            else:
                rx, ry = (b[2] - b[0]) / 2, (b[3] - b[1]) / 2
        else:
            raise _Skip("needs center [x,y] with radius, or box [x1,y1,x2,y2]")
        d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=fill, outline=outline, width=width if outline else 0)
    elif kind in ("polygon", "line", "polyline"):
        pts = _points(shape.get("points"))
        need = 3 if kind == "polygon" else 2
        if pts is None or len(pts) < need:
            raise _Skip(f"needs points [[x,y],...] (at least {need})")
        xy = [c.pt(p) for p in pts]
        if shape.get("smooth") is True and len(xy) >= 3:
            xy = _chaikin(xy, closed=kind == "polygon")
        if kind == "polygon":
            d.polygon(xy, fill=fill, outline=outline, width=width if outline else 0)
        else:
            d.line(xy, fill=outline, width=width, joint="curve")
            if width >= 3:  # round ends
                for px, py in (xy[0], xy[-1]):
                    d.ellipse([px - width / 2, py - width / 2, px + width / 2, py + width / 2], fill=outline)
    elif kind == "arc":
        if box is not None:
            b = c.box(box)
        elif center is not None and radius is not None:
            cx, cy = c.pt(center)
            r = c.u(radius)
            b = [cx - r, cy - r, cx + r, cy + r]
        else:
            raise _Skip("needs box [x1,y1,x2,y2] or center [x,y] with radius")
        start, end = _number(shape.get("start")), _number(shape.get("end"))
        start = 0.0 if start is None else start
        end = 180.0 if end is None else end
        if line:
            d.arc(b, start, end, fill=outline, width=width)
        else:
            d.pieslice(b, start, end, fill=fill, outline=outline, width=width if outline else 0)
    elif kind == "star":
        if center is not None:
            cx, cy = c.pt(center)
            r = c.u(radius if radius is not None else 50)
        elif box is not None:
            b = c.box(box)
            cx, cy, r = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2, min(b[2] - b[0], b[3] - b[1]) / 2
        else:
            raise _Skip("needs center [x,y] with radius, or box [x1,y1,x2,y2]")
        spikes = int(max(3, min(24, _number(shape.get("spikes")) or 5)))
        inner = _number(shape.get("inner"))
        inner = 0.45 if inner is None or not 0 < inner < 1 else inner
        pts = []
        for i in range(spikes * 2):
            a = -math.pi / 2 + i * math.pi / spikes
            rr = r if i % 2 == 0 else r * inner
            pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
        d.polygon(pts, fill=fill, outline=outline, width=width if outline else 0)
    elif kind == "text":
        _draw_text(d, c, shape, index, warnings, box, center)


def _draw_text(d: ImageDraw.ImageDraw, c: _Canvas, shape: dict[str, Any], index: int, warnings: list[str],
               box: list[float] | None, center: list[float] | None) -> None:
    raw = shape.get("text")
    if not isinstance(raw, (str, int, float)) or isinstance(raw, bool) or not str(raw).strip():
        raise _Skip("needs text")
    text, rtl = display_text(str(raw)[:500])
    colour_key = "fill" if not _no_colour(shape.get("fill")) else "outline"
    rgb = parse_colour(shape.get(colour_key)) if not _no_colour(shape.get(colour_key)) else (0, 0, 0)
    if rgb is None:
        warnings.append(f"shape {index}: unknown colour {str(shape.get(colour_key))[:30]!r} for text, used black")
        rgb = (0, 0, 0)
    size = max(4, round(c.u(_length(shape, "size", 40))))
    bold = shape.get("bold") is True or str(shape.get("weight", "")).lower() == "bold"
    align = str(shape.get("align") or "center").lower()
    align = align if align in ("left", "center", "right") else "center"
    kwargs = {"direction": "rtl"} if rtl and features.check("raqm") else {}

    def measure(f: Any) -> tuple[float, float, float, float]:
        return d.multiline_textbbox((0, 0), text, font=f, align=align, **kwargs)

    f = font(size, bold, rtl)
    l, t, r, btm = measure(f)
    # far too big for its box, or for twice the canvas: straight down to about the size that fits
    room = c.box(box) if box is not None else [0, 0, 2 * c.w * c.ss, 2 * c.h * c.ss]
    for _ in range(6):
        k = min((room[2] - room[0]) / max(1.0, r - l), (room[3] - room[1]) / max(1.0, btm - t))
        if k >= 1 or size <= 6:
            break
        size = max(6, int(size * k))
        f = font(size, bold, rtl)
        l, t, r, btm = measure(f)
    if box is not None:
        b = c.box(box)
        while size > 6 and (r - l > (b[2] - b[0]) * 0.98 or btm - t > (b[3] - b[1]) * 1.05):
            size = max(6, int(size * 0.9))
            f = font(size, bold, rtl)
            l, t, r, btm = measure(f)
        ty = (b[1] + b[3]) / 2 - (t + btm) / 2
        if align == "left":
            tx = b[0] - l
        elif align == "right":
            tx = b[2] - r
        else:
            tx = (b[0] + b[2]) / 2 - (l + r) / 2
    elif center is not None:
        px, py = c.pt(center)
        ty = py - (t + btm) / 2
        tx = px - l if align == "left" else px - r if align == "right" else px - (l + r) / 2
    else:
        raise _Skip("needs center [x,y] (where the text goes) or box [x1,y1,x2,y2]")
    d.multiline_text((tx, ty), text, font=f, fill=rgb, align=align, **kwargs)


# --------------------------------------------------------------------------- ready-made objects
#
# Each object is drawn in its own units (a car is 240 by 100) by a function that gets a ``_Pen``:
# the pen maps those units into the box (fitted, bottom-centred, mirrored for "facing": "left") and
# draws in one style: fills with an outline darker than the fill, shading, a soft ground shadow.

_AUTO: Any = object()
RGB = tuple[int, int, int]

_GLASS = (184, 221, 242)
_GLARE = (255, 255, 255, 120)
_TYRE = (46, 48, 55)
_METAL = (204, 209, 216)
_LAMP = (255, 241, 184)
_TAIL = (226, 54, 54)
_BUMPER = (92, 96, 105)
_WOOD = (150, 98, 60)
_LIGHTS = {"red": (235, 64, 52), "yellow": (250, 200, 30), "green": (46, 204, 113)}


def _mix(a: Any, b: Any, t: float) -> RGB:
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))  # type: ignore[return-value]


def _dark(c: Any, t: float = 0.3) -> RGB:
    return _mix(c, (0, 0, 0), t)


def _light(c: Any, t: float = 0.3) -> RGB:
    return _mix(c, (255, 255, 255), t)


def _ink(c: Any) -> RGB:
    """The outline of a part: its own colour, much darker and a little blue."""
    return _mix(c, (30, 32, 44), 0.6)


def _lum(c: Any) -> float:
    return 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]


def _on(c: Any) -> RGB:
    """Text colour that reads on ``c``."""
    return (34, 36, 46) if _lum(c) > 150 else (255, 255, 255)


def _readable(fg: Any, bg: Any) -> RGB:
    return tuple(fg[:3]) if abs(_lum(fg) - _lum(bg)) > 90 else _on(bg)  # type: ignore[return-value]


def _a(c: Any, alpha: int) -> tuple[int, int, int, int]:
    return (c[0], c[1], c[2], alpha)


def _round_corners(xy: list[tuple[float, float]], r: float, steps: int = 5) -> list[tuple[float, float]]:
    """A polygon with every corner rounded off (by up to ``r`` pixels along each side)."""
    n = len(xy)
    if r <= 0 or n < 3:
        return xy
    out: list[tuple[float, float]] = []
    for i in range(n):
        (ax, ay), (bx, by), (cx, cy) = xy[i - 1], xy[i], xy[(i + 1) % n]
        d1, d2 = math.hypot(ax - bx, ay - by), math.hypot(cx - bx, cy - by)
        if d1 == 0 or d2 == 0:
            out.append((bx, by))
            continue
        rr = min(r, d1 / 2, d2 / 2)
        p0 = (bx + (ax - bx) * rr / d1, by + (ay - by) * rr / d1)
        p2 = (bx + (cx - bx) * rr / d2, by + (cy - by) * rr / d2)
        for s in range(steps + 1):
            t = s / steps
            out.append(((1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * bx + t * t * p2[0],
                        (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * by + t * t * p2[1]))
    return out


def _round_line(d: ImageDraw.ImageDraw, xy: list[tuple[float, float]], colour: Any, width: float) -> None:
    w = max(1, round(width))
    d.line(xy, fill=colour, width=w, joint="curve")
    if w >= 3:
        for px, py in (xy[0], xy[-1]):
            d.ellipse([px - w / 2, py - w / 2, px + w / 2, py + w / 2], fill=colour)


def _fit_text(d: ImageDraw.ImageDraw, text: str, rect: list[float], colour: Any, bold: bool = True) -> None:
    """``text`` as large as fits in ``rect`` (pixels), centred."""
    x1, y1, x2, y2 = rect
    if x2 - x1 < 4 or y2 - y1 < 4 or not text.strip():
        return
    shown, rtl = display_text(text[:120])
    kwargs = {"direction": "rtl"} if rtl and features.check("raqm") else {}
    size = max(6, int((y2 - y1) * 0.78))
    while True:
        f = font(size, bold, rtl)
        l, t, r, b = d.multiline_textbbox((0, 0), shown, font=f, align="center", **kwargs)
        if (r - l <= (x2 - x1) and b - t <= (y2 - y1)) or size <= 6:
            break
        size = max(6, int(size * 0.9))
    d.multiline_text(((x1 + x2) / 2 - (l + r) / 2, (y1 + y2) / 2 - (t + b) / 2), shown, font=f, fill=colour,
                     align="center", **kwargs)


def _polar(cx: float, cy: float, r: float, degrees: float) -> tuple[float, float]:
    a = math.radians(degrees)
    return (cx + r * math.cos(a), cy + r * math.sin(a))


def _oval_pts(cx: float, cy: float, rx: float, ry: float, degrees: float, n: int = 28) -> list[tuple[float, float]]:
    """An ellipse turned by ``degrees`` (clockwise), as a polygon."""
    a = math.radians(degrees)
    out = []
    for i in range(n):
        t = 2 * math.pi * i / n
        x, y = rx * math.cos(t), ry * math.sin(t)
        out.append((cx + x * math.cos(a) - y * math.sin(a), cy + x * math.sin(a) + y * math.cos(a)))
    return out


def _leaf_pts(a: tuple[float, float], b: tuple[float, float], width: float, n: int = 10) -> list[tuple[float, float]]:
    """A leaf (two arcs) from ``a`` to ``b``."""
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    length = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / length, dx / length
    side1 = [(ax + dx * i / n + nx * math.sin(math.pi * i / n) * width / 2,
              ay + dy * i / n + ny * math.sin(math.pi * i / n) * width / 2) for i in range(n + 1)]
    side2 = [(ax + dx * i / n - nx * math.sin(math.pi * i / n) * width / 2,
              ay + dy * i / n - ny * math.sin(math.pi * i / n) * width / 2) for i in range(n - 1, 0, -1)]
    return side1 + side2


class _Pen:
    """Draws in an object's own units, fitted into its place on the (enlarged) picture."""

    def __init__(self, img: Image.Image, d: ImageDraw.ImageDraw, left: float, top: float, width: float,
                 height: float, w: float, h: float, mirror: bool, ow: float, ink: Any):
        self.img, self.d = img, d
        self.left, self.top, self.W, self.H = left, top, width, height
        self.w, self.h = w, h
        self.sx, self.sy = width / w, height / h
        self.k = min(self.sx, self.sy)  # for round things: circles, line widths
        self.mirror, self.ow = mirror, ow
        self.ink = ink  # None: each part's own outline colour; False: no outlines; or one colour
        self.oy = 0.0

    def X(self, u: float) -> float:  # noqa: N802
        return self.left + ((self.w - u) if self.mirror else u) * self.sx

    def Y(self, v: float) -> float:  # noqa: N802
        return self.top + (v + self.oy) * self.sy

    def P(self, u: float, v: float) -> tuple[float, float]:  # noqa: N802
        return (self.X(u), self.Y(v))

    def edge(self, fill: Any, line: Any = _AUTO) -> Any:
        if line is not _AUTO:
            return line
        if self.ink is False or fill is None:
            return None
        return self.ink if self.ink else _ink(fill)

    def _w(self, lw: float | None) -> int:
        return max(1, round(lw * self.k if lw is not None else self.ow))

    def _px(self, x1: float, y1: float, x2: float, y2: float) -> list[float]:
        a, b = sorted((self.X(x1), self.X(x2)))
        c, e = sorted((self.Y(y1), self.Y(y2)))
        return [a, c, b, e]

    def poly(self, pts: list[tuple[float, float]], fill: Any, line: Any = _AUTO, r: float = 0.0,
             lw: float | None = None) -> None:
        out = self.edge(fill, line)
        if fill is None and out is None:
            return
        xy = [self.P(u, v) for u, v in pts]
        if r:
            xy = _round_corners(xy, r * self.k)
        self.d.polygon(xy, fill=fill, outline=out, width=self._w(lw) if out else 0)

    def rect(self, x1: float, y1: float, x2: float, y2: float, fill: Any, line: Any = _AUTO, r: float = 0.0,
             lw: float | None = None) -> None:
        out = self.edge(fill, line)
        b = self._px(x1, y1, x2, y2)
        if (fill is None and out is None) or b[2] - b[0] < 0.5 or b[3] - b[1] < 0.5:
            return
        width = min(self._w(lw), int((b[2] - b[0]) / 2), int((b[3] - b[1]) / 2)) if out else 0
        rad = min(r * self.k, (b[2] - b[0]) / 2, (b[3] - b[1]) / 2) if r else 0
        if rad >= 1:
            self.d.rounded_rectangle(b, radius=rad, fill=fill, outline=out, width=width)
        else:
            self.d.rectangle(b, fill=fill, outline=out, width=width)

    def oval(self, cx: float, cy: float, rx: float, ry: float, fill: Any, line: Any = _AUTO,
             lw: float | None = None) -> None:
        out = self.edge(fill, line)
        if fill is None and out is None:
            return
        self.d.ellipse(self._px(cx - rx, cy - ry, cx + rx, cy + ry), fill=fill, outline=out,
                       width=self._w(lw) if out else 0)

    def circle(self, cx: float, cy: float, r: float, fill: Any, line: Any = _AUTO, lw: float | None = None) -> None:
        out = self.edge(fill, line)
        if (fill is None and out is None) or r <= 0:
            return
        x, y = self.P(cx, cy)
        rr = r * self.k
        self.d.ellipse([x - rr, y - rr, x + rr, y + rr], fill=fill, outline=out, width=self._w(lw) if out else 0)

    def _angles(self, start: float, end: float) -> tuple[float, float]:
        if self.mirror:
            start, end = 180 - end, 180 - start
        return (start, end if end > start else end + 360)

    def pie(self, cx: float, cy: float, r: float, start: float, end: float, fill: Any) -> None:
        x, y = self.P(cx, cy)
        rr = r * self.k
        s, e = self._angles(start, end)
        self.d.pieslice([x - rr, y - rr, x + rr, y + rr], s, e, fill=fill)

    def arc(self, cx: float, cy: float, rx: float, ry: float, start: float, end: float, colour: Any,
            lw: float) -> None:
        s, e = self._angles(start, end)
        self.d.arc(self._px(cx - rx, cy - ry, cx + rx, cy + ry), s, e, fill=colour, width=self._w(lw))

    def stroke(self, pts: list[tuple[float, float]], colour: Any, lw: float, outline: bool = False,
               smooth: bool = False) -> None:
        xy = [self.P(u, v) for u, v in pts]
        if smooth and len(xy) >= 3:
            xy = _chaikin(xy, closed=False)
        if outline:
            ink = self.edge(colour)
            if ink:
                _round_line(self.d, xy, ink, lw * self.k + 2 * self.ow)
        _round_line(self.d, xy, colour, lw * self.k)

    def shadow(self, cx: float, cy: float, rx: float, ry: float, alpha: int = 46) -> None:
        self.oval(cx, cy, rx, ry, (0, 0, 0, alpha), None)

    def text(self, x1: float, y1: float, x2: float, y2: float, text: str, colour: Any, bold: bool = True) -> None:
        _fit_text(self.d, text, self._px(x1, y1, x2, y2), colour, bold)

    def blob(self, parts: list[tuple[float, ...]], fill: Any, shade: Any = None, line: Any = _AUTO) -> None:
        """Circles (cx, cy, r) and rounded boxes (x1, y1, x2, y2, r) as one soft shape: one outline round
        them all, a darker rim along the bottom, the colour lifted towards the top."""
        ink = self.edge(fill, line)
        o = self.ow / self.k if ink else 0.0
        layers = ([(ink, 0.0, False)] if ink else []) + [(shade or _dark(fill, 0.16), o, False), (fill, o, True)]
        for colour, inset, lifted in layers:
            for part in parts:
                if len(part) == 3:
                    cx, cy, r = part
                    if lifted:
                        self.circle(cx - r * 0.06, cy - r * 0.11, (r - inset) * 0.86, colour, None)
                    else:
                        self.circle(cx, cy, r - inset, colour, None)
                else:
                    x1, y1, x2, y2, rad = part
                    lift = (y2 - y1) * 0.16 if lifted else 0.0
                    self.rect(x1 + inset + lift * 0.4, y1 + inset, x2 - inset - lift * 0.4, y2 - inset - lift,
                              colour, None, r=max(0.0, rad - inset))


@dataclass
class _Look:
    main: Any
    second: Any
    skin: Any
    hair: Any
    text: str
    facing: str
    shape: dict[str, Any]
    given: frozenset[str]


@dataclass(frozen=True)
class _Kind:
    draw: Callable[[_Pen, _Look], None]
    w: float
    h: float
    main: RGB
    second: RGB
    lo: float  # how far the drawing may be narrowed (lo) or widened (hi) to fill more of its box
    hi: float
    stretch: bool  # fills the whole box (roads, ground, sky...)
    text: bool  # writes its "text" itself (a sign, a shop's name); others get a name tag above them
    box: tuple[float, float, float, float] | None  # used when no box is given


_OBJECTS: dict[str, _Kind] = {}


def _object(name: str, w: float, h: float, main: RGB, second: RGB = (240, 240, 240), lo: float = 1.0,
            hi: float = 1.0, stretch: bool = False, text: bool = False,
            box: tuple[float, float, float, float] | None = None) -> Callable[[Callable], Callable]:
    def register_object(fn: Callable) -> Callable:
        _OBJECTS[name] = _Kind(fn, w, h, main, second, lo, hi, stretch, text, box)
        return fn
    return register_object


def _window(p: _Pen, pts: list[tuple[float, float]], glare: list[tuple[float, float]] | None = None,
            r: float = 3.0, glass: Any = _GLASS, line: Any = _AUTO) -> None:
    p.poly(pts, glass, line, r=r)
    if glare:
        p.poly(glare, _GLARE, None)


def _tyre(o: _Look) -> Any:
    """The wheels' colour: "wheels" if given (a black or white tyre), else dark gray."""
    raw = o.shape.get("wheels")
    if _no_colour(raw) or isinstance(raw, bool):
        return _TYRE
    return _object_colour(o.shape, "wheels", _TYRE, 0, [])


def _wheel(p: _Pen, cx: float, cy: float, r: float, well: Any = None, tyre: Any = _TYRE) -> None:
    if well is not None:
        p.pie(cx, cy, r * 1.24, 180, 360, well)
    p.circle(cx, cy, r, tyre, _dark(tyre, 0.5) if _lum(tyre) > 70 else (22, 22, 26))
    p.circle(cx, cy, r * 0.56, _METAL, (128, 133, 142))
    for i in range(5):
        a = i * 72 - 90
        p.stroke([_polar(cx, cy, r * 0.22, a), _polar(cx, cy, r * 0.46, a)], (150, 155, 165), r * 0.09)
    p.circle(cx, cy, r * 0.18, (120, 125, 135), None)


# ---- vehicles (drawn facing right: the front is on the right)

@_object("car", 240, 100, (214, 48, 49), (34, 34, 38), lo=0.9, hi=1.12)
def _car(p: _Pen, o: _Look, checker: bool = False) -> None:
    body = o.main
    p.shadow(120, 95, 110, 4.5)
    pts = [(6, 82), (5, 58), (12, 48), (48, 44), (76, 18), (150, 16), (186, 42), (226, 48), (235, 57), (235, 82)]
    p.poly(pts, body, None, r=7)
    p.poly([(10, 70), (232, 70), (232, 80), (10, 80)], _dark(body, 0.16), None, r=4)
    p.stroke([(16, 52), (48, 48.5), (184, 46.5), (222, 52)], _light(body, 0.35), 2.2)
    _window(p, [(55, 43), (79, 22), (113, 22), (113, 43)], [(92, 22), (100, 22), (88, 43), (80, 43)])
    _window(p, [(119, 43), (119, 22), (147, 22), (176, 43)], [(136, 22), (143, 22), (133, 43), (126, 43)])
    seam = _dark(body, 0.3)
    for x1, x2 in ((62, 64), (116, 116), (168, 170)):
        p.stroke([(x1, 47), (x2, 76)], seam, 1.2)
    for x in (96, 140):
        p.rect(x, 52, x + 10, 55.5, _dark(body, 0.42), None, r=1.5)
    if checker:
        for i in range(64):
            x = 22 + i * 3
            p.rect(x, 57 + (i % 2) * 3, x + 3, 60 + (i % 2) * 3, o.second, None)
    p.poly([(222, 50), (233, 55), (233, 61), (220, 58)], _LAMP, r=2)
    p.poly([(9, 52), (15, 51), (15, 60), (6, 60)], _TAIL, r=1.5)
    p.rect(226, 70, 238, 78, _BUMPER, r=3)
    p.rect(2, 70, 14, 78, _BUMPER, r=3)
    well = _dark(body, 0.55)
    p.pie(56, 82, 20.5, 180, 360, well)
    p.pie(184, 82, 20.5, 180, 360, well)
    p.poly(pts, None, p.edge(body), r=7)
    _wheel(p, 56, 82, 16.5, tyre=_tyre(o))
    _wheel(p, 184, 82, 16.5, tyre=_tyre(o))


@_object("taxi", 240, 116, (247, 196, 37), (34, 34, 38), lo=0.9, hi=1.12, text=True)
def _taxi(p: _Pen, o: _Look) -> None:
    p.rect(96, 18, 140, 34, (252, 252, 246), r=3)
    p.text(100, 20, 136, 32, o.text or "TAXI", (40, 40, 44))
    p.oy = 16
    _car(p, o, checker=True)
    p.oy = 0


@_object("sports_car", 260, 86, (230, 57, 70), (250, 250, 250), lo=0.9, hi=1.12)
def _sports_car(p: _Pen, o: _Look) -> None:
    body = o.main
    p.shadow(130, 81, 122, 4)
    p.poly([(12, 42), (16, 34), (21, 34), (20, 42)], _dark(body, 0.35), None)
    p.poly([(3, 30), (34, 32), (34, 36), (5, 36)], _dark(body, 0.15), r=2)
    pts = [(6, 68), (5, 50), (16, 40), (78, 33), (112, 14), (156, 12), (198, 30), (246, 38), (256, 48), (256, 68)]
    p.poly(pts, body, None, r=8)
    p.poly([(10, 57), (252, 57), (252, 67), (10, 67)], _dark(body, 0.16), None, r=4)
    p.poly([(14, 45), (246, 42), (249, 46), (14, 49)], o.second, None, r=1)
    _window(p, [(90, 33), (115, 17), (154, 16), (188, 31)], [(128, 17), (137, 17), (124, 32), (115, 32)], r=4)
    p.poly([(150, 50), (180, 50), (176, 55), (154, 55)], (34, 34, 38), None, r=2)
    p.poly([(236, 40), (253, 46), (252, 50), (234, 46)], _LAMP, r=1.5)
    p.rect(6, 41, 14, 47, _TAIL, r=1.5)
    well = _dark(body, 0.55)
    p.pie(58, 68, 18.6, 180, 360, well)
    p.pie(204, 68, 18.6, 180, 360, well)
    p.poly(pts, None, p.edge(body), r=8)
    _wheel(p, 58, 68, 15, tyre=_tyre(o))
    _wheel(p, 204, 68, 15, tyre=_tyre(o))


@_object("truck", 280, 130, (41, 128, 185), (238, 240, 242), lo=0.85, hi=1.2, text=True)
def _truck(p: _Pen, o: _Look) -> None:
    cab, cargo = o.main, o.second
    p.shadow(140, 126, 132, 4)
    p.rect(4, 100, 272, 114, (62, 64, 72), r=3)
    p.rect(6, 8, 194, 102, cargo, None, r=5)
    p.rect(6, 88, 194, 102, _dark(cargo, 0.1), None, r=5)
    p.rect(6, 78, 194, 86, cab, None)
    for x in (52, 98, 146):
        p.stroke([(x, 14), (x, 72)], _dark(cargo, 0.1), 1.4)
    p.rect(6, 8, 194, 102, None, p.edge(cargo), r=5)
    if o.text:
        p.text(16, 18, 184, 72, o.text, _readable(cab, cargo))
    pts = [(198, 28), (242, 28), (262, 58), (276, 66), (276, 104), (198, 104)]
    p.poly(pts, cab, None, r=6)
    p.rect(200, 90, 274, 102, _dark(cab, 0.16), None, r=3)
    _window(p, [(206, 36), (238, 36), (254, 60), (206, 60)], [(222, 36), (229, 36), (221, 60), (214, 60)])
    p.rect(204, 64, 246, 98, None, _dark(cab, 0.35), r=2, lw=1.2)
    p.rect(232, 70, 242, 73.5, _dark(cab, 0.42), None, r=1.5)
    p.rect(266, 72, 275, 82, _LAMP, r=2)
    p.rect(262, 98, 279, 110, _BUMPER, r=3)
    p.poly(pts, None, p.edge(cab), r=6)
    for x in (44, 80, 236):
        p.pie(x, 112, 20, 180, 360, (40, 42, 48))
    for x in (44, 80, 236):
        _wheel(p, x, 112, 16, tyre=_tyre(o))


@_object("bus", 300, 130, (243, 176, 32), (250, 250, 250), lo=0.85, hi=1.2, text=True)
def _bus(p: _Pen, o: _Look) -> None:
    body, band = o.main, o.second
    p.shadow(150, 126, 140, 4)
    p.rect(6, 10, 294, 112, body, None, r=14)
    p.rect(8, 92, 292, 110, _dark(body, 0.15), None, r=10)
    p.rect(6, 62, 294, 80, band, None)
    for i in range(5):
        x = 20 + i * 33
        _window(p, [(x, 22), (x + 28, 22), (x + 28, 54), (x, 54)], [(x + 14, 22), (x + 20, 22), (x + 12, 54),
                                                                       (x + 6, 54)])
    _window(p, [(226, 22), (258, 22), (258, 54), (226, 54)], [(244, 22), (250, 22), (240, 54), (234, 54)])
    _window(p, [(192, 24), (218, 24), (218, 106), (192, 106)])
    p.stroke([(205, 26), (205, 104)], _ink(_GLASS), 1.2)
    _window(p, [(268, 20), (288, 20), (292, 32), (292, 60), (268, 60)], [(280, 20), (286, 20), (278, 60),
                                                                          (272, 60)], r=4)
    if o.text:
        p.text(20, 63, 186, 79, o.text, _readable(_dark(body, 0.5), band))
    p.rect(283, 84, 292, 93, _LAMP, r=2)
    p.rect(7, 84, 13, 96, _TAIL, r=2)
    p.rect(282, 101, 298, 111, _BUMPER, r=3)
    p.rect(2, 101, 18, 111, _BUMPER, r=3)
    well = _dark(body, 0.55)
    p.pie(62, 112, 21, 180, 360, well)
    p.pie(244, 112, 21, 180, 360, well)
    p.rect(6, 10, 294, 112, None, p.edge(body), r=14)
    _wheel(p, 62, 112, 17, tyre=_tyre(o))
    _wheel(p, 244, 112, 17, tyre=_tyre(o))


@_object("bicycle", 180, 112, (231, 76, 60), lo=0.9, hi=1.15)
def _bicycle(p: _Pen, o: _Look) -> None:
    frame = o.main
    p.shadow(90, 108, 82, 3)
    for cx in (38, 142):
        for i in range(8):
            p.stroke([(cx, 74), _polar(cx, 74, 30, i * 22.5)], (172, 177, 186), 0.9)
            p.stroke([(cx, 74), _polar(cx, 74, 30, i * 22.5 + 180)], (172, 177, 186), 0.9)
        p.circle(cx, 74, 29.5, None, (190, 195, 202), lw=1.6)
        p.circle(cx, 74, 33, None, _tyre(o), lw=4.5)
        p.circle(cx, 74, 3.5, (120, 125, 135), None)
    bottom, rear, seat, head, front = (84, 76), (38, 74), (70, 32), (128, 30), (142, 74)
    p.circle(84, 76, 8, None, (110, 115, 125), lw=2)
    for a, b in ((rear, bottom), (rear, seat), (seat, bottom), ((72, 35), (126, 35)), ((127, 37), bottom)):
        p.stroke([a, b], frame, 4.2, outline=True)
    p.stroke([(129, 26), front], _dark(frame, 0.15), 4, outline=True)
    p.stroke([(70, 32), (67, 22)], (60, 60, 66), 3)
    p.poly([(54, 20), (80, 18), (84, 22), (60, 25)], (42, 42, 46), r=3)
    p.stroke([(129, 30), (126, 16)], (60, 60, 66), 3)
    p.stroke([(118, 14), (128, 14), (136, 19)], (42, 42, 46), 3.5)
    p.stroke([bottom, (92, 90)], (70, 72, 80), 3)
    p.rect(86, 88, 99, 92, (52, 54, 60), None, r=1)


@_object("motorcycle", 210, 124, (192, 57, 43), (40, 40, 44), lo=0.9, hi=1.15)
def _motorcycle(p: _Pen, o: _Look) -> None:
    paint, seat = o.main, o.second
    p.shadow(105, 120, 96, 3)
    for cx in (42, 168):
        p.circle(cx, 94, 26, _tyre(o), (22, 22, 26))
        p.circle(cx, 94, 15, _METAL, (128, 133, 142))
        for i in range(6):
            p.stroke([(cx, 94), _polar(cx, 94, 13, i * 60)], (150, 155, 165), 1.4)
        p.circle(cx, 94, 5, (110, 115, 125), None)
    p.stroke([(42, 94), (84, 78)], (70, 74, 80), 5, outline=True)
    p.rect(76, 60, 116, 88, (112, 118, 128), r=6)
    for y in (67, 74, 81):
        p.stroke([(80, y), (112, y)], (150, 156, 166), 1.2)
    p.poly([(24, 78), (100, 80), (100, 88), (22, 86)], (198, 203, 212), r=4)
    p.poly([(12, 56), (46, 48), (60, 58), (22, 66)], paint, r=5)
    p.poly([(34, 50), (78, 45), (86, 56), (40, 60)], seat, r=6)
    p.poly([(72, 50), (84, 35), (122, 33), (134, 48), (116, 60), (78, 60)], paint, r=9)
    p.stroke([(88, 41), (118, 39)], _light(paint, 0.4), 2.2)
    p.stroke([(140, 38), (168, 94)], (186, 191, 200), 4.5, outline=True)
    p.arc(168, 94, 31, 31, 205, 320, paint, 5)
    p.poly([(128, 34), (147, 28), (158, 42), (146, 55), (130, 50)], paint, r=6)
    p.circle(152, 42, 6, _LAMP)
    p.stroke([(138, 32), (132, 22), (120, 19)], (42, 42, 46), 3.5)


@_object("boat", 220, 200, (41, 98, 155), (250, 250, 246), lo=0.85, hi=1.25)
def _boat(p: _Pen, o: _Look) -> None:
    hull, sail = o.main, o.second
    p.stroke([(112, 140), (112, 14)], (120, 92, 60), 3.5, outline=True)
    p.poly([(118, 20), (118, 130), (194, 130)], sail, r=3)
    p.poly([(118, 22), (118, 130), (140, 130)], _dark(sail, 0.07), None, r=2)
    p.poly([(106, 28), (106, 130), (40, 130)], sail, r=3)
    p.poly([(112, 10), (132, 16), (112, 22)], _TAIL, r=1.5)
    pts = [(8, 134), (212, 134), (188, 172), (34, 172)]
    p.poly(pts, hull, None, r=6)
    p.poly([(14, 141), (206, 141), (203, 147), (18, 147)], sail, None, r=1)
    p.poly([(30, 162), (192, 162), (188, 171), (34, 171)], _dark(hull, 0.18), None, r=3)
    for x in (70, 100, 130):
        p.circle(x, 155, 4, _GLASS)
    p.poly(pts, None, p.edge(hull), r=6)
    water = (64, 160, 220)
    top = [(x, 172 + 3.5 * math.sin(x / 11)) for x in range(0, 221, 4)]
    p.poly(top + [(220, 198), (0, 198)], water, None)
    p.stroke([(x, y) for x, y in top if 2 <= x <= 218], (170, 220, 248), 2.5)
    p.stroke([(x, 186 + 2.5 * math.sin(x / 9 + 1)) for x in range(24, 200, 4)], (110, 190, 236), 2)


@_object("airplane", 300, 124, (245, 247, 250), (41, 128, 185), lo=0.9, hi=1.15)
def _airplane(p: _Pen, o: _Look) -> None:
    body, accent = o.main, o.second
    p.poly([(22, 52), (8, 10), (26, 10), (68, 50)], accent, r=4)
    pts = [(14, 50), (240, 46), (272, 50), (292, 60), (294, 66), (282, 76), (240, 80), (56, 80), (28, 72),
           (12, 56)]
    p.poly(pts, body, None, r=10)
    p.poly([(40, 72), (282, 72), (276, 77), (240, 79), (56, 79), (44, 76)], _dark(body, 0.08), None, r=3)
    p.poly([(34, 64), (284, 64), (284, 68), (34, 68)], accent, None)
    for x in range(72, 236, 12):
        p.rect(x, 53, x + 6, 59, (70, 100, 140), None, r=2)
    p.poly([(262, 53), (280, 55), (287, 61), (265, 61)], (62, 92, 132), None, r=2)
    p.rect(246, 51, 254, 71, None, _dark(body, 0.3), r=2, lw=1)
    p.poly(pts, None, p.edge(body), r=10)
    p.poly([(18, 58), (56, 58), (62, 64), (14, 64)], accent, r=3)
    p.poly([(114, 66), (168, 66), (132, 110), (110, 110)], _mix(body, (150, 160, 176), 0.4), r=4)
    p.rect(122, 86, 158, 98, (190, 196, 206), r=6)
    p.oval(155, 92, 3, 5, (60, 64, 72), None)


# ---- buildings and street things

@_object("house", 200, 190, (247, 226, 180), (196, 69, 54), lo=0.8, hi=1.6)
def _house(p: _Pen, o: _Look) -> None:
    wall, roof = o.main, o.second
    brick = _mix(roof, (120, 60, 50), 0.4)
    p.rect(136, 30, 156, 70, brick)
    p.rect(132, 24, 160, 32, _dark(brick, 0.2), r=1.5)
    p.rect(24, 84, 176, 186, wall, None)
    p.rect(24, 172, 176, 186, _dark(wall, 0.1), None)
    p.rect(24, 84, 176, 186, None, p.edge(wall))
    roof_pts = [(8, 92), (100, 14), (192, 92)]
    p.poly(roof_pts, roof, None, r=5)
    p.poly([(100, 14), (192, 92), (100, 92)], _dark(roof, 0.14), None, r=5)
    p.poly([(14, 86), (186, 86), (192, 92), (8, 92)], _dark(roof, 0.28), None, r=1)
    p.poly(roof_pts, None, p.edge(roof), r=5)
    p.circle(100, 62, 10, _GLASS)
    p.stroke([(100, 53), (100, 71)], (250, 250, 250), 1.6)
    p.stroke([(91, 62), (109, 62)], (250, 250, 250), 1.6)
    door = _mix(roof, _WOOD, 0.55)
    p.rect(86, 124, 114, 186, door, r=3)
    p.rect(90, 131, 110, 152, None, _dark(door, 0.25), r=2, lw=1)
    p.rect(90, 158, 110, 180, None, _dark(door, 0.25), r=2, lw=1)
    p.circle(108, 157, 2.2, (240, 196, 60), None)
    p.rect(80, 184, 120, 189, (176, 176, 170), r=1.5)
    for x in (40, 128):
        _window(p, [(x, 112), (x + 32, 112), (x + 32, 146), (x, 146)],
                [(x + 18, 112), (x + 25, 112), (x + 13, 146), (x + 6, 146)], r=2)
        p.stroke([(x + 16, 113), (x + 16, 145)], (250, 250, 250), 2)
        p.stroke([(x + 1, 129), (x + 31, 129)], (250, 250, 250), 2)
        p.rect(x - 4, 146, x + 36, 151, (246, 246, 240), r=1.5)


@_object("building", 120, 300, (96, 125, 139), (178, 216, 240), lo=0.35, hi=4.0, text=True)
def _building(p: _Pen, o: _Look) -> None:
    wall, glass = o.main, o.second
    cols = max(2, min(7, round(1.4 + 5.4 * p.W / max(1.0, p.H))))
    x1, x2 = 14.0, 106.0
    cw = (x2 - x1) / cols
    ch = cw * p.sx * 1.3 / p.sy
    ground = min(70.0, ch * 1.7)
    gt = 300 - ground
    top, bottom = 30.0, gt - 8
    rows = max(1, int((bottom - top) / ch))
    ch = (bottom - top) / rows
    p.rect(78, 2, 100, 11, _dark(wall, 0.15), r=1.5)
    p.stroke([(30, 11), (30, 2)], _dark(wall, 0.4), 1.5)
    p.rect(6, 16, 114, 300, wall, None)
    p.rect(2, 9, 118, 19, _dark(wall, 0.28), r=2)
    for r_ in range(rows):
        for c_ in range(cols):
            wx1, wx2 = x1 + c_ * cw + cw * 0.17, x1 + (c_ + 1) * cw - cw * 0.17
            wy1, wy2 = top + r_ * ch + ch * 0.16, top + (r_ + 1) * ch - ch * 0.16
            lit = (r_ * 3 + c_ * 5 + r_ * c_) % 7 == 2
            ww = wx2 - wx1
            p.rect(wx1, wy1, wx2, wy2, (255, 224, 130) if lit else glass, _dark(wall, 0.35), r=1.2, lw=1)
            if not lit:
                p.poly([(wx1 + ww * 0.55, wy1), (wx1 + ww * 0.8, wy1), (wx1 + ww * 0.45, wy2),
                        (wx1 + ww * 0.2, wy2)], _GLARE, None)
    p.rect(6, gt, 114, 300, _dark(wall, 0.12), None)
    p.rect(4, gt - 3, 116, gt + 2, _dark(wall, 0.3), r=1)
    dw = 32.0
    dx1 = 60 - dw / 2
    p.rect(14, gt + ground * 0.32, dx1 - 7, 300 - ground * 0.12, glass, r=1)
    p.rect(dx1 + dw + 7, gt + ground * 0.32, 106, 300 - ground * 0.12, glass, r=1)
    p.rect(dx1, gt + ground * 0.3, dx1 + dw, 300, (70, 96, 120), r=1.5)
    p.stroke([(60, gt + ground * 0.32), (60, 299)], (150, 175, 195), 1)
    p.rect(dx1 - 6, gt + ground * 0.22, dx1 + dw + 6, gt + ground * 0.3, _dark(wall, 0.4), r=1)
    if o.text:
        sign = (40, 48, 60)
        p.rect(18, gt + 4, 102, gt + ground * 0.2, sign, r=1.5)
        p.text(22, gt + 5, 98, gt + ground * 0.2 - 1, o.text, _on(sign))
    p.rect(6, 16, 114, 300, None, p.edge(wall))


@_object("shop", 220, 190, (240, 236, 226), (220, 62, 62), lo=0.8, hi=1.8, text=True)
def _shop(p: _Pen, o: _Look) -> None:
    facade, awning = o.main, o.second
    p.rect(10, 28, 210, 188, facade, None)
    p.rect(10, 174, 210, 188, _dark(facade, 0.15), None)
    p.rect(10, 28, 210, 188, None, p.edge(facade))
    p.rect(4, 20, 216, 32, _dark(facade, 0.25), r=2)
    sign = (44, 62, 80)
    p.rect(30, 36, 190, 62, sign, r=4)
    p.text(36, 38, 184, 60, o.text or "SHOP", _on(sign))
    stripes, x0, x1 = 10, 6.0, 214.0
    sw = (x1 - x0) / stripes
    for i in range(stripes):
        colour = awning if i % 2 == 0 else (250, 250, 248)
        x = x0 + i * sw
        p.rect(x, 68, x + sw, 86, colour, None)
        p.pie(x + sw / 2, 86, sw / 2, 0, 180, colour)
        p.arc(x + sw / 2, 86, sw / 2, sw / 2, 0, 180, p.edge(awning) or colour, 1.0)
    p.rect(4, 64, 216, 70, _dark(awning, 0.2), r=2)
    _window(p, [(22, 104), (128, 104), (128, 170), (22, 170)], [(60, 104), (72, 104), (54, 170), (42, 170)])
    p.poly([(88, 104), (94, 104), (82, 170), (76, 170)], _GLARE, None)
    p.stroke([(75, 105), (75, 169)], (250, 250, 250), 2.4)
    door = _dark(awning, 0.35)
    p.rect(144, 102, 196, 188, door, r=2)
    _window(p, [(152, 112), (188, 112), (188, 150), (152, 150)], [(170, 112), (176, 112), (166, 150),
                                                                  (160, 150)], r=2)
    p.rect(182, 156, 186, 172, _METAL, None, r=1)


@_object("road", 400, 100, (78, 82, 90), (250, 250, 240), stretch=True)
def _road(p: _Pen, o: _Look) -> None:
    horizontal = p.w >= p.h
    long = p.w if horizontal else p.h

    def band(a1: float, c1: float, a2: float, c2: float, fill: Any, r: float = 0.0) -> None:
        if horizontal:
            p.rect(a1, c1, a2, c2, fill, None, r=r)
        else:
            p.rect(c1, a1, c2, a2, fill, None, r=r)

    asphalt, mark = o.main, o.second
    curb, walk = (160, 160, 156), (210, 208, 202)
    lo, hi = 0.0, 100.0
    if _truthy(o.shape.get("sidewalks")):
        s = 15.0
        band(0, 0, long, s, walk)
        band(0, 100 - s, long, 100, walk)
        a = 0.0
        while a < long:
            band(a, 0, a + 0.8, s, _dark(walk, 0.12))
            band(a + 12, 100 - s, a + 12.8, 100, _dark(walk, 0.12))
            a += 24
        band(0, s, long, s + 3, curb)
        band(0, 100 - s - 3, long, 100 - s, curb)
        lo, hi = s + 3, 100 - s - 3
    else:
        band(0, 0, long, 2.5, curb)
        band(0, 97.5, long, 100, curb)
        lo, hi = 2.5, 97.5
    band(0, lo, long, hi, asphalt)
    band(0, lo + 4, long, lo + 5.5, _mix(mark, asphalt, 0.25))
    band(0, hi - 5.5, long, hi - 4, _mix(mark, asphalt, 0.25))
    lanes = int(max(1, min(6, _number(o.shape.get("lanes")) or 2)))
    for j in range(1, lanes):
        c = lo + (hi - lo) * j / lanes
        a = 6.0
        while a < long:
            band(a, c - 2, min(a + 16, long), c + 2, mark, r=1)
            a += 30


@_object("sidewalk", 400, 100, (210, 208, 202), stretch=True)
def _sidewalk(p: _Pen, o: _Look) -> None:
    horizontal = p.w >= p.h
    long = p.w if horizontal else p.h

    def band(a1: float, c1: float, a2: float, c2: float, fill: Any) -> None:
        p.rect(*((a1, c1, a2, c2) if horizontal else (c1, a1, c2, a2)), fill, None)

    walk = o.main
    band(0, 0, long, 100, walk)
    band(0, 0, long, 3, _light(walk, 0.3))
    a = 0.0
    while a < long:
        band(a, 0, a + 1.2, 86, _dark(walk, 0.12))
        a += 44
    band(0, 86, long, 100, _dark(walk, 0.2))
    band(0, 86, long, 88, _dark(walk, 0.3))


@_object("crosswalk", 300, 100, (250, 250, 245), stretch=True)
def _crosswalk(p: _Pen, o: _Look) -> None:
    horizontal = p.w >= p.h
    long = p.w if horizontal else p.h
    n = max(3, round(long / 36))
    sw = long / (2 * n - 1)
    for i in range(n):
        a = i * 2 * sw
        box = (a, 6, a + sw, 94) if horizontal else (6, a, 94, a + sw)
        p.rect(*box, o.main, None, r=1.5)


@_object("traffic_light", 60, 240, (44, 48, 56), lo=0.8, hi=1.25)
def _traffic_light(p: _Pen, o: _Look) -> None:
    state = _light_state(o.shape.get("state")) or "red"
    p.rect(26, 110, 34, 234, (78, 82, 90), r=2)
    p.rect(16, 228, 44, 238, (78, 82, 90), r=3)
    p.rect(8, 4, 52, 116, o.main, r=10)
    for i, name in enumerate(("red", "yellow", "green")):
        cy, colour = 25 + i * 34, _LIGHTS[name]
        if name == state:
            p.circle(30, cy, 18, _a(colour, 70), None)
            p.circle(30, cy, 12, colour, _dark(colour, 0.3))
            p.circle(26, cy - 4, 3.5, (255, 255, 255, 150), None)
        else:
            p.circle(30, cy, 12, _mix(colour, (40, 40, 44), 0.72), None)


@_object("street_lamp", 100, 280, (55, 62, 72), (255, 232, 140), lo=0.8, hi=1.25)
def _street_lamp(p: _Pen, o: _Look) -> None:
    pole, light = o.main, o.second
    p.circle(79, 46, 20, _a(light, 70), None)
    p.stroke([(50, 64), (51, 40), (60, 25), (76, 22)], pole, 5, outline=True, smooth=True)
    p.poly([(44, 270), (46.5, 60), (53.5, 60), (56, 270)], pole)
    p.rect(40, 248, 60, 256, _dark(pole, 0.2), r=1.5)
    p.rect(36, 254, 64, 278, pole, r=4)
    p.poly([(64, 20), (94, 20), (99, 36), (59, 36)], pole, r=3)
    p.oval(79, 38, 13, 5, light, None)


@_object("bench", 220, 100, (184, 118, 64), (58, 63, 72), lo=0.8, hi=1.6)
def _bench(p: _Pen, o: _Look) -> None:
    wood, metal = o.main, o.second
    p.shadow(110, 96, 100, 3.5)
    for x in (34, 180):
        p.rect(x, 8, x + 6, 58, metal, r=1.5)
    for x in (28, 186):
        p.rect(x, 58, x + 7, 96, metal, r=1.5)
    for y1, y2 in ((8, 22), (27, 41)):
        p.rect(20, y1, 200, y2, wood, r=3)
        p.stroke([(28, y1 + 3.5), (190, y1 + 3.5)], _light(wood, 0.28), 1.2)
    p.rect(12, 50, 208, 61, wood, r=3)
    p.stroke([(20, 53.5), (198, 53.5)], _light(wood, 0.28), 1.2)
    p.rect(16, 61, 204, 67, _dark(wood, 0.25), r=2)


@_object("fence", 300, 100, (250, 250, 246), stretch=True)
def _fence(p: _Pen, o: _Look) -> None:
    w, h, paint = p.w, p.h, o.main
    p.rect(0, h * 0.3, w, h * 0.4, _dark(paint, 0.08))
    p.rect(0, h * 0.68, w, h * 0.78, _dark(paint, 0.08))
    n = max(2, round(w / (h * 0.3)))
    pitch = w / n
    pw = pitch * 0.66
    tip = min(pw * 0.5, h * 0.12)
    for i in range(n):
        x = i * pitch + (pitch - pw) / 2
        p.poly([(x, h - 1), (x, 2 + tip), (x + pw / 2, 2), (x + pw, 2 + tip), (x + pw, h - 1)], paint, r=1.5)


@_object("sign", 180, 220, (32, 130, 80), lo=0.6, hi=2.2, text=True)
def _sign(p: _Pen, o: _Look) -> None:
    board = o.main
    p.rect(84, 96, 96, 218, (130, 134, 140), r=2)
    p.rect(6, 6, 174, 102, board, r=10)
    on = _on(board)
    p.rect(13, 13, 167, 95, None, on, r=7, lw=2)
    if o.text:
        p.text(22, 20, 158, 88, o.text, on)


# ---- nature

@_object("tree", 140, 200, (92, 170, 72), (121, 85, 61), lo=0.8, hi=1.25)
def _tree(p: _Pen, o: _Look) -> None:
    leaves, bark = o.main, o.second
    p.shadow(70, 195, 50, 4)
    p.poly([(58, 196), (62, 128), (52, 104), (60, 102), (68, 116), (76, 98), (84, 102), (78, 128), (82, 196)],
           bark, r=3)
    p.rect(73, 128, 79, 194, _dark(bark, 0.15), None)
    p.blob([(70, 64, 48), (34, 92, 32), (106, 92, 32), (46, 48, 30), (96, 48, 30), (70, 112, 34)], leaves)
    for cx, cy, r in ((50, 42, 7), (34, 80, 5), (82, 32, 5)):
        p.circle(cx, cy, r, _light(leaves, 0.28), None)


@_object("pine", 120, 210, (46, 125, 70), (121, 85, 61), lo=0.8, hi=1.25)
def _pine(p: _Pen, o: _Look) -> None:
    leaves = o.main
    p.shadow(60, 205, 44, 3.5)
    p.rect(52, 176, 68, 206, o.second)
    for left, top, right in (((6, 182), (60, 96), (114, 182)), ((16, 134), (60, 54), (104, 134)),
                             ((28, 88), (60, 8), (92, 88))):
        pts = [left, top, right]
        p.poly(pts, leaves, None, r=6)
        p.poly([top, right, (60, left[1])], _dark(leaves, 0.18), None, r=6)
        p.poly(pts, None, p.edge(leaves), r=6)


@_object("bush", 160, 92, (80, 160, 70), (236, 72, 130), lo=0.8, hi=1.6)
def _bush(p: _Pen, o: _Look) -> None:
    p.blob([(40, 58, 30), (80, 44, 38), (122, 58, 30), (12, 52, 148, 90, 16)], o.main)
    p.circle(62, 34, 5, _light(o.main, 0.28), None)
    if "secondary" in o.given:
        for cx, cy in ((44, 52), (78, 30), (112, 50), (96, 68), (60, 72), (130, 70)):
            p.circle(cx, cy, 4, o.second)


@_object("flower", 70, 150, (236, 72, 130), (255, 200, 40), lo=0.8, hi=1.25)
def _flower(p: _Pen, o: _Look) -> None:
    green = (76, 160, 70)
    p.stroke([(35, 146), (37, 118), (34, 92), (35, 62)], green, 4, outline=True, smooth=True)
    p.poly(_leaf_pts((36, 118), (62, 100), 13), green)
    p.poly(_leaf_pts((35, 100), (9, 86), 11), green)
    for i in range(6):
        cx, cy = _polar(35, 46, 16, i * 60 - 90)
        p.poly(_oval_pts(cx, cy, 15, 9, i * 60 - 90, 24), o.main)
    p.circle(35, 46, 11, o.second)
    p.circle(32, 43, 4, _light(o.second, 0.4), None)


@_object("grass", 300, 40, (110, 190, 80), stretch=True)
def _grass(p: _Pen, o: _Look) -> None:
    w, h, base = p.w, p.h, o.main
    blade = min(h * 0.5, 40.0)
    n = max(4, round(w / 13))
    step = w / n
    for i in range(n):  # back row, darker
        x = i * step
        tall = blade * (0.6 + 0.4 * ((i * 37) % 11) / 10)
        lean = step * (0.15 if i % 3 else -0.1)
        p.poly([(x, blade + 2), (x + step * 0.5 + lean, blade - tall), (x + step, blade + 2)],
               _dark(base, 0.18), None)
    for i in range(n):  # front row
        x = (i + 0.5) * step - step * 0.5
        tall = blade * (0.35 + 0.4 * ((i * 53) % 7) / 6)
        p.poly([(x + step * 0.1, blade + 2), (x + step * 0.55, blade - tall), (x + step * 0.95, blade + 2)],
               _light(base, 0.08), None)
    p.rect(0, blade, w, h, base, None)
    p.rect(0, blade, w, blade + 2, _light(base, 0.08), None)


@_object("mountain", 300, 200, (120, 134, 156), (176, 189, 206), stretch=True)
def _mountain(p: _Pen, o: _Look) -> None:
    w, h = p.w, p.h

    def peak(lx: float, ax: float, ay: float, rx: float, colour: Any) -> None:
        pts = [(lx, h), (ax, ay), (rx, h)]
        p.poly(pts, colour, None, r=5)
        p.poly([(ax, ay), (rx, h), (ax + (rx - ax) * 0.3, h)], _dark(colour, 0.14), None, r=5)
        f = 0.26
        left = (ax + (lx - ax) * f, ay + (h - ay) * f)
        right = (ax + (rx - ax) * f, ay + (h - ay) * f)
        snow = [(ax, ay), right]
        for j in range(1, 5):
            t = j / 5
            snow.append((right[0] + (left[0] - right[0]) * t, right[1] + (h - ay) * (0.07 if j % 2 else -0.02)))
        snow.append(left)
        p.poly(snow, (250, 252, 255), None, r=5)
        p.poly(pts, None, p.edge(colour), r=5)

    peak(w * 0.36, w * 0.7, h * 0.22, w, o.second)
    peak(0, w * 0.36, h * 0.03, w * 0.8, o.main)


@_object("cloud", 200, 110, (255, 255, 255), lo=0.7, hi=1.6)
def _cloud(p: _Pen, o: _Look) -> None:
    white = o.main
    line = None if p.ink is False else (p.ink or _mix(white, (120, 150, 190), 0.45))
    p.blob([(62, 66, 34), (104, 48, 42), (148, 64, 32), (34, 80, 24), (172, 82, 22), (14, 64, 186, 104, 20)],
           white, shade=_mix(white, (150, 175, 205), 0.25), line=line)


@_object("sun", 200, 200, (255, 201, 40), (255, 170, 30), box=(800, 50, 950, 200))
def _sun(p: _Pen, o: _Look) -> None:
    body, ray = o.main, o.second
    for i in range(12):
        a = i * 30 - 90
        tip = 97 if i % 2 == 0 else 86
        p.poly([_polar(100, 100, 66, a - 8), _polar(100, 100, tip, a), _polar(100, 100, 66, a + 8)], ray, None, r=3)
    p.circle(100, 100, 58, body, _dark(body, 0.2) if p.ink is not False else None)
    p.circle(94, 94, 44, _light(body, 0.22), None)
    p.circle(80, 78, 9, (255, 255, 255, 120), None)


@_object("moon", 200, 200, (250, 226, 140), box=(800, 50, 950, 200))
def _moon(p: _Pen, o: _Look) -> None:
    full = str(o.shape.get("phase") or "").strip().lower().startswith("full")
    width, height = max(1, math.ceil(p.W) + 2), max(1, math.ceil(p.H) + 2)
    ox, oy = math.floor(p.left), math.floor(p.top)

    def disc(mask: Image.Image, cx: float, cy: float, r: float, value: int) -> None:
        x, y = p.P(cx, cy)
        rr = r * p.k
        ImageDraw.Draw(mask).ellipse([x - ox - rr, y - oy - rr, x - ox + rr, y - oy + rr], fill=value)

    inset = p.ow / p.k
    ink = p.edge(o.main)
    if isinstance(p.img, _TraceImage):  # Paint: the crescent as one outlined shape
        disc = _oval_pts(100, 100, 92, 92, 0, 72)
        if not full:
            outer = [q for q in disc if math.hypot(q[0] - 142, q[1] - 76) > 76]
            start = max(range(len(disc)), key=lambda i: disc[i] in outer and disc[i - 1] not in outer)
            outer = [disc[(start + i) % len(disc)] for i in range(len(disc)) if disc[(start + i) % len(disc)] in outer]
            a1 = math.atan2(outer[-1][1] - 76, outer[-1][0] - 142)
            a2 = math.atan2(outer[0][1] - 76, outer[0][0] - 142)
            a2 += 2 * math.pi * round((a1 - a2) / (2 * math.pi))  # the shorter way round...
            mid = (a1 + a2) / 2
            if math.hypot(142 + 76 * math.cos(mid) - 100, 76 + 76 * math.sin(mid) - 100) > 92:
                a2 += 2 * math.pi if a2 < a1 else -2 * math.pi  # ...unless that way lies outside the disc
            inner = [(142 + 76 * math.cos(a1 + (a2 - a1) * i / 24), 76 + 76 * math.sin(a1 + (a2 - a1) * i / 24))
                     for i in range(1, 24)]
            disc = outer + inner
        p.poly(disc, o.main, ink)
        for cx, cy, r in ((48, 104, 11), (72, 150, 7), (52, 64, 6)):
            p.circle(cx, cy, r, _dark(o.main, 0.1), None)
        return
    for colour, grow in ((ink, 0.0), (o.main, -inset)):
        if colour is None:
            continue
        mask = Image.new("L", (width, height), 0)
        disc(mask, 100, 100, 92 + grow, 255)
        if not full:
            disc(mask, 142, 76, 76 - grow, 0)
        p.img.paste(colour, (ox, oy, ox + width, oy + height), mask)
    for cx, cy, r in ((48, 104, 11), (72, 150, 7), (52, 64, 6)):
        p.circle(cx, cy, r, _dark(o.main, 0.1), None)


# ---- people and animals

@_object("person", 80, 200, (52, 152, 219), (52, 73, 94), lo=0.9, hi=1.15)
def _person(p: _Pen, o: _Look) -> None:
    shirt, trousers, skin, hair = o.main, o.second, o.skin, o.hair
    style = str(o.shape.get("hair_style") or "").lower()
    p.shadow(40, 195, 30, 3.5)
    if style == "long":
        p.rect(19, 26, 61, 74, hair, r=16)
    p.poly([(21, 110), (39, 110), (38, 180), (24, 180)], trousers, r=3)
    p.poly([(41, 110), (59, 110), (56, 180), (42, 180)], trousers, r=3)
    p.stroke([(40, 116), (40, 178)], _dark(trousers, 0.25), 0.8)
    shoes = (52, 52, 58)
    p.rect(21, 176, 41, 190, shoes, r=6)
    p.rect(43, 176, 63, 190, shoes, r=6)
    p.rect(35, 44, 45, 60, skin)
    p.poly([(22, 55), (58, 55), (63, 65), (60, 114), (20, 114), (17, 65)], shirt, r=9)
    p.poly([(31, 56), (40, 64), (49, 56)], skin, None, r=2)
    p.rect(21, 108, 59, 114, _dark(trousers, 0.35), None)
    wave = str(o.shape.get("pose") or "").lower() in ("wave", "waving", "hello", "hi")
    p.stroke([(20, 62), (13.5, 87)], shirt, 12, outline=True)
    p.stroke([(13.5, 88), (12.5, 105)], skin, 9, outline=True)
    p.circle(12.5, 108, 5.5, skin)
    if wave:
        p.stroke([(60, 62), (67.5, 46)], shirt, 12, outline=True)
        p.stroke([(68, 45), (70.5, 29)], skin, 9, outline=True)
        p.circle(71, 24, 5.5, skin)
    else:
        p.stroke([(60, 62), (66.5, 87)], shirt, 12, outline=True)
        p.stroke([(66.5, 88), (67.5, 105)], skin, 9, outline=True)
        p.circle(67.5, 108, 5.5, skin)
    p.circle(21.5, 32, 4, skin)
    p.circle(58.5, 32, 4, skin)
    p.circle(40, 30, 19, skin)
    if style not in ("bald", "none"):
        cap = [_polar(40, 29, 20.5, a) for a in range(180, 361, 15)]
        p.poly(cap + [(59, 27), (51, 18), (45, 23), (32, 21), (24, 28), (19.5, 30)], hair, r=1.5)
    eye = (40, 36, 40)
    p.circle(35, 32, 2.2, eye, None)
    p.circle(47, 32, 2.2, eye, None)
    p.arc(41, 36, 6, 4.5, 25, 155, (130, 64, 56), 1.3)
    p.circle(30.5, 38, 3, (255, 120, 120, 70), None)
    p.circle(51.5, 38, 3, (255, 120, 120, 70), None)


@_object("cat", 140, 150, (240, 150, 60), (255, 236, 210), lo=0.9, hi=1.15)
def _cat(p: _Pen, o: _Look) -> None:
    fur, pale = o.main, o.second
    p.shadow(70, 146, 48, 3.5)
    p.stroke([(100, 138), (122, 132), (131, 112), (128, 92), (120, 84)], fur, 10, outline=True, smooth=True)
    p.oval(70, 112, 40, 34, fur)
    p.oval(70, 117, 19, 24, pale, None)
    p.oval(53, 142, 12, 6, fur)
    p.oval(87, 142, 12, 6, fur)
    for side in (1, -1):
        ear = [(70 - 30 * side, 42), (70 - 28 * side, 6), (70 - 4 * side, 28)]
        p.poly(ear, fur, r=4)
        p.poly([(70 - 25 * side, 36), (70 - 24 * side, 16), (70 - 10 * side, 30)], (246, 170, 170), None, r=3)
    p.circle(70, 56, 33, fur)
    stripe = _dark(fur, 0.22)
    for x1, x2 in ((70, 70), (62, 63), (78, 77)):
        p.stroke([(x1, 25), (x2, 35)], stripe, 2.5)
    p.oval(62, 70, 10, 8, pale, None)
    p.oval(78, 70, 10, 8, pale, None)
    for x in (56, 84):
        p.oval(x, 54, 5, 6.5, (40, 40, 40), None)
        p.circle(x - 1.5, 51.5, 1.7, (255, 255, 255), None)
    p.poly([(66, 63), (74, 63), (70, 68)], (240, 120, 130), None, r=1.5)
    p.arc(66, 69, 4, 3, 0, 180, (90, 56, 56), 1.2)
    p.arc(74, 69, 4, 3, 0, 180, (90, 56, 56), 1.2)
    whisker = (96, 86, 86)
    for side in (1, -1):
        p.stroke([(70 - 16 * side, 69), (70 - 40 * side, 64)], whisker, 0.9)
        p.stroke([(70 - 16 * side, 72), (70 - 40 * side, 75)], whisker, 0.9)


@_object("dog", 200, 150, (196, 134, 78), (246, 228, 200), lo=0.9, hi=1.15)
def _dog(p: _Pen, o: _Look) -> None:
    fur, pale = o.main, o.second
    p.shadow(98, 146, 84, 3.5)
    p.stroke([(32, 74), (18, 56), (16, 38)], fur, 8, outline=True, smooth=True)
    far = _dark(fur, 0.18)
    p.rect(52, 96, 66, 142, far, r=6)
    p.rect(138, 96, 152, 142, far, r=6)
    p.rect(26, 62, 164, 114, fur, r=26)
    p.oval(96, 104, 40, 8, pale, None)
    p.rect(34, 96, 50, 144, fur, r=7)
    p.rect(120, 96, 136, 144, fur, r=7)
    p.stroke([(141, 64), (150, 90)], (220, 60, 60), 6)
    p.circle(151, 95, 4, (245, 200, 60))
    p.circle(160, 56, 27, fur)
    p.rect(166, 58, 196, 82, pale, r=11)
    p.oval(192, 63, 5, 4, (40, 36, 40), None)
    p.stroke([(176, 76), (186, 76)], _dark(fur, 0.5), 1.2)
    p.circle(167, 48, 3.8, (40, 36, 40), None)
    p.circle(166, 46.5, 1.3, (255, 255, 255), None)
    p.poly([(146, 34), (134, 40), (130, 72), (142, 74), (154, 46)], _dark(fur, 0.3), r=6)


@_object("bird", 130, 100, (52, 152, 219), (250, 235, 200), lo=0.9, hi=1.15)
def _bird(p: _Pen, o: _Look) -> None:
    feathers, belly = o.main, o.second
    beak = (245, 166, 35)
    for x1, x2 in ((56, 54), (70, 70)):
        p.stroke([(x1, 84), (x2, 96)], beak, 2.2)
        p.stroke([(x2, 96), (x2 - 6, 98)], beak, 1.6)
        p.stroke([(x2, 96), (x2 + 6, 98)], beak, 1.6)
    p.poly([(26, 50), (2, 36), (6, 60), (28, 64)], _dark(feathers, 0.15), r=3)
    p.oval(62, 58, 38, 28, feathers)
    p.oval(70, 70, 25, 13, belly, None)
    p.circle(96, 38, 21, feathers)
    p.poly([(36, 52), (70, 44), (84, 54), (62, 72), (40, 66)], _dark(feathers, 0.18), r=10)
    p.circle(102, 34, 4, (40, 40, 44), None)
    p.circle(101, 32.5, 1.3, (255, 255, 255), None)
    p.poly([(115, 34), (128, 41), (115, 47)], beak, r=2)


@_object("fish", 170, 110, (255, 140, 40), (255, 255, 255), lo=0.9, hi=1.2)
def _fish(p: _Pen, o: _Look) -> None:
    scales, stripe = o.main, o.second
    fin = _dark(scales, 0.12)
    p.poly([(30, 55), (4, 24), (14, 55), (4, 86)], fin, r=4)
    p.poly([(60, 22), (88, 6), (108, 24)], fin, r=4)
    p.poly([(72, 86), (86, 102), (98, 86)], fin, r=4)
    p.oval(84, 55, 58, 36, scales, None)
    p.poly([(66, 22), (76, 21), (76, 89), (66, 88)], stripe, None, r=2)
    p.poly([(100, 23), (110, 24.5), (110, 85.5), (100, 87)], stripe, None, r=2)
    p.oval(84, 55, 58, 36, None, p.edge(scales))
    p.arc(100, 55, 10, 22, 300, 60, _dark(scales, 0.3), 1.4)
    p.circle(118, 46, 8, (255, 255, 255))
    p.circle(120, 46, 4.5, (34, 34, 40), None)
    p.circle(118.5, 44.5, 1.4, (255, 255, 255), None)
    p.stroke([(133, 63), (139, 61)], _dark(scales, 0.45), 1.4)
    p.circle(152, 34, 4, (255, 255, 255, 90), (120, 180, 220), lw=1)
    p.circle(160, 18, 3, (255, 255, 255, 90), (120, 180, 220), lw=1)


# ---- symbols

@_object("heart", 200, 180, (231, 60, 80), lo=0.85, hi=1.2)
def _heart(p: _Pen, o: _Look) -> None:
    raw = []
    for i in range(96):
        t = 2 * math.pi * i / 96
        raw.append((16 * math.sin(t) ** 3,
                    -(13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t))))
    xs, ys = [x for x, _ in raw], [y for _, y in raw]
    sx, sy = 188 / (max(xs) - min(xs)), 168 / (max(ys) - min(ys))
    pts = [(6 + (x - min(xs)) * sx, 6 + (y - min(ys)) * sy) for x, y in raw]
    p.poly(pts, o.main)
    p.poly(_oval_pts(58, 48, 18, 10, -35), (255, 255, 255, 110), None)


@_object("arrow", 200, 100, (52, 152, 219), stretch=True)
def _arrow(p: _Pen, o: _Look) -> None:
    vertical = o.facing in ("up", "down")
    long = p.h if vertical else p.w
    off = ((p.w if vertical else p.h) - 100) / 2
    head = min(48.0, long * 0.5)
    shape = [(0, 33), (long - head, 33), (long - head, 6), (long, 50), (long - head, 94), (long - head, 67), (0, 67)]
    if vertical:
        pts = [(off + c, (long - a) if o.facing == "up" else a) for a, c in shape]
    else:
        pts = [(a, off + c) for a, c in shape]
    p.poly(pts, o.main, r=4)


@_object("speech_bubble", 240, 100, (255, 255, 255), stretch=True, text=True)
def _speech_bubble(p: _Pen, o: _Look) -> None:
    w, h, fill = p.w, p.h, o.main
    body_bottom = h * 0.76
    tail = [(w * 0.2, body_bottom - 8), (w * 0.12, h - 2), (w * 0.36, body_bottom - 4)]
    p.poly(tail, fill)
    p.rect(2, 2, w - 2, body_bottom, fill, r=22)
    gx, gy = sum(x for x, _ in tail) / 3, sum(y for _, y in tail) / 3
    p.poly([(gx + (x - gx) * 0.8, gy + (y - gy) * 0.8) for x, y in tail], fill, None)
    if o.text:
        p.text(14, 8, w - 14, body_bottom - 6, o.text, _on(fill), bold=False)


@_object("sky", 400, 300, (86, 160, 232), (205, 234, 252), stretch=True, box=(0, 0, 1000, 1000))
def _sky(p: _Pen, o: _Look) -> None:
    bottom = o.second if "secondary" in o.given or "fill" not in o.given else _light(o.main, 0.6)
    _gradient(p, o.main, bottom)


@_object("ground", 400, 150, (124, 196, 92), stretch=True, box=(0, 620, 1000, 1000))
def _ground(p: _Pen, o: _Look) -> None:
    _gradient(p, _light(o.main, 0.06), _dark(o.main, 0.12))
    p.rect(0, 0, p.w, 1.5, _light(o.main, 0.2), None)


def _gradient(p: _Pen, top: Any, bottom: Any) -> None:
    if isinstance(p.img, _TraceImage):  # Paint is flat: a few bands, top to bottom
        bands = max(3, min(6, round(p.H / 90)))
        for i in range(bands):
            p.d.rectangle([p.left, p.top + p.H * i / bands, p.left + p.W, p.top + p.H * (i + 1) / bands],
                          fill=_mix(top, bottom, (i + 0.5) / bands))
        return
    x, y = round(p.left), round(p.top)
    w, h = max(1, round(p.left + p.W) - x), max(1, round(p.top + p.H) - y)
    p.img.paste(tuple(top), (x, y, x + w, y + h))
    mask = Image.linear_gradient("L").resize((1, h)).resize((w, h))
    p.img.paste(tuple(bottom), (x, y, x + w, y + h), mask)


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value > 0
    return str(value or "").strip().lower() in ("yes", "true", "both", "on", "1", "y", "with", "both sides")


def _light_state(value: Any) -> str:
    text = str(value or "").strip().lower()
    for word, state in (("red", "red"), ("stop", "red"), ("yellow", "yellow"), ("amber", "yellow"),
                        ("orange", "yellow"), ("green", "green"), ("go", "green")):
        if word in text:
            return state
    return ""


OBJECT_TYPES = tuple(_OBJECTS)
# Drawn behind everything else unless a "z" is given, so a scene can be listed in any order.
_BACK_Z = {"sky": -40.0, "sun": -35.0, "moon": -35.0, "cloud": -30.0, "mountain": -25.0, "ground": -20.0,
           "road": -12.0, "sidewalk": -12.0, "crosswalk": -11.0}


# Plain colour words on an object mean these softer illustration colours ("red" is not #FF0000).
_FLAT = {
    "red": (220, 53, 53), "blue": (45, 114, 210), "green": (56, 158, 76), "yellow": (247, 201, 35),
    "orange": (243, 140, 30), "purple": (142, 78, 180), "violet": (150, 90, 200), "pink": (240, 110, 160),
    "black": (48, 50, 58), "white": (246, 247, 249), "gray": (140, 146, 156), "grey": (140, 146, 156),
    "brown": (150, 96, 58), "silver": (190, 196, 204), "gold": (230, 180, 40), "cyan": (40, 190, 210),
    "navy": (40, 58, 110), "teal": (30, 150, 150), "lime": (130, 200, 60), "magenta": (210, 60, 160),
}


def _object_colour(shape: dict[str, Any], key: str, default: Any, index: int, warnings: list[str]) -> Any:
    raw = shape.get(key)
    if _no_colour(raw):
        return default
    text = raw.strip().lower() if isinstance(raw, str) else ""
    if text in _FLAT:
        return _FLAT[text]
    shade = re.fullmatch(r"(dark|deep|light|pale|bright)[\s_\-]*([a-z]+)", text)
    if shade and shade.group(2) in _FLAT:
        flat = _FLAT[shade.group(2)]
        return _dark(flat, 0.32) if shade.group(1) in ("dark", "deep") else _light(flat, 0.4)
    rgb = parse_colour(raw)
    words = isinstance(raw, str) and re.fullmatch(r"[a-z\s_\-]+", raw.strip().lower())
    for name, flat in _FLAT.items():  # "blue jeans", "Red": a plain colour word too (not #FF0000)
        if words and rgb is not None and ImageColor.getrgb(name)[:3] == rgb:
            return flat
    if rgb is None:
        warnings.append(f"shape {index}: unknown colour {str(raw)[:30]!r} for {key}, used the usual one")
        return default
    return rgb


def _draw_object(img: Image.Image, d: ImageDraw.ImageDraw, c: _Canvas, shape: dict[str, Any], index: int,
                 warnings: list[str]) -> None:
    name = shape["type"]
    if name == "tree" and any(w in str(shape.get("style") or "").lower() for w in _PINE_WORDS):
        name = "pine"
    kind = _OBJECTS[name]
    box = _box(shape.get("box")) if "box" in shape else None
    if box is None:
        center = _pair(shape.get("center")) if "center" in shape else None
        if center is not None:
            r = _number(shape.get("radius"))
            r = r if r is not None and r > 0 else (_number(shape.get("size")) or 120) / 2
            box = [center[0] - r, center[1] - r, center[0] + r, center[1] + r]
        elif kind.box is not None:
            box = list(kind.box)
        else:
            raise _Skip("needs box [x1,y1,x2,y2]")
    box = [min(max(v, -_REACH), 1000 + _REACH) for v in box]  # what is past that is never seen
    b = c.box(box)
    bw, bh = b[2] - b[0], b[3] - b[1]
    if bw < 2 or bh < 2:
        raise _Skip("its box is too small")
    if kind.stretch:
        left, top, width, height = b[0], b[1], bw, bh
        # a thin strip is drawn stretched, not as thousands of tiny pieces
        ratio = min(max(bw / bh, 1 / _MAX_STRETCH), _MAX_STRETCH)
        w, h = (100 * ratio, 100.0) if ratio >= 1 else (100.0, 100 / ratio)
    else:
        natural = kind.w / kind.h
        aspect = min(max(bw / bh, natural * kind.lo), natural * kind.hi)
        width, height = (bh * aspect, bh) if bw / bh > aspect else (bw, bw / aspect)
        left, top = b[0] + (bw - width) / 2, b[3] - height
        w, h = kind.w, kind.h
    traffic = name == "traffic_light" and "state" not in shape and _light_state(shape.get("fill"))
    if traffic:  # "a green traffic light": the colour is the light that is on
        shape = {**shape, "state": shape.get("fill"), "fill": None}
    given = frozenset(k for k in ("fill", "secondary", "skin", "hair") if not _no_colour(shape.get(k)))
    look = _Look(
        main=_object_colour(shape, "fill", kind.main, index, warnings),
        second=_object_colour(shape, "secondary", kind.second, index, warnings),
        skin=_object_colour(shape, "skin", (241, 194, 155), index, warnings),
        hair=_object_colour(shape, "hair", (92, 64, 45), index, warnings),
        text=str(shape.get("text") or "").strip()[:120] if not isinstance(shape.get("text"), (dict, list)) else "",
        facing=_facing(shape.get("facing")) or "right", shape=shape, given=given)
    ink: Any = None
    if "outline" in shape:
        ink = False if _no_colour(shape.get("outline")) else parse_colour(shape.get("outline"))
        if ink is None:
            warnings.append(f"shape {index}: unknown colour {str(shape.get('outline'))[:30]!r} for outline")
    ow = max(c.ss * 0.6, min(c.u(2.2), min(width, height) * 0.03))
    pen = _Pen(img, d, left, top, width, height, w, h, look.facing == "left", ow, ink)
    kind.draw(pen, look)
    if look.text and not kind.text:
        _name_tag(d, look.text, (left, top, left + width, top + height), b, c)


def _name_tag(d: ImageDraw.ImageDraw, text: str, fitted: tuple[float, float, float, float], box: list[float],
              c: _Canvas) -> None:
    """A label above an object (or along its top when there is no room above it in its box)."""
    left, top, right, bottom = fitted
    tall = min(c.u(44), max(c.u(16), (bottom - top) * 0.2))
    above = top - box[1] >= tall * 1.1
    y2 = top - tall * 0.1 if above else top + tall
    y1 = y2 - tall
    mid, half = (left + right) / 2, max(right - left, c.u(160)) / 2
    rect = [max(box[0], mid - half), y1, min(box[2], mid + half), y2]
    _fit_text(d, text, rect, (34, 36, 46))


def canvas_size(args: dict[str, Any]) -> tuple[int, int]:
    w = int(_number(args.get("width")) or DEFAULT_SIZE[0])
    h = int(_number(args.get("height")) or DEFAULT_SIZE[1])
    w, h = max(64, min(MAX_SIDE, w)), max(64, min(MAX_SIDE, h))
    if w * h > _MAX_PIXELS:  # what a saved image may hold
        k = math.sqrt(_MAX_PIXELS / (w * h))
        w, h = int(w * k), int(h * k)
    return w, h


def _bound(shape: Any) -> None:
    """Radii, widths and text sizes no larger than anything the canvas can show, in place."""
    if not isinstance(shape, dict):
        return
    for key, top in (("radius", _MAX_RADIUS), ("rx", _MAX_RADIUS), ("ry", _MAX_RADIUS), ("width", _MAX_WIDTH),
                     ("size", _MAX_TEXT)):
        n = _number(shape.get(key))
        if n is not None and abs(n) > top:
            shape[key] = math.copysign(top, n)


def _scene(args: dict[str, Any], width: int, height: int
           ) -> tuple[tuple[int, int, int], list[Any], list[int], list[str]]:
    """(background, tidied shapes, the order they are drawn in, warnings) for a canvas of this size."""
    warnings: list[str] = []
    background = (255, 255, 255)
    if not _no_colour(args.get("background")):
        background = parse_colour(args.get("background")) or background
        if parse_colour(args.get("background")) is None:
            warnings.append(f"unknown background colour {str(args.get('background'))[:30]!r}, used white")
    raw_shapes = args.get("shapes") if isinstance(args.get("shapes"), list) else []
    shapes = [tidy_shape(s) for s in raw_shapes[:MAX_SHAPES]]
    how = to_grid(shapes, width, height)
    if how:
        warnings.append(f"coordinates looked like {how}; mapped them onto the 0-1000 grid")
    for shape in shapes:
        _bound(shape)

    def z(shape: Any) -> float:
        if not isinstance(shape, dict):
            return 0.0
        n = _number(shape.get("z"))
        return n if n is not None else _BACK_Z.get(str(shape.get("type")), 0.0)

    order = sorted(range(len(shapes)), key=lambda i: z(shapes[i]))
    return background, shapes, order, warnings


def _draw_all(d: Any, c: _Canvas, img: Any, shapes: list[Any], order: list[int], warnings: list[str],
              before: Callable[[int], None] | None = None) -> tuple[int, list[dict[str, Any]]]:
    drawn, skipped = 0, []
    for i in order:
        shape = shapes[i]
        if not isinstance(shape, dict):
            skipped.append({"index": i, "type": "", "reason": "not an object"})
            continue
        if before is not None:
            before(i)
        try:
            _draw_shape(d, c, shape, i, warnings, img)
            drawn += 1
        except _Skip as exc:
            skipped.append({"index": i, "type": str(shape.get("type") or "")[:30], "reason": str(exc)})
        except (ValueError, TypeError, OverflowError, ZeroDivisionError) as exc:
            skipped.append({"index": i, "type": str(shape.get("type") or "")[:30],
                            "reason": f"could not be drawn ({type(exc).__name__})"})
    skipped.sort(key=lambda s: s["index"])
    return drawn, skipped


def render(args: dict[str, Any]) -> tuple[Image.Image, int, list[dict[str, Any]], list[str]]:
    """(picture, shapes drawn, shapes skipped with why, colour warnings). Pure: touches no files."""
    width, height = canvas_size(args)
    ss = _SUPERSAMPLE
    while ss > 1 and width * height * ss * ss > _MAX_WORK_PIXELS:
        ss -= 1
    background, shapes, order, warnings = _scene(args, width, height)
    img = Image.new("RGB", (width * ss, height * ss), background)
    d = ImageDraw.Draw(img, "RGBA")  # shadows, glows and shines are see-through
    drawn, skipped = _draw_all(d, _Canvas(width, height, ss), img, shapes, order, warnings)
    if ss > 1:
        img = img.reduce(ss)  # the average of each ss x ss block: smooth edges, exact flat colours
    return img, drawn, skipped, warnings


# --------------------------------------------------------------------------- tracing (drawing in Paint)
#
# ``trace`` draws the same picture with the same code, but through a recorder that stands in for
# ImageDraw: every rectangle, oval, polygon, line, arc, pie and piece of text becomes a ``Part`` (a vector
# path with a flat fill and outline colour, in pixels of the given size), in the order it is drawn. It
# also draws them on a plain picture of its own, so see-through colours (shadows, glare, glows) can be
# turned into the flat colour they come out as there. voxling.win.paint draws the parts in Paint.

class _TraceImage:
    """Stands in for the picture an object pastes into (gradients, the moon's mask)."""

    def __init__(self, rec: "_Recorder"):
        self.rec = rec

    def paste(self, colour: Any, box: Any = None, mask: Image.Image | None = None) -> None:
        self.rec.paste(colour, box, mask)


class _Recorder:
    """The ImageDraw calls the drawing code makes, recorded as parts (and drawn on ``sim``)."""

    def __init__(self, sim: Image.Image):
        from voxling.win.paint import Part

        self.Part = Part
        self.sim = sim
        self.real = ImageDraw.Draw(sim, "RGBA")
        self.parts: list[Any] = []
        self.group = 0
        self._caps: list[tuple[float, float, float]] = []  # round ends of the last line: (x, y, width)
        self._in_group = 0  # parts of the shape being drawn
        self.simplified: set[int] = set()  # shapes with parts left out (too many for Paint)

    # -- helpers
    @staticmethod
    def _xy(xy: Any) -> list[tuple[float, float]]:
        flat: list[float] = []
        for v in xy:
            if isinstance(v, (list, tuple)):
                flat.extend(float(n) for n in v[:2])
            else:
                flat.append(float(v))
        return [(flat[i], flat[i + 1]) for i in range(0, len(flat) - 1, 2)]

    def _box(self, xy: Any) -> tuple[float, float, float, float]:
        pts = self._xy(xy)
        (x1, y1), (x2, y2) = pts[0], pts[1]
        return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))

    def _sample(self, x: float, y: float) -> tuple[int, int, int]:
        xi = min(max(0, int(x)), self.sim.width - 1)
        yi = min(max(0, int(y)), self.sim.height - 1)
        return self.sim.getpixel((xi, yi))[:3]

    def _flat(self, colour: Any, draw: Callable[[], None], inside: tuple[float, float] | None) -> Any:
        """Draw on the plain picture; a see-through colour comes back as the flat colour it made there
        (None when it made no visible difference)."""
        if colour is None or len(colour) < 4 or colour[3] >= 255 or inside is None:
            draw()
            return tuple(colour[:3]) if colour is not None else None
        before = self._sample(*inside)
        draw()
        after = self._sample(*inside)
        return after if sum(abs(a - b) for a, b in zip(after, before)) > 9 else None

    def _add(self, **kw: Any) -> None:
        if kw.get("fill") is None and kw.get("line") is None and not kw.get("runs"):
            return
        if self._in_group >= MAX_PARTS_PER_SHAPE or len(self.parts) >= MAX_PARTS:
            self.simplified.add(self.group)
            return
        self._in_group += 1
        self.parts.append(self.Part(group=self.group, **kw))

    # -- the ImageDraw calls the drawing code makes
    def rectangle(self, xy: Any, fill: Any = None, outline: Any = None, width: float = 1) -> None:
        b = self._box(xy)
        inside = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        f = self._flat(fill, lambda: self.real.rectangle(b, fill=fill, outline=outline, width=int(width)), inside)
        self._add(kind="rect", box=b, fill=f, line=_opaque(outline), width=float(width) if outline else 0.0)

    def rounded_rectangle(self, xy: Any, radius: float = 0, fill: Any = None, outline: Any = None,
                          width: float = 1) -> None:
        b = self._box(xy)
        r = max(0.0, min(float(radius), (b[2] - b[0]) / 2, (b[3] - b[1]) / 2))
        corners = [(b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3])]
        pts = _round_corners(corners, r, 6) if r >= 1 else corners
        inside = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        f = self._flat(fill, lambda: self.real.rounded_rectangle(b, radius=r, fill=fill, outline=outline,
                                                                 width=int(width)), inside)
        self._add(kind="poly", points=pts, fill=f, line=_opaque(outline), width=float(width) if outline else 0.0)

    def ellipse(self, xy: Any, fill: Any = None, outline: Any = None, width: float = 1) -> None:
        b = self._box(xy)
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        for i, (x, y, w) in enumerate(self._caps):  # the round end of a line: part of the line in Paint
            if fill is not None and outline is None and abs(cx - x) < 0.6 and abs(cy - y) < 0.6 and \
                    abs((b[2] - b[0]) - w) < 0.6:
                self._caps.pop(i)
                self.real.ellipse(b, fill=fill)
                return
        f = self._flat(fill, lambda: self.real.ellipse(b, fill=fill, outline=outline, width=int(width)), (cx, cy))
        self._add(kind="oval", box=b, fill=f, line=_opaque(outline), width=float(width) if outline else 0.0)

    def polygon(self, xy: Any, fill: Any = None, outline: Any = None, width: float = 1) -> None:
        pts = self._xy(xy)
        if len(pts) < 2:
            return
        f = self._flat(fill, lambda: self.real.polygon(pts, fill=fill, outline=outline, width=int(width)),
                       _inside(pts))
        self._add(kind="poly", points=pts, fill=f, line=_opaque(outline), width=float(width) if outline else 0.0)

    def line(self, xy: Any, fill: Any = None, width: float = 0, joint: Any = None) -> None:
        pts = self._xy(xy)
        if not pts or fill is None:
            return
        self.real.line(pts, fill=fill, width=int(width), joint=joint)
        w = max(1.0, float(width))
        self._caps = [(pts[0][0], pts[0][1], w), (pts[-1][0], pts[-1][1], w)] if w >= 3 else []
        colour = fill if len(fill) < 4 or fill[3] >= 255 else self._sample(*pts[len(pts) // 2])
        self._add(kind="line", points=pts, line=tuple(colour[:3]), width=w)

    def arc(self, xy: Any, start: float, end: float, fill: Any = None, width: float = 1) -> None:
        b = self._box(xy)
        self.real.arc(b, start, end, fill=fill, width=int(width))
        if fill is not None:
            self._add(kind="line", points=_arc_pts(b, start, end), line=_opaque(fill), width=max(1.0, float(width)))

    def pieslice(self, xy: Any, start: float, end: float, fill: Any = None, outline: Any = None,
                 width: float = 1) -> None:
        b = self._box(xy)
        pts = [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)] + _arc_pts(b, start, end)
        f = self._flat(fill, lambda: self.real.pieslice(b, start, end, fill=fill, outline=outline,
                                                        width=int(width)), _inside(pts))
        self._add(kind="poly", points=pts, fill=f, line=_opaque(outline), width=float(width) if outline else 0.0)

    def multiline_textbbox(self, *args: Any, **kwargs: Any) -> Any:
        return self.real.multiline_textbbox(*args, **kwargs)

    def multiline_text(self, xy: Any, text: str, fill: Any = None, **kwargs: Any) -> None:
        """Text becomes rows of pixels (drawn with the pencil, like a printer)."""
        mask = Image.new("L", self.sim.size, 0)
        ImageDraw.Draw(mask).multiline_text(xy, text, fill=255, **kwargs)
        self.real.multiline_text(xy, text, fill=fill, **kwargs)
        runs = _runs(mask.point(lambda v: 255 if v >= 110 else 0))
        if runs and fill is not None:
            self._add(kind="runs", runs=runs, fill=_opaque(fill))

    def paste(self, colour: Any, box: Any, mask: Image.Image | None) -> None:
        if box is None:
            box = (0, 0, self.sim.width, self.sim.height)
        x1, y1, x2, y2 = (int(v) for v in box)
        colour = tuple(colour)
        if mask is None:
            self.sim.paste(colour[:3], (x1, y1, x2, y2))
            self._add(kind="rect", box=(x1, y1, x2, y2), fill=colour[:3], line=None, width=0.0)
            return
        self.sim.paste(colour[:3], (x1, y1, x2, y2), mask)
        full = Image.new("L", self.sim.size, 0)
        full.paste(mask.point(lambda v: 255 if v >= 128 else 0), (x1, y1))
        runs = _runs(full)
        if runs:
            self._add(kind="runs", runs=runs, fill=colour[:3])


def _opaque(colour: Any) -> Any:
    return tuple(colour[:3]) if colour is not None else None


def _arc_pts(b: tuple[float, float, float, float], start: float, end: float) -> list[tuple[float, float]]:
    """Points along an arc of the ellipse in box ``b`` (degrees clockwise from 3 o'clock, as Pillow draws)."""
    while end <= start:
        end += 360
    end = min(end, start + 360)
    cx, cy, rx, ry = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2, (b[2] - b[0]) / 2, (b[3] - b[1]) / 2
    n = max(4, min(_MAX_ARC_POINTS, int((end - start) / 360 * max(16, math.pi * (rx + ry) / 3))))
    out = []
    for i in range(n + 1):
        a = math.radians(start + (end - start) * i / n)
        out.append((cx + rx * math.cos(a), cy + ry * math.sin(a)))
    return out


def _inside_polygon(x: float, y: float, pts: list[tuple[float, float]]) -> bool:
    inside = False
    j = len(pts) - 1
    for i in range(len(pts)):
        (xi, yi), (xj, yj) = pts[i], pts[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-9) + xi:
            inside = not inside
        j = i
    return inside


def _inside(pts: list[tuple[float, float]]) -> tuple[float, float] | None:
    """A point inside a polygon (its centre if that is inside), or None for a polygon with no inside."""
    if len(pts) < 3:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
    if _inside_polygon(cx, cy, pts):
        return (cx, cy)
    for y in (cy, (min(ys) * 2 + max(ys)) / 3, (min(ys) + max(ys) * 2) / 3):
        cuts = []
        j = len(pts) - 1
        for i in range(len(pts)):
            (xi, yi), (xj, yj) = pts[i], pts[j]
            if (yi > y) != (yj > y):
                cuts.append((xj - xi) * (y - yi) / ((yj - yi) or 1e-9) + xi)
            j = i
        cuts.sort()
        for a, b in zip(cuts[0::2], cuts[1::2]):
            if b - a > 1:
                return ((a + b) / 2, y)
    return None


def _runs(mask: Image.Image) -> list[tuple[int, int, int]]:
    """(y, x1, x2) for every row of lit pixels in a 0/255 mask."""
    import numpy as np

    box = mask.getbbox()
    if box is None:
        return []
    arr = np.asarray(mask.crop(box)) > 0
    out = []
    for y in range(arr.shape[0]):
        row = arr[y]
        if not row.any():
            continue
        edges = np.flatnonzero(np.diff(np.concatenate(([0], row.view(np.int8), [0]))))
        for a, b in zip(edges[0::2], edges[1::2]):
            out.append((box[1] + y, box[0] + int(a), box[0] + int(b) - 1))
    return out


@dataclass
class Trace:
    width: int
    height: int
    background: tuple[int, int, int]
    parts: list[Any]
    drawn: int
    skipped: list[dict[str, Any]]
    warnings: list[str]
    sim: Image.Image  # what the parts look like drawn flat, one after another


def trace(args: dict[str, Any], size: tuple[int, int] | None = None) -> Trace:
    """The picture as Paint parts, in pixels of ``size`` (default: the picture's own size). Pure."""
    width, height = size or canvas_size(args)
    width, height = max(8, int(width)), max(8, int(height))
    background, shapes, order, warnings = _scene(args, width, height)
    sim = Image.new("RGB", (width, height), background)
    rec = _Recorder(sim)

    def start(i: int) -> None:
        rec.group = i
        rec._caps = []
        rec._in_group = 0

    drawn, skipped = _draw_all(rec, _Canvas(width, height, 1), _TraceImage(rec), shapes, order, warnings, start)
    if rec.simplified:
        warnings.append(f"shapes {sorted(rec.simplified)[:12]} were simplified for Paint (too many pieces)")
    return Trace(width, height, background, rec.parts, drawn, skipped, warnings, sim)


# --------------------------------------------------------------------------- where it goes

def _clean_title(raw: Any) -> str:
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(raw or ""))
    text = " ".join(text.split())[:60].strip(" .")
    if not text:
        return ""
    try:
        return _check_name(text)
    except Refused:
        return ""


def _unique(folder: Path, title: str) -> Path:
    stem = title or f"Drawing {datetime.now().strftime('%Y-%m-%d %H%M%S')}"
    for n in range(1, 1000):
        path = folder / (f"{stem}.png" if n == 1 else f"{stem} {n}.png")
        if not path.exists() and not path.is_symlink():
            return path
    raise Refused(_SAVE_ERROR)


def no_file(args: dict[str, Any]) -> bool:
    """The user asked for no file (``core.save_place``: drawing on a canvas, nothing said about saving)."""
    return args.get("_no_file") is True


def _scratch_png(img: Image.Image, title: str) -> Path | None:
    """A throwaway copy of the picture outside the user's folders (the temp folder), only so that Paint can open
    it when it cannot be drawn live; None when it cannot be written."""
    try:
        folder = Path(tempfile.mkdtemp(prefix="voxling-drawing-"))
        path = folder / f"{title or 'Drawing'}.png"
        img.save(path, "PNG")
        return path
    except OSError:
        return None


def plan_destination(args: dict[str, Any], ctx: SkillContext) -> tuple[Path, bool] | None:
    """(new PNG path, whether its folder may be created): Pictures\\Voxling by default, an existing
    folder, or a new .png name; refused with a plain sentence where Voxling may not write. None: no file
    (``no_file``)."""
    if no_file(args):
        return None
    title = _clean_title(args.get("title"))
    raw = str(args.get("path") or "").strip().strip("\"'")
    if not raw:
        folder = (ctx.known_folder("Pictures") / "Voxling").resolve()
        path, create = _unique(folder, title), True
    else:
        if PureWindowsPath(raw).drive.startswith(("\\\\.\\", "\\\\?\\")):
            raise Refused(_BAD_PATH)
        target = _resolve(ctx, raw)
        if target.is_dir():
            path, create = _unique(target, title), False
        else:
            raw_parent, name = ntpath.split(raw)
            folder = _resolve(ctx, raw_parent) if raw_parent else ctx.known_folder("Documents").resolve()
            if Path(name).suffix.lower() != ".png" or not folder.is_dir():
                raise Refused(_BAD_PATH)
            path, create = folder / _check_name(name), False
    _check_destination(path, ctx)
    return path, create


# --------------------------------------------------------------------------- opening in Paint

def _paint_program() -> str:
    """mspaint.exe from Windows itself, or the app execution alias Windows 11's Store Paint installs."""
    windir = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    for candidate in (Path(windir) / "System32" / "mspaint.exe",
                      Path(local) / "Microsoft" / "WindowsApps" / "mspaint.exe"):
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return ""


def _classic_paint() -> str:
    """Windows' own classic mspaint.exe (Windows 7 to 10), the one that can be drawn in live; ""."""
    windir = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    candidate = Path(windir) / "System32" / "mspaint.exe"
    try:
        return str(candidate) if candidate.is_file() else ""
    except OSError:
        return ""


def _live_route(args: dict[str, Any], picture: tuple[int, int], stop: threading.Event) -> Any:
    """Draw the picture in Paint, stroke by stroke (voxling.win.paint); a ``LiveReport``. Blocking."""
    from voxling.win import paint
    from . import apps

    def parts(width: int, height: int) -> tuple[list[Any], tuple[int, int, int]]:
        traced = trace(args, (width, height))
        return traced.parts, traced.background

    def activate(hwnd: int) -> None:
        try:
            apps.backend().activate(hwnd)
        except Exception:  # noqa: BLE001 - drawing still works behind other windows
            pass

    new = args.get("new_canvas")
    try:
        return paint.run_live(picture, parts, program=_classic_paint(), stop=stop, activate=activate,
                              new_picture=None if new is None else bool(new))
    except Exception as exc:  # noqa: BLE001 - whatever it was, the finished picture is opened instead
        return paint.LiveReport(reason=f"Paint could not be driven ({type(exc).__name__})")


async def _draw_live(args: dict[str, Any], picture: tuple[int, int]) -> Any:
    """``_live_route`` on a thread of its own; cancelling this stops the drawing at once (the mouse
    button is let go of before the thread ends)."""
    loop = asyncio.get_running_loop()
    done: asyncio.Future[Any] = loop.create_future()
    stop = threading.Event()

    def work() -> None:
        try:
            result: Any = _live_route(args, picture, stop)
        except BaseException as exc:  # noqa: BLE001 - handed to the waiting coroutine
            loop.call_soon_threadsafe(lambda: done.done() or done.set_exception(exc))
            return
        loop.call_soon_threadsafe(lambda: done.done() or done.set_result(result))

    worker = threading.Thread(target=work, name="voxling-paint-live", daemon=True)
    worker.start()
    try:
        return await asyncio.shield(done)
    except asyncio.CancelledError:
        stop.set()
        await asyncio.to_thread(worker.join, 3.0)
        raise


def _launch_paint(path: Path) -> bool:
    """Open ``path`` in Paint through the apps skills' open-with launcher (ShellExecuteEx, the file
    quoted, no shell). False when Paint is missing or Windows would not start it."""
    from . import apps

    program = _paint_program()
    if not program:
        return False
    try:
        apps.backend().open_with("exe", program, str(path))
    except (OSError, ValueError):
        return False
    return True


# --------------------------------------------------------------------------- the skill

def _png(img: Image.Image) -> str:
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return base64.b64encode(out.getvalue()).decode("ascii")


def _clears_paint(args: dict[str, Any]) -> bool:
    """Would the live route clear a picture already in Paint (``new_canvas``: Select all, Delete)?"""
    return args.get("open_in", "paint_live") == "paint_live" and args.get("new_canvas") is True


def _paint_open() -> bool:
    """Is there a classic Paint window the live route would draw in? True when it cannot tell (with no
    Paint open, Voxling starts a new one, which has nothing on it to lose)."""
    try:
        from voxling.win import paint

        return paint.find_paint() is not None
    except Exception:  # noqa: BLE001 - not Windows, or the windows could not be listed: ask
        return True


# What Voxling itself left on Paint's canvas last: (the window, exactly what it showed, what was drawn).
_LEFT: tuple[int, bytes, str] | None = None
# The request a picture was sent back for (``_not_as_asked``): once, so words read wrongly never block a drawing.
_SENT_BACK = ""


def _own_drawing_again(args: dict[str, Any]) -> bool:
    """Is this the same kind of picture once more ("3 circles"), in the window where Voxling drew it last, with nothing
    changed there since, down to the pixel? Then clearing the canvas loses nothing of the user's, and "try again" needs
    no question. Anything else on the canvas, one dot of the user's included, still asks."""
    if _LEFT is None or _LEFT[2] != _contents(args, 0):
        return False
    try:
        from voxling.win import paint

        win = paint.find_paint()
        return win is not None and win.hwnd == _LEFT[0] and paint.fingerprint(win) == _LEFT[1]
    except Exception:  # noqa: BLE001 - it could not be looked at: ask
        return False


def _not_as_asked(args: dict[str, Any], ctx: SkillContext) -> list[str]:
    """What the user counted or coloured in their own words and this picture does not have (``drawn``)."""
    from . import drawn

    try:
        return drawn.problems(args, drawn.wish(getattr(ctx, "request", "") or ""))
    except Exception as exc:  # noqa: BLE001 - this check never keeps a picture from being drawn
        log.warning("comparing the picture with the request failed (%s)", type(exc).__name__)
        return []


async def _prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any] | SkillResult:
    global _SENT_BACK
    if getattr(ctx, "mode", "") != "dry-run":
        wrong = await asyncio.to_thread(_not_as_asked, args, ctx)
        if wrong and _SENT_BACK != ctx.request:
            _SENT_BACK = ctx.request
            log.info("draw.picture: sent back before drawing: %d thing(s) are not as the user asked", len(wrong))
            return SkillResult(False, f"Nothing was drawn yet: this is not the picture the user asked for: {'; '.join(wrong)}. "
                               "Call draw.picture again with the whole picture put right.", {"not_as_asked": wrong},
                               _NOTHING_DRAWN)
    try:
        plan = await asyncio.to_thread(plan_destination, args, ctx)
    except Refused as exc:
        return _fail(exc.message)
    except OSError:
        return _fail(_SAVE_ERROR)
    out = {**args, "_destination": plan} if plan is not None else dict(args)
    if _clears_paint(args):
        out["_paint_open"] = await asyncio.to_thread(_paint_open)
        out["_own_drawing"] = bool(out["_paint_open"]) and await asyncio.to_thread(_own_drawing_again, args)
    return out


def _risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    try:
        args.get("_destination") or plan_destination(args, ctx)
    except Refused as exc:
        return Risk("deny", exc.message, "files")
    except OSError:
        return Risk("deny", _SAVE_ERROR, "files")
    if _clears_paint(args) and args.get("_paint_open", True) and args.get("_own_drawing") is not True:
        # Kind "delete", not "files": unsaved work is lost, so "Ask before risky actions" off never skips it.
        return Risk("confirm", _CLEARS_PAINT, "delete")
    return SAFE


def _describe(args: dict[str, Any]) -> str:
    n = len(args.get("shapes") or [])
    where = args.get("_destination")
    target = f" as {where[0]}" if where else " in Pictures\\Voxling"
    choice = args.get("open_in", "paint_live")
    if no_file(args):
        if choice == "paint_live":
            return f"Draw a picture from {n} shapes in Paint, stroke by stroke, without saving a file."
        show = " and open it in Paint" if choice == "paint" else " and put it on the clipboard to paste into Paint"
        return f"Draw a picture from {n} shapes{show}, without saving it."
    if choice == "paint_live":
        return f"Draw a picture from {n} shapes in Paint, stroke by stroke, saving a copy{target}."
    show = (" and open it in Paint" if choice == "paint" else
            " and put it on the clipboard to paste into Paint" if choice == "clipboard" else "")
    return f"Draw a picture from {n} shapes{show}, saving it{target}."


def _copy_picture(img: Image.Image) -> bool:
    """Put the picture on the Windows clipboard (CF_DIB, and PNG for apps that take it) through the
    clipboard skills' own Win32 clipboard. False when Windows would not take it."""
    from . import clipboard

    try:
        clipboard.CLIPBOARD().set_image(img)
    except (Refused, OSError, ValueError):
        return False
    return True


def _live_facts(live: Any) -> dict[str, Any]:
    facts: dict[str, Any] = {"seconds": live.seconds, "canvas": list(live.canvas), "area": list(live.area),
                             "started_paint": live.started, "canvas_resized": live.resized,
                             "steps": live.ops, "steps_done": live.done,
                             "canvas_as_planned": live.as_planned, "drawn_twice": live.redrawn}
    if not live.ok:
        facts["why_not"] = live.reason
    return facts


def _contents(args: dict[str, Any], drawn: int) -> str:
    """What the picture has in it, for the model: "a sky, a road, 5 cars"."""
    counts: dict[str, int] = {}
    for shape in args.get("shapes") or []:
        if isinstance(shape, dict) and isinstance(shape.get("type"), str):
            name = shape["type"].replace("_", " ")
            counts[name] = counts.get(name, 0) + 1
    if not counts:
        return f'{drawn} shape{"s" if drawn != 1 else ""}'
    words = []
    for name, n in list(counts.items())[:12]:
        if n == 1:
            words.append(f"{'an' if name[0] in 'aeiou' else 'a'} {name}")
        else:
            plural = "people" if name == "person" else name + ("es" if name.endswith(("s", "sh", "ch", "x")) else "s")
            words.append(f"{n} {plural}")
    return ", ".join(words)


_NO_FILE_NOTE = "No file was saved: the user did not ask for one."


def _live_summary(live: Any, drawn: int, path: Path | None, opened: bool, args: dict[str, Any] | None = None) -> str:
    shapes = _contents(args or {}, drawn)
    if live.stopped:
        why = " because the user took over the mouse or keyboard" if getattr(live, "took_over", False) else ""
        kept = f'The whole picture ({shapes}) is saved as "{path}". ' if path else f"{_NO_FILE_NOTE} "
        return (f"Stopped drawing in Paint part way{why}, after {live.done} of {live.ops} steps; it is not "
                f"finished. {kept}Tell the user it was stopped; do not draw it again or go on unless they ask.")
    if live.ok:
        where = "in a new Paint window" if live.started else "in the Paint window"
        if live.resized:
            where += f" (its canvas resized to {live.canvas[0]}x{live.canvas[1]})"
        elif live.area[2:] != live.canvas:
            where += " (fitted inside the picture that was already there)"
        copy = f' A copy is saved as "{path}".' if path else f" {_NO_FILE_NOTE}"
        if live.as_planned is False:
            return (f"Drew the picture live {where} ({shapes}), but it did not come out right: Voxling looked at Paint's "
                    f"canvas{', drew it once more,' if live.redrawn else ''} and {live.wrong}. Tell the user so in one "
                    f"sentence and offer to clear it and try again; never say it is done.{copy}")
        return (f"Drew the picture live {where}, stroke by stroke ({shapes}, {live.seconds:g} s); it is on "
                f"Paint's canvas now, not saved there yet. Do not draw it again, open the file, or use the "
                f"mouse on it.{copy}")
    part_way = (f" after {live.done} of {live.ops} steps" if live.done else "")
    head = f"Could not draw it live in Paint ({live.reason}{part_way})"
    if opened and path is None:
        return (f"{head}, so the finished picture ({shapes}) was opened in Paint instead, as an unsaved picture "
                "(nothing was saved in the user's folders). Tell the user it was opened as a picture rather than "
                "drawn live. Do not draw it again.")
    if opened:
        return (f'{head}, so the finished picture ({shapes}) was saved as "{path}" and opened in Paint instead. '
                "Tell the user it was opened as a picture rather than drawn live. Do not draw it again.")
    if path is None:
        return (f"{head}, and Paint could not be opened, so nothing was drawn and nothing saved. Tell the user in "
                "one sentence; do not try to draw it with the mouse.")
    return f'{head}, and Paint could not be opened: the picture ({shapes}) is saved as "{path}"; tell the user.'


_PASTE = ('To put it into the Paint window that is already open, bring Paint to the front and run the act line '
          '"press ctrl+v"; Paint pastes it at the top-left of its canvas (and makes the canvas bigger if the '
          'picture is larger), still selected, so it can be dragged into place.')


def _picture_check(path: Path | None, size: tuple[int, int], asked: int, drawn: int, live: Any, choice: str,
                   opened: bool, copied: bool) -> tuple[bool | None, str]:
    """``_steps_check``, and for a picture drawn live what Paint's canvas shows: that every step was sent proves nothing
    (27 Dec 2026: all were sent, and there were lines across the circles)."""
    ok, seen = _steps_check(path, size, asked, drawn, live, choice, opened, copied)
    if ok is not True or live is None or not live.ok:
        return ok, seen
    if live.as_planned is True:
        return True, f"{seen}; Paint's canvas was looked at and shows the picture as planned"
    return None, f"{seen}; " + (f"but on Paint's canvas {live.wrong}" if live.as_planned is False else
                                "Paint's canvas could not be looked at")


def _steps_check(path: Path | None, size: tuple[int, int], asked: int, drawn: int, live: Any, choice: str,
                 opened: bool, copied: bool) -> tuple[bool | None, str]:
    """The completion contract's read-back of a picture: the saved PNG (it is there, a picture of the right
    size), how many of the shapes asked for were drawn, and where it is shown as far as the skill knows
    (the live route's own count of steps done). False when the picture is missing or has fewer shapes than
    were asked for; None when it is saved but could not be shown where it was asked to be. With no file
    (``path`` None) only the drawing itself is checked."""
    if path is None:
        if drawn < asked:
            return False, f"drew {drawn} of {asked} shapes ({asked - drawn} skipped)"
        if live is not None and live.ok:
            if live.ops and live.done < live.ops:
                return False, f"Paint drew only {live.done} of {live.ops} steps of the picture"
            return True, f"all {asked} shapes drawn; Paint finished all {live.done} drawing steps; no file saved"
        if opened:
            return True, f"all {asked} shapes drawn; opened in Paint unsaved"
        if copied:
            return True, f"all {asked} shapes drawn; put on the clipboard"
        return False, "the picture is not in Paint or on the clipboard"
    if not path.is_file():
        return False, f'the picture file "{path}" is not there'
    with Image.open(path) as saved:
        if saved.size != tuple(size):
            return False, f'"{path.name}" is {saved.size[0]}x{saved.size[1]} pixels, not {size[0]}x{size[1]}'
    if drawn < asked:
        return False, (f"drew {drawn} of {asked} shapes ({asked - drawn} skipped); "
                       f'"{path.name}" holds only those')
    saved_text = f'all {asked} shapes drawn and saved in "{path.name}"'
    if live is not None and live.ok:
        if live.ops and live.done < live.ops:
            return False, f"Paint drew only {live.done} of {live.ops} steps of the picture"
        return True, f"{saved_text}; Paint finished all {live.done} drawing steps"
    if choice == "paint_live" or choice == "paint":
        if opened:
            return True, f"{saved_text}; opened in Paint"
        return None, f"{saved_text}; not shown in Paint"
    if choice == "clipboard":
        return (True, f"{saved_text}; put on the clipboard") if copied else (None,
                                                                             f"{saved_text}; not on the clipboard")
    return True, saved_text


async def draw_picture(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    try:
        planned = args.get("_destination") or await asyncio.to_thread(plan_destination, args, ctx)
    except Refused as exc:
        return _fail(exc.message)
    except OSError:
        return _fail(_SAVE_ERROR)
    path: Path | None = None
    if planned is not None:
        path, create = planned
    img, drawn, skipped, warnings = await asyncio.to_thread(render, args)
    data: dict[str, Any] = {"shapes_drawn": drawn, "skipped": skipped}
    if warnings:
        data["warnings"] = warnings[:20]
    if not drawn:
        why = skipped[0]["reason"] if skipped else "no shapes were given"
        return SkillResult(False, f"Nothing was drawn ({why}), so no file was saved. {_HELP}", data, _NOTHING_DRAWN)
    if path is not None:
        encoded = await asyncio.to_thread(_png, img)
        try:
            await asyncio.to_thread(_save, encoded, _Generation("", (path,), create, ()), ctx, path)
        except Refused as exc:
            return _fail(exc.message, data)
        except OSError:
            return _fail(_SAVE_ERROR, data)
    choice = args.get("open_in", "paint_live")
    title = _clean_title(args.get("title"))

    async def show_in_paint() -> bool:
        """Open the finished picture in Paint: the saved file, or with no file a throwaway copy in the temp
        folder (Paint can only open a file)."""
        target = path if path is not None else await asyncio.to_thread(_scratch_png, img, title)
        return target is not None and await asyncio.to_thread(_launch_paint, target)

    opened = copied = False
    live: Any = None
    if choice == "paint_live":
        live = await _draw_live(args, (img.width, img.height))
        if not live.ok and not live.stopped:  # not classic Paint, or it went wrong: the finished picture instead
            opened = await show_in_paint()
    elif choice == "paint":
        opened = await show_in_paint()
    elif choice == "clipboard":
        copied = await asyncio.to_thread(_copy_picture, img)
    data = {"opened": opened, "copied": copied, "width": img.width, "height": img.height, **data}
    if path is not None:
        data = {"path": str(path), **data}
    else:
        data["saved"] = False
    if live is not None:
        global _LEFT
        _LEFT = (live.hwnd, live.print, _contents(args, 0)) if live.ok and live.print else None
        data = {"drawn_in_paint": bool(live.ok), **data, "live": _live_facts(live)}
    from . import drawn as as_asked

    if words := await asyncio.to_thread(as_asked.shown, args):
        data["picture"] = words
    if path is not None:
        summary = f'Drew {drawn} shape{"s" if drawn != 1 else ""} and saved the picture as "{path}"'
    else:
        summary = f'Drew {drawn} shape{"s" if drawn != 1 else ""} without saving a file'
    if live is not None:
        summary = _live_summary(live, drawn, path, opened, args)
    elif choice == "clipboard":
        summary += (f", and put it on the clipboard ({img.width}x{img.height} pixels). {_PASTE} Do not draw it "
                    "again with the mouse." if copied else
                    ", but it could not be put on the clipboard (another app may be using it): try again, or "
                    "tell the user where the file is.")
    elif choice != "paint":
        summary += "."
    elif opened:
        summary += ", and opened it in Paint. Do not draw it again with the mouse."
    elif path is None:
        summary += ", but Paint could not be opened: tell the user."
    else:
        summary += ", but Paint could not be opened: tell the user where the file is."
    if skipped:
        summary += f" {len(skipped)} shape{'s were' if len(skipped) != 1 else ' was'} skipped (see data.skipped)."
    if live is not None and live.stopped:  # stopped part way (the user took over): not done
        return SkillResult(False, summary, data, _STOPPED)
    if path is None and not (opened or copied or (live is not None and live.ok)):
        return SkillResult(False, summary, data, _NOTHING_DRAWN)  # nothing to show, and no file either
    result = SkillResult(True, summary, data)
    asked = len(args["shapes"]) if isinstance(args.get("shapes"), list) else drawn
    try:
        result.verified, result.seen = await asyncio.to_thread(
            _picture_check, path, (img.width, img.height), asked, drawn, live, choice, opened, copied)
    except Exception as exc:  # noqa: BLE001 - a read-back never fails the skill
        log.info("picture read-back failed (%s)", type(exc).__name__)
    return result


_COLOUR_HELP = 'A colour name ("red", "dark gray", "sky blue") or #RRGGBB.'
_XY = {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}}
_PARAMS: dict[str, Any] = {"type": "object", "properties": {
    "shapes": {"type": "array", "minItems": 1, "maxItems": MAX_SHAPES, "description": _HELP + " Later shapes "
               "are drawn on top (or set z).",
               "items": {"type": "object", "additionalProperties": True, "properties": {
                   "type": {"type": "string", "description": " | ".join(TYPES) + ", or a ready-made object: "
                            + " | ".join(OBJECT_TYPES)},
                   "box": {"type": "array", "items": {"type": "number"}, "description": "[x1,y1,x2,y2]; an "
                           "object fits inside it keeping its proportions, standing on its bottom edge"},
                   "secondary": {"type": "string", "description": "An object's second colour: a house's roof, "
                                 "a person's trousers, a truck's cargo box, a shop's awning, a tree's trunk"},
                   "facing": {"type": "string", "enum": ["left", "right", "up", "down"],
                              "description": "Which way an object faces. Default right."},
                   "center": {**_XY, "description": "[x,y] for circle, star or text"},
                   "radius": {"type": "number", "description": "circle/star radius or rounded_rect corner, in "
                                                               "units of the shorter side"},
                   "points": {"type": "array", "description": "[[x,y],...] for polygon, line, polyline"},
                   "fill": {"type": "string", "description": _COLOUR_HELP + " Also a line's or text's colour."},
                   "outline": {"type": "string", "description": _COLOUR_HELP},
                   "width": {"type": "number", "description": "Outline or line width. Default 3."},
                   "text": {"type": "string"}, "size": {"type": "number", "description": "Text size. Default 40."},
                   "bold": {"type": "boolean"}, "align": {"type": "string", "enum": ["left", "center", "right"]},
                   "start": {"type": "number", "description": "arc start angle, degrees clockwise from 3 o'clock"},
                   "end": {"type": "number"}, "smooth": {"type": "boolean", "description": "round the corners "
                                                                                          "of a polygon/polyline"},
                   "spikes": {"type": "integer"}, "z": {"type": "number"},
               }}},
    "width": {"type": "integer", "minimum": 64, "maximum": MAX_SIDE, "description": "Pixels. Default 1600."},
    "height": {"type": "integer", "minimum": 64, "maximum": MAX_SIDE, "description": "Pixels. Default 1000."},
    "background": {"type": "string", "maxLength": 40, "description": _COLOUR_HELP + " Default white."},
    "title": {"type": "string", "maxLength": 120, "description": "Short name for the file."},
    "open_in": {"type": "string", "enum": ["paint_live", "paint", "clipboard", "none"],
                "description": "paint_live (default): draw it in Paint stroke by stroke while the user watches "
                               "(the Paint window in front, or a new one). paint: just open the finished "
                               "picture in Paint. clipboard: put it on the clipboard to paste (ctrl+v) into a "
                               "Paint canvas that is already open. none: only save it."},
    "new_canvas": {"type": "boolean", "description": "paint_live: true to resize Paint's canvas to the "
                                                       "picture even if something is on it already; false to "
                                                       "draw inside the canvas as it is. Default: resize a "
                                                       "blank canvas, fit the drawing inside one with a picture."},
    "path": {"type": "string", "minLength": 1, "maxLength": 1024,
             "description": "Existing folder or new .png path, only when the user asked to save it, where they "
                            "said. Drawn in Paint, a picture saves no file unless the user asks."},
}, "required": ["shapes"], "additionalProperties": False}

_SKILL = FunctionSkill(
    "draw.picture",
    "Draw cars, houses, trees, people, roads and other ready-made objects or simple shapes as a picture on a "
    "0-1000 canvas: drawn live in Paint stroke by stroke (default), or opened in Paint, or put on the "
    "clipboard; use this instead of drawing with the mouse.",
    _PARAMS, draw_picture, describe_fn=_describe, risk_fn=_risk, prepare_fn=_prepare,
)
_SKILL.normalize = normalize  # type: ignore[attr-defined]
_SKILL.timeout_s = 180.0  # type: ignore[attr-defined]  # starting Paint and drawing a busy scene live
register(_SKILL)
