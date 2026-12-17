"""The indexer owns SQLite. Queries and face clustering have independent event loops."""

from time import monotonic

from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot
from send2trash import send2trash

from .catalog import Catalog
from .pack import pack_files
from .search import Batch, Library, face_tree


class Indexer(QObject):
    progress = Signal(object, int, int, int)
    batch = Signal(object, object)
    finished = Signal(object)
    indexing = Signal(object, str)
    pack_progress = Signal(bool, str)
    packed = Signal(object, bool)

    def __init__(self, data, *, in_memory=False):
        super().__init__()
        self.data = data
        self.in_memory = in_memory
        self.catalog = None
        self.paths = []

    @Slot(object, object, int, int, str, float, object)
    def scan(self, roots, stop, distance, frame_count, model, face_confidence, processors):
        if self.catalog is None:
            self.catalog = Catalog(self.data, in_memory=self.in_memory)
        self.catalog.processors = processors
        self.catalog.object_model = model
        self.catalog.face_confidence = face_confidence
        self.stop = stop
        self.distance = distance
        self.frame_count = frame_count
        cached, pending = self.catalog.plan(roots, stop, frame_count)
        if stop.is_set():
            self.finished.emit(stop)
            return
        self.paths = cached
        self.total = len(cached) + len(pending)
        self.pending = iter(pending)
        self.updated = set()
        self.completed = []
        self.progress.emit(stop, len(cached), self.total, 0)
        self.snapshot()
        self.published = monotonic()
        self.advance(stop)

    def snapshot(self):
        self.catalog.set_scope(self.paths)
        self.batch.emit(self.stop, Library(self.catalog.db, self.distance))
        self.completed.clear()

    def advance(self, stop):
        if stop is not self.stop:
            return
        if not stop.is_set():
            for path in self.pending:
                self.indexing.emit(stop, str(path))
                changed = self.catalog.index(path, self.frame_count, stop)
                if stop.is_set() and not changed:
                    break
                self.paths.append(path)
                self.completed.append(path)
                if changed:
                    self.updated.add(path)
                if monotonic() - self.published >= 0.4:
                    break
        done = stop.is_set() or len(self.paths) == self.total
        if self.completed:
            self.catalog.set_scope(self.completed)
            self.batch.emit(stop, Batch(self.catalog.db))
            self.completed.clear()
            self.published = monotonic()
        self.progress.emit(stop, len(self.paths), self.total, len(self.updated))
        if done:
            self.finished.emit(stop)
        else:
            QTimer.singleShot(0, self, lambda: self.advance(stop))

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
        self.paths = list(paths.values())
        self.total = len(self.paths)
        self.packed.emit(moved, complete)
        self.snapshot()

    @Slot(object, object)
    def delete_files(self, paths, preview_pool):
        # Windows requires the preview decoder to release its file handle first.
        preview_pool.waitForDone()
        send2trash(paths)
        with self.catalog.db:
            self.catalog.db.executemany(
                "DELETE FROM files WHERE path=?", ((p,) for p in paths)
            )
        removed = set(paths)
        self.paths = [p for p in self.paths if str(p) not in removed]
        pending = [p for p in self.pending if str(p) not in removed]
        self.pending = iter(pending)
        self.total = len(self.paths) + len(pending)
        self.updated.intersection_update(self.paths)
        self.snapshot()
        self.progress.emit(self.stop, len(self.paths), self.total, len(self.updated))

    @Slot(object, str)
    def name_group(self, face_ids, name):
        self.catalog.name_group(face_ids, name)
        self.snapshot()

    @Slot(int, str, str, str)
    def relabel(self, media, path, kind, model):
        self.catalog.relabel(media, path, kind, model)
        self.snapshot()

    @Slot()
    def close(self):
        if self.catalog is not None:
            self.catalog.db.close()
        QThread.currentThread().quit()


class Grouper(QObject):
    grouped = Signal(object, object, object)

    @Slot(object, object)
    def group(self, library, faces):
        self.grouped.emit(library, faces, face_tree(faces))


class Worker(QObject):
    loaded = Signal(object, object, object, object, object, object)
    results = Signal(object, object, object, object)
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
            self.library.append(batch)
            if batch.raw_faces:
                self.raw.update((f["id"], f) for f in batch.raw_faces)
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
            set(self.library.features),
        )

    @Slot(object, object)
    def search(self, stop, query):
        if stop is self.stop:
            items = self.library.search(query)
            index = self.library.group_index
            self.results.emit(
                query, items, index, self.library.groups if index is not None else None
            )

    @Slot()
    def close(self):
        self.timer.stop()
        QThread.currentThread().quit()
