"""Facial color sampling and matching against the FootageFinder chart."""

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
    "Medium-Light": "Sand",
    "Light-Medium": "Warm Ivory / Light Tan",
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


def to_lab(colors):
    rgb = np.asarray(colors, dtype=np.float32).reshape(1, -1, 3) / 255
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)[0]


CHART_LAB = to_lab([[int(color[i:i + 2], 16) for i in (1, 3, 5)] for color in SWATCHES.values()])


MAX_DISTANCE = 10.0
TIE_MARGIN = 0.0
SAMPLE_VERSION = 2


@dataclass(frozen=True)
class Sampling:
    confidence: float = 0.35
    minimum: int = 32


@dataclass(frozen=True)
class ToneMatch:
    closest: str
    distance: float
    accepted: tuple[str, ...]


@lru_cache(maxsize=32768)
def match_color(rgb, maximum=MAX_DISTANCE, margin=TIE_MARGIN):
    distances = np.linalg.norm(CHART_LAB - to_lab([rgb]), axis=1)
    order = distances.argsort(kind="stable")
    nearest = float(distances[order[0]])
    names = tuple(SWATCHES)
    eligible = order if margin else order[:1]
    accepted = tuple(names[i] for i in eligible if float(distances[i]) <= min(maximum, nearest + margin))
    return ToneMatch(names[order[0]], nearest, accepted)


def matching_tones(colors, maximum=MAX_DISTANCE, margin=TIE_MARGIN):
    return tuple(dict.fromkeys(
        tone for rgb in colors for tone in match_color(tuple(rgb), maximum, margin).accepted
    ))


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


def facial_regions(shape, landmarks):
    """Use eye and mouth axes in the oriented input, independent of hairline and chin."""
    left, right, nose, mouth_left, mouth_right = landmarks
    eyes = (left + right) / 2
    down = (mouth_left + mouth_right) / 2 - eyes
    across = right - left
    span = np.linalg.norm(across)
    height = np.linalg.norm(down)
    angle = float(np.degrees(np.arctan2(across[1], across[0])))
    regions = np.zeros(shape, np.uint8)
    for code, center, rx, ry in (
        (2, eyes - 0.65 * down, .25, .15),
        (3, left + .43 * down - .06 * across, .19, .15),
        (4, right + .43 * down + .06 * across, .19, .15),
    ):
        axes = round(span * rx), round(height * ry)
        cv2.ellipse(regions, tuple(np.rint(center).astype(int)), axes, angle, 0, 360, code, -1)
    for point in (left, right, nose, mouth_left, mouth_right):
        cv2.circle(regions, tuple(np.rint(point).astype(int)), round(.19 * height), 0, -1)
    return regions


def sample_faces(rgb, detections, prototypes, scale, offset, landmarks, sampling):
    height, width = rgb.shape[:2]
    x, y = offset
    faces = []
    coverage = np.zeros((height, width), np.uint16)
    for label, score, box, (coefficients, _, _) in detections:
        if label not in {"Face", "Hair", "Outfit", "Phone", "Hand", "Neck"}:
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
        if label == "Face":
            faces.append((score, (left, top, right-left, bottom-top), crop, mask))

    for score, box, crop, mask in faces:
        candidates = [points for bounds, _, points in landmarks if overlap(bounds, box) >= .35]
        # Codes 0 and 1 mark background and rejected face pixels. 2–4 identify the samples.
        codes = mask.copy()
        reason = ""
        if len(candidates) != 1:
            reason = "No unique facial landmarks"
        else:
            regions = facial_regions(mask.shape, candidates[0] - box[:2])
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
            image = Image.fromarray(np.dstack((
                np.where(selected[..., None], rgb[crop], 0), selected.astype(np.uint8) * 255,
            )))
            image.thumbnail((140, 194), Image.Resampling.LANCZOS)
            stream = BytesIO()
            image.save(stream, format="PNG")
            portrait = stream.getvalue()
        elif not reason:
            reason = "Too few usable facial pixels"
        yield SkinSample(color, score, portrait, box, cv2.imencode(".png", codes)[1].tobytes(), count, reason)
