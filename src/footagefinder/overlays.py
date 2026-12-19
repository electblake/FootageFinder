"""Alpha-weighted sticker matching in photos and cached video samples."""

from functools import lru_cache
from math import sqrt

import cv2
import numpy as np


def template(png):
    pixels = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED)
    x, y, w, h = cv2.boundingRect(pixels[:, :, 3])
    return pixels[y:y+h, x:x+w].astype(np.float32) / 255


def scaled(sticker, size):
    h, w = sticker.shape[:2]
    scale = size / max(w, h)
    dims = max(1, round(w * scale)), max(1, round(h * scale))
    # Resample premultiplied colors so transparent pixels cannot darken the rim.
    alpha = sticker[:, :, 3]
    mask = cv2.resize(alpha, dims, interpolation=cv2.INTER_AREA)
    colors = cv2.resize(sticker[:, :, :3] * alpha[:, :, None], dims,
                        interpolation=cv2.INTER_AREA)
    colors[mask > 0] /= mask[mask > 0, None]
    return colors, mask


def locate(frame, pattern, mask):
    errors = cv2.matchTemplate(frame, pattern, cv2.TM_SQDIFF, mask=mask)
    minimum, _, (x, y), _ = cv2.minMaxLoc(errors)
    return minimum / (3 * np.sum(mask * mask)), x, y


class Matcher:
    def __init__(self, templates):
        stickers = {key: template(png) for key, png in templates.items()}
        self.pattern = lru_cache(maxsize=128)(
            lambda key, size: scaled(stickers[key], size)
        )

    def detect(self, image, keys):
        # All variants share the same pyramid. Use a small pattern to find
        # candidate locations, then refine at up to 96px of sticker detail.
        frame = image.astype(np.float32) / 255
        height, width = frame.shape[:2]
        candidates = {key: [] for key in keys}
        size = min(16, width, height)
        while size <= max(width, height):
            coarse = min(12, size)
            ratio = coarse / size
            dims = max(1, round(width * ratio)), max(1, round(height * ratio))
            small = cv2.resize(frame, dims, interpolation=cv2.INTER_AREA)
            for key in keys:
                pattern, mask = self.pattern(key, coarse)
                h, w = mask.shape
                if h <= small.shape[0] and w <= small.shape[1]:
                    error, x, y = locate(small, pattern, mask)
                    candidates[key].append((error, size, (x+w/2)/ratio, (y+h/2)/ratio))
            size += max(1, round(size * .2))
        for key, hits in candidates.items():
            yield key, self.refine(frame, key, sorted(hits)[:3])

    def refine(self, frame, key, hits):
        results = []
        for _, size, cx, cy in hits:
            ratio = min(96, size) / size
            height, width = frame.shape[:2]
            width, height = max(1, round(width * ratio)), max(1, round(height * ratio))
            detail = frame
            if ratio < 1:
                detail = cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
            cx, cy = cx * ratio, cy * ratio
            size = min(96, size)
            for step in range(-2, 3):
                pattern, mask = self.pattern(key, round(size * (1 + step * .05)))
                h, w = mask.shape
                if h > height or w > width:
                    continue
                radius = max(2, round(size / 12))
                left = max(0, min(width-w, round(cx-w/2)) - radius)
                top = max(0, min(height-h, round(cy-h/2)) - radius)
                crop = detail[top:top+h+2*radius, left:left+w+2*radius]
                error, x, y = locate(crop, pattern, mask)
                score = 1 - sqrt(max(0, error))
                results.append((score, (x+left)/width, (y+top)/height, w/width, h/height))
        return max(results)
