import json
import os
import shutil
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import av
import numpy as np
from PIL import Image

from footagefinder.catalog import DATA, Catalog, InvalidMedia, censorship_preview, discover, discover_listing, discover_sources, features, frame_image, segment_frame, video_encoding
from footagefinder.depth import depth_profile
from footagefinder.models import Models, OBJECT_MODEL, YoloRun, export_detector
from footagefinder.search import Batch, Library, PoseTree, Query, VisualNeighborCache, clusters, neighborhoods, squared_distances, walk


def standing_pose():
    xy = [(40, 8), (38, 7), (42, 7), (36, 8), (44, 8),
          (32, 18), (48, 18), (30, 30), (50, 30), (29, 42), (51, 42),
          (34, 40), (46, 40), (33, 56), (47, 56), (32, 73), (48, 73)]
    return np.array([(x, y, .95) for x, y in xy], dtype="f")


def raised_arm():
    pose = standing_pose()
    pose[8, :2] = (55, 10)
    pose[10, :2] = (55, 1)
    return pose


def write_clip(path, sticker=None, size=(160, 120)):
    with av.open(str(path), "w") as output:
        stream = output.add_stream("mpeg4", rate=2)
        stream.cctx.width, stream.cctx.height = size
        stream.cctx.pix_fmt = "yuv420p"
        for i in range(14):
            color = "green" if i == 7 else "red" if i < 7 else "blue"
            image = Image.new("RGB", size, color)
            if sticker is not None:
                image.paste(sticker, (88, 26), sticker)
            for packet in stream.encode(av.VideoFrame.from_image(image)):
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)


class LibraryTest(unittest.TestCase):
    def test_missing_detection_scope_checks_hits_for_the_current_detector(self):
        from footagefinder.depth import MODEL, PROFILE_VERSION

        catalog = Catalog(Path(self.enterContext(TemporaryDirectory())))
        self.addCleanup(catalog.db.close)
        db = catalog.db
        paths = ("matched.jpg", "missing.jpg", "alias.jpg")
        catalog.object_model, catalog.segment_model, catalog.pose_model = "label", "segment", "pose"
        catalog.censorship_model = "censor"
        catalog.overlay_keys = {"overlay"}
        catalog.audio_prompts = ("sound",)
        with db:
            db.executemany("INSERT INTO media(id,kind) VALUES(?,'Image')", [(1,), (2,)])
            db.executemany("INSERT INTO files(path,media) VALUES(?,?)", zip(paths, (1, 2, 1)))
            db.execute("INSERT INTO faces(media,seconds,score) VALUES(1,0,.9)")
            db.executemany("INSERT INTO hair_frames VALUES(?,0)", [(1,), (2,)])
            db.execute("INSERT INTO hair_samples(media,seconds,ordinal,shade) VALUES(1,0,0,'1')")
            db.executemany("INSERT INTO skin_frames VALUES(?,0,?)", [(1, "[[12,34,56]]"), (2, "[null]")])
            db.execute("INSERT INTO skin_faces(media,seconds,ordinal,score) VALUES(1,0,0,.9)")
            db.executemany("INSERT INTO objects VALUES(?,0,'hat',?,NULL,?)",
                           [(1,.9,"label"), (1,.9,"segment"), (2,.9,"other"), (2,.1,"label")])
            db.executemany("INSERT INTO pose_frames VALUES(?,'pose',0,?)", [(1, "[{}]"), (2, "[]")])
            db.executemany("INSERT INTO censorship_runs VALUES(?,'censor',0,?,2)",
                           [(1, '{"pixelation":0.9}'), (2, '{"pixelation":0.1}')])
            db.executemany("INSERT INTO overlay_runs(media,seconds,template,score) VALUES(?,0,'overlay',?)",
                           [(1,.9), (2,.1)])
            db.executemany("INSERT INTO audio_runs VALUES(?,'[\"sound\"]',?)",
                           [(1, '{"sound":0.9}'), (2, '{"sound":0.1}')])
            db.execute("INSERT INTO depth_profiles VALUES(1,?,?,?)", (MODEL, PROFILE_VERSION, b"profile"))
        for key in ("faces", "hair", "skin_tones", "objects", "segments", "poses", "censorships",
                    "overlays", "audio", "depth"):
            with self.subTest(detector=key):
                catalog.set_scope(paths)
                catalog.limit_to_missing_detections(SimpleNamespace(queue_key=key, match_threshold=.5))
                self.assertEqual([path for path, in db.execute("SELECT path FROM scope")], ["missing.jpg"])

    def test_bt2020_constant_luminance_video_frame(self):
        for color_range, samples, rgb in (
            (1, (16, 128, 128), (0, 0, 0)),
            (1, (235, 128, 128), (255, 255, 255)),
            (2, (0, 128, 128), (0, 0, 0)),
            (2, (255, 128, 128), (255, 255, 255)),
            (1, (126, 70, 240), (255, 0, 0)),
        ):
            frame = av.VideoFrame(32, 24, "yuv420p")
            frame.colorspace = 10
            frame.color_range = color_range
            for plane, sample in zip(frame.planes, samples, strict=True):
                plane.update(bytes([sample]) * plane.buffer_size)
            image = frame_image(frame)
            self.assertEqual(image.size, (32, 24))
            np.testing.assert_allclose(image.getpixel((16, 12)), rgb, atol=2)

    def test_depth_profile_retains_metric_scale_and_spatial_layout(self):
        flat = np.full((9, 12), 2, dtype=np.float32)
        np.testing.assert_equal(depth_profile(flat), np.full(18, 2))
        np.testing.assert_equal(depth_profile(flat * 8), np.full(18, 16))
        flat[:3] = 16
        top, bottom = depth_profile(flat), depth_profile(flat[::-1])
        np.testing.assert_equal(top[:9], bottom[:9])
        np.testing.assert_equal(top[9:], [16, 16, 16, 2, 2, 2, 2, 2, 2])
        np.testing.assert_equal(bottom[9:], [2, 2, 2, 2, 2, 2, 16, 16, 16])

    def test_censorship_crop_requires_visible_detection_before_padding(self):
        rgb = np.zeros((40, 80, 3), dtype=np.uint8)
        self.assertIsNone(censorship_preview(rgb, (-21, 5, 20, 10)))
        self.assertEqual(Image.open(BytesIO(censorship_preview(rgb, (-1, 5, 20, 10)))).size, (23, 14))

    def test_censorship_detector_uses_shared_cuda_runtime(self):
        data = Path(self.enterContext(TemporaryDirectory()))
        model = "censorships/kitsumed-yolo11m.onnx"
        path = data / model
        path.parent.mkdir()
        path.touch()
        models = Models(data)
        models.configure_yolo(YoloRun(model, "CUDA", 4))
        with patch("footagefinder.models.preload_cuda") as preload, patch("footagefinder.models.session") as session:
            session.return_value.get_modelmeta.return_value.custom_metadata_map = {"names": "{0: 'bar'}"}
            models.load_detector(model)
        preload.assert_called_once_with(data)
        session.assert_called_once_with(path, "CUDA", 4)


    def test_audio_scan_skips_silent_video_and_reuses_prompt_set(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        clip = root / "clip.mp4"
        write_clip(clip)
        catalog = Catalog(root)
        self.addCleanup(catalog.db.close)
        catalog.processors = {"audio"}
        catalog.audio_prompts = ("music", "speech")

        def scan():
            return catalog.scan([root], lambda *_: None, Event())

        with patch("footagefinder.audio.Clap") as model:
            self.assertEqual(scan(), 1)
            model.assert_not_called()
        self.assertEqual(Library(catalog.db, 50).items[0]["audio"], {})
        with patch.object(catalog.tasks, "audio", return_value={"music": 0.7}) as detect:
            self.assertEqual(scan(), 0)
            catalog.audio_prompts = ("music",)
            self.assertEqual(scan(), 1)
            detect.assert_called_once_with(clip, ("music",))
        self.assertEqual(Library(catalog.db, 50).items[0]["audio"], {"music": 0.7})

    def test_export_publishes_only_completed_models(self):
        data = Path(self.enterContext(TemporaryDirectory()))
        checkpoint = data / "model.pt"
        output = checkpoint.with_suffix(".onnx")

        def interrupted(data, staged):
            staged.write_bytes(b"download")
            staged.with_suffix(".onnx").write_bytes(b"partial")
            self.assertFalse(checkpoint.exists())
            self.assertFalse(output.exists())
            raise RuntimeError("export interrupted")

        with patch("footagefinder.models.run_export", interrupted):
            with self.assertRaisesRegex(RuntimeError, "export interrupted"):
                export_detector(data, checkpoint)
        self.assertFalse(checkpoint.exists())
        self.assertFalse(output.exists())

        def complete(data, staged):
            staged.write_bytes(b"weights")
            staged.with_suffix(".onnx").write_bytes(b"complete")

        with patch("footagefinder.models.run_export", complete):
            export_detector(data, checkpoint)
        self.assertEqual(checkpoint.read_bytes(), b"weights")
        self.assertEqual(output.read_bytes(), b"complete")

    def test_combined_yolo_scan_reuses_both_sessions(self):
        models = Models(Path("."))
        image = np.zeros((64, 64, 3), "uint8")
        detector, pose = Mock(), Mock()
        detector.get_modelmeta.return_value.custom_metadata_map = {"task": "detect"}
        with (
            patch.object(models, "open_detector", side_effect=[
                (detector, {0: "dog"}), (pose, {0: "person"})
            ]) as opened,
            patch.object(models, "detections", return_value=()) as detect,
        ):
            for _ in range(3):
                list(models.objects(image, OBJECT_MODEL))
                list(models.poses(image, "yolo11n-pose.onnx"))
            self.assertEqual(opened.call_count, 2)
            self.assertEqual([call.args[1] for call in detect.call_args_list], [detector, pose] * 3)

    def test_yolo_session_settings(self):
        models = Models(DATA)
        models.configure_yolo(YoloRun(OBJECT_MODEL, "CPU", 2))
        models.load_detector(OBJECT_MODEL)
        self.assertEqual(models.yolo.get_session_options().intra_op_num_threads, 2)
        self.assertEqual(models.yolo.get_providers(), ["CPUExecutionProvider"])
        models.configure_yolo(YoloRun(OBJECT_MODEL, "CPU", 2))
        self.assertEqual(models.active_model, OBJECT_MODEL)
        models.configure_yolo(YoloRun(OBJECT_MODEL, "CPU", 0))
        self.assertIsNone(models.active_model)
        models.load_detector(OBJECT_MODEL)
        self.assertEqual(models.yolo.get_session_options().intra_op_num_threads, 0)
        models.configure_yolo(YoloRun(OBJECT_MODEL, "CUDA", 0))
        self.assertIsNone(models.active_model)

    def test_pose_tree_separates_posture_from_position_and_duplicates(self):
        standing = standing_pose()
        shifted = standing * [2, 2, 1] + [70, 14, 0]
        similar = standing.copy()
        similar[9, 0] -= 5
        seated = standing.copy()
        seated[13:, :2] = [(49, 43), (61, 43), (48, 60), (62, 60)]
        partial = standing.copy()
        partial[7:, 2] = 0
        rows = [(1, standing), (1, standing), (2, shifted), (3, similar),
                (4, raised_arm()), (5, seated), (6, partial)]
        index = {str(i): dict(media=media, points=points, score=.9)
                 for i, (media, points) in enumerate(rows)}
        tree = PoseTree(index)
        files = dict.fromkeys(range(1, 7), 1)
        exact = tree.cut(0, files)
        self.assertEqual(len(exact.entries), 4)
        self.assertEqual(exact.entries[exact.by_pose["0"]]["count"], 2)
        self.assertNotIn("6", exact.by_pose)
        typical = tree.cut(.12, files)
        self.assertEqual(len(typical.entries), 3)
        self.assertEqual(typical.media(typical.resolve({"0"})), {1, 2, 3})
        self.assertEqual(len(tree.cut(1, files).entries), 1)

    def test_pose_groups_follow_subdirs_and_identities(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        catalog = Catalog(root)
        db = catalog.db
        self.addCleanup(db.close)
        for i, points in enumerate((standing_pose(), standing_pose(), raised_arm()), 1):
            db.execute("INSERT INTO media(id,kind,palette,features) VALUES(?, 'Image', '[]', ?)",
                       (i, bytes(876)))
            person = dict(score=1 / i, box=[0, 0, 80, 80], points=points.tolist())
            db.execute("INSERT INTO pose_frames VALUES(?, 'pose', 0, ?)", (i, json.dumps([person])))
        for folder, i in (("a", 1), ("a", 2), ("b", 2), ("b", 3)):
            path = str(root / folder / f"{i}.jpg")
            db.execute("INSERT INTO files(path,media) VALUES(?,?)", (path, i))
            db.execute("INSERT INTO scope VALUES(?)", (path,))
        db.execute("INSERT INTO faces(media,score,seconds,embedding) VALUES(3,1,0,?)",
                   (np.float32([1, 0]).tobytes(),))
        library = Library(db)
        library.search(Query(show_poses=True))
        entries = library.pose_groups.entries
        standing, = (key for key, entry in entries.items() if entry["count"] == 3)
        scope = dict(show_poses=True, excluded_subdirs=frozenset({root / "a"}))
        library.search(Query(**scope, excluded_faces=(1,)))
        key, = library.pose_groups.entries
        self.assertEqual(library.pose_index[key]["media"], 2)
        self.assertEqual(library.pose_groups.entries[key]["count"], 1)
        selected = frozenset({standing})
        item, = library.search(Query(**scope, included_poses=selected))
        self.assertEqual(item["media"], 2)
        self.assertEqual(len(library.pose_groups.entries), 2)
        self.assertEqual(library.search(Query(**scope, included_faces=(1,), included_poses=selected)), [])
        group, = library.pose_groups.entries.values()
        self.assertEqual(group["media"], {3})
        library.search(Query(**scope, text="missing"))
        self.assertFalse(library.pose_groups.entries)

    def test_classification_crop_and_label(self):
        models = Models(Path("."))
        models.active_model = "custom.onnx"
        models.labels = {0: "forest", 1: "lake"}
        models.yolo = Mock()
        models.yolo.get_modelmeta.return_value.custom_metadata_map = {"task": "classify"}
        models.yolo.get_inputs.return_value = [Mock(shape=[1, 3, 224, 224])]
        models.yolo.run.return_value = [np.array([[0.1, 0.9]])]
        image = np.zeros((224, 448, 3), "uint8")
        image[:, 112:336, 1] = 255
        self.assertEqual(list(models.objects(image, models.active_model)), [("lake", 0.9, None)])
        tensor, = models.yolo.run.call_args.args[1].values()
        self.assertEqual(tensor.shape, (1, 3, 224, 224))
        self.assertTrue((tensor[0, 1] == 1).all())

    def test_pose_keypoints_and_suppression(self):
        models = Models(Path("."))
        models.active_pose_model = "test-pose.onnx"
        models.pose_labels = {0: "person"}
        points = [320, 320, 0.8] * 17
        rows = np.array([[320, 320, 100, 200, confidence, *points]
                         for confidence in (0.3, 0.9, 0.7)], "f")
        models.pose_yolo = Mock()
        with patch("footagefinder.models.infer", return_value=[rows.T[None]]):
            pose, = models.poses(np.zeros((160, 320, 3), "uint8"), models.active_pose_model)
        score, box, joints = pose
        self.assertAlmostEqual(score, 0.9)
        self.assertEqual(box, [135, 30, 50, 100])
        self.assertEqual(joints.shape, (17, 3))
        np.testing.assert_allclose(joints[0], [160, 80, 0.8])

    def test_pose_and_classification_samples(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        write_clip(root / "clip.mp4")
        Image.new("RGB", (96, 96), "blue").save(root / "image.png")
        catalog = Catalog(root / "data")
        self.addCleanup(catalog.db.close)
        catalog.models = Mock()
        joints = standing_pose()
        catalog.models.poses.return_value = [(0.8, [0, 0, 80, 80], joints)]
        catalog.models.objects.return_value = [("lake", 0.8, None)]
        catalog.processors = {"poses"}
        catalog.pose_model = "yolo11n-pose.onnx"
        catalog.scan([root], lambda *_: None, Event(), 3)
        self.assertEqual(catalog.models.poses.call_count, 4)
        self.assertEqual(catalog.scan([root], lambda *_: None, Event(), 3), 0)
        catalog.processors = {"objects"}
        catalog.object_model = "custom-cls.onnx"
        catalog.missing_only = True
        catalog.scan([root], lambda *_: None, Event(), 3)
        self.assertEqual(catalog.models.objects.call_count, 4)
        library = Library(catalog.db)
        self.assertEqual(len(library.pose_index), 4)
        library.search(Query(show_poses=True))
        group, = library.pose_groups.entries.values()
        self.assertEqual(group["count"], 2)
        tree = library.pose_tree
        library.search(Query(show_poses=True, pose_distance=.35))
        self.assertIs(tree, library.pose_tree)
        self.assertEqual(set(library.label_index), {"lake"})
        self.assertEqual(library.label_index["lake"]["count"], 2)
        video, = library.search(Query(kind="Video"))
        self.assertEqual(len(video["poses"]), 3)
        self.assertEqual(video["complete_poses"], {"yolo11n-pose.onnx"})
        self.assertEqual(video["label_hits"]["lake"][0], 3)
        catalog.scan([root], lambda *_: None, Event(), 1)
        self.assertEqual(len(Library(catalog.db).pose_index), 2)

    def test_segmentation_coefficients_are_not_label_scores(self):
        models = Models(Path("."))
        models.active_model = "parse.onnx"
        models.labels = {0: "hat", 1: "shirt"}
        models.yolo = Mock()
        models.yolo.get_modelmeta.return_value.custom_metadata_map = {"task": "segment"}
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

    def test_overlapping_roots_visit_each_directory_once(self):
        parent = Path(self.enterContext(TemporaryDirectory()))
        child = parent / "photos"
        nested = child / "nested"
        nested.mkdir(parents=True)
        photo = nested / "photo.jpg"
        photo.touch()
        for roots in ({child: False, parent: True}, {child: True, parent: True}, {parent: True, child: True}):
            with patch("footagefinder.catalog.os.scandir", wraps=os.scandir) as scan:
                self.assertEqual(list(discover_sources(roots, Event())), [photo])
                self.assertCountEqual([call.args[0] for call in scan.call_args_list], [parent, child, nested])

    def test_parallel_discovery_counts_overlapping_sources_once(self):
        parent = Path(self.enterContext(TemporaryDirectory()))
        child = parent / "nested"
        child.mkdir()
        other = Path(self.enterContext(TemporaryDirectory()))
        files = [child / "PHOTO.JPG", other / "clip.mp4"]
        for file in files:
            file.write_bytes(b"media")
        (other / "notes.txt").touch()
        roots = {child: False, parent: True, other: False}
        positions = []
        with patch("footagefinder.catalog.os.scandir", wraps=os.scandir) as scan:
            listing = discover_listing(roots, Event(), lambda *pos: positions.append(pos), workers=4)
        self.assertCountEqual([call.args[0] for call in scan.call_args_list], [parent, child, other])
        self.assertEqual(listing, {parent: []} | {f.parent: [(f.name, 5, f.stat().st_mtime_ns)] for f in files})
        self.assertEqual(positions[-1][1:], (3, 2))

    def test_visual_neighbors_match_dbscan_and_exact_greedy_order(self):
        from sklearn.cluster import DBSCAN
        rng = np.random.default_rng(832)
        points = np.vstack((rng.normal(0, .08, (180, 5)), rng.normal(1, .08, (80, 5)),
                            np.zeros((20, 5)), rng.uniform(3, 10, (20, 5)))).astype("f")
        q = Query(eps=.18, minimum=4)
        labels, nearest = neighborhoods(points, q)
        reference = DBSCAN(eps=q.eps, min_samples=q.minimum, algorithm="kd_tree").fit_predict(points)
        np.testing.assert_array_equal(labels, reference)
        self.assertEqual(list(walk(points, neighbors=nearest)), list(walk(points)))

    def test_incremental_visual_clusters_match_full_rebuild(self):
        rng = np.random.default_rng(645)
        matrix = np.vstack((rng.normal(0, .04, (80, 5)), rng.normal(1, .04, (80, 5)),
                            np.zeros((20, 5)), [[3, 0, 0, 0, 0]] * 3)).astype("f")
        cache = VisualNeighborCache()
        query = Query(eps=.14, minimum=3)
        rows = rng.permutation(len(matrix)).tolist()
        for count in (2, 150, 180, 183):
            paths = sorted(rows[:count])
            old = len(cache.paths)
            with patch("footagefinder.search.squared_distances", wraps=squared_distances) as distances:
                actual = list(clusters(matrix[paths], query, cache, paths))
            comparisons = sum(len(call.args[0]) * len(call.args[1]) for call in distances.call_args_list)
            self.assertEqual(comparisons, count**2 - old**2)
            self.assertEqual(actual, list(clusters(matrix[paths], query)))

        # A changed density threshold can use the same radius edges. Changed
        # vectors, a different radius and deleted paths must still match a fresh sort.
        query.minimum = 5
        with patch("footagefinder.search.squared_distances") as distances:
            actual = list(clusters(matrix, query, cache, paths))
            distances.assert_not_called()
        self.assertEqual(actual, list(clusters(matrix, query)))
        matrix[34] = matrix[-1]
        self.assertEqual(list(clusters(matrix, query, cache, paths)), list(clusters(matrix, query)))
        query.eps = .09
        self.assertEqual(list(clusters(matrix, query, cache, paths)), list(clusters(matrix, query)))
        self.assertEqual(list(clusters(matrix[1:], query, cache, paths[1:])), list(clusters(matrix[1:], query)))

    def test_visual_groups_refresh_after_features_change_at_same_sample_times(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        paths = [root / "a.png", root / "b.png"]
        for path, color in zip(paths, ("red", "blue"), strict=True):
            Image.new("RGB", (32, 32), color).save(path)
        catalog = Catalog(root / "data")
        self.addCleanup(catalog.db.close)
        catalog.processors.clear()
        catalog.scan([root], lambda *_: None, Event())
        features = np.eye(2, 219, dtype="f")
        catalog.db.execute("UPDATE media SET features=?", (features[0].tobytes(),))
        library = Library(catalog.db)
        query = Query(order="Visual clusters", minimum=2)
        self.assertEqual([i["caption"] for i in library.search(query)], ["Cluster 1", "Cluster 1"])
        catalog.set_scope(paths[:1])
        catalog.db.execute("UPDATE media SET features=? WHERE id IN (SELECT media FROM visible)",
                           (features[1].tobytes(),))
        library.merge(Batch(catalog.db))
        self.assertEqual([i["caption"] for i in library.search(query)], ["Ungrouped", "Ungrouped"])

    def test_saved_frame_quality(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        write_clip(root / "clip.mp4", size=(1280, 720))
        for preset, edge, quality in (
            ("Best", 960, 92), ("High", 960, 85), ("Medium", 800, 80),
            ("Low", 640, 75), ("Fastest", 480, 70),
        ):
            with self.subTest(preset=preset):
                catalog = Catalog(root / preset)
                self.addCleanup(catalog.db.close)
                catalog.processors = set()
                catalog.frame_quality = preset
                catalog.scan([root], lambda *_: None, Event())
                blob, = catalog.db.execute("SELECT image FROM video_frames").fetchone()
                reference = BytesIO()
                Image.new("RGB", (8, 8)).save(reference, "JPEG", quality=quality)
                with Image.open(BytesIO(blob)) as saved, Image.open(reference) as expected:
                    self.assertEqual(saved.size, (edge, edge * 9 // 16))
                    self.assertEqual(saved.quantization, expected.quantization)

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
        catalog.models.poses.return_value = ()
        catalog.processors.add("poses")

        def scan(frames):
            catalog.scan([root], lambda *_: None, Event(), frames)
            return (catalog.models.faces.call_count, catalog.models.objects.call_count,
                    catalog.models.poses.call_count)

        self.assertEqual(scan(1), (2, 2, 2))
        catalog.missing_only = True
        catalog.object_model = "yolo11n.onnx"
        catalog.pose_model = "yolo26n-pose.onnx"
        catalog.face_confidence = 0.2
        self.assertEqual(scan(1), (2, 2, 2))
        self.assertEqual(scan(3), (4, 4, 4))
        self.assertEqual(scan(3), (4, 4, 4))
        catalog.missing_only = False
        self.assertEqual(scan(3), (6, 6, 6))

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

    def test_default_grid_order_survives_name_sort_and_batch_updates(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        catalog = Catalog(root)
        self.addCleanup(catalog.db.close)
        db = catalog.db
        paths = ["a/z.jpg", "b/m.jpg", "c/a.jpg"]
        for path in paths:
            media = db.execute("INSERT INTO media(kind,width,height,palette,features) "
                               "VALUES('Image',32,32,'[]',?)", (bytes(876),)).lastrowid
            db.execute("INSERT INTO files(path,media) VALUES(?,?)", (path, media))
        catalog.set_scope(paths[:2])
        library = Library(db)
        def titles(query):
            return [item["title"] for item in library.search(query)]
        self.assertEqual(titles(Query()), ["z.jpg", "m.jpg"])
        self.assertEqual(titles(Query(order="Name")), ["m.jpg", "z.jpg"])
        self.assertEqual(titles(Query()), ["z.jpg", "m.jpg"])
        catalog.set_scope(paths[1:])
        library.merge(Batch(db))
        self.assertEqual(titles(Query()), ["z.jpg", "m.jpg", "a.jpg"])
        self.assertEqual(titles(Query(order="Name")), ["a.jpg", "m.jpg", "z.jpg"])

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

    def test_midpoint_seeks_by_keyframe_decode_time(self):
        video = Mock()
        stream = Mock(start_time=0, duration=200, time_base=0.01)
        video.decode.return_value = [Mock(pts=80), Mock(pts=99), Mock(pts=102)]
        frame, seconds = segment_frame(video, stream, 0, 1, [(0, -2), (80, 76), (102, 98)])
        video.seek.assert_called_once_with(76, stream=stream, backward=True)
        self.assertEqual((frame.pts, seconds), (99, 0.99))

    def test_unusable_video_timeline_is_a_media_read_failure(self):
        video = Mock()
        video.decode.return_value = []
        for duration, start, keys, reason in (
            (None, 0, [], "duration"), (0, 0, [], "duration"),
            (10, None, [], "start timestamp"),
            (10, 0, [(None, 0), (0, None)], "keyframe"),
            (10, 0, [(0, 0)], "decodable frame"),
        ):
            with self.subTest(reason=reason):
                stream = Mock(start_time=start, duration=duration, time_base=.01)
                with self.assertRaisesRegex(InvalidMedia, reason):
                    segment_frame(video, stream, 0, 1, keys)

    def test_matroska_scan_uses_segment_duration(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            clip = root / "clip.mkv"
            write_clip(clip)
            with av.open(str(clip)) as video:
                self.assertIsNone(video.streams.video[0].duration)
            catalog = Catalog(in_memory=True)
            self.addCleanup(catalog.db.close)
            catalog.processors = set()
            self.assertEqual(catalog.scan([root], lambda *_: None, Event(), 2), 1)
            self.assertEqual(catalog.db.execute("SELECT duration FROM media").fetchone()[0], 7)
            self.assertEqual([row[0] for row in catalog.db.execute(
                "SELECT seconds FROM video_samples ORDER BY segment")], [1.5, 5.0])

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

            _, keyframes = video_encoding(path, Event())
            with av.open(str(path)) as video:
                stream = video.streams.video[0]
                for count, expected in [
                    (1, [3]),
                    (2, [1.5, 4.5]),
                    (3, [1, 3, 5]),
                    (10, [0.3, 0.9, 1.5, 2.1, 2.7, 3.3, 3.9, 4.5, 5.1, 5.7]),
                ]:
                    times = [
                        segment_frame(video, stream, i, count, keyframes)[1] for i in range(count)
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
            self.assertEqual(movie["frame_count"], 2)
            self.assertEqual(movie["saved_frames"], 5)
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
                _, keyframes = video_encoding(video, Event())
                frame, timestamp = segment_frame(container, stream, 0, 1, keyframes)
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
                [i["caption"] for i in ordered], ["Cluster 1", "Cluster 1", "Ungrouped"]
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
