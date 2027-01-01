"""Filtered skin and hair summaries. Count files while reading each media sample once."""
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
import json

from .search import assign_sample_faces
from .skin_tones import SECTIONS, match_color, skin_facet_match


@dataclass
class SampleFacets:
    skin: Counter
    hair: dict
    plan: object

    @classmethod
    def read(cls, db, plan, query, groups, stopped):
        db.execute("CREATE TEMP TABLE IF NOT EXISTS sample_media(media INTEGER PRIMARY KEY,files INTEGER)")
        db.execute("DELETE FROM sample_media")
        db.execute("INSERT INTO sample_media " + plan.select("files.media,count(*)") + """
                AND files.media IN (SELECT media FROM skin_frames UNION SELECT media FROM hair_samples)
                GROUP BY files.media""", plan.parameters)
        selected = [query.included_skin_tones.intersection(keys) for keys in SECTIONS.values()]
        anchors = query.excluded_faces if query.reverse_match else query.included_faces
        people = {groups.faces[key]["person"] for key in anchors if key != -1}
        if query.face is not None and not query.reverse_match:
            people.add(groups.faces[query.face]["person"])
        required = bool(query.included_skin_tones or query.included_hair)
        member_ids = []
        skin = Counter()
        hair = {}
        cursor = db.execute("SELECT media,files FROM sample_media ORDER BY media")
        while not stopped() and (batch := cursor.fetchmany(256)):
            weights = dict(batch)
            ids = json.dumps(list(weights))
            active = """(EXISTS (SELECT 1 FROM media WHERE id=r.media AND kind='Image' AND r.seconds=0)
                       OR EXISTS (SELECT 1 FROM video_samples v WHERE v.media=r.media AND v.seconds=r.seconds))"""
            observations = defaultdict(list)
            for media, seconds, rgb, box, score in db.execute("""
                    SELECT r.media,r.seconds,j.value,f.frame_box,f.score FROM skin_frames r,
                    json_each(r.samples) j LEFT JOIN skin_faces f ON f.media=r.media
                    AND f.seconds=r.seconds AND f.ordinal=j.key
                    WHERE r.media IN (SELECT value FROM json_each(?)) AND """ + active +
                    " ORDER BY r.media,f.score DESC,r.seconds,j.key", (ids,)):
                observations[media].append(dict(seconds=seconds,rgb=tuple(json.loads(rgb)) if rgb else None,
                                                frame_box=json.loads(box) if box else None,score=score))
            samples = defaultdict(list)
            for media, seconds, ordinal, box, shade, rgb, confidence in db.execute("""
                    SELECT r.media,r.seconds,r.ordinal,r.frame_box,r.shade,r.rgb,r.confidence
                    FROM hair_samples r WHERE r.media IN (SELECT value FROM json_each(?)) AND """ + active +
                    " ORDER BY r.media,r.seconds,r.ordinal", (ids,)):
                samples[media].append(dict(seconds=seconds,ordinal=ordinal,frame_box=json.loads(box),
                                           shade=shade,rgb=json.loads(rgb),confidence=confidence))
            for media, weight in weights.items():
                item = dict(observations=observations[media], hair=samples[media])
                if people:
                    item["faces"] = groups.media_faces.get(media, ())
                    assign_sample_faces(item)
                    for key in ("observations", "hair"):
                        item[key] = [sample for sample in item[key] if sample["face_id"] is not None
                                     and groups.faces[sample["face_id"]]["person"] in people]
                best = next((s for s in item["observations"] if s["rgb"] is not None and
                             (not query.skin_threshold or s["score"] is not None and s["score"] >= query.skin_threshold)), None)
                visible, keys = skin_facet_match(match_color(best["rgb"]) if best else None, selected,
                                                 query.excluded_skin_tones)
                for key in keys:
                    skin[key] += weight
                if visible:
                    shades = set()
                    for sample in item["hair"]:
                        key = sample["shade"]
                        entry = hair.setdefault(key, dict(count=0,confidence=-1,media_counts={}))
                        if key not in shades:
                            entry["count"] += weight
                            entry["media_counts"][media] = weight
                            shades.add(key)
                        if sample["confidence"] > entry["confidence"]:
                            entry.update(confidence=sample["confidence"], rgb=sample["rgb"],
                                         preview=(media,sample["seconds"],sample["ordinal"]))
                    visible = (not query.included_hair or not query.included_hair.isdisjoint(shades)
                               ) and query.excluded_hair.isdisjoint(shades)
                if bool(visible) == required:
                    member_ids.append(media)
        for entry in hair.values():
            entry["thumb"], = db.execute("SELECT preview FROM hair_samples WHERE media=? AND seconds=? AND ordinal=?",
                                         entry.pop("preview")).fetchone()
        if required or member_ids:
            op = "IN" if required else "NOT IN"
            plan = replace(plan,predicate=plan.predicate + f" AND files.media {op} (SELECT value FROM json_each(?))",
                           parameters=(*plan.parameters,json.dumps(member_ids)))
        return cls(skin, hair, plan)
