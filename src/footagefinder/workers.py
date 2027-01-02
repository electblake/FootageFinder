"""The indexer owns SQLite. Queries and face clustering have independent event loops."""

import json
import sqlite3
from os.path import dirname, normcase, splitext
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from threading import Lock
from time import monotonic

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QThread, QTimer, Signal, Slot
from send2trash import send2trash

from . import search_index
from .search_expression import parse
from . import cache
from .catalog import Catalog, CatalogView, Detections, FileStamp, IMAGES, ScanFile, Target, VIDEOS, in_sources
from .discovery import finish_discovery, record_batches
from .browse_groups import BrowseGroups
from .sample_facets import SampleFacets
from .catalog_facets import CatalogFacets
from .file_scope import BrowseQuery, CatalogMatches, FileScope, ResultSnapshot, browse_functions
from .group_cache import GroupCache
from .jobs import NAMES, QueueJob, WorkItem
from .pack import PackSelection, pack_file
from .scan_process import ScanManager
from .search import NO_IDENTITY, Batch, FaceGroups, Library, Query, face_tree


class IndexWatch:
    """The indexer publishes immutable readings. The UI can read them while SQLite or a worker is busy."""
    def __init__(self, tasks, items):
        self.tasks = tasks
        self.items = items
        self.outcomes = {}
        self.slow = {}
        self.started = {}
        self.reading = None
        self.next_poll = 0
        self.tasks.watch_paths(list(items))

    def enter(self, path, stage, worker=True):
        self.path = path
        self.stage = stage
        self.worker = worker and stage in ("Hashing media", "Reading video", "Sampling video")
        item, size = self.items[path]
        now = monotonic()
        self.started.setdefault(item, now)
        self.reading = item, stage, 0, size, now
        self.next_poll = 0

    def observe(self):
        now = monotonic()
        if self.worker and now >= self.next_poll:
            self.next_poll = now + .25
            measured = self.tasks.index_reading(self.path)
            if measured is not None:
                stage, done = measured
                item, size = self.items[self.path]
                if stage != self.stage and not (self.stage == "Hashing media" and stage == "Demuxing video"):
                    return
                if (stage, done) != self.reading[1:3]:
                    self.reading = item, stage, done, size, now


@dataclass(frozen=True)
class ViewUpdate:
    database: Path
    paths: tuple
    face_confidence: float
    models: frozenset
    restoring: bool = False


@dataclass(frozen=True)
class CatalogScope:
    database: Path
    roots: dict
    confidence: float
    models: frozenset


class PackWorker(QObject):
    transferred = Signal(object, str, object)
    finished = Signal(str, object)

    def __init__(self, database):
        super().__init__()
        self.database = database

    @Slot(object, object, object)
    def pack_from_catalog(self, item, ask, preview_pool):
        with closing(sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT media FROM files WHERE path=?", (str(item.source),)).fetchone()
        self.transfer(item, ask, preview_pool, row[0] if row else None)

    @Slot(object, object, object, object)
    def transfer(self, item, ask, preview_pool, media):
        preview_pool.waitForDone()
        outcome = pack_file(item, ask)
        self.transferred.emit(item, outcome, media)
        self.finished.emit(outcome, media)


class PackCatalog(QObject):
    """Process transfer bookkeeping on the thread that owns the catalog."""
    ready = Signal(object, object, object, object)
    published = Signal()

    @Slot(object, object, object)
    def prepare(self, item, ask, preview_pool):
        db = self.parent().catalog.db
        row = db.execute("SELECT media FROM files WHERE path=?", (str(item.source),)).fetchone()
        self.ready.emit(item, ask, preview_pool, row[0] if row else None)

    @Slot(object, str, object)
    def record(self, item, outcome, media):
        self.parent().record_pack(item, outcome, media)

    @Slot(bool)
    def publish(self, independent):
        self.parent().publish_pack()
        if independent:
            self.published.emit()


class Indexer(QObject):
    source_stats = Signal(object)
    folder_totals = Signal(object)

    disk_discovered = Signal(object, object)
    reuse_view = Signal(object)
    view_changed = Signal(object)
    retarget_view = Signal(object)
    skin_results_cleared = Signal(object)
    cache_progress = Signal(object, int, int, float)
    metadata_progress = Signal(object, int, int, float)
    discovery_progress = Signal(object, str, int, int, int, int, int)
    sample_ready = Signal(object, object)
    cache_sizes_ready = Signal(object, str)
    memory_cleared = Signal(str)
    browser_opened = Signal(object, object)
    catalog_facets = Signal(object, object)
    restored = Signal(object, int)
    restore_progress = Signal(object, str, int, float)
    grouping = Signal(object, object, int)
    grouped_count = Signal(object, int, bool)
    released = Signal(object)
    progress = Signal(object, int, int, int, int, float)
    batch = Signal(object, object, object)
    finished = Signal(object)
    queues_started = Signal(object, object)
    queue_finished = Signal(object, object)
    queue_progress = Signal(object, object, int, int, float)
    index_started = Signal(object, object, str)
    index_finished = Signal(object, object)
    file_failed = Signal(object, int, str)
    no_video = Signal(object, int)
    scan_problem = Signal(object, str)
    scan_detail = Signal(object, str)
    deleted = Signal(str, int, object)
    recycle_failed = Signal(str)
    removed = Signal(object)

    def __init__(self, data, *, in_memory=False):
        super().__init__()
        self.data = data
        self.in_memory = in_memory
        self.restore_reference = None
        self.paged_scope = False
        self.segment_models = frozenset()
        self.catalog = None
        self.pack_catalog = PackCatalog(self)
        self.manager = None
        self.pool = None
        self.unindexed_count = 0
        self.paths = {}

        self.restoring = False
        self.processing = False
        self.display_request_lock = Lock()
        self.display_request_stop = None
        self.browse_request = None
        self.view_deferred = False
        self.deferred_paths = {}
        self.published_scope = None
        self.pack_sources = set()
        self.pack_targets = set()

    def start_tasks(self, cleanup):
        self.stop_tasks()
        manager = ScanManager()
        manager.start()
        self.manager = manager
        cleanup.callback(self.stop_tasks)
        self.catalog.tasks = self.catalog.models = manager.tasks(self.data)

    def stop_tasks(self, *, complete=False):
        if self.pool is not None:
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.pool = None
            self.catalog.index_watch = None
            self.detections.close()
        if self.manager is not None:
            if complete:
                self.manager.shutdown()
            else:
                self.manager.kill()
            self.manager.job.Close()
            self.catalog.tasks = self.catalog.models = None
            self.manager = None

    def open_catalog(self):
        if self.catalog is None:
            self.catalog = Catalog(self.data, in_memory=self.in_memory)

    @Slot()
    def read_source_stats(self):
        self.open_catalog()
        direct = Counter(dirname(path) for path, in self.catalog.db.execute("SELECT path FROM files"))
        counts = Counter()
        for folder, count in direct.items():
            counts[Path(folder)] += count
        tree = counts.copy()
        for folder, count in counts.items():
            for parent in folder.parents:
                tree[parent] += count
        self.source_stats.emit((counts, tree))

    @Slot(str)
    def clear_memory(self, resource):
        if resource == "RAM" and self.catalog is not None:
            self.catalog.db.execute("PRAGMA shrink_memory")
        if self.manager is not None:
            self.catalog.tasks.clear_memory(resource)
        self.memory_cleared.emit(resource)

    @Slot()
    def inspect_caches(self):
        self.open_catalog()
        self.cache_sizes_ready.emit(cache.storage(self.catalog), "")

    @Slot(str)
    def maintain_database(self, action):
        result = cache.maintain(self.catalog, action)
        self.cache_sizes_ready.emit(cache.storage(self.catalog), result)

    @Slot(str)
    def clear_cache(self, name):
        cache.clear_cache(self.catalog, name)
        if self.paths and name != cache.UPDATES:
            self.snapshot()
        self.inspect_caches()

    def begin(self, roots, stop, distance):
        self.open_catalog()
        self.stop = stop
        self.distance = distance
        self.roots = roots
        self.view_roots = roots
        self.restoring = False
        self.refresh_roots = None
        self.video_only_scan = False
        self.orientation = "All"
        self.kind = "All media"
        self.pack_sources.clear()
        self.pack_targets.clear()
        self.scan_media = {}
        self.refresh_done = 0
        self.item_numbers = {}
        self.discovering = False
        self.checkpoint_roots = ()
        self.folder_work = Counter()
        self.updated = set()
        self.completed = []
        self.pending = OrderedDict()
        self.waiting = set()
        self.unindexed_count = 0
        self.paths = {}

    @Slot(object, object, object, int, float)
    def purge_folders(self, folders, roots, stop, distance, confidence):
        self.open_catalog()
        self.catalog.purge_folders(folders)
        self.restore(roots, stop, distance, confidence)

    @Slot(object, object, int, float)
    def restore(self, roots, stop, distance, confidence):
        self.begin(roots, stop, distance)
        self.catalog.face_confidence = confidence
        scope = FileScope.folders(roots)
        if not self.in_memory and scope.paths(self.catalog.db, 1, 8192):
            self.directory_counts = Counter()
            self.indexed_paths = set()
            self.open_paged_scope(stop, roots, confidence)
            return
        self.paged_scope = False
        self.paths = self.known_paths()
        self.total = len(self.paths)
        self.restored.emit(stop, self.total)
        self.restoring = True
        self.snapshot()

    def open_paged_scope(self, stop, roots, confidence):
        self.paged_scope = True
        scope = FileScope.folders(roots)
        self.published_scope = self.view_roots, self.distance
        self.browser_opened.emit(stop, CatalogScope(self.data / "library.sqlite3", roots, confidence,
                                                   self.segment_models))
        with self.catalog.db:
            self.catalog.db.execute("BEGIN")
            facets = CatalogFacets.read(self.catalog.db, scope, self.segment_models)
            if self.restore_reference is not None and self.catalog.db.execute(
                "SELECT 1 FROM browse_media WHERE media=?", (self.restore_reference,)
            ).fetchone():
                facets.reference = self.restore_reference
        self.directory_counts = Counter(facets.directories)
        self.folder_totals.emit(self.directory_counts.copy())
        self.catalog_facets.emit(stop, facets)

    @Slot(object, object, object)
    def scan(self, request, stop, job):
        self.processing = True
        self.request = request
        self.job = job
        self.scan_threads = request.scan_threads
        self.begin(request.roots, stop, request.distance)
        self.view_roots = job.view_roots
        if self.view_deferred:
            self.view_changed.emit(stop)
        self.refresh_roots = request.refresh_roots
        self.orientation = request.orientation
        self.kind = request.kind
        scope = request.roots if request.refresh_roots is None else request.refresh_roots
        self.video_only_scan = bool(request.video_only.intersection(scope))
        self.image_roots = {root: recursive for root, recursive in scope.items() if root not in request.video_only}
        parsing_threads = request.yolo.threads or QThread.idealThreadCount()
        limits = {"faces": request.face_threads, "hair": parsing_threads, "skin_tones": parsing_threads}
        self.queues = {
            name: job.auto_faces if name == "faces" and request.missing_only else
            QueueJob(name, limits.get(name, 1), None if request.missing_only else job)
            for name in NAMES if name in request.processors
        }
        self.queues_started.emit(stop, self.queues)
        self.catalog.processors = request.processors
        self.catalog.audio_prompts = request.audio_prompts
        self.catalog.overlay_keys = set(request.overlays)
        self.overlays = request.overlays
        self.catalog.missing_only = request.missing_only
        self.catalog.sampling = request.sampling
        self.catalog.object_model = request.yolo.model
        self.catalog.pose_model = request.yolo.pose_model
        self.catalog.segment_model = request.segment_model
        self.catalog.label_confidence = request.label_confidence
        self.catalog.scan_labels = "objects" in request.processors and not request.segments
        if "censorships" in request.processors:
            self.catalog.censorship_model = (request.censorship_run or request.yolo).model
        self.scan_yolo = request.yolo
        self.catalog.face_confidence = request.face_confidence
        self.frame_count = request.frame_count
        self.catalog.frame_quality = request.frame_quality
        self.advance(stop, first=True)

    def plan_scan(self, stop):
        if self.request.catalog_samples:
            self.plan_catalog_samples(stop)
            return
        if not self.request.missing_only:
            self.detect_selected(stop)
            return
        roots = self.roots if self.refresh_roots is None else self.refresh_roots
        # A network directory read can block even after Stop. Only the filesystem
        # task owns that read, so the indexer can still publish the local catalog.
        pool = ThreadPoolExecutor(max_workers=1)
        discovery = pool.submit(self.catalog.tasks.discover, roots, self.scan_threads, not self.in_memory)
        pool.shutdown(wait=False)
        same_view = self.published_scope == (self.view_roots, self.distance)
        if same_view:
            self.reuse_scan_view(stop)
        self.scan_media = self.known_paths(roots)
        self.paths = self.scan_media.copy()
        if not same_view:
            self.snapshot()
        self.paths.clear()
        known = {}
        for path in self.scan_media:
            known.setdefault(path.parent, []).append(path)
        counts = {}
        self.total = self.last_processed = self.last_updated = 0
        self.published = monotonic()
        self.discovering = True
        next_report = 0
        disk_published = False
        while not stop.is_set():
            QCoreApplication.sendPostedEvents(self.pack_catalog, QEvent.MetaCall)
            finished = discovery.done()
            if finished and not self.checkpoint_roots:
                self.checkpoint_roots = discovery.result()
            listing, position, more = self.catalog.tasks.discovery_page()
            if position and ((finished and not more) or monotonic() >= next_report):
                self.discovery_progress.emit(stop, *position)
                next_report = monotonic() + .5
            if listing:
                counts.update((folder, len(entries)) for folder, entries in listing.items())
                if finished and not more:
                    self.disk_discovered.emit(roots, Counter(counts))
                    disk_published = True
                if not self.job.ending:
                    self.plan_directories(listing, known, stop)
            if self.pending or self.detections.busy():
                self.index_batch(stop)
            self.update_display(stop)
            if finished and not more:
                break
            if not listing and (not self.pending or self.job.paused):
                stop.wait(.04)
        self.discovering = False
        if stop.is_set() or self.job.ending:
            self.paths.update(dict.fromkeys(self.waiting))
            self.waiting.clear()
            if self.job.ending == "Clearing":
                self.pending.clear()
            return
        if not disk_published:
            self.disk_discovered.emit(roots, Counter(counts))
        # Only a completed walk establishes that a previously indexed directory vanished.
        self.remove_missing([path for files in known.values() for path in files])
        self.waiting.intersection_update(self.pending)
        self.scan_detail.emit(stop, f"discovery files={sum(counts.values())} planning_cache=True")
        self.last_processed = len(self.paths) + self.unindexed_count
        self.last_updated = len(self.updated)
        self.progress.emit(stop, self.last_processed, self.total, self.last_updated,
                           self.refresh_done, monotonic())

    def plan_directories(self, listing, known, stop):
        checked = [p for folder in listing for p in known.pop(folder, ())]
        eligible, missing = self.plan_listing(listing, stop, checked)
        if stop.is_set():
            return
        self.remove_missing(missing)
        dimensions = {}
        if self.orientation != "All":
            eligible = self.orientation_matches(eligible, stop, dimensions)
        cached, pending = self.catalog.plan(eligible, stop, self.frame_count,
            lambda done, total: self.cache_progress.emit(stop, done, total, monotonic()))
        if stop.is_set():
            return
        self.folder_work.update(path.parent for path in pending)
        if not self.in_memory:
            record_batches(self.data / "discovery.sqlite3", {folder: not self.folder_work[folder] for folder in listing})
        self.waiting.update(path for path in pending if path in self.scan_media)
        self.paths.update(dict.fromkeys(cached))
        self.pending.update((path, (eligible[path], dimensions.get(path))) for path in pending)
        self.total = len(self.paths) + len(self.pending) + self.unindexed_count
        self.progress.emit(stop, len(self.paths) + self.unindexed_count, self.total,
                           len(self.updated), self.refresh_done, monotonic())

    def remove_missing(self, paths):
        paths = [path for path in paths if path not in self.pack_targets]
        if paths:
            with self.catalog.db:
                self.catalog.db.executemany("DELETE FROM files WHERE path=?", ((str(p),) for p in paths))
            self.waiting.difference_update(paths)
            self.snapshot()

    def plan_listing(self, listing, stop, checked=None):
        known = {}
        checked = self.paths if checked is None else checked
        for path in checked:
            known.setdefault(path.parent, {})[normcase(path.name)] = path
        eligible = {}
        for folder, entries in listing.items():
            saved = known.get(folder, {})
            images = self.kind != "Video" and (
                not self.video_only_scan or folder in self.image_roots
                or any(self.image_roots.get(parent) for parent in folder.parents)
            )
            extensions = (IMAGES if images else set()) | (VIDEOS if self.kind != "Image" else set())
            for name, size, modified in entries:
                if stop.is_set():
                    return eligible, []
                # Excluded media still exists. Preserve its catalog row and Windows path casing.
                path = saved.pop(normcase(name), None)
                if splitext(name)[1].lower() in extensions:
                    candidate = path if path is not None else folder / name
                    if candidate not in self.pack_sources:
                        eligible[candidate] = FileStamp(size, modified)
        absent = {path for files in known.values() for path in files.values()}
        return eligible, [path for path in checked if path in absent]

    def item_number(self, path):
        return self.item_numbers.setdefault(path, len(self.item_numbers) + 1)

    def orientation_matches(self, paths, stop, dimensions):
        matches = {}
        deferred_indexed = []
        total = len(paths)
        last_report = monotonic()
        self.metadata_progress.emit(stop, 0, total, last_report)
        results = self.catalog.dimensions(paths, self.pool, stop, self.scan_threads)
        for done, (path, size, error) in enumerate(results, 1):
            if error or size is None:
                self.unindexed_count += 1
                if error:
                    self.file_failed.emit(stop, self.item_number(path), "Unreadable media")
                else:
                    self.no_video.emit(stop, self.item_number(path))
            elif (size[0] < size[1]) == (self.orientation == "Portrait"):
                matches[path] = paths[path]
                dimensions[path] = size
            if path in self.scan_media and path not in matches:
                stat = paths[path]
                deferred_indexed.append((str(path), stat.st_size, stat.st_mtime_ns))
            now = monotonic()
            if done == total or now - last_report >= 0.2:
                self.update_display(stop)
                self.metadata_progress.emit(stop, done, total, now)
                last_report = now
        if not stop.is_set():
            with self.catalog.db:
                removed = self.catalog.db.executemany(
                    "DELETE FROM files WHERE path=? AND (size<>? OR modified<>?)", deferred_indexed
                ).rowcount
            if removed:
                self.snapshot()
            self.scan_detail.emit(stop, f"orientation={self.orientation} matches={len(matches)} "
                                       f"deferred={total - len(matches) - self.unindexed_count}")
        return matches

    def scan_includes(self, path):
        video = path.suffix.lower() in VIDEOS
        if self.kind != "All media" and video != (self.kind == "Video"):
            return False
        return not self.video_only_scan or video or in_sources(path, self.image_roots)

    def known_paths(self, roots=None):
        if roots is None:
            roots = self.roots
        scope = FileScope.folders(roots)
        return {Path(name): media for name, media in self.catalog.db.execute(
            scope.select("path,media", ordered=True), scope.parameters)}

    def show_known(self, stop):
        if stop is not self.stop:
            return
        self.paths = self.known_paths()
        self.total = len(self.paths)
        self.snapshot()

    def snapshot(self):
        self.indexed_paths = {name for (name,) in self.catalog.db.execute("SELECT path FROM files")}
        self.directory_counts = Counter(map(dirname, self.indexed_paths))
        self.folder_totals.emit(self.directory_counts.copy())
        paths = (self.known_paths(self.view_roots) if self.discovering or self.view_roots != self.roots or self.refresh_roots is not None or self.video_only_scan
                 or self.orientation != "All" or self.kind != "All media"
                 else [*self.paths, *self.waiting])
        self.publish_paths(paths, self.distance)
        self.completed.clear()

    def reuse_scan_view(self, stop):
        if self.job.publish_cached_view:
            self.reuse_view.emit(stop)
        else:
            self.retarget_view.emit(stop)

    def request_browse(self, stop, roots):
        with self.display_request_lock:
            self.browse_request = stop, roots
            self.display_request_stop = stop

    def request_display(self, stop):
        with self.display_request_lock:
            self.display_request_stop = stop

    @Slot(object)
    def update_display(self, stop):
        if stop is not self.stop:
            return
        with self.display_request_lock:
            if self.display_request_stop is not stop:
                return
            self.display_request_stop = None
            browse, self.browse_request = self.browse_request, None
        if browse and browse[0] is stop:
            self.view_roots = browse[1]
        self.view_deferred = False
        paths, self.deferred_paths = self.deferred_paths, {}
        if self.published_scope != (self.view_roots, self.distance):
            if self.paged_scope:
                self.open_paged_scope(stop,self.view_roots,self.catalog.face_confidence)
            else:
                self.send_view(self.known_paths(self.view_roots), self.distance)
        elif paths:
            if self.view_roots != self.roots:
                paths = [p for p in paths if in_sources(p, self.view_roots)]
            self.send_view(paths, None)
        else:
            self.reuse_view.emit(stop)

    def publish_paths(self, paths, distance):
        if self.processing:
            if distance is not None:
                self.published_scope = None
                self.deferred_paths.clear()
            elif self.published_scope is not None:
                self.deferred_paths.update(dict.fromkeys(paths))
            if not self.view_deferred:
                self.view_changed.emit(self.stop)
            self.view_deferred = True
            return
        if distance is not None:
            self.view_deferred = False
            self.deferred_paths.clear()
        self.send_view(paths, distance)

    def report_restore(self, stage, done):
        self.restore_progress.emit(self.stop, stage, done, monotonic())

    def send_view(self, paths, distance):
        # Persistent catalogs have an independent WAL reader on the view thread.
        # A private in-memory database instead passes its rows across by value.
        if not self.in_memory and (self.paged_scope or distance is not None and len(paths) > 8192):
            self.open_paged_scope(self.stop,self.view_roots,self.catalog.face_confidence)
            return
        if self.in_memory:
            self.catalog.set_scope(paths)
            update = (Batch(self.catalog.db, self.segment_models) if distance is None else
                      Library(self.catalog.db, segment_models=self.segment_models, defer_groups=True,
                              restore_progress=self.report_restore if self.restoring else None))
        else:
            update = ViewUpdate(self.data / "library.sqlite3", tuple(paths), self.catalog.face_confidence,
                                self.segment_models, self.restoring)
        self.batch.emit(self.stop, update, distance)
        if distance is not None:
            self.published_scope = self.view_roots, distance

    def advance(self, stop, *, first=False):
        if stop is not self.stop:
            return
        def report_failure(exc_type, error, traceback):
            if exc_type is not None:
                self.scan_problem.emit(stop, f"Scan failed ({exc_type.__name__})")
            self.processing = False
            self.released.emit(stop)

        with ExitStack() as cleanup:
            cleanup.push(report_failure)
            if first:
                self.start_tasks(cleanup)
                self.pool = ThreadPoolExecutor(max_workers=self.scan_threads)
                self.detections = Detections(self.catalog, self.queues, reset_skin_media=not self.request.catalog_samples,
                                             retry_missing=self.request.retry_missing)
                self.reported = {}
                self.catalog.feature_seconds = self.publish_seconds = 0.0
                self.next_report = monotonic() + 5
                self.drained = set()
                if not stop.is_set() and "faces" in self.queues and not self.queues["faces"].ending:
                    self.catalog.tasks.configure_faces(self.request.face_device)
                if not stop.is_set() and "overlays" in self.catalog.processors:
                    self.catalog.tasks.configure_overlays(self.overlays)
                if not stop.is_set() and self.catalog.processors & {"objects", "poses", "segments", "censorships", "skin_tones", "hair", "depth"}:
                    self.catalog.models.configure_yolo(self.scan_yolo)
                    shared_parsing = {"skin_tones", "hair"} <= self.request.processors
                    if any(self.queues[key].limit > 1 for key in self.queues.keys() & {"hair", "skin_tones"}):
                        self.catalog.tasks.configure_detector("hair", self.scan_yolo, shared_parsing)
                    if self.catalog.scan_labels:
                        self.catalog.tasks.set_label_threshold(min(.35, self.catalog.label_confidence))
                    if "censorships" in self.request.processors and self.request.missing_only:
                        self.catalog.tasks.configure_detector("censorships", self.request.censorship_run)
                    if self.request.missing_only and self.request.processors & {"skin_tones", "hair"}:
                        self.catalog.tasks.configure_detector("skin_tones", self.scan_yolo,
                                                              shared_parsing)
                    if "segments" in self.request.processors and self.request.missing_only:
                        self.catalog.tasks.configure_detector("segments", self.scan_yolo)
                self.plan_scan(stop)
            else:
                cleanup.callback(self.stop_tasks)
            if not first or not stop.is_set():
                self.index_batch(stop)
            busy = self.pending or self.detections.busy()
            # Paused manual detectors yield the catalog after active results commit.
            # A fresh plan on resume skips previously committed samples.
            if (busy and not self.request.missing_only and self.job.paused
                    and not any(q.active for q in self.queues.values())):
                self.job.suspended = True
                if self.request.catalog_samples:
                    queue, = self.queues.values()
                    self.job.paused_samples = (queue.offset, {(item.media, item.seconds) for item in queue.waiting},
                                               self.pending.copy())
            elif busy and not stop.is_set():
                delay = 0 if self.pending and not self.job.paused else 16
                QTimer.singleShot(delay, self, lambda: self.advance(stop))
                # Only a queued continuation keeps the model sessions alive.
                cleanup.pop_all()
                return
            if not stop.is_set():
                self.report_stages(stop)
            if stop.is_set():
                self.scan_detail.emit(stop, "stopping scan workers")
            if self.checkpoint_roots and not self.in_memory and not stop.is_set() and not self.job.ending:
                finish_discovery(self.data / "discovery.sqlite3", self.checkpoint_roots)
            self.stop_tasks(complete=not stop.is_set())
            cleanup.pop_all()
        self.processing = False
        self.finished.emit(stop)

    def report_stages(self, stop):
        if self.request.catalog_samples:
            queue, = self.queues.values()
            self.scan_detail.emit(stop, f"{queue.processor} samples={queue.offset}/{queue.total} active={len(queue.active)} "
                                        f"waiting={len(queue.waiting)} workers={queue.limit}")
        self.scan_detail.emit(
            stop, f"stages {self.catalog.tasks.timings()} "
            f"features_ms={self.catalog.feature_seconds * 1000:.1f} "
            f"queue_db_ms={self.detections.write_seconds * 1000:.1f} "
            f"publish_ms={self.publish_seconds * 1000:.1f}"
        )
        self.next_report = monotonic() + 5

    def pump(self, stop):
        self.detections.pump()
        for name, item, reason in self.detections.skipped:
            self.scan_problem.emit(stop, f"Skipped {name} for item {self.item_number(item.path)} (analysis failed)")
        self.detections.skipped.clear()
        for queue in self.queues.values():
            counts = queue.offset, queue.total
            if self.reported.get(queue) != counts:
                self.reported[queue] = counts
                self.queue_progress.emit(stop, queue, *counts, monotonic())
            if ((not self.discovering and not self.pending) or queue.ending) and not queue.waiting and not queue.active:
                if queue not in self.drained:
                    self.drained.add(queue)
                    self.queue_finished.emit(stop, queue)

    def index_batch(self, stop):
        pool = self.pool
        self.pump(stop)
        while self.pending and not stop.is_set() and not self.job.paused and not self.job.ending:
            paths = list(islice(self.pending, self.scan_threads))
            if self.request.missing_only:
                kinds = {path.suffix.lower() in VIDEOS for path in paths}
                phase = {True: "Indexing videos", False: "Indexing images"}[kinds.pop()] if len(kinds) == 1 else "Indexing media"
                items = {path: (self.item_number(path), self.pending[path][0].st_size) for path in paths}
                watch = self.catalog.index_watch = IndexWatch(self.catalog.tasks, items)
                watch.enter(paths[0], "Reading file info")
                self.index_started.emit(stop, watch, phase)
            files = self.catalog.prefetch(paths, pool, stop)
            for file in self.catalog.prepared(files, pool, stop, self.frame_count):
                if stop.is_set():
                    break
                if self.request.missing_only:
                    watch.enter(file.path, "Writing catalog", worker=False)
                changed = self.catalog.index(file, self.frame_count, stop, self.detections, pool)
                if not stop.is_set():
                    self.pump(stop)
                if file.error or file.no_video:
                    del self.pending[file.path]
                    self.unindexed_count += 1
                    self.refresh_done += 1
                    number = self.item_number(file.path)
                    if file.no_video:
                        self.no_video.emit(stop, number)
                    else:
                        self.file_failed.emit(stop, number, "Unreadable media")
                    if self.request.missing_only:
                        watch.outcomes[number] = "skipped" if file.no_video else "failed"
                        self.report_index_progress(stop)
                    if file.path in self.waiting:
                        self.waiting.remove(file.path)
                        self.snapshot()
                    continue
                if stop.is_set() and not changed:
                    break
                del self.pending[file.path]
                self.waiting.discard(file.path)
                self.paths[file.path] = None
                self.refresh_done += 1
                self.completed.append(file.path)
                if file.indexed:
                    self.updated.add(file.path)
                if self.request.missing_only:
                    watch.outcomes[self.item_number(file.path)] = "updated" if changed else "reused"
                    self.report_index_progress(stop)
            if self.request.missing_only:
                self.catalog.index_watch = None
                self.index_finished.emit(stop, watch)
                completed_folders = {}
                for path in paths:
                    if path not in self.pending:
                        self.folder_work[path.parent] -= 1
                        if not self.folder_work[path.parent]:
                            completed_folders[path.parent] = True
                if completed_folders and not self.in_memory:
                    record_batches(self.data / "discovery.sqlite3", completed_folders)
            if monotonic() - self.published >= 0.4:
                break
        self.updated.update(self.detections.completed)
        if self.detections.completed:
            media_ids = sorted(set(self.detections.completed.values()))
            aliases = self.catalog.db.execute(
                "SELECT path FROM files WHERE media IN (SELECT value FROM json_each(?))",
                (json.dumps(media_ids),),
            )
            paths = (Path(name) for (name,) in aliases)
            self.completed.extend(path for path in paths if in_sources(path, self.roots))
            self.completed = list(dict.fromkeys(self.completed))
            self.detections.completed.clear()
        processed = len(self.paths) + self.unindexed_count
        if stop.is_set() or self.job.ending == "Clearing":
            self.paths.update(dict.fromkeys(self.waiting))
            self.waiting.clear()
            self.pending.clear()
        publish_due = (not self.request.catalog_samples or stop.is_set() or self.job.ending or self.job.paused
                       or not self.detections.busy() or monotonic() - self.published >= 0.4)
        if self.completed and publish_due:
            started = monotonic()
            added = {str(path) for path in self.completed} - self.indexed_paths
            if added:
                self.indexed_paths.update(added)
                self.directory_counts.update(map(dirname, added))
                self.folder_totals.emit(self.directory_counts.copy())
            visible = self.completed if self.refresh_roots is None else [
                path for path in self.completed if in_sources(path, self.roots)
            ]
            self.publish_paths(visible, None)
            self.completed.clear()
            self.published = monotonic()
            self.publish_seconds += self.published - started
        if not stop.is_set() and monotonic() >= self.next_report and (self.pending or self.detections.busy()):
            self.report_stages(stop)
        if processed != self.last_processed or len(self.updated) != self.last_updated or stop.is_set():
            self.progress.emit(stop, processed, self.total, len(self.updated), self.refresh_done, monotonic())
            self.last_processed = processed
            self.last_updated = len(self.updated)

    def report_index_progress(self, stop):
        self.last_processed = len(self.paths) + self.unindexed_count
        self.last_updated = len(self.updated)
        self.progress.emit(stop, self.last_processed, self.total, self.last_updated, self.refresh_done, monotonic())

    def record_pack(self, item, outcome, media):
        source, target = item.source, item.target
        if outcome in ("Copied", "Moved") and media is not None:
            stat = target.stat()
            db = self.catalog.db
            with db:
                db.execute("DELETE FROM files WHERE path=? COLLATE NOCASE", (str(target),))
                db.execute("INSERT INTO files VALUES(?,?,?,?)", (str(target), stat.st_size, stat.st_mtime_ns, media))
                if outcome == "Moved":
                    db.execute("DELETE FROM files WHERE path=?", (str(source),))
            if source in self.updated:
                self.updated.add(target)
            if self.processing:
                self.pack_targets.add(target)
                self.pack_sources.discard(target)
                if outcome == "Moved":
                    self.pack_sources.add(source)
                    self.pack_targets.discard(source)
                    self.waiting.discard(source)
                    if source in self.pending:
                        stamp = self.pending.pop(source)
                        self.folder_work[source.parent] -= 1
                        if in_sources(target, self.roots):
                            self.pending[target] = stamp
                            self.folder_work[target.parent] += 1
                    if source in self.paths:
                        self.paths.pop(source)
                        if in_sources(target, self.roots):
                            self.paths[target] = media
                    self.deferred_paths.pop(source, None)
                    self.completed = [p for p in self.completed if p != source]
            if outcome == "Moved":
                self.updated.discard(source)

    def publish_pack(self):
        if self.paged_scope:
            self.open_paged_scope(self.stop, self.view_roots, self.catalog.face_confidence)
        elif self.processing:
            self.send_view(self.known_paths(self.view_roots), self.distance)
        else:
            self.paths = self.known_paths()
            self.total = len(self.paths)
            self.snapshot()

    @Slot(object, object)
    def delete_files(self, name, preview_pool):
        preview_pool.waitForDone()
        recycled = False
        try:
            send2trash([name])
            recycled = True
        finally:
            if not recycled:
                self.recycle_failed.emit(name)
        with self.catalog.db:
            row = self.catalog.db.execute("DELETE FROM files WHERE path=? RETURNING media", (name,)).fetchone()
        path = Path(name)
        self.waiting.discard(path)
        self.paths.pop(path, None)
        self.pending.pop(path, None)
        self.updated.discard(path)
        if self.paged_scope and not self.processing:
            if row is not None:
                self.directory_counts[dirname(name)] -= 1
            self.total = sum(self.directory_counts.values())
            self.deleted.emit(name,self.total,row[0] if row else None)
            return
        if name in self.indexed_paths:
            self.indexed_paths.remove(name)
            self.directory_counts[dirname(name)] -= 1
        self.total = len(self.paths) + self.unindexed_count + len(self.pending)
        self.deleted.emit(name, self.total, row[0] if row else None)

    @Slot(object)
    def publish_deletes(self, paths):
        self.folder_totals.emit(self.directory_counts.copy())
        self.removed.emit(paths)
        self.progress.emit(self.stop, len(self.paths) + self.unindexed_count, self.total, len(self.updated), self.refresh_done, monotonic())

    @Slot(object, str)
    def name_group(self, face_ids, name):
        self.catalog.name_group(face_ids, name)
        self.snapshot()

    @Slot(object, object, object)
    def load_sample(self, token, media, seconds):
        blob, = self.catalog.db.execute(
            "SELECT image FROM video_frames WHERE media=? AND seconds=?", (media, seconds)
        ).fetchone()
        self.sample_ready.emit(token, blob)

    def set_detection_scope(self):
        selected = set(map(Path, self.request.selected)) if self.request.selected else self.paths
        self.catalog.set_scope(path for path in selected if path in self.paths and self.scan_includes(path))
        if self.orientation != "All":
            with self.catalog.db:
                self.catalog.db.execute("""
                    DELETE FROM scope WHERE NOT EXISTS (
                        SELECT 1 FROM files f JOIN media m ON m.id=f.media
                        WHERE f.path=scope.path AND (m.width < m.height)=?
                    )""", (self.orientation == "Portrait",))

    def plan_video_samples(self, *, absent_only=False):
        # Only videos whose requested sampling changed need new frames.
        for path, size, modified in self.catalog.db.execute("""
                SELECT min(f.path), f.size, f.modified
                FROM scope JOIN files f USING(path) JOIN media m ON m.id=f.media
                WHERE m.kind='Video' AND
                    (SELECT count(*) FROM video_samples WHERE media=m.id) != ?
                    AND (NOT ? OR NOT EXISTS (SELECT 1 FROM video_samples WHERE media=m.id))
                GROUP BY f.media""", (self.frame_count, absent_only)):
            self.pending[Path(path)] = (FileStamp(size, modified), None)

    def detection_paths(self):
        if self.paged_scope and self.request.selected:
            rows = self.catalog.db.execute("""
                SELECT f.path,f.media FROM json_each(?) p CROSS JOIN files f ON f.path=p.value""",
                (json.dumps([str(path) for path in self.request.selected]),))
            return {Path(name):media for name,media in rows if in_sources(Path(name),self.roots)}
        return self.known_paths()

    def plan_catalog_samples(self, stop):
        self.paths = self.detection_paths()
        reuse_view = self.published_scope == (self.view_roots, self.distance)
        self.set_detection_scope()
        queue, = self.queues.values()
        resume = self.job.paused_samples
        self.job.paused_samples = None
        if self.request.retry_missing and resume is None:
            self.catalog.limit_to_missing_detections(self.request)
        if queue.processor == "skin_tones" and not self.request.retry_missing:
            db = self.catalog.db
            if resume is None:
                with db:
                    cleared = {media for media, in db.execute("""DELETE FROM skin_frames WHERE media IN (
                        SELECT media FROM scope JOIN files USING(path)) RETURNING media""")}
                if cleared and reuse_view:
                    self.skin_results_cleared.emit(cleared)
        whole_file = queue.processor in {"audio", "depth"}
        if resume is not None:
            self.pending.update(resume[2])
        elif not whole_file and (self.request.retry_missing or queue.processor == "hair" or not self.request.selected):
            self.plan_video_samples(absent_only=self.request.retry_missing)
        rows = self.catalog.db.execute("""
            WITH sources AS (
                SELECT f.media, min(f.path) AS path FROM scope CROSS JOIN files f USING(path)
                GROUP BY f.media
            )
            SELECT s.media, s.path, m.kind, frame.seconds
            FROM sources s JOIN media m ON m.id=s.media
            LEFT JOIN video_samples frame ON frame.media=s.media AND NOT ?
            WHERE (? OR m.kind='Image' OR frame.seconds IS NOT NULL)
              AND (? OR NOT EXISTS (
                  SELECT 1 FROM hair_frames h
                  WHERE h.media=s.media AND h.seconds=coalesce(frame.seconds,0)
              ))""", (whole_file, whole_file, self.request.retry_missing or queue.processor != "hair"))
        if resume is not None:
            queue.total = queue.offset = resume[0]
        for media, path, kind, seconds in rows:
            if stop.is_set() or self.job.ending:
                break
            video = kind == "Video"
            extra = self.catalog.overlay_keys if queue.processor == "overlays" else None
            target = Target(media, Path(path), seconds if video and not whole_file else 0, video, extra)
            if target.path in self.pending:
                continue
            key = media, target.seconds
            if resume is None or key in resume[1]:
                queue.enqueue(key, target)
        if reuse_view:
            self.reuse_scan_view(stop)
        else:
            self.snapshot()
        for path in self.pending:
            self.paths.pop(path)
        self.total = len(self.paths) + len(self.pending)
        self.last_processed = len(self.paths)
        self.last_updated = 0
        self.published = monotonic()
        self.scan_detail.emit(stop, f"catalog {queue.processor} samples={queue.total} workers={queue.limit}")
        self.progress.emit(stop, self.last_processed, self.total, 0, self.refresh_done, monotonic())

    def detect_selected(self, stop):
        # Use saved samples and the same detector queue as full-folder requests.
        self.paths = self.detection_paths()
        self.scan_media = self.paths.copy()
        if self.paged_scope:
            self.reuse_scan_view(stop)
        else:
            self.snapshot()
        self.total = self.last_processed = len(self.paths)
        self.last_updated = 0
        self.set_detection_scope()
        if not self.request.selected and not self.request.processors.intersection({"depth", "audio"}):
            self.plan_video_samples()
        for path, media in self.catalog.db.execute("SELECT path,media FROM scope JOIN files USING(path)"):
            if stop.is_set() or self.job.ending:
                break
            path = Path(path)
            if path not in self.pending:
                self.detections.enqueue(media, ScanFile(path, (), None), path.suffix.lower() in VIDEOS)
        for path in self.pending:
            self.paths.pop(path)
        self.last_processed = len(self.paths)
        self.progress.emit(stop, self.last_processed, self.total, 0, self.refresh_done, monotonic())

    @Slot()
    def close(self):
        self.stop = None
        self.stop_tasks()
        if self.catalog is not None:
            self.catalog.db.close()
        QThread.currentThread().quit()


class Grouper(QObject):
    grouped = Signal(object, object, object)

    @Slot(object, object, object)
    def group(self, library, faces, work):
        self.grouped.emit(library, faces, face_tree(faces, work))


class Worker(QObject):
    browser_ready = Signal(object)
    browse_group_facets = Signal(object, object, object, object, object)
    sample_facets = Signal(object, object, object, object)
    browser_faces = Signal(object, object, object, int, object)
    page_loaded = Signal(object, object, int, int, object)
    page_count = Signal(object, object, object, object)
    browse_counts = Signal(object, object, object)
    pack_selection_ready = Signal(object,object,object)
    selection_edited = Signal(object)
    saved_page = Signal(object, object)
    selection_items = Signal(object)
    files_removed = Signal(object)
    restore_progress = Signal(object, str, int, float)
    view_retargeted = Signal(object)
    loaded = Signal(object, object, object, object, object, object, object, object, int, object, object, int)
    results = Signal(object, object, object, object, object, object, object, object, object, object)
    cluster = Signal(object, object, object)
    sort_finished = Signal(object)
    grouping = Signal(object, object, int)
    grouped_count = Signal(object, int, bool)

    def __init__(self, distance, closing, cache_path=":memory:"):
        super().__init__()
        self.browse_scope = None
        self.cache_path = cache_path
        self.cache = None
        self.closing = closing
        self.distance = distance
        self.library = None
        self.view = None
        self.busy = False
        self.group_pending = False
        self.dirty = False
        self.timer = QTimer(self, singleShot=True, interval=3000)
        self.timer.timeout.connect(self.group)

    @Slot(object, object)
    def open_browser(self, stop, scope):
        self.library = None
        self.timer.stop()
        self.dirty = False
        self.browser_groups = None
        self.browse_directories = None
        self.browser_no_identity = 0
        self.browse_scope = scope
        self.browse_query = self.browse_snapshot = self.browse_query_matches = None
        self.stop = stop
        if self.view is None:
            self.view = CatalogView(scope.database)
        browse_functions(self.view.db)
        self.view.face_confidence = scope.confidence
        self.browse_groups = BrowseGroups(self.view.db,scope.roots,self.group_cache())
        search_index.index_face_titles(self.view.db,None)
        self.browser_ready.emit(stop)

    @Slot(object, object)
    def set_browser_faces(self, stop, facets):
        if stop is not self.stop:
            return
        groups = FaceGroups()
        groups.raw_faces = facets.raw_faces
        groups.tree = None
        groups.cached_faces = self.group_cache().read_trees(groups.raw_faces)
        groups.group_faces(self.distance)
        self.browser_groups = groups
        search_index.index_face_titles(self.view.db,groups)
        self.browse_directories = {folder: n for folder,n in facets.directories.items()
                                   if in_sources(Path(folder) / "_",self.browse_scope.roots)}
        if isinstance(self.browse_query_matches,CatalogMatches):
            self.browse_counts.emit(stop,self.browse_query,self.browse_directories)
        self.browser_no_identity = facets.no_identity
        self.browser_faces.emit(stop, groups.identities, groups.faces, facets.no_identity, None)
        self.group()

    @Slot(object, object, int, int)
    def read_page(self, stop, query, page, limit):
        self.read_catalog_page(stop, query, page, limit)
        self.sort_finished.emit(query.work)

    def read_catalog_page(self, stop, query, page, limit):
        if stop is not self.stop or stop.is_set() or query.work.stopped():
            return
        scope = self.browse_scope
        if self.browser_groups is None and (query.face is not None or query.included_faces or query.excluded_faces):
            return
        plan = BrowseQuery.from_filters(scope.roots, query, self.browser_groups, self.browser_no_identity)
        changed = self.browse_query is not query
        filtered_samples = bool(query.included_skin_tones or query.excluded_skin_tones or
                                query.included_hair or query.excluded_hair)
        if changed and plan.search_paths:
            self.view.db.commit()
            expression = parse(query.text)
            if expression.uses_trigrams():
                search_index.synchronize(scope.database,lambda: stop.is_set() or query.work.stopped(),query.work)
            if stop.is_set() or query.work.stopped():
                return
            search_index.prepare_candidates(self.view.db,expression,query,scope.models)
        if changed:
            plan = self.browse_groups.similarity(query,plan,self.browser_groups)
            plan = self.browse_groups.prepare(query, plan)
        if changed and filtered_samples:
            samples = SampleFacets.read(self.view.db, plan, query, self.browser_groups, query.work.stopped)
            plan = samples.plan
            self.sample_facets.emit(stop, query, samples.skin, samples.hair)
        elif not changed:
            plan = self.browse_plan
        if query.work.stopped():
            return
        if changed:
            plan = self.browse_groups.sort(query,plan)
            self.browse_group_facets.emit(stop, query, self.browse_groups.depth_groups,
                                          self.browse_groups.pose_groups, self.browse_groups.groups)
        if query.work.stopped():
            return
        snapshot = self.browse_snapshot if self.browse_query is query else None
        build_snapshot = changed and (query.text or query.order != "Default" or filtered_samples or
                                      plan.predicate != "(" + FileScope.folders(scope.roots).predicate + ")" or
                                      plan.source != "files")
        if build_snapshot:
            snapshot = ResultSnapshot()
            snapshot.build(self.view.db, FileScope.folders(scope.roots), plan, lambda: stop.is_set() or query.work.stopped(),
                           lambda paths: self.emit_catalog_page(stop,query,1,limit,paths),limit)
        else:
            paths = snapshot.page(page, limit) if snapshot is not None else plan.page(self.view.db, page, limit)
            self.emit_catalog_page(stop,query,page,limit,paths)
        if self.browse_query is not query and not query.work.stopped():
            matches = snapshot if snapshot is not None else CatalogMatches(scope.database,plan,plan.count(self.view.db))
            self.browse_query = query
            self.browse_plan = plan
            self.browse_snapshot = snapshot
            self.page_count.emit(stop, query, matches, len(matches))
            self.browse_query_matches = matches
            counts = snapshot.directories if snapshot is not None else self.browse_directories
            if counts is not None:
                self.browse_counts.emit(stop,query,counts)
            if not filtered_samples and not query.work.stopped():
                samples = SampleFacets.read(self.view.db, plan, query, self.browser_groups, query.work.stopped)
                self.sample_facets.emit(stop, query, samples.skin, samples.hair)

    def emit_catalog_page(self, stop, query, page, limit, paths):
        scope = self.browse_scope
        self.view.set_scope(paths)
        library = Library(self.view.db, segment_models=scope.models, defer_groups=True)
        library.initialize_groups(self.distance, None, self.group_cache())
        if self.browser_groups is not None:
            groups = self.browser_groups
            library.faces = groups.faces
            library.people = dict(groups.people)
            library.media_faces = {item["media"]: groups.media_faces.get(item["media"], []) for item in library.items}
            library.names = {item["media"]: groups.names.get(item["media"], set()) for item in library.items}
            library.update_tags(library.items)
        rows = {row["path"]: row for row in library.search(Query(label_model=query.label_model,
                    label_confidence=query.label_confidence, skin_threshold=query.skin_threshold))}
        if not query.work.stopped():
            ordered = [rows[path] for path in paths]
            self.browse_groups.decorate(query,ordered,library.features)
            self.page_loaded.emit(stop, query, page, limit, ordered)

    @Slot(object,object,object)
    def prepare_pack_selection(self, matches, name, action):
        self.pack_selection_ready.emit(PackSelection(matches),name,action)

    @Slot(object)
    def read_selection_count(self,saved):
        self.selection_edited.emit(type(saved)(saved.database,saved.stored_count()))

    @Slot(object, object, object)
    def transfer_selection(self, target, source, matches):
        target, source = target.transfer(source, matches)
        self.selection_edited.emit(target)
        if source is not None:
            self.selection_edited.emit(source)

    @Slot(object,object)
    def edit_selection(self,saved,edits):
        self.selection_edited.emit(saved.modify(*edits))

    @Slot(object,object)
    def capture_selection(self, saved, matches):
        saved.capture(matches)

    @Slot(object)
    def discard_selection(self, database):
        database.unlink()

    @Slot(object,int,int,float,int,object)
    def read_saved_page(self, saved, number, limit, confidence, distance, token):
        paths = saved.page(number,limit)
        rows = self.selection_rows(saved.database.parent / "library.sqlite3", paths, confidence, distance)
        self.saved_page.emit(token,[rows[path] for path in paths if path in rows])

    @Slot(object, object, float, int)
    def restore_selections(self, database, paths, confidence, distance):
        self.selection_items.emit(self.selection_rows(database, paths, confidence, distance))

    def selection_rows(self, database, paths, confidence, distance):
        view = CatalogView(database)
        view.face_confidence = confidence
        view.set_scope(paths)
        with view.db:
            view.db.execute("BEGIN")
            library = Library(view.db, defer_groups=True)
        library.initialize_groups(distance, None, self.group_cache())
        view.db.close()
        return {item["path"]: item for item in library.search(Query())}

    @Slot(object)
    def clear_skin_results(self, media):
        if self.browse_scope is not None:
            self.browse_query = self.browse_snapshot = None
            return
        for row, item in enumerate(self.library.items):
            if item["media"] in media:
                self.library.items[row] = self.library.by_path[item["path"]] = dict(item, observations=())
        self.library.filter_key = None

    @Slot(object)
    def retarget_view(self, stop):
        self.stop = stop
        self.view_retargeted.emit(stop)

    @Slot(object)
    def reuse_view(self, stop):
        self.stop = stop
        if self.browse_scope is not None:
            self.browser_ready.emit(stop)
        else:
            self.publish()


    @Slot(object, object, object)
    def receive(self, stop, batch, distance):
        self.browse_scope = None
        if isinstance(batch, ViewUpdate):
            def report_restore(stage, done):
                self.restore_progress.emit(stop, stage, done, monotonic())

            if self.view is None:
                self.view = CatalogView(batch.database)
            self.view.face_confidence = batch.face_confidence
            self.view.set_scope(batch.paths)
            # Read every table from the same committed catalog revision.
            with self.view.db:
                self.view.db.execute("BEGIN")
                batch = (Batch(self.view.db, batch.models) if distance is None else
                         Library(self.view.db, segment_models=batch.models, defer_groups=True,
                                 restore_progress=report_restore if batch.restoring else None))
        if isinstance(batch, Library):
            batch.initialize_groups(distance, None, self.group_cache())
            self.timer.stop()
            self.stop = stop
            if self.library is not None:
                batch.visual_neighbors = self.library.visual_neighbors
            self.library = batch
            self.raw = {f["id"]: f for f in batch.raw_faces}
            self.dirty = False
            if self.distance != batch.distance:
                batch.regroup(self.distance)
        else:
            # Reprocessing an existing path replaces its grid item.
            self.library.merge(batch)
            incoming = {face["id"]: face for face in batch.raw_faces}
            obsolete = [
                key for key, face in self.raw.items()
                if face["media"] not in self.library.features
                or (face["media"] in batch.features and key not in incoming)
            ]
            if obsolete or any(self.raw.get(key) != face for key, face in incoming.items()):
                for key in obsolete:
                    del self.raw[key]
                self.raw.update(incoming)
                self.dirty = True
                if not self.timer.isActive():
                    self.timer.start()
        self.publish()
        if isinstance(batch, Library):
            self.group()

    @Slot(object)
    def remove_files(self, paths):
        if self.browse_scope is not None:
            self.browse_query = self.browse_snapshot = None
            self.browser_ready.emit(self.stop)
            self.files_removed.emit(paths)
            return
        library = self.library
        for path in paths:
            library.by_path.pop(path, None)
        library.items = [item for item in library.items if item["path"] in library.by_path]
        library.features = {item["media"]: library.features[item["media"]] for item in library.items}
        library.filter_key = None
        library.group_params = None
        library.depth_tree = library.depth_groups = library.depth_distance = None
        library.pose_tree = library.pose_groups = None
        library.summarize()
        previous_count = len(self.raw)
        self.raw = {key: face for key, face in self.raw.items() if face["media"] in library.features}
        library.people[NO_IDENTITY].intersection_update(library.features)
        if len(self.raw) != previous_count:
            self.dirty = True
            self.refresh_faces()
        else:
            self.publish()
        self.files_removed.emit(paths)

    def group_cache(self):
        if self.cache is None:
            self.cache = GroupCache(self.cache_path)
        return self.cache

    @Slot(object)
    def finish(self, stop):
        if self.library is not None and self.stop is stop:
            self.group()

    @Slot()
    def refresh_faces(self):
        self.timer.stop()
        if self.dirty:
            self.dirty = False
            self.library.raw_faces = [self.raw[i] for i in sorted(self.raw)]
            self.library.tree = None
            self.library.cached_faces = self.group_cache().read_trees(self.library.raw_faces)
            self.library.regroup(self.distance)
            self.publish()

    @Slot()
    def group(self):
        self.refresh_faces()
        groups = self.browser_groups if self.browse_scope is not None else self.library
        if groups is None or len(groups.raw_faces) < 2 or groups.tree is not None:
            return
        faces = groups.raw_faces
        members, trees = groups.cached_faces
        if len(members) == len(faces) and len(trees) == 1 and len(next(iter(trees.values()))) + 1 == len(faces):
            return
        if self.busy:
            self.group_pending = True
            return
        self.busy = True
        self.group_token = WorkItem("Clustering", self.stop, len(faces))
        self.grouping.emit(self.stop, self.group_token, len(faces))
        self.cluster.emit(groups, faces, self.group_token)

    @Slot(object, object, object)
    def grouped(self, library, faces, tree):
        self.busy = False
        active = self.browser_groups if self.browse_scope is not None else self.library
        current = library is active and library.raw_faces is faces and not self.dirty and not self.group_token.stopped()
        if current:
            self.group_cache().save_tree(faces, tree)
            library.cached_faces = self.group_cache().read_trees(faces)
            library.tree = tree
            self.regroup(self.distance, None)
        self.grouped_count.emit(self.group_token, len(faces), current)
        if self.group_pending:
            self.group_pending = False
            if not self.group_token.canceled.is_set() or library is not active or library.raw_faces is not faces:
                self.group()

    @Slot(int, object)
    def regroup(self, distance, request):
        self.distance = distance
        if self.browse_scope is not None and self.browser_groups is not None:
            self.browser_groups.group_faces(distance)
            search_index.index_face_titles(self.view.db,self.browser_groups)
            self.browser_faces.emit(self.stop,self.browser_groups.identities,self.browser_groups.faces,
                                    self.browser_no_identity,request)
        elif self.library is not None:
            self.library.regroup(distance)
            self.publish(request)
        if request is not None:
            self.group()

    def publish(self, request=None):
        self.loaded.emit(
            self.stop,
            self.library.identities,
            list(self.library.faces.values()),
            ({name: index.copy() for name, index in self.library.label_indexes.items()},
             {name: index.copy() for name, index in self.library.segment_indexes.items()},
             {name: index.copy() for name, index in self.library.censorship_indexes.items()}),
            dict(self.library.palettes),
            self.library.quality_counts.copy(),
            set(self.library.features),
            [(i["media"], i["audio"]) for i in self.library.items if i["audio"]],
            len(self.library.people[NO_IDENTITY]),
            [(i["media"], i["overlays"]) for i in self.library.items if i["overlays"]],
            request, len(self.library.raw_faces),
        )

    @Slot(object, object)
    def search(self, stop, query):
        work = query.work
        if stop is self.stop and (work is None or work.start()):
            if work is not None:
                work.total = len(self.library.items)
            items = self.library.search(query)
            if work is None or not work.stopped():
                index = self.library.group_index
                self.results.emit(
                    stop, query, items, index, self.library.groups if index is not None else None,
                    self.library.pose_groups, self.library.skin_summary, self.library.hair_index, self.library.depth_groups,
                    Counter(dirname(item["path"]) for item in items),
                )
        if work is not None:
            self.sort_finished.emit(work)

    @Slot()
    def close(self):
        self.timer.stop()
        if self.cache is not None:
            self.cache.db.close()
        if self.view is not None:
            self.view.db.close()
        QThread.currentThread().quit()
