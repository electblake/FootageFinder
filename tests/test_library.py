import os
import shutil
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

import av
import numpy as np
from PIL import Image

from footagefinder.catalog import DATA, Catalog, discover, features, segment_frame
from footagefinder.models import Models, OBJECT_MODEL
from footagefinder.search import Library, Query


def write_clip(path):
    with av.open(str(path), "w") as output:
        stream = output.add_stream("mpeg4", rate=2)
        stream.cctx.width, stream.cctx.height = 160, 120
        stream.cctx.pix_fmt = "yuv420p"
        for i in range(14):
            color = "green" if i == 7 else "red" if i < 7 else "blue"
            image = Image.new("RGB", (160, 120), color)
            for packet in stream.encode(av.VideoFrame.from_image(image)):
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)


class LibraryTest(unittest.TestCase):
    def test_segmentation_coefficients_are_not_label_scores(self):
        models = Models(Path("."))
        models.active_model = "parse.onnx"
        models.labels = {0: "hat", 1: "shirt"}
        models.yolo = Mock()
        rows = np.array([[320, 320, 40, 40, 0.1, 0.9, 4], [100, 100, 20, 20, 0.1, 0.1, 5]], "f")
        with patch("footagefinder.models.infer", return_value=[rows.T[None]]):
            results = list(models.objects(np.zeros((640, 640, 3), "uint8"), models.active_model))
        self.assertEqual([label for label, score, box in results], ["Shirt"])

    def test_nonrecursive_discovery_skips_subdirectories(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        child = root / "child"
        child.mkdir()
        (root / "photo.jpg").touch()
        (child / "clip.mp4").touch()
        with patch("footagefinder.catalog.os.scandir", wraps=os.scandir) as scan:
            paths = [path for path, _ in discover(root, Event(), recursive=False)]
            scan.assert_called_once_with(root)
        self.assertEqual(paths, [root / "photo.jpg"])

    def test_video_processors_use_only_missing_samples(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        write_clip(root / "clip.mp4")
        catalog = Catalog(root / "data")
        self.addCleanup(catalog.db.close)
        catalog.models = Mock()
        catalog.models.faces.return_value = ()
        catalog.models.objects.return_value = ()

        def process(processors, frames):
            catalog.processors = processors
            catalog.scan([root], lambda *_: None, Event(), frames)
            return catalog.models.faces.call_count, catalog.models.objects.call_count

        self.assertEqual(process({"faces"}, 1), (1, 0))
        self.assertEqual(process(set(), 3), (1, 0))
        self.assertEqual(process({"objects"}, 3), (1, 3))
        self.assertEqual(process({"faces"}, 3), (3, 3))
        self.assertEqual(process({"objects"}, 1), (3, 3))

    def test_auto_detection_skips_completed_samples_after_settings_change(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        write_clip(root / "clip.mp4")
        Image.new("RGB", (96, 96), "red").save(root / "still.png")
        catalog = Catalog(root / "data")
        self.addCleanup(catalog.db.close)
        catalog.models = Mock()
        catalog.models.faces.return_value = ()
        catalog.models.objects.return_value = ()

        def scan(frames):
            catalog.scan([root], lambda *_: None, Event(), frames)
            return catalog.models.faces.call_count, catalog.models.objects.call_count

        self.assertEqual(scan(1), (2, 2))
        catalog.missing_only = True
        catalog.object_model = "yolo11n.onnx"
        catalog.face_confidence = 0.2
        self.assertEqual(scan(1), (2, 2))
        self.assertEqual(scan(3), (4, 4))
        self.assertEqual(scan(3), (4, 4))
        catalog.missing_only = False
        self.assertEqual(scan(3), (6, 6))

    def test_face_confidence_across_scans(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        write_clip(root / "clip.mp4")
        Image.new("RGB", (96, 96), "red").save(root / "still.png")
        catalog = Catalog(root / "data")
        self.addCleanup(catalog.db.close)
        catalog.models = Mock()
        catalog.models.objects.return_value = ()

        def faces(rgb, threshold, previous):
            for score, vector in zip((0.8, float(np.float32(0.45))), np.eye(2, dtype="f")):
                if threshold < score and (previous is None or score <= previous):
                    yield rgb, vector, score, [1, 2, 3, 4]

        catalog.models.faces.side_effect = faces

        def scan(confidence):
            catalog.face_confidence = confidence
            catalog.scan([root], lambda *_: None, Event(), 3)
            return Library(catalog.db)

        self.assertEqual(len(scan(0.55).faces), 4)
        catalog.name_group([1], "Alex")
        self.assertEqual(len(scan(0.9).search(Query(has_faces=False))), 2)
        self.assertEqual(catalog.models.faces.call_count, 4)
        self.assertEqual(len(scan(0.4).faces), 8)
        self.assertEqual(scan(0.55).faces[1]["title"], "Alex")
        self.assertEqual(len(scan(0.45).faces), 4)
        self.assertEqual(len(scan(0.4).faces), 8)
        self.assertEqual(catalog.models.faces.call_count, 8)
        self.assertEqual(catalog.models.objects.call_count, 4)

    def test_model_runs_per_frame_and_label_union(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        write_clip(root / "clip.mp4")
        Image.new("RGB", (96, 96), "red").save(root / "still.png")
        catalog = Catalog(root / "data")
        self.addCleanup(catalog.db.close)
        catalog.models = Mock()
        catalog.models.faces.return_value = ()
        box = [1, 2, 3, 4]
        second = "yolo11n.onnx"
        catalog.models.objects.side_effect = lambda rgb, model: (
            [("Person", 0.65, box), ("Person", 0.5, box), ("Human face", 0.9, box)]
            if model == OBJECT_MODEL
            else [("Person", 0.85, box), ("Tie", 0.6, box)]
        )

        def scan(model, frames):
            catalog.object_model = model
            return catalog.scan([root], lambda *_: None, Event(), frames)

        self.assertEqual(scan(OBJECT_MODEL, 1), 2)
        self.assertEqual(scan(second, 3), 2)
        self.assertEqual(scan(second, 3), 0)
        self.assertEqual(scan(OBJECT_MODEL, 3), 1)
        self.assertEqual(scan(second, 3), 0)
        self.assertEqual(catalog.models.objects.call_count, 8)
        self.assertEqual(catalog.models.faces.call_count, 4)
        library = Library(catalog.db)
        self.assertEqual(library.label_index["Person"]["count"], 2)
        for item in library.items:
            self.assertEqual(set(item["object_models"]), {OBJECT_MODEL, second})
            self.assertEqual(
                item["detections"], {"Person": 0.85, "Human face": 0.9, "Tie": 0.6}
            )
            self.assertEqual(
                item["label_hits"]["Person"][0], 6 if item["kind"] == "Video" else 2
            )
        (movie,) = library.search(Query(kind="Video"))
        self.assertFalse(
            catalog.relabel(movie["media"], root / "offline.mp4", "Video", second)
        )
        self.assertEqual(catalog.models.objects.call_count, 8)
        (refreshed,) = Library(catalog.db).search(Query(kind="Video"))
        self.assertEqual(refreshed["detections"], movie["detections"])
        self.assertEqual(refreshed["label_hits"], movie["label_hits"])

    def test_orientation_by_media_type(self):
        with TemporaryDirectory() as folder:
            db = Catalog(Path(folder)).db
            for kind in ("Image", "Video"):
                for width in (99, 100, 101):
                    media = db.execute(
                        "INSERT INTO media(kind,width,height,palette,features) VALUES(?,?,100,'[]',?)",
                        (kind, width, bytes(876)),
                    ).lastrowid
                    path = f"{kind}-{width}"
                    db.execute(
                        "INSERT INTO files(path,media) VALUES(?,?)", (path, media)
                    )
                    db.execute("INSERT INTO scope VALUES(?)", (path,))
            library = Library(db)
            self.assertEqual(len(library.search(Query())), 6)
            for kind in ("Image", "Video"):
                for orientation, widths in (
                    ("Portrait", [99]),
                    ("Landscape", [100, 101]),
                ):
                    items = library.search(Query(kind=kind, orientation=orientation))
                    self.assertEqual(sorted(i["width"] for i in items), widths)
            db.close()

    def test_segment_midpoints_and_resampling(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            data = root / "data"
            data.mkdir()
            shutil.copyfile(DATA / OBJECT_MODEL, data / OBJECT_MODEL)
            path = root / "segments.mp4"
            with av.open(str(path), "w") as output:
                stream = output.add_stream("mpeg4", rate=10)
                stream.cctx.width, stream.cctx.height = 160, 120
                stream.cctx.pix_fmt = "yuv420p"
                for i in range(60):
                    image = Image.new(
                        "RGB", (160, 120), ("red", "green", "blue")[i // 20]
                    )
                    for packet in stream.encode(av.VideoFrame.from_image(image)):
                        output.mux(packet)
                for packet in stream.encode():
                    output.mux(packet)

            with av.open(str(path)) as video:
                stream = video.streams.video[0]
                for count, expected in [
                    (1, [3]),
                    (2, [1.5, 4.5]),
                    (3, [1, 3, 5]),
                    (10, [0.3, 0.9, 1.5, 2.1, 2.7, 3.3, 3.9, 4.5, 5.1, 5.7]),
                ]:
                    times = [
                        segment_frame(video, stream, i, count)[1] for i in range(count)
                    ]
                    self.assertEqual(times, expected)

            c = Catalog(data)

            def scan(n):
                return c.scan([root], lambda *_: None, Event(), n)

            self.assertEqual(scan(1), 1)
            (original,) = Library(c.db).items
            media = original["media"]
            self.assertEqual(scan(3), 1)
            self.assertEqual(scan(3), 0)
            c.db.execute(
                "INSERT INTO objects VALUES(?,1,'Dress',0.9,'[]',?)",
                (media, OBJECT_MODEL),
            )
            c.db.execute(
                "INSERT INTO objects VALUES(?,5,'Jeans',0.8,'[]',?)",
                (media, OBJECT_MODEL),
            )
            lib = Library(c.db)
            (movie,) = lib.items
            self.assertEqual(movie["media"], media)
            self.assertEqual(movie["sample_times"], [1.0, 3.0, 5.0])
            self.assertTrue({"Dress", "Jeans"} <= movie["objects"])
            c.db.execute(
                "INSERT INTO faces(media,seconds,score,embedding) VALUES(?,1,1,?)",
                (media, np.float32([1, 0]).tobytes()),
            )
            face_id = c.db.execute(
                "SELECT id FROM faces WHERE media=?", (media,)
            ).fetchone()[0]
            c.name_group([face_id], "Test identity")
            self.assertEqual(
                len(Library(c.db).search(Query(included_faces=(face_id,)))), 1
            )
            vectors = [
                np.frombuffer(row[0], "f")
                for row in c.db.execute(
                    "SELECT features FROM video_frames ORDER BY seconds"
                )
            ]
            self.assertEqual(len(vectors), 3)
            np.testing.assert_allclose(lib.features[media], np.mean(vectors, axis=0))
            self.assertEqual(scan(2), 1)
            (movie,) = Library(c.db).items
            self.assertEqual(movie["sample_times"], [1.5, 4.5])
            self.assertTrue(movie["objects"].isdisjoint({"Dress", "Jeans"}))
            self.assertNotIn(face_id, Library(c.db).faces)
            self.assertEqual(scan(3), 1)
            self.assertEqual(Library(c.db).faces[face_id]["title"], "Test identity")
            self.assertFalse(c.relabel(media, root / "offline.mp4", "Video"))
            self.assertTrue(
                c.db.execute(
                    "SELECT 1 FROM objects WHERE label IN ('Dress','Jeans')"
                ).fetchone()
            )
            self.assertEqual(scan(1), 1)
            (movie,) = Library(c.db).items
            self.assertEqual(movie["thumb"], original["thumb"])
            self.assertEqual(movie["sample_times"], [3.0])
            c.db.close()

    def test_face_distance_and_names(self):
        with TemporaryDirectory() as folder:
            catalog = Catalog(Path(folder))
            db = catalog.db
            for i, vector in enumerate(((1, 0), (0.8, 0.6), (0, 1)), 1):
                db.execute(
                    "INSERT INTO media(id,kind,palette,features) VALUES(?, 'Image', '[]', ?)",
                    (i, bytes(876)),
                )
                db.execute("INSERT INTO files(path,media) VALUES(?,?)", (str(i), i))
                db.execute("INSERT INTO scope VALUES(?)", (str(i),))
                db.execute(
                    "INSERT INTO faces(media,score,seconds,embedding) VALUES(?,?,0,?)",
                    (i, 0.6 + i / 10, np.float32(vector).tobytes()),
                )
            catalog.name_group([1], "Alex")
            catalog.name_group([2], "Sam")
            library = Library(db, 10)
            self.assertEqual(len(library.identities), 3)
            self.assertEqual(len(library.search(Query(has_faces=True))), 3)
            self.assertEqual(library.search(Query(has_faces=False)), [])
            changes = db.total_changes
            library.regroup(30)
            self.assertEqual(len(library.identities), 2)
            self.assertEqual(library.identities[0]["title"], "Alex / Sam")
            self.assertEqual(len(library.search(Query(included_faces=(1,)))), 2)
            self.assertEqual(len(library.search(Query(text="Alex"))), 2)
            self.assertEqual(
                [i["media"] for i in library.search(Query(excluded_faces=(2,)))], [3]
            )
            self.assertEqual(library.search(Query(excluded_faces=(2, 3))), [])
            self.assertEqual(
                len(library.search(Query(included_faces=(1,), excluded_faces=(3,)))), 2
            )
            library.regroup(10)
            self.assertEqual(len(library.search(Query(excluded_faces=(2,)))), 2)
            self.assertEqual(
                [i["media"] for i in library.search(Query(included_faces=(1, 3)))],
                [1, 3],
            )
            self.assertEqual(library.faces[2]["title"], "Sam")
            self.assertEqual(len(library.search(Query(text="Alex"))), 1)
            self.assertEqual(db.total_changes, changes)
            db.close()

    def test_scope_reuse_and_video(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            data = root / "data"
            data.mkdir()
            shutil.copyfile(DATA / OBJECT_MODEL, data / OBJECT_MODEL)
            parent = root / "project"
            child = parent / "photos"
            child.mkdir(parents=True)
            still = child / "one.png"
            Image.new("RGB", (180, 100), "red").save(still)
            copy = parent / "copy.png"
            shutil.copyfile(still, copy)
            video = parent / "video.mp4"
            write_clip(video)
            with av.open(str(video)) as container:
                stream = container.streams.video[0]
                frame, timestamp = segment_frame(container, stream, 0, 1)
                self.assertEqual(timestamp, 3.5)
                self.assertGreater(frame.to_image().getpixel((0, 0))[1], 115)
            c = Catalog(data)
            progress = []

            def scan(*roots):
                return c.scan(roots, lambda *args: progress.append(args), Event())

            self.assertEqual(scan(child), 1)
            self.assertEqual(len(c.models.labels), 601)
            self.assertIn("Human face", c.models.labels.values())
            self.assertEqual(scan(child, parent), 1)
            self.assertEqual(progress[-1], (3, 3, 1))
            library = Library(c.db)
            self.assertEqual(len(library.items), 3)
            self.assertEqual(library.search(Query(has_faces=True)), [])
            self.assertEqual(len(library.search(Query(has_faces=False))), 3)
            (movie,) = library.search(Query(kind="Video"))
            self.assertEqual(movie["sample_times"], [3.5])
            (stored,) = c.db.execute(
                "SELECT seconds,image FROM video_frames"
            ).fetchall()
            self.assertEqual(stored["seconds"], 3.5)
            with Image.open(BytesIO(stored["image"])) as saved:
                np.testing.assert_array_equal(
                    library.features[movie["media"]], features(saved)
                )
            with Image.open(BytesIO(movie["thumb"])) as preview:
                self.assertGreater(preview.getpixel((0, 0))[1], 115)
            self.assertGreater(movie["colors"][0][1], 115)
            c.db.executemany(
                "INSERT INTO objects VALUES(?,?,?,?,?,?)",
                [
                    (movie["media"], 3.5, "Dress", 0.6, "[]", OBJECT_MODEL),
                    (movie["media"], 3.5, "Dress", 0.9, "[]", OBJECT_MODEL),
                    (movie["media"], 3.5, "Jeans", 0.7, "[]", OBJECT_MODEL),
                ],
            )
            labeled = Library(c.db)
            self.assertEqual(labeled.label_index["Dress"]["count"], 1)
            self.assertEqual(labeled.label_index["Dress"]["score"], 0.9)
            self.assertEqual(
                len(labeled.search(Query(included_labels={"Dress", "Jeans"}))), 1
            )
            self.assertEqual(
                labeled.search(
                    Query(included_labels={"Dress"}, excluded_labels={"Jeans"})
                ),
                [],
            )
            # Relabeling must only read the saved frame, even when the original is offline.
            c.models.objects = Mock(return_value=[("Tie", 0.85, [0, 0, 1, 1])])
            c.relabel(
                movie["media"],
                parent / "unavailable.mp4",
                movie["kind"],
                "yolo11n.onnx",
            )
            labeled.load_labels(c.db)
            labeled.update_tags(labeled.items)
            self.assertIn("Dress", labeled.label_index)
            self.assertIn("Tie", labeled.label_index)
            self.assertEqual(len(labeled.search(Query(included_labels={"Jeans"}))), 1)
            self.assertAlmostEqual(movie["duration"], 7.0)
            self.assertEqual(len(library.features[movie["media"]]), 219)
            self.assertEqual(len(library.search(Query(text="one"))), 1)
            ordered = library.search(
                Query(order="Visual clusters", minimum=2, eps=0.01)
            )
            self.assertEqual(
                [i["caption"] for i in ordered], ["Group 1", "Group 1", "Ungrouped"]
            )
            c.db.commit()
            c.db.close()
            c = Catalog(data)
            self.assertEqual(scan(parent), 0)
            self.assertNotIn("models", vars(c))
            self.assertEqual(
                c.db.execute(
                    "SELECT count(*) FROM object_runs WHERE model=?", (OBJECT_MODEL,)
                ).fetchone()[0],
                2,
            )
            self.assertEqual(c.scan([parent], lambda *_: None, Event(), 3), 1)
            self.assertEqual(c.scan([parent], lambda *_: None, Event(), 3), 0)
            self.assertEqual(scan(parent), 1)
            self.assertEqual(scan(child), 0)
            self.assertEqual(len(Library(c.db).items), 1)
            Image.new("RGB", (70, 100), "green").save(still)
            self.assertEqual(scan(parent), 1)
            self.assertEqual(c.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            c.db.close()
