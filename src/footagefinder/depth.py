"""Depth Anything V2 metric inference and image depth profiles."""
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from urllib.request import urlopen

import cv2
import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage

from .models import infer, session

MODEL = "depth_anything_v2_metric_hypersim_vits_518.onnx"
REVISION = "5494458701c7274fa82af484e2f2d226c948b54d"
PROFILE_VERSION = 1
DEFAULT_DEPTH_DISTANCE = 15


def load_depth_model(data):
    folder = data / "depth"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / MODEL
    if not path.exists():
        url = f"https://huggingface.co/k-okada/depth-anything-v2-metric-small-onnx/resolve/{REVISION}/{MODEL}"
        with TemporaryDirectory(dir=folder) as staging:
            download = Path(staging) / MODEL
            with urlopen(url) as response, download.open("wb") as output:
                copyfileobj(response, output)
            download.replace(path)
    return session(path)


def depth_profile(meters):
    distribution = np.percentile(meters, np.arange(10, 100, 10))
    layout = [np.median(cell) for row in np.array_split(meters, 3)
              for cell in np.array_split(row, 3, axis=1)]
    return np.asarray([*distribution, *layout], dtype=np.float32)


def infer_profile(model, rgb):
    image = cv2.resize(rgb, (518, 518), interpolation=cv2.INTER_CUBIC).astype(np.float32) / 255
    image -= np.array([0.485, 0.456, 0.406], dtype=np.float32)
    image /= np.array([0.229, 0.224, 0.225], dtype=np.float32)
    meters, = infer(model, image)
    return depth_profile(meters[0])


class DepthTree:
    def __init__(self, items):
        images = {item["media"]: item for item in items if item["depth_profile"] is not None}
        self.keys = sorted(images)
        self.tree = None
        if len(images) > 1:
            vectors = np.log2([images[key]["depth_profile"] for key in self.keys])
            self.tree = linkage(vectors, method="average", metric="cityblock")

    def cut(self, distance, items):
        # A percentage of the last merge height makes both slider ends usable.
        labels = (fcluster(self.tree, self.tree[-1, 2] * (distance / 100), criterion="distance")
                  if self.tree is not None else [1] * len(self.keys))
        anchors = {}
        by_media = {}
        for media, label in zip(self.keys, labels, strict=True):
            by_media[str(media)] = anchors.setdefault(label, str(media))
        entries = {}
        for item in items:
            if item["depth_profile"] is not None:
                key = by_media[str(item["media"])]
                entry = entries.setdefault(key, {"thumb": item["thumb"], "count": 0})
                entry["count"] += 1
        return by_media, entries
