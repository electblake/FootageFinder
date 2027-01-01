"""Per-run jobs. Only the catalog owner dispatches and applies batches."""

import sqlite3
from itertools import chain, islice
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from threading import Event, Lock
from time import monotonic

from .file_scope import TargetBatches
from .skin_tones import Sampling


@dataclass
class Task:
    name: str
    background: bool = False
    log_only: bool = False
    start: float = field(default_factory=monotonic)
    stage: str = ""
    done: int = 0
    total: int = 0
    step: tuple[str, int, int] | None = None
    step_rate: str = ""
    rate: str = ""
    worked: bool = False
    dismissed: bool = False


class Job:
    def __init__(self, name, *, background=False, log_only=False, cancel=None):
        self.task = Task(name, background, log_only)
        self.lock = Lock()
        self.cancel = cancel
        self.paused = False
        self.ending = ""

    def pause(self):
        with self.lock:
            self.paused = not self.paused

    def clear(self):
        with self.lock:
            self.ending = "Clearing"
            self.paused = False

    def stop(self):
        with self.lock:
            self.ending = "Stopping"
            self.paused = False
        if self.cancel is not None:
            self.cancel()


class ItemQueue(Job):
    """The GUI dispatches one item and accounts for it on worker delivery."""

    def __init__(self, name):
        super().__init__(name)
        self.waiting = deque()
        self.current = None

    def append(self, items):
        self.waiting.extend(items)
        self.task.total += len(items)

    def take(self):
        self.current = self.waiting.popleft()
        return self.current

    def complete(self):
        self.task.done += 1
        self.current = None
        self.task.step = None
        self.task.stage = ""

    def clear(self):
        super().clear()
        self.waiting.clear()

    def stop(self):
        super().stop()
        self.waiting.clear()


class TransferQueue(ItemQueue):
    def __init__(self):
        super().__init__("Pack to Folder")
        self.batches = deque()
        self.reservations = []

    def append_stream(self, stream, count):
        self.batches.append(iter(stream))
        self.task.total += count
        self.fill()

    def append(self, items):
        self.append_stream(items,len(items))

    def fill(self):
        if self.ending:
            self.batches.clear()
        while not self.waiting and self.batches:
            self.waiting.extend(islice(self.batches[0],512))
            if not self.waiting:
                self.batches.popleft()

class DeleteQueue(ItemQueue):
    """Reserve paths on disk and feed the recycle worker one bounded batch at a time."""
    def __init__(self):
        super().__init__("Recycle Bin")
        self.sources = deque()
        self.seen = sqlite3.connect("")
        self.seen.execute("CREATE TABLE reserved(path TEXT PRIMARY KEY) WITHOUT ROWID")

    def add_paths(self, paths):
        self.sources.append(iter((paths,)))
        self.task.total += len(paths)

    def add_matches(self, matches):
        batches = matches.targets()
        first = next(batches, ())
        self.sources.append(chain((first,), batches))
        self.task.total += len(matches)

    def fill(self):
        if self.ending:
            self.sources.clear()
        while self.sources and not self.waiting:
            batch = next(self.sources[0], None)
            if batch is None:
                self.sources.popleft()
                continue
            with self.seen:
                for path in batch:
                    if self.seen.execute("INSERT OR IGNORE INTO reserved VALUES(?)",(path,)).rowcount:
                        self.waiting.append(path)
                    else:
                        self.task.total -= 1


@dataclass(eq=False)
class WorkItem:
    stage: str
    scope: Event
    total: int = 0
    done: int = 0
    query: object = None
    ready: Event = field(default_factory=Event)
    canceled: Event = field(default_factory=Event)

    paused: bool = False
    phase: str = ""
    phase_start: float = 0.0

    def begin_phase(self, name, total):
        self.phase_start = monotonic()
        self.done = 0
        self.total = total
        self.phase = name

    def cancel(self):
        self.canceled.set()
        self.ready.set()

    def start(self):
        while not self.ready.wait(0.05):
            if self.scope.is_set():
                return False
        return not self.stopped()

    def cancelled(self):
        return self.canceled.is_set() or self.scope.is_set()

    def stopped(self):
        # Called by the worker between units of work. Cancellation and shutdown
        # must release a paused worker even if Resume is never pressed.
        while self.paused and not self.cancelled():
            self.ready.wait(0.05)
        return self.cancelled()

    def set_paused(self, paused):
        self.paused = paused
        if paused:
            self.ready.clear()
        else:
            self.ready.set()


class WorkQueue(ItemQueue):
    def pause(self):
        super().pause()
        if self.current and self.current.query is not None:
            self.current.set_paused(self.paused)

    def dispatch(self):
        if self.current is None and self.waiting and not self.paused and not self.ending:
            item = self.take()
            self.task.stage = item.stage
            item.ready.set()
            return item

    def clear(self):
        if self.current and self.current.query is not None:
            if not self.current.phase:
                self.current.cancel()
            self.current.set_paused(False)
        for item in self.waiting:
            item.cancel()
        super().clear()

    def stop(self):
        if self.current is not None:
            self.current.cancel()
        for item in self.waiting:
            item.cancel()
        super().stop()


@dataclass(frozen=True)
class ScanRequest:
    name: str
    action: str
    roots: dict
    distance: int
    frame_count: int
    frame_quality: str
    yolo: object
    face_confidence: float
    face_threads: int
    scan_threads: int
    processors: frozenset
    missing_only: bool
    audio_prompts: tuple
    overlays: dict
    selected: tuple = ()
    segments: bool = False
    sampling: Sampling = Sampling()
    segment_model: str | None = None
    censorship_run: object = None
    label_confidence: float = 0.35
    refresh_roots: dict | None = None
    face_device: str = "CPU"
    video_only: frozenset = frozenset()
    orientation: str = "All"
    kind: str = "All media"
    retry_missing: bool = False
    match_threshold: float = 0

    @property
    def catalog_samples(self):
        return self.retry_missing or (not self.missing_only and self.processors in ({"hair"}, {"skin_tones"}))

    @property
    def queue_key(self):
        processor, = self.processors
        return "segments" if self.segments else processor

    @property
    def units(self):
        return len(self.selected) or 1


class ScanJob(Job):
    """GUI-owned FIFO of requests sharing a detector and Activity row."""

    def __init__(self, request):
        super().__init__(request.name, background=not request.missing_only)
        self.batches = deque()
        # The GUI can stop this lane even before the indexer starts discovery.
        self.auto_faces = (QueueJob("faces", request.face_threads)
                           if request.missing_only and "faces" in request.processors else None)
        self.sample_queue = None
        self.view_roots = request.roots
        self.publish_cached_view = True
        self.paused_samples = None
        self.append(request)

    def append(self, request):
        self.batches.append(request)
        self.task.total += request.units
        if self.cancel is None:
            self.task.stage = "Waiting"

    def next_request(self):
        request = self.batches.popleft()
        if isinstance(request.selected,TargetBatches):
            paths = request.selected.take()
            if request.selected.pending:
                self.batches.appendleft(request)
            return replace(request,selected=paths)
        return request

    def clear(self):
        super().clear()
        self.batches.clear()

    def stop(self):
        super().stop()
        self.batches.clear()


NAMES = {"depth": "Depth", "segments": "Segments", "censorships": "Censorships", "objects": "Labels", "poses": "Poses", "faces": "Faces",
         "skin_tones": "Skin Tones", "hair": "Hair Color", "overlays": "Overlays", "audio": "Audio"}


class QueueJob(Job):
    """FIFO dispatch with bounded in-flight work and exactly-once delivery."""

    def __init__(self, processor, workers=1, parent=None):
        super().__init__(NAMES[processor], background=True)
        self.parent = parent
        self.processor = processor
        self.limit = workers
        self.waiting = deque()
        self.active = deque()
        self.targets = set()
        self.restart()

    def restart(self):
        self.task = Task(NAMES[self.processor], background=True)
        self.ending = ""
        self.paused = False
        self.offset = self.total = 0
        self.pool = ThreadPoolExecutor(max_workers=self.limit, thread_name_prefix=self.processor)

    def enqueue(self, key, item):
        with self.lock:
            if self.ending or key in self.targets:
                return False
            self.targets.add(key)
            self.waiting.append(item)
            self.total += 1
            return True

    def pump(self, submit, apply, cancel):
        with self.lock:
            parent_ending = self.parent.ending if self.parent else ""
            if self.ending or parent_ending:
                self.waiting.clear()
            if "Stopping" in (self.ending, parent_ending):
                if self.active:
                    cancel(self.processor)
                for _, future in self.active:
                    future.cancel()
                self.active.clear()
            # Each sample result replaces one independent (media, seconds) row.
            # A slow sample must not hold completed samples or idle their workers.
            for _ in range(len(self.active)):
                items, future = self.active[0]
                if not future.done():
                    if self.processor not in {"hair", "skin_tones"}:
                        break
                    self.active.rotate(-1)
                    continue
                self.active.popleft()
                apply(self.processor, items, future.result())
                self.offset += len(items)
            paused = self.paused or (self.parent and self.parent.paused)
            while self.waiting and not paused and len(self.active) < self.limit:
                size = 4 if self.processor in {"objects", "segments", "poses"} else 1
                items = [self.waiting.popleft() for _ in range(min(size, len(self.waiting)))]
                self.active.append((items, submit(self, items)))

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.waiting.clear()
        self.active.clear()
        self.targets.clear()
