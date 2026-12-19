"""The indexer owns SQLite. Queries and face clustering have independent event loops."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from itertools import islice
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot
from send2trash import send2trash

from .catalog import Catalog, FaceQueue, in_sources
from .pack import pack_files
from .scan_process import ScanManager
from .search import NO_IDENTITY, Batch, Library, face_tree


class Indexer(QObject):
    restored = Signal(object, object)
    released = Signal(object)
    progress = Signal(object, int, int, int)
    batch = Signal(object, object)
    finished = Signal(object)
    scan_detail = Signal(object, str)
    deleted = Signal(object, int, int)
    pack_progress = Signal(bool, str)
    packed = Signal(object, bool)

    def __init__(self, data, *, in_memory=False):
        super().__init__()
        self.data = data
        self.in_memory = in_memory
        self.catalog = None
        self.manager = None
        self.paths = []

    def start_tasks(self, cleanup):
        self.stop_tasks()
        manager = ScanManager()
        manager.start()
        self.manager = manager
        cleanup.callback(self.stop_tasks)
        self.catalog.tasks = self.catalog.models = manager.tasks(self.data)

    def stop_tasks(self, *, complete=False):
        if self.manager is not None:
            if complete:
                self.manager.shutdown()
            else:
                self.manager.kill()
            self.manager.job.Close()
            self.catalog.tasks = self.catalog.models = None
            self.manager = None

    def begin(self, roots, stop, distance):
        if self.catalog is None:
            self.catalog = Catalog(self.data, in_memory=self.in_memory)
        self.stop = stop
        self.distance = distance
        self.roots = roots
        self.updated = set()
        self.completed = []
        self.pending = deque()
        self.waiting = set()
        self.paths = []

    @Slot(object, object, int)
    def restore(self, roots, stop, distance):
        self.begin(roots, stop, distance)
        self.paths = self.known_paths()
        self.total = len(self.paths)
        self.restored.emit(stop, self.paths)
        self.snapshot()

    @Slot(object, object, int, int, str, object, float, int, int, object, bool, object, object)
    def scan(
        self, roots, stop, distance, frame_count, frame_quality, yolo, face_confidence, face_threads,
        scan_threads, processors, missing_only, audio_prompts, overlays,
    ):
        self.face_threads = face_threads
        self.scan_threads = scan_threads
        self.begin(roots, stop, distance)
        self.catalog.processors = processors
        self.catalog.audio_prompts = audio_prompts
        self.catalog.overlay_keys = set(overlays)
        self.overlays = overlays
        self.catalog.missing_only = missing_only
        self.catalog.object_model = yolo.model
        self.catalog.pose_model = yolo.pose_model
        self.scan_yolo = yolo
        self.catalog.face_confidence = face_confidence
        self.frame_count = frame_count
        self.catalog.frame_quality = frame_quality
        self.advance(stop, first=True)

    def plan_scan(self, stop):
        roots = self.roots
        # A network directory read can block even after Stop. Only the filesystem
        # task owns that read, so the indexer can still publish the local catalog.
        pool = ThreadPoolExecutor(max_workers=1)
        discovery = pool.submit(self.catalog.tasks.discover, roots)
        pool.shutdown(wait=False)
        if not stop.is_set():
            self.paths = self.known_paths()
            self.scan_detail.emit(stop, f"catalog known_paths={len(self.paths)}")
            if self.paths:
                self.snapshot()
        # Keep catalog edits queued until this scan has its own scope. Stop
        # wakes the indexer immediately even if directory enumeration is blocked.
        while not discovery.done():
            if stop.wait(0.04):
                break
        if not stop.is_set():
            discovered = discovery.result()
            self.scan_detail.emit(stop, f"discovery files={len(discovered)} planning_cache=True")
            cached, pending = self.catalog.plan(discovered, stop, self.frame_count)
        if stop.is_set():
            self.total = len(self.paths)
            if not self.paths:
                QTimer.singleShot(0, self, lambda: self.show_known(stop))
            return
        # Only a complete directory walk can confirm that a cached path is gone.
        # Retain the media and analysis by digest for files that return or move.
        missing = [path for path in self.paths if path not in discovered]
        if missing:
            with self.catalog.db:
                self.catalog.db.executemany(
                    "DELETE FROM files WHERE path=?", ((str(path),) for path in missing)
                )
            for path in missing:
                self.scan_detail.emit(stop, f"catalog removed reason=missing path={path}")
        # Pending analysis doesn't invalidate a file's existing preview.
        self.waiting = set(self.paths).intersection(pending)
        reuse_snapshot = bool(self.paths) and not missing
        self.paths = cached
        self.total = len(cached) + len(pending)
        self.pending = deque(pending)
        self.progress.emit(stop, len(cached), self.total, 0)
        if not reuse_snapshot:
            self.snapshot()
        self.published = monotonic()

    def known_paths(self):
        known = (Path(name) for (name,) in self.catalog.db.execute("SELECT path FROM files"))
        return [path for path in known if in_sources(path, self.roots)]

    def show_known(self, stop):
        if stop is not self.stop:
            return
        self.paths = self.known_paths()
        self.total = len(self.paths)
        self.snapshot()

    def snapshot(self):
        self.catalog.set_scope([*self.paths, *self.waiting])
        self.batch.emit(self.stop, Library(self.catalog.db, self.distance))
        self.completed.clear()

    def advance(self, stop, *, first=False):
        if stop is not self.stop:
            return
        with ExitStack() as cleanup:
            cleanup.callback(self.released.emit, stop)
            if first:
                self.start_tasks(cleanup)
                self.plan_scan(stop)
                if not stop.is_set() and "overlays" in self.catalog.processors:
                    self.catalog.tasks.configure_overlays(self.overlays)
                if not stop.is_set() and self.catalog.processors & {"objects", "poses"}:
                    self.catalog.models.configure_yolo(self.scan_yolo)
            else:
                cleanup.callback(self.stop_tasks)
            if not first or not stop.is_set():
                self.index_batch(stop)
            if self.pending and not stop.is_set():
                QTimer.singleShot(0, self, lambda: self.advance(stop))
                # Only a queued continuation keeps the model sessions alive.
                cleanup.pop_all()
                return
            self.stop_tasks(complete=not stop.is_set())
            cleanup.pop_all()
        self.finished.emit(stop)

    def index_batch(self, stop):
        faces = FaceQueue(self.catalog, self.face_threads, stop)
        pool = ThreadPoolExecutor(max_workers=self.scan_threads)
        while self.pending and not stop.is_set():
            paths = list(islice(self.pending, self.scan_threads))
            started = monotonic()
            for i, path in enumerate(paths, len(self.paths) + 1):
                self.scan_detail.emit(stop, f"index start file={i}/{self.total} path={path}")
            for file in self.catalog.prepare(paths, pool, stop, self.frame_count):
                if stop.is_set():
                    break
                self.scan_detail.emit(
                    stop, f"index processing file={len(self.paths) + 1}/{self.total} path={file.path}"
                )
                changed = self.catalog.index(file, self.frame_count, stop, faces, pool)
                result = "updated" if changed else "interrupted" if stop.is_set() else "reused"
                self.scan_detail.emit(
                    stop, f"index file={len(self.paths) + 1}/{self.total} result={result} "
                    f"index_ms={(monotonic() - started) * 1000:.2f} path={file.path}"
                )
                if stop.is_set() and not changed:
                    break
                self.pending.popleft()
                self.waiting.discard(file.path)
                self.paths.append(file.path)
                self.completed.append(file.path)
                if changed:
                    self.updated.add(file.path)
            if monotonic() - self.published >= 0.4:
                break
        pool.shutdown(wait=False, cancel_futures=True)
        faces.finish()
        processed = len(self.paths)
        if stop.is_set():
            self.paths.extend(self.waiting)
            self.waiting.clear()
            self.pending.clear()
        if self.completed:
            self.catalog.set_scope(self.completed)
            self.batch.emit(stop, Batch(self.catalog.db))
            self.completed.clear()
            self.published = monotonic()
        self.progress.emit(stop, processed, self.total, len(self.updated))

    @Slot(object, str, bool, object, object)
    def pack(self, groups, name, copy_mode, ask, preview_pool):
        preview_pool.waitForDone()
        paths = {p: p for p in self.paths}
        moved = {}
        db = self.catalog.db

        def record(source, target):
            existing = paths.get(target, target)
            stat = target.stat()
            with db:
                db.execute("DELETE FROM files WHERE path=?", (str(existing),))
                db.execute(
                    "INSERT INTO files SELECT ?, ?, ?, media FROM files WHERE path=?",
                    (str(target), stat.st_size, stat.st_mtime_ns, str(source)),
                )
                if not copy_mode:
                    db.execute("DELETE FROM files WHERE path=?", (str(source),))
                    del paths[source]
                    moved[str(source)] = str(target)
            paths[target] = target
            if source in self.updated:
                self.updated.add(target)
            if not copy_mode:
                self.updated.discard(source)

        complete = pack_files(
            groups, name, copy_mode, ask, record, self.pack_progress.emit
        )
        self.paths = [path for path in paths.values() if in_sources(path, self.roots)]
        self.total = len(self.paths)
        self.packed.emit(moved, complete)
        self.snapshot()

    @Slot(object, object, object)
    def delete_files(self, paths, preview_pool, trace):
        # Windows requires the preview decoder to release its file handle first.
        preview_pool.waitForDone()
        send2trash(paths)
        with self.catalog.db:
            self.catalog.db.executemany(
                "DELETE FROM files WHERE path=?", ((p,) for p in paths)
            )
        removed = set(paths)
        self.waiting.difference_update(map(Path, removed))
        self.paths = [p for p in self.paths if str(p) not in removed]
        pending = [p for p in self.pending if str(p) not in removed]
        self.pending = deque(pending)
        self.total = len(self.paths) + len(pending)
        self.updated.intersection_update(self.paths)
        self.deleted.emit(trace, len(paths), self.total)
        self.snapshot()
        self.progress.emit(self.stop, len(self.paths), self.total, len(self.updated))

    @Slot(object, str)
    def name_group(self, face_ids, name):
        self.catalog.name_group(face_ids, name)
        self.snapshot()

    @Slot(int, str, str, object)
    def relabel(self, media, path, kind, yolo):
        self.detect_selected(media, path, kind, yolo, poses=False)

    @Slot(int, str, str, object)
    def pose_selected(self, media, path, kind, yolo):
        self.detect_selected(media, path, kind, yolo, poses=True)

    def detect_selected(self, media, path, kind, yolo, *, poses):
        with ExitStack() as cleanup:
            self.start_tasks(cleanup)
            self.catalog.models.configure_yolo(yolo)
            model = yolo.pose_model if poses else yolo.model
            self.catalog.relabel(media, path, kind, model, poses=poses)
            cleanup.pop_all()
        self.stop_tasks(complete=True)
        self.snapshot()

    @Slot()
    def close(self):
        self.stop = None
        self.stop_tasks()
        if self.catalog is not None:
            self.catalog.db.close()
        QThread.currentThread().quit()


class Grouper(QObject):
    grouped = Signal(object, object, object)

    @Slot(object, object)
    def group(self, library, faces):
        self.grouped.emit(library, faces, face_tree(faces))


class Worker(QObject):
    loaded = Signal(object, object, object, object, object, object, object, object, int, object)
    results = Signal(object, object, object, object, object, object)
    cluster = Signal(object, object)

    def __init__(self, distance):
        super().__init__()
        self.distance = distance
        self.library = None
        self.busy = False
        self.dirty = False
        self.timer = QTimer(self, singleShot=True, interval=3000)
        self.timer.timeout.connect(self.group)

    @Slot(object, object)
    def receive(self, stop, batch):
        if isinstance(batch, Library):
            self.timer.stop()
            self.stop = stop
            self.library = batch
            self.raw = {f["id"]: f for f in batch.raw_faces}
            self.dirty = False
            if self.distance != batch.distance:
                batch.regroup(self.distance)
        else:
            self.library.merge(batch)
            incoming = {face["id"]: face for face in batch.raw_faces}
            obsolete = [
                key for key, face in self.raw.items()
                if face["media"] not in self.library.features
                or (face["media"] in batch.features and key not in incoming)
            ]
            if obsolete or incoming.keys() - self.raw.keys():
                for key in obsolete:
                    del self.raw[key]
                self.raw.update(incoming)
                self.dirty = True
                if not self.timer.isActive():
                    self.timer.start()
        self.publish()

    @Slot(object)
    def finish(self, stop):
        if self.library is not None and self.stop is stop:
            self.group()

    @Slot()
    def group(self):
        if self.dirty and not self.busy:
            self.timer.stop()
            self.busy = True
            self.dirty = False
            self.cluster.emit(self.library, [self.raw[i] for i in sorted(self.raw)])

    @Slot(object, object, object)
    def grouped(self, library, faces, tree):
        self.busy = False
        if self.library is library:
            library.raw_faces = faces
            library.tree = tree
            library.regroup(self.distance)
            self.publish()
        if not self.timer.isActive():
            self.group()

    @Slot(int)
    def regroup(self, distance):
        self.distance = distance
        if self.library is not None:
            self.library.regroup(distance)
            self.publish()

    def publish(self):
        self.loaded.emit(
            self.stop,
            self.library.identities,
            list(self.library.faces.values()),
            self.library.label_index.copy(),
            dict(self.library.palettes),
            self.library.quality_counts.copy(),
            set(self.library.features),
            [(i["media"], i["audio"]) for i in self.library.items if i["audio"]],
            len(self.library.people[NO_IDENTITY]),
            [(i["media"], i["overlays"]) for i in self.library.items if i["overlays"]],
        )

    @Slot(object, object)
    def search(self, stop, query):
        if stop is self.stop:
            items = self.library.search(query)
            index = self.library.group_index
            self.results.emit(
                stop, query, items, index, self.library.groups if index is not None else None,
                self.library.pose_groups,
            )

    @Slot()
    def close(self):
        self.timer.stop()
        QThread.currentThread().quit()
