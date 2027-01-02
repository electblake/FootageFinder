import json
from bisect import bisect_right
from collections import ChainMap, Counter, defaultdict, deque
from colorsys import rgb_to_hsv
from dataclasses import dataclass, field, replace
from itertools import islice
from os.path import dirname
from pathlib import Path
from time import monotonic

import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import cdist

from .search_expression import parse
from .depth import DEFAULT_DEPTH_DISTANCE, MODEL as DEPTH_MODEL, PROFILE_VERSION, DepthTree
from .quality import QualityFilter, video_keys
from .skin_tones import filter_skin_options, match_color, overlap

NO_IDENTITY = -1

WEIGHTS = {
    "RGB": 2.0,
    "HSV": 1.5,
    "Spatial color": 1.0,
    "Texture": 0.5,
    "Brightness": 0.8,
    "Aspect ratio": 0.25,
}
DISPLAY_CLUSTERS = "Visual cluster (display)"
SORTS = ["Default", "Name", "Newest", "Largest", "Hue", "Brightness", "Visual clusters", DISPLAY_CLUSTERS]


@dataclass
class Query:
    text: str = ""
    kind: str = "All media"
    order: str = "Default"
    weights: tuple = tuple(WEIGHTS.values())
    eps: float = 0.25
    minimum: int = 3
    reference: int | None = None
    included_faces: tuple[int, ...] = ()
    face: int | None = None
    threshold: float = 0.35
    included_labels: frozenset[str] = frozenset()
    excluded_labels: frozenset[str] = frozenset()
    label_model: str | None = None
    label_confidence: float = 0.35
    censorship_model: str | None = None
    censorship_confidence: float = 0.35
    included_censorships: frozenset[str] = frozenset()
    excluded_censorships: frozenset[str] = frozenset()
    segment_model: str | None = None
    included_segments: frozenset[str] = frozenset()
    excluded_segments: frozenset[str] = frozenset()
    included_colors: frozenset[str] = frozenset()
    excluded_colors: frozenset[str] = frozenset()
    excluded_faces: tuple[int, ...] = ()
    has_faces: bool | None = None
    isolated: bool = False
    reverse_match: bool = False
    orientation: str = "All"
    show_groups: bool = field(default=False, compare=False)
    included_groups: frozenset[str] = frozenset()
    excluded_groups: frozenset[str] = frozenset()
    group_names: tuple = ()
    quality: QualityFilter = field(default_factory=QualityFilter)
    included_subdirs: frozenset[Path] = frozenset()
    excluded_subdirs: frozenset[Path] = frozenset()
    included_audio: frozenset[int] | None = None
    excluded_audio: frozenset[int] = frozenset()
    included_overlays: frozenset[int] | None = None
    excluded_overlays: frozenset[int] = frozenset()
    included_poses: frozenset[str] = frozenset()
    excluded_poses: frozenset[str] = frozenset()
    pose_distance: float = 0.12
    show_poses: bool = field(default=False, compare=False)
    included_depth: frozenset[str] = frozenset()
    excluded_depth: frozenset[str] = frozenset()
    depth_distance: int = DEFAULT_DEPTH_DISTANCE
    show_depth: bool = field(default=False, compare=False)
    included_hair: frozenset[str] = frozenset()
    excluded_hair: frozenset[str] = frozenset()
    skin_threshold: float = 0.0
    included_skin_tones: frozenset[str] = frozenset()
    excluded_skin_tones: frozenset[str] = frozenset()
    min_duration: int | None = None
    max_duration: int | None = None
    min_depth: int = 0
    max_depth: int = -1
    source_roots: frozenset[Path] = frozenset()
    build_visual: bool = field(default=True, compare=False)
    work: object = field(default=None, compare=False, repr=False)

    def matches_subdirs(self, path):
        if not self.included_subdirs and not self.excluded_subdirs:
            return True
        parents = Path(path).parents
        return (
            not self.included_subdirs or not self.included_subdirs.isdisjoint(parents)
        ) and self.excluded_subdirs.isdisjoint(parents)


def tracked(items, work, phase):
    if work is None:
        yield from items
        return
    work.begin_phase(phase, len(items))
    for i, item in enumerate(items, 1):
        if work.stopped():
            return
        yield item
        work.done = i


def walk(matrix, work=None, neighbors=None):
    remaining = np.ones(len(matrix), dtype=bool)
    current = 0
    # Identical feature vectors have zero distance and retain their input order.
    duplicate = {}
    next_duplicate = np.full(len(matrix), -1, dtype=np.intp)
    for row in range(len(matrix)-1, -1, -1):
        vector = matrix[row].tobytes()
        next_duplicate[row] = duplicate.get(vector, -1)
        duplicate[vector] = row
    for visited in range(len(matrix)):
        if work is not None and work.stopped():
            return
        yield current
        remaining[current] = False
        if visited + 1 < len(matrix):
            same = next_duplicate[current]
            if same >= 0 and remaining[same]:
                current = same
                continue
            if neighbors is not None:
                nearby = neighbors[current]
                choices = nearby[(nearby >= 0) & remaining[nearby]]
            if neighbors is None or not len(choices):
                choices = np.flatnonzero(remaining)
            current = choices[np.linalg.norm(matrix[choices] - matrix[current], axis=1).argmin()]


def extend_radius_row(previous, added, size):
    width = (size + 7) // 8
    if previous.dtype == np.uint8:
        packed = np.zeros(width, dtype=np.uint8)
        packed[:len(previous)] = previous
    else:
        indices = np.concatenate((previous, added)).astype(np.int32)
        if indices.size * indices.itemsize < width:
            return indices
        packed = np.zeros(width, dtype=np.uint8)
        added = indices
    np.bitwise_or.at(packed, added // 8, (128 >> (added % 8)).astype(np.uint8))
    return packed


def squared_distances(rows, columns, row_norms, column_norms):
    distances = rows @ columns.T
    distances *= -2
    distances += column_norms
    distances += row_norms[:, None]
    return distances


class VisualNeighborCache:
    """Keep radius edges and nearest candidates for the current visual feature matrix."""

    def __init__(self):
        self.paths = ()
        self.radius = None
        self.walks = {}

    def update(self, matrix, paths, query):
        # Physical rows stay stable across inserts. DBSCAN still visits seeds and
        # the greedy walk still breaks ties in the catalog's current title order.
        positions = {path: i for i, path in enumerate(paths)}
        old = len(self.paths)
        if old and self.radius == query.eps and all(path in positions for path in self.paths):
            retained = [positions[path] for path in self.paths]
            if not np.array_equal(self.matrix, matrix[retained]):
                old = 0
        else:
            old = 0
        if old:
            retained_set = set(self.paths)
            order = retained + [i for i, path in enumerate(paths) if path not in retained_set]
        else:
            order = list(range(len(paths)))
        order = np.asarray(order, dtype=np.intp)
        n = len(order)
        work = query.work
        if old < n:
            arranged = matrix[order]
            points = np.asarray(arranged, dtype=np.float64)
            norms = np.einsum("ij,ij->i", points, points)
            radius = query.eps ** 2
            k = min(64, n)
            nearest = np.empty((n, k), dtype=np.int32)
            values = np.empty((n, k), dtype=np.float64)
            adjacency = self.adjacency.copy() if old else []
            counts = np.empty(n, dtype=np.intp)
            if old:
                counts[:old] = self.counts
            if work:
                work.begin_phase("Finding neighbors", n)
            for first, end, offset in ((0, old, old), (old, n, 0)):
                block = max(1, min(128, 2_000_000 // (n-offset)))
                for start in range(first, end, block):
                    if work and work.stopped():
                        return
                    stop = min(start + block, end)
                    distances = squared_distances(
                        points[start:stop], points[offset:], norms[start:stop], norms[offset:]
                    )
                    for row, distance in enumerate(distances, start):
                        inside = distance <= radius
                        if row >= old:
                            counts[row] = np.count_nonzero(inside)
                            adjacency.append(np.flatnonzero(inside).astype(np.int32)
                                             if counts[row] * 4 < (n+7)//8 else np.packbits(inside))
                        elif inside.any():
                            edges = np.flatnonzero(inside) + offset
                            adjacency[row] = extend_radius_row(adjacency[row], edges, n)
                            counts[row] += len(edges)
                    # Merge the old top-k with the new columns. No old pair's
                    # distance needs to be measured again.
                    if offset:
                        distances = np.concatenate((self.values[start:stop], distances), axis=1)
                    best = np.argpartition(distances, k-1, axis=1)[:, :k]
                    values[start:stop] = np.take_along_axis(distances, best, axis=1)
                    if offset:
                        width = self.nearest.shape[1]
                        previous = np.take_along_axis(self.nearest[start:stop], best.clip(max=width-1), axis=1)
                        nearest[start:stop] = np.where(best < width, previous, best - width + offset)
                    else:
                        nearest[start:stop] = best
                    if work:
                        work.done = stop
            # Publish only a complete update. Cancellation leaves the prior cache usable.
            self.paths = tuple(paths[i] for i in order)
            self.radius = query.eps
            self.matrix = arranged
            self.adjacency, self.counts = adjacency, counts
            self.nearest, self.values = nearest, values
            if not old:
                self.walks.clear()
        return order


def neighborhoods(matrix, query, cache=None, paths=None):
    cache = VisualNeighborCache() if cache is None else cache
    n = len(matrix)
    order = cache.update(matrix, range(n) if paths is None else paths, query)
    labels = np.full(n, -1, dtype=np.intp)
    work = query.work
    if order is None:
        return labels, None
    core = cache.counts >= query.minimum
    adjacency = cache.adjacency
    block = 128
    physical = np.argsort(order)
    cutoff = cache.values.max(axis=1, keepdims=True)
    nearest = np.where(cache.values >= cutoff - (1e-12 + 1e-5 * cutoff), -1, order[cache.nearest])
    nearest = np.sort(nearest[physical], axis=1)
    if work:
        work.begin_phase("Grouping neighbors", int(core.sum()))
    group = 0
    for seed in physical[core[physical]]:
        if labels[seed] != -1:
            continue
        labels[seed] = group
        pending = deque([seed])
        while pending:
            if work and work.stopped():
                return labels, nearest
            rows = [pending.popleft() for _ in range(min(block, len(pending)))]
            dense = [adjacency[i] for i in rows if adjacency[i].dtype == np.uint8]
            sparse = [adjacency[i] for i in rows if adjacency[i].dtype == np.int32]
            if dense:
                mask = np.zeros((n+7)//8, dtype=np.uint8)
                for bits in dense:
                    mask[:len(bits)] |= bits
                sparse.append(np.flatnonzero(np.unpackbits(mask, count=n)))
            for neighbors in sparse:
                new = neighbors[labels[neighbors] == -1]
                labels[new] = group
                pending.extend(new[core[new]])
            if work:
                work.done += len(rows)
        group += 1
    return labels[physical], nearest


def clusters(matrix, query, cache=None, paths=None):
    labels, nearest = neighborhoods(matrix, query, cache, paths)
    if query.work and query.work.stopped():
        return
    if query.work:
        query.work.begin_phase("Ordering clusters", len(matrix))
    groups = defaultdict(list)
    for i, label in enumerate(labels):
        groups[label].append(i)
    noise = groups.pop(-1, [])
    members = list(groups.values())
    centers = np.array([matrix[group].mean(axis=0) for group in members])
    local = np.full(len(matrix), -1, dtype=np.intp)
    walks = {}
    last = None
    for number, group in enumerate(walk(centers, query.work), 1):
        indices = members[group]
        key = tuple(paths[i] for i in indices) if cache is not None else ()
        if cache is not None and key in cache.walks:
            steps = cache.walks[key]
            if query.work:
                query.work.done += len(steps)
        else:
            local[indices] = np.arange(len(indices))
            near = nearest[indices]
            choices = np.where(near >= 0, local[near], -1)
            steps = []
            for i in walk(matrix[indices], query.work, choices):
                steps.append(i)
                if query.work:
                    query.work.done += 1
            local[indices] = -1
        if query.work is not None and query.work.stopped():
            return
        walks[key] = steps
        order = [indices[i] for i in steps]
        if last is not None and np.linalg.norm(
            last - matrix[order[-1]]
        ) < np.linalg.norm(last - matrix[order[0]]):
            order.reverse()
        for i in order:
            yield i, f"Cluster {number}"
        last = matrix[order[-1]]
    for i in noise:
        if query.work:
            query.work.done += 1
        yield i, "Ungrouped"
    if cache is not None:
        cache.walks = walks


DEFAULT_DISTANCE = 65


class VisualGroups:
    """Cluster the full scope once per set of weights and DBSCAN parameters."""

    def __init__(self, items, features, query, weights, cache):
        self.by_media = {}
        self.rank = {}
        self.entries = {}
        if not items:
            return
        matrix = np.array([features[item["media"]] for item in items]) * weights
        matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
        members = defaultdict(list)
        for row, caption in clusters(matrix, query, cache, [item["path"] for item in items]):
            members[caption].append(items[row])
        for caption, files in members.items():
            noise = caption == "Ungrouped"
            key = "ungrouped" if noise else str(min(item["media"] for item in files))
            self.entries[key] = {
                "default": caption,
                "count": len(files),
                "thumb": files[0]["thumb"],
            }
            for item in files:
                self.rank[item["path"]] = len(self.rank)
                self.by_media[str(item["media"])] = key

    @classmethod
    def from_saved(cls, saved, versions, by_path, *, partial=False):
        groups = cls.__new__(cls)
        groups.rank, groups.by_media, groups.entries = {}, {}, {}
        groups.partial = partial
        if saved is not None:
            old, rows, titles = saved
            for path, group in rows:
                if versions.get(path) == old[path]:
                    item = by_path[path]
                    groups.rank[path] = len(groups.rank)
                    groups.by_media[str(item["media"])] = group
                    if group not in groups.entries:
                        groups.entries[group] = dict(default=titles[group], count=0, thumb=item["thumb"])
                    groups.entries[group]["count"] += 1
        return groups

    partial = False

    def resolve(self, anchors):
        keys = {self.by_media[a] for a in anchors if a in self.by_media}
        keys.discard("ungrouped")
        if "ungrouped" in anchors and "ungrouped" in self.entries:
            keys.add("ungrouped")
        return keys

    def named(self, names):
        aliases = defaultdict(dict)
        for anchor, name in names:
            for key in self.resolve((anchor,)):
                aliases[key][anchor] = name
        return {
            key: dict(
                entry,
                aliases=aliases[key],
                title=" / ".join(dict.fromkeys(aliases[key].values()))
                or entry["default"],
            )
            for key, entry in self.entries.items()
        }


def saved_poses(media, model, seconds, people):
    for number, person in enumerate(json.loads(people), 1):
        key = f"{media}:{seconds}:{number}:{model}"
        x, y, w, h = person["box"]
        points = np.asarray(person["points"], dtype="f")
        points[:, :2] -= (x + w / 2, y + h / 2)
        points[:, :2] /= max(w, h)
        yield key, dict(media=media, model=model, seconds=seconds,
                                 number=number, points=points.tolist(), score=person["score"])


class Batch:
    def __init__(self, db, segment_models=(), restore_progress=None):
        self.restore_progress = restore_progress
        self.raw_faces = [
            dict(row)
            for row in self.saved_rows(db, "Reading saved faces", """
            SELECT faces.*, people.name FROM active_frames CROSS JOIN faces USING(media,seconds)
            LEFT JOIN people ON people.id=faces.person
            WHERE faces.score > face_confidence() ORDER BY faces.id""")
        ]
        self.items = []
        self.features = {}
        face_media = {face["media"] for face in self.raw_faces}
        sample_times = defaultdict(list)
        observations = defaultdict(list)
        for row in self.saved_rows(db, "Reading saved skin samples", """
                WITH samples AS (
                    SELECT media,seconds,j.key AS ordinal,j.value AS rgb
                    FROM active_frames CROSS JOIN skin_frames USING(media,seconds),
                         json_each(skin_frames.samples) j)
                SELECT media,seconds,ordinal,rgb,box,frame_box,score,mask,pixels,reason,portrait,
                       version,confidence,minimum
                FROM samples LEFT JOIN skin_runs USING(media,seconds)
                LEFT JOIN skin_faces USING(media,seconds,ordinal)
                ORDER BY media,seconds,ordinal"""):
            sample = dict(row)
            if sample["rgb"] is not None:
                sample["rgb"] = tuple(json.loads(sample["rgb"]))
            if sample["box"] is not None:
                sample["box"] = tuple(json.loads(sample["box"]))
                sample["frame_box"] = tuple(json.loads(sample["frame_box"]))
            observations[sample["media"]].append(sample)
        hair = defaultdict(list)
        for row in self.saved_rows(db, "Reading saved hair samples", """SELECT media,seconds,ordinal,box,frame_box,confidence,rgb,preview,mask,pixels,shade FROM active_frames
                                 CROSS JOIN hair_samples USING(media,seconds) ORDER BY media,seconds,ordinal"""):
            sample = dict(row)
            sample["rgb"] = tuple(json.loads(sample["rgb"]))
            sample["frame_box"] = tuple(json.loads(sample["frame_box"]))
            sample["box"] = tuple(json.loads(sample["box"]))
            hair[sample["media"]].append(sample)
        overlays = defaultdict(dict)
        # SQLite returns seconds from the row supplying the single MAX.
        for media, key, score, seconds in self.saved_rows(db, "Reading saved overlays", """
                SELECT media,template,max(score),seconds FROM active_frames
                CROSS JOIN overlay_runs USING(media,seconds) GROUP BY media,template"""):
            overlays[media][key] = score, seconds
        for media, seconds in self.saved_rows(db, "Reading saved video samples", """SELECT media,seconds FROM visible
                CROSS JOIN video_samples USING(media) ORDER BY media,segment"""):
            sample_times[media].append(seconds)
        if restore_progress:
            restore_progress("Loading saved media", 0)
        rows = db.execute("""SELECT files.*,m.kind,m.width,m.height,m.duration,m.thumb,
                d.profile AS depth_profile,m.features,m.palette,e.codec,e.fps,e.bitrate,a.scores,
                CASE WHEN m.kind='Video' THEN
                    (SELECT count(*) FROM video_frames WHERE media=m.id)
                END AS saved_frames
                FROM scope CROSS JOIN files USING(path) JOIN media m ON files.media=m.id
                LEFT JOIN video_encoding e ON e.media=m.id
                LEFT JOIN audio_runs a ON a.media=m.id
                LEFT JOIN depth_profiles d ON d.media=m.id AND d.model=? AND d.version=?""",
                          (DEPTH_MODEL, PROFILE_VERSION))
        next_report = 0.0
        for row in rows:
            item = dict(row)
            media = item["media"]
            if item["depth_profile"] is not None:
                item["depth_profile"] = tuple(np.frombuffer(item["depth_profile"], np.float32))
            scores = item.pop("scores")
            item["hair"] = tuple(hair[media])
            item["audio"] = json.loads(scores) if scores is not None else None
            item["overlays"] = overlays[item["media"]]
            item["quality"] = video_keys(item) if item["codec"] is not None else ()
            item["has_faces"] = media in face_media
            item["observations"] = tuple(sorted(
                observations[media], key=lambda s: (s["score"] is not None, s["score"]), reverse=True
            ))
            item["sample_times"] = sample_times[media]
            item["frame_count"] = len(item["sample_times"])
            self.features[media] = np.frombuffer(item.pop("features"), "f")
            item["title"] = Path(item["path"]).name
            item["colors"] = json.loads(item["palette"])
            item["color_keys"] = tuple(
                dict.fromkeys(f"#{r:02X}{g:02X}{b:02X}" for r, g, b in item["colors"])
            )
            self.items.append(item)
            if restore_progress and (len(self.items) == 1 or len(self.items) % 256 == 0):
                now = monotonic()
                if now >= next_report:
                    restore_progress("Loading saved media", len(self.items))
                    next_report = now + 0.1
        if restore_progress:
            restore_progress("Loading saved media", len(self.items))

        self.load_censorships(db)
        self.load_poses(db)
        self.segment_models = tuple(segment_models)
        self.load_labels(db)
        if restore_progress:
            restore_progress("Preparing filters", len(self.items))
        self.restore_progress = None

    def saved_rows(self, db, stage, sql, parameters=()):
        report = self.restore_progress
        if report is None:
            yield from db.execute(sql, parameters)
            return
        report(stage, 0)
        next_report = monotonic()
        count = 0
        for count, row in enumerate(db.execute(sql, parameters), 1):
            yield row
            if count % 256 == 0 and monotonic() >= next_report:
                report(stage, count)
                next_report = monotonic() + 0.25
        report(stage, count)

    def load_censorships(self, db):
        detections = defaultdict(lambda: defaultdict(dict))
        for media, model, label, score in self.saved_rows(db, "Reading saved censorship scores", """
                SELECT media,model,entry.key,max(entry.value)
                FROM active_frames CROSS JOIN censorship_runs USING(media,seconds), json_each(scores) entry
                GROUP BY media,model,entry.key"""):
            detections[media][model][label] = score
        crops = defaultdict(dict)
        # SQLite takes the thumbnail from the row that supplies the maximum.
        for media, model, label, score, thumb in self.saved_rows(db, "Reading saved censorship previews", """
                SELECT p.media,p.model,p.label,max(entry.value),p.thumb
                FROM active_frames CROSS JOIN censorship_previews p USING(media,seconds)
                JOIN censorship_runs r USING(media,model,seconds)
                JOIN json_each(r.scores) entry ON entry.key=p.label
                WHERE p.thumb IS NOT NULL GROUP BY p.media,p.model,p.label"""):
            crops[media][model, label] = score, thumb
        for item in self.items:
            item["censorships"] = dict(detections[item["media"]])
            item["censorship_crops"] = crops[item["media"]]

    def load_poses(self, db):
        poses = defaultdict(dict)
        runs = defaultdict(Counter)
        for media, model, seconds, people in self.saved_rows(db, "Reading saved poses", """
                SELECT media,model,seconds,people FROM active_frames
                CROSS JOIN pose_frames USING(media,seconds) ORDER BY media,seconds,model"""):
            runs[media][model] += 1
            poses[media].update(saved_poses(media, model, seconds, people))
        for item in self.items:
            media = item["media"]
            item["poses"] = poses[media]
            item["complete_poses"] = {
                model for model, count in runs[media].items()
                if count == (len(set(item["sample_times"])) if item["kind"] == "Video" else 1)
            }

    def load_labels(self, db):
        detections = defaultdict(dict)
        hits = defaultdict(dict)
        models = defaultdict(dict)
        for media, model, frames in self.saved_rows(db, "Reading saved label runs",
            """SELECT media,model,count(*) FROM active_frames
            CROSS JOIN object_runs USING(media,seconds) GROUP BY media,model ORDER BY model"""
        ):
            models[media][model] = frames
        label_models = defaultdict(lambda: defaultdict(dict))
        for media, model, label, score, seconds in self.saved_rows(db, "Reading saved object labels", """
                SELECT media,model,label,score,seconds FROM active_frames
                CROSS JOIN objects USING(media,seconds) ORDER BY score"""):
            if model not in self.segment_models:
                model_hits = label_models[media][model]
                scores, _ = model_hits.get(label, ([], None))
                scores.append(score)
                model_hits[label] = scores, seconds
        segments = defaultdict(lambda: defaultdict(dict))
        placeholders = ",".join("?" for _ in self.segment_models)
        for media, label, score, count, seconds, segment_model in self.saved_rows(db, "Reading saved segments",
            f"""WITH per_model AS (
                SELECT media,seconds,label,model,max(score) AS confidence,count(*) AS hits
                FROM active_frames CROSS JOIN objects USING(media,seconds)
                GROUP BY media,seconds,label,model
            ), per_frame AS (
                SELECT media,seconds,label,max(confidence) AS confidence,max(hits) AS hits,
                       CASE WHEN model IN ({placeholders}) THEN model END AS segment_model
                FROM per_model GROUP BY media,seconds,label,segment_model
            )
            SELECT media,label,max(confidence),sum(hits),seconds,segment_model FROM per_frame
            GROUP BY media,label,segment_model""", self.segment_models
        ):
            if segment_model is not None:
                segments[media][segment_model][label] = score
                continue
            detections[media][label] = score
            hits[media][label] = (count, seconds)
        for item in self.items:
            runs = models[item["media"]]
            item["object_models"] = list(runs)
            item["complete_models"] = {
                model
                for model, frames in runs.items()
                if frames
                == (len(set(item["sample_times"])) if item["kind"] == "Video" else 1)
            }
            item["labels_by_model"] = label_models[item["media"]]
            item["detections"] = detections[item["media"]]
            item["segments"] = dict(segments[item["media"]])
            item["label_hits"] = hits[item["media"]]
        self.summarize()

    def summarize(self):
        self.palettes = Counter()
        self.quality_counts = Counter()
        self.label_index = {}
        self.label_indexes = {}
        self.segment_indexes = {}
        self.censorship_indexes = {}
        self.pose_index = {}
        for item in self.items:
            self.pose_index.update(item["poses"])
            self.palettes[item["color_keys"]] += 1
            self.quality_counts.update(item["quality"])
            self.count_labels(self.label_index, item["detections"], item["thumb"])
            for model, hits in item["labels_by_model"].items():
                index = self.label_indexes.setdefault(model, {})
                for label, (scores, _) in hits.items():
                    score = scores[-1]
                    self.count_label(index, label, score, item["thumb"])
                    index[label].setdefault("scores", []).append(score)
            for model, hits in item["censorships"].items():
                index = self.censorship_indexes.setdefault(model, {})
                for label, score in hits.items():
                    entry = index.setdefault(label, {"scores": [], "preview_score": 0, "thumb": None})
                    entry["scores"].append(score)
                    crop = item["censorship_crops"].get((model, label))
                    if crop and crop[0] > entry["preview_score"]:
                        entry["preview_score"], entry["thumb"] = crop
            for model, scores in item["segments"].items():
                self.count_labels(self.segment_indexes.setdefault(model, {}), scores, item["thumb"])

    @staticmethod
    def count_labels(index, scores, thumb):
        for label, score in scores.items():
            Batch.count_label(index, label, score, thumb)

    @staticmethod
    def count_label(index, label, score, thumb):
        entry = index.setdefault(label, {"count": 0, "score": score, "thumb": thumb})
        entry["count"] += 1
        if score > entry["score"]:
            entry.update(score=score, thumb=thumb)


def face_tree(faces, work=None):
    if work is not None and not work.start():
        return
    if len(faces) > 1:
        vectors = np.stack([np.frombuffer(f["embedding"], "f") for f in faces])
        if work is None:
            return linkage(vectors, method="average", metric="cosine")
        # Build SciPy's condensed distance matrix in blocks so a
        # canceled run releases its memory without computing the remaining pairs.
        n = len(vectors)
        distances = np.empty(n * (n - 1) // 2)
        offset = 0
        vectors = vectors.astype(np.float64)
        for first in range(0, n - 1, 32):
            if work.stopped():
                return
            block = cdist(vectors[first:first+32], vectors[first+1:], metric="cosine")
            for row, values in enumerate(block):
                tail = values[row:]
                distances[offset:offset+len(tail)] = tail
                offset += len(tail)
            work.done = first + len(block)
        tree = linkage(distances, method="average")
        if not work.stopped():
            return tree


class PoseTree:
    """One leaf per distinct configuration of COCO body segments."""

    # Shoulder and hip lines, torso sides, upper/lower arms and legs.
    bones = ((5, 6), (11, 12), (5, 11), (6, 12),
             (5, 7), (7, 9), (6, 8), (8, 10),
             (11, 13), (13, 15), (12, 14), (14, 16))

    def __init__(self, index):
        self.index = index
        self.keys = []
        if not index:
            return
        points = np.asarray([p["points"] for p in index.values()], dtype="f")
        a, b = zip(*self.bones)
        vectors = points[:, b, :2] - points[:, a, :2]
        lengths = np.linalg.norm(vectors, axis=2)
        visible = (points[:, a, 2] >= .5) & (points[:, b, 2] >= .5) & (lengths > 0)
        vectors[~visible] = 0
        vectors[visible] /= lengths[visible, None]
        usable = visible.sum(axis=1) >= 3
        self.keys = [key for key, keep in zip(index, usable) if keep]
        # RMS chord distance, scaled so opposite directions are one unit apart.
        descriptors = vectors[usable].reshape(len(self.keys), 2 * len(self.bones))
        self.vectors, self.leaves = np.unique(
            descriptors.round(5), axis=0, return_inverse=True
        )
        self.vectors /= 2 * np.sqrt(len(self.bones))
        if len(self.vectors) > 1:
            self.tree = linkage(self.vectors, method="average")

    def cut(self, distance, files):
        groups = PoseGroups(distance, files)
        if not self.keys:
            return groups
        labels = (fcluster(self.tree, distance, criterion="distance")
                  if len(self.vectors) > 1 else np.ones(1, dtype=int))
        members = defaultdict(list)
        for key, leaf in zip(self.keys, self.leaves):
            members[labels[leaf]].append((key, leaf))
        for members_in_group in members.values():
            # Keep selections resolvable even when other filters hide their examples.
            cluster = [(key, leaf) for key, leaf in members_in_group
                       if self.index[key]["media"] in files]
            if not cluster:
                anchor = members_in_group[0][0]
                groups.by_pose.update((key, anchor) for key, _ in members_in_group)
                continue
            # Use an actual skeleton nearest the center, without weighting duplicate frames.
            leaves = sorted({leaf for _, leaf in cluster})
            nearest = leaves[0]
            if len(leaves) > 1:
                vectors = self.vectors[leaves]
                center = vectors.mean(axis=0)
                nearest = leaves[np.linalg.norm(vectors - center, axis=1).argmin()]
            example = max((key for key, leaf in cluster if leaf == nearest),
                          key=lambda key: self.index[key]["score"])
            media = {self.index[key]["media"] for key, _ in cluster}
            groups.by_pose.update((key, example) for key, _ in members_in_group)
            groups.entries[example] = dict(
                points=self.index[example]["points"], media=media,
                count=sum(files[m] for m in media),
            )
        return groups


class PoseGroups:
    def __init__(self, distance, files):
        self.files = files
        self.distance = distance
        self.by_pose = {}
        self.entries = {}

    def resolve(self, anchors):
        return {self.by_pose[key] for key in anchors if key in self.by_pose}

    def media(self, groups):
        return {media for key in groups if key in self.entries for media in self.entries[key]["media"]}


def assign_sample_faces(item):
    # Match only within the same frame and require a unique pairing
    # in both directions. Group IDs can change after regrouping.
    matches = []
    for sample in item["observations"]:
        candidates = [
            face for face in item["faces"]
            if sample["frame_box"] and face["seconds"] == sample["seconds"]
            and face["box"] and overlap(sample["frame_box"], json.loads(face["box"])) >= .35
        ]
        matches.append(candidates[0]["id"] if len(candidates) == 1 else None)
    counts = Counter(matches)
    item["observations"] = tuple(
        dict(sample, face_id=key if counts[key] == 1 else None)
        for sample, key in zip(item["observations"], matches, strict=True)
    )
    item["hair"] = tuple(sample.copy() for sample in item["hair"])
    for sample in item["hair"]:
        x, y, w, h = sample["frame_box"]
        candidates = []
        for face in item["faces"]:
            if face["seconds"] == sample["seconds"] and face["box"]:
                fx, fy, fw, fh = json.loads(face["box"])
                if x <= fx + fw / 2 <= x + w and fy - fh / 3 <= y + h and y <= fy + fh / 4:
                    candidates.append(face["id"])
        sample["face_id"] = candidates[0] if len(candidates) == 1 else None


class FaceGroups:
    def group_faces(self, distance):
        self.distance = distance
        if self.tree is not None:
            labels = fcluster(self.tree, distance / 100, criterion="distance")
        else:
            members, trees = self.cached_faces
            cuts = {key: fcluster(tree, distance / 100, criterion="distance") for key, tree in trees.items()}
            labels = []
            for face in self.raw_faces:
                if face["id"] in members:
                    key, row = members[face["id"]]
                    labels.append((key, cuts[key][row]))
                elif face["person"] is not None:
                    labels.append(("named", face["person"]))
                else:
                    labels.append(("face", face["id"]))
        groups = defaultdict(list)
        for face, label in zip(self.raw_faces, labels, strict=True):
            groups[label].append(face)
        self.faces = {}
        self.people = {}
        self.identities = []
        self.media_faces = defaultdict(list)
        names = defaultdict(set)
        for group in groups.values():
            person = group[0]["id"]
            saved = sorted({f["name"] for f in group if f["name"]})
            title = " / ".join(saved) if saved else f"ID {person}"
            members = {f["media"] for f in group}
            self.people[person] = members
            for face in group:
                self.faces[face["id"]] = dict(face, person=person, title=title)
                self.media_faces[face["media"]].append(self.faces[face["id"]])
                names[face["media"]].add(title)
            portrait = max(group, key=lambda f: f["score"])
            self.identities.append(dict(self.faces[portrait["id"]], count=len(members)))
        self.identities.sort(key=lambda i: -i["count"])
        self.names = names


class Library(Batch, FaceGroups):
    def __init__(self, db, distance=DEFAULT_DISTANCE, *, grouping_started=None, segment_models=(), defer_groups=False, restore_progress=None):
        super().__init__(db, segment_models, restore_progress)
        if not defer_groups:
            self.initialize_groups(distance, grouping_started)

    def initialize_groups(self, distance, grouping_started, cache=None):
        self.group_cache = cache
        self.cached_faces = ({}, {})
        self.depth_tree = self.depth_groups = self.depth_distance = None
        self.visual_neighbors = VisualNeighborCache()
        self.display_params = None
        self.groups = None
        self.group_params = None
        self.group_index = None
        self.pose_tree = self.pose_groups = None
        work = grouping_started(len(self.raw_faces)) if self.raw_faces and grouping_started else None
        self.tree = None
        if cache is None:
            self.tree = face_tree(self.raw_faces, work)
        else:
            self.cached_faces = cache.read_trees(self.raw_faces)
        self.by_path = {item["path"]: item for item in self.items}
        self.regroup(distance)

    def merge(self, batch):
        self.filter_key = None
        self.display_params = None
        replaced = [
            (self.by_path[item["path"]], item)
            for item in batch.items if item["path"] in self.by_path
        ]
        self.by_path.update((item["path"], item) for item in batch.items)
        if self.group_params is not None and any(
            old["thumb"] != new["thumb"] or
            not np.array_equal(self.features[old["media"]], batch.features[new["media"]])
            for old, new in replaced
        ):
            self.group_params = None
        if any(i["depth_profile"] is not None for i in batch.items) or any(
            old["depth_profile"] is not None for old, _ in replaced
        ):
            self.depth_tree = self.depth_groups = self.depth_distance = None
        self.features.update(batch.features)
        self.update_tags(batch.items)
        if batch.pose_index or any(old["poses"] for old, _ in replaced):
            self.pose_tree = self.pose_groups = None
        if replaced:
            self.items = list(self.by_path.values())
            if any(
                old["media"] != new["media"] or old["sample_times"] != new["sample_times"]
                for old, new in replaced
            ):
                self.features = {i["media"]: self.features[i["media"]] for i in self.items}
                self.group_params = None
            self.summarize()
            return
        self.pose_index.update(batch.pose_index)
        self.items.extend(batch.items)
        self.palettes.update(batch.palettes)
        self.quality_counts.update(batch.quality_counts)
        self.merge_counts(self.label_index, batch.label_index)
        for model, index in batch.label_indexes.items():
            self.merge_counts(self.label_indexes.setdefault(model, {}), index)
        for model, index in batch.censorship_indexes.items():
            target = self.censorship_indexes.setdefault(model, {})
            for label, entry in index.items():
                if label in target:
                    previous = target[label]
                    best = max((previous, entry), key=lambda hit: hit["preview_score"])
                    entry = dict(best, scores=previous["scores"] + entry["scores"])
                target[label] = entry
        for model, index in batch.segment_indexes.items():
            self.merge_counts(self.segment_indexes.setdefault(model, {}), index)

    @staticmethod
    def merge_counts(target, index):
        for label, entry in index.items():
            if label in target:
                previous = target[label]
                merged = dict(max((entry, previous), key=lambda e: e["score"]),
                              count=previous["count"] + entry["count"])
                if "scores" in entry:
                    merged["scores"] = previous["scores"] + entry["scores"]
                entry = merged
            target[label] = entry

    def regroup(self, distance):
        self.filter_key = None
        self.group_faces(distance)
        self.update_tags(self.items)

    def update_tags(self, items):
        self.people[NO_IDENTITY] = {
            i["media"] for i in self.by_path.values() if not i["has_faces"]
        }
        for row, item in enumerate(items):
            # Published results may share these catalog rows with the GUI.
            if "caption" in item:
                item = item.copy()
                items[row] = self.by_path[item["path"]] = item
            item.update(caption="", skin_tones=(), skin_sample=None)
            item["faces"] = self.media_faces[item["media"]]
            assign_sample_faces(item)
            item["objects"] = set(item["detections"])
            item["tags"] = ", ".join(
                sorted(item["objects"] | self.names[item["media"]])
            )
            item["search"] = (item["path"] + " " + item["tags"]).casefold()

    def person_for(self, anchor):
        return NO_IDENTITY if anchor == NO_IDENTITY else self.faces[anchor]["person"]

    def media_for_faces(self, anchors):
        media = set()
        for person in {self.person_for(a) for a in anchors}:
            media.update(self.people[person])
        return media

    def search(self, q):
        simple = q.order not in ("Visual clusters", DISPLAY_CLUSTERS) and q.face is None and q.reference is None
        key = (replace(q, order="Name", work=None), q.show_groups, q.show_depth, q.show_poses)
        if simple and self.filter_key == key:
            items = self.filtered.copy()
        else:
            self.filter_key = None
            self.filtered = []
            items = self.filter_items(q)
            if q.work and q.work.stopped():
                return []
            if simple:
                self.filtered = items.copy()
                self.filter_key = key
        return self.order_items(items, q)

    def filter_items(self, q):
        visual = q.order == "Visual clusters"
        display = q.order == DISPLAY_CLUSTERS
        group_filter = q.included_groups or q.excluded_groups
        self.group_index = None
        if visual:
            weights = np.repeat(np.float32(q.weights), [96, 48, 48, 21, 5, 1])
            params = (len(self.items), q.weights, q.eps, q.minimum)
            if params != self.group_params:
                ordered = sorted(self.items, key=lambda item: item["title"].casefold())
                groups = self.visual_groups(ordered, q, weights)
                if q.work is not None and q.work.stopped():
                    return []
                self.groups = groups
                self.group_params = None if groups.partial else params
        # A selected group already has membership. Apply it before building a
        # display-only cluster matrix, including when switching from the full sort.
        use_groups = self.groups is not None and (visual or group_filter or (q.show_groups and not display))
        if use_groups:
            self.group_index = self.groups.named(q.group_names)
            excluded_groups = self.groups.resolve(q.excluded_groups)
            included_groups = self.groups.resolve(q.included_groups) - excluded_groups
        expression = parse(q.text)
        included_media = self.media_for_faces(q.included_faces)
        excluded_media = self.media_for_faces(q.excluded_faces)
        require_included = bool(q.included_faces)
        if q.isolated:
            (anchor,) = q.included_faces
            selected = self.person_for(anchor)
            for person, media in self.people.items():
                if person != selected:
                    excluded_media.update(media)
        if q.reverse_match:
            included_media, excluded_media = excluded_media, included_media
            require_included = bool(included_media)
        scores = defaultdict(lambda: -1.0)
        if q.face is not None:
            anchor = np.frombuffer(self.faces[q.face]["embedding"], "f")
            for face in self.faces.values():
                similarity = anchor @ np.frombuffer(face["embedding"], "f")
                scores[face["media"]] = max(scores[face["media"]], similarity)
        anchors = q.excluded_faces if q.reverse_match else q.included_faces
        people = {self.person_for(key) for key in anchors if key != NO_IDENTITY}
        if q.face is not None and not q.reverse_match:
            people.add(self.person_for(q.face))
        candidates = []
        depth_matches = {}
        for item in tracked(self.items, q.work, "Reading items"):
            media = item["media"]
            if q.kind != "All media" and item["kind"] != q.kind:
                continue
            if q.min_duration is not None or q.max_duration is not None:
                seconds = item["duration"]
                if item["kind"] != "Video" or seconds is None:
                    continue
                if q.min_duration is not None and seconds < q.min_duration:
                    continue
                if q.max_duration is not None and seconds > q.max_duration:
                    continue
            if q.orientation != "All":
                orientation = "Portrait" if item["width"] < item["height"] else "Landscape"
                if orientation != q.orientation:
                    continue
            if q.min_depth or q.max_depth >= 0:
                folder = dirname(item["path"])
                if folder not in depth_matches:
                    parent = Path(folder)
                    depth = next((i for i, ancestor in enumerate((parent, *parent.parents))
                                  if ancestor in q.source_roots), -1)
                    depth_matches[folder] = depth >= q.min_depth and (q.max_depth < 0 or depth <= q.max_depth)
                if not depth_matches[folder]:
                    continue
            if not q.matches_subdirs(item["path"]) or not q.quality.matches(item):
                continue
            if media in excluded_media or (require_included and media not in included_media):
                continue
            if q.has_faces is not None and item["has_faces"] != q.has_faces:
                continue
            if q.face is not None and (scores[media] >= q.threshold) == q.reverse_match:
                continue
            observations = item["observations"]
            hair = item["hair"]
            if people:
                observations = tuple(sample for sample in observations if sample["face_id"] is not None
                                     and self.person_for(sample["face_id"]) in people)
                hair = tuple(sample for sample in hair if sample["face_id"] is not None
                             and self.person_for(sample["face_id"]) in people)
            best = next((
                sample for sample in observations if sample["rgb"] is not None
                and (not q.skin_threshold or sample["score"] is not None and sample["score"] >= q.skin_threshold)
            ), None)
            tones = (match_color(best["rgb"]),) if best is not None else ()
            fields = {}
            if q.label_model is not None and (item["detections"] or item["labels_by_model"].get(q.label_model)):
                hits = {label: (scores[-1], len(scores) - bisect_right(scores, q.label_confidence), seconds)
                        for label, (scores, seconds) in item["labels_by_model"].get(q.label_model, {}).items()
                        if scores[-1] > q.label_confidence}
                tags = ", ".join(sorted(hits.keys() | self.names[media]))
                fields.update(objects=set(hits), detections={k: v[0] for k, v in hits.items()},
                              label_hits={k: v[1:] for k, v in hits.items()}, tags=tags,
                              search=(item["path"] + " " + tags).casefold())
            if people:
                fields.update(hair=hair, observations=observations)
            if best is not None:
                fields.update(skin_tones=tones, skin_sample=best)
            candidates.append(ChainMap(fields, item) if fields else item)
        items = [
            i
            for i in tracked(candidates, q.work, "Applying filters")
            if (q.included_audio is None or i["media"] in q.included_audio)
            and i["media"] not in q.excluded_audio
            and (q.included_overlays is None or i["media"] in q.included_overlays)
            and i["media"] not in q.excluded_overlays
            and (not use_groups or ((group := self.groups.by_media.get(str(i["media"]))) not in excluded_groups
                                    and (not included_groups or group in included_groups)))
            and (
                not q.included_labels or not q.included_labels.isdisjoint(i["objects"])
            )
            and q.excluded_labels.isdisjoint(i["objects"])
            and (not q.included_censorships or any(
                score >= q.censorship_confidence and label in q.included_censorships
                for label, score in i["censorships"].get(q.censorship_model, {}).items()))
            and not any(score >= q.censorship_confidence and label in q.excluded_censorships
                        for label, score in i["censorships"].get(q.censorship_model, {}).items())
            and (not q.included_segments or not q.included_segments.isdisjoint(
                i["segments"].get(q.segment_model, ())
            ))
            and q.excluded_segments.isdisjoint(i["segments"].get(q.segment_model, ()))
            and (
                not q.included_colors
                or not q.included_colors.isdisjoint(i["color_keys"])
            )
            and q.excluded_colors.isdisjoint(i["color_keys"])
            and (expression.op == "all" or expression.matches(
                (i["path"].casefold(), *(name.casefold() for name in self.names[i["media"]]),
                 *(label.casefold() for label in i["objects"]))))
        ]
        if q.show_depth or q.included_depth or q.excluded_depth:
            if self.depth_tree is None:
                self.depth_tree = DepthTree(self.items)
            if self.depth_distance != q.depth_distance:
                self.depth_groups = self.depth_tree.cut(q.depth_distance, self.items)
                self.depth_distance = q.depth_distance
            by_media, _ = self.depth_groups
            excluded = {by_media[k] for k in q.excluded_depth if k in by_media}
            included = {by_media[k] for k in q.included_depth if k in by_media} - excluded
            items = [i for i in items if by_media.get(str(i["media"])) not in excluded
                     and (not included or by_media.get(str(i["media"])) in included)]
        if q.show_poses or q.included_poses or q.excluded_poses:
            # Scope the pose list to every other filter so multiple poses remain selectable.
            files = Counter(i["media"] for i in items if i["poses"])
            if self.pose_tree is None:
                self.pose_tree = PoseTree(self.pose_index)
            if (self.pose_groups is None or self.pose_groups.distance != q.pose_distance
                    or self.pose_groups.files != files):
                self.pose_groups = self.pose_tree.cut(q.pose_distance, files)
            if q.included_poses or q.excluded_poses:
                excluded = self.pose_groups.resolve(q.excluded_poses)
                included = self.pose_groups.resolve(q.included_poses) - excluded
                included_poses = self.pose_groups.media(included)
                excluded_poses = self.pose_groups.media(excluded)
                items = [i for i in items if (not included or i["media"] in included_poses)
                         and i["media"] not in excluded_poses]
        items, self.skin_summary = filter_skin_options(items, q.included_skin_tones, q.excluded_skin_tones)
        self.hair_index = {}
        visible = []
        for item in tracked(items, q.work, "Counting matches"):
            shades = set()
            for sample in item["hair"]:
                key = sample["shade"]
                if key not in self.hair_index:
                    self.hair_index[key] = {"count": 0, "confidence": -1, "files": set()}
                entry = self.hair_index[key]
                if sample["confidence"] > entry["confidence"]:
                    entry.update(thumb=sample["preview"], rgb=sample["rgb"], confidence=sample["confidence"])
                shades.add(key)
            for key in shades:
                self.hair_index[key]["count"] += 1
                self.hair_index[key]["files"].add(item["path"])
            if (not q.included_hair or not q.included_hair.isdisjoint(shades)) and q.excluded_hair.isdisjoint(shades):
                visible.append(item)
        items = visible
        if q.face is not None and not q.reverse_match and q.reference is None and not (visual or display):
            items = [ChainMap({"caption": f"Cosine {scores[i['media']]:.3f}"}, i) for i in items]
            if q.order == "Name":
                items.sort(key=lambda i: (-scores[i["media"]], i["title"].casefold()))
        return items

    def visual_groups(self, ordered, query, weights):
        if self.group_cache is None:
            return VisualGroups(ordered, self.features, query, weights, self.visual_neighbors)
        key, versions = self.group_cache.visual_key(ordered, self.features, query)
        saved = self.group_cache.read_visual(key)
        if saved is not None:
            return VisualGroups.from_saved(saved, versions, self.by_path)
        if not query.build_visual:
            previous = self.group_cache.previous_visual(key[0])
            retained = self.visual_neighbors.paths
            incremental = (previous is not None and retained and len(retained) < len(ordered)
                           and self.visual_neighbors.radius == query.eps
                           and set(retained) == previous[0].keys()
                           and all(versions.get(path) == previous[0][path] for path in retained))
            if not incremental:
                return VisualGroups.from_saved(previous, versions, self.by_path, partial=True)
        groups = VisualGroups(ordered, self.features, query, weights, self.visual_neighbors)
        if not (query.work and query.work.stopped()):
            rows = [(path, groups.by_media[str(self.by_path[path]["media"])]) for path in groups.rank]
            titles = {key: entry["default"] for key, entry in groups.entries.items()}
            self.group_cache.save_visual(key, (versions, rows, titles))
        return groups

    def display_clusters(self, items, q):
        params = (tuple(item["path"] for item in items), q.weights, q.eps, q.minimum)
        if self.display_params != params:
            ordered = sorted(items, key=lambda item: item["title"].casefold())
            weights = np.repeat(np.float32(q.weights), [96, 48, 48, 21, 5, 1])
            groups = self.visual_groups(ordered, q, weights)
            if q.work and q.work.stopped():
                return
            self.display_params, self.display_groups = None if groups.partial else params, groups
        return self.display_groups

    def order_items(self, items, q):
        if q.order == DISPLAY_CLUSTERS and q.reference is None:
            groups = self.display_clusters(items, q)
            if q.work and q.work.stopped():
                return []
            if self.group_index is None:
                # Restore saved group choices against the filtered scope on first load.
                self.groups = groups
                self.group_params = None
                self.group_index = groups.named(q.group_names)
                excluded = groups.resolve(q.excluded_groups)
                included = groups.resolve(q.included_groups) - excluded
                if included or excluded:
                    allowed = (included or self.group_index.keys()) - excluded
                    items = [item for item in items if groups.by_media.get(str(item["media"])) in allowed]
                    groups = self.display_clusters(items, q)
                    if q.work and q.work.stopped():
                        return []
            index = groups.named(q.group_names)
        elif q.order == "Visual clusters":
            groups, index = self.groups, self.group_index
        if not items:
            return []
        if q.reference is not None:
            items.sort(key=lambda item: item["title"].casefold())
            weights = np.repeat(np.float32(q.weights), [96, 48, 48, 21, 5, 1])
            matrix = np.array([self.features[i["media"]] for i in items]) * weights
            matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
            vector = self.features[q.reference] * weights
            distances = np.linalg.norm(matrix - vector / np.linalg.norm(vector), axis=1)
            return [
                ChainMap({"caption": f"Distance {distances[i]:.3f}"}, items[i])
                for i in np.argsort(distances, kind="stable")
            ]
        if q.order in ("Visual clusters", DISPLAY_CLUSTERS):
            items.sort(key=lambda item: groups.rank.get(item["path"], len(groups.rank)))
            colors = {key: i for i, key in enumerate(groups.entries)}
            result = []
            for item in items:
                if item["path"] not in groups.rank:
                    result.append(item)
                    continue
                key = groups.by_media[str(item["media"])]
                fields = {"caption": index[key]["title"]}
                if key != "ungrouped":
                    fields.update(cluster_key=key, cluster_color=colors[key])
                result.append(ChainMap(fields, item))
            return result
        if q.order == "Default" or (q.order == "Name" and q.face is not None and not q.reverse_match):
            return items
        if q.work:
            q.work.begin_phase(f"Sorting by {q.order.lower()}", len(items))
        def sort_key(item):
            if q.work:
                q.work.done += 1
            name = item["title"].casefold()
            if q.order == "Name":
                return name
            if q.order == "Hue":
                return rgb_to_hsv(*item["colors"][0])[0], name
            if q.order == "Brightness":
                return self.features[item["media"]][-6], name
            return -item["modified" if q.order == "Newest" else "size"], name
        items.sort(key=sort_key)
        if q.work:
            q.work.done = len(items)
        return items
