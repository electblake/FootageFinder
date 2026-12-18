import json
from collections import Counter, defaultdict
from colorsys import rgb_to_hsv
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage
from sklearn.cluster import DBSCAN

from .quality import QualityFilter, video_keys

WEIGHTS = {
    "RGB": 2.0,
    "HSV": 1.5,
    "Spatial color": 1.0,
    "Texture": 0.5,
    "Brightness": 0.8,
    "Aspect ratio": 0.25,
}
SORTS = ["Name", "Newest", "Largest", "Hue", "Brightness", "Visual clusters"]


@dataclass
class Query:
    text: str = ""
    kind: str = "All media"
    order: str = "Name"
    weights: tuple = tuple(WEIGHTS.values())
    eps: float = 0.25
    minimum: int = 3
    reference: int | None = None
    included_faces: tuple[int, ...] = ()
    face: int | None = None
    threshold: float = 0.35
    included_labels: frozenset[str] = frozenset()
    excluded_labels: frozenset[str] = frozenset()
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

    def matches_subdirs(self, path):
        if not self.included_subdirs and not self.excluded_subdirs:
            return True
        parents = Path(path).parents
        return (
            not self.included_subdirs or not self.included_subdirs.isdisjoint(parents)
        ) and self.excluded_subdirs.isdisjoint(parents)


def walk(matrix):
    remaining = np.ones(len(matrix), dtype=bool)
    current = 0
    for _ in range(len(matrix)):
        yield current
        remaining[current] = False
        if remaining.any():
            choices = np.flatnonzero(remaining)
            current = choices[
                np.linalg.norm(matrix[choices] - matrix[current], axis=1).argmin()
            ]


def clusters(matrix, query):
    labels = DBSCAN(
        eps=query.eps,
        min_samples=query.minimum,
        metric="euclidean",
        algorithm="kd_tree",
    ).fit_predict(matrix)
    groups = defaultdict(list)
    for i, label in enumerate(labels):
        groups[label].append(i)
    noise = groups.pop(-1, [])
    members = list(groups.values())
    centers = np.array([matrix[group].mean(axis=0) for group in members])
    last = None
    for number, group in enumerate(walk(centers), 1):
        indices = members[group]
        order = [indices[i] for i in walk(matrix[indices])]
        if last is not None and np.linalg.norm(
            last - matrix[order[-1]]
        ) < np.linalg.norm(last - matrix[order[0]]):
            order.reverse()
        for i in order:
            yield i, f"Group {number}"
        last = matrix[order[-1]]
    for i in noise:
        yield i, "Ungrouped"


DEFAULT_DISTANCE = 65


class VisualGroups:
    """Cluster the full scope once per set of weights and DBSCAN parameters."""

    def __init__(self, items, features, query, weights):
        self.by_media = {}
        self.rank = {}
        self.entries = {}
        if not items:
            return
        matrix = np.array([features[item["media"]] for item in items]) * weights
        matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
        members = defaultdict(list)
        for row, caption in clusters(matrix, query):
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


class Batch:
    def __init__(self, db):
        self.raw_faces = [
            dict(row)
            for row in db.execute("""
            SELECT faces.*, people.name FROM faces JOIN active_frames USING(media,seconds)
            LEFT JOIN people ON people.id=faces.person
            WHERE faces.score > face_confidence() ORDER BY faces.id""")
        ]
        self.items = []
        self.features = {}
        face_media = {face["media"] for face in self.raw_faces}
        sample_times = defaultdict(list)
        for media, seconds in db.execute("""SELECT media,seconds FROM visible
                JOIN video_samples USING(media) ORDER BY media,segment"""):
            sample_times[media].append(seconds)
        rows = db.execute("""SELECT files.*,m.kind,m.width,m.height,m.duration,m.thumb,
                m.features,m.palette,e.codec,e.fps,e.bitrate
                FROM scope JOIN files USING(path) JOIN media m ON files.media=m.id
                LEFT JOIN video_encoding e ON e.media=m.id""")
        for row in rows:
            item = dict(row)
            media = item["media"]
            item["quality"] = video_keys(item) if item["codec"] is not None else ()
            item["has_faces"] = media in face_media
            item["sample_times"] = sample_times[media]
            item["frame_count"] = len(item["sample_times"])
            self.features[media] = np.frombuffer(item.pop("features"), "f")
            item["title"] = Path(item["path"]).name
            item["colors"] = json.loads(item["palette"])
            item["color_keys"] = tuple(
                dict.fromkeys(f"#{r:02X}{g:02X}{b:02X}" for r, g, b in item["colors"])
            )
            self.items.append(item)
        self.items.sort(key=lambda i: i["title"].casefold())
        self.load_labels(db)

    def load_labels(self, db):
        detections = defaultdict(dict)
        hits = defaultdict(dict)
        models = defaultdict(dict)
        for media, model, frames in db.execute(
            """SELECT media,model,count(*) FROM object_runs
            JOIN active_frames USING(media,seconds) GROUP BY media,model ORDER BY model"""
        ):
            models[media][model] = frames
        for media, label, score, count, seconds in db.execute(
            """WITH per_model AS (
                SELECT media,seconds,label,model,max(score) AS confidence,count(*) AS hits
                FROM objects JOIN active_frames USING(media,seconds)
                GROUP BY media,seconds,label,model
            ), per_frame AS (
                SELECT media,seconds,label,max(confidence) AS confidence,max(hits) AS hits
                FROM per_model GROUP BY media,seconds,label
            )
            SELECT media,label,max(confidence),sum(hits),seconds FROM per_frame
            GROUP BY media,label"""
        ):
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
            item["detections"] = detections[item["media"]]
            item["label_hits"] = hits[item["media"]]
        self.summarize()

    def summarize(self):
        self.palettes = Counter()
        self.quality_counts = Counter()
        self.label_index = {}
        for item in self.items:
            self.palettes[item["color_keys"]] += 1
            self.quality_counts.update(item["quality"])
            for label, score in item["detections"].items():
                entry = self.label_index.setdefault(
                    label, {"count": 0, "score": score, "thumb": item["thumb"]}
                )
                entry["count"] += 1
                if score > entry["score"]:
                    entry.update(score=score, thumb=item["thumb"])


def face_tree(faces):
    if len(faces) > 1:
        vectors = np.stack([np.frombuffer(f["embedding"], "f") for f in faces])
        return linkage(vectors, method="average", metric="cosine")


class Library(Batch):
    def __init__(self, db, distance=DEFAULT_DISTANCE):
        super().__init__(db)
        self.group_params = None
        self.group_index = None
        self.tree = face_tree(self.raw_faces)
        self.by_path = {item["path"]: item for item in self.items}
        self.regroup(distance)

    def merge(self, batch):
        replaced = [
            (self.by_path[item["path"]], item)
            for item in batch.items if item["path"] in self.by_path
        ]
        self.by_path.update((item["path"], item) for item in batch.items)
        self.features.update(batch.features)
        self.update_tags(batch.items)
        if replaced:
            self.items = sorted(self.by_path.values(), key=lambda i: i["title"].casefold())
            if any(
                old["media"] != new["media"] or old["sample_times"] != new["sample_times"]
                for old, new in replaced
            ):
                self.features = {i["media"]: self.features[i["media"]] for i in self.items}
                self.group_params = None
            self.summarize()
            return
        self.items.extend(batch.items)
        self.items.sort(key=lambda i: i["title"].casefold())
        self.palettes.update(batch.palettes)
        self.quality_counts.update(batch.quality_counts)
        for label, entry in batch.label_index.items():
            if label in self.label_index:
                previous = self.label_index[label]
                entry = dict(
                    max((entry, previous), key=lambda e: e["score"]),
                    count=previous["count"] + entry["count"],
                )
            self.label_index[label] = entry

    def regroup(self, distance):
        self.distance = distance
        labels = (
            fcluster(self.tree, distance / 100, criterion="distance")
            if len(self.raw_faces) > 1
            else range(len(self.raw_faces))
        )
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
        self.update_tags(self.items)

    def update_tags(self, items):
        for item in items:
            item["faces"] = self.media_faces[item["media"]]
            item["objects"] = set(item["detections"])
            item["tags"] = ", ".join(
                sorted(item["objects"] | self.names[item["media"]])
            )
            item["search"] = (item["path"] + " " + item["tags"]).casefold()

    def media_for_faces(self, anchors):
        media = set()
        for person in {self.faces[face_id]["person"] for face_id in anchors}:
            media.update(self.people[person])
        return media

    def search(self, q):
        visual = q.order == "Visual clusters"
        grouped = visual or q.show_groups or q.included_groups or q.excluded_groups
        if grouped or q.reference is not None:
            weights = np.repeat(np.float32(q.weights), [96, 48, 48, 21, 5, 1])
        self.group_index = None
        if grouped:
            params = (len(self.items), q.weights, q.eps, q.minimum)
            if params != self.group_params:
                self.groups = VisualGroups(self.items, self.features, q, weights)
                self.group_params = params
            self.group_index = self.groups.named(q.group_names)
            excluded_groups = self.groups.resolve(q.excluded_groups)
            included_groups = self.groups.resolve(q.included_groups) - excluded_groups
            allowed = (included_groups or self.group_index.keys()) - excluded_groups
        terms = q.text.casefold().split()
        included_media = self.media_for_faces(q.included_faces)
        excluded_media = self.media_for_faces(q.excluded_faces)
        require_included = bool(q.included_faces)
        if q.isolated:
            (anchor,) = q.included_faces
            selected = self.faces[anchor]["person"]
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
        items = [
            dict(i, caption="")
            for i in self.items
            if (q.kind == "All media" or q.kind == i["kind"])
            and q.matches_subdirs(i["path"])
            and q.quality.matches(i)
            and (not grouped or self.groups.by_media[str(i["media"])] in allowed)
            and (
                q.orientation == "All"
                or (q.orientation == "Portrait" and i["width"] < i["height"])
                or (q.orientation == "Landscape" and i["width"] >= i["height"])
            )
            and (q.has_faces is None or i["has_faces"] == q.has_faces)
            and i["media"] not in excluded_media
            and (
                not q.included_labels or not q.included_labels.isdisjoint(i["objects"])
            )
            and q.excluded_labels.isdisjoint(i["objects"])
            and (
                not q.included_colors
                or not q.included_colors.isdisjoint(i["color_keys"])
            )
            and q.excluded_colors.isdisjoint(i["color_keys"])
            and (not require_included or i["media"] in included_media)
            and (
                q.face is None or (scores[i["media"]] >= q.threshold) != q.reverse_match
            )
            and all(t in i["search"] for t in terms)
        ]
        if not items:
            return []
        if q.reference is not None:
            matrix = np.array([self.features[i["media"]] for i in items]) * weights
            matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
            vector = self.features[q.reference] * weights
            distances = np.linalg.norm(matrix - vector / np.linalg.norm(vector), axis=1)
            return [
                dict(items[i], caption=f"Distance {distances[i]:.3f}")
                for i in np.argsort(distances, kind="stable")
            ]
        if visual:
            items.sort(key=lambda item: self.groups.rank[item["path"]])
            for item in items:
                key = self.groups.by_media[str(item["media"])]
                item["caption"] = self.group_index[key]["title"]
            return items
        if q.face is not None and not q.reverse_match:
            for i in items:
                i["caption"] = f"Cosine {scores[i['media']]:.3f}"
            if q.order == "Name":
                items.sort(key=lambda i: -scores[i["media"]])
        if q.order == "Hue":
            items.sort(key=lambda i: rgb_to_hsv(*i["colors"][0])[0])
        elif q.order == "Brightness":
            items.sort(key=lambda i: self.features[i["media"]][-6])
        elif q.order in ("Newest", "Largest"):
            key = "modified" if q.order == "Newest" else "size"
            items.sort(key=lambda i: -i[key])
        return items
