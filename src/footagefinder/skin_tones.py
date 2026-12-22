"""Facial color sampling and matching against the FootageFinder chart."""

from dataclasses import dataclass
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


def matching_tones(colors):
    if not colors:
        return ()
    distances = np.linalg.norm(to_lab(colors)[:, None] - CHART_LAB, axis=2)
    # Each appearance contributes its closest swatch and near ties.
    matches = (distances <= distances.min(axis=1, keepdims=True) + 3).any(axis=0)
    return tuple(name for name, matched in zip(SWATCHES, matches, strict=True) if matched)


@dataclass(frozen=True)
class SkinSample:
    rgb: tuple[int, int, int]
    score: float
    portrait: bytes


def sample_faces(rgb, detections, prototypes, scale, offset):
    """Decode only the face and exclusion masks needed for color sampling."""
    source_height, source_width = rgb.shape[:2]
    limit = min(1, 960 / max(source_height, source_width))
    width, height = round(source_width * limit), round(source_height * limit)
    if limit < 1:
        rgb = cv2.resize(rgb, (width, height), interpolation=cv2.INTER_AREA)
    sx, sy = width / source_width, height / source_height
    x, y = offset
    masks = []
    for label, score, box, (coefficients, _, _) in detections:
        if label not in {"Face", "Hair", "Outfit", "Phone"}:
            continue
        logits = coefficients @ prototypes.reshape(len(prototypes), -1)
        logits = cv2.resize(logits.reshape(prototypes.shape[1:]), (640, 640))
        logits = logits[y:y + round(source_height * scale), x:x + round(source_width * scale)]
        bx, by, bw, bh = box
        left, top = max(0, round(bx * sx)), max(0, round(by * sy))
        right = max(0, min(width, round((bx + bw) * sx)))
        bottom = max(0, min(height, round((by + bh) * sy)))
        mask = np.zeros((height, width), dtype=np.uint8)
        mask[top:bottom, left:right] = (
            cv2.resize(logits, (width, height))[top:bottom, left:right] > 0
        )
        masks.append((label, score, mask))
    excluded = np.zeros((height, width), dtype=np.uint8)
    for label, _, mask in masks:
        if label != "Face":
            excluded |= mask
    for label, score, mask in masks:
        if label != "Face":
            continue
        left, top, w, h = cv2.boundingRect(mask)
        # Use the same regions as the chart, staying inside the face boundary.
        patches = np.zeros_like(mask)
        for dx, dy, rx, ry in ((.50, .20, .18, .085), (.24, .64, .085, .08), (.76, .64, .085, .08)):
            center = round(left + dx * w), round(top + dy * h)
            axes = round(rx * w), round(ry * h)
            cv2.ellipse(patches, center, axes, 0, 0, 360, 1, -1)
        interior = cv2.erode(mask, np.ones((5, 5), dtype=np.uint8))
        selected = (patches & interior & (1 - excluded)).astype(bool)
        pixels = rgb[selected]
        if len(pixels) >= 32:
            region = np.s_[top:top + h, left:left + w]
            visible = selected[region]
            portrait = Image.fromarray(np.dstack((
                np.where(visible[..., None], rgb[region], 0),
                visible.astype(np.uint8) * 255,
            )))
            portrait.thumbnail((140, 194), Image.Resampling.LANCZOS)
            stream = BytesIO()
            portrait.save(stream, format="PNG")
            color = tuple(np.rint(np.median(pixels, axis=0)).astype(int).tolist())
            yield SkinSample(color, score, stream.getvalue())
