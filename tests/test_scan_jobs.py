import json
import os
import shutil
import unittest
from concurrent.futures import Future
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, get_ident
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image
from PySide6.QtWidgets import QApplication, QPushButton

from footagefinder.activity import Activity
from footagefinder.catalog import Catalog, HashingReader, file_digest, jpeg, video_encoding
from footagefinder.jobs import Job, QueueJob
from footagefinder.models import Models, YoloRun
from footagefinder.scan_process import ScanTasks
from test_library import write_clip


class JobsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_append_before_delivery_and_reuse(self):
        queue = QueueJob("audio")
        self.addCleanup(queue.close)
        futures, received, cancelled = [], [], []

        def submit(job, items):
            future = Future()
            futures.append(future)
            return future

        def pump():
            queue.pump(submit, lambda name, items, result: received.append((items, result)),
                       cancelled.append)

        queue.enqueue(1, "a")
        pump()
        futures[0].set_result(10)
        queue.enqueue(2, "b")
        self.assertFalse(queue.enqueue(1, "duplicate"))
        pump()
        self.assertEqual((queue.offset, queue.total), (1, 2))
        queue.pause()
        queue.enqueue(3, "c")
        futures[1].set_result(20)
        pump()
        self.assertFalse(queue.active)
        self.assertEqual(list(queue.waiting), ["c"])
        queue.clear()
        pump()
        self.assertEqual(received, [(["a"], 10), (["b"], 20)])
        self.assertFalse(queue.waiting)
        self.assertEqual(queue.offset, 2)
        queue.close()
        queue.restart()
        queue.enqueue(1, "a")
        pump()
        queue.pause()
        queue.stop()
        pump()
        self.assertEqual(cancelled, ["audio"])
        self.assertTrue(futures[-1].cancelled())
        queue.close()
        queue.restart()
        queue.enqueue(1, "d")
        pump()
        queue.clear()
        futures[-1].set_result(30)
        pump()
        pump()
        self.assertEqual(received[-1], (["d"], 30))
        self.assertEqual(len(received), 3)
        self.assertEqual((queue.offset, queue.total), (1, 1))

    def test_buttons_follow_jobs_after_reordering(self):
        dock = Activity(None)
        self.addCleanup(dock.close)
        faces, poses = QueueJob("faces"), QueueJob("poses")
        self.addCleanup(faces.close)
        self.addCleanup(poses.close)
        lock = QPushButton()
        dock.begin(faces, locked=lock)
        dock.begin(poses, locked=lock)
        dock.controls[0].pause.click()
        foreground = Job("Packing")
        dock.begin(foreground, controllable=False)
        self.assertIs(dock.controls[1].job, faces)
        self.assertIn("Paused", dock.labels[1].text())
        dock.controls[2].clear.click()
        self.assertEqual(poses.ending, "Clearing")
        self.assertFalse(dock.controls[2].pause.isEnabled())
        self.assertTrue(dock.controls[2].stop.isEnabled())
        dock.clear.click()
        self.assertTrue(faces.paused)
        dock.finish(foreground)
        dock.controls[0].pause.click()
        self.assertFalse(faces.paused)
        dock.controls[1].stop.click()
        self.assertTrue(dock.controls[1].isHidden())
        self.assertEqual(poses.ending, "Stopping")
        dock.finish(poses)
        self.assertFalse(lock.isEnabled())
        dock.update_task(faces, 1, 2, step=("Encoding", 2, 3))
        self.assertIsNone(dock.controls[1].job)
        self.assertEqual(dock.bars[1].value(), 2)
        dock.finish(faces)
        self.assertTrue(lock.isEnabled())
        self.assertIn("Faces Completed", dock.status.text())

    def test_file_digest_reuses_bounded_buffer(self):
        data = bytes(range(256)) * 8192 + b"partial block"
        path = Mock()
        source = BytesIO(data)
        path.open.return_value = source
        with patch.object(source, "readinto", wraps=source.readinto) as read:
            self.assertEqual(file_digest(path, Event()), sha256(data).digest())
        buffers = [call.args[0] for call in read.call_args_list]
        self.assertLessEqual(len(buffers[0]), 64 * 1024)
        self.assertTrue(all(buffer is buffers[0] for buffer in buffers))
        stop = Event()
        stop.set()
        path.open.return_value = BytesIO(data)
        self.assertIsNone(file_digest(path, stop))

    def test_hash_with_partial_reads_seeks_and_tail(self):
        data = bytes(range(256)) * 12000
        source = BytesIO(data)
        source.name = "video"
        reader = HashingReader(source)
        for offset in (0, len(data) - 256, 5, 16384, 4096, 16000):
            reader.seek(offset)
            self.assertEqual(reader.read(8192), data[offset:offset + 8192])
        self.assertEqual(reader.finish(Event()), sha256(data).digest())

    def test_keyframes_survive_reopen(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "clip.mp4"
        write_clip(path)
        catalog = Catalog(root)
        catalog.processors = set()
        catalog.scan([root], lambda *_: None, Event())
        digest, = catalog.db.execute("SELECT digest FROM media").fetchone()
        self.assertEqual(digest, sha256(path.read_bytes()).digest())
        catalog.db.close()
        catalog = Catalog(root)
        self.addCleanup(catalog.db.close)
        catalog.processors = set()
        with patch("footagefinder.catalog.video_encoding", wraps=video_encoding) as measure:
            catalog.scan([root], lambda *_: None, Event(), 6)
            measure.assert_not_called()
        self.assertEqual(catalog.db.execute("SELECT count(*) FROM video_samples").fetchone()[0], 6)

    def test_video_copy_reuses_encoding_only_after_content_matches(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        original = root / "original.mp4"
        write_clip(original)
        with original.open("ab") as stream:
            stream.write(b"A")
        catalog = Catalog(root)
        self.addCleanup(catalog.db.close)
        catalog.processors = set()
        catalog.scan([root], lambda *_: None, Event())
        alias = root / "copy.mp4"
        changed = root / "different.mp4"
        shutil.copy2(original, alias)
        changed.write_bytes(original.read_bytes()[:-1] + b"B")
        stamp = original.stat()
        for path in (alias, changed):
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with patch.object(ScanTasks, "encoding", autospec=True, side_effect=ScanTasks.encoding) as encoding:
            catalog.scan([root], lambda *_: None, Event())
        self.assertEqual([call.args[1] for call in encoding.call_args_list], [changed])
        ids = dict(catalog.db.execute("SELECT path,media FROM files"))
        self.assertEqual(ids[str(alias)], ids[str(original)])
        self.assertNotEqual(ids[str(changed)], ids[str(original)])

    def test_parallel_detectors_share_pixels_and_preserve_segment_sizes(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        write_clip(root / "clip.mp4")
        catalog = Catalog(root, in_memory=True)
        self.addCleanup(catalog.db.close)
        catalog.models = Mock()
        catalog.processors = {"objects", "poses", "faces"}
        barrier = Barrier(3, timeout=5)
        calls = []

        def detect(rgb, *args):
            calls.append((get_ident(), id(rgb), rgb.flags.writeable))
            barrier.wait()
            return []

        def objects(rgb, model):
            detect(rgb, model)
            return [("Person", 0.9, [1, 1, 10, 10])]

        catalog.models.objects.side_effect = objects
        catalog.models.poses.side_effect = catalog.models.faces.side_effect = detect
        blob = jpeg(Image.new("RGB", (160, 120), "red"))
        samples = [((640, 480), 1.0, blob, 7), ((320, 240), 4.0, blob, 7)]
        with patch("footagefinder.catalog.video_samples", side_effect=lambda *_: (s for s in samples)):
            catalog.scan([root], lambda *_: None, Event(), 2)
        self.assertEqual(len({thread for thread, _, _ in calls}), 3)
        self.assertEqual(len({pixels for _, pixels, _ in calls}), 1)
        self.assertFalse(any(writeable for _, _, writeable in calls))
        boxes = [json.loads(row[0]) for row in catalog.db.execute("SELECT box FROM objects ORDER BY seconds")]
        self.assertEqual(boxes, [[4, 4, 40, 40], [2, 2, 20, 20]])
        for name in ("objects", "poses", "faces", "next_samples", "hash", "demux"):
            self.assertIn(name + "_ms=", catalog.tasks.timings())

    def test_clear_memory_isolated_from_inference_and_other_resources(self):
        tasks = ScanTasks(Path("."))
        tasks.configure_yolo(YoloRun("objects.onnx", "CUDA", 2, "poses.onnx"))
        tasks.configure_detector("segments", YoloRun("segments.onnx", "CPU", 2))
        tasks.configure_detector("censorships", YoloRun("censor.onnx", "CUDA", 2))
        segments = tasks.detector_sessions["segments"]
        censorships = tasks.detector_sessions["censorships"]
        segments.yolo = censorships.yolo = Mock()
        models = tasks._models
        image = tasks.remember("image", np.zeros((32, 32, 3), "uint8"))
        models.active_model = "objects.onnx"
        models.active_pose_model = "poses.onnx"
        detector = models.yolo = Mock()
        models.pose_yolo = Mock()

        def in_flight(rgb, model):
            tasks.clear_memory("VRAM")
            self.assertIs(models.yolo, detector)
            self.assertIsNone(models.pose_yolo)
            self.assertIsNone(models.active_pose_model)
            self.assertIs(tasks.frames["image"], image)
            tasks.clear_memory("RAM")
            self.assertIs(models.yolo, detector)
            self.assertEqual(tasks.frame_bytes, 0)
            self.assertFalse(tasks.frames)
            self.assertIs(rgb, image)
            return [("Tree", 0.9, None)]

        with patch.object(models, "objects", in_flight):
            self.assertEqual(tasks.objects(image, "objects.onnx"), [("Tree", 0.9, None)])
        tasks.clear_memory("VRAM")
        self.assertIsNone(models.yolo)
        self.assertIsNone(models.active_model)
        self.assertIsNotNone(segments.yolo)
        self.assertIsNone(censorships.yolo)
        tasks.configure_yolo(YoloRun("objects.onnx", "CPU", 2))
        models.yolo = detector
        tasks.clear_memory("VRAM")
        self.assertIs(models.yolo, detector)

    def test_dynamic_yolo_batches_keep_per_image_coordinates(self):
        models = Models(Path("."))
        models.active_model = "test.onnx"
        models.labels = {0: "person"}
        detector = models.yolo = Mock()
        detector.get_modelmeta.return_value.custom_metadata_map = {"task": "detect"}
        detector.get_inputs.return_value = [Mock(shape=["batch", 3, 640, 640])]
        detector.run.return_value = [np.array([[[320, 320, 100, 200, .9]]] * 2, "f").transpose(0, 2, 1)]
        images = [np.zeros((160, 320, 3), "uint8"), np.zeros((640, 640, 3), "uint8")]
        results = models.batch(images, "test.onnx", False)
        detector.run.assert_called_once()
        self.assertEqual(results[0][0][2], [135, 30, 50, 100])
        self.assertEqual(results[1][0][2], [270, 220, 100, 200])
        detector.run.return_value[0][:, 4, :] = .30
        for threshold, count in ((.25, 1), (.35, 0), (.25, 1)):
            models.label_threshold = threshold
            self.assertEqual(len(list(models.objects(images[0], "test.onnx"))), count)
            self.assertEqual([len(row) for row in models.batch(images, "test.onnx", False)], [count, count])
