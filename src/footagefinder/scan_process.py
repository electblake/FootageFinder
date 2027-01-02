"""One killable process per scan. SQLite stays in the indexer."""

from collections import Counter, OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from functools import cached_property, wraps
from itertools import chain, cycle, islice
from multiprocessing.managers import BaseManager
from threading import Condition, Event, Lock
from time import perf_counter, sleep

import win32job

from .jobs import NAMES


def timed(function):
    @wraps(function)
    def measure(self, *args):
        started = perf_counter()
        result = function(self, *args)
        self.record(function.__name__, perf_counter() - started)
        return result
    return measure


class ScanTasks:
    """Manager calls run concurrently, bounded by the indexer's thread pools."""

    def __init__(self, data):
        self.data = data
        self.stop = Event()
        self.face_lock = Lock()
        self.parsing_lanes = cycle(("skin_tones",))
        self.shared_parsing_lanes = False
        self.cancelled = {name: Event() for name in NAMES}
        self.censorship_model = None
        self.samples = {}
        self.index_readings = {}
        self.timing_lock = Lock()
        self.times = Counter()
        self.calls = Counter()
        self.discovery_position = None
        self.directory_batches = deque()
        self.discovery_lock = Condition()
        self.buffered_files = 0
        self.cuda = False
        self.detector_sessions = {}
        self.yolo_locks = {name: Lock() for name in ("objects", "poses", "depth")}
        self.frames = OrderedDict()
        self.frame_bytes = 0
        self.frame_lock = Lock()
        self.decode_locks = [Lock() for _ in range(32)]

    def record(self, name, elapsed):
        with self.timing_lock:
            self.times[name] += elapsed
            self.calls[name] += 1

    def timings(self):
        with self.timing_lock:
            return " ".join(
                f"{name}_ms={elapsed * 1000:.1f} {name}_calls={self.calls[name]}"
                for name, elapsed in self.times.most_common()
            )

    @cached_property
    def _catalog(self):
        from . import catalog

        return catalog

    @cached_property
    def _models(self):
        return self._catalog.Models(self.data)

    @timed
    def discover(self, roots, workers, persistent=True):
        from .discovery import scan_folders

        independent = [root for root in roots if not any(roots.get(parent) for parent in root.parents)]
        journal = self.data / "discovery.sqlite3" if persistent else ":memory:"
        folders = files = completed = reused = 0
        active = {}

        def position(folder):
            self.discovery_position = (str(folder), folders + len(active), files + sum(active.values()),
                                       completed, len(independent), reused)

        def progress(root, folder, found):
            with self.discovery_lock:
                active[root] = found
                position(folder)

        def deliver(root, folder, entries, cached):
            nonlocal folders, files, reused
            with self.discovery_lock:
                self.discovery_lock.wait_for(lambda: self.buffered_files < 16384 and len(self.directory_batches) < 512)
                self.buffered_files += len(entries)
                del active[root]
                folders += 1
                reused += cached
                files += len(entries)
                self.directory_batches.append((folder, entries))
                position(folder)

        def scan(root):
            nonlocal completed
            scan_folders(root, roots[root], journal, self.stop, deliver, progress)
            with self.discovery_lock:
                completed += 1
                position(root)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(scan, independent))
        return independent

    def discovery_page(self):
        listing = {}
        files = 0
        with self.discovery_lock:
            while self.directory_batches and files < 4096 and len(listing) < 128:
                folder, entries = self.directory_batches.popleft()
                listing[folder] = entries
                files += len(entries)
            self.buffered_files -= files
            self.discovery_lock.notify_all()
            return listing, self.discovery_position, bool(self.directory_batches)

    @timed
    def stat(self, path):
        return path.stat()

    @timed
    def dimensions(self, path):
        return self._catalog.media_dimensions(path)

    def watch_paths(self, paths):
        self.index_readings = dict.fromkeys(paths)

    def index_reading(self, path):
        return self.index_readings[path]

    def measure_index(self, path, stage):
        readings = self.index_readings
        if path in readings:
            readings[path] = stage, 0

            def advance(done):
                readings[path] = stage, done

            return advance

    def digest(self, path, possible_copy=False):
        started = perf_counter()
        if not possible_copy and path.suffix.lower() in self._catalog.VIDEOS:
            with path.open("rb", buffering=1024 * 1024) as source:
                reader = self._catalog.HashingReader(source, self.measure_index(path, "Demuxing video"))
                result = self._catalog.video_encoding(reader, self.stop)
                if result is None:
                    return
                encoding, keyframes = result
                self.record("demux", perf_counter() - started - reader.hash_seconds)
                started = perf_counter() - reader.hash_seconds
                reader.progress = self.measure_index(path, "Hashing media")
                if reader.progress is not None:
                    reader.progress(reader.hashed)
                digest = reader.finish(self.stop)
        else:
            digest = self._catalog.file_digest(path, self.stop, self.measure_index(path, "Hashing media"))
            encoding = keyframes = None
        self.record("hash", perf_counter() - started)
        return digest, encoding, keyframes

    @timed
    def encoding(self, path):
        return self._catalog.video_encoding(path, self.stop, self.measure_index(path, "Reading video"))

    @timed
    def preview(self, path, need_pixels):
        preview, size, vector, pixels = self._catalog.image_preview(path, need_pixels)
        if need_pixels:
            with self.frame_lock:
                self.remember(path, pixels)
        return preview, size, vector

    @timed
    def image(self, path):
        return self._catalog.still_image(path)

    def sample(self, path, count, keyframes, frame_quality):
        frames = self._catalog.video_samples(path, count, keyframes, frame_quality)
        self.samples[path] = frames, count, 0
        return self.next_samples(path)

    @timed
    def next_samples(self, path):
        frames, remaining, sampled = self.samples.pop(path)
        advance = self.measure_index(path, "Sampling video")
        result = []
        for frame in islice(frames, 4):
            result.append(frame)
            if advance is not None:
                advance(sampled + len(result))
        if remaining <= 4:
            frames.close()
        else:
            self.samples[path] = frames, remaining - 4, sampled + len(result)
        return result

    @timed
    def decode_saved(self, blob):
        import numpy as np
        from io import BytesIO
        with self._catalog.open_image(BytesIO(blob)) as image:
            return np.asarray(image)

    def remember(self, key, rgb):
        rgb.flags.writeable = False
        if key in self.frames:
            self.frame_bytes -= self.frames.pop(key).nbytes
        self.frames[key] = rgb
        self.frame_bytes += rgb.nbytes
        while self.frame_bytes > 128 * 1024**2 and len(self.frames) > 1:
            self.frame_bytes -= self.frames.popitem(last=False)[1].nbytes
        return rgb

    def pixels(self, path, blob):
        key = path if blob is None else blob
        # Serialize misses for the same image without holding the cache
        # lock across a potentially slow network read.
        with self.decode_locks[hash(key) % len(self.decode_locks)]:
            with self.frame_lock:
                if key in self.frames:
                    self.frames.move_to_end(key)
                    return self.frames[key]
            if blob is None:
                import numpy as np

                rgb = np.asarray(self.image(path))
            else:
                rgb = self.decode_saved(blob)
            with self.frame_lock:
                return self.remember(key, rgb)

    def clear_memory(self, resource):
        if resource == "RAM":
            # In-flight batches retain their own references to the image arrays.
            with self.frame_lock:
                self.frames.clear()
                self.frame_bytes = 0
        else:
            for name, detector in self.detector_sessions.items():
                lock = self.yolo_locks[name]
                if detector.device == "CUDA" and lock.acquire(blocking=False):
                    detector.release_detector("objects")
                    lock.release()
            if "_models" in self.__dict__ and self._models.face_device == "CUDA" and self.face_lock.acquire(blocking=False):
                self._models.__dict__.pop("faces", None)
                self.face_lock.release()
            if not self.cuda:
                return
            for processor in ("objects", "poses", "depth"):
                lock = self.yolo_locks[processor]
                if lock.acquire(blocking=False):
                    self._models.release_detector(processor)
                    lock.release()

    def cancel(self, processor):
        self.cancelled[processor].set()

    def detect(self, processor, inputs, model, threshold):
        cancelled = self.cancelled[processor]
        if cancelled.is_set():
            return
        results = [None] * len(inputs)
        images, positions = [], []
        for index, (path, blob, _) in enumerate(inputs):
            try:
                image = self.pixels(path, blob)
            except self._catalog.MEDIA_ERRORS as error:
                results[index] = self._catalog.InvalidMedia(str(error))
            else:
                images.append(image)
                positions.append(index)
        if not images:
            return results
        if cancelled.is_set():
            return
        if processor == "faces":
            values = [self.faces(images[0], threshold, inputs[0][2])]
        elif processor == "segments":
            detector = self.detector_sessions[processor]
            with self.yolo_locks[processor]:
                if self.cuda and len(images) > 1:
                    values = detector.batch(images, model, False)
                else:
                    values = [list(detector.objects(image, model)) for image in images]
        elif self.cuda and len(images) > 1:
            started = perf_counter()
            with self.yolo_locks[processor]:
                values = self._models.batch(images, model, processor == "poses")
            self.record(processor, perf_counter() - started)
        else:
            detect = self.objects if processor == "objects" else self.poses
            values = []
            for image in images:
                if cancelled.is_set():
                    return
                values.append(detect(image, model))
        for index, image, result in zip(positions, images, values, strict=True):
            results[index] = image.shape[:2], result
        return results

    @timed
    def censorships(self, path, sample, model):
        from .censorships import ensure_checkpoint

        cancelled = self.cancelled["censorships"]
        if self.censorship_model != model:
            ensure_checkpoint(self.data, model, lambda *_: None, cancelled.is_set)
            if cancelled.is_set():
                return
            self.censorship_model = model
        image = self.pixels(path, sample)
        hits = {}
        detector = self.detector_sessions.get("censorships", self._models)
        with self.yolo_locks.get("censorships", self.yolo_locks["objects"]):
            results = list(detector.objects(image, "censorships/" + model, threshold=0.01))
        for label, score, box in results:
            if label not in hits or score > hits[label][0]:
                hits[label] = score, box
        return {label: (score, self._catalog.censorship_preview(image, box))
                for label, (score, box) in hits.items()}

    @timed
    def depth(self, path):
        rgb = self.pixels(path, None)
        with self.yolo_locks["depth"]:
            return self._models.depth(rgb)

    def configure_overlays(self, templates):
        from .overlays import Matcher

        self.matcher = Matcher(templates)

    @timed
    def overlays(self, path, sample, keys):
        import cv2
        import numpy as np

        if sample is None:
            photo = self._catalog.still_image(path)
            photo.thumbnail((960, 960))
            frame = cv2.cvtColor(np.asarray(photo), cv2.COLOR_RGB2BGR)
        else:
            frame = cv2.imdecode(np.frombuffer(sample, np.uint8), cv2.IMREAD_COLOR)
            if frame is None:
                raise self._catalog.InvalidMedia("Unreadable saved frame")
        if not self.cancelled["overlays"].is_set():
            return list(self.matcher.detect(frame, keys))

    @timed
    def audio(self, path, prompts):
        from .audio import Clap, audio_windows

        windows = audio_windows(path)
        for first in windows:
            if not hasattr(self, "classifier") or self.classifier.prompts != prompts:
                self.classifier = Clap(self.data, prompts)
            if not self.cancelled["audio"].is_set():
                return self.classifier.classify(chain([first], windows))
            return
        return {}

    def configure_detector(self, processor, run, share_parsing=False):
        detector = self._catalog.Models(self.data)
        detector.configure_yolo(run)
        detector.share_parsing = share_parsing
        self.detector_sessions[processor] = detector
        self.yolo_locks[processor] = Lock()
        if processor == "hair":
            # The parsing graph accepts one frame per call. Each lane owns its ONNX session.
            self.parsing_lanes = cycle(("skin_tones", "hair"))
            self.shared_parsing_lanes = share_parsing

    def set_label_threshold(self, threshold):
        self._models.label_threshold = threshold

    def configure_yolo(self, run):
        self.cuda = run.device == "CUDA"
        self._models.configure_yolo(run)

    def configure_faces(self, device):
        self._models.configure_faces(device)

    def parsing_session(self, path, blob):
        if self.shared_parsing_lanes:
            lane = ("skin_tones", "hair")[hash(path if blob is None else blob) % 2]
        else:
            lane = next(self.parsing_lanes)
        return self.detector_sessions.get(lane, self._models), self.yolo_locks.get(lane, self.yolo_locks["objects"])

    @timed
    def hair(self, path, blob):
        from .skin_tones import SKIN_MODEL

        rgb = self.pixels(path, blob)
        detector, lock = self.parsing_session(path, blob)
        return rgb.shape[:2], detector.hair_segments(rgb, SKIN_MODEL, lock)

    @timed
    def skin_tones(self, path, blob, sampling):
        from .skin_tones import SKIN_MODEL

        rgb = self.pixels(path, blob)
        detector, lock = self.parsing_session(path, blob)
        _, samples = detector.face_segments(rgb, SKIN_MODEL, sampling, lock)
        return rgb.shape[:2], samples

    @timed
    def objects(self, rgb, model):
        with self.yolo_locks["objects"]:
            return list(self._models.objects(rgb, model))

    @timed
    def poses(self, rgb, model):
        with self.yolo_locks["poses"]:
            return list(self._models.poses(rgb, model))

    @timed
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
    exposed=("watch_paths", "index_reading", "cancel", "clear_memory", "timings", "next_samples", "detect",
             "discover", "discovery_page", "stat", "dimensions", "digest", "encoding", "preview", "image", "sample",
             "depth", "audio", "censorships", "configure_overlays", "overlays", "configure_yolo", "objects", "poses", "faces",
             "skin_tones", "hair", "configure_detector", "configure_faces", "set_label_threshold"),
)
