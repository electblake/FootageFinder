import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

from footagefinder.cache import clear_cache
from footagefinder.catalog import DATA, Catalog, Target, still_image
from footagefinder.models import Models
from footagefinder.search import Library, Query
from footagefinder.skin_tones import (
    MATCH_OPTIONS, SECTIONS, filter_skin_options, SAMPLE_VERSION, SKIN_MODEL, SWATCHES, Sampling, SkinSample, match_color, sample_faces,
)
from test_library import write_clip


def codes(sample):
    return cv2.imdecode(np.frombuffer(sample.mask, np.uint8), cv2.IMREAD_GRAYSCALE)


class SkinTests(unittest.TestCase):
    def test_refined_face_keeps_source_coordinates_and_identity(self):
        model = Models(DATA)
        model.active_model = SKIN_MODEL
        image = np.zeros((120, 160, 3), np.uint8)
        sparse = SkinSample(None, .7, None, (80, 60, 24, 30), b"", 3, "Too few usable facial pixels")
        detailed = SkinSample((180, 133, 120), .8, b"", (12, 15, 24, 30), b"", 32, "")
        neighbor = SkinSample((150, 101, 90), .95, b"", (0, 0, 12, 10), b"", 15, "")
        with patch.object(model, "measure_face_segments", side_effect=[
            ([], [sparse]), ([], [neighbor, detailed])
        ]) as measure:
            _, (result,) = model.face_segments(image, SKIN_MODEL)
        self.assertEqual(measure.call_args.args[0].shape, (60, 48, 3))
        self.assertEqual(result.box, sparse.box)
        self.assertEqual(result.rgb, detailed.rgb)
        self.assertEqual(result.score, sparse.score)
        phone = ("Phone", .9, sparse.box)
        with patch.object(model, "measure_face_segments", return_value=([phone], [sparse])) as measure:
            self.assertEqual(model.face_segments(image, SKIN_MODEL)[1], [sparse])
            measure.assert_called_once()
        with patch.object(model, "measure_face_segments", side_effect=[
            ([], [sparse]), ([], [neighbor])
        ]):
            self.assertEqual(model.face_segments(image, SKIN_MODEL)[1], [sparse])

    def test_chart_sections_and_counts(self):
        files = [dict(skin_tones=(key,)) for key in SWATCHES]
        self.assertEqual(len(files), 24)
        self.assertEqual(MATCH_OPTIONS["Medium-Light Olive"], MATCH_OPTIONS["Light-Medium Olive"])
        self.assertEqual([len(options) for options in SECTIONS.values()], [7, 7, 5])
        for match, options in MATCH_OPTIONS.items():
            self.assertEqual(len(options), 3)
            for key, choices in zip(options, SECTIONS.values(), strict=True):
                self.assertIn(key, choices)
            self.assertTrue(match.endswith(options[2]))
        for key in SECTIONS["Undertone"]:
            hits, counts = filter_skin_options(files, {key}, set())
            self.assertEqual({i["skin_tones"][0] for i in hits}, {k for k in SWATCHES if k.endswith(key)})
            self.assertEqual(counts[key], len(hits))
        hits, counts = filter_skin_options(files, {"Fair", "Light", "Cool"}, set())
        self.assertEqual([i["skin_tones"][0] for i in hits], ["Fair Cool", "Light Cool"])
        self.assertEqual(counts["Warm"], 2)
        self.assertEqual(counts["Dark"], 1)
        hits, _ = filter_skin_options(files, {"Tan / Caramel / Honey", "Golden"}, set())
        self.assertEqual(hits, [dict(skin_tones=("Tan Golden",))])
        hits, _ = filter_skin_options(files, {"Light Medium"}, {"Olive"})
        self.assertEqual(len(hits), 4)

    def test_one_closest_tone_for_every_color(self):
        self.assertEqual(match_color((205, 161, 143)), "Medium Neutral")
        self.assertEqual(match_color((183, 150, 136)), "Medium Olive")
        self.assertIn(match_color((0, 0, 0)), SWATCHES)

    def test_chart_and_rotated_photo(self):
        model = Models(DATA)
        sheet = Image.open(Path(__file__).with_name("skin-tone-portraits.jpg"))
        self.addCleanup(sheet.close)
        for i, expected in [(12, "Medium Warm"), (13, "Medium Neutral"),
                            (14, "Medium Olive"), (19, "Dark Cool")]:
            row, col = divmod(i, 6)
            width = (115, 118, 130, 139)[row]
            photo = sheet.crop((col * 140, row * 176, col * 140 + width, (row + 1) * 176))
            pixels = np.asarray(photo)
            _, (sample,) = model.face_segments(pixels, SKIN_MODEL)
            self.assertEqual(match_color(sample.rgb), expected)
            self.check_pixels(pixels, sample)
        path = Path(self.enterContext(TemporaryDirectory())) / "portrait.jpg"
        exif = Image.Exif()
        exif[274] = 6
        photo.transpose(Image.Transpose.ROTATE_90).save(path, quality=98, exif=exif)
        pixels = np.asarray(still_image(path))
        _, (sample,) = model.face_segments(pixels, SKIN_MODEL)
        self.assertEqual(match_color(sample.rgb), "Dark Cool")
        self.check_pixels(pixels, sample)

    def check_pixels(self, image, sample):
        x, y, w, h = sample.box
        selected = image[y:y+h, x:x+w][codes(sample) >= 2]
        self.assertEqual(len(selected), sample.count)
        self.assertEqual(tuple(np.rint(np.median(selected, axis=0))), sample.rgb)

    def test_regions_occlusion_scale_and_lighting(self):
        # A tilted face on a wide letterboxed frame, with one cheek covered.
        rgb = np.full((160, 320, 3), 245, np.uint8)
        rgb[20:150, 90:210] = (205, 161, 143)
        rgb[75:111, 90:139] = (128, 80, 75)
        rgb[48:55, 136:152] = 4
        rgb[98:125, 164:172] = 12
        box = (90, 20, 120, 130)
        prototype = np.ones((1, 160, 160), np.float32)
        info = (np.ones(1, np.float32), 2, (0, 160))
        detections = [("Face", .99, box, info), ("Hand", .97, (90, 75, 49, 36), info),
                      ("Neck", .98, (100, 136, 100, 13), info)]

        def sample(minimum=32):
            return list(sample_faces(rgb, detections, prototype, 2, (0, 160),
                                     Sampling(.35, minimum)))[0]

        covered = list(sample_faces(rgb, detections, prototype, 2, (0, 160),
                                    Sampling(), [(90, 20, 120, 130)]))
        self.assertIsNone(covered[0].rgb)
        before = sample()
        self.check_pixels(rgb, before)
        mask = codes(before)
        self.assertEqual(set(np.unique(mask)), {1, 2, 4})
        self.assertFalse((mask[55:91, :49] >= 2).any())
        self.assertFalse((mask[28:35, 46:62] >= 2).any())
        self.assertFalse((mask[78:105, 74:82] >= 2).any())
        rgb[:, :90] = 0
        rgb[:, 210:] = 0
        self.assertEqual(sample().rgb, before.rgb)
        self.assertIsNone(sample(100000).rgb)
        detections.append(("Face", .8, (150, 20, 110, 125), info))
        self.assertFalse((codes(sample())[:, 60:] >= 2).any())

    def test_skin_faces_and_frames(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        photo, clip = root / "two.jpg", root / "two.mp4"
        Image.new("RGB", (160, 120), "red").save(photo)
        write_clip(clip)
        c = Catalog(root)
        self.addCleanup(c.db.close)
        c.processors = set()
        c.scan([root], lambda *_: None, Event(), 2)
        db = c.db
        a, b = (10, 10, 40, 60), (90, 10, 40, 60)
        first = SkinSample((205, 161, 143), .8, b"a", a, b"a", 50, "")
        second = SkinSample((110, 87, 88), .9, b"b", b, b"b", 60, "")
        crop = np.zeros((10, 10, 3), np.uint8)
        frame = (120, 160)
        with db:
            for media, path in db.execute("SELECT media,path FROM files").fetchall():
                video = path == str(clip)
                for n, (seconds, _) in enumerate(c.pending_skin_tones(media, video)):
                    samples = [[first], [second]][n] if video else [first, second]
                    c.save_skin_tones(Target(media, Path(path), seconds, video), frame, samples)
                    c.save_faces(media, seconds, (1, 1), [
                        (crop, np.eye(2, dtype="f")[int(sample is second)], .96, sample.box)
                        for sample in samples
                    ])
        lib = Library(db)
        anchor = next(i for i, face in lib.faces.items() if json.loads(face["box"])[0] == 10)
        media = lib.search(Query(included_faces=(anchor,)))
        self.assertEqual(len(media), 2)
        self.assertEqual(lib.skin_summary["Medium"], 2)
        for item in media:
            self.assertEqual(item["skin_sample"]["rgb"], first.rgb)
            self.assertEqual(len(item["observations"]), 1)
        for kind in ("Image", "Video"):
            hits = lib.search(Query(kind=kind))
            self.assertEqual(len(hits), 1)
            self.assertEqual(lib.skin_summary["Deep"], 1)
        lib.search(Query(skin_threshold=.91))
        self.assertFalse(lib.skin_summary)
        deep = frozenset({"Deep"})
        self.assertFalse(lib.search(Query(included_faces=(anchor,), included_skin_tones=deep)))
        self.assertEqual(len(lib.search(Query(included_faces=(anchor,), excluded_skin_tones=deep))), 2)
        self.assertEqual(len(lib.search(Query(included_skin_tones=deep))), 2)
        with db:
            db.execute("""INSERT INTO faces(media,seconds,score,box,crop,embedding)
                        SELECT media,seconds,score,box,crop,embedding FROM faces WHERE id=?""", (anchor,))
        ambiguous = Library(db)
        self.assertEqual(len(ambiguous.search(Query(included_faces=(anchor,),
                             included_skin_tones=frozenset({"Medium"})))), 1)
        lib.regroup(100)
        self.assertEqual(len(lib.search(Query(included_faces=(anchor,), included_skin_tones=deep))), 2)
        self.assertEqual(db.execute("SELECT count(*) FROM skin_runs WHERE version=?", (SAMPLE_VERSION,)).fetchone()[0], 3)
        clear_cache(c, "Label and segment detections")
        self.assertEqual(len(Library(db).search(Query(included_skin_tones=deep))), 2)
        c.processors = {"objects"}
        c.object_model = SKIN_MODEL
        with patch.object(c.models, "objects", return_value=[("Face", .9, a)]):
            c.scan([root], lambda *_: None, Event(), 2)
        self.assertEqual(len(Library(db).search(Query(included_skin_tones=deep))), 2)
        c.processors = {"skin_tones"}
        with patch.object(c.models, "face_segments", return_value=([], [])) as parse:
            c.scan([root], lambda *_: None, Event(), 2)
            self.assertEqual(parse.call_count, 3)
        self.assertFalse(Library(db).search(Query(included_skin_tones=deep)))
        clear_cache(c, "Skin tone samples")
        self.assertEqual(db.execute("SELECT count(*) FROM object_runs").fetchone()[0], 3)
