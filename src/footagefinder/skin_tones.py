"""Facial color sampling and matching against the FootageFinder chart."""

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO

import cv2
import numpy as np
from PIL import Image


SKIN_MODEL = "yolo-human-parse-epoch-125.onnx"
SKIN_WEIGHTS = "MnLgt/yolo-human-parse/resolve/159182310523829f6b39a0c6478a4ef78d16a968/yolo-human-parse-epoch-125.pt"

CHART_ALIASES = {
    "Fair": "Porcelain / Pale Ivory",
    "Light": "Fair / Light Beige",
    "Light Medium": "Warm Ivory / Light Tan",
    "Medium": "Beige / Golden Medium",
    "Tan": "Tan / Caramel / Honey",
    "Dark": "Rich Brown / Deep Bronze",
    "Deep": "Deep Brown / Espresso",
}

# Chart order also defines the layout of skin-tone-portraits.jpg.
SWATCHES = {
    "Fair Cool": "#D9B6B3",
    "Fair Neutral": "#D8B5AE",
    "Fair Warm": "#DBB5A6",
    "Light Cool": "#D6AAA3",
    "Light Neutral": "#D4AB9F",
    "Light Warm": "#D4AC9B",
    "Medium-Light Warm": "#D6A48E",
    "Medium-Light Neutral": "#D4A999",
    "Medium-Light Olive": "#D0AA96",
    "Light-Medium Warm": "#D2A28E",
    "Light-Medium Neutral": "#D1A28F",
    "Light-Medium Olive": "#CCA792",
    "Medium Warm": "#D3A189",
    "Medium Neutral": "#CDA18F",
    "Medium Olive": "#C8A18D",
    "Tan Warm": "#C88F78",
    "Tan Golden": "#C48F76",
    "Tan Olive": "#BB917B",
    "Dark Warm": "#A36E5E",
    "Dark Cool": "#926764",
    "Dark Neutral": "#9E7061",
    "Deep Cool": "#6E5758",
    "Deep Warm": "#7B5A53",
    "Deep Neutral": "#765A53",
}


SECTIONS = {
    "Category": tuple(CHART_ALIASES),
    "Skin tone": tuple(CHART_ALIASES.values()),
    "Undertone": ("Cool", "Neutral", "Warm", "Olive", "Golden"),
}


def chart_options(match):
    category, undertone = match.rsplit(" ", 1)
    if category in ("Medium-Light", "Light-Medium"):
        category = "Light Medium"
    return category, CHART_ALIASES[category], undertone


MATCH_OPTIONS = {match: chart_options(match) for match in SWATCHES}
OPTION_COLORS = {
    option: SWATCHES[next(match for match, values in MATCH_OPTIONS.items() if option in values)]
    for options in SECTIONS.values() for option in options
}


def skin_facet_match(match, selected, excluded):
    if match is None:
        return not any(selected), ()
    options = MATCH_OPTIONS[match]
    blocked = [key for key, choices in zip(options, selected)
               if key in excluded or (choices and key not in choices)]
    if not blocked:
        return True, options
    return False, blocked if len(blocked) == 1 else ()


def filter_skin_options(items, included, excluded):
    selected = [included.intersection(options) for options in SECTIONS.values()]
    counts = Counter()
    visible = []
    for item in items:
        match = item["skin_tones"][0] if item["skin_tones"] else None
        show, keys = skin_facet_match(match, selected, excluded)
        counts.update(keys)
        if show:
            visible.append(item)
    return visible, counts


def to_lab(colors):
    rgb = np.asarray(colors, dtype=np.float32).reshape(1, -1, 3) / 255
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)[0]


CHART_LAB = to_lab([[int(color[i:i + 2], 16) for i in (1, 3, 5)] for color in SWATCHES.values()])


SAMPLE_VERSION = 4


@dataclass(frozen=True)
class Sampling:
    confidence: float = 0.10
    minimum: int = 12


@lru_cache(maxsize=32768)
def match_color(rgb):
    distances = np.linalg.norm(CHART_LAB - to_lab([rgb]), axis=1)
    return tuple(SWATCHES)[distances.argmin()]


@dataclass(frozen=True)
class SkinSample:
    rgb: tuple[int, int, int] | None
    score: float
    portrait: bytes | None
    box: tuple[int, int, int, int]
    mask: bytes
    count: int
    reason: str


def overlap(a, b):
    x, y, w, h = a
    u, v, s, t = b
    intersection = max(0, min(x + w, u + s) - max(x, u)) * max(0, min(y + h, v + t) - max(y, v))
    return intersection / (w * h + s * t - intersection)


def facial_regions(mask):
    x, y, width, height = cv2.boundingRect(mask)
    regions = np.zeros_like(mask)
    for code, cx, cy, rx, ry in (
        (2, .50, .10, .16, .07),
        (3, .25, .60, .10, .065),
        (4, .75, .60, .10, .065),
    ):
        center = x + round(width * cx), y + round(height * cy)
        axes = round(width * rx), round(height * ry)
        cv2.ellipse(regions, center, axes, 0, 0, 360, code, -1)
    return regions


def segment_masks(rgb, detections, prototypes, scale, offset, target, excluded=()):
    height, width = rgb.shape[:2]
    x, y = offset
    targets = []
    labels = {"Face", "Hair", "Outfit", "Phone", "Hand", "Neck"}
    if target == "Hair":
        labels.update(("Arm", "Leg", "Foot", "Back"))
    coverage = np.zeros((height, width), np.uint16)
    for bx, by, bw, bh in excluded:
        left, top = max(0, int(np.floor(bx))), max(0, int(np.floor(by)))
        right, bottom = max(0, int(np.ceil(bx + bw))), max(0, int(np.ceil(by + bh)))
        coverage[top:bottom, left:right] = 1
    for label, score, box, (coefficients, _, _) in detections:
        if label not in labels:
            continue
        bx, by, bw, bh = box
        left, top = max(0, round(bx)), max(0, round(by))
        right, bottom = min(width, round(bx + bw)), min(height, round(by + bh))
        if right <= left or bottom <= top:
            continue
        crop = np.s_[top:bottom, left:right]
        logits = coefficients @ prototypes.reshape(len(prototypes), -1)
        logits = cv2.resize(logits.reshape(prototypes.shape[1:]), (640, 640))
        logits = logits[y:y + round(height * scale), x:x + round(width * scale)]
        mask = (cv2.resize(logits, (width, height))[crop] > 0).astype(np.uint8)
        coverage[crop] += mask
        if label == target:
            targets.append((score, (left, top, right-left, bottom-top), crop, mask))

    return coverage, targets


def sample_faces(rgb, detections, prototypes, scale, offset, sampling, excluded=()):
    coverage, faces = segment_masks(rgb, detections, prototypes, scale, offset, "Face", excluded)
    for score, box, crop, mask in faces:
        codes = mask.copy()
        reason = ""
        regions = facial_regions(mask)
        interior = cv2.erode(mask, np.ones((5, 5), np.uint8), borderValue=0)
        usable = (regions > 0) & (interior > 0) & (coverage[crop] == 1)
        if usable.any():
            # Reject deep shadows, specular highlights and high-contrast facial hair.
            pixels = rgb[crop][usable].astype(np.float32)
            light = pixels @ np.array([.299, .587, .114], np.float32)
            median = np.median(light)
            limit = max(24, 3 * np.median(np.abs(light - median)))
            usable[usable] = (np.abs(light - median) <= limit) & (light > 16) & (light < 245)
        codes[usable] = regions[usable]
        selected = codes >= 2
        count = int(selected.sum())
        color = portrait = None
        if count >= sampling.minimum:
            color = tuple(np.rint(np.median(rgb[crop][selected], axis=0)).astype(int).tolist())
            image = Image.fromarray(rgb[crop])
            image.putalpha(Image.fromarray(mask * 255))
            image.thumbnail((140, 194), Image.Resampling.LANCZOS)
            stream = BytesIO()
            image.save(stream, format="PNG")
            portrait = stream.getvalue()
        else:
            reason = "Too few usable facial pixels"
        yield SkinSample(color, score, portrait, box, cv2.imencode(".png", codes)[1].tobytes(), count, reason)
