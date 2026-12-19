import json
import os
import sqlite3
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from functools import cached_property
from hashlib import sha256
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
from .models import DEFAULT_FACE_CONFIDENCE, OBJECT_MODEL, POSE_MODEL, Models
from .scan_process import ScanTasks

DATA = user_data_path("FootageFinder", appauthor=False)
FRAME_QUALITY = {
    "Best": (960, 92),
    "High": (960, 85),
    "Medium": (800, 80),
    "Low": (640, 75),
    "Fastest": (480, 70),
}
DEFAULT_FRAME_QUALITY = "High"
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
 duration REAL, thumb BLOB, features BLOB, palette TEXT);
CREATE TABLE IF NOT EXISTS overlay_runs(
 media INTEGER REFERENCES media, seconds REAL, template TEXT, score REAL,
 x REAL, y REAL, width REAL, height REAL,
 PRIMARY KEY(media,seconds,template)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS audio_runs(
 media INTEGER PRIMARY KEY REFERENCES media, prompts TEXT NOT NULL, scores TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS video_encoding(
 media INTEGER PRIMARY KEY REFERENCES media, codec TEXT, fps REAL, bitrate REAL);
CREATE TABLE IF NOT EXISTS video_frames(
 media INTEGER REFERENCES media, seconds REAL, image BLOB NOT NULL, features BLOB NOT NULL,
 PRIMARY KEY(media,seconds)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS video_samples(
 media INTEGER, segment INTEGER, seconds REAL NOT NULL, PRIMARY KEY(media,segment),
 FOREIGN KEY(media,seconds) REFERENCES video_frames(media,seconds)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS files(
 path TEXT PRIMARY KEY, size INTEGER, modified INTEGER, media INTEGER REFERENCES media);
CREATE TABLE IF NOT EXISTS people(
 id INTEGER PRIMARY KEY, name TEXT, exemplar BLOB);
CREATE TABLE IF NOT EXISTS faces(
 id INTEGER PRIMARY KEY, media INTEGER REFERENCES media, person INTEGER REFERENCES people,
 seconds REAL, score REAL, box TEXT, crop BLOB, embedding BLOB);
CREATE INDEX IF NOT EXISTS face_media ON faces(media);
CREATE INDEX IF NOT EXISTS face_person ON faces(person);
CREATE TABLE IF NOT EXISTS pose_frames(
 media INTEGER REFERENCES media, model TEXT NOT NULL, seconds REAL NOT NULL, people TEXT NOT NULL,
 PRIMARY KEY(media,model,seconds)) WITHOUT ROWID;
"""
OBJECT_SCHEMA = """
CREATE TABLE IF NOT EXISTS objects(
 media INTEGER REFERENCES media, seconds REAL, label TEXT, score REAL, box TEXT, model TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS object_media ON objects(media);
CREATE TABLE IF NOT EXISTS object_runs(
 media INTEGER REFERENCES media, model TEXT NOT NULL, seconds REAL NOT NULL,
 PRIMARY KEY(media,model,seconds)) WITHOUT ROWID;
"""


def jpeg(image, quality=86):
    stream = BytesIO()
    image.save(stream, "JPEG", quality=quality)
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


def segment_frame(video, stream, index, count, keyframes):
    """Read the frame displayed at the center of zero-based segment index."""
    target = stream.start_time + stream.duration * (2 * index + 1) // (2 * count)
    # Fragmented MP4 seeks can land on a non-key packet. Choose the keyframe
    # by presentation time, then seek by decode time to account for B-frames.
    start = max((pts, dts) for pts, dts in keyframes if pts <= target)[1]
    video.seek(start, stream=stream, backward=True)
    for frame in video.decode(stream):
        if frame.pts > target:
            break
        selected = frame
        if frame.pts == target:
            break
    seconds = float((selected.pts - stream.start_time) * stream.time_base)
    return selected, seconds


def scan_result(job, stop):
    # Return control to the indexer so it can terminate the entire scan process.
    while not job.done():
        if stop.is_set():
            return
        wait([job], timeout=0.04)
    return job.result()


def video_samples(path, count, keyframes, frame_quality):
    edge, quality = FRAME_QUALITY[frame_quality]
    with av.open(str(path)) as video:
        stream = video.streams.video[0]
        duration = float(stream.duration * stream.time_base)
        for index in range(count):
            frame, seconds = segment_frame(video, stream, index, count, keyframes)
            image = frame.to_image()
            image.thumbnail((edge, edge))
            yield (frame.width, frame.height), seconds, jpeg(image, quality=quality), duration


def still_image(path):
    with Image.open(path) as source:
        return ImageOps.exif_transpose(source).convert("RGB")


def file_digest(path, stop):
    hasher = sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            if stop.is_set():
                return
            hasher.update(chunk)
    return hasher.digest()


def image_preview(path, need_pixels):
    image = still_image(path)
    size = image.size
    vector = features(image)
    rgb = np.asarray(image) if need_pixels else None
    image.thumbnail((320, 240))
    return image, size, vector, rgb


def video_encoding(path, stop):
    with av.open(str(path)) as video:
        stream = video.streams.video[0]
        size = 0
        keyframes = []
        for packet in video.demux(stream):
            if stop.is_set():
                return
            size += packet.size
            if packet.is_keyframe:
                keyframes.append((packet.pts, packet.dts))
        duration = float(stream.duration * stream.time_base)
        return (stream.name, float(stream.average_rate), size * 8 / duration), keyframes


@dataclass
class ScanFile:
    path: Path
    key: tuple
    cached: sqlite3.Row | None
    digest: bytes | None = None
    analysis: Future | None = None


def in_sources(path, roots):
    return path.parent in roots or any(
        recursive and root in path.parents for root, recursive in roots.items()
    )


def discover(directory, stop, recursive):
    if stop.is_set():
        return
    with os.scandir(directory) as entries:
        for entry in entries:
            if stop.is_set():
                return
            if entry.is_dir(follow_symlinks=False):
                if recursive:
                    yield from discover(entry.path, stop, recursive)
                    if stop.is_set():
                        return
            elif Path(entry.name).suffix.lower() in IMAGES | VIDEOS and entry.is_file():
                yield Path(entry.path), entry.stat()


def discover_sources(roots, stop):
    paths = {}
    for root, recursive in roots.items():
        for path, stat in discover(root, stop, recursive):
            if stop.is_set():
                return paths
            paths[path] = stat
    return paths


class FaceQueue:
    """Bound outstanding frames and write their results in submission order."""

    def __init__(self, catalog, threads, stop):
        self.stop = stop
        self.catalog = catalog
        self.threads = threads
        self.pool = ThreadPoolExecutor(max_workers=threads)
        self.jobs = OrderedDict()

    def submit(self, media, seconds, rgb, scale, previous):
        key = media, seconds
        if key in self.jobs:
            return False
        job = self.pool.submit(
            self.catalog.models.faces, rgb, self.catalog.face_confidence, previous
        )
        self.jobs[key] = scale, job
        if len(self.jobs) == self.threads:
            self.write_next()
        return True

    def write_next(self):
        (media, seconds), (scale, job) = self.jobs.popitem(last=False)
        faces = scan_result(job, self.stop)
        if self.stop.is_set():
            return
        with self.catalog.db:
            self.catalog.save_faces(media, seconds, scale, faces)

    def finish(self):
        while self.jobs and not self.stop.is_set():
            self.write_next()
        self.pool.shutdown(wait=False, cancel_futures=True)


class Catalog:
    """Owned by one worker thread. Each face result commits with its frame marker."""

    def __init__(self, data=DATA, *, in_memory=False):
        if not in_memory:
            data.mkdir(parents=True, exist_ok=True)
        self.data = data
        self.tasks = ScanTasks(data)
        self.frame_quality = DEFAULT_FRAME_QUALITY
        self.processors = {"faces", "objects"}
        self.missing_only = False
        self.object_model = OBJECT_MODEL
        self.pose_model = POSE_MODEL
        self.face_confidence = DEFAULT_FACE_CONFIDENCE
        self.db = sqlite3.connect(":memory:" if in_memory else data / "library.sqlite3")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA + OBJECT_SCHEMA)
        if self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='video_midpoints'"
        ).fetchone():
            self.db.executescript("""
                BEGIN;
                INSERT INTO video_frames SELECT v.media,v.seconds,v.image,m.features
                    FROM video_midpoints v JOIN media m ON m.id=v.media;
                INSERT INTO video_samples SELECT media,0,seconds FROM video_midpoints;
                DROP TABLE video_midpoints;
                COMMIT;
            """)
        if "seconds" not in {
            row["name"] for row in self.db.execute("PRAGMA table_info(object_runs)")
        }:
            self.db.executescript(
                """
                BEGIN;
                ALTER TABLE object_runs RENAME TO previous_runs;
                ALTER TABLE objects RENAME TO previous_objects;
                DROP INDEX object_media;
                """
                + OBJECT_SCHEMA
                + """
                INSERT INTO objects SELECT o.*, r.model FROM previous_objects o
                    LEFT JOIN previous_runs r USING(media);
                INSERT INTO object_runs
                    SELECT r.media,r.model,0 FROM previous_runs r JOIN media m ON m.id=r.media
                    WHERE m.kind='Image'
                    UNION SELECT r.media,r.model,v.seconds FROM previous_runs r
                    JOIN video_frames v USING(media);
                DROP TABLE previous_objects;
                DROP TABLE previous_runs;
                COMMIT;
            """
            )
        if not self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='face_runs'"
        ).fetchone():
            # Existing libraries analyzed every stored frame at 0.55.
            self.db.executescript("""
                BEGIN;
                CREATE TABLE face_runs(
                    media INTEGER REFERENCES media, seconds REAL NOT NULL,
                    threshold REAL NOT NULL, PRIMARY KEY(media,seconds)) WITHOUT ROWID;
                INSERT INTO face_runs SELECT id,0,0.55 FROM media WHERE kind='Image'
                    UNION ALL SELECT media,seconds,0.55 FROM video_frames;
                COMMIT;
            """)
        self.db.create_function(
            "face_confidence", 0, lambda: float(np.float32(self.face_confidence)),
            deterministic=True,
        )
        self.db.execute("CREATE TEMP TABLE scope(path TEXT PRIMARY KEY)")
        self.db.execute("""CREATE TEMP VIEW visible AS
            SELECT DISTINCT media FROM files JOIN scope USING(path)""")
        self.db.execute("""CREATE TEMP VIEW active_frames AS
            SELECT id AS media,0 AS seconds FROM media JOIN visible ON visible.media=media.id
            WHERE kind='Image'
            UNION SELECT media,seconds FROM video_samples JOIN visible USING(media)""")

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

    def analyze_frame(self, media, image, seconds, width, height, pool, stop):
        scale = width / image.width, height / image.height
        if "objects" in self.processors:
            self.detect_objects(media, seconds, np.asarray(image), self.object_model, scale, pool, stop)
        if "poses" in self.processors and not stop.is_set():
            self.detect_poses(media, seconds, np.asarray(image), self.pose_model, scale, pool, stop)

    def save_faces(self, media, seconds, scale, faces):
        sx, sy = scale
        for crop, embedding, score, box in faces:
            x, y, w, h = box
            self.db.execute(
                """INSERT INTO faces(media,seconds,score,box,crop,embedding)
                VALUES(?,?,?,?,?,?)""",
                (
                    media,
                    seconds,
                    score,
                    json.dumps([x * sx, y * sy, w * sx, h * sy]),
                    jpeg(Image.fromarray(crop)),
                    embedding.tobytes(),
                ),
            )
        self.db.execute(
            "INSERT OR REPLACE INTO face_runs VALUES(?,?,?)",
            (media, seconds, self.face_confidence),
        )

    def pending_faces(self, media):
        return self.db.execute(
            """WITH frames(media,seconds) AS (
                SELECT id,0 FROM media WHERE id=? AND kind='Image'
                UNION SELECT media,seconds FROM video_samples WHERE media=?
            )
            SELECT seconds,threshold FROM frames LEFT JOIN face_runs USING(media,seconds)
            WHERE threshold IS NULL OR (NOT ? AND threshold>?)""",
            (media, media, self.missing_only, self.face_confidence),
        ).fetchall()

    def analyze_image(self, media, preview, pool, stop):
        image, size, vector, rgb = preview
        if "objects" in self.processors:
            self.detect_objects(media, 0, rgb, self.object_model, pool=pool, stop=stop)
        if "poses" in self.processors and not stop.is_set():
            self.detect_poses(media, 0, rgb, self.pose_model, pool=pool, stop=stop)
        self.update_preview(media, image, size, 0, vector)
        return rgb

    def update_preview(self, media, image, size, duration, vector):
        width, height = size
        image.thumbnail((320, 240))
        self.db.execute(
            """UPDATE media SET width=?, height=?, duration=?, thumb=?,
                          palette=?, features=? WHERE id=?""",
            (
                width,
                height,
                duration,
                jpeg(image),
                palette(image),
                vector.tobytes(),
                media,
            ),
        )

    def analyze_video(self, media, path, count, stop, pool):
        self.db.execute("DELETE FROM video_samples WHERE media=?", (media,))
        vectors = []
        for index in range(count):
            job = pool.submit(self.tasks.sample, path, index, count, self.frame_quality)
            sample = scan_result(job, stop)
            if stop.is_set():
                return False
            frame_size, seconds, blob, duration = sample
            cached = self.db.execute(
                "SELECT features FROM video_frames WHERE media=? AND seconds=?",
                (media, seconds),
            ).fetchone()
            if cached:
                vector = np.frombuffer(cached[0], "f")
            else:
                with Image.open(BytesIO(blob)) as saved:
                    vector = features(saved)
                    self.analyze_frame(
                        media, saved, seconds, *frame_size, pool, stop
                    )
                self.db.execute(
                    "INSERT INTO video_frames VALUES(?,?,?,?)",
                    (media, seconds, blob, vector.tobytes()),
                )
            self.db.execute(
                "INSERT INTO video_samples VALUES(?,?,?)", (media, index, seconds)
            )
            vectors.append(vector)
            if index == count // 2:
                preview_time = seconds
                size = frame_size
        if stop.is_set():
            return False
        (blob,) = self.db.execute(
            "SELECT image FROM video_frames WHERE media=? AND seconds=?",
            (media, preview_time),
        ).fetchone()
        with Image.open(BytesIO(blob)) as preview:
            self.update_preview(
                media, preview, size, duration, np.mean(vectors, axis=0)
            )
        return True

    def relabel(self, media, path, kind, model=OBJECT_MODEL, poses=False):
        with self.db:
            return self.label_missing(media, path, kind, model, poses=poses)

    def label_missing(
        self, media, path, kind, model, stop=None, *, missing_only=False, poses=False, pool=None
    ):
        detect = self.detect_poses if poses else self.detect_objects
        runs = "pose_frames" if poses else "object_runs"
        if kind == "Image":
            if self.labeled(media, False, model, missing_only, poses):
                return False
            if pool is None:
                image = still_image(path)
            else:
                image = scan_result(pool.submit(self.tasks.image, path), stop)
                if stop.is_set():
                    return False
            return detect(media, 0, np.asarray(image), model, pool=pool, stop=stop)
        changed = False
        rows = self.db.execute(
            f"""SELECT v.seconds,v.image,m.width,m.height FROM video_frames v
            JOIN media m ON m.id=v.media WHERE v.media=?
            AND v.seconds IN (SELECT seconds FROM video_samples WHERE media=v.media)
            AND NOT EXISTS (SELECT 1 FROM {runs} r
              WHERE r.media=v.media AND (? OR r.model=?) AND r.seconds=v.seconds)""",
            (media, missing_only, model),
        )
        for seconds, blob, width, height in rows:
            if stop is not None and stop.is_set():
                break
            with Image.open(BytesIO(blob)) as image:
                changed |= detect(
                    media,
                    seconds,
                    np.asarray(image),
                    model,
                    (width / image.width, height / image.height),
                    pool, stop,
                )
        return changed

    def detections(self, detector, rgb, model, pool, stop):
        if pool is None:
            return detector(rgb, model)
        if stop.is_set():
            return
        # Consume the generator on the worker, keeping all SQLite writes here.
        job = pool.submit(lambda: list(detector(rgb, model)))
        return scan_result(job, stop)

    def detect_poses(self, media, seconds, rgb, model, scale=(1, 1), pool=None, stop=None):
        results = self.detections(self.models.poses, rgb, model, pool, stop)
        if results is None:
            return False
        people = []
        sx, sy = scale
        for score, (x, y, w, h), points in results:
            people.append(dict(
                score=score, box=[x * sx, y * sy, w * sx, h * sy],
                points=(points * [sx, sy, 1]).tolist(),
            ))
        self.db.execute(
            "INSERT INTO pose_frames VALUES(?,?,?,?)", (media, model, seconds, json.dumps(people))
        )
        return True

    def detect_objects(self, media, seconds, rgb, model, scale=(1, 1), pool=None, stop=None):
        results = self.detections(self.models.objects, rgb, model, pool, stop)
        if results is None:
            return False
        for label, score, box in results:
            if box is not None:
                x, y, w, h = box
                sx, sy = scale
                box = json.dumps([x * sx, y * sy, w * sx, h * sy])
            self.db.execute(
                "INSERT INTO objects VALUES(?,?,?,?,?,?)",
                (
                    media,
                    seconds,
                    label,
                    score,
                    box,
                    model,
                ),
            )
        self.db.execute(
            "INSERT INTO object_runs VALUES(?,?,?)", (media, model, seconds)
        )
        return True

    def prepare(self, paths, pool, stop, frame_count):
        """Only file reads and per-file computation leave the catalog thread."""
        files = []
        hashes = {}
        stats = {path: pool.submit(self.tasks.stat, path) for path in paths}
        for path in paths:
            stat = scan_result(stats[path], stop)
            if stop.is_set():
                return files
            key = (str(path), stat.st_size, stat.st_mtime_ns)
            cached = self.db.execute(
                "SELECT media FROM files WHERE path=? AND size=? AND modified=?", key
            ).fetchone()
            files.append(ScanFile(path, key, cached))
            if not cached:
                hashes[path] = pool.submit(self.tasks.digest, path)
        scheduled = set()
        for file in files:
            known = file.cached
            if not known:
                file.digest = scan_result(hashes[file.path], stop)
                if stop.is_set():
                    break
                known = self.db.execute(
                    "SELECT id FROM media WHERE digest=?", (file.digest,)
                ).fetchone()
            identity = known[0] if known else file.digest
            if identity in scheduled:
                continue
            scheduled.add(identity)
            if file.path.suffix.lower() in VIDEOS:
                if not known or not self.db.execute(
                    """SELECT 1 FROM video_encoding WHERE media=?
                    AND (SELECT count(*) FROM video_samples WHERE media=?)=?""",
                    (known[0], known[0], frame_count),
                ).fetchone():
                    file.analysis = pool.submit(self.tasks.encoding, file.path)
            elif not known:
                need_pixels = bool(self.processors & {"objects", "faces", "poses"})
                file.analysis = pool.submit(self.tasks.preview, file.path, need_pixels)
        return files

    def index(self, file, frame_count, stop, faces, pool):
        path = file.path
        # Earlier files in this batch may have committed the same digest.
        known = file.cached or self.db.execute(
            "SELECT id FROM media WHERE digest=?", (file.digest,)
        ).fetchone()
        analysis = scan_result(file.analysis, stop) if file.analysis is not None else None
        if stop.is_set():
            return False
        with self.db:
            video = path.suffix.lower() in VIDEOS
            kind = "Video" if video else "Image"
            if known:
                media = known[0]
            else:
                media = self.db.execute(
                    "INSERT INTO media(digest,kind) VALUES(?,?)", (file.digest, kind)
                ).lastrowid
            changed = not known
            if video:
                saved_count = self.db.execute(
                    "SELECT count(*) FROM video_samples WHERE media=?", (media,)
                ).fetchone()[0]
                changed = saved_count != frame_count
                if changed and not self.analyze_video(media, path, frame_count, stop, pool):
                    self.db.rollback()
                    return False
                if file.analysis is not None:
                    self.db.execute(
                        "INSERT OR REPLACE INTO video_encoding VALUES(?,?,?,?)", (media, *analysis)
                    )
                    changed = True
            elif not known:
                rgb = self.analyze_image(media, analysis, pool, stop)
            if not file.cached:
                self.db.execute(
                    "INSERT OR REPLACE INTO files VALUES(?,?,?,?)", (*file.key, media)
                )
            if "overlays" in self.processors:
                for seconds, keys in self.pending_overlays(media, video):
                    sample = None
                    if video:
                        sample = self.db.execute(
                            "SELECT image FROM video_frames WHERE media=? AND seconds=?",
                            (media, seconds),
                        ).fetchone()[0]
                    results = scan_result(pool.submit(self.tasks.overlays, path, sample, keys), stop)
                    if stop.is_set():
                        self.db.rollback()
                        return False
                    self.db.executemany(
                        "INSERT INTO overlay_runs VALUES(?,?,?,?,?,?,?,?)",
                        ((media, seconds, key, *hit) for key, hit in results),
                    )
                    changed = True
            if video and "audio" in self.processors and not self.audio_cached(media):
                job = pool.submit(self.tasks.audio, path, self.audio_prompts)
                scores = scan_result(job, stop)
                if stop.is_set():
                    self.db.rollback()
                    return False
                self.db.execute(
                    "INSERT OR REPLACE INTO audio_runs VALUES(?,?,?)",
                    (media, json.dumps(self.audio_prompts), json.dumps(scores)),
                )
                changed = True
            if known and "objects" in self.processors and not stop.is_set():
                changed |= self.label_missing(
                    media, path, kind, self.object_model, stop, missing_only=self.missing_only, pool=pool
                )
            if known and "poses" in self.processors and not stop.is_set():
                changed |= self.label_missing(
                    media, path, kind, self.pose_model, stop,
                    missing_only=self.missing_only, poses=True, pool=pool
                )
        if "faces" in self.processors:
            for seconds, previous in self.pending_faces(media):
                if stop.is_set():
                    break
                if video:
                    blob, width, height = self.db.execute(
                        """SELECT v.image,m.width,m.height FROM video_frames v
                        JOIN media m ON m.id=v.media WHERE v.media=? AND v.seconds=?""",
                        (media, seconds),
                    ).fetchone()
                    with Image.open(BytesIO(blob)) as image:
                        scale = width / image.width, height / image.height
                        rgb = np.asarray(image)
                else:
                    scale = (1, 1)
                    if known:
                        image = scan_result(pool.submit(self.tasks.image, path), stop)
                        if stop.is_set():
                            break
                        rgb = np.asarray(image)
                changed |= faces.submit(media, seconds, rgb, scale, previous)
        return changed

    def pending_overlays(self, media, video):
        times = [0]
        if video:
            times = [r[0] for r in self.db.execute(
                "SELECT DISTINCT seconds FROM video_samples WHERE media=?", (media,)
            )]
        for seconds in times:
            done = {r[0] for r in self.db.execute(
                "SELECT template FROM overlay_runs WHERE media=? AND seconds=?", (media, seconds)
            )}
            missing = self.overlay_keys - done
            if missing:
                yield seconds, missing

    def audio_cached(self, media):
        return self.db.execute(
            "SELECT 1 FROM audio_runs WHERE media=? AND prompts=?",
            (media, json.dumps(self.audio_prompts)),
        ).fetchone() is not None

    def labeled(self, media, video, model, missing_only, poses=False):
        runs = "pose_frames" if poses else "object_runs"
        if video:
            return not self.db.execute(
                f"""SELECT 1 FROM video_samples v WHERE v.media=? AND NOT EXISTS
                (SELECT 1 FROM {runs} r WHERE r.media=v.media AND (? OR r.model=?)
                 AND r.seconds=v.seconds)""",
                (media, missing_only, model),
            ).fetchone()
        return (
            self.db.execute(
                f"SELECT 1 FROM {runs} WHERE media=? AND (? OR model=?) AND seconds=0",
                (media, missing_only, model),
            ).fetchone()
            is not None
        )

    def set_scope(self, paths):
        with self.db:
            self.db.execute("DELETE FROM scope")
            self.db.executemany(
                "INSERT INTO scope VALUES(?)", ((str(p),) for p in paths)
            )

    def plan(self, paths, stop, frame_count):
        """Separate cache hits before starting any model work."""
        cached, pending = [], []
        for path, stat in paths.items():
            if stop.is_set():
                break
            hit = self.db.execute(
                """SELECT f.media FROM files f
                WHERE f.path=? AND f.size=? AND f.modified=?
                AND (? OR (EXISTS (SELECT 1 FROM video_encoding WHERE media=f.media)
                    AND (SELECT count(*) FROM video_samples WHERE media=f.media)=?))""",
                (
                    str(path),
                    stat.st_size,
                    stat.st_mtime_ns,
                    path.suffix.lower() in IMAGES,
                    frame_count,
                ),
            ).fetchone()
            if (
                hit
                and ("overlays" not in self.processors or not any(
                    self.pending_overlays(hit["media"], path.suffix.lower() in VIDEOS)
                ))
                and ("audio" not in self.processors or path.suffix.lower() in IMAGES
                     or self.audio_cached(hit["media"]))
                and ("faces" not in self.processors or not self.pending_faces(hit["media"]))
                and ("poses" not in self.processors or self.labeled(
                    hit["media"], path.suffix.lower() in VIDEOS, self.pose_model, self.missing_only, poses=True
                ))
                and (
                    "objects" not in self.processors
                    or self.labeled(
                        hit["media"], path.suffix.lower() in VIDEOS, self.object_model, self.missing_only
                    )
                )
            ):
                cached.append(path)
            else:
                pending.append(path)
        if not stop.is_set():
            pending.sort()
        return cached, pending

    def scan(self, roots, progress, stop, frame_count=1):
        self.tasks.stop = stop
        paths = discover_sources(dict.fromkeys(roots, True), stop)
        cached, pending = self.plan(paths, stop, frame_count)
        total = len(cached) + len(pending)
        if cached:
            progress(len(cached), total, 0)
        new = 0
        faces = FaceQueue(self, 1, stop)
        pool = ThreadPoolExecutor(max_workers=1)
        for path in pending:
            if stop.is_set():
                break
            files = self.prepare([path], pool, stop, frame_count)
            if stop.is_set():
                break
            new += self.index(files[0], frame_count, stop, faces, pool)
            if stop.is_set():
                break
            cached.append(path)
            progress(len(cached), total, new)
        pool.shutdown(wait=False, cancel_futures=True)
        faces.finish()
        self.set_scope(cached)
        return new
