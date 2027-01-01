"""Filter-panel summaries over a catalog scope, independent of grid pagination."""
from collections import Counter, defaultdict
from os.path import dirname
from dataclasses import dataclass
import json

from .quality import video_keys


@dataclass
class CatalogFacets:
    palettes: Counter
    quality: Counter
    labels: dict
    segments: dict
    censorships: dict
    audio: list
    overlays: list
    file_counts: dict
    raw_faces: list
    no_identity: int
    directories: dict
    reference: int | None = None

    @classmethod
    def read(cls, db, scope, segment_models):
        db.execute("DROP TABLE IF EXISTS temp.browse_media")
        db.execute("CREATE TEMP TABLE browse_media(media INTEGER PRIMARY KEY, files INTEGER NOT NULL)")
        db.execute("INSERT INTO browse_media " + scope.select("media,count(*)") + " GROUP BY media",
                   scope.parameters)
        palettes = Counter()
        for palette, count in db.execute("""
                SELECT m.palette,sum(b.files) FROM browse_media b CROSS JOIN media m ON m.id=b.media
                GROUP BY m.palette"""):
            colors = tuple(dict.fromkeys(f"#{r:02X}{g:02X}{b:02X}" for r, g, b in json.loads(palette)))
            palettes[colors] += count
        quality = Counter()
        for row in db.execute("""
                SELECT width,height,codec,fps,bitrate,sum(b.files) AS files
                FROM video_encoding e JOIN browse_media b USING(media) JOIN media m ON m.id=e.media
                GROUP BY width,height,codec,fps,bitrate"""):
            for key in video_keys(row):
                quality[key] += row["files"]
        labels, segments = {}, {}
        for model, label, media, score, count in db.execute("""
                SELECT o.model,o.label,o.media,max(o.score),b.files
                FROM objects o JOIN browse_media b USING(media) JOIN media m ON m.id=o.media
                WHERE (m.kind='Image' AND o.seconds=0) OR EXISTS (
                    SELECT 1 FROM video_samples v WHERE v.media=o.media AND v.seconds=o.seconds)
                GROUP BY o.model,o.label,o.media ORDER BY o.media"""):
            target = segments if model in segment_models else labels
            index = target.setdefault(model, {})
            if label not in index:
                index[label] = dict(count=0, score=score, preview_media=media)
                if target is labels:
                    index[label]["score_counts"] = Counter()
            entry = index[label]
            entry["count"] += count
            if score > entry["score"]:
                entry.update(score=score, preview_media=media)
            if target is labels:
                entry["score_counts"][score] += count
        for index in (*labels.values(), *segments.values()):
            for entry in index.values():
                entry["thumb"], = db.execute("SELECT thumb FROM media WHERE id=?",
                                             (entry.pop("preview_media"),)).fetchone()
        db.execute("""CREATE TEMP VIEW IF NOT EXISTS browse_frames AS
                SELECT b.media,0 AS seconds,b.files FROM browse_media b CROSS JOIN media m ON m.id=b.media
                WHERE m.kind='Image'
                UNION SELECT b.media,v.seconds,b.files FROM video_samples v JOIN browse_media b USING(media)""")
        censorships = {}
        for model, label, score, files in db.execute("""
                WITH scores AS (
                    SELECT r.model,e.key AS label,r.media,max(e.value) AS score,f.files
                    FROM censorship_runs r JOIN browse_frames f USING(media,seconds), json_each(r.scores) e
                    GROUP BY r.model,e.key,r.media)
                SELECT model,label,score,sum(files) FROM scores GROUP BY model,label,score"""):
            entry = censorships.setdefault(model, {}).setdefault(
                label, dict(score_counts=Counter(), preview_score=0, thumb=None))
            entry["score_counts"][score] = files
        for model, label, score, thumb in db.execute("""
                SELECT p.model,p.label,max(e.value),p.thumb
                FROM censorship_previews p JOIN browse_frames f USING(media,seconds)
                JOIN censorship_runs r USING(media,model,seconds) JOIN json_each(r.scores) e ON e.key=p.label
                WHERE p.thumb IS NOT NULL GROUP BY p.model,p.label"""):
            if score > 0:
                censorships[model][label].update(preview_score=score, thumb=thumb)
        audio = []
        file_counts = {}
        for media, scores, files in db.execute("""
                SELECT a.media,a.scores,b.files FROM audio_runs a JOIN browse_media b USING(media)"""):
            audio.append((media, json.loads(scores)))
            file_counts[media] = files
        overlays = defaultdict(dict)
        for media, template, score, seconds, files in db.execute("""
                SELECT r.media,r.template,max(r.score),r.seconds,f.files FROM overlay_runs r
                JOIN browse_frames f USING(media,seconds) GROUP BY r.media,r.template"""):
            overlays[media][template] = (score, seconds)
            file_counts[media] = files
        faces = [dict(row) for row in db.execute("""
                SELECT faces.*,people.name FROM faces JOIN browse_frames USING(media,seconds)
                LEFT JOIN people ON people.id=faces.person
                WHERE faces.score > face_confidence() ORDER BY faces.id""")]
        media_count, = db.execute("SELECT count(*) FROM browse_media").fetchone()
        no_identity = media_count - len({face["media"] for face in faces})
        db.create_function("browse_directory",1,dirname,deterministic=True)
        directories = dict(db.execute("SELECT browse_directory(path),count(*) FROM files GROUP BY 1"))
        return cls(palettes, quality, labels, segments, censorships, audio, list(overlays.items()),
                   file_counts, faces, no_identity, directories)
