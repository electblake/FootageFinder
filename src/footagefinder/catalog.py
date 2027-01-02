import json
import os
import sqlite3
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cached_property
from hashlib import sha256
from io import BytesIO
from itertools import batched, chain
from math import ceil, floor
from time import perf_counter
from pathlib import Path
from threading import Lock
from typing import NamedTuple

import av
import numpy as np
from PIL import Image, ImageOps
from platformdirs import user_data_path

from .features.brightness_contrast import extract_brightness_contrast_features
from .features.geometry import extract_geometry_aspect_ratio_features
from .features.histograms import extract_histogram_features
from .features.spatial_color import extract_spatial_color_features
from .features.texture import extract_texture_features
from .jobs import QueueJob
from .hair import nearest_shade
from .depth import MODEL as DEPTH_MODEL, PROFILE_VERSION
from .models import DEFAULT_FACE_CONFIDENCE, OBJECT_MODEL, POSE_MODEL, Models
from .scan_process import ScanTasks
from .skin_tones import SAMPLE_VERSION, Sampling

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
MEDIA_EXTENSIONS = IMAGES | VIDEOS


class FileStamp(NamedTuple):
    st_size: int
    st_mtime_ns: int


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS media(
 id INTEGER PRIMARY KEY, digest BLOB UNIQUE, kind TEXT, width INTEGER, height INTEGER,
 duration REAL, thumb BLOB, features BLOB, palette TEXT);
CREATE TABLE IF NOT EXISTS source_dimensions(
 path TEXT PRIMARY KEY, size INTEGER, modified INTEGER, width INTEGER, height INTEGER) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS depth_profiles(
 media INTEGER PRIMARY KEY REFERENCES media, model TEXT NOT NULL, version INTEGER NOT NULL, profile BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS overlay_runs(
 media INTEGER REFERENCES media, seconds REAL, template TEXT, score REAL,
 x REAL, y REAL, width REAL, height REAL,
 PRIMARY KEY(media,seconds,template)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS audio_runs(
 media INTEGER PRIMARY KEY REFERENCES media, prompts TEXT NOT NULL, scores TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS video_encoding(
 media INTEGER PRIMARY KEY REFERENCES media, codec TEXT, fps REAL, bitrate REAL);
CREATE TABLE IF NOT EXISTS video_keyframes(
 media INTEGER PRIMARY KEY REFERENCES media, positions TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS video_frames(
 media INTEGER REFERENCES media, seconds REAL, image BLOB NOT NULL, features BLOB NOT NULL,
 PRIMARY KEY(media,seconds)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS video_samples(
 media INTEGER, segment INTEGER, seconds REAL NOT NULL, PRIMARY KEY(media,segment),
 FOREIGN KEY(media,seconds) REFERENCES video_frames(media,seconds)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS files(
 path TEXT PRIMARY KEY, size INTEGER, modified INTEGER, media INTEGER REFERENCES media);
CREATE INDEX IF NOT EXISTS files_media ON files(media);
CREATE INDEX IF NOT EXISTS files_browse_path ON files(path COLLATE NOCASE,path);
CREATE INDEX IF NOT EXISTS files_stamp ON files(size,modified);
CREATE TABLE IF NOT EXISTS people(
 id INTEGER PRIMARY KEY, name TEXT, exemplar BLOB);
CREATE TABLE IF NOT EXISTS faces(
 id INTEGER PRIMARY KEY, media INTEGER REFERENCES media, person INTEGER REFERENCES people,
 seconds REAL, score REAL, box TEXT, crop BLOB, embedding BLOB);
CREATE INDEX IF NOT EXISTS face_media ON faces(media);
CREATE INDEX IF NOT EXISTS face_person ON faces(person);
CREATE TABLE IF NOT EXISTS hair_frames(
 media INTEGER REFERENCES media, seconds REAL NOT NULL, PRIMARY KEY(media,seconds)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hair_samples(
 media INTEGER, seconds REAL, ordinal INTEGER, box TEXT, frame_box TEXT, confidence REAL,
 rgb TEXT, mask BLOB, pixels INTEGER, preview BLOB, shade TEXT NOT NULL, PRIMARY KEY(media,seconds,ordinal),
 FOREIGN KEY(media,seconds) REFERENCES hair_frames(media,seconds) ON DELETE CASCADE) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS skin_frames(
 media INTEGER REFERENCES media, seconds REAL NOT NULL, samples TEXT NOT NULL,
 PRIMARY KEY(media,seconds)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS skin_runs(
 media INTEGER, seconds REAL, version INTEGER, confidence REAL, minimum INTEGER,
 PRIMARY KEY(media,seconds),
 FOREIGN KEY(media,seconds) REFERENCES skin_frames(media,seconds) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS skin_faces(
 media INTEGER, seconds REAL, ordinal INTEGER, box TEXT, frame_box TEXT, score REAL,
 mask BLOB, pixels INTEGER, reason TEXT, portrait BLOB,
 PRIMARY KEY(media,seconds,ordinal),
 FOREIGN KEY(media,seconds) REFERENCES skin_frames(media,seconds) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS skin_portraits(
 media INTEGER, seconds REAL, tone TEXT, score REAL NOT NULL, portrait BLOB NOT NULL,
 PRIMARY KEY(media,seconds,tone),
 FOREIGN KEY(media,seconds) REFERENCES skin_frames(media,seconds) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS label_scan_thresholds(
 media INTEGER, model TEXT, seconds REAL, threshold REAL NOT NULL,
 PRIMARY KEY(media,model,seconds),
 FOREIGN KEY(media,model,seconds) REFERENCES object_runs(media,model,seconds) ON DELETE CASCADE) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS censorship_runs(
 media INTEGER REFERENCES media, model TEXT NOT NULL, seconds REAL NOT NULL, scores TEXT NOT NULL,
 PRIMARY KEY(media,model,seconds)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS censorship_previews(
 media INTEGER, model TEXT, seconds REAL, label TEXT, thumb BLOB,
 PRIMARY KEY(media,model,seconds,label),
 FOREIGN KEY(media,model,seconds) REFERENCES censorship_runs(media,model,seconds) ON DELETE CASCADE
) WITHOUT ROWID;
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


def censorship_preview(rgb, box):
    if box is None:
        return None
    x, y, w, h = box
    height, width = rgb.shape[:2]
    if min(width, x + w) <= max(0, x) or min(height, y + h) <= max(0, y):
        return None
    left, top = max(0, floor(x - .2 * w)), max(0, floor(y - .2 * h))
    right, bottom = min(width, ceil(x + 1.2 * w)), min(height, ceil(y + 1.2 * h))
    if right <= left or bottom <= top:
        return None
    crop = Image.fromarray(rgb[top:bottom, left:right])
    crop.thumbnail((160, 160), Image.Resampling.LANCZOS)
    return jpeg(crop)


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


class InvalidMedia(ValueError):
    """The input cannot supply the image or timestamp required by the scan."""


MEDIA_ERRORS = (InvalidMedia, av.InvalidDataError, av.error.EOFError, av.error.DecoderNotFoundError)


def duration_ticks(video, stream):
    if video.format.name == "matroska,webm":
        # Matroska stores duration on the Segment, in container time units.
        ticks = (round(video.duration / (av.time_base * stream.time_base))
                 if video.duration is not None else None)
    else:
        ticks = stream.duration
    if ticks is None or ticks <= 0:
        raise InvalidMedia("Video has no usable duration")
    return ticks


def segment_frame(video, stream, index, count, keyframes):
    """Read the frame displayed at the center of zero-based segment index."""
    if stream.start_time is None:
        raise InvalidMedia("Video has no start timestamp")
    target = stream.start_time + duration_ticks(video, stream) * (2 * index + 1) // (2 * count)
    # Fragmented MP4 seeks can land on a non-key packet. Choose the keyframe
    # by presentation time, then seek by decode time to account for B-frames.
    matroska = video.format.name == "matroska,webm"
    seek_points = ((pts, pts if matroska else dts) for pts, dts in keyframes
                   if pts is not None and pts <= target and (matroska or dts is not None))
    point = max(seek_points, default=None)
    if point is None:
        raise InvalidMedia("Video has no seekable keyframe before the sample")
    _, start = point
    video.seek(start, stream=stream, backward=True)
    selected = None
    for frame in video.decode(stream):
        if frame.pts is None:
            continue
        if frame.pts > target:
            break
        selected = frame
        if frame.pts == target:
            break
    if selected is None:
        raise InvalidMedia("Video has no decodable frame at the sample time")
    seconds = float((selected.pts - stream.start_time) * stream.time_base)
    return selected, seconds


def scan_result(job, stop, observe=None):
    # Return control to the indexer so it can terminate the entire scan process.
    while not job.done():
        if stop.is_set():
            return
        if observe is not None:
            observe()
        wait([job], timeout=0.04)
    return job.result()


def frame_image(frame):
    if frame.colorspace != 10:  # AVCOL_SPC_BT2020_CL
        return frame.to_image()

    # Keep the components in YUV while expanding the chroma planes. Identical
    # source/destination matrices avoid asking swscale to do the CL-to-RGB step.
    planes = frame.reformat(format="yuv444p16le", src_colorspace="BT2020", dst_colorspace="BT2020",
                            src_color_range=frame.color_range, dst_color_range=frame.color_range)
    y, cb, cr = (np.frombuffer(p, "<u2").reshape(p.height, p.line_size // 2)[:, :p.width].astype("f")
                 for p in planes.planes)
    if frame.color_range == 2:  # AVCOL_RANGE_JPEG (full range)
        y /= 65535
        chroma_scale = 65535
    else:
        y = (y - 16 * 256) / (219 * 256)
        chroma_scale = 224 * 256
    cb = (cb - 32768) / chroma_scale
    cr = (cr - 32768) / chroma_scale

    # ITU-R BT.2020 constant luminance defines blue and red differences
    # in signal space, but the green component must be recovered in linear light.
    def linear(signal):
        signal = signal.clip(0, 1)
        return np.where(signal < .08145, signal / 4.5, ((signal + .0993) / 1.0993) ** (1 / .45))

    r = linear(y + np.where(cr <= 0, cr * 1.7184, cr * .9936))
    b = linear(y + np.where(cb <= 0, cb * 1.9404, cb * 1.5816))
    g = (linear(y) - .2627 * r - .0593 * b) / .6780
    # Linear BT.2020 to linear sRGB (both D65), followed by the sRGB transfer.
    rgb = np.stack((1.660491*r - .587641*g - .072850*b,
                    -.124550*r + 1.132900*g - .008349*b,
                    -.018151*r - .100579*g + 1.118730*b), axis=-1).clip(0, 1)
    encoded = np.where(rgb <= .0031308, 12.92 * rgb, 1.055 * rgb ** (1 / 2.4) - .055)
    return Image.fromarray(np.rint(encoded * 255).astype(np.uint8))


def video_samples(path, count, keyframes, frame_quality):
    edge, quality = FRAME_QUALITY[frame_quality]
    with av.open(str(path)) as video:
        if not video.streams.video:
            raise InvalidMedia("No video stream to sample")
        stream = video.streams.video[0]
        duration = float(duration_ticks(video, stream) * stream.time_base)
        for index in range(count):
            frame, seconds = segment_frame(video, stream, index, count, keyframes)
            image = frame_image(frame)
            image.thumbnail((edge, edge))
            yield (frame.width, frame.height), seconds, jpeg(image, quality=quality), duration


@contextmanager
def open_image(source):
    try:
        with Image.open(source) as image:
            yield image
    except (Image.DecompressionBombError, SyntaxError, EOFError) as error:
        raise InvalidMedia(str(error)) from error
    except OSError as error:
        if error.errno is not None:
            raise
        # Pillow reports unrecognized and truncated image data as OSError without errno.
        raise InvalidMedia(str(error)) from error


def still_image(path):
    with open_image(path) as source:
        return ImageOps.exif_transpose(source).convert("RGB")


def media_dimensions(path):
    if path.suffix.lower() in VIDEOS:
        with av.open(str(path)) as video:
            if not video.streams.video:
                return None
            stream = video.streams.video[0]
            decoder = stream.cctx
            if decoder is None:
                raise InvalidMedia("Video decoder unavailable")
            return decoder.width, decoder.height
    with open_image(path) as image:
        if image.getexif().get(274) in (5, 6, 7, 8):
            return image.height, image.width
        return image.size


def hash_remaining(source, hasher, stop, update):
    buffer = memoryview(bytearray(64 * 1024))
    while size := source.readinto(buffer):
        if stop.is_set():
            return
        update(buffer[:size])
    return hasher.digest()


def file_digest(path, stop, progress=None):
    with path.open("rb") as source:
        hasher = sha256()
        def update(data):
            hasher.update(data)
            if progress is not None:
                progress(source.tell())
        return hash_remaining(source, hasher, stop, update)


def image_preview(path, need_pixels):
    image = still_image(path)
    size = image.size
    vector = features(image)
    rgb = np.asarray(image) if need_pixels else None
    image.thumbnail((320, 240))
    return image, size, vector, rgb


class HashingReader:
    """Hash sequential demux reads once, ignoring repeated reads and distant probes."""

    def __init__(self, source, progress=None):
        self.progress = progress
        self.source = source
        self.name = source.name
        self.seek = source.seek
        self.tell = source.tell
        self.hasher = sha256()
        self.hashed = 0
        self.hash_seconds = 0.0

    def update(self, data):
        started = perf_counter()
        self.hasher.update(data)
        self.hash_seconds += perf_counter() - started
        self.hashed += len(data)
        if self.progress is not None:
            self.progress(self.hashed)

    def read(self, size):
        offset = self.tell()
        gap = offset - self.hashed
        # Leave distant header/trailer probes for the sequential packet pass.
        if 0 < gap <= 1024 * 1024:
            self.seek(self.hashed)
            self.update(self.source.read(gap))
        data = self.source.read(size)
        if offset <= self.hashed < offset + len(data):
            self.update(memoryview(data)[self.hashed - offset:])
        return data

    def finish(self, stop):
        self.seek(self.hashed)
        return hash_remaining(self.source, self.hasher, stop, self.update)


def video_encoding(path, stop, progress=None):
    with av.open(str(path) if isinstance(path, Path) else path) as video:
        if not video.streams.video:
            return None
        stream = video.streams.video[0]
        size = 0
        keyframes = []
        for packet in video.demux(stream):
            if stop.is_set():
                return
            size += packet.size
            if progress is not None:
                progress(size)
            if packet.is_keyframe:
                keyframes.append((packet.pts, packet.dts))
        duration = float(duration_ticks(video, stream) * stream.time_base)
        if stream.average_rate is None:
            raise InvalidMedia("Video has no frame rate")
        return (stream.name, float(stream.average_rate), size * 8 / duration), keyframes


@dataclass
class ScanFile:
    path: Path
    key: tuple
    cached: sqlite3.Row | None
    digest: bytes | None = None
    analysis: Future | None = None
    encoding: tuple | None = None
    keyframes: list | None = None
    new_sizes: dict = field(default_factory=dict)
    indexed: bool = False
    error: str | None = None
    no_video: bool = False
    media_id: int | None = None
    duplicate: "ScanFile | None" = None
    dimensions: tuple[int, int] | None = None

    @contextmanager
    def read_media(self):
        try:
            yield
        except MEDIA_ERRORS as error:
            self.error = str(error)


def matching_sources(path, roots):
    for depth, folder in enumerate(path.parents):
        if folder in roots and (depth == 0 or roots[folder]):
            yield folder


def in_sources(path, roots):
    return any(matching_sources(path, roots))


def media_entries(directory, stop, recursive, visited, report):
    directory = Path(directory)
    if stop.is_set() or directory in visited:
        return
    visited.add(directory)
    if report:
        report(directory)
    with os.scandir(directory) as entries:
        for i, entry in enumerate(entries):
            if stop.is_set():
                return
            if report and i and i % 128 == 0:
                report(directory)
            if entry.is_dir(follow_symlinks=False):
                if recursive:
                    yield from media_entries(entry.path, stop, recursive, visited, report)
                    if stop.is_set():
                        return
            elif os.path.splitext(entry.name)[1].lower() in MEDIA_EXTENSIONS and entry.is_file():
                yield directory, entry


def discover(directory, stop, recursive, visited=None, report=None):
    for folder, entry in media_entries(directory, stop, recursive, set() if visited is None else visited, report):
        yield folder / entry.name, entry.stat()


def discover_listing(roots, stop, progress=None, workers=1):
    """Group the scan worker's reply by folder and send only the metadata used for planning."""
    independent = [root for root in roots if not any(roots.get(parent) for parent in root.parents)]
    positions = {}
    lock = Lock()

    def scan_root(root):
        listing = {}
        visited = set()
        count = 0

        def report(directory):
            with lock:
                positions[root] = len(visited), count
                progress(directory, sum(p[0] for p in positions.values()), sum(p[1] for p in positions.values()))

        for directory, entry in media_entries(root, stop, roots[root], visited, report if progress else None):
            stat = entry.stat()
            listing.setdefault(directory, []).append((entry.name, stat.st_size, stat.st_mtime_ns))
            count += 1
        for folder in visited:
            listing.setdefault(folder, [])
        if progress:
            report(root)
        return listing

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return {folder: files for listing in pool.map(scan_root, independent) for folder, files in listing.items()}


def discover_sources(roots, stop, progress=None):
    paths = {}
    visited = set()
    def report(directory):
        progress(directory, len(visited), len(paths))
    # A recursive parent covers even a directly configured, nonrecursive child.
    for root, recursive in sorted(roots.items(), key=lambda item: not item[1]):
        for path, stat in discover(root, stop, recursive, visited, report if progress else None):
            if stop.is_set():
                return paths
            paths[path] = stat
    return paths


@dataclass(frozen=True)
class Target:
    media: int
    path: Path
    seconds: float
    video: bool
    extra: object = None
    size: tuple | None = None


class Detections:
    """Pending jobs retain only references. SQLite stays on the indexer thread."""

    def __init__(self, catalog, queues, *, reset_skin_media=True, retry_missing=False):
        self.catalog = catalog
        self.queues = queues
        self.completed = {}
        self.skipped = []
        self.write_seconds = 0.0
        self.replaced_skin = set()
        self.reset_skin_media = reset_skin_media
        self.retry_missing = retry_missing

    def enqueue(self, media, file, video):
        catalog = self.catalog
        added = False
        for name, queue in self.queues.items():
            if self.retry_missing:
                # Videos without saved frames reach this queue after sampling.
                extra = catalog.overlay_keys if name == "overlays" else None
                pending = ((seconds, extra) for seconds, in catalog.db.execute(
                    "SELECT DISTINCT seconds FROM video_samples WHERE media=?", (media,)))
            elif name == "faces":
                pending = catalog.pending_faces(media)
            elif name == "hair":
                pending = catalog.pending_hair(media, video)
            elif name == "skin_tones":
                pending = catalog.pending_skin_tones(media, video)
            elif name == "censorships":
                pending = catalog.pending_censorships(media, video)
            elif name == "overlays":
                pending = catalog.pending_overlays(media, video)
            elif name == "depth":
                pending = [(0, None)] if not video and not catalog.depth_cached(media) else []
            elif name == "audio":
                pending = [(0, None)] if video and not catalog.audio_cached(media) else []
            elif name == "segments" or (name == "objects" and catalog.scan_labels):
                model = catalog.segment_model if name == "segments" else catalog.object_model
                cutoff = .35 if name == "segments" else catalog.label_confidence
                pending = catalog.pending_objects(media, video, model, cutoff)
            else:
                poses = name == "poses"
                model = catalog.pose_model if poses else catalog.object_model
                table = "pose_frames" if poses else "object_runs"
                pending = catalog.db.execute(
                    f"""WITH frames AS (
                        SELECT seconds FROM video_samples WHERE media=? AND ?
                        UNION SELECT 0 WHERE NOT ?)
                    SELECT seconds,NULL FROM frames EXCEPT
                    SELECT seconds,NULL FROM {table} WHERE media=? AND (? OR model=?)
                    ORDER BY seconds""",
                    (media, video, video, media, catalog.missing_only, model),
                )
            for seconds, extra in pending:
                # A clip can change resolution between segments. Fresh YOLO
                # detections use that segment's source geometry, as before.
                size = file.new_sizes.get(seconds) if name in {"objects", "poses", "skin_tones", "hair"} else None
                target = Target(media, file.path, seconds, video, extra, size)
                added |= queue.enqueue((media, seconds), target)
        return added

    def submit(self, queue, items):
        catalog = self.catalog
        tasks = catalog.tasks
        name = queue.processor
        def submit_single(operation, *args):
            def run():
                try:
                    return operation(*args)
                except MEDIA_ERRORS as error:
                    return InvalidMedia(str(error))
            return queue.pool.submit(run)
        if name == "depth":
            return submit_single(tasks.depth, items[0].path)
        if name == "audio":
            return submit_single(tasks.audio, items[0].path, catalog.audio_prompts)
        inputs = []
        for item in items:
            blob = None
            if item.video:
                blob, = catalog.db.execute(
                    "SELECT image FROM video_frames WHERE media=? AND seconds=?",
                    (item.media, item.seconds),
                ).fetchone()
            inputs.append((item.path, blob, item.extra))
        if name == "censorships":
            return submit_single(tasks.censorships, items[0].path, inputs[0][1], catalog.censorship_model)
        if name == "overlays":
            return submit_single(tasks.overlays, *inputs[0])
        if name == "hair":
            return submit_single(tasks.hair, *inputs[0][:2])
        if name == "skin_tones":
            return submit_single(tasks.skin_tones, *inputs[0][:2], catalog.sampling)
        model = catalog.pose_model if name == "poses" else catalog.object_model
        if name == "segments":
            model = catalog.segment_model
        return queue.pool.submit(tasks.detect, name, inputs, model, catalog.face_confidence)

    def apply(self, name, items, results):
        catalog = self.catalog
        db = catalog.db
        if isinstance(results, InvalidMedia):
            self.skipped.append((name, items[0], str(results)))
            return
        if name == "audio":
            db.execute(
                "INSERT OR REPLACE INTO audio_runs VALUES(?,?,?)",
                (items[0].media, json.dumps(catalog.audio_prompts), json.dumps(results)),
            )
        elif name == "depth":
            db.execute("INSERT OR REPLACE INTO depth_profiles VALUES(?,?,?,?)",
                       (items[0].media, DEPTH_MODEL, PROFILE_VERSION, results.tobytes()))
        elif name == "censorships":
            key = items[0].media, catalog.censorship_model, items[0].seconds
            scores = {label: score for label, (score, _) in results.items()}
            db.execute("INSERT OR REPLACE INTO censorship_runs VALUES(?,?,?,?,2)", (*key, json.dumps(scores)))
            db.executemany("INSERT INTO censorship_previews VALUES(?,?,?,?,?)",
                           ((*key, label, thumb) for label, (_, thumb) in results.items()))
        elif name == "overlays":
            db.executemany(
                "INSERT OR REPLACE INTO overlay_runs VALUES(?,?,?,?,?,?,?,?)",
                ((items[0].media, items[0].seconds, key, *hit) for key, hit in results),
            )
        elif name == "hair":
            catalog.save_hair(items[0], *results)
        elif name == "skin_tones":
            item, = items
            # Replace a file on the first completed frame. Later frames belong
            # to this run only, even if the video sampling interval changed.
            if self.reset_skin_media and not catalog.missing_only and item.media not in self.replaced_skin:
                db.execute("DELETE FROM skin_frames WHERE media=?", (item.media,))
                self.replaced_skin.add(item.media)
            catalog.save_skin_tones(item, *results)
        else:
            successful = []
            for item, result in zip(items, results, strict=True):
                if isinstance(result, InvalidMedia):
                    self.skipped.append((name, item, str(result)))
                    continue
                successful.append(item)
                (h, w), values = result
                media, seconds = item.media, item.seconds
                if item.size is None:
                    width, height = db.execute(
                        "SELECT width,height FROM media WHERE id=?", (media,)
                    ).fetchone()
                else:
                    width, height = item.size
                scale = width / w, height / h
                if name == "faces":
                    catalog.save_faces(media, seconds, scale, values)
                elif name == "poses":
                    catalog.save_poses(media, seconds, catalog.pose_model, scale, values)
                else:
                    model = catalog.segment_model if name == "segments" else catalog.object_model
                    catalog.save_objects(media, seconds, model, scale, values)
                    if name == "objects" and catalog.scan_labels:
                        db.execute("INSERT OR REPLACE INTO label_scan_thresholds VALUES(?,?,?,?)",
                                   (media, model, seconds, min(.35, catalog.label_confidence)))
            items = successful
        self.completed.update((item.path, item.media) for item in items)

    def pump(self):
        started = perf_counter()
        with self.catalog.db:
            for queue in self.queues.values():
                queue.pump(self.submit, self.apply, self.catalog.tasks.cancel)
        self.write_seconds += perf_counter() - started

    def busy(self):
        return any(q.active or q.waiting for q in self.queues.values())

    def close(self):
        for queue in self.queues.values():
            queue.close()


class CatalogView:
    def __init__(self, database):
        self.db = sqlite3.connect(database.absolute().as_uri() + "?mode=ro", uri=True)
        self.db.row_factory = sqlite3.Row
        self.prepare_view()

    def prepare_view(self):
        self.db.create_function(
            "face_confidence", 0, lambda: float(np.float32(self.face_confidence)),
            deterministic=True,
        )
        self.db.execute("CREATE TEMP TABLE scope(path TEXT PRIMARY KEY)")
        # Keep SQLite's outer loop on the batch, which may contain only a few paths.
        self.db.execute("""CREATE TEMP VIEW visible AS
            SELECT DISTINCT media FROM scope CROSS JOIN files USING(path)""")
        self.db.execute("""CREATE TEMP VIEW active_frames AS
            SELECT id AS media,0 AS seconds FROM visible CROSS JOIN media ON visible.media=media.id
            WHERE kind='Image'
            UNION SELECT media,seconds FROM visible CROSS JOIN video_samples USING(media)""")

    def set_folder_scope(self, scope):
        # SQLite views cannot bind parameters. Let SQLite quote the bound literals.
        pieces = scope.predicate.split("?")
        predicate = pieces[0] + "".join(
            self.db.execute("SELECT quote(?)", (value,)).fetchone()[0] + piece
            for value, piece in zip(scope.parameters, pieces[1:], strict=True)
        )
        with self.db:
            self.db.execute("DROP TABLE scope")
            self.db.execute("CREATE TEMP VIEW scope AS SELECT path FROM files WHERE " + predicate)

    def set_scope(self, paths):
        with self.db:
            self.db.execute("DELETE FROM scope")
            self.db.executemany(
                "INSERT INTO scope VALUES(?)", ((str(p),) for p in paths)
            )


class Catalog(CatalogView):
    """Owned by one worker thread. Each face result commits with its frame marker."""


    def media_result(self, job, stop, path, stage):
        if self.index_watch is None:
            return scan_result(job, stop)
        self.index_watch.enter(path, stage)
        return scan_result(job, stop, self.index_watch.observe)

    def __init__(self, data=DATA, *, in_memory=False):
        if not in_memory:
            data.mkdir(parents=True, exist_ok=True)
        self.data = data
        self.index_watch = None
        self.tasks = ScanTasks(data)
        self.feature_seconds = 0.0
        self.frame_quality = DEFAULT_FRAME_QUALITY
        self.processors = {"faces", "objects"}
        self.missing_only = False
        self.label_confidence = .35
        self.scan_labels = False
        self.sampling = Sampling()
        self.object_model = OBJECT_MODEL
        self.pose_model = POSE_MODEL
        self.face_confidence = DEFAULT_FACE_CONFIDENCE
        self.db = sqlite3.connect(":memory:" if in_memory else data / "library.sqlite3")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA + OBJECT_SCHEMA)
        if "shade" not in {row["name"] for row in self.db.execute("PRAGMA table_info(hair_samples)")}:
            self.db.create_function("hair_shade", 1, lambda rgb: nearest_shade(tuple(json.loads(rgb))))
            self.db.executescript("""
                BEGIN;
                ALTER TABLE hair_samples ADD COLUMN shade TEXT;
                UPDATE hair_samples SET shade=hair_shade(rgb);
                COMMIT;
            """)
        if "has_previews" not in {row["name"] for row in self.db.execute("PRAGMA table_info(censorship_runs)")}:
            self.db.execute("ALTER TABLE censorship_runs ADD COLUMN has_previews INTEGER NOT NULL DEFAULT 0")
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
        from .search_index import install
        install(self.db)
        self.prepare_view()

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
            """INSERT INTO face_runs VALUES(?,?,?) ON CONFLICT(media,seconds) DO UPDATE
               SET threshold=min(threshold, excluded.threshold)""",
            (media, seconds, self.face_confidence),
        )

    def limit_to_missing_detections(self, request):
        """Remove displayed media with an actual match before planning a retry."""
        detector = request.queue_key
        source = "active_frames"
        params = ()
        if detector == "faces":
            matches = "JOIN faces USING(media,seconds) WHERE score > face_confidence()"
        elif detector == "hair":
            matches = "JOIN hair_samples USING(media,seconds)"
        elif detector == "skin_tones":
            matches = """JOIN skin_frames USING(media,seconds) JOIN json_each(samples) AS rgb
                         LEFT JOIN skin_faces sf ON sf.media=skin_frames.media AND sf.seconds=skin_frames.seconds
                             AND sf.ordinal=rgb.key
                         WHERE rgb.value IS NOT NULL AND (?=0 OR sf.score>=?)"""
            params = (request.match_threshold, request.match_threshold)
        elif detector in ("objects", "segments"):
            matches = "JOIN objects USING(media,seconds) WHERE model=? AND score>?"
            params = (self.object_model, self.label_confidence) if detector == "objects" else (self.segment_model, 0)
        elif detector == "poses":
            matches = "JOIN pose_frames USING(media,seconds) WHERE model=? AND json_array_length(people)>0"
            params = (self.pose_model,)
        elif detector == "censorships":
            matches = "JOIN censorship_runs USING(media,seconds) JOIN json_each(scores) WHERE model=? AND value>=?"
            params = (self.censorship_model, request.match_threshold)
        elif detector == "overlays":
            matches = "JOIN overlay_runs USING(media,seconds) WHERE template IN (SELECT value FROM json_each(?)) AND score>=?"
            params = (json.dumps(sorted(self.overlay_keys)), request.match_threshold)
        elif detector == "audio":
            source = "visible"
            matches = "JOIN audio_runs USING(media) JOIN json_each(scores) WHERE prompts=? AND value>=?"
            params = (json.dumps(self.audio_prompts), request.match_threshold)
        elif detector == "depth":
            source = "visible"
            matches = "JOIN depth_profiles USING(media) WHERE model=? AND version=?"
            params = (DEPTH_MODEL, PROFILE_VERSION)
        with self.db:
            self.db.execute(f"""WITH matched AS MATERIALIZED (
                SELECT DISTINCT {source}.media FROM {source} {matches})
                DELETE FROM scope WHERE path IN (
                    SELECT path FROM matched JOIN files ON files.media=matched.media)""", params)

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

    def pending_hair(self, media, video):
        return self.db.execute(
            """WITH frames AS (SELECT seconds FROM video_samples WHERE media=? AND ?
                UNION SELECT 0 WHERE NOT ?)
            SELECT seconds,NULL FROM frames EXCEPT SELECT seconds,NULL FROM hair_frames
            WHERE media=? AND ? ORDER BY seconds""", (media, video, video, media, self.missing_only))

    def save_hair(self, item, shape, samples):
        h, w = shape
        width, height = item.size or self.db.execute(
            "SELECT width,height FROM media WHERE id=?", (item.media,)
        ).fetchone()
        self.db.execute("INSERT OR REPLACE INTO hair_frames VALUES(?,?)", (item.media, item.seconds))
        for ordinal, sample in enumerate(samples):
            x, y, bw, bh = sample.box
            frame_box = (x * width / w, y * height / h, bw * width / w, bh * height / h)
            self.db.execute("INSERT INTO hair_samples VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            (item.media, item.seconds, ordinal, json.dumps(sample.box), json.dumps(frame_box),
                             sample.score, json.dumps(sample.rgb), sample.mask, sample.count, sample.preview, sample.shade))

    def pending_skin_tones(self, media, video):
        if self.missing_only:
            return self.db.execute(
                """WITH frames AS (SELECT seconds FROM video_samples WHERE media=? AND ?
                    UNION SELECT 0 WHERE NOT ?)
                SELECT seconds,NULL FROM frames EXCEPT SELECT seconds,NULL FROM skin_runs
                WHERE media=? AND version=? AND confidence=? AND minimum=?""",
                (media, video, video, media, SAMPLE_VERSION, self.sampling.confidence, self.sampling.minimum),
            )
        if not video:
            return [(0, None)]
        return self.db.execute(
            "SELECT seconds,NULL FROM video_samples WHERE media=? ORDER BY seconds", (media,)
        )

    def save_skin_tones(self, item, shape, samples):
        media, seconds = item.media, item.seconds
        h, w = shape
        width, height = item.size or self.db.execute(
            "SELECT width,height FROM media WHERE id=?", (media,)
        ).fetchone()
        self.db.execute(
            "INSERT OR REPLACE INTO skin_frames VALUES(?,?,?)",
            (media, seconds, json.dumps([sample.rgb for sample in samples])),
        )
        self.db.execute(
            "INSERT INTO skin_runs VALUES(?,?,?,?,?)",
            (media, seconds, SAMPLE_VERSION, self.sampling.confidence, self.sampling.minimum),
        )
        for ordinal, sample in enumerate(samples):
            x, y, bw, bh = sample.box
            frame_box = (x * width / w, y * height / h, bw * width / w, bh * height / h)
            self.db.execute(
                "INSERT INTO skin_faces VALUES(?,?,?,?,?,?,?,?,?,?)",
                (media, seconds, ordinal, json.dumps(sample.box), json.dumps(frame_box),
                 sample.score, sample.mask, sample.count, sample.reason, sample.portrait),
            )

    def analyze_image(self, media, preview, pool, stop):
        image, size, vector = preview
        self.update_preview(media, image, size, 0, vector)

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

    def analyze_video(self, media, file, count, stop, pool):
        self.db.execute("DELETE FROM video_samples WHERE media=?", (media,))
        vectors = []
        job = file.analysis
        for indices in batched(range(count), 4):
            samples = self.media_result(job, stop, file.path, "Sampling video")
            if stop.is_set():
                return False
            if indices[-1] + 1 < count:
                job = pool.submit(self.tasks.next_samples, file.path)
            if self.index_watch is not None:
                self.index_watch.enter(file.path, "Writing catalog", worker=False)
            segments = []
            for index, (frame_size, seconds, blob, duration) in zip(indices, samples, strict=True):
                file.dimensions = frame_size
                cached = self.db.execute(
                    "SELECT features FROM video_frames WHERE media=? AND seconds=?",
                    (media, seconds),
                ).fetchone()
                if cached:
                    vector = np.frombuffer(cached[0], "f")
                else:
                    file.new_sizes[seconds] = frame_size
                    started = perf_counter()
                    with open_image(BytesIO(blob)) as saved:
                        vector = features(saved)
                    self.feature_seconds += perf_counter() - started
                    self.db.execute(
                        "INSERT INTO video_frames VALUES(?,?,?,?)",
                        (media, seconds, blob, vector.tobytes()),
                    )
                segments.append((media, index, seconds))
                vectors.append(vector)
                if index == count // 2:
                    preview_time = seconds
                    size = frame_size
            self.db.executemany("INSERT INTO video_samples VALUES(?,?,?)", segments)
        if stop.is_set():
            return False
        (blob,) = self.db.execute(
            "SELECT image FROM video_frames WHERE media=? AND seconds=?",
            (media, preview_time),
        ).fetchone()
        with open_image(BytesIO(blob)) as preview:
            self.update_preview(
                media, preview, size, duration, np.mean(vectors, axis=0)
            )
        return True

    def relabel(self, media, path, kind, model=OBJECT_MODEL, poses=False):
        with self.db:
            detect = self.models.poses if poses else self.models.objects
            save = self.save_poses if poses else self.save_objects
            runs = "pose_frames" if poses else "object_runs"
            if kind == "Image":
                if self.labeled(media, False, model, False, poses):
                    return False
                return save(media, 0, model, (1, 1), detect(np.asarray(still_image(path)), model))
            changed = False
            rows = self.db.execute(
                f"""SELECT v.seconds,v.image,m.width,m.height FROM video_frames v
                JOIN media m ON m.id=v.media WHERE v.media=?
                AND v.seconds IN (SELECT seconds FROM video_samples WHERE media=v.media)
                AND NOT EXISTS (SELECT 1 FROM {runs} r
                  WHERE r.media=v.media AND r.model=? AND r.seconds=v.seconds)""",
                (media, model),
            )
            for seconds, blob, width, height in rows:
                with Image.open(BytesIO(blob)) as image:
                    scale = width / image.width, height / image.height
                    changed |= save(media, seconds, model, scale, detect(np.asarray(image), model))
            return changed

    def save_poses(self, media, seconds, model, scale, results):
        people = []
        sx, sy = scale
        for score, (x, y, w, h), points in results:
            people.append(dict(
                score=score, box=[x * sx, y * sy, w * sx, h * sy],
                points=(points * [sx, sy, 1]).tolist(),
            ))
        self.db.execute(
            "INSERT OR REPLACE INTO pose_frames VALUES(?,?,?,?)", (media, model, seconds, json.dumps(people))
        )
        return True

    def save_objects(self, media, seconds, model, scale, results):
        rows = []
        for label, score, box in results:
            if box is not None:
                x, y, w, h = box
                sx, sy = scale
                box = json.dumps([x * sx, y * sy, w * sx, h * sy])
            rows.append((media, seconds, label, score, box, model))
        self.db.execute("DELETE FROM objects WHERE media=? AND model=? AND seconds=?", (media, model, seconds))
        self.db.executemany("INSERT INTO objects VALUES(?,?,?,?,?,?)", rows)
        self.db.execute(
            "INSERT OR REPLACE INTO object_runs VALUES(?,?,?)", (media, model, seconds)
        )
        return True

    def prefetch(self, paths, pool, stop):
        files = []
        stats = {path: pool.submit(self.tasks.stat, path) for path in paths}
        for path in paths:
            stat = self.media_result(stats[path], stop, path, "Reading file info")
            if stop.is_set():
                break
            key = (str(path), stat.st_size, stat.st_mtime_ns)
            cached = self.db.execute(
                """SELECT f.media,m.width,m.height FROM files f JOIN media m ON m.id=f.media
                   WHERE f.path=? AND f.size=? AND f.modified=?""", key
            ).fetchone()
            file = ScanFile(path, key, cached)
            if not cached:
                # An alias or copy can reuse its stored encoding after its digest is verified.
                possible_copy = path.suffix.lower() in VIDEOS and self.db.execute(
                    "SELECT 1 FROM files WHERE size=? AND modified=? LIMIT 1", key[1:]
                ).fetchone() is not None
                file.analysis = pool.submit(self.tasks.digest, path, possible_copy)
            files.append(file)
        return files

    def prepared(self, files, pool, stop, frame_count):
        scheduled = {}
        ready = []
        for file in files:
            if stop.is_set():
                return
            # Schedule the next preview as soon as its digest is ready. Meanwhile,
            # commit earlier finished work without waiting on a slow digest.
            if ready and file.analysis is not None and not file.analysis.done():
                if self.index_watch is not None:
                    self.index_watch.enter(file.path, "Hashing media")
                while ready and not file.analysis.done():
                    if stop.is_set():
                        return
                    preview = ready[0].analysis
                    if preview is None or preview.done():
                        yield ready.pop(0)
                        if self.index_watch is not None:
                            self.index_watch.enter(file.path, "Hashing media")
                    else:
                        if self.index_watch is not None:
                            self.index_watch.observe()
                        wait((preview, file.analysis), timeout=.04, return_when=FIRST_COMPLETED)
            with file.read_media():
                self.prepare_file(file, pool, stop, frame_count, scheduled)
            ready.append(file)
        yield from ready

    def prepare_file(self, file, pool, stop, frame_count, scheduled):
        known = file.cached
        if not known:
            result = self.media_result(file.analysis, stop, file.path, "Hashing media")
            if stop.is_set():
                return
            if result is None:
                file.no_video = True
                return
            file.digest, file.encoding, file.keyframes = result
            file.analysis = None
            known = self.db.execute(
                "SELECT id FROM media WHERE digest=?", (file.digest,)
            ).fetchone()
        identity = known[0] if known else file.digest
        if known:
            file.media_id = known[0]
        if identity in scheduled:
            file.encoding = None
            file.duplicate = scheduled[identity]
            return
        scheduled[identity] = file
        if file.path.suffix.lower() in VIDEOS:
            sample = True
            need_encoding = file.encoding is None
            if known:
                media = known[0]
                count, encoded, positions = self.db.execute(
                    """SELECT (SELECT count(*) FROM video_samples WHERE media=?),
                    EXISTS(SELECT 1 FROM video_encoding WHERE media=?),
                    (SELECT positions FROM video_keyframes WHERE media=?)""",
                    (media, media, media),
                ).fetchone()
                sample = count != frame_count
                if encoded and (not sample or positions is not None):
                    need_encoding = False
                    file.encoding = None
                    if sample:
                        file.keyframes = json.loads(positions)
            if need_encoding:
                result = self.media_result(pool.submit(self.tasks.encoding, file.path), stop, file.path, "Reading video")
                if stop.is_set():
                    return
                if result is None:
                    file.no_video = True
                    return
                file.encoding, file.keyframes = result
            if sample:
                file.analysis = pool.submit(
                    self.tasks.sample, file.path, frame_count, file.keyframes, self.frame_quality
                )
        elif not known:
            need_pixels = bool(self.processors & {"depth", "objects", "faces", "poses", "skin_tones", "hair"})
            file.analysis = pool.submit(self.tasks.preview, file.path, need_pixels)

    def index(self, file, frame_count, stop, detections, pool):
        if file.duplicate is not None:
            file.error = file.duplicate.error
        if not file.error and not file.no_video:
            with file.read_media():
                return self.index_prepared(file, frame_count, stop, detections, pool)
        with self.db:
            self.db.execute("DELETE FROM files WHERE path=?", (str(file.path),))
        return False

    def index_prepared(self, file, frame_count, stop, detections, pool):
        path = file.path
        # Earlier files in this batch may have committed the same digest.
        known = file.cached or self.db.execute(
            "SELECT id,width,height FROM media WHERE digest=?", (file.digest,)
        ).fetchone()
        if known and known["width"] is not None and known["height"] is not None:
            file.dimensions = known["width"], known["height"]
        video = path.suffix.lower() in VIDEOS
        if not video and not known:
            analysis = self.media_result(file.analysis, stop, file.path, "Reading image")
        if stop.is_set():
            return False
        if self.index_watch is not None:
            self.index_watch.enter(file.path, "Writing catalog", worker=False)
        with self.db:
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
                if changed and not self.analyze_video(media, file, frame_count, stop, pool):
                    self.db.rollback()
                    return False
                if file.encoding is not None:
                    self.db.execute(
                        "INSERT OR REPLACE INTO video_encoding VALUES(?,?,?,?)", (media, *file.encoding)
                    )
                    self.db.execute(
                        "INSERT OR REPLACE INTO video_keyframes VALUES(?,?)",
                        (media, json.dumps(file.keyframes)),
                    )
                    changed = True
            elif not known:
                file.dimensions = analysis[1]
                self.analyze_image(media, analysis, pool, stop)
            if not file.cached:
                self.db.execute(
                    "INSERT OR REPLACE INTO files VALUES(?,?,?,?)", (*file.key, media)
                )
        file.media_id = media
        file.indexed = bool(changed)
        if not stop.is_set():
            changed |= detections.enqueue(media, file, video)
        return changed

    def pending_censorships(self, media, video):
        return self.db.execute(
            """WITH frames AS (
                SELECT seconds FROM video_samples WHERE media=? AND ?
                UNION SELECT 0 WHERE NOT ?)
            SELECT seconds,NULL FROM frames EXCEPT
            SELECT seconds,NULL FROM censorship_runs r WHERE media=? AND model=?
                AND (has_previews>=2 OR (has_previews=1 AND scores='{}'))""",
            (media, video, video, media, self.censorship_model),
        )

    def depth_cached(self, media):
        return self.db.execute(
            "SELECT 1 FROM depth_profiles WHERE media=? AND model=? AND version=?",
            (media, DEPTH_MODEL, PROFILE_VERSION),
        ).fetchone() is not None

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

    def pending_objects(self, media, video, model, cutoff):
        return self.db.execute(
            """WITH frames AS (SELECT seconds FROM video_samples WHERE media=? AND ?
                UNION SELECT 0 WHERE NOT ?)
            SELECT seconds,NULL FROM frames EXCEPT SELECT seconds,NULL FROM object_runs
            LEFT JOIN label_scan_thresholds USING(media,model,seconds)
            WHERE media=? AND model=? AND coalesce(threshold,0.35)<=?""",
            (media, video, video, media, model, cutoff),
        )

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

    def purge_folders(self, roots):
        from .cache import TABLES

        db = self.db
        paths = [(name,) for (name,) in db.execute("SELECT path FROM files")
                 if roots.intersection(Path(name).parents)]
        with db:
            dimensions = [(name,) for (name,) in db.execute("SELECT path FROM source_dimensions")
                          if roots.intersection(Path(name).parents)]
            db.executemany("DELETE FROM source_dimensions WHERE path=?", dimensions)
            db.execute("CREATE TEMP TABLE purge_paths(path TEXT PRIMARY KEY)")
            db.executemany("INSERT INTO purge_paths VALUES(?)", paths)
            db.execute("CREATE TEMP TABLE purge_media(id INTEGER PRIMARY KEY)")
            db.execute("INSERT INTO purge_media SELECT DISTINCT media FROM files WHERE path IN purge_paths")
            db.execute("DELETE FROM files WHERE path IN purge_paths")
            db.execute("DELETE FROM purge_media WHERE id IN (SELECT media FROM files)")
            db.execute("CREATE TEMP TABLE purge_people AS SELECT DISTINCT person FROM faces WHERE media IN purge_media")
            for tables in TABLES.values():
                for table in tables:
                    db.execute(f"DELETE FROM {table} WHERE media IN purge_media")
            db.execute("DELETE FROM media WHERE id IN purge_media")
            db.execute("DELETE FROM people WHERE id IN purge_people AND NOT EXISTS "
                       "(SELECT 1 FROM faces WHERE person=people.id)")
            for table in ("purge_people", "purge_media", "purge_paths"):
                db.execute(f"DROP TABLE {table}")

    def dimensions(self, paths, pool, stop, threads):
        probes = {}

        def completed():
            ready, _ = wait(probes, timeout=0.04, return_when=FIRST_COMPLETED)
            for future in ready:
                file = probes.pop(future)
                with file.read_media():
                    size = future.result()
                if file.error:
                    yield file.path, None, file.error
                else:
                    self.db.execute("INSERT OR REPLACE INTO source_dimensions VALUES(?,?,?,?,?)",
                                    (*file.key, *(size if size is not None else (None, None))))
                    yield file.path, size, None

        for batch in batched(paths.items(), 128):
            keys = [(str(path), stat.st_size, stat.st_mtime_ns) for path, stat in batch]
            values = ",".join(["(?,?,?)"] * len(keys))
            sizes = {name: (width, height) for name, width, height in self.db.execute(
                f"""WITH requested(path,size,modified) AS (VALUES {values})
                SELECT r.path, CASE WHEN s.path IS NULL THEN m.width ELSE s.width END,
                               CASE WHEN s.path IS NULL THEN m.height ELSE s.height END
                FROM requested r LEFT JOIN source_dimensions s USING(path,size,modified)
                LEFT JOIN files f ON s.path IS NULL AND
                    (f.path,f.size,f.modified)=(r.path,r.size,r.modified)
                LEFT JOIN media m ON m.id=f.media WHERE s.path IS NOT NULL OR m.id IS NOT NULL""",
                tuple(chain.from_iterable(keys)),
            )}
            with self.db:
                for (path, _), key in zip(batch, keys):
                    if stop.is_set():
                        return
                    if key[0] in sizes:
                        size = sizes[key[0]]
                        yield path, size if size[0] is not None else None, None
                        continue
                    while len(probes) >= threads:
                        if stop.is_set():
                            return
                        yield from completed()
                    probes[pool.submit(self.tasks.dimensions, path)] = ScanFile(path, key, None)
        with self.db:
            while probes and not stop.is_set():
                yield from completed()

    def plan(self, paths, stop, frame_count, progress=None):
        """Separate cache hits before starting any model work."""
        cached, pending = [], []
        next_report = 0
        total = len(paths)
        for done, (path, stat) in enumerate(paths.items()):
            if stop.is_set():
                break
            if progress and perf_counter() >= next_report:
                progress(done, total)
                next_report = perf_counter() + 0.25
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
                and ("censorships" not in self.processors or not any(
                    self.pending_censorships(hit["media"], path.suffix.lower() in VIDEOS)
                ))
                and ("overlays" not in self.processors or not any(
                    self.pending_overlays(hit["media"], path.suffix.lower() in VIDEOS)
                ))
                and ("depth" not in self.processors or path.suffix.lower() in VIDEOS
                     or self.depth_cached(hit["media"]))
                and ("audio" not in self.processors or path.suffix.lower() in IMAGES
                     or self.audio_cached(hit["media"]))
                and ("faces" not in self.processors or not self.pending_faces(hit["media"]))
                and ("hair" not in self.processors or not any(
                    self.pending_hair(hit["media"], path.suffix.lower() in VIDEOS)))
                and ("skin_tones" not in self.processors or not any(
                    self.pending_skin_tones(hit["media"], path.suffix.lower() in VIDEOS)))
                and ("segments" not in self.processors or not any(self.pending_objects(
                    hit["media"], path.suffix.lower() in VIDEOS, self.segment_model, .35)))
                and ("poses" not in self.processors or self.labeled(
                    hit["media"], path.suffix.lower() in VIDEOS, self.pose_model, self.missing_only, poses=True
                ))
                and (
                    "objects" not in self.processors
                    or (not any(self.pending_objects(hit["media"], path.suffix.lower() in VIDEOS,
                                                     self.object_model, self.label_confidence))
                        if self.scan_labels else self.labeled(
                            hit["media"], path.suffix.lower() in VIDEOS, self.object_model, self.missing_only))
                )
            ):
                cached.append(path)
            else:
                pending.append(path)
        if not stop.is_set():
            pending.sort()
            if progress:
                progress(total, total)
        return cached, pending

    def scan(self, roots, progress, stop, frame_count=1):
        self.tasks.stop = stop
        self.tasks.frames.clear()
        self.tasks.frame_bytes = 0
        paths = discover_sources(dict.fromkeys(roots, True), stop)
        cached, pending = self.plan(paths, stop, frame_count)
        total = len(cached) + len(pending)
        if cached:
            progress(len(cached), total, 0)
        new = 0
        if pending and self.processors & {"objects", "poses", "faces", "skin_tones", "hair"}:
            self.tasks._models = self.models
        detections = Detections(self, {name: QueueJob(name) for name in self.processors})
        pool = ThreadPoolExecutor(max_workers=1)
        for processed, path in enumerate(pending, len(cached) + 1):
            if stop.is_set():
                break
            files = self.prefetch([path], pool, stop)
            files = list(self.prepared(files, pool, stop, frame_count))
            if stop.is_set():
                break
            new += self.index(files[0], frame_count, stop, detections, pool)
            detections.pump()
            if stop.is_set():
                break
            if not files[0].error and not files[0].no_video:
                cached.append(path)
            progress(processed, total, new)
        pool.shutdown(wait=False, cancel_futures=True)
        while detections.busy() and not stop.is_set():
            active = [q.active[0][1] for q in detections.queues.values() if q.active]
            wait(active, timeout=0.04, return_when=FIRST_COMPLETED)
            detections.pump()
        detections.close()
        self.set_scope(cached)
        return new
