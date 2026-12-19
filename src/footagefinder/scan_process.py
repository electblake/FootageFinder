"""One killable process per scan. SQLite stays in the indexer."""

from functools import cached_property
from itertools import chain
from multiprocessing.managers import BaseManager
from threading import Event, Lock
from time import sleep

import win32job


class ScanTasks:
    """Manager calls run concurrently, bounded by the indexer's thread pools."""

    def __init__(self, data):
        self.data = data
        self.stop = Event()
        self.face_lock = Lock()
        self.keyframes = {}

    @cached_property
    def _catalog(self):
        from . import catalog

        return catalog

    @cached_property
    def _models(self):
        return self._catalog.Models(self.data)

    def discover(self, roots):
        return self._catalog.discover_sources(roots, self.stop)

    def stat(self, path):
        return path.stat()

    def digest(self, path):
        return self._catalog.file_digest(path, self.stop)

    def encoding(self, path):
        result = self._catalog.video_encoding(path, self.stop)
        if self.stop.is_set():
            return
        encoding, self.keyframes[path] = result
        return encoding

    def preview(self, path, need_pixels):
        return self._catalog.image_preview(path, need_pixels)

    def image(self, path):
        return self._catalog.still_image(path)

    def sample(self, path, index, count, frame_quality):
        # The indexer samples one video at a time, in segment order.
        if index == 0:
            self.samples = self._catalog.video_samples(
                path, count, self.keyframes.pop(path), frame_quality
            )
        sample = next(self.samples)
        if index + 1 == count:
            self.samples.close()
        return sample

    def configure_overlays(self, templates):
        from .overlays import Matcher

        self.matcher = Matcher(templates)

    def overlays(self, path, sample, keys):
        import cv2
        import numpy as np

        if sample is None:
            photo = self._catalog.still_image(path)
            photo.thumbnail((960, 960))
            frame = cv2.cvtColor(np.asarray(photo), cv2.COLOR_RGB2BGR)
        else:
            frame = cv2.imdecode(np.frombuffer(sample, np.uint8), cv2.IMREAD_COLOR)
        return list(self.matcher.detect(frame, keys))

    def audio(self, path, prompts):
        from .audio import Clap, audio_windows

        windows = audio_windows(path)
        for first in windows:
            if not hasattr(self, "classifier") or self.classifier.prompts != prompts:
                self.classifier = Clap(self.data, prompts)
            return self.classifier.classify(chain([first], windows))
        return {}

    def configure_yolo(self, run):
        self._models.configure_yolo(run)

    def objects(self, rgb, model):
        return list(self._models.objects(rgb, model))

    def poses(self, rgb, model):
        return list(self._models.poses(rgb, model))

    def faces(self, rgb, threshold, previous):
        # Initialize the shared sessions once, then run inference concurrently.
        with self.face_lock:
            detect = self._models.faces
        return list(detect(rgb, threshold, previous))


class ScanManager(BaseManager):
    def start(self):
        super().start()
        # Include any uv and Python children launched during YOLO export.
        self.job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation, info)
        win32job.AssignProcessToJobObject(self.job, self._process.sentinel)

    def kill(self):
        win32job.TerminateJobObject(self.job, 1)
        self.join()
        # The manager can exit before its export subprocesses.
        while win32job.QueryInformationJobObject(
            self.job, win32job.JobObjectBasicAccountingInformation
        )["ActiveProcesses"]:
            sleep(0.01)


ScanManager.register(
    "tasks", ScanTasks,
    exposed=("discover", "stat", "digest", "encoding", "preview", "image", "sample",
             "audio", "configure_overlays", "overlays", "configure_yolo", "objects", "poses", "faces"),
)
