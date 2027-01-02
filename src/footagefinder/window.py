from contextlib import ExitStack
from collections import Counter, defaultdict
from functools import partial
from importlib.metadata import version
from os.path import dirname
from pathlib import Path
from subprocess import Popen
from threading import Event
from time import monotonic

from uuid import uuid4

import json

import qt_themes
from platformdirs import user_config_path
from PySide6.QtCore import (
    QEvent,
    QItemSelection,
    QItemSelectionModel,
    QPersistentModelIndex,
    QSettings,
    QRegularExpression,
    QSignalBlocker,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QCursor, QDesktopServices, QRegularExpressionValidator
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QStyle,
    QSystemTrayIcon,
    QTabBar,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import explorer
from .jobs import DeleteQueue, TransferQueue, ItemQueue, ScanJob, ScanRequest, WorkItem, WorkQueue
from .activity import Activity, LoadRate, Trace, log_name
from .media_search import MediaSearch
from .app_settings import ApplicationSettings
from . import power
from .database_dialog import ManageDatabase
from .audio_panel import Audio
from .overlay_panel import Overlays
from .catalog import DATA, DEFAULT_FRAME_QUALITY, in_sources
from .gpu import GpuDialog
from .file_scope import CatalogMatches, ResultSnapshot, SavedSelection, TargetBatches
from .file_drag import COPY, LINK, MOVE, choose_transfer
from .grid import CastingGrid, MediaGrid
from .labels import Colors, FilterPanel, Groups, Labels, Segments
from .media_tabs import MediaTabs
from .memory import MemoryPanel
from .censorships import Censorships
from .models import DEFAULT_FACE_CONFIDENCE, DETECTORS, OBJECT_MODEL, POSE_MODEL, POSE_MODELS, cuda_available
from .depth import DEFAULT_DEPTH_DISTANCE
from .depth_panel import DepthPanel
from .poses import Poses
from .pager import Pager
from .pack import PackSelection, PACK_MERGE, FolderMerge, PackSettingsDialog, PackToFolderDialog, pack_files
from .preview import PreviewDetails
from .quality_panel import Quality
from .search_help import SearchSyntax
from .search import DEFAULT_DISTANCE, DISPLAY_CLUSTERS, NO_IDENTITY, SORTS, WEIGHTS, Query
from .hair_panel import HairColors
from .skin_tone_panel import SkinTones
from .skin_tones import MATCH_OPTIONS, SKIN_MODEL
from .sources import FrameAnalysis, SourceFolders
from .subdirs import Subdirs
from .themes import ThemeDialog
from .thumbnail_controls import ThumbnailControls, thumbnail_size_selector
from .updates import UpdateDialog
from .workers import Grouper, Indexer, PackWorker, Worker
from .yolo import YoloControls

CONFIG = user_config_path("FootageFinder", appauthor=False)


class FilterTabBar(QTabBar):
    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WA_Hover)

    def add_close_button(self, index, action):
        holder = QWidget()
        button = QToolButton(holder)
        button.setAutoRaise(True)
        button.setIcon(self.style().standardIcon(QStyle.SP_TitleBarCloseButton))
        button.setAccessibleName(f"Close {action.text()} tab")
        button.setFocusPolicy(Qt.NoFocus)
        button.resize(button.sizeHint())
        holder.setFixedSize(button.size())
        button.hide()
        button.clicked.connect(action.trigger)
        self.setTabButton(index, QTabBar.RightSide, holder)

    def update_hover(self, hovered):
        for index in range(self.count()):
            holder = self.tabButton(index, QTabBar.RightSide)
            if holder is not None:
                holder.findChild(QToolButton).setVisible(index == hovered)

    def event(self, event):
        result = super().event(event)
        if event.type() in (QEvent.HoverEnter, QEvent.HoverMove):
            self.update_hover(self.tabAt(event.position().toPoint()))
        elif event.type() == QEvent.HoverLeave:
            self.update_hover(-1)
        return result

    def tabLayoutChange(self):
        super().tabLayoutChange()
        self.update_hover(self.tabAt(self.mapFromGlobal(QCursor.pos())) if self.underMouse() else -1)


class FilterMenu(QMenu):
    def mouseReleaseEvent(self, event):
        action = self.actionAt(event.position().toPoint())
        if event.button() == Qt.LeftButton and action and action.isCheckable() and action.isEnabled():
            action.trigger()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class DisplayDetectionButton(QPushButton):
    def __init__(self, original, cards, detect, kind=None, *, missing=False):
        scope = "missing" if missing else "display"
        super().__init__(f"{original.text()} ({scope})", original.parentWidget())
        self.setToolTip("Process all matching pages in this tab." if not missing else
                        "Process missing detections across all matching pages in this tab.")
        self.missing = missing
        self.original = original
        self.cards = None
        self.detect = detect
        self.kind = kind
        original.installEventFilter(self)
        self.clicked.connect(self.queue_display)
        self.set_cards(cards)

    def set_cards(self, cards):
        if self.cards is not None:
            self.cards.modelReset.disconnect(self.update_available)
            self.cards.rowsInserted.disconnect(self.update_available)
            self.cards.rowsRemoved.disconnect(self.update_available)
        self.cards = cards
        cards.modelReset.connect(self.update_available)
        cards.rowsInserted.connect(self.update_available)
        cards.rowsRemoved.connect(self.update_available)
        self.update_available()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.EnabledChange:
            self.update_available()
        return super().eventFilter(watched, event)

    def update_available(self):
        self.setEnabled(self.original.isEnabled() and self.cards.rowCount() > 0)

    def queue_display(self):
        if isinstance(self.cards.matches, (CatalogMatches, ResultSnapshot, SavedSelection)):
            targets = TargetBatches(self.cards.matches,self.kind)
            if targets.pending:
                self.detect(targets,retry_missing=self.missing)
            return
        paths = tuple(dict.fromkeys(item["path"] for item in self.cards.matches
                                    if self.kind is None or item["kind"] == self.kind))
        if paths:
            self.detect(paths, retry_missing=self.missing)


def button(title, callback):
    widget = QPushButton(title)
    widget.clicked.connect(callback)
    return widget


def combo(options):
    box = QComboBox()
    box.addItems(options)
    return box


def row(layout, *widgets):
    line = QHBoxLayout()
    for w in widgets:
        line.addWidget(w)
    layout.addLayout(line)
    return line


class DurationEdit(QLineEdit):
    def __init__(self, name):
        super().__init__()
        self.setAccessibleName(name)
        self.setPlaceholderText("hh:mm:ss")
        self.setValidator(QRegularExpressionValidator(QRegularExpression(r"(?:[0-9]{1,9}:[0-5][0-9]:[0-5][0-9])?"), self))
        self.setClearButtonEnabled(True)

    def seconds(self):
        if self.text() and self.hasAcceptableInput():
            hours, minutes, seconds = map(int, self.text().split(":"))
            return hours * 3600 + minutes * 60 + seconds


def grid_footer(layout, grid):
    grid.range_label = QLabel("0")
    grid.range_label.setToolTip("Matching files")
    grid.filename = QLabel()
    grid.filename.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    grid.filename.setTextFormat(Qt.PlainText)
    grid.filename.setTextInteractionFlags(Qt.TextSelectableByMouse)
    row(layout, grid.range_label, grid.filename).setStretch(1, 1)
    controls = row(layout, grid.pager)
    controls.addStretch()


class Window(QMainWindow):
    restoreRequested = Signal(object, object, int, float)
    purgeRequested = Signal(object, object, object, int, float)
    packRequested = Signal(object, object, object)
    publishPack = Signal(bool)
    deleteRequested = Signal(object, object)
    publishDeletes = Signal(object)
    buildGroupsRequested = Signal()
    regroupRequested = Signal(int, object)
    nameRequested = Signal(object, str)
    scanRequested = Signal(object, object, object)
    pageRequested = Signal(object, object, int, int)
    queryRequested = Signal(object, object)
    preparePackSelection = Signal(object,object,object)
    restoreSelectionCount = Signal(object)
    selectionTransfer = Signal(object, object, object)
    selectionEdit = Signal(object,object)
    captureSelection = Signal(object, object)
    savedPageRequested = Signal(object, int, int, float, int, object)
    discardSelection = Signal(object)
    selectionRestoreRequested = Signal(object, object, float, int)
    updateDisplayRequested = Signal(object)
    closing = Signal()

    def preference(self, key, default):
        if self.settings is None:
            return default
        return self.settings.value(key, default, type=type(default))

    def __init__(self, roots, data=DATA, config=CONFIG, *, no_profile=False):
        super().__init__()
        self.data_folder = data
        self.setWindowTitle(f"FootageFinder v{version('footagefinder')}")
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip(self.windowTitle())
        tray_menu = QMenu(self)
        tray_menu.addAction("Show FootageFinder", self.restore_from_tray)
        tray_menu.addAction("Quit", self.quit_from_tray)
        self.tray.setContextMenu(tray_menu)
        self.tray.activated.connect(self.tray_activated)
        self.resize(1400, 880)
        self.settings = None
        if not no_profile:
            config.mkdir(parents=True, exist_ok=True)
            self.settings = QSettings(str(config / "settings.ini"), QSettings.IniFormat)
        self.themes = qt_themes.get_themes()
        self.theme_name = self.preference("appearance/theme", "github_dark")
        qt_themes.set_theme(self.themes[self.theme_name])
        self.folder_merge = FolderMerge(self)
        self.packing = False
        self.pack_query = None
        self.scan_moved_paths = set()
        self.delete_job = None
        self.recycled_visible = set()
        self.delete_reserved = set()
        self.recycle_candidates = []
        self.pack_job = None
        self.reserved_moves = set()
        file_menu = self.menuBar().addMenu("&File")
        self.pack_action = file_menu.addAction("Pack to Folder…", lambda: self.show_pack_dialog())
        self.pack_action.setEnabled(False)
        if self.settings is not None:
            self.settings_action = file_menu.addAction("Application Settings…", self.show_application_settings)
            file_menu.addAction("Pack to Folder Settings…", self.show_pack_settings)
            file_menu.addAction(
                "Reset remembered merge decision",
                lambda: self.settings.remove(PACK_MERGE),
            )
        view = self.menuBar().addMenu("&View")
        view.addAction("&Theme...", self.show_theme)
        self.tray_action = view.addAction("Minimize to Tray")
        self.tray_action.setCheckable(True)
        self.tray_action.setChecked(self.preference("minimizeToTray", True))
        self.preview = PreviewDetails(self)
        self.addDockWidget(Qt.RightDockWidgetArea, self.preview)
        view.addAction(self.preview.toggleViewAction())
        self.resizeDocks([self.preview], [350], Qt.Horizontal)
        self.activity = Activity(self)
        self.apply_power_preference()
        self.addDockWidget(Qt.BottomDockWidgetArea, self.activity)
        self.resizeDocks([self.activity], [190], Qt.Vertical)
        view.addAction(self.activity.toggleViewAction())
        help_menu = self.menuBar().addMenu("&Help")
        self.update_dialog = None
        help_menu.addAction("Check for updates…", self.show_updates)
        self.gpu_action = help_menu.addAction("Install GPU support…", self.install_gpu)
        help_menu.addAction("Search Syntax…",lambda: SearchSyntax(self).open())
        help_menu.addAction("Install in File Explorer", self.install_explorer)
        if self.settings is not None:
            self.database_action = help_menu.addAction("Manage Database…", lambda: ManageDatabase(self).open())
        self.stop = Event()
        self.face = self.reference = None
        self.ready = False
        self.active = None
        self.scanning = False
        self.pending_display_data = False
        self.manual = {}
        self.scan_job = None
        self.last_query = None
        self.empty_grid_anchor = None
        self.pending_grid_stop = None
        self.grid_refresh_due = False
        self.sort_trace = None
        self.auto_sort = None
        self.cluster_requested = False
        self.sort_job = None
        self.group_queue = None
        self.closing_work = Event()
        self.catalog_browsing = False
        self.catalog_page = 1
        self.catalog_match_count = None
        self.restore_job = None
        self.regroup_job = None
        self.group_jobs = {}
        self.worker = Worker(self.preference("faceDistance", DEFAULT_DISTANCE), self.closing_work,
                             ":memory:" if no_profile else data / "group-cache.sqlite3")
        distance = self.worker.distance
        self.indexer = Indexer(data, in_memory=no_profile)
        self.grouper = Grouper()
        self.pack_worker = PackWorker(data / "library.sqlite3")
        self.threads = []
        for task in (self.indexer, self.worker, self.grouper, self.pack_worker):
            thread = QThread(self)
            task.moveToThread(thread)
            thread.finished.connect(task.deleteLater)
            self.threads.append(thread)
            thread.start()
        self.buildGroupsRequested.connect(self.worker.group)
        self.regroupRequested.connect(self.worker.regroup)
        self.nameRequested.connect(self.indexer.name_group)
        self.scanRequested.connect(self.indexer.scan)
        self.restoreRequested.connect(self.indexer.restore)
        self.indexer.restored.connect(self.catalog_restored)
        self.indexer.restore_progress.connect(self.catalog_restore_progress)
        self.indexer.released.connect(self.scan_released)
        self.deleteRequested.connect(self.indexer.delete_files)
        if no_profile:
            self.packRequested.connect(self.indexer.pack_catalog.prepare)
            self.indexer.pack_catalog.ready.connect(self.pack_worker.transfer)
        else:
            self.packRequested.connect(self.pack_worker.pack_from_catalog)
        self.pack_worker.transferred.connect(self.indexer.pack_catalog.record)
        self.publishPack.connect(self.indexer.pack_catalog.publish)
        self.indexer.pack_catalog.published.connect(self.pack_scan_published)
        self.activity.controlled.connect(self.control_pack)
        self.pack_worker.finished.connect(self.pack_finished)
        self.indexer.catalog_facets.connect(self.set_catalog_facets)
        self.indexer.catalog_facets.connect(self.worker.set_browser_faces)
        self.worker.browser_faces.connect(self.set_browser_faces)
        self.indexer.browser_opened.connect(self.worker.open_browser)
        self.worker.browser_ready.connect(self.catalog_browser_ready)
        self.pageRequested.connect(self.worker.read_page)
        self.worker.page_loaded.connect(self.catalog_page_loaded)
        self.worker.browse_group_facets.connect(self.catalog_group_facets)
        self.worker.sample_facets.connect(self.catalog_sample_facets)
        self.worker.browse_counts.connect(self.catalog_source_counts)
        self.worker.page_count.connect(self.catalog_page_count)
        self.queryRequested.connect(self.worker.search)
        self.closing.connect(self.indexer.close)
        # Drain the indexer's queued view updates before closing the view database.
        self.indexer.thread().finished.connect(self.worker.close)
        for owner in (self.indexer, self.worker):
            owner.grouping.connect(self.group_started)
            owner.grouped_count.connect(self.group_finished)
        self.worker.cluster.connect(self.grouper.group)
        self.grouper.grouped.connect(self.worker.grouped)
        self.indexer.progress.connect(self.progress)
        self.indexer.file_failed.connect(self.file_failed)
        self.indexer.no_video.connect(self.no_video)
        self.indexer.cache_progress.connect(self.cache_progress)
        self.indexer.metadata_progress.connect(self.metadata_progress)
        self.indexer.discovery_progress.connect(self.discovery_progress)
        self.indexing_started = False
        self.index_watch = None
        self.indexer.index_started.connect(self.index_started)
        self.indexer.index_finished.connect(self.index_finished)
        self.activity.clock.timeout.connect(self.show_index_progress)
        self.indexer.scan_problem.connect(self.scan_problem)
        self.indexer.scan_detail.connect(self.scan_detail)
        self.indexer.queues_started.connect(self.queues_started)
        self.indexer.queue_progress.connect(self.queue_progress)
        self.indexer.queue_finished.connect(self.queue_finished)
        self.indexer.deleted.connect(self.delete_finished)
        self.indexer.recycle_failed.connect(self.recycle_failed)
        self.publishDeletes.connect(self.indexer.publish_deletes)
        self.indexer.removed.connect(self.worker.remove_files)
        self.worker.files_removed.connect(self.recycle_published)
        self.activity.controlled.connect(self.control_delete)
        self.indexer.batch.connect(self.worker.receive)
        self.indexer.reuse_view.connect(self.worker.reuse_view)
        self.indexer.retarget_view.connect(self.worker.retarget_view)
        self.worker.view_retargeted.connect(self.view_retargeted)
        self.indexer.view_changed.connect(self.display_changed)
        self.updateDisplayRequested.connect(self.indexer.update_display)
        self.indexer.skin_results_cleared.connect(self.worker.clear_skin_results)
        self.indexer.finished.connect(self.finished)
        self.indexer.finished.connect(self.worker.finish)

        self.worker.restore_progress.connect(self.catalog_restore_progress)
        self.selectionRestoreRequested.connect(self.worker.restore_selections)
        self.preparePackSelection.connect(self.worker.prepare_pack_selection)
        self.worker.pack_selection_ready.connect(lambda paths,name,action: self.show_pack_dialog(name,paths,action))
        self.restoreSelectionCount.connect(self.worker.read_selection_count)
        self.selectionTransfer.connect(self.worker.transfer_selection)
        self.selectionEdit.connect(self.worker.edit_selection)
        self.worker.selection_edited.connect(self.selection_edited)
        self.captureSelection.connect(self.worker.capture_selection)
        self.savedPageRequested.connect(self.worker.read_saved_page)
        self.discardSelection.connect(self.worker.discard_selection)
        self.worker.saved_page.connect(self.saved_page_loaded)
        self.worker.selection_items.connect(self.media_selections_loaded)
        self.worker.loaded.connect(self.loaded)
        self.worker.results.connect(self.show_results)
        self.worker.sort_finished.connect(self.sort_finished)
        self.activity.controlled.connect(self.control_work)
        self.split = QSplitter()
        self.setCentralWidget(self.split)
        saved_folders = self.preference("folders", [])
        direct_only = {Path(p) for p in self.preference("nonRecursiveFolders", [])}
        disabled = {Path(p) for p in self.preference("disabledFolders", [])}
        self.sources = SourceFolders(
            self, roots or saved_folders, direct_only, disabled,
            self.preference("scanThreads", 1),
            None if no_profile else (data / "library.sqlite3").absolute(),
        )
        self.addDockWidget(Qt.LeftDockWidgetArea, self.sources)
        self.frame_analysis = FrameAnalysis(
            self, self.preference("framesPerVideo", 1), self.preference("frameQuality", DEFAULT_FRAME_QUALITY),
        )
        self.addDockWidget(Qt.LeftDockWidgetArea, self.frame_analysis, Qt.Vertical)
        self.resizeDocks([self.sources], [380], Qt.Horizontal)
        view.addAction(self.sources.toggleViewAction())
        view.addAction(self.frame_analysis.toggleViewAction())
        self.add_source = file_menu.addAction("Add folder...", self.sources.add_folder)
        if self.settings is not None:
            self.sources.scan_threads.valueChanged.connect(self.save_scan_threads)
        self.sources.changed.connect(self.sources_changed)
        self.sources.recursive_changed.connect(self.sources_changed)
        self.purgeRequested.connect(self.indexer.purge_folders)
        self.sources.purge_requested.connect(self.restore_sources)
        self.sources.auto_faces.setChecked(self.preference("autoDetectFaces", False))
        self.sources.auto_labels.setChecked(self.preference("autoDetectLabels", False))
        self.sources.auto_poses.setChecked(self.preference("autoDetectPoses", False))
        self.sources.refresh_media.clicked.connect(self.load_media)
        self.sources.stats_requested.connect(self.indexer.read_source_stats)
        self.indexer.source_stats.connect(self.sources.catalog_stats)
        self.indexer.folder_totals.connect(self.sources.set_totals)
        self.indexer.folder_totals.connect(self.update_subdirs)
        self.indexer.disk_discovered.connect(self.sources.update_disk_counts)
        self.indexer.disk_discovered.connect(self.update_subdirs)
        self.sources.rescan_requested.connect(lambda roots: self.load_media(refresh_roots=roots))
        self.activity.cancel.clicked.connect(self.stop_scan)
        self.activity.controlled.connect(self.control_scan)
        self.sources.stop.clicked.connect(self.stop_scan)
        same_session = (
            not no_profile
            and self.sources.folders() == saved_folders
            and self.settings.contains("session/search")
        )
        self.restoring = same_session and bool(saved_folders)
        self.restore_catalog_anchors = self.restoring
        self.indexer.restore_reference = self.settings.value("session/reference",type=int) if self.restoring else None
        center = QWidget()
        self.media_tabs = MediaTabs()
        self.media_tabs.tabBarDoubleClicked.connect(self.media_tabs.rename_selection)
        self.media_tabs.addTab(center, "Media Library")
        self.split.addWidget(self.media_tabs)
        middle = QVBoxLayout(center)
        self.display = combo(["Grid", "Masonry"])
        self.display.setAccessibleName("Display")
        self.media_thumbnail_size = thumbnail_size_selector()
        self.media_thumbnail_size.setAccessibleName("Thumbnail size")
        self.media_thumbnail_size.setToolTip("Thumbnail size")
        self.media_thumbnail_size.currentIndexChanged.connect(self.resize_media_thumbnails)
        self.kind = combo(["All media", "Image", "Video"])
        self.orientation = QComboBox()
        self.orientation.addItem("Any Orientation", "All")
        self.orientation.addItem("Portrait", "Portrait")
        self.orientation.addItem("Landscape", "Landscape")
        self.orientation.setAccessibleName("Orientation")
        self.orientation.setToolTip("Landscape includes square images and videos.")
        self.sort = combo(SORTS)
        self.sort.setAccessibleName("Sort by")
        self.sort.setCurrentText(self.preference("sort", "Default"))
        self.update_display = QPushButton("Update display")
        self.update_display.clicked.connect(self.request_display)
        self.invert_all = QCheckBox("Invert filters")
        self.invert_all.setToolTip(
            "Swap included and excluded subdirs, identities, skin tones, labels, segments, censorships, audio, overlays, poses, colors, clusters and quality filters"
        )
        self.grid = MediaGrid()
        self.grid.set_display_limit(self.preference("grid/displayLimit", self.grid.cards.display_limit))
        self.grid.moved.connect(self.sources_changed)
        self.display.currentTextChanged.connect(self.grid.set_layout)
        self.display.setCurrentText(self.preference("media/display", "Grid"))
        self.select_mode = QCheckBox("Select")
        self.select_mode.setToolTip(
            "Click to select or deselect individual files without holding Ctrl or Shift. "
            "Drag to select multiple files."
        )
        self.select_mode.toggled.connect(self.grid.set_select_mode)
        self.select_mode.setChecked(self.preference("interaction/select_mode", False))
        self.cluster_borders = QCheckBox("Cluster borders")
        self.cluster_borders.setChecked(self.preference("media/clusterBorders", False))
        filters = row(
            middle,
            self.display,
            self.media_thumbnail_size,
            self.kind,
            self.orientation,
            self.sort,
            self.update_display,
            self.invert_all,
            self.select_mode,
            self.cluster_borders,
        )
        for control in (self.display, self.kind, self.orientation, self.sort):
            filters.setStretchFactor(control, 1)
        self.search = MediaSearch(self)
        self.search.setToolTip("Help > Search Syntax…")
        self.search.setPlaceholderText("Search filenames, paths, people and labels…")
        self.clear_all = button("Clear All Filters", self.clear_all_filters)
        self.clear_all.setToolTip("Clear active filters, including hidden tabs. Keep sorting and sensitivity.")
        self.reset = button("Reset", self.reset_filters)
        self.reset.setToolTip(
            "Clear all filters and restore default sorting, thresholds and grouping. "
            "Keep sources, analyses, models and layout."
        )
        pack_button = QToolButton()
        pack_button.setDefaultAction(self.pack_action)
        pack_button.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.min_depth = QSpinBox()
        self.min_depth.setRange(0, 32767)
        self.min_depth.setAccessibleName("Min depth")
        self.max_depth = QSpinBox()
        self.max_depth.setRange(-1, 32767)
        self.max_depth.setValue(-1)
        self.max_depth.setAccessibleName("Max depth")
        self.max_depth.setToolTip("Folder levels below an enabled source. −1 is unlimited.")
        self.pager = Pager(self.grid.cards.display_limit)
        self.grid.pager = self.pager
        self.grid_limit = self.pager.limit
        self.pager.changed.connect(self.change_page)
        self.pager.limit_changed.connect(self.change_grid_limit)
        row(middle, self.search, QLabel("Min depth"), self.min_depth, QLabel("Max depth"), self.max_depth,
            pack_button).setStretch(0, 1)
        self.min_duration = DurationEdit("Min duration")
        self.max_duration = DurationEdit("Max duration")
        row(middle, QLabel("Min duration"), self.min_duration, QLabel("Max duration"), self.max_duration).addStretch()
        self.open_selection = QToolButton()
        self.open_selection.setAccessibleName("Open selected in new tab")
        self.open_selection.setToolTip(self.open_selection.accessibleName())
        self.open_selection.setIcon(self.style().standardIcon(QStyle.SP_TitleBarNormalButton))
        self.open_selection.setEnabled(False)
        self.open_selection.clicked.connect(self.open_selected_tab)
        self.select_none = button("Select none (0)", self.grid.clearSelection)
        row(
            middle,
            button("Select all matches", self.select_all_matches),
            button("Select page", self.select_page),
            self.select_none,
            button("Invert selection", self.grid.invert_selection),
            self.open_selection,
            self.clear_all,
            self.reset,
        )
        self.subdirs = Subdirs()
        self.subdirs.list.packRequested.connect(self.show_pack_dialog)
        middle.addWidget(self.subdirs)
        self.sources.subdirs_changed.connect(self.update_subdirs)
        self.subdirs.changed.connect(self.refresh)
        middle.addWidget(self.grid, 1)
        grid_footer(middle, self.grid)
        self.count = self.grid.range_label
        self.details = self.grid.filename
        self.tabs = QTabWidget()
        self.tabs.setTabBar(FilterTabBar())
        self.tabs.setMovable(True)
        details_panel = QWidget()
        details_layout = QVBoxLayout(details_panel)
        details_layout.setContentsMargins(0, 0, 0, 0)
        self.memory = MemoryPanel()
        self.memory.clear_requested.connect(self.indexer.clear_memory)
        self.memory.clear_requested.connect(self.grid.clear_memory)
        self.indexer.memory_cleared.connect(self.memory.cleared)
        details_layout.addWidget(self.memory)
        details_layout.addWidget(self.tabs, 1)
        self.split.addWidget(details_panel)
        self.casting_panel = QWidget()
        self.labels = Labels(
            data,
            self.preference("labels/enabled", list(DETECTORS)),
            self.preference("labels/detector", OBJECT_MODEL),
            self.settings,
        )
        self.sources.auto_labels.setEnabled(bool(self.labels.label_models))
        self.labels.models_changed.connect(
            lambda: self.sources.auto_labels.setEnabled(bool(self.labels.label_models))
        )
        self.segments = Segments(self.labels, self.preference("segments/detector", ""), self.settings)
        self.update_segment_models()
        self.labels.models_changed.connect(self.update_segment_models)
        self.segments.run_all.clicked.connect(lambda: self.run_segments())
        self.segments.changed.connect(self.refresh)
        self.hair = HairColors(self.labels, self.settings)
        self.hair.run_all.clicked.connect(lambda: self.run_hair())
        self.hair.changed.connect(self.refresh)
        self.skin_tones = SkinTones(self.labels, self.settings)
        self.skin_tones.run_all.clicked.connect(lambda: self.run_skin_tones())
        self.skin_tones.changed.connect(self.refresh)
        self.labels.run_all.clicked.connect(lambda: self.run_labels())
        self.labels.changed.connect(self.refresh)
        self.color_filters = Colors(self.preference("colors/distance", 12))
        self.color_filters.changed.connect(self.refresh)
        self.preview.filter_requested.connect(self.filter_from_preview)
        self.groups = Groups(self.settings)
        self.setup_group_controls()
        self.groups.changed.connect(self.refresh)
        self.quality = Quality()
        self.poses = Poses(
            self.labels, self.preference("poses/model", POSE_MODEL),
            self.preference("poses/distance", 12),
        )
        self.sources.auto_poses.setEnabled(bool(self.poses.detector.count()))
        self.labels.models_changed.connect(
            lambda: self.sources.auto_poses.setEnabled(bool(self.poses.detector.count()))
        )
        cuda = cuda_available(data)
        self.censorships = Censorships(data, cuda, self)
        self.censorships.run_all.clicked.connect(lambda: self.run_censorships())
        self.censorships.changed.connect(self.refresh)
        self.depth = DepthPanel(self.preference("depth/distance", DEFAULT_DEPTH_DISTANCE))
        for panel in (self.labels, self.segments, self.hair, self.skin_tones, self.poses, self.depth):
            panel.yolo = YoloControls(cuda)
            panel.layout().insertWidget(0 if panel is self.depth else 2, panel.yolo)
        self.labels.yolo.sync_with(self.depth.yolo)
        self.labels.yolo.sync_with(self.poses.yolo)
        self.labels.yolo.sync_with(self.segments.yolo)
        self.labels.yolo.sync_with(self.skin_tones.yolo)
        self.labels.yolo.sync_with(self.hair.yolo)
        self.hair.yolo.threads.setToolTip("CPU threads for inference and the number of frames analyzed concurrently.")
        device = self.labels.yolo.device
        device.setCurrentIndex(device.findData(self.preference("yolo/device", "Auto")))
        self.labels.yolo.threads.setValue(self.preference("yolo/threads", 4))
        self.depth.changed.connect(self.refresh)
        self.depth.run_all.clicked.connect(lambda: self.run_depth())
        self.audio = Audio(self.settings)
        self.overlays = Overlays(
            None if no_profile else data / "overlays", self.preference("overlays/sensitivity", 35)
        )
        self.overlays.changed.connect(self.overlay_changed)
        self.overlays.run_all.clicked.connect(lambda: self.run_overlays())
        self.audio.changed.connect(self.refresh)
        self.audio.run_all.clicked.connect(lambda: self.run_audio())
        self.auto_panels = {"depth": self.depth, "hair": self.hair, "skin_tones": self.skin_tones, "segments": self.segments, "audio": self.audio,
                            "overlays": self.overlays, "censorships": self.censorships}
        self.auto_checkboxes = {panel: self.sources.auto_detectors[key] for key, panel in self.auto_panels.items()}
        self.auto_checkboxes.update({
            self.casting_panel: self.sources.auto_faces,
            self.labels: self.sources.auto_labels,
            self.poses: self.sources.auto_poses,
        })
        for panel in self.auto_panels.values():
            panel.changed.connect(self.update_auto_detectors)
        self.update_auto_detectors()
        self.filter_panels = {
            "Casting": self.casting_panel,
            "Labels": self.labels,
            "Segments": self.segments,
            "Colors": self.color_filters,
            "Skin Tones": self.skin_tones,
            "Hair Color": self.hair,
            "Clusters": self.groups,
            "Quality": self.quality,
            "Poses": self.poses,
            "Audio": self.audio,
            "Overlays": self.overlays,
            "Censorships": self.censorships,
            "Depth": self.depth,
        }
        order = ["Clusters" if name == "Groups" else name for name in self.preference("panelOrder", [])]
        selected_panel = self.preference("panel", 0)
        if "Labels" in order and "Segments" not in order:
            position = order.index("Labels") + 1
            order.insert(position, "Segments")
            if selected_panel >= position:
                selected_panel += 1
        for name in dict.fromkeys([*order, *self.filter_panels]):
            index = self.tabs.addTab(self.filter_panels[name], name)
            self.tabs.tabBar().setTabData(index, name)
        self.poses.run_all.clicked.connect(lambda: self.run_poses())
        self.poses.changed.connect(self.refresh)
        if self.settings is not None:
            self.labels.models_changed.connect(self.save_models)
            self.censorships.models_changed.connect(self.save_models)
        self.tabs.setUsesScrollButtons(True)
        self.quality.changed.connect(self.refresh)
        self.tabs.setCurrentIndex(selected_panel)
        self.filter_menu = FilterMenu("Filters", view)
        view.addMenu(self.filter_menu)
        hidden = {"Clusters" if name == "Groups" else name for name in self.preference("hiddenPanels", [])}
        for name in sorted(self.filter_panels, key=str.casefold):
            panel = self.filter_panels[name]
            action = self.filter_menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(name not in hidden)
            action.toggled.connect(
                lambda visible, tab=panel: self.show_filter_tab(tab, visible)
            )
            self.tabs.tabBar().add_close_button(self.tabs.indexOf(panel), action)
            if not action.isChecked():
                self.show_filter_tab(panel, False)
        cast = QVBoxLayout(self.casting_panel)
        self.enable_faces = QCheckBox("Enable face detection")
        self.enable_faces.setChecked(self.preference("casting/enableFaces", False))
        cast.addWidget(self.enable_faces)
        self.casting = QLabel()
        self.face_confidence = QDoubleSpinBox()
        self.face_confidence.setRange(0.0, 1.0)
        self.face_confidence.setSingleStep(0.05)
        self.face_confidence.setValue(
            self.preference("casting/faceConfidence", DEFAULT_FACE_CONFIDENCE)
        )
        self.face_confidence.setAccessibleName("Face confidence")
        self.face_confidence.setToolTip(
            "Lower to detect more faces, including possible false positives. "
            "Raise to keep only stronger detections."
        )
        row(cast, QLabel("Face confidence"), self.face_confidence, self.casting).setStretch(1, 1)
        self.applied_confidence = self.face_confidence.value()
        self.confidence_hint = QLabel("Face confidence pending")
        self.confidence_hint.hide()
        cast.addWidget(self.confidence_hint)
        self.face_confidence.valueChanged.connect(
            lambda value: self.confidence_hint.setVisible(value != self.applied_confidence)
        )
        self.distance = QSlider(Qt.Horizontal)
        self.distance.setRange(0, 100)
        self.distance.setValue(distance)
        self.distance.setAccessibleName("Face distance")
        self.distance.setToolTip(
            "Average cosine distance between face groups. "
            "Lower for stricter matching. Raise to merge more groups."
        )
        self.distance_value = QLabel(f"{distance / 100:.2f}")
        row(cast, QLabel("Face distance"), self.distance, self.distance_value)
        self.group_timer = QTimer(self, interval=120, singleShot=True)
        self.group_timer.timeout.connect(self.regroup_faces)
        self.distance.valueChanged.connect(self.distance_changed)
        self.cast = CastingGrid(108, 152)
        self.cast_thumbnails = ThumbnailControls([self.cast])
        self.cast_thumbnails.sort.currentIndexChanged.connect(self.show_cast)
        cast.addLayout(self.cast_thumbnails)
        self.cast.setSelectionMode(CastingGrid.NoSelection)
        self.included_faces = set()
        self.excluded_faces = set()
        self.all_identities = None
        self.isolated = False
        self.reverse_match = False
        self.face_by_id = {}
        self.cast.excludeClicked.connect(self.toggle_exclusion)
        self.cast.setContextMenuPolicy(Qt.CustomContextMenu)
        self.cast.customContextMenuRequested.connect(self.casting_menu)
        cast.addWidget(self.cast, 1)
        self.match = QLabel()
        self.match.setWordWrap(True)
        cast.addWidget(self.match)
        self.regroup_button = button("Regroup faces", self.buildGroupsRequested.emit)
        cast.addWidget(self.regroup_button)
        self.include_all = button(
            "Include all identities", lambda: self.filter_all(True)
        )
        self.exclude_all = button(
            "Exclude all identities", lambda: self.filter_all(False)
        )
        self.include_all.setToolTip("Show only files with at least one detected face")
        self.exclude_all.setToolTip("Show only files without detected faces")
        row(cast, self.include_all, self.exclude_all)
        self.invert_cast = button("Invert filters", self.invert_faces)
        self.clear_cast = button("Clear filters", self.clear_face)
        row(cast, self.invert_cast, self.clear_cast)
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(0.0, 1.0)
        self.threshold.setSingleStep(0.05)
        self.threshold.setValue(self.preference("cosine", 0.35))
        row(cast, QLabel("Min. cosine"), self.threshold)
        self.near_face = button("Find similar faces", self.find_face)
        self.rename = button("Name ID", self.name_person)
        row(cast, self.near_face, self.rename)
        self.auto_face_device = "CUDA" if cuda else "CPU"
        self.face_device = QComboBox()
        self.face_device.setAccessibleName("Casting device")
        self.face_device.addItem(f"Auto ({self.auto_face_device})", "Auto")
        self.face_device.addItem("GPU (CUDA)", "CUDA")
        self.face_device.addItem("CPU", "CPU")
        self.face_device.model().item(1).setEnabled(cuda)
        self.face_device.setCurrentIndex(self.face_device.findData(self.preference("casting/device", "Auto")))
        row(cast, QLabel("Device"), self.face_device)
        self.face_threads = QSpinBox()
        self.face_threads.setRange(1, 64)
        self.face_threads.setValue(self.preference("casting/faceThreads", 1))
        self.face_threads.setAccessibleName("Face detection threads")
        self.face_threads.setToolTip(
            "Number of images or video frames to process at once on the next run. "
            "Each worker uses additional memory."
        )
        row(cast, QLabel("Face detection threads"), self.face_threads)
        self.run_casting = button("Detect Faces", lambda: self.run_faces())
        self.run_casting.setToolTip("Find faces in enabled source folders using the chosen confidence.")
        cast.addWidget(self.run_casting)
        self.face_detection_changed(self.enable_faces.isChecked())
        self.enable_faces.toggled.connect(self.face_detection_changed)
        for panel, original, detect, kind in (
            (self.casting_panel, self.run_casting, self.run_faces, None),
            (self.labels, self.labels.run_all, self.run_labels, None),
            (self.segments, self.segments.run_all, self.run_segments, None),
            (self.hair, self.hair.run_all, self.run_hair, None),
            (self.skin_tones, self.skin_tones.run_all, self.run_skin_tones, None),
            (self.poses, self.poses.run_all, self.run_poses, None),
            (self.audio, self.audio.run_all, self.run_audio, "Video"),
            (self.overlays, self.overlays.run_all, self.run_overlays, None),
            (self.censorships, self.censorships.run_all, self.run_censorships, None),
            (self.depth, self.depth.run_all, self.run_depth, "Image"),
        ):
            panel.run_display = DisplayDetectionButton(original, self.grid.cards, detect, kind)
            layout = panel.layout()
            position = 1 if panel is self.overlays else layout.indexOf(original) + 1
            layout.insertWidget(position, panel.run_display)
            panel.run_missing = DisplayDetectionButton(original, self.grid.cards, detect, kind, missing=True)
            layout.insertWidget(position + 1, panel.run_missing)
        self.split.setSizes([780, 368])
        self.split.setStretchFactor(0, 1)
        self.resizeDocks([self.sources, self.frame_analysis],
                         [self.sources.sizeHint().height(), self.frame_analysis.sizeHint().height()], Qt.Vertical)
        if not no_profile and self.settings.contains("geometry"):
            self.restoreGeometry(self.settings.value("geometry"))
        if not no_profile and self.settings.contains("media/split"):
            self.split.restoreState(self.settings.value("media/split"))
        if not no_profile and self.settings.contains("dockState"):
            self.restoreState(self.settings.value("dockState"))
            self.preview.split.restoreState(self.settings.value("preview/split"))
        if same_session:
            self.restore_filters()
        self.timer = QTimer(self, interval=200, singleShot=True)
        self.timer.timeout.connect(self.refresh)
        self.tabs.currentChanged.connect(self.tab_changed)
        for name, control in self.controls.items():
            if name == "Radius":
                control.valueChanged.connect(self.radius_changed)
                control.sliderReleased.connect(self.apply_radius)
            else:
                control.valueChanged.connect(self.radius_changed)
        self.search.submitted.connect(self.timer.stop)
        self.search.submitted.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.timer.start())
        for duration in (self.min_duration, self.max_duration):
            duration.textChanged.connect(lambda _, edit=duration: self.refresh() if edit.hasAcceptableInput() else None)
        self.min_depth.valueChanged.connect(self.refresh)
        self.max_depth.valueChanged.connect(self.refresh)
        self.sort.activated.connect(self.change_order)
        self.kind.currentIndexChanged.connect(self.refresh)
        self.orientation.currentIndexChanged.connect(self.refresh)
        self.invert_all.toggled.connect(self.invert_filters)
        self.threshold.valueChanged.connect(self.refresh)
        self.connect_media_grid(self.grid)
        self.cast.clicked.connect(self.select_person)
        self.identities, self.faces = [], []
        if self.settings is not None:
            for name, panel in self.filter_panels.items():
                for controls in panel.findChildren(ThumbnailControls):
                    controls.remember(self.settings, name)
        self.media_tabs.dropped.connect(self.drop_into_selection)
        self.media_tabs.discard.connect(self.discardSelection.emit)
        self.media_tabs.currentChanged.connect(self.media_tab_changed)
        saved_tabs = json.loads(self.preference("media/selectionTabs", "[]"))
        self.restoring_selection_tabs = []
        for title, paths in saved_tabs:
            if isinstance(paths, dict):
                saved = SavedSelection(data / paths["selection"], paths["count"])
                self.restoreSelectionCount.emit(saved)
                self.add_selection_tab(title, paths, saved)
            else:
                self.restoring_selection_tabs.append(self.add_selection_tab(title, paths, []))
        if self.restoring_selection_tabs:
            paths = set().union(*(grid.paths for grid in self.restoring_selection_tabs))
            self.selectionRestoreRequested.emit(data / "library.sqlite3", paths,
                                               self.applied_confidence, self.distance.value())
        self.selected()
        self.show_cast()
        if roots or saved_folders:
            self.restore_sources()

    def active_grid(self):
        return self.media_tabs.currentWidget() if self.media_tabs.currentIndex() > 0 else self.grid

    def connect_media_grid(self, grid):
        grid.setContextMenuPolicy(Qt.CustomContextMenu)
        grid.customContextMenuRequested.connect(self.media_menu)
        grid.selectionModel().currentChanged.connect(self.selected)
        def selection_changed():
            grid.all_matches_selected = False
            self.update_pack_action()
        grid.selectionModel().selectionChanged.connect(selection_changed)
        grid.doubleClicked.connect(
            lambda index: QDesktopServices.openUrl(
                QUrl.fromLocalFile(index.data(Qt.UserRole)["path"])
            )
        )

    def add_selection_tab(self, title, paths, items):
        grid = self.media_tabs.add_selection(title, paths, items)
        grid.page_header = QWidget(grid)
        header = QVBoxLayout(grid.page_header)
        header.setContentsMargins(0, 0, 0, 0)
        grid.pager = Pager(self.grid_limit.value())
        grid_footer(header, grid)
        grid.setViewportMargins(0, 0, 0, grid.page_header.sizeHint().height())
        grid.pager.changed.connect(lambda page: self.display_saved_page(grid, page))
        grid.pager.limit_changed.connect(self.change_grid_limit)
        self.display_saved_page(grid, 1)
        self.connect_media_grid(grid)
        grid.set_display_limit(self.grid.cards.display_limit)
        grid.set_layout(self.display.currentText())
        grid.set_thumbnail_scale(self.media_thumbnail_size.currentData())
        grid.set_select_mode(self.select_mode.isChecked())
        grid.set_cluster_borders(self.enable_clusters.isChecked() and self.cluster_borders.isChecked())
        grid.moved.connect(self.sources_changed)
        self.display.currentTextChanged.connect(grid.set_layout)
        self.select_mode.toggled.connect(grid.set_select_mode)
        self.memory.clear_requested.connect(grid.clear_memory)
        return grid

    def persist_selection_tabs(self):
        if self.settings is not None:
            self.settings.setValue("media/selectionTabs",self.media_tabs.serialize())

    def drop_into_selection(self, target, paths):
        source = self.active_grid()
        paths = list(dict.fromkeys(str(Path(path)) for path in paths))
        if target is source:
            return
        if target is None:
            target = self.add_selection_tab(self.media_tabs.next_title(),[],[])
        if isinstance(target.matches,SavedSelection) or len(target.paths) + len(paths) > 8192:
            self.edit_disk_selection(target,add=paths)
        else:
            existing = set(target.paths)
            added = [path for path in paths if path not in existing]
            page = {row["path"]:row for row in source.cards.items}
            target.paths.extend(added)
            if all(path in page for path in added):
                target.matches.extend(page[path] for path in added)
                self.display_saved_page(target,target.pager.number.value())
            else:
                self.edit_disk_selection(target)
        self.persist_selection_tabs()
        self.media_tabs.setCurrentWidget(target)

    def transfer_selection(self, source, target, matches, move):
        disk_matches = isinstance(matches, (SavedSelection, ResultSnapshot, CatalogMatches))
        if (disk_matches or isinstance(target.matches, SavedSelection)
                or (move and isinstance(source.matches, SavedSelection))
                or len(target.paths) + len(matches) > 8192):
            if not isinstance(target.matches, SavedSelection):
                self.edit_disk_selection(target)
            if move and not isinstance(source.matches, SavedSelection):
                self.edit_disk_selection(source)
            batches = matches if disk_matches else (tuple(row["path"] for row in matches),)
            self.selectionTransfer.emit(target.matches, source.matches if move else None, batches)
            return
        existing = set(target.paths)
        for row in matches:
            path = row["path"]
            if path not in existing:
                existing.add(path)
                target.paths.append(path)
                target.matches.append(row)
        self.display_saved_page(target, target.pager.number.value())
        if move:
            self.remove_from_selection(source, matches)
        else:
            self.persist_selection_tabs()

    def edit_disk_selection(self, grid, *, add=(), remove=(), clear=False):
        saved = grid.matches
        if not isinstance(saved,SavedSelection):
            saved = SavedSelection(self.data_folder / f"selection-{uuid4().hex}.sqlite3",0)
            add = list(dict.fromkeys([*grid.paths,*add]))
            grid.paths = {"selection":saved.database.name,"count":0}
            grid.matches = saved
            create = True
        else:
            create = False
        self.selectionEdit.emit(saved,(create,add,remove,clear))

    def selection_edited(self, saved):
        for grid in self.media_tabs.selections():
            if isinstance(grid.matches,SavedSelection) and grid.matches.database == saved.database:
                grid.matches = saved
                grid.paths["count"] = len(saved)
                self.display_saved_page(grid,grid.pager.number.value())
                self.persist_selection_tabs()
                return

    def remove_from_selection(self, grid, matches):
        if isinstance(grid.matches,SavedSelection):
            if matches is grid.matches:
                self.edit_disk_selection(grid,clear=True)
            else:
                self.edit_disk_selection(grid,remove=[row["path"] for row in matches])
            return
        removed = {row["path"] for row in matches}
        grid.paths = [path for path in grid.paths if path not in removed]
        grid.matches = [row for row in grid.matches if row["path"] not in removed]
        self.display_saved_page(grid,grid.pager.number.value())
        self.persist_selection_tabs()

    def open_selected_tab(self):
        if self.grid.all_matches_selected and isinstance(self.grid.matches, (CatalogMatches, ResultSnapshot)):
            matches = self.grid.matches
            saved = SavedSelection(self.data_folder / f"selection-{uuid4().hex}.sqlite3", len(matches))
            self.captureSelection.emit(saved, matches)
            descriptor = {"selection": saved.database.name, "count": len(saved)}
            grid = self.add_selection_tab(self.media_tabs.next_title(), descriptor, saved)
            self.media_tabs.setCurrentWidget(grid)
            return
        items = list(self.grid.selected_items())
        grid = self.add_selection_tab(self.media_tabs.next_title(), [item["path"] for item in items], items)
        self.media_tabs.setCurrentWidget(grid)
        grid.setCurrentIndex(grid.cards.index(0))

    def media_selections_loaded(self, items):
        for grid in self.media_tabs.selections():
            if grid in self.restoring_selection_tabs:
                grid.matches = [items[path] for path in grid.paths if path in items]
                self.display_saved_page(grid, 1)
        self.restoring_selection_tabs.clear()
        self.selected()

    def select_page(self):
        self.grid.all_matches_selected = False
        self.grid.selectAll()
        self.update_pack_action()

    def select_all_matches(self):
        self.grid.selectAll()
        self.grid.all_matches_selected = bool(self.grid.matches)
        self.update_pack_action()

    def resize_media_thumbnails(self):
        scale = self.media_thumbnail_size.currentData()
        for grid in (self.grid, *self.media_tabs.selections()):
            grid.set_thumbnail_scale(scale)

    def change_grid_limit(self, limit):
        if self.settings is not None:
            self.settings.setValue("grid/displayLimit", limit)
        for grid in (self.grid, *self.media_tabs.selections()):
            with QSignalBlocker(grid.pager.limit):
                grid.pager.limit.setValue(limit)
            grid.set_display_limit(limit)
            if grid is self.grid:
                self.change_page(self.pager.number.value())
            else:
                self.display_saved_page(grid, grid.pager.number.value())

    def saved_page_loaded(self, token, items):
        for grid in self.media_tabs.selections():
            if getattr(grid, "page_token", None) is token:
                grid.cards.set_selection_page(items)
                return

    def display_saved_page(self, grid, page):
        count = len(grid.matches)
        start, end = grid.pager.update_range(count, page)
        if isinstance(grid.matches, SavedSelection):
            grid.page_token = object()
            self.savedPageRequested.emit(grid.matches, grid.pager.number.value(), grid.pager.limit.value(),
                                         self.applied_confidence, self.distance.value(), grid.page_token)
        else:
            grid.cards.set_selection_page(grid.matches[start:end])
        grid.range_label.setText(f"{start + 1:,}–{end:,} of {count:,}" if count else "0")

    def change_page(self, page):
        if self.catalog_browsing and self.latest_query is not None:
            self.catalog_page = page
            self.pageRequested.emit(self.stop, self.latest_query, page, self.grid_limit.value())
            return
        selected_all = self.grid.all_matches_selected
        self.display_page(self.grid.matches, False, page=page)
        if selected_all:
            self.select_all_matches()
        self.grid.verticalScrollBar().setValue(0)

    def media_tab_changed(self):
        for control in self.findChildren(DisplayDetectionButton):
            control.set_cards(self.active_grid().cards)
        self.selected()
        self.update_pack_action()

    def restore_sources(self, removed=()):
        if self.restore_job is not None:
            self.activity.finish(self.restore_job, "Superseded")
        self.stop.set()
        self.stop = Event()
        self.catalog_browsing = False
        self.pending_display_data = False
        self.scan_roots = self.sources.enabled_roots()
        self.restore_job = self.activity.observe("Catalog restore", "Opening saved catalog")
        if removed:
            self.purgeRequested.emit(removed, self.scan_roots, self.stop, self.distance.value(), self.applied_confidence)
        else:
            self.restoreRequested.emit(self.scan_roots, self.stop, self.distance.value(), self.applied_confidence)

    def set_browser_faces(self, stop, identities, faces, no_identity, request):
        if stop is not self.stop or (request is not None and request is not self.regroup_job):
            return
        self.identities = identities
        self.faces = list(faces.values())
        self.face_by_id = dict(faces)
        self.face_by_id[NO_IDENTITY] = dict(id=NO_IDENTITY, person=NO_IDENTITY,
                                           title="No Identity", count=no_identity)
        restoring = self.restore_catalog_anchors
        if restoring:
            self.restore_anchors((self.catalog_reference,))
            self.restore_catalog_anchors = False
        self.included_faces.intersection_update(self.face_by_id)
        self.excluded_faces.intersection_update(self.face_by_id)
        if self.face not in self.face_by_id:
            self.face = None
        self.show_cast()
        if (restoring or faces) and self.latest_query is not None:
            self.refresh(from_batch=True)
        if request is not None:
            self.activity.complete(request, len(faces))
            self.regroup_job = None

    def set_catalog_facets(self, stop, facets):
        if stop is not self.stop:
            return
        self.catalog_reference = facets.reference
        self.color_filters.set_index(facets.palettes)
        self.quality.counts = facets.quality
        self.quality.populate()
        self.labels.set_indexes(facets.labels)
        self.segments.set_indexes(facets.segments)
        self.censorships.set_indexes(facets.censorships)
        self.audio.set_scores(facets.audio, facets.file_counts)
        self.overlays.set_scores(facets.overlays, facets.file_counts)

    def catalog_browser_ready(self, stop):
        if stop is self.stop:
            self.catalog_browsing = True
            self.ready = True
            self.active = stop
            query = self.refresh(from_batch=True)
            if self.packing and self.publishing_pack and not self.pack_independent:
                self.pack_query = query

    def catalog_page_loaded(self, stop, query, page, limit, rows):
        if (stop is not self.stop or query is not self.latest_query or page != self.catalog_page
                or limit != self.grid_limit.value()):
            return
        self.pending_grid_stop = None
        self.last_query = query
        if self.scan_moved_paths:
            rows = [row for row in rows if row["path"] not in self.scan_moved_paths]
        count = self.catalog_match_count
        all_selected = self.grid.all_matches_selected
        self.display_page(rows, False, page=page, full_count=len(rows) if count is None else count)
        if all_selected:
            self.select_all_matches()
        if count is None:
            self.count.setText(f"1–{len(rows):,}" if rows else "0")

    def catalog_group_facets(self, stop, query, depth, poses, visual):
        if stop is not self.stop or query is not self.latest_query:
            return
        if depth is not None and depth is not self.depth.groups:
            self.depth.set_groups(depth)
        if poses is not None and poses is not self.poses.groups:
            self.poses.set_groups(poses)
        if visual is not None and (query.show_groups or query.order in ("Visual clusters", DISPLAY_CLUSTERS)):
            self.groups.set_groups(visual.named(query.group_names), visual)
        self.update_filter_tabs()

    def catalog_sample_facets(self, stop, query, skin, hair):
        if stop is self.stop and query is self.latest_query:
            self.skin_tones.set_index(skin)
            self.hair.set_index(hair)

    def catalog_source_counts(self, stop, query, counts):
        if stop is self.stop and query is self.latest_query:
            self.sources.set_counts(self.sources.RESULTS, counts)

    def catalog_page_count(self, stop, query, matches, total):
        if stop is not self.stop or query is not self.latest_query:
            return
        self.catalog_match_count = total
        self.grid.matches = matches
        if self.packing and self.publishing_pack and query is self.pack_query:
            self.publish_pack_changes()
            if self.packing:
                self.dispatch_pack()
        start, end = self.pager.update_range(total, self.catalog_page)
        self.count.setText(f"{start + 1:,}–{end:,} of {total:,}" if total else "0")
        if self.restore_job is not None:
            self.activity.complete(self.restore_job, total)
            self.restore_job = None
            self.activity.log(f"Saved catalog opened ({total:,} matching files).")
        if self.grid_refresh_due:
            self.refresh(from_batch=True)

    def catalog_restored(self, stop, count):
        if stop is not self.stop:
            return
        self.sources.refresh_history()
        self.update_subdirs()
        self.restore_count = count
        self.restore_rate = LoadRate()
        self.restore_read_stage = None
        self.restore_job.task.stage = "Reading saved detections"
        self.activity.display()

    def catalog_restore_progress(self, stop, stage, done, timestamp):
        if stop is not self.stop or self.restore_job is None:
            return
        task = self.restore_job.task
        if stage != self.restore_read_stage:
            if self.restore_read_stage:
                self.activity.log(f"{self.restore_read_stage} completed ({self.restore_read_count} records in "
                                  f"{timestamp - self.restore_read_start:.2f}s)")
            self.restore_read_stage = stage
            self.restore_read_start = timestamp
            self.restore_read_log = timestamp
            self.restore_rate = LoadRate()
            self.activity.log(stage)
        self.restore_read_count = done
        if timestamp - self.restore_read_log >= 5:
            self.activity.log(f"{stage} ({done} records)")
            self.restore_read_log = timestamp
        task.stage = stage
        if stage == "Loading saved media":
            task.rate = self.restore_rate.status(done, self.restore_count, timestamp, "items/s")
            self.activity.update_task(self.restore_job, done, self.restore_count)
        else:
            elapsed = timestamp - self.restore_read_start
            task.rate = f"{done} records ({done / elapsed:.1f} records/s)" if elapsed > 0 else ""
            self.activity.update_task(self.restore_job, done, 0)

    def radius_changed(self):
        self.cluster_requested = True
        if not self.timer.isActive():
            self.timer.start()

    def apply_radius(self):
        self.cluster_requested = True
        self.timer.stop()
        self.refresh()

    def setup_group_controls(self):
        layout = self.groups.layout()
        form = QFormLayout()
        layout.insertLayout(0, form)
        radius = QSlider(Qt.Horizontal)
        radius.setAccessibleName("Radius")
        radius.setRange(1, 20000)
        radius.setPageStep(100)
        radius.setValue(round(self.preference("Radius", 0.25) * 10000))
        self.radius_value = QLabel(f"{radius.value() / 10000:.4f}")
        radius.valueChanged.connect(lambda value: self.radius_value.setText(f"{value / 10000:.4f}"))
        radius_row = QHBoxLayout()
        radius_row.addWidget(radius, 1)
        radius_row.addWidget(self.radius_value)
        minimum = QSpinBox()
        minimum.setRange(1, 10000)
        minimum.setValue(self.preference("Min. neighbors", 3))
        minimum.setToolTip("Number of files within the radius, including the file itself.")
        form.addRow("Radius", radius_row)
        form.addRow("Min. neighbors", minimum)
        self.controls = {"Radius": radius, "Min. neighbors": minimum}

        self.weight_toggle = QToolButton()
        self.weight_toggle.setText("Similarity weights")
        self.weight_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.weight_toggle.setArrowType(Qt.RightArrow)
        self.weight_toggle.setCheckable(True)
        layout.insertWidget(1, self.weight_toggle)
        weights = QScrollArea()
        weights.setWidgetResizable(True)
        weights.setMaximumHeight(260)
        fields = QWidget()
        weights.setWidget(fields)
        form = QFormLayout(fields)
        descriptions = {
            "RGB": "Distribution of red, green and blue levels.",
            "HSV": "Distribution of hue, saturation and value.",
            "Spatial color": "Average color in each region of a 4 by 4 grid.",
            "Texture": "Edges and local contrast.",
            "Brightness": "Overall lightness and contrast.",
            "Aspect ratio": "Width relative to height.",
        }
        for name, value in WEIGHTS.items():
            control = QDoubleSpinBox()
            control.setRange(0, 10)
            control.setSingleStep(0.1)
            control.setValue(self.preference(name, value))
            control.setToolTip(descriptions[name])
            form.addRow(name, control)
            form.labelForField(control).setToolTip(descriptions[name])
            self.controls[name] = control
        layout.insertWidget(2, weights)
        weights.hide()
        self.weight_toggle.toggled.connect(weights.setVisible)
        self.weight_toggle.toggled.connect(
            lambda opened: self.weight_toggle.setArrowType(
                Qt.DownArrow if opened else Qt.RightArrow
            )
        )

        self.similar = button("Find similar to selected", self.nearest)
        self.similar.setToolTip("Rank results by visual distance from the selected file.")
        layout.addWidget(self.similar)
        row(
            layout,
            button("Sort by cluster", self.cluster),
            button("Name order", self.restore_order),
        )

        self.enable_clusters = QCheckBox("Enable clusters")
        self.cluster_controls = QWidget()
        self.cluster_controls.setLayout(layout)
        outer = QVBoxLayout(self.groups)
        outer.addWidget(self.enable_clusters)
        outer.addWidget(self.cluster_controls)
        self.enable_clusters.setChecked(self.preference("clusters/enabled", False))
        self.suspended_cluster_order = None
        self.update_cluster_mode()
        self.enable_clusters.toggled.connect(self.cluster_mode_changed)
        self.cluster_borders.toggled.connect(self.update_cluster_borders)

    def update_cluster_borders(self):
        enabled = self.enable_clusters.isChecked() and self.cluster_borders.isChecked()
        for grid in (self.grid, *self.media_tabs.selections()):
            grid.set_cluster_borders(enabled)

    def update_cluster_mode(self):
        enabled = self.enable_clusters.isChecked()
        self.cluster_controls.setEnabled(enabled)
        self.cluster_borders.setEnabled(enabled)
        for order in ("Visual clusters", DISPLAY_CLUSTERS):
            self.sort.model().item(self.sort.findText(order)).setEnabled(enabled)
        if not enabled and self.sort.currentText() in ("Visual clusters", DISPLAY_CLUSTERS):
            self.suspended_cluster_order = self.sort.currentText()
            self.sort.setCurrentText("Default")
        elif enabled and self.suspended_cluster_order:
            self.sort.setCurrentText(self.suspended_cluster_order)
            self.suspended_cluster_order = None
        self.update_cluster_borders()

    def cluster_mode_changed(self):
        self.cluster_requested = self.enable_clusters.isChecked()
        self.update_cluster_mode()
        if self.sort_trace:
            self.finish_sort("superseded")
        if not self.enable_clusters.isChecked():
            self.reference = None
        self.refresh(from_batch=self.scanning)

    def show_filter_tab(self, panel, visible):
        index = self.tabs.indexOf(panel)
        self.tabs.setTabVisible(index, visible)
        if panel in self.auto_checkboxes:
            self.auto_checkboxes[panel].setVisible(visible)
        if visible and not self.tabs.isTabVisible(self.tabs.currentIndex()):
            self.tabs.setCurrentIndex(index)
        self.tabs.setVisible(any(self.tabs.isTabVisible(i) for i in range(self.tabs.count())))

    def focus_filter_tab(self, panel):
        if self.tabs.isTabVisible(self.tabs.indexOf(panel)):
            self.tabs.setCurrentWidget(panel)

    def tab_changed(self):
        if self.tabs.currentWidget() in (self.groups, self.poses, self.depth):
            self.refresh()

    def restore_filters(self):
        s = self.settings
        if s.contains("session/allIdentities"):
            self.all_identities = s.value("session/allIdentities", type=bool)
        self.sources.roots.setCurrentItem(
            self.sources.roots.topLevelItem(s.value("session/folderRow", type=int))
        )
        self.search.setText(s.value("session/search", type=str))
        self.min_duration.setText(s.value("session/minDuration", "", type=str))
        self.max_duration.setText(s.value("session/maxDuration", "", type=str))
        self.min_depth.setValue(s.value("session/minDepth", 0, type=int))
        self.max_depth.setValue(s.value("session/maxDepth", -1, type=int))
        self.subdirs.included = set(self.preference("session/includedSubdirs", []))
        self.subdirs.excluded = set(self.preference("session/excludedSubdirs", []))
        self.kind.setCurrentText(s.value("session/kind", type=str))
        orientation = s.value("session/orientation", "All", type=str)
        self.orientation.setCurrentIndex(self.orientation.findData(orientation))
        self.invert_all.setChecked(s.value("session/invertFilters", False, type=bool))
        self.censorships.search.setText(s.value("session/censorshipSearch", type=str))
        self.segments.search.setText(s.value("session/segmentSearch", type=str))
        self.hair.search.setText(s.value("session/hairSearch", type=str))
        self.hair.included = set(self.preference("session/includedHair", []))
        self.hair.excluded = set(self.preference("session/excludedHair", []))
        self.skin_tones.search.setText(s.value("session/skinToneSearch", type=str))
        self.skin_tones.included = set(self.preference("session/includedSkinOptions", []))
        self.skin_tones.excluded = set(self.preference("session/excludedSkinOptions", []))
        self.labels.search.setText(s.value("session/labelSearch", type=str))
        self.audio.search.setText(s.value("session/audioSearch", type=str))
        self.audio.included = set(self.preference("session/includedAudio", []))
        self.audio.excluded = set(self.preference("session/excludedAudio", []))
        self.overlays.included = set(self.preference("session/includedOverlays", []))
        self.overlays.excluded = set(self.preference("session/excludedOverlays", []))
        self.overlays.search.setText(s.value("session/overlaySearch", type=str))
        self.overlays.populate()
        self.depth.included = set(self.preference("session/includedDepth", []))
        self.depth.excluded = set(self.preference("session/excludedDepth", []))
        self.poses.included = set(self.preference("session/includedPoses", []))
        self.poses.excluded = set(self.preference("session/excludedPoses", []))
        self.color_filters.search.setText(s.value("session/colorSearch", type=str))
        self.color_filters.included = set(s.value("session/includedColors", type=list))
        self.color_filters.excluded = set(s.value("session/excludedColors", type=list))
        self.groups.search.setText(s.value("session/groupSearch", type=str))
        self.groups.included = set(s.value("session/includedGroups", type=list))
        self.groups.excluded = set(s.value("session/excludedGroups", type=list))
        self.quality.included = set(s.value("session/includedQuality", type=list))
        self.quality.excluded = set(s.value("session/excludedQuality", type=list))
        self.quality.minimum.setValue(s.value("session/minMbps", type=float))
        self.quality.maximum.setValue(s.value("session/maxMbps", type=float))
        self.quality.outside.setChecked(s.value("session/outsideMbps", type=bool))

    def restore_anchors(self, media_ids):
        s = self.settings
        faces = self.face_by_id
        self.included_faces = faces.keys() & {
            int(i) for i in s.value("session/includedFaces", [], type=list)
        }
        self.isolated = s.value("session/isolated", False, type=bool)
        self.reverse_match = s.value("session/reverseMatch", False, type=bool)
        self.excluded_faces = faces.keys() & {
            int(i) for i in s.value("session/excludedFaces", type=list)
        }
        reference = s.value("session/reference", type=int)
        if reference in media_ids:
            self.reference = reference
        anchor = s.value("session/face", type=int)
        if anchor in faces:
            if s.value("session/similarFaces", type=bool):
                self.face = anchor
            else:
                self.included_faces.add(anchor)

    def scroll_views(self):
        return {
            "media": self.grid,
            "casting": self.cast,
            "skinTones": self.skin_tones.list,
            "hair": self.hair.list,
            "labels": self.labels.list,
            "segments": self.segments.list,
            "censorships": self.censorships.list,
            "poses": self.poses.list,
            "depth": self.depth.list,
            "audio": self.audio.list,
            "overlays": self.overlays.list,
            "colors": self.color_filters.list,
            "groups": self.groups.list,
            "quality": self.quality.scroll,
            "sources": self.sources.roots,
        }

    def save_session(self):
        s = self.settings
        s.remove("session")
        if self.all_identities is not None:
            s.setValue("session/allIdentities", self.all_identities)
        s.setValue("session/folderRow", self.sources.roots.indexOfTopLevelItem(self.sources.roots.currentItem()))
        s.setValue("session/search", self.search.text())
        s.setValue("session/minDuration", self.min_duration.text())
        s.setValue("session/maxDuration", self.max_duration.text())
        s.setValue("session/minDepth", self.min_depth.value())
        s.setValue("session/maxDepth", self.max_depth.value())
        s.setValue("session/includedSubdirs", sorted(self.subdirs.included))
        s.setValue("session/excludedSubdirs", sorted(self.subdirs.excluded))
        s.setValue("session/kind", self.kind.currentText())
        s.setValue("session/orientation", self.orientation.currentData())
        s.setValue("session/invertFilters", self.invert_all.isChecked())
        s.setValue("session/isolated", self.isolated)
        s.setValue("session/reverseMatch", self.reverse_match)
        s.setValue("session/censorshipSearch", self.censorships.search.text())
        s.setValue("session/segmentSearch", self.segments.search.text())
        s.setValue("session/hairSearch", self.hair.search.text())
        s.setValue("session/includedHair", sorted(self.hair.included))
        s.setValue("session/excludedHair", sorted(self.hair.excluded))
        s.setValue("session/skinToneSearch", self.skin_tones.search.text())
        s.setValue("session/includedSkinOptions", sorted(self.skin_tones.included))
        s.setValue("session/excludedSkinOptions", sorted(self.skin_tones.excluded))
        s.setValue("session/labelSearch", self.labels.search.text())
        s.setValue("session/audioSearch", self.audio.search.text())
        s.setValue("session/includedAudio", sorted(self.audio.included))
        s.setValue("session/excludedAudio", sorted(self.audio.excluded))
        s.setValue("session/overlaySearch", self.overlays.search.text())
        s.setValue("session/includedOverlays", sorted(self.overlays.included))
        s.setValue("session/excludedOverlays", sorted(self.overlays.excluded))
        s.setValue("session/includedDepth", sorted(self.depth.included))
        s.setValue("session/excludedDepth", sorted(self.depth.excluded))
        s.setValue("session/includedPoses", sorted(self.poses.included))
        s.setValue("session/excludedPoses", sorted(self.poses.excluded))
        s.setValue("session/colorSearch", self.color_filters.search.text())
        s.setValue("session/includedColors", sorted(self.color_filters.included))
        s.setValue("session/excludedColors", sorted(self.color_filters.excluded))
        s.setValue("session/groupSearch", self.groups.search.text())
        s.setValue("session/includedGroups", sorted(self.groups.included))
        s.setValue("session/excludedGroups", sorted(self.groups.excluded))
        s.setValue("session/includedQuality", sorted(self.quality.included))
        s.setValue("session/excludedQuality", sorted(self.quality.excluded))
        s.setValue("session/minMbps", self.quality.minimum.value())
        s.setValue("session/maxMbps", self.quality.maximum.value())
        s.setValue("session/outsideMbps", self.quality.outside.isChecked())
        s.setValue(
            "session/excludedFaces", [str(i) for i in sorted(self.excluded_faces)]
        )
        s.setValue(
            "session/includedFaces", [str(i) for i in sorted(self.included_faces)]
        )
        if self.face is not None:
            s.setValue("session/face", self.face)
            s.setValue("session/similarFaces", True)
        if self.reference is not None:
            s.setValue("session/reference", self.reference)
        item = self.grid.current()
        if item:
            s.setValue("session/path", item["path"])
        for name, view in self.scroll_views().items():
            s.setValue("session/scroll/" + name, view.verticalScrollBar().value())

    def restore_positions(self):
        for name, view in self.scroll_views().items():
            if view is not self.quality.scroll:
                view.doItemsLayout()
            view.verticalScrollBar().setValue(
                self.settings.value("session/scroll/" + name, type=int)
            )

    def show_theme(self):
        dialog = ThemeDialog(self.themes, self.settings, self)
        dialog.exec()
        self.labels.populate()
        self.segments.populate()
        self.censorships.populate()
        self.color_filters.populate()
        self.groups.populate()
        self.quality.populate()
        dialog.deleteLater()

    def distance_changed(self, value):
        self.distance_value.setText(f"{value / 100:.2f}")
        if self.regroup_job is not None:
            self.activity.finish(self.regroup_job, "Superseded")
            self.regroup_job = None
        self.group_timer.start()

    def regroup_faces(self):
        distance = self.distance.value()
        if self.ready:
            self.regroup_job = self.activity.observe("Face regrouping", f"Distance {distance / 100:.2f}")
        self.regroupRequested.emit(distance, self.regroup_job)

    def group_started(self, stop, token, count):
        if stop is not self.stop or self.closing_work.is_set():
            token.cancel()
            return
        if self.restore_job is not None:
            self.restore_job.task.stage = "Grouping faces"
        if self.group_queue is None or self.group_queue.ending:
            self.group_queue = WorkQueue("Face grouping")
            self.group_queue.task.background = True
            self.activity.begin(self.group_queue)
        job = self.group_queue
        self.group_jobs[token] = job
        job.append([token])
        job.dispatch()
        self.activity.display()

    def group_finished(self, token, count, current):
        if token in self.group_jobs:
            job = self.group_jobs.pop(token)
            if job.current is token:
                job.complete()
                self.advance_work(job)
            elif token in job.waiting:
                job.waiting.remove(token)
                self.advance_work(job)

    def control_work(self, job):
        if not isinstance(job, WorkQueue) or job not in self.activity.active:
            return
        if (job is self.sort_job or job is self.auto_sort) and job.ending:
            active = job.current
            keep = active.query if active and not active.cancelled() else self.last_query
            self.latest_query = keep
            self.pending_grid_stop = None
            self.grid_refresh_due = False
            if keep:
                self.sort.setCurrentText(keep.order)
            if active and active.cancelled():
                job.current = None
                if job is self.auto_sort:
                    self.auto_sort = None
                if self.packing and self.publishing_pack and active.query is self.pack_query:
                    self.publish_pack_changes()
                    if self.packing:
                        self.dispatch_pack()
        self.advance_work(job)

    def advance_work(self, job):
        item = job.dispatch()
        if item is not None and item.query is not None:
            if self.catalog_browsing:
                self.catalog_page = 1
                self.catalog_match_count = None
                self.pageRequested.emit(self.active, item.query, 1, self.grid_limit.value())
            else:
                self.queryRequested.emit(self.active, item.query)
        if job.current is None and not job.waiting and (job.ending or not job.paused):
            if job is self.sort_job:
                self.finish_sort(job.ending or "complete")
            else:
                self.activity.finish(job, report_status=bool(job.ending))
                if job is self.group_queue:
                    self.group_queue = None
        self.activity.display()

    def update_subdirs(self):
        roots = self.sources.subdir_roots()
        if not roots:
            if self.subdirs.groups:
                self.subdirs.set_groups({})
            return
        directories = set()
        for column in (self.sources.TOTAL, self.sources.DISK):
            if column in self.sources.counts:
                directories.update(self.sources.counts[column][0])
        groups = {}
        for root in roots:
            children = {root / folder.relative_to(root).parts[0] for folder in directories if root in folder.parents}
            for child in sorted(children):
                groups.setdefault(child.name.casefold(), []).append(child)
        if groups != self.subdirs.groups:
            self.subdirs.set_groups(groups)

    def sources_changed(self):
        roots = self.sources.enabled_roots()
        directories = {}
        visible = []
        candidates = self.recycle_candidates if self.delete_job else self.grid.matches
        if self.catalog_browsing:
            candidates = self.grid.cards.items
        for item in candidates:
            directory = dirname(item["path"])
            if directory not in directories:
                directories[directory] = in_sources(Path(item["path"]), roots)
            if directories[directory]:
                visible.append(item)
        if len(visible) != len(candidates):
            if self.catalog_browsing:
                self.grid.cards.replace(visible)
            else:
                self.display_items(visible, preserve=True)
        self.update_subdirs()
        if self.scanning:
            self.scan_roots = roots
            self.indexer.request_browse(self.stop, self.scan_roots)
            self.updateDisplayRequested.emit(self.stop)
        else:
            self.restore_sources()

    def update_auto_detectors(self):
        for key, panel in self.auto_panels.items():
            self.sources.auto_detectors[key].setEnabled(panel.run_all.isEnabled())

    def load_media(self, *, refresh_roots=None):
        processors = {key for key, check in self.sources.auto_detectors.items()
                      if check.isEnabled() and check.isChecked()}
        if self.enable_faces.isChecked() and self.sources.auto_faces.isChecked():
            processors.add("faces")
        if self.labels.label_models and self.sources.auto_labels.isChecked():
            processors.add("objects")
        if self.poses.detector.count() and self.sources.auto_poses.isChecked():
            processors.add("poses")
        self.scan("Media refresh", "Loading media", processors, missing_only=True,
                  refresh_roots=refresh_roots)

    def face_detection_changed(self, enabled):
        self.sources.auto_faces.setEnabled(enabled)
        self.run_casting.setEnabled(enabled)
        if enabled:
            return
        if self.scan_job is not None and self.scan_job.auto_faces is not None:
            self.scan_job.auto_faces.stop()
        manual = self.manual.get("faces")
        if manual is not None:
            manual.stop()
            self.control_scan(manual)

    def run_faces(self, selected=(), *, retry_missing=False):
        if not self.enable_faces.isChecked():
            return
        self.applied_confidence = self.face_confidence.value()
        self.confidence_hint.hide()
        self.scan("Face detection", "Detecting faces", {"faces"}, selected=selected, retry_missing=retry_missing)

    def update_segment_models(self):
        self.indexer.segment_models = frozenset(self.labels.segment_models | {SKIN_MODEL})

    def run_censorships(self, selected=(), *, retry_missing=False):
        self.scan("Censorship detection", "Detecting censorships", {"censorships"}, selected=selected, retry_missing=retry_missing)

    def run_segments(self, selected=(), *, retry_missing=False):
        self.scan("Segment detection", "Detecting segments", {"objects"}, selected=selected, segments=True, retry_missing=retry_missing)

    def clear_skin_display(self, selected=()):
        self.latest_query = None
        panel = self.skin_tones
        if not selected:
            panel.included.clear()
            panel.excluded.clear()
        panel.set_index({})
        targets = set(selected)
        items = self.grid.cards.items
        for row, item in enumerate(items):
            if item["observations"] and (not targets or item["path"] in targets):
                items[row] = dict(item, skin_sample=None, skin_tones=(), observations=())
        self.selected()

    def run_hair(self, selected=(), *, retry_missing=False):
        self.scan("Hair Color", "Detecting hair color", {"hair"}, selected=selected, retry_missing=retry_missing)

    def run_skin_tones(self, selected=(), *, retry_missing=False):
        self.scan("Skin Tones", "Detecting skin tones", {"skin_tones"}, selected=selected, retry_missing=retry_missing)

    def run_depth(self, selected=(), *, retry_missing=False):
        self.scan("Depth detection", "Detecting depth", {"depth"}, selected=selected, retry_missing=retry_missing)

    def run_audio(self, selected=(), *, retry_missing=False):
        self.scan("Audio detection", "Detecting audio", {"audio"}, selected=selected, retry_missing=retry_missing)

    def run_overlays(self, selected=(), *, retry_missing=False):
        self.scan("Overlay detection", "Detecting overlays", {"overlays"}, selected=selected, retry_missing=retry_missing)

    def run_labels(self, selected=(), *, retry_missing=False):
        self.scan("Label detection", "Detecting labels", {"objects"}, selected=selected, retry_missing=retry_missing)

    def run_poses(self, selected=(), *, retry_missing=False):
        self.scan("Pose detection", "Detecting poses", {"poses"}, selected=selected, retry_missing=retry_missing)

    def set_processing(self, active):
        self.scanning = active
        self.gpu_action.setEnabled(not active)
        if self.settings is not None:
            self.database_action.setEnabled(not active and not self.packing)
        self.sources.stop.setEnabled(active)
        self.activity.cancel.setEnabled(active)
        self.activity.cancel.setVisible(active)
        self.sources.refresh_media.setEnabled(not active)
        self.overlays.set_processing(active)
        self.audio.manage.setEnabled(not active)

    def scan(self, task, action, processors, *, missing_only=False, selected=(), segments=False,
             refresh_roots=None, retry_missing=False):
        if "faces" in processors and not self.enable_faces.isChecked():
            processors = processors - {"faces"}
            if not processors and not missing_only:
                return
        panel = self.segments if segments else self.labels
        model = panel.detector.currentData() if "objects" in processors else None
        pose_model = self.poses.detector.currentData() if "poses" in processors else None
        if not missing_only and processors == {"hair"}:
            yolo = self.hair.yolo.run(SKIN_MODEL)
        elif not missing_only and "skin_tones" in processors:
            yolo = self.skin_tones.yolo.run(SKIN_MODEL)
        elif not missing_only and "censorships" in processors:
            yolo = self.censorships.yolo.run(self.censorships.detector.currentData())
        else:
            yolo = self.labels.yolo.run(model, pose_model)
        match_threshold = 0
        if retry_missing:
            processor, = processors
            match_threshold = {
                "audio": self.audio.threshold.value(),
                "skin_tones": self.skin_tones.threshold.value() / 100,
                "censorships": self.censorships.confidence.value() / 100,
                "overlays": 1 - self.overlays.sensitivity.value() / 250,
            }.get(processor, 0)
        request = ScanRequest(
            task, action, self.sources.enabled_roots(), self.distance.value(),
            self.frame_analysis.frame_count.value(), self.frame_analysis.frame_quality.currentText(),
            yolo, self.applied_confidence,
            self.face_threads.value(), self.sources.scan_threads.value(),
            frozenset(processors), missing_only, tuple(sorted(self.audio.labels.values())),
            self.overlays.templates() if "overlays" in processors else {},
            selected if isinstance(selected,TargetBatches) else tuple(selected), segments,
            retry_missing=retry_missing,
            match_threshold=match_threshold,
            segment_model=self.segments.detector.currentData(),
            censorship_run=self.censorships.yolo.run(self.censorships.detector.currentData()),
            label_confidence=self.labels.confidence.value() / 100,
            refresh_roots=refresh_roots,
            orientation=self.orientation.currentData(),
            kind=self.kind.currentText(),
            video_only=frozenset(self.sources.video_only),
            face_device=(self.auto_face_device if self.face_device.currentData() == "Auto"
                         else self.face_device.currentData()),
        )
        if not missing_only:
            processor = request.queue_key
            if processor in self.manual and not self.manual[processor].ending:
                self.manual[processor].append(request)
                self.activity.display()
            else:
                job = self.manual[processor] = ScanJob(request)
                self.activity.begin(job)
            self.dispatch()
            return

        if self.scanning:
            self.scan_trace(f"superseded by={task!r}")
            self.stop.set()
            self.finish_queues("Superseded")
        if self.scanning or (self.manual and request.roots != self.scan_roots):
            for job in self.manual.values():
                if job in self.activity.active:
                    self.activity.finish(job, "Superseded")
            self.manual.clear()
        job = ScanJob(request)
        self.activity.begin(job)
        self.start_scan(job)

    def dispatch(self):
        if self.scanning:
            return
        for job in self.manual.values():
            if not job.paused:
                self.start_scan(job)
                return
        self.update_pack_action()

    def start_scan(self, job):
        self.scan_moved_paths.clear()
        if self.restore_job is not None:
            self.activity.finish(self.restore_job, "Superseded")
            self.restore_job = None
        if self.regroup_job is not None:
            self.activity.finish(self.regroup_job, "Superseded")
            self.regroup_job = None
        for grouping in set(self.group_jobs.values()) | ({self.group_queue} if self.group_queue else set()):
            grouping.stop()
            if grouping in self.activity.active:
                self.activity.finish(grouping, "Superseded")
        self.group_jobs.clear()
        self.group_queue = None
        if self.sort_trace:
            self.finish_sort("superseded")
        request = self.request = job.next_request()
        self.scan_job = job
        if "skin_tones" in request.processors and not (request.missing_only or request.retry_missing) and job.paused_samples is None:
            self.clear_skin_display(request.selected)
        self.task = request.name
        self.action = request.action
        self.scan_trace = Trace(self.activity, self.task)
        job.publish_cached_view = self.active is not self.stop or self.last_query is None
        self.stop.set()
        self.stop = Event()
        job.suspended = False
        job.cancel = self.stop.set
        job.task.stage = ""
        self.indexing_started = False
        self.last_progress_trace = 0
        self.scan_phase(self.stop, "Discovering files" if request.missing_only else "Preparing samples", "")
        self.discovery_report = None
        self.discovery_started = monotonic()
        if request.missing_only:
            job.task.total = 0
        self.activity.display()
        self.queues = {}
        self.set_processing(True)
        self.activity.cancel.setText(f"Stop {self.task.lower()}")
        self.scan_counts = None
        self.scan_failures = 0
        self.scan_skips = 0
        self.load_rate = LoadRate() if request.missing_only else None
        self.cache_rate = LoadRate()
        self.dimension_rate = LoadRate()
        self.sample_rate = LoadRate()
        job.task.step_rate = ""
        self.update_pack_action()
        self.scan_roots = job.view_roots = self.sources.enabled_roots()
        self.update_subdirs()
        discovery_roots = request.roots if request.refresh_roots is None else request.refresh_roots
        models = ""
        if not request.missing_only:
            models = (f"model={log_name(request.yolo.model) if request.yolo.model else None!r} "
                      f"pose_model={log_name(request.yolo.pose_model) if request.yolo.pose_model else None!r} ")
        self.scan_trace(
            f"start sources={len(discovery_roots)} frames={request.frame_count} scan_threads={request.scan_threads} "
            f"device={request.yolo.device} processors={sorted(request.processors)} {models}"
            f"face_confidence={request.face_confidence} face_threads={request.face_threads} face_device={request.face_device} "
            f"distance={request.distance} in_memory={self.indexer.in_memory}"
        )
        self.scanRequested.emit(request, self.stop, job)

    def stop_scan(self):
        self.scan_job.stop()
        self.activity.display()
        self.control_scan(self.scan_job)

    def control_scan(self, job):
        if self.scan_job and job is self.scan_job.sample_queue:
            self.sample_rate.samples.clear()
            self.scan_job.task.step_rate = ""
            return
        if job is not self.scan_job:
            if isinstance(job, ScanJob):
                if job.ending:
                    self.activity.finish(job)
                    self.manual = {k: v for k, v in self.manual.items() if v is not job}
                self.dispatch()
            return
        self.sample_rate.samples.clear()
        job.task.step_rate = ""
        if job.ending != "Stopping":
            return
        self.sources.stop.setEnabled(False)
        self.activity.cancel.setEnabled(False)
        self.scan_trace(f"stop requested phase={'discovery' if self.scan_counts is None else 'indexing'}")
        self.activity.set_status(self.scan_job, f"Stopping {self.task.lower()}")

    def queues_started(self, stop, queues):
        if stop is self.stop:
            self.queues = queues
            if self.request.missing_only:
                for queue in queues.values():
                    queue.task.stage = "Waiting"
                    self.activity.begin(queue)

    def queue_progress(self, stop, queue, done, total, timestamp):
        if stop is not self.stop:
            return
        if queue in self.activity.active:
            if total:
                queue.task.stage = "Detecting"
            self.activity.update_task(queue, done, total)
        elif not self.request.missing_only and total:
            task = self.scan_job.task
            self.scan_phase(stop, self.action, "")
            unit = "Clips" if queue.processor == "audio" else "Samples"
            if unit == "Samples":
                self.scan_job.sample_queue = queue
            if queue.processor == "hair":
                if not (queue.paused or queue.ending or self.scan_job.paused or self.scan_job.ending):
                    task.step_rate = self.sample_rate.status(done, total, timestamp, "it/s")
            self.activity.update_task(self.scan_job, task.done, task.total, (unit, done, total))

    def queue_finished(self, stop, queue):
        if stop is self.stop and queue in self.activity.active:
            self.activity.finish(queue)

    def finish_queues(self, result):
        for queue in self.queues.values():
            if queue in self.activity.active:
                self.activity.finish(queue, result)
        self.activity.finish(self.scan_job, result)

    def no_video(self, stop, item):
        if stop is self.stop:
            self.scan_skips += 1
            self.scan_trace(f"Skipped item {item} (no video stream)", visible=True)

    def file_failed(self, stop, item, category):
        if stop is self.stop:
            self.scan_failures += 1
            self.scan_trace(f"Failed item {item} ({category})", visible=True)

    def index_started(self, stop, watch, phase):
        if stop is self.stop and self.scanning and not stop.is_set():
            self.indexing_started = True
            self.index_watch = watch
            self.scan_phase(stop, phase, "")
            self.show_index_progress()

    def finish_slow_item(self, watch, terminal=None):
        for item in tuple(watch.slow):
            outcome = watch.outcomes.get(item)
            if outcome or terminal:
                if outcome and watch.slow[item]:
                    self.scan_trace(f"item={item} resumed", visible=True)
                self.scan_trace(f"item={item} outcome={outcome or terminal}", visible=True)
                del watch.slow[item]

    def index_finished(self, stop, watch):
        if stop is self.stop and self.index_watch is watch:
            self.finish_slow_item(watch, "stopped" if stop.is_set() else None)
            self.index_watch = None
            if not stop.is_set():
                self.activity.set_status(self.scan_job, "")

    def show_index_progress(self):
        watch = self.index_watch
        if watch is None or not self.scanning or self.stop.is_set() or self.scan_job.paused:
            return
        self.finish_slow_item(watch)
        item, stage, done, size, last = watch.reading
        if item in watch.outcomes:
            return
        now = monotonic()
        idle = int(now - last)
        if now - watch.started[item] >= 5 and item not in watch.slow:
            self.scan_trace(f"item={item} slow stage={stage}", visible=True)
            watch.slow[item] = False
        text = f"Item {item} · {stage}"
        if stage in ("Demuxing video", "Hashing media", "Reading video"):
            if size < 1_000_000:
                text += f" {done:,} / {size:,} bytes"
            else:
                text += f" {done / 1e6:.1f} MB / {size / 1e6:.1f} MB"
        elif stage == "Sampling video":
            text += f" · {done} frames"
        if idle >= 5:
            text += f" · No progress for {idle // 60:02}:{idle % 60:02}"
            if not watch.slow[item]:
                self.scan_trace(f"item={item} stage={stage} no_progress_s={idle}", visible=True)
                watch.slow[item] = True
            self.scan_job.task.rate = ""
        elif watch.slow.get(item):
            self.scan_trace(f"item={item} resumed", visible=True)
            watch.slow[item] = False
        self.activity.set_status(self.scan_job, text)

    def scan_problem(self, stop, message):
        if stop is self.stop:
            self.activity.log(f"{self.task}: {message}")

    def scan_phase(self, stop, phase, context):
        if stop is self.stop and not stop.is_set():
            task = self.scan_job.task
            if task.stage != phase:
                task.stage = phase
                task.rate = ""
                self.activity.log(f"{task.name}: {phase}")
                self.activity.display()
            self.activity.set_status(self.scan_job, context)

    def scan_detail(self, stop, message):
        if stop is self.stop:
            self.scan_trace(message)

    def progress(self, stop, i, total, new, refresh_done, timestamp):
        if stop is not self.stop or not self.scanning:
            return
        if self.scan_counts is None:
            self.scan_trace(f"plan total={total} cached={i} pending={total - i}")
        elif self.scan_counts != (i, total, new) and monotonic() - self.last_progress_trace >= 5:
            self.last_progress_trace = monotonic()
            self.scan_trace(f"progress processed={i}/{total} updated={new} pending={total - i}")
        advanced = self.scan_counts is None or self.scan_counts[:2] != (i, total)
        self.scan_counts = i, total, new
        task = self.scan_job.task
        if self.request.missing_only:
            remaining = total - i
            i, total = refresh_done, refresh_done + remaining
            if remaining == 0 and any(queue.task.total > queue.task.done for queue in self.queues.values()):
                self.scan_phase(stop, "Waiting for detectors", "")
            if advanced:
                task.rate = self.load_rate.status(i, total, timestamp)
            self.activity.update_task(self.scan_job, i, total)
            return
        if task.step is None or task.step[0] == "Files":
            self.activity.update_task(self.scan_job, task.done, task.total, ("Files", i, total))

    def cache_progress(self, stop, done, total, timestamp):
        if self.indexing_started:
            return
        if stop is self.stop and self.scanning and not stop.is_set():
            self.scan_phase(stop, "Checking cached files", "")
            self.scan_job.task.rate = self.cache_rate.status(done, total, timestamp)
            self.activity.update_task(self.scan_job, done, total)

    def metadata_progress(self, stop, done, total, timestamp):
        if self.indexing_started:
            return
        if stop is self.stop and self.scanning and not stop.is_set():
            self.scan_phase(stop, "Reading dimensions", "")
            self.scan_job.task.rate = self.dimension_rate.status(done, total, timestamp)
            self.activity.update_task(self.scan_job, done, total)

    def discovery_progress(self, stop, directory, folders, files, sources_done, sources_total, reused):
        if self.indexing_started:
            return
        if stop is self.stop and not stop.is_set() and self.scanning:
            rate = files / max(.001, monotonic() - self.discovery_started)
            message = (f"Sources {sources_done}/{sources_total} · Folders {folders} · Media files {files} "
                       f"· {rate:.3g} files/s · Reused folders {reused}")
            if self.scan_counts:
                done, total, updated = self.scan_counts
                message += f" · Reused files {done - updated - self.scan_skips - self.scan_failures} · Queued {total-done} · Updated {updated}"
            self.scan_phase(stop, "Discovering files", message)
            self.activity.update_task(self.scan_job, sources_done, sources_total)
            if self.discovery_report is None or monotonic() - self.discovery_report >= 5:
                self.scan_trace(message)
                self.discovery_report = monotonic()

    def scan_released(self, stop, result="Failed"):
        if stop is not self.stop:
            return
        if self.index_watch is not None:
            self.finish_slow_item(self.index_watch, "stopped" if stop.is_set() else result.lower())
            self.index_watch = None
        job = self.scan_job
        job.cancel = None
        job.sample_queue = None
        job.task.step = None
        job.task.step_rate = ""
        if not self.request.missing_only:
            processor = self.request.queue_key
            if not job.ending and result == "Completed":
                if job.suspended:
                    job.batches.appendleft(self.request)
                else:
                    self.activity.update_task(job, job.task.done + self.request.units, job.task.total)
            if job.batches and result == "Completed":
                job.task.stage = "Waiting"
                self.activity.display()
            else:
                if self.manual.get(processor) is job:
                    del self.manual[processor]
                self.finish_queues(result)
        else:
            self.finish_queues("Stopped" if stop.is_set() else result)
        self.scan_job = None
        self.set_processing(False)
        self.update_pack_action()
        self.activity.cancel.setText("Stop")
        self.scan_trace("scan worker released")
        self.activity.set_status(job, f"{self.task} ended")
        if result == "Failed":
            self.dispatch()

    def finished(self, stop):
        if stop is not self.stop or not self.scanning:
            return
        self.scan_trace("index worker finished")
        self.finish_scan(stop)
        self.dispatch()

    def finish_scan(self, stop):
        job = self.scan_job
        task = job.task
        cleared = self.scan_job.ending == "Clearing"
        suspended = self.scan_job.suspended
        self.scan_released(stop, "Completed")
        if cleared or suspended:
            state = "cleared" if cleared else "paused"
            self.activity.set_status(job, f"{self.task} {state}")
            return
        if self.request.catalog_samples:
            queue, = self.queues.values()
            state = {"Stopping": "stopped", "Clearing": "cleared"}.get(queue.ending, "stopped" if stop.is_set() else "complete")
            message = f"{queue.task.name} {state} ({queue.offset}/{queue.total} samples processed)"
            if state == "complete" and not queue.total:
                message = f"{queue.task.name} complete (no pending samples)"
            self.activity.log(message)
            self.activity.set_status(job, message)
            return
        if self.scan_counts is None:
            if not task.dismissed:
                self.activity.progress(0, 0)
            self.scan_trace(f"stopped phase=discovery sources={len(self.scan_roots)}")
            self.activity.set_status(job, f"{self.task} stopped during discovery")
            return
        done, total, updated = self.scan_counts
        state = f"{self.task} stopped" if stop.is_set() else f"{self.task} complete"
        if self.request.missing_only and not task.total and not stop.is_set():
            self.activity.progress(1, 1, "0 / 0")
        failed = self.scan_failures
        reused = done - updated - failed - self.scan_skips
        skipped = f", {self.scan_skips} skipped" if self.scan_skips else ""
        skip_detail = f" skipped={self.scan_skips}" if self.scan_skips else ""
        failures = f", {failed} failed" if failed else ""
        failed_detail = f" failed={failed}" if failed else ""
        self.scan_trace(
            f"result={'stopped' if stop.is_set() else 'complete'} processed={done}/{total} "
            f"updated={updated} reused={reused}{failed_detail}{skip_detail} unprocessed={total - done}"
        )
        summary = f"{state} ({updated} updated, {reused} reused{failures}{skipped})"
        self.activity.log(summary)
        self.activity.set_status(job, summary)

    def loaded(
        self, stop, identities, faces, objects, colors, quality_counts, media_ids,
        audio_scores, no_identity_count, overlay_scores, request, face_count,
    ):
        if stop is not self.stop:
            return
        self.catalog_browsing = False
        if request is not None:
            if request is not self.regroup_job:
                return
            self.activity.complete(request, face_count)
            self.regroup_job = None
        if self.restore_job is not None:
            count = self.restore_count
            self.activity.complete(self.restore_job, count)
            self.restore_job = None
            message = f"Saved catalog opened ({count} reused). Click Refresh Media to scan for changes."
            self.activity.log(message)
            if not self.activity.active:
                self.activity.set_status(None, message)
        self.active = stop
        labels, segments, censorships = objects
        self.censorships.set_indexes(censorships)
        self.labels.set_indexes(labels)
        self.segments.set_indexes(segments)
        self.audio.set_scores(audio_scores)
        self.overlays.set_scores(overlay_scores)
        self.color_filters.set_index(colors)
        self.quality.counts = quality_counts
        self.quality.populate()
        self.identities, self.faces = identities, faces
        self.face_by_id = {f["id"]: f for f in faces}
        self.face_by_id[NO_IDENTITY] = dict(
            id=NO_IDENTITY, person=NO_IDENTITY, title="No Identity", count=no_identity_count,
        )
        if self.restoring:
            self.restore_catalog_anchors = False
            self.restore_anchors(media_ids)
        self.included_faces.intersection_update(self.face_by_id)
        self.excluded_faces.intersection_update(self.face_by_id)
        if self.face not in self.face_by_id:
            self.face = None
        if self.reference not in media_ids:
            self.reference = None
        self.ready = True
        self.show_cast()
        query = self.refresh(from_batch=True)
        if self.packing and self.publishing_pack and not self.pack_independent:
            self.pack_query = query

    def update_filter_tabs(self):
        for name, panel in self.filter_panels.items():
            if panel is self.casting_panel:
                continue
            active = len(panel.included) + len(panel.excluded)
            if panel is self.poses and panel.groups is not None:
                active = len(panel.groups.resolve(panel.included | panel.excluded))
            if panel is self.quality:
                active += panel.has_range()
            self.tabs.setTabText(
                self.tabs.indexOf(panel), f"{name} ({active})" if active else name
            )

    def view_retargeted(self, stop):
        if stop is self.stop:
            self.active = stop

    def display_changed(self, stop):
        if stop is self.stop:
            self.pending_display_data = True

    def request_display(self):
        if not self.ready and not self.pending_display_data:
            return
        if not self.pending_display_data and self.active is self.stop:
            self.refresh(from_batch=True)
            return
        self.pending_display_data = False
        self.indexer.request_display(self.stop)
        self.updateDisplayRequested.emit(self.stop)

    def refresh(self, *, from_batch=False):
        if self.ready:
            self.update_filter_tabs()
            self.update_preview_filters()
            if self.scanning and not from_batch:
                return
            clusters_enabled = self.enable_clusters.isChecked()
            order = self.sort.currentText()
            if not clusters_enabled and order in ("Visual clusters", DISPLAY_CLUSTERS):
                order = "Default"
            query = Query(
                self.search.text(),
                self.kind.currentText(),
                order,
                tuple(self.controls[k].value() for k in WEIGHTS),
                self.controls["Radius"].value() / 10000,
                self.controls["Min. neighbors"].value(),
                self.reference,
                tuple(self.included_faces),
                self.face,
                self.threshold.value(),
                min_duration=self.min_duration.seconds(),
                max_duration=self.max_duration.seconds(),
                min_depth=self.min_depth.value(),
                max_depth=self.max_depth.value(),
                source_roots=frozenset(self.sources.enabled_roots()) if self.min_depth.value() or self.max_depth.value() >= 0 else frozenset(),
                censorship_model=self.censorships.detector.currentData(),
                censorship_confidence=self.censorships.confidence.value() / 100,
                included_censorships=frozenset(self.censorships.included),
                excluded_censorships=frozenset(self.censorships.excluded),
                segment_model=self.segments.detector.currentData(),
                included_segments=frozenset(self.segments.included),
                excluded_segments=frozenset(self.segments.excluded),
                label_model=self.labels.detector.currentData(),
                label_confidence=self.labels.confidence.value() / 100,
                included_labels=frozenset(self.labels.included),
                excluded_labels=frozenset(self.labels.excluded),
                included_audio=self.audio.media(self.audio.included) if self.audio.included else None,
                excluded_audio=self.audio.media(self.audio.excluded),
                included_overlays=self.overlays.media(self.overlays.included) if self.overlays.included else None,
                excluded_overlays=self.overlays.media(self.overlays.excluded),
                included_depth=frozenset(self.depth.included),
                excluded_depth=frozenset(self.depth.excluded),
                depth_distance=self.depth.distance.value(),
                show_depth=self.tabs.currentWidget() is self.depth,
                included_poses=frozenset(self.poses.included),
                excluded_poses=frozenset(self.poses.excluded),
                pose_distance=self.poses.distance.value() / 100,
                show_poses=self.tabs.currentWidget() is self.poses,
                included_colors=self.color_filters.shades(self.color_filters.included),
                excluded_colors=self.color_filters.shades(self.color_filters.excluded),
                included_hair=frozenset(self.hair.included),
                excluded_hair=frozenset(self.hair.excluded),
                skin_threshold=self.skin_tones.threshold.value() / 100,
                included_skin_tones=frozenset(self.skin_tones.included),
                excluded_skin_tones=frozenset(self.skin_tones.excluded),
                build_visual=self.cluster_requested,
                show_groups=clusters_enabled and self.tabs.currentWidget() is self.groups,
                included_groups=frozenset(self.groups.included) if clusters_enabled else frozenset(),
                excluded_groups=frozenset(self.groups.excluded) if clusters_enabled else frozenset(),
                group_names=tuple(self.groups.names.items()),
                quality=self.quality.query(),
                included_subdirs=self.subdirs.paths(self.subdirs.included),
                excluded_subdirs=self.subdirs.paths(self.subdirs.excluded),
                excluded_faces=tuple(self.excluded_faces),
                has_faces=self.all_identities,
                isolated=self.isolated,
                reverse_match=self.reverse_match,
                orientation=self.orientation.currentData(),
            )
            if (from_batch and not self.packing and self.pending_grid_stop is self.active
                    and query == self.latest_query):
                # Display the pending search before requesting the newer catalog state.
                self.grid_refresh_due = True
                return self.latest_query
            self.cluster_requested = False
            self.pending_grid_stop = self.active
            self.grid_refresh_due = False
            if self.pack_query is not None:
                self.pack_query = query
            self.latest_query = query
            if self.auto_sort is not None:
                self.auto_sort.current.cancel()
                if self.auto_sort in self.activity.active:
                    self.activity.finish(self.auto_sort, "Superseded", report_status=False)
                self.auto_sort = None
            catalog_order = query.order == "Default" and query.reference is None and query.face is None
            if catalog_order and self.sort_trace:
                self.finish_sort("superseded")
            if self.sort_trace and not self.sort_job.ending and self.active is self.stop:
                query.work = WorkItem(query.order, self.closing_work, query=query)
                self.sort_job.append([query.work])
                self.advance_work(self.sort_job)
            else:
                job = WorkQueue("Sort")
                job.task.background = True
                query.work = WorkItem(query.order, self.closing_work, query=query)
                job.append([query.work])
                job.dispatch()
                self.auto_sort = job
                QTimer.singleShot(500, self, lambda: self.show_auto_sort(job))
                if self.catalog_browsing:
                    self.catalog_page = 1
                    self.catalog_match_count = None
                    self.pageRequested.emit(self.active, query, 1, self.grid_limit.value())
                else:
                    self.queryRequested.emit(self.active, query)
            return query

    def show_auto_sort(self, job):
        if job is self.auto_sort and not job.current.cancelled():
            self.activity.begin(job)


    def show_results(self, stop, query, items, group_index, groups, pose_groups, skin_summary, hair_index, depth_groups, shown_counts):
        if stop is not self.stop:
            return
        if query is not self.latest_query:
            return
        self.pending_grid_stop = None
        refresh_due = self.grid_refresh_due
        self.grid_refresh_due = False
        self.skin_tones.set_index(skin_summary)
        self.hair.set_index(hair_index)
        moved = None
        if self.packing and self.publishing_pack and query is self.pack_query:
            moved = self.publish_pack_changes()
        if depth_groups is not None and depth_groups is not self.depth.groups:
            self.depth.set_groups(depth_groups)
            self.update_filter_tabs()
        if pose_groups is not None and pose_groups is not self.poses.groups:
            self.poses.set_groups(pose_groups)
            self.update_filter_tabs()
            self.update_preview_filters()
        if group_index is not None:
            self.groups.set_groups(group_index, groups)
            self.update_filter_tabs()
        preserve = self.last_query == query
        previous = self.last_query
        anchor_filter = previous is not None and all(
            getattr(query, key) == getattr(previous, key)
            for key in ("order", "reference", "weights", "eps", "minimum")
        )
        if previous and previous.order != query.order and query.order == "Default":
            anchor_filter = True
        self.last_query = query
        self.display_items(items, preserve, moved, shown_counts, anchor_filter=anchor_filter)
        if moved is not None and self.packing:
            self.dispatch_pack()
        elif refresh_due:
            self.refresh()

    def sort_finished(self, work):
        if self.auto_sort is not None and self.auto_sort.current is work:
            self.auto_sort.complete()
            if self.auto_sort in self.activity.active:
                self.activity.finish(self.auto_sort, report_status=False)
            self.auto_sort = None
        if self.sort_trace and self.sort_job.current is work:
            self.sort_job.complete()
            self.activity.display()
            self.advance_work(self.sort_job)

    def display_items(self, items, preserve, moved=None, shown_counts=None, *, anchor_filter=False):
        if self.delete_job is not None:
            self.recycle_candidates = items
        hidden = self.delete_reserved | self.recycled_visible | self.scan_moved_paths
        if hidden:
            items = [item for item in items if item["path"] not in hidden]
            shown_counts = None
        if shown_counts is None:
            shown_counts = Counter(dirname(item["path"]) for item in items)
        self.sources.set_counts(self.sources.RESULTS, shown_counts)
        self.grid.matches = items
        self.display_page(items, preserve, moved, anchor_filter=anchor_filter,
                          page=self.pager.number.value() if preserve else 1)

    def display_page(self, items, preserve, moved=None, *, anchor_filter=False, page, full_count=None):
        hidden = self.delete_reserved | self.recycled_visible
        total = len(items) if full_count is None else full_count
        start, end = self.pager.update_range(total, page)
        if full_count is None:
            items = items[start:end]
        offset = self.grid.verticalScrollBar().value()
        anchor = None
        if not anchor_filter or self.restoring:
            self.empty_grid_anchor = None
        elif not preserve or self.empty_grid_anchor is not None:
            anchor = self.empty_grid_anchor or self.grid.visible_anchor()
            if items:
                self.empty_grid_anchor = None
            elif anchor is not None and self.empty_grid_anchor is None:
                paths, row, top = anchor
                self.empty_grid_anchor = tuple(paths), row, top
        previous = self.grid.current()
        self.count.setText(f"{start + 1:,}–{end:,} of {total:,}" if total else "0")
        self.update_pack_action()
        if preserve and anchor is None and self.grid.cards.insert_new(items):
            if previous and (
                moved is not None or previous != self.grid.current()
            ):
                self.selected()
            elif previous:
                self.labels.update_run()
                self.segments.update_run()
            return
        model = self.grid.cards
        selection_model = self.grid.selectionModel()
        selected = {model.items[row]["path"] for span in selection_model.selection()
                    for row in range(span.top(), span.bottom() + 1)}
        current_path = previous["path"] if previous else None
        if current_path in hidden and items:
            row = self.grid.currentIndex().row()
            preceding = sum(item["path"] not in hidden for item in model.items[:row])
            current_path = items[min(preceding, len(items) - 1)]["path"]
        if self.restoring:
            current_path = self.settings.value("session/path", type=str)
        range_path = self.grid.anchor.data(Qt.UserRole)["path"] if self.grid.anchor.isValid() else None
        if moved:
            current_path = moved.get(current_path, current_path)
            range_path = moved.get(range_path, range_path)
            selected = {moved.get(path, path) for path in selected}
        model.replace(items)
        self.update_pack_action()
        selection = QItemSelection()
        first = None
        range_index = QPersistentModelIndex()
        restore_selection = selected or current_path or range_path
        for i, item in enumerate(items if restore_selection else ()):
            path = item["path"]
            if path == current_path:
                selection_model.setCurrentIndex(model.index(i), QItemSelectionModel.NoUpdate)
                if self.restoring:
                    selected.add(path)
            if path == range_path:
                range_index = QPersistentModelIndex(model.index(i))
            if path in selected:
                if first is None:
                    first = i
            elif first is not None:
                selection.select(model.index(first), model.index(i - 1))
                first = None
        if first is not None:
            selection.select(model.index(first), model.index(len(items) - 1))
        selection_model.select(selection, QItemSelectionModel.ClearAndSelect)
        if range_index.isValid():
            self.grid.anchor = range_index
        self.selected()
        if self.restoring:
            self.restoring = False
            QTimer.singleShot(0, self, self.restore_positions)
        elif anchor is not None and items:
            self.grid.restore_visible_anchor(anchor)
        elif preserve:
            self.grid.verticalScrollBar().setValue(offset)
        else:
            self.grid.scrollToTop()

    def overlay_changed(self):
        self.selected()
        self.refresh()

    def selected(self):
        item = self.active_grid().current()
        transfer = self.pack_job.current if self.pack_job else None
        if item and (Path(item["path"]) in self.reserved_moves or
                     transfer and not transfer.copy and not transfer.link and Path(item["path"]) == transfer.source):
            item = None
        self.preview.display(item, self.overlays.details(item["media"]) if item else ())
        self.update_preview_filters()
        self.similar.setEnabled(bool(item))
        grid = self.active_grid()
        current = grid.current()
        grid.filename.setText(Path(current["path"]).name if current else "")
        grid.filename.setToolTip(current["path"] if current else "")

    def update_preview_filters(self):
        item = self.active_grid().current()
        if not item or self.preview.media != item["media"]:
            return

        def targets(people, poses, colors, labels, overlays, tones, hair):
            matches = {
                ("Identity", face["id"]) for face in item["faces"]
                if face["person"] in people
            }
            matches.update(("Label", key) for key in item["detections"] if key in labels)
            matches.update(("Overlay", key) for key in overlays)
            matches.update(("Hair color", s["shade"]) for s in item["hair"] if s["shade"] in hair)
            matches.update(("Skin tone", key) for key in item["skin_tones"] if not tones.isdisjoint(MATCH_OPTIONS[key]))
            matches.update(
                ("Color", key) for key in item["color_keys"]
                if key in self.color_filters.representative
                and self.color_filters.representative[key] in colors
            )
            groups = self.poses.groups
            if groups is None:
                matches.update(("Pose", key) for key in item["poses"] if key in poses)
            else:
                selected = groups.resolve(poses)
                matches.update(
                    ("Pose", key) for key in item["poses"]
                    if key in groups.by_pose and groups.by_pose[key] in selected
                )
            return matches

        self.preview.show_filters(
            targets(self.included_people, self.poses.included, self.color_filters.included,
                    self.labels.included, self.overlays.included, self.skin_tones.included, self.hair.included),
            targets(self.cast.cards.excluded, self.poses.excluded, self.color_filters.excluded,
                    self.labels.excluded, self.overlays.excluded, self.skin_tones.excluded, self.hair.excluded),
        )

    def show_cast(self):
        if self.cast_thumbnails.sort.currentText() == "Matches":
            cards = sorted(self.identities, key=lambda card: (-card["count"], card["person"]))
        else:
            cards = sorted(self.identities, key=lambda card: card["person"])
        if NO_IDENTITY in self.face_by_id:
            empty = self.face_by_id[NO_IDENTITY]
            if empty["count"] or NO_IDENTITY in self.included_faces | self.excluded_faces:
                cards = [*cards, empty]
        if self.cast.cards.items != cards:
            self.cast.cards.replace(cards)
        count = len(self.identities)
        self.casting.setText("1 identity" if count == 1 else f"{count} identities")
        self.sync_cast()

    def people_for(self, anchors):
        return {self.face_by_id[i]["person"] for i in anchors}

    def sync_cast(self):
        tab = self.tabs.indexOf(self.casting_panel)
        if self.all_identities is not None:
            selection = QItemSelection()
            cards = self.cast.cards
            cards.excluded = set()
            self.included_people = set()
            self.match.show()
            if self.all_identities:
                self.included_people = {i["person"] for i in self.identities}
                if self.identities:
                    selection.select(cards.index(0), cards.index(len(self.identities) - 1))
                self.match.setText("With faces")
            else:
                cards.excluded = {i["person"] for i in self.identities}
                self.match.setText("Without faces")
            self.cast.selectionModel().select(
                selection, QItemSelectionModel.ClearAndSelect
            )
            self.cast.viewport().update()
            self.tabs.setTabText(tab, "Casting (all)")
            self.invert_cast.setEnabled(True)
            self.clear_cast.setEnabled(True)
            self.near_face.setEnabled(False)
            self.rename.setEnabled(False)
            return
        if not self.included_faces:
            self.isolated = False
        excluded = self.people_for(self.excluded_faces)
        if self.isolated:
            excluded = {i["person"] for i in self.cast.cards.items} - self.people_for(
                self.included_faces
            )
        # When the distance slider joins opposite filters, exclusion wins.
        self.included_faces = {
            i
            for i in self.included_faces
            if self.face_by_id[i]["person"] not in excluded
        }
        if self.face is not None and self.face_by_id[self.face]["person"] in excluded:
            self.face = None
        active = {self.face} if self.face is not None else self.included_faces
        included = self.people_for(active)
        if not self.isolated and self.face is None:
            self.reverse_match = False
        if self.reverse_match:
            included, excluded = excluded, included
        self.included_people = included
        self.cast.cards.excluded = excluded
        selection = QItemSelection()
        for row_number, item in enumerate(self.cast.cards.items):
            if item["person"] in included:
                index = self.cast.cards.index(row_number)
                selection.select(index, index)
        self.cast.selectionModel().select(selection, QItemSelectionModel.ClearAndSelect)
        self.cast.viewport().update()
        total = len(included) + len(excluded)
        self.tabs.setTabText(tab, f"Casting ({total})" if total else "Casting")
        self.match.setVisible(bool(total))
        self.match.setText(
            f"Exclude similar to face #{self.face}, {len(included)} included"
            if self.face is not None and self.reverse_match
            else f"Similar to face #{self.face}, {len(excluded)} excluded"
            if self.face is not None
            else f"{len(included)} included, {len(excluded)} excluded"
        )
        self.invert_cast.setEnabled(bool(total))
        self.clear_cast.setEnabled(bool(total))
        single = len(included) == 1 and NO_IDENTITY not in included and not self.reverse_match
        self.near_face.setEnabled(single)
        self.rename.setEnabled(single)
        if single:
            self.chosen = self.face_by_id[min(active)]

    def update_pack_action(self):
        count = len(self.grid.matches) if self.grid.all_matches_selected else sum(
            span.height() for span in self.grid.selectionModel().selection())
        self.select_none.setText(f"Select none ({count})")
        self.open_selection.setEnabled(count > 0)
        grid = self.active_grid()
        self.pack_action.setEnabled(grid.selectionModel().hasSelection() and self.can_pack(
            (Path(item["path"]) for item in grid.selected_items()) if self.packing and not grid.all_matches_selected else ()
        ))

    def can_pack(self, paths):
        if self.delete_job is not None:
            return False
        if not self.packing:
            return True
        return (not self.pack_job.ending and not self.publishing_pack
                and (not (self.reserved_moves or self.pack_job.reservations) or not self.pack_conflict(paths)))

    def pack_conflict(self, paths):
        if isinstance(paths, PackSelection):
            return (any(paths.contains(path) for path in self.reserved_moves) or
                    any(paths.overlaps(other) for other in self.pack_job.reservations))
        return any(path in self.reserved_moves or any(s.contains(path) for s in self.pack_job.reservations)
                   for path in paths)

    def show_updates(self):
        if self.update_dialog is None:
            self.update_dialog = UpdateDialog(self)
            self.update_dialog.finished.connect(self.update_dialog.deleteLater)
            self.update_dialog.finished.connect(self.update_closed)
        self.update_dialog.open()

    def update_closed(self):
        self.update_dialog = None

    def install_gpu(self):
        dialog = GpuDialog(self)
        dialog.finished.connect(dialog.deleteLater)
        dialog.open()

    def install_explorer(self):
        title = "Install in File Explorer"
        answer = QMessageBox.question(
            self,
            title,
            "Add “Open in FootageFinder” to the right-click menus for folders, "
            "folder backgrounds and drives for your Windows account?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            trace = Trace(self.activity, "File Explorer install")
            trace("start menu='Open in FootageFinder' hive=HKEY_CURRENT_USER")
            commands = explorer.install()
            for key in commands:
                trace(f"registered key={key}")
            trace(f"registered_commands={len(commands)} shell_notified=True")
            QMessageBox.information(
                self, title, "Installed. On Windows 11, look under Show more options."
            )

    def apply_power_preference(self):
        disabled = self.preference(power.PREFERENCE,True)
        mode = power.execution_policy(disabled)
        self.activity.log(f"Disable Windows power saving: {disabled}. Process execution-speed throttling: {mode}.")

    def show_application_settings(self):
        ApplicationSettings(self).open()

    def show_pack_settings(self):
        dialog = PackSettingsDialog(self.settings, self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()

    def set_packing(self, active):
        self.packing = active
        if self.settings is not None:
            self.database_action.setEnabled(not active and not self.scanning)

    def show_pack_dialog(self, folder_name="", paths=None, action=None):
        if paths is None:
            grid = self.active_grid()
            if grid.all_matches_selected and isinstance(grid.matches,(CatalogMatches,ResultSnapshot,SavedSelection)):
                self.preparePackSelection.emit(grid.matches,folder_name,action)
                return
            paths = [Path(item["path"]) for item in grid.selected_items()]
        if not paths or not self.can_pack(paths):
            return
        dialog = PackToFolderDialog(self, paths, self.scan_roots)
        if folder_name:
            dialog.folder_name.setText(folder_name)
            dialog.folder_name.selectAll()
        if action == COPY:
            dialog.copy_mode.setChecked(True)
        if action == LINK:
            dialog.copy_mode.setText("Create Windows shortcuts")
            dialog.copy_mode.setChecked(True)
            dialog.copy_mode.setEnabled(False)
        dialog.setAttribute(Qt.WA_DeleteOnClose)

        def start():
            if not self.can_pack(paths):
                return
            name = dialog.folder_name.text()
            operation = COPY if dialog.copy_mode.isChecked() else MOVE
            if action == LINK:
                operation = LINK
            elif action is not None and operation == MOVE:
                operation = choose_transfer(self, len(paths), [root / name for root in dialog.groups])
                if not operation:
                    return
            if isinstance(paths,PackSelection):
                self.enqueue_pack(paths.transfers(name,operation == COPY,operation == LINK,action is not None),
                                  dialog.trace.id,paths,operation)
                return
            items = pack_files(dialog.groups, name, operation == COPY,
                               link=operation == LINK, merge=action is not None)
            self.enqueue_pack(items, dialog.trace.id)

        dialog.accepted.connect(start)
        dialog.open()

    def enqueue_pack(self, items, find_id, selection=None, operation=None):
        if not self.packing:
            self.pack_job = TransferQueue()
            self.activity.begin(self.pack_job)
            self.pack_trace = Trace(self.activity, "Pack to Folder")
            self.set_packing(True)
            self.publishing_pack = False
            self.pack_independent = self.scanning
            self.moved = {}
            self.pack_skipped = 0
            self.pack_actions = set()
            self.pack_cancelled = False
        if selection is None:
            self.pack_actions.add("Linked" if items[0].link else "Copied" if items[0].copy else "Moved")
            self.reserved_moves.update(item.source for item in items if not item.copy and not item.link)
            self.pack_job.append(items)
            count = len(items)
        else:
            self.pack_actions.add({COPY:"Copied",MOVE:"Moved",LINK:"Linked"}[operation])
            if operation == MOVE:
                self.pack_job.reservations.append(selection)
            count = len(selection)
            self.pack_job.append_stream(items,count)
        self.pack_trace(f"queued find_id={find_id} files={count} total={self.pack_job.task.total}")
        self.activity.display()
        self.dispatch_pack()

    def control_pack(self, job):
        if job is self.pack_job:
            self.dispatch_pack()

    def dispatch_pack(self):
        self.update_pack_action()
        job = self.pack_job
        if job.current or self.publishing_pack:
            return
        job.fill()
        if not job.waiting:
            self.finish_pack()
            self.selected()
            return
        if job.paused:
            return
        item = job.take()
        action = "Linking" if item.link else "Copying" if item.copy else "Moving"
        target = item.target
        job.task.step = (f"{action} {item.source.name}", 0, 0)
        self.activity.display()
        self.activity.set_status(job, f"{action} {item.source} to {target}")
        if not item.copy and not item.link and self.preview.source and Path(self.preview.source[0]) == item.source:
            self.preview.display(None)
        self.packRequested.emit(item, self.folder_merge.ask_pack, self.preview.image.pool)

    def pack_finished(self, outcome, media_id):
        job = self.pack_job
        item = job.current
        target = item.target
        if outcome == "cancel":
            self.pack_cancelled = True
            job.waiting.clear()
            job.batches.clear()
            job.current = None
            job.task.step = None
        else:
            if outcome == "Moved":
                self.moved[str(item.source)] = str(target)
            if outcome == "skip":
                self.pack_skipped += 1
            job.complete()
        reference = f" media_id={media_id}" if media_id is not None else ""
        self.pack_trace(f"file={job.task.done}/{job.task.total} {outcome} source={item.source.name} "
                        f"folder={item.destination.name} target={target.name}{reference}")
        self.activity.display()
        job.fill()
        if item.last_in_batch or not job.waiting or job.paused:
            self.publishing_pack = True
            self.update_pack_action()
            self.pack_independent |= self.scanning
            self.publishPack.emit(self.pack_independent)
        else:
            self.dispatch_pack()

    def pack_scan_published(self):
        self.scan_moved_paths.update(self.moved)
        self.publish_pack_changes()
        if self.packing:
            self.dispatch_pack()

    def publish_pack_changes(self):
        moved = self.moved
        for grid in self.media_tabs.selections():
            if isinstance(grid.matches, SavedSelection):
                grid.matches = grid.matches.edit(moved=moved)
                self.display_saved_page(grid, grid.pager.number.value())
            elif not moved.keys().isdisjoint(grid.paths):
                grid.paths = [moved.get(path, path) for path in grid.paths]
                grid.matches = [
                    dict(item, path=moved[item["path"]], title=Path(moved[item["path"]]).name)
                    if item["path"] in moved else item for item in grid.matches
                ]
                self.display_saved_page(grid, grid.pager.number.value())
        self.moved = {}
        self.pack_query = None
        self.publishing_pack = False
        if not self.pack_job.waiting:
            self.finish_pack()
        return moved

    def finish_pack(self):
        job = self.pack_job
        done, total = job.task.done, job.task.total
        transferred = done - self.pack_skipped
        verb = next(iter(self.pack_actions)) if len(self.pack_actions) == 1 else "Transferred"
        outcome = "Cancelled" if self.pack_cancelled else "Completed"
        if job.ending:
            outcome = "Stopped" if job.ending == "Stopping" else "Cleared"
        self.activity.finish(job, outcome)
        self.pack_job = None
        self.reserved_moves.clear()
        self.set_packing(False)
        self.update_pack_action()
        self.update_subdirs()
        state = "" if outcome == "Completed" else f"{outcome}. "
        result = "complete" if outcome == "Completed" else outcome.lower()
        self.pack_trace(
            f"result={result} action={verb} transferred={transferred}/{total} "
            f"skipped={self.pack_skipped} unprocessed={total - done}"
        )
        self.activity.set_status(job,
            f"{state}{verb} {transferred} of {total} files ({self.pack_skipped} skipped)"
        )

    def media_menu(self, position):
        grid = self.active_grid()
        index = grid.indexAt(position)
        if not index.isValid():
            return
        selection = grid.selectionModel()
        previous = grid.context_selection
        cluster = index.data(Qt.UserRole).get("cluster_key") if grid.cluster_borders else None
        if cluster is not None and previous is None:
            previous = set(grid.cards.paths(selection.selectedIndexes()))
        grid.context_selection = None
        if not selection.isSelected(index):
            grid.all_matches_selected = False
            selection.setCurrentIndex(index, QItemSelectionModel.ClearAndSelect)
        indexes = selection.selectedIndexes()
        matches = grid.matches if grid.all_matches_selected else [index.data(Qt.UserRole) for index in sorted(indexes, key=lambda index: index.row())]

        def paths():
            return (item["path"] for item in matches)

        def detect_targets():
            return TargetBatches(matches) if isinstance(matches, (CatalogMatches, ResultSnapshot, SavedSelection)) else list(paths())

        title = "Delete Files" if len(matches) == 1 else f"Delete Files ({len(matches)})"
        menu = QMenu(grid)
        if grid is not self.grid:
            menu.addAction("Remove from this tab",lambda: self.remove_from_selection(grid,matches))
        menu.addAction(title, lambda: self.delete_files(matches if isinstance(matches, (CatalogMatches, ResultSnapshot, SavedSelection)) else paths())).setEnabled(not self.packing)
        menu.addAction("Copy files", grid.copy_files)
        menu.addAction("Copy file paths", lambda: QApplication.clipboard().setText("\n".join(paths())))
        destinations = [tab for tab in self.media_tabs.selections() if tab is not grid]
        for label, move in (("Copy to…", False), ("Move to…", True)):
            if move and grid is self.grid:
                continue
            submenu = menu.addMenu(label)
            for tab in destinations:
                name = self.media_tabs.tabText(self.media_tabs.indexOf(tab))
                submenu.addAction(name.replace("&", "&&"), partial(self.transfer_selection, grid, tab, matches, move))
            submenu.setEnabled(bool(destinations))
        menu.addAction(self.pack_action)
        if cluster is not None:
            self.add_cluster_menu(menu, cluster, previous)
        self.add_grid_filters(menu, (grid.cards.items[i.row()] for i in indexes))
        detect = QMenu("Detect…", menu)
        if self.enable_faces.isChecked():
            detect.addAction("Faces", lambda: self.run_faces(detect_targets()))
        if self.labels.detector.count():
            detect.addAction("Labels", lambda: self.scan(
                "Label detection", "Detecting labels", {"objects"}, selected=detect_targets()
            ))
        if self.segments.detector.count():
            detect.addAction("Segments", lambda: self.run_segments(detect_targets()))
        if self.hair.detector.count():
            detect.addAction("Hair Colors", lambda: self.run_hair(detect_targets()))
        if self.skin_tones.detector.count():
            detect.addAction("Skin Tones", lambda: self.run_skin_tones(detect_targets()))
        if self.censorships.detector.count():
            detect.addAction("Censorships", lambda: self.run_censorships(detect_targets()))
        if self.poses.detector.count():
            detect.addAction("Poses", lambda: self.scan(
                "Pose detection", "Detecting poses", {"poses"}, selected=detect_targets()
            ))
        if not detect.isEmpty():
            menu.addMenu(detect)
        path = str(Path(index.data(Qt.UserRole)["path"]).absolute())
        menu.addAction(
            "Reveal in File Explorer", lambda: Popen(["explorer.exe", "/select,", path])
        )
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(grid.viewport().mapToGlobal(position))

    def add_cluster_menu(self, menu, cluster, previous):
        grid = self.active_grid()
        cards = grid.cards
        paths = [Path(item["path"]) for item in cards.items if item.get("cluster_key") == cluster]
        members = set(paths)

        def select(paths):
            selection = QItemSelection()
            first = None
            for row, item in enumerate(cards.items):
                if Path(item["path"]) in paths:
                    if first is None:
                        first = row
                elif first is not None:
                    selection.select(cards.index(first), cards.index(row - 1))
                    first = None
            if first is not None:
                selection.select(cards.index(first), cards.index(len(cards.items) - 1))
            grid.selectionModel().select(selection, QItemSelectionModel.ClearAndSelect)

        submenu = menu.addMenu("Cluster")
        submenu.addAction("Select", lambda: select(members))
        submenu.addAction("Add to selection", lambda: select(previous | members))
        submenu.addAction("Remove from selection", lambda: select(previous - members))
        submenu.addAction("Include", lambda: self.groups.set_filters([cluster], False))
        submenu.addAction("Exclude", lambda: self.groups.set_filters([cluster], True))
        submenu.addAction("Copy files", lambda: grid.copy_paths(paths))
        submenu.addAction("Copy file paths", lambda: QApplication.clipboard().setText("\n".join(map(str, paths))))
        submenu.addAction("Pack to Folder…", lambda: self.show_pack_dialog(paths=paths)).setEnabled(self.can_pack(paths))

    def grid_filter_values(self, item):
        for sample in item["hair"]:
            key = self.hair.representative.get(sample["shade"], sample["shade"])
            yield "Hair color", self.hair, key, self.hair.shade_name(key)
        for match in item["skin_tones"]:
            category, tone, undertone = MATCH_OPTIONS[match]
            tone = self.skin_tones.representative.get(tone, tone)
            for field, key in (("Skin tone category", category), ("Skin tone", tone), ("Undertone", undertone)):
                yield field, self.skin_tones, key, key
        for face in item["faces"]:
            yield "Identity", self.casting_panel, face["person"], face["title"]
        for key in item["detections"]:
            yield "Label", self.labels, key, key
        for key in item["segments"].get(self.segments.detector.currentData(), ()):
            if not self.segments.ignore.isChecked() or not self.segments.ignored(key):
                yield "Segment", self.segments, key, self.segments.search_text(key)
        for key in self.color_filters.group_keys(item["color_keys"]):
            yield "Color", self.color_filters, key, key
        groups = self.poses.groups
        for key, pose in item["poses"].items():
            name = f"{Path(item['path']).name} · Pose {pose['number']} · {pose['seconds']:g} s"
            if groups is None:
                yield "Pose", self.poses, key, name
            elif key in groups.by_pose:
                yield "Pose", self.poses, groups.by_pose[key], name
        media = item["media"]
        if item["depth_profile"] is not None:
            key = str(media)
            rep = self.depth.by_media.get(key, key)
            yield "Depth", self.depth, rep, Path(item["path"]).name
        for key, matches in self.audio.matches.items():
            if media in matches:
                yield "Audio", self.audio, key, key
        for key in self.overlays.best.get(media, ()):
            if media in self.overlays.matches[key]:
                yield "Overlay", self.overlays, key, self.overlays.names[key]
        for key, score in item["censorships"].get(self.censorships.detector.currentData(), {}).items():
            if score >= self.censorships.confidence.value() / 100:
                yield "Censorship", self.censorships, key, key

    def add_grid_filters(self, menu, items):
        fields = defaultdict(dict)
        for item in items:
            for field, panel, key, title in self.grid_filter_values(item):
                fields[field, panel][key] = title
        if not fields:
            return
        for action, exclude in (("Include", False), ("Exclude", True)):
            submenu = menu.addMenu(action)
            for (field, panel), values in sorted(fields.items(), key=lambda pair: pair[0][0]):
                apply = partial(self.apply_grid_filter, panel, exclude)
                if len(values) == 1:
                    submenu.addAction(field, partial(apply, tuple(values)))
                else:
                    choices = submenu.addMenu(field)
                    choices.addAction("All", partial(apply, tuple(values)))
                    choices.aboutToShow.connect(partial(self.populate_grid_choices, choices, values, apply))

    @staticmethod
    def populate_grid_choices(menu, values, apply):
        if len(menu.actions()) == 1:
            menu.addSeparator()
            for key, title in sorted(values.items(), key=lambda pair: pair[1].casefold()):
                menu.addAction(title.replace("&", "&&"), partial(apply, (key,)))

    def apply_grid_filter(self, panel, exclude, keys):
        if panel is self.casting_panel:
            people = set(keys)
            self.set_identity_filters([i for i in self.identities if i["person"] in people], exclude)
        else:
            panel.set_filters(keys, exclude)

    def delete_files(self, paths):
        if self.delete_job is not None and self.delete_job.ending:
            return
        reserved = self.delete_reserved if self.delete_job is not None else set()
        paged = isinstance(paths,(CatalogMatches,ResultSnapshot,SavedSelection))
        if not paged:
            paths = [p for p in dict.fromkeys(paths) if p not in reserved and p not in self.recycled_visible]
        if not paths:
            return
        target = paths[0] if not paged and len(paths) == 1 else f"{len(paths)} selected files"
        answer = QMessageBox.question(
            self,
            "Delete Files",
            f"Move {target} to the Recycle Bin?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            if self.delete_job is None:
                self.delete_job = DeleteQueue()
                self.recycle_candidates = list(self.grid.cards.items if self.catalog_browsing else self.grid.matches)
                self.delete_changes = []
                self.delete_trace = Trace(self.activity, "Recycle Bin")
                self.activity.begin(self.delete_job)
            if paged:
                self.delete_job.add_matches(paths)
            else:
                self.delete_reserved.update(paths)
                self.delete_job.add_paths(paths)
            self.delete_job.fill()
            self.delete_reserved.update(self.delete_job.waiting)
            self.display_recycle_candidates()
            self.delete_trace(f"queued files={len(paths)} total={self.delete_job.task.total}")
            self.control_delete(self.delete_job)

    def display_recycle_candidates(self):
        if self.catalog_browsing:
            hidden = self.delete_reserved | self.recycled_visible
            self.grid.cards.replace([row for row in self.recycle_candidates if row["path"] not in hidden])
        else:
            self.display_items(self.recycle_candidates, preserve=True)

    def control_delete(self, job):
        if job is not self.delete_job:
            return
        if job.ending:
            self.delete_reserved.intersection_update((job.current,))
            self.display_recycle_candidates()
        self.activity.display()
        if job.current is not None:
            return
        job.fill()
        self.delete_reserved.update(job.waiting)
        if self.delete_changes and (job.paused or not job.waiting or len(self.delete_changes) >= 32):
            self.publishDeletes.emit(self.delete_changes)
            self.delete_changes = []
        if not job.waiting:
            self.activity.finish(job, "Failed" if job.ending == "Failed" else "Completed")
            if job.task.done:
                self.deleted(self.delete_trace, job.task.done, self.delete_remaining)
            job.seen.close()
            self.delete_job = None
            self.delete_reserved.clear()
            self.recycle_candidates = []
        elif not job.paused:
            path = job.take()
            job.task.stage = Path(path).name
            self.activity.display()
            self.deleteRequested.emit(path, self.preview.image.pool)

    def recycle_failed(self, path):
        job = self.delete_job
        self.delete_trace(f"failed {Path(path).name}")
        job.current = None
        job.waiting.clear()
        job.ending = "Failed"
        self.control_delete(job)

    def recycle_published(self, paths):
        removed = set(paths)
        if self.delete_job is not None:
            self.recycle_candidates = [item for item in self.recycle_candidates if item["path"] not in removed]
        for grid in self.media_tabs.selections():
            if isinstance(grid.matches, SavedSelection):
                grid.matches = grid.matches.edit(removed)
                grid.paths["count"] = len(grid.matches)
                self.display_saved_page(grid, grid.pager.number.value())
            elif not removed.isdisjoint(grid.paths):
                grid.paths = [path for path in grid.paths if path not in removed]
                grid.matches = [item for item in grid.matches if item["path"] not in removed]
                self.display_saved_page(grid, grid.pager.number.value())
        self.delete_reserved.difference_update(removed)
        self.recycled_visible.difference_update(removed)

    def delete_finished(self, path, remaining, media_id):
        self.recycled_visible.add(path)
        self.delete_changes.append(path)
        self.delete_remaining = remaining
        self.delete_job.complete()
        reference = f" media_id={media_id}" if media_id is not None else ""
        self.delete_trace(f"recycled {Path(path).name}{reference}")
        self.control_delete(self.delete_job)

    def deleted(self, trace, count, total):
        trace(f"recycled={count} remaining={total}")
        self.activity.log(f"{count} moved to Recycle Bin ({total} remaining)")

    def filter_from_preview(self, kind, key, action):
        if kind == "Identity":
            if action == "Isolate":
                self.isolate_identity(key)
            else:
                self.focus_filter_tab(self.casting_panel)
                self.set_identity_filter(self.face_by_id[key], action == "Exclude")
            return

        panel = {
            "Color": self.color_filters, "Label": self.labels,
            "Pose": self.poses, "Overlay": self.overlays, "Skin tone": self.skin_tones, "Hair color": self.hair,
        }[kind]
        if panel is self.skin_tones:
            key = MATCH_OPTIONS[key][1]
        if panel is self.color_filters:
            key = panel.representative[key]
        if action == "Isolate":
            panel.included.clear()
            panel.excluded.clear()
        if panel is not self.poses:
            panel.search.clear()
        self.focus_filter_tab(panel)
        panel.set_filter(key, action == "Exclude")

    def casting_menu(self, position):
        index = self.cast.indexAt(position)
        if not index.isValid():
            return
        self.identity_menu(
            index.data(Qt.UserRole)["id"], self.cast.viewport().mapToGlobal(position)
        )

    def identity_menu(self, face_id, global_position):
        menu = QMenu(self)
        menu.addAction("Isolate to Identity", lambda: self.isolate_identity(face_id))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(global_position)

    def isolate_identity(self, face_id):
        self.focus_filter_tab(self.casting_panel)
        self.face = self.all_identities = None
        self.reverse_match = False
        self.isolated = True
        self.included_faces = {face_id}
        self.excluded_faces.clear()
        self.apply_cast()
        self.cast.scrollTo(self.cast.selectedIndexes()[0])

    def expand_match(self):
        if self.isolated:
            selected = self.people_for(self.included_faces)
            self.excluded_faces = {
                i["id"] for i in self.cast.cards.items if i["person"] not in selected
            }
            self.isolated = False
        if self.reverse_match:
            if self.face is not None:
                self.included_faces.add(self.face)
                self.face = None
            self.included_faces, self.excluded_faces = (
                self.excluded_faces,
                self.included_faces,
            )
            self.reverse_match = False

    def select_person(self, index):
        self.set_identity_filter(index.data(Qt.UserRole), False, toggle=True)

    def toggle_exclusion(self, item):
        self.set_identity_filter(item, True, toggle=True)

    def set_identity_filter(self, item, exclude, *, toggle=False):
        self.set_identity_filters([item], exclude, toggle=toggle)

    def set_identity_filters(self, items, exclude, *, toggle=False):
        self.expand_match()
        if self.all_identities is not None:
            anchors = (
                self.included_faces if self.all_identities else self.excluded_faces
            )
            anchors.update(identity["id"] for identity in self.identities)
            self.all_identities = None
        if not exclude:
            self.face = None
        target = self.excluded_faces if exclude else self.included_faces
        selected = self.people_for(target) if toggle else set()
        people = {item["person"] for item in items}
        for anchors in (self.included_faces, self.excluded_faces):
            anchors.difference_update(
                {i for i in anchors if self.face_by_id[i]["person"] in people}
            )
        target.update(item["id"] for item in items if item["person"] not in selected)
        self.apply_cast()

    def apply_cast(self):
        self.sync_cast()
        self.refresh()

    def filter_controls(self):
        yield self.subdirs
        for panel in self.filter_panels.values():
            if panel is not self.casting_panel:
                yield panel

    def clear_all_filters(self, *, defaults=False):
        # Publish one query after the widgets and their filter sets agree.
        with ExitStack() as stack:
            for widget in (self.search, self.min_depth, self.max_depth, self.min_duration, self.max_duration, self.kind, self.orientation, self.invert_all,
                           self.threshold, *self.controls.values(), *self.filter_controls()):
                stack.enter_context(QSignalBlocker(widget))
            self.timer.stop()
            self.search.clear()
            self.min_duration.clear()
            self.max_duration.clear()
            self.min_depth.setValue(0)
            self.max_depth.setValue(-1)
            self.kind.setCurrentIndex(0)
            self.orientation.setCurrentIndex(0)
            self.invert_all.setChecked(False)
            for panel in self.filter_controls():
                panel.clear_filters()
            if defaults:
                self.restore_filter_defaults()
        self.clear_face()

    def reset_filters(self):
        self.clear_all_filters(defaults=True)

    def restore_filter_defaults(self):
        self.reference = None
        self.suspended_cluster_order = None
        self.sort.setCurrentText("Default")
        self.threshold.setValue(0.35)
        self.distance.setValue(DEFAULT_DISTANCE)
        self.audio.threshold.setValue(0.5)
        self.overlays.sensitivity.setValue(35)
        self.censorships.confidence.setValue(35)
        self.labels.confidence.setValue(35)
        self.depth.distance.setValue(DEFAULT_DEPTH_DISTANCE)
        self.poses.distance.setValue(12)
        self.poses.timer.stop()
        self.color_filters.distance.setValue(12)
        self.hair.distance.setValue(0)
        self.skin_tones.distance.setValue(0)
        self.segments.ignore.setChecked(True)
        self.skin_tones.threshold.setValue(0)
        for name, value in {"Radius": 2500, "Min. neighbors": 3, **WEIGHTS}.items():
            self.controls[name].setValue(value)
        self.radius_value.setText("0.2500")
        for panel in self.filter_panels.values():
            if isinstance(panel, FilterPanel):
                panel.search.clear()

    def invert_filters(self):
        with ExitStack() as stack:
            for panel in self.filter_controls():
                stack.enter_context(QSignalBlocker(panel))
                panel.swap()
        self.invert_faces()

    def invert_faces(self):
        if self.all_identities is not None:
            self.filter_all(not self.all_identities)
            return
        if self.isolated or self.face is not None:
            self.reverse_match = not self.reverse_match
            self.apply_cast()
            return
        self.included_faces, self.excluded_faces = (
            self.excluded_faces,
            self.included_faces,
        )
        self.apply_cast()

    def find_face(self):
        self.isolated = False
        self.reference = None
        self.included_faces.clear()
        self.face = self.chosen["id"]
        self.sort.setCurrentText("Name")
        self.apply_cast()

    def filter_all(self, include):
        self.reverse_match = False
        self.isolated = False
        self.all_identities = include
        self.face = None
        self.included_faces.clear()
        self.excluded_faces.clear()
        self.apply_cast()

    def clear_face(self):
        self.filter_all(None)

    def name_person(self):
        item = self.chosen
        name, ok = QInputDialog.getText(
            self, "Casting", f"Name ID {item['person']}", text=item["title"]
        )
        if ok:
            self.nameRequested.emit(
                [f["id"] for f in self.faces if f["person"] == item["person"]], name
            )

    def nearest(self):
        self.reference = self.active_grid().current()["media"]
        self.refresh()

    def change_order(self):
        self.cluster_requested = self.sort.currentText() in ("Visual clusters", DISPLAY_CLUSTERS)
        self.reference = None
        self.suspended_cluster_order = None
        if self.sort.currentText() == "Default":
            self.refresh(from_batch=self.scanning)
            return
        if self.scanning:
            return
        if self.sort_trace and self.sort_job.ending:
            self.finish_sort(self.sort_job.ending)
        if not self.sort_trace and (self.ready or self.scanning):
            self.sort_job = WorkQueue("Sort")
            self.activity.begin(self.sort_job)
            self.sort_trace = Trace(self.activity, "Sort")
            self.sort_trace("start")
            self.sort.setCursor(Qt.BusyCursor)
            self.grid.viewport().setCursor(Qt.BusyCursor)
            if len(self.activity.active) == 1:
                self.activity.set_status(self.sort_job, "Sorting")
        self.refresh()

    def finish_sort(self, result):
        if result == "superseded":
            self.sort_job.stop()
        self.activity.finish(self.sort_job, result)
        self.sort_trace(f"result={result}")
        self.sort_trace = None
        self.sort.unsetCursor()
        self.grid.viewport().unsetCursor()
        if not self.activity.active and result == "complete":
            self.activity.set_status(self.sort_job, "Sort complete")

    def cluster(self):
        self.sort.setCurrentText("Visual clusters")
        self.change_order()

    def restore_order(self):
        self.sort.setCurrentText("Name")
        self.change_order()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and self.isMinimized():
            QTimer.singleShot(0, self, self.minimize_to_tray)

    def minimize_to_tray(self):
        if (
            self.tray_action.isChecked()
            and self.isVisible()
            and self.isMinimized()
            and QSystemTrayIcon.isSystemTrayAvailable()
        ):
            self.tray.show()
            self.hide()

    def tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.restore_from_tray()

    def restore_from_tray(self):
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()
        self.tray.hide()

    def quit_from_tray(self):
        if self.close():
            QApplication.quit()

    def closeEvent(self, event):
        gpu = self.findChild(GpuDialog)
        if gpu is not None and gpu.busy():
            event.ignore()
            return
        for panel in (self.labels, self.censorships):
            if panel.manager is not None and panel.manager.busy():
                panel.manage_models()
                event.ignore()
                return
        if self.packing or self.delete_job is not None or (
            self.update_dialog is not None and self.update_dialog.future is not None
        ):
            event.ignore()
            return
        self.tray.hide()
        if self.update_dialog is not None:
            self.update_dialog.close()
        self.closing_work.set()
        for job in list(self.activity.active):
            if isinstance(job, WorkQueue):
                job.stop()
        self.manual.clear()
        self.stop.set()
        # Ignore results already queued for delivery before the workers shut down.
        self.stop = Event()
        self.preview.display(None)
        self.preview.image.pool.waitForDone()
        self.closing.emit()
        for thread in self.threads[2:]:
            thread.quit()
        for thread in self.threads:
            thread.wait()
        if self.settings is not None:
            self.save_profile()
        self.overlays.release_packs()
        super().closeEvent(event)

    def save_models(self):
        self.settings.setValue("yolo/device", self.labels.yolo.device.currentData())
        self.settings.setValue("yolo/threads", self.labels.yolo.threads.value())
        self.settings.setValue("poses/customModels", sorted(self.labels.pose_models - POSE_MODELS))
        self.settings.setValue("audio/threshold", self.audio.threshold.value())
        self.settings.setValue("overlays/sensitivity", self.overlays.sensitivity.value())
        self.settings.setValue("poses/model", self.poses.detector.currentData())
        self.settings.setValue("depth/distance", self.depth.distance.value())
        self.settings.setValue("poses/distance", self.poses.distance.value())
        self.settings.setValue("labels/enabled", self.labels.enabled)
        self.settings.setValue("segments/models", sorted(self.labels.segment_models))
        self.settings.setValue("skin/threshold", self.skin_tones.threshold.value())
        self.settings.setValue("skin/distance", self.skin_tones.distance.value())
        self.settings.setValue("hair/distance", self.hair.distance.value())
        self.settings.setValue("segments/ignore", self.segments.ignore.isChecked())
        self.settings.setValue("censorships/confidence", self.censorships.confidence.value())
        self.settings.setValue("censorships/enabled", self.censorships.enabled)
        self.settings.setValue("censorships/device", self.censorships.yolo.device.currentData())
        self.settings.setValue("censorships/threads", self.censorships.yolo.threads.value())
        for group, panel in (("labels", self.labels), ("segments", self.segments),
                             ("censorships", self.censorships)):
            self.settings.setValue(f"{group}/detector", panel.detector.currentData())
            for name, (included, excluded) in panel.filters.items():
                if name is not None:
                    prefix = f"{group}/filters/{name}"
                    self.settings.setValue(f"{prefix}/included", sorted(included))
                    self.settings.setValue(f"{prefix}/excluded", sorted(excluded))

    def save_scan_threads(self, value):
        self.settings.setValue("scanThreads", value)
        self.settings.sync()

    def save_frame_preferences(self):
        self.settings.setValue("framesPerVideo", self.frame_analysis.frame_count.value())
        self.settings.setValue("frameQuality", self.frame_analysis.frame_quality.currentText())

    def save_profile(self):
        self.settings.setValue("media/selectionTabs", self.media_tabs.serialize())
        self.settings.setValue("minimizeToTray", self.tray_action.isChecked())
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("dockState", self.saveState())
        self.settings.setValue("preview/split", self.preview.split.saveState())
        self.settings.setValue("media/split", self.split.saveState())
        self.settings.setValue("folders", self.sources.folders())
        self.settings.setValue("sources/split", self.sources.split.saveState())
        self.settings.setValue("sources/header", self.sources.roots.header().saveState())
        self.settings.setValue("sources/headerWithTotals", True)
        self.settings.setValue("sources/headerWithDisk", True)
        self.settings.setValue("sources/headerWithImages", True)
        self.settings.setValue(
            "sources/subdirs", self.sources.folders_with_state(SourceFolders.SUBDIRS, Qt.Checked),
        )
        self.settings.setValue(
            "nonRecursiveFolders",
            self.sources.folders_with_state(SourceFolders.RECURSIVE, Qt.Unchecked),
        )
        self.settings.setValue(
            "disabledFolders", self.sources.folders_with_state(SourceFolders.ENABLED, Qt.Unchecked),
        )
        self.settings.setValue("clusters/enabled", self.enable_clusters.isChecked())
        self.settings.setValue("sort", self.suspended_cluster_order or self.sort.currentText())
        self.settings.setValue("media/display", self.display.currentText())
        self.settings.setValue("interaction/select_mode", self.select_mode.isChecked())
        self.settings.setValue("media/clusterBorders", self.cluster_borders.isChecked())
        self.settings.setValue("cosine", self.threshold.value())
        self.settings.setValue("casting/faceThreads", self.face_threads.value())
        self.settings.setValue("casting/device", self.face_device.currentData())
        self.settings.setValue("casting/faceConfidence", self.face_confidence.value())
        self.settings.setValue("faceDistance", self.distance.value())
        self.save_frame_preferences()
        self.settings.setValue("casting/enableFaces", self.enable_faces.isChecked())
        self.settings.setValue("autoDetectFaces", self.sources.auto_faces.isChecked())
        self.settings.setValue("autoDetectLabels", self.sources.auto_labels.isChecked())
        for key, check in self.sources.auto_detectors.items():
            self.settings.setValue(f"sources/auto/{key}", check.isChecked())
        self.settings.setValue("labels/confidence", self.labels.confidence.value())
        self.settings.setValue("autoDetectPoses", self.sources.auto_poses.isChecked())
        self.settings.setValue("panel", self.tabs.currentIndex())
        self.settings.setValue("hiddenPanels", [
            name for name, panel in self.filter_panels.items()
            if not self.tabs.isTabVisible(self.tabs.indexOf(panel))
        ])
        self.settings.setValue(
            "panelOrder",
            [self.tabs.tabBar().tabData(i) for i in range(self.tabs.count())],
        )
        self.save_models()
        self.settings.setValue("colors/distance", self.color_filters.distance.value())
        if not self.restoring:
            self.save_session()
        for key, widget in self.controls.items():
            self.settings.setValue(key, widget.value() / 10000 if key == "Radius" else widget.value())
        self.settings.sync()
