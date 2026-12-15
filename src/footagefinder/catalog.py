import json
import os
import sqlite3
from functools import cached_property
from hashlib import file_digest
from io import BytesIO
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageOps
from platformdirs import user_data_path

from .features.brightness_contrast import extract_brightness_contrast_features
from .features.geometry import extract_geometry_aspect_ratio_features
from .features.histograms import extract_histogram_features
from .features.spatial_color import extract_spatial_color_features
from .features.texture import extract_texture_features
from .models import OBJECT_MODEL, Models

DATA = user_data_path("FootageFinder", appauthor=False)
IMAGES = {
    ".jpg",
    ".jpeg",
    ".jfif",
    ".png",
    ".bmp",
    ".tif",
    ".tiff",
    ".gif",
    ".webp",
    ".avif",
    ".ico",
}
VIDEOS = {
    ".mp4",
    ".m4v",
    ".mov",
    ".avi",
    ".mkv",
    ".webm",
    ".mpg",
    ".mpeg",
    ".wmv",
    ".ts",
    ".mts",
    ".m2ts",
    ".flv",
    ".ogv",
    ".3gp",
}
SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS media(
 id INTEGER PRIMARY KEY, digest BLOB UNIQUE, kind TEXT, width INTEGER, height INTEGER,
 duration REAL, thumb BLOB, features BLOB, palette TEXT, starred INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS files(
 path TEXT PRIMARY KEY, size INTEGER, modified INTEGER, media INTEGER REFERENCES media);
CREATE TABLE IF NOT EXISTS people(
 id INTEGER PRIMARY KEY, name TEXT, exemplar BLOB);
CREATE TABLE IF NOT EXISTS faces(
 id INTEGER PRIMARY KEY, media INTEGER REFERENCES media, person INTEGER REFERENCES people,
 seconds REAL, score REAL, box TEXT, crop BLOB, embedding BLOB);
CREATE INDEX IF NOT EXISTS face_media ON faces(media);
CREATE INDEX IF NOT EXISTS face_person ON faces(person);
CREATE TABLE IF NOT EXISTS objects(
 media INTEGER REFERENCES media, seconds REAL, label TEXT, score REAL, box TEXT);
CREATE INDEX IF NOT EXISTS object_media ON objects(media);
CREATE TABLE IF NOT EXISTS object_runs(
 media INTEGER PRIMARY KEY REFERENCES media, model TEXT NOT NULL);
"""


def jpeg(image):
    stream = BytesIO()
    image.save(stream, "JPEG", quality=86)
    return stream.getvalue()


def features(image):
    return np.concatenate(
        [
            extract_histogram_features(image, color_space="RGB", bins_per_channel=32),
            extract_histogram_features(image, color_space="HSV", bins_per_channel=16),
            extract_spatial_color_features(image),
            extract_texture_features(image),
            extract_brightness_contrast_features(image),
            extract_geometry_aspect_ratio_features(image),
        ]
    ).astype("f")


def palette(image):
    quantized = image.quantize(colors=5)
    colors = quantized.getpalette()
    return json.dumps(
        [
            colors[3 * i : 3 * i + 3]
            for _, i in sorted(quantized.getcolors(), reverse=True)
        ]
    )


def samples(path):
    if path.suffix.lower() in IMAGES:
        with Image.open(path) as source:
            yield 0.0, ImageOps.exif_transpose(source).convert("RGB")
    else:
        with av.open(str(path)) as video:
            stream = video.streams.video[0]
            frames = video.decode(stream)
            start = next(frames)
            yield 0.0, start.to_image()
            target = 5.0
            for frame in frames:
                elapsed = frame.time - start.time
                if elapsed >= target:
                    yield elapsed, frame.to_image()
                    target += 5.0


def discover(directory, stop):
    with os.scandir(directory) as entries:
        for entry in entries:
            if stop.is_set():
                return
            if entry.is_dir(follow_symlinks=False):
                yield from discover(entry.path, stop)
            elif Path(entry.name).suffix.lower() in IMAGES | VIDEOS and entry.is_file():
                yield Path(entry.path)


class Catalog:
    """Owned by one worker thread. Each completed file is an atomic unit."""

    def __init__(self, data=DATA):
        data.mkdir(parents=True, exist_ok=True)
        self.data = data
        self.db = sqlite3.connect(data / "library.sqlite3")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.execute("CREATE TEMP TABLE scope(path TEXT PRIMARY KEY)")
        self.db.execute("""CREATE TEMP VIEW visible AS
            SELECT DISTINCT media FROM files JOIN scope USING(path)""")

    @cached_property
    def models(self):
        return Models(self.data)

    def name_group(self, face_ids, name):
        with self.db:
            person = self.db.execute(
                "INSERT INTO people(name) VALUES(?)", (name,)
            ).lastrowid
            self.db.executemany(
                "UPDATE faces SET person=? WHERE id=?",
                [(person, face_id) for face_id in face_ids],
            )

    def analyze(self, path, digest, stop):
        video = path.suffix.lower() in VIDEOS
        duration = 0.0
        if video:
            with av.open(str(path)) as container:
                duration = container.duration / av.time_base
        vectors = []
        for seconds, image in samples(path):
            if stop.is_set():
                return None
            rgb = np.asarray(image)
            if not vectors:
                thumb = image.copy()
                thumb.thumbnail((320, 240))
                media = self.db.execute(
                    """INSERT INTO media
                    (digest,kind,width,height,duration,thumb,palette) VALUES(?,?,?,?,?,?,?)""",
                    (
                        digest,
                        "Video" if video else "Image",
                        *image.size,
                        duration,
                        jpeg(thumb),
                        palette(thumb),
                    ),
                ).lastrowid
            vectors.append(features(image))
            for crop, vector, score, box in self.models.faces(rgb):
                self.db.execute(
                    """INSERT INTO faces(media,seconds,score,box,crop,embedding)
                    VALUES(?,?,?,?,?,?)""",
                    (
                        media,
                        seconds,
                        score,
                        json.dumps(box),
                        jpeg(Image.fromarray(crop)),
                        vector.tobytes(),
                    ),
                )
            if video and seconds == 0:
                self.label_thumbnail(media)
            else:
                self.detect_objects(media, seconds, rgb)
        self.db.execute(
            "UPDATE media SET features=? WHERE id=?",
            (np.mean(vectors, axis=0).tobytes(), media),
        )
        return media

    def label_thumbnail(self, media):
        blob, width, height = self.db.execute(
            "SELECT thumb,width,height FROM media WHERE id=?", (media,)
        ).fetchone()
        with Image.open(BytesIO(blob)) as image:
            self.detect_objects(
                media,
                0,
                np.asarray(image),
                (width / image.width, height / image.height),
            )

    def relabel(self, media, path, kind):
        with self.db:
            self.db.execute("DELETE FROM objects WHERE media=? AND seconds=0", (media,))
            if kind == "Video":
                self.label_thumbnail(media)
            else:
                with Image.open(path) as source:
                    image = ImageOps.exif_transpose(source).convert("RGB")
                    self.detect_objects(media, 0, np.asarray(image))

    def detect_objects(self, media, seconds, rgb, scale=(1, 1)):
        for label, score, box in self.models.objects(rgb):
            x, y, w, h = box
            sx, sy = scale
            self.db.execute(
                "INSERT INTO objects VALUES(?,?,?,?,?)",
                (
                    media,
                    seconds,
                    label,
                    score,
                    json.dumps([x * sx, y * sy, w * sx, h * sy]),
                ),
            )

    def index(self, path, stop):
        stat = path.stat()
        key = (str(path), stat.st_size, stat.st_mtime_ns)
        cached = self.db.execute(
            "SELECT media FROM files WHERE path=? AND size=? AND modified=?", key
        ).fetchone()
        known = cached
        if not cached:
            with path.open("rb") as source:
                digest = file_digest(source, "sha256").digest()
            known = self.db.execute(
                "SELECT id FROM media WHERE digest=?", (digest,)
            ).fetchone()
        with self.db:
            if known:
                media = known[0]
                current = self.db.execute(
                    "SELECT 1 FROM object_runs WHERE media=? AND model=?",
                    (media, OBJECT_MODEL),
                ).fetchone()
                if not current:
                    self.db.execute("DELETE FROM objects WHERE media=?", (media,))
                    for seconds, image in samples(path):
                        if stop.is_set():
                            self.db.rollback()
                            return False
                        if seconds == 0 and path.suffix.lower() in VIDEOS:
                            self.label_thumbnail(media)
                        else:
                            self.detect_objects(media, seconds, np.asarray(image))
            else:
                media = self.analyze(path, digest, stop)
                if media is None:
                    self.db.rollback()
                    return False
            if not cached:
                self.db.execute(
                    "INSERT OR REPLACE INTO files VALUES(?,?,?,?)", (*key, media)
                )
            if not known or not current:
                self.db.execute(
                    "INSERT OR REPLACE INTO object_runs VALUES(?,?)",
                    (media, OBJECT_MODEL),
                )
                return True
        return False

    def scan(self, roots, progress, stop):
        paths = sorted({p for root in roots for p in discover(root, stop)})
        with self.db:
            self.db.execute("DELETE FROM scope")
        new = 0
        for i, path in enumerate(paths, 1):
            if stop.is_set():
                break
            analyzed = self.index(path, stop)
            new += analyzed
            if stop.is_set():
                break
            with self.db:
                self.db.execute("INSERT INTO scope VALUES(?)", (str(path),))
            if i == len(paths) or analyzed or i % 100 == 0:
                progress(i, len(paths), new)
        return new
