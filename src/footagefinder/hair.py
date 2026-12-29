"""Visible hair colour measured from human-parsing masks."""

import csv
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
from io import BytesIO

import cv2
import numpy as np
from PIL import Image

from .skin_tones import segment_masks, to_lab


with files(__package__).joinpath("Neal-Wolf-Hair-Shades.csv").open(encoding="utf-8") as stream:
    SHADES = {row["Code"]: row for row in csv.DictReader(stream)
              if row["Series"] not in {"Booster / neutral", "Correctors / intensifiers"}}
SHADE_CODES = tuple(SHADES)
SHADE_LAB = to_lab([[int(row[channel]) for channel in "RGB"] for row in SHADES.values()])


@lru_cache(maxsize=32768)
def nearest_shade(rgb):
    distances = np.linalg.norm(SHADE_LAB - to_lab([rgb]), axis=1)
    return SHADE_CODES[distances.argmin()]


@dataclass(frozen=True)
class HairSample:
    box: tuple
    score: float
    rgb: tuple
    mask: bytes
    count: int
    preview: bytes
    shade: str


def sample_hair(rgb, detections, prototypes, scale, offset):
    coverage, regions = segment_masks(rgb, detections, prototypes, scale, offset, "Hair")
    for score, box, crop, mask in regions:
        interior = cv2.erode(mask, np.ones((3, 3), np.uint8), borderValue=0)
        selected = (interior > 0) & (coverage[crop] == 1)
        count = int(selected.sum())
        if count < 12:
            continue
        color = tuple(np.rint(np.median(rgb[crop][selected], axis=0)).astype(int).tolist())
        codes = mask.copy()
        codes[selected] = 2
        image = Image.fromarray(rgb[crop])
        image.putalpha(Image.fromarray(mask * 255))
        image.thumbnail((112, 90), Image.Resampling.LANCZOS)
        stream = BytesIO()
        image.save(stream, format="PNG")
        yield HairSample(box, float(score), color, cv2.imencode(".png", codes)[1].tobytes(),
                         count, stream.getvalue(), nearest_shade(color))
