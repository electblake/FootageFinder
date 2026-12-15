import json
from collections import defaultdict
from colorsys import rgb_to_hsv
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage
from sklearn.cluster import DBSCAN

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
    starred: bool = False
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
    all_frames: bool = False
    excluded_faces: tuple[int, ...] = ()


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
        eps=query.eps, min_samples=query.minimum, metric="euclidean"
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


class Library:
    def __init__(self, db, distance=DEFAULT_DISTANCE):
        self.raw_faces = [
            dict(row)
            for row in db.execute("""
            SELECT faces.*, people.name FROM faces JOIN visible USING(media)
            LEFT JOIN people ON people.id=faces.person ORDER BY faces.id""")
        ]
        if len(self.raw_faces) > 1:
            vectors = np.stack(
                [np.frombuffer(f["embedding"], "f") for f in self.raw_faces]
            )
            self.tree = linkage(vectors, method="average", metric="cosine")
        self.items = []
        self.features = {}
        rows = db.execute("""SELECT files.*,m.kind,m.width,m.height,m.duration,m.thumb,
                m.features,m.palette,m.starred FROM scope JOIN files USING(path)
                JOIN media m ON files.media=m.id""")
        for row in rows:
            item = dict(row)
            media = item["media"]
            self.features[media] = np.frombuffer(item.pop("features"), "f")
            item["title"] = Path(item["path"]).name
            item["colors"] = json.loads(item["palette"])
            self.items.append(item)
        self.items.sort(key=lambda i: i["title"].casefold())
        self.load_labels(db)
        self.regroup(distance)

    def load_labels(self, db):
        self.label_index = [{}, {}]
        detections = defaultdict(dict)
        for media, label, cover, best in db.execute(
            """SELECT media,label,max(CASE WHEN seconds=0 THEN score END),max(score)
            FROM objects JOIN visible USING(media) GROUP BY media,label"""
        ):
            detections[media][label] = (cover, best)
        for item in self.items:
            item["detections"] = detections[item["media"]]
            for label, scores in item["detections"].items():
                for index, score in zip(self.label_index, scores, strict=True):
                    if score is not None:
                        entry = index.setdefault(
                            label, {"count": 0, "score": score, "thumb": item["thumb"]}
                        )
                        entry["count"] += 1
                        if score > entry["score"]:
                            entry.update(score=score, thumb=item["thumb"])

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
        names = defaultdict(set)
        for group in groups.values():
            person = group[0]["id"]
            saved = sorted({f["name"] for f in group if f["name"]})
            title = " / ".join(saved) if saved else f"ID {person}"
            members = {f["media"] for f in group}
            self.people[person] = members
            for face in group:
                self.faces[face["id"]] = dict(face, person=person, title=title)
                names[face["media"]].add(title)
            portrait = max(group, key=lambda f: f["score"])
            self.identities.append(dict(self.faces[portrait["id"]], count=len(members)))
        self.identities.sort(key=lambda i: -i["count"])
        self.names = names
        self.set_label_source(False)

    def set_label_source(self, all_frames):
        self.all_frames = all_frames
        for item in self.items:
            item["objects"] = {
                label
                for label, scores in item["detections"].items()
                if scores[all_frames] is not None
            }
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
        if q.all_frames != self.all_frames:
            self.set_label_source(q.all_frames)
        terms = q.text.casefold().split()
        included_media = self.media_for_faces(q.included_faces)
        excluded_media = self.media_for_faces(q.excluded_faces)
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
            and i["media"] not in excluded_media
            and (
                not q.included_labels or not q.included_labels.isdisjoint(i["objects"])
            )
            and q.excluded_labels.isdisjoint(i["objects"])
            and (not q.starred or i["starred"])
            and (not q.included_faces or i["media"] in included_media)
            and (q.face is None or scores[i["media"]] >= q.threshold)
            and all(t in i["search"] for t in terms)
        ]
        if not items:
            return []
        if q.reference is not None or q.order == "Visual clusters":
            weights = np.repeat(np.float32(q.weights), [96, 48, 48, 21, 5, 1])
            matrix = np.array([self.features[i["media"]] for i in items]) * weights
            matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
            if q.reference is not None:
                vector = self.features[q.reference] * weights
                distances = np.linalg.norm(
                    matrix - vector / np.linalg.norm(vector), axis=1
                )
                order = [
                    (i, f"Distance {distances[i]:.3f}")
                    for i in np.argsort(distances, kind="stable")
                ]
            else:
                order = clusters(matrix, q)
            return [dict(items[i], caption=caption) for i, caption in order]
        if q.face is not None:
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
