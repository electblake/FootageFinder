from pathlib import Path
from subprocess import Popen
from threading import Event

import qt_themes
from platformdirs import user_config_path
from PySide6.QtCore import (
    QItemSelection,
    QItemSelectionModel,
    QSettings,
    QSignalBlocker,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import explorer
from .activity import Activity
from .catalog import DATA, in_sources
from .grid import CastingGrid, MediaGrid
from .labels import Colors, Groups, Labels
from .models import DEFAULT_FACE_CONFIDENCE, OBJECT_MODEL
from .pack import PACK_MERGE, FolderMerge, PackSettingsDialog, PackToFolderDialog
from .preview import PreviewDetails
from .quality_panel import Quality
from .search import DEFAULT_DISTANCE, SORTS, WEIGHTS, Query
from .themes import ThemeDialog
from .updates import UpdateDialog
from .workers import Grouper, Indexer, Worker

CONFIG = user_config_path("FootageFinder", appauthor=False)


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


class Window(QMainWindow):
    packRequested = Signal(object, str, bool, object, object)
    deleteRequested = Signal(object, object)
    regroupRequested = Signal(int)
    nameRequested = Signal(object, str)
    scanRequested = Signal(object, object, int, int, str, float, object)
    queryRequested = Signal(object, object)
    closing = Signal()

    def preference(self, key, default):
        if self.settings is None:
            return default
        return self.settings.value(key, default, type=type(default))

    def __init__(self, roots, data=DATA, config=CONFIG, *, no_profile=False):
        super().__init__()
        self.setWindowTitle("FootageFinder")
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
        file_menu = self.menuBar().addMenu("&File")
        self.pack_action = file_menu.addAction("Pack to Folder…", self.show_pack_dialog)
        self.pack_action.setEnabled(False)
        if self.settings is not None:
            file_menu.addAction("Pack to Folder Settings…", self.show_pack_settings)
            file_menu.addAction(
                "Reset remembered merge decision",
                lambda: self.settings.remove(PACK_MERGE),
            )
        view = self.menuBar().addMenu("&View")
        view.addAction("&Theme...", self.show_theme)
        self.preview = PreviewDetails(self)
        self.addDockWidget(Qt.RightDockWidgetArea, self.preview)
        view.addAction(self.preview.toggleViewAction())
        self.resizeDocks([self.preview], [350], Qt.Horizontal)
        self.activity = Activity(self)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.activity)
        self.resizeDocks([self.activity], [190], Qt.Vertical)
        view.addAction(self.activity.toggleViewAction())
        help_menu = self.menuBar().addMenu("&Help")
        self.update_dialog = None
        help_menu.addAction("Check for updates…", self.show_updates)
        help_menu.addAction("Install in File Explorer", self.install_explorer)
        self.stop = Event()
        self.face = self.reference = None
        self.ready = False
        self.active = None
        self.scanning = False
        self.last_query = None
        self.worker = Worker(self.preference("faceDistance", DEFAULT_DISTANCE))
        distance = self.worker.distance
        self.indexer = Indexer(data, in_memory=no_profile)
        self.grouper = Grouper()
        self.threads = []
        for task in (self.indexer, self.worker, self.grouper):
            thread = QThread(self)
            task.moveToThread(thread)
            thread.finished.connect(task.deleteLater)
            self.threads.append(thread)
            thread.start()
        self.regroupRequested.connect(self.worker.regroup)
        self.nameRequested.connect(self.indexer.name_group)
        self.scanRequested.connect(self.indexer.scan)
        self.deleteRequested.connect(self.indexer.delete_files)
        self.packRequested.connect(self.indexer.pack)
        self.indexer.pack_progress.connect(self.pack_progress)
        self.indexer.packed.connect(self.pack_finished)
        self.queryRequested.connect(self.worker.search)
        self.closing.connect(self.indexer.close)
        self.closing.connect(self.worker.close)
        self.worker.cluster.connect(self.grouper.group)
        self.grouper.grouped.connect(self.worker.grouped)
        self.indexer.progress.connect(self.progress)
        self.indexer.indexing.connect(self.indexing)
        self.indexer.batch.connect(self.worker.receive)
        self.indexer.finished.connect(self.worker.finish)
        self.indexer.finished.connect(self.finished)
        self.worker.loaded.connect(self.loaded)
        self.worker.results.connect(self.show_results)
        self.split = QSplitter()
        self.setCentralWidget(self.split)
        sidebar = QScrollArea()
        sidebar.setWidgetResizable(True)
        controls = QWidget()
        sidebar.setWidget(controls)
        sidebar.setMinimumWidth(235)
        self.split.addWidget(sidebar)
        sidebar_layout = QVBoxLayout(controls)
        sources = QGroupBox("Source folders")
        sidebar_layout.addWidget(sources)
        left = QVBoxLayout(sources)
        self.roots = QTreeWidget()
        self.roots.setRootIsDecorated(False)
        self.roots.setHeaderLabels(["Folder", "Recursive"])
        header = self.roots.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.roots.setMaximumHeight(165)
        self.roots.setMinimumHeight(110)
        self.roots.setTextElideMode(Qt.ElideLeft)
        self.roots.setContextMenuPolicy(Qt.CustomContextMenu)
        self.roots.customContextMenuRequested.connect(self.folder_menu)
        saved_folders = self.preference("folders", [])
        direct_only = {Path(p) for p in self.preference("nonRecursiveFolders", [])}
        for folder in roots or saved_folders:
            self.insert_folder(folder, Path(folder) not in direct_only)
        self.roots.itemChanged.connect(self.sources_changed)
        same_session = (
            not no_profile
            and self.folders() == saved_folders
            and self.settings.contains("session/search")
        )
        self.restoring = same_session and bool(saved_folders)
        left.addWidget(self.roots)
        row(
            left,
            button("Add folder...", self.add_folder),
            button("Remove", self.remove_folder),
        )
        self.open_folder_button = button("Open Folder", self.open_folder)
        self.open_folder_button.setEnabled(False)
        self.roots.itemSelectionChanged.connect(
            lambda: self.open_folder_button.setEnabled(bool(self.roots.selectedItems()))
        )
        left.addWidget(self.open_folder_button)
        self.frame_count = QSpinBox()
        self.frame_count.setRange(1, 2_147_483_647)
        self.frame_count.setValue(self.preference("framesPerVideo", 1))
        self.frame_count.setToolTip(
            "Refresh Media to sample the middle of each equal segment. Two frames sample 25% and 75%."
        )
        row(left, QLabel("Frames per video"), self.frame_count)
        self.refresh_media = button("Refresh Media", self.load_media)
        self.refresh_media.setToolTip(
            "Load photos and videos, previews, colors and visual similarity data. "
            "Reuse saved faces and labels without running either detector."
        )
        self.cancel = button("Stop", self.stop_scan)
        self.cancel.setEnabled(False)
        left.addWidget(self.refresh_media)
        self.detect_faces = button("Detect Faces", self.run_faces)
        self.detect_faces.setToolTip(
            "Find faces in all source folders using the confidence set in Casting."
        )
        self.detect_labels = button("Detect Labels", self.run_labels)
        self.detect_labels.setToolTip(
            "Detect labels in all source folders using the model selected in Labels."
        )
        left.addWidget(self.detect_faces)
        left.addWidget(self.detect_labels)
        left.addWidget(self.cancel)
        self.cancel.hide()
        sidebar_layout.addStretch()
        center = QWidget()
        self.split.addWidget(center)
        middle = QVBoxLayout(center)
        self.count = QLabel("0")
        self.count.setToolTip("Matching files")
        self.kind = combo(["All media", "Image", "Video"])
        self.orientation = combo(["All", "Portrait", "Landscape"])
        self.orientation.setAccessibleName("Orientation")
        self.orientation.setToolTip("Landscape includes square images and videos.")
        self.sort = combo(SORTS)
        self.sort.setAccessibleName("Sort by")
        self.sort.setCurrentText(self.preference("sort", "Name"))
        self.invert_all = QCheckBox("Invert filters")
        self.invert_all.setToolTip(
            "Swap included and excluded identities, labels, colors, groups and quality filters"
        )
        self.grid = MediaGrid(184, 180)
        self.select_mode = QCheckBox("Select")
        self.select_mode.setToolTip(
            "Click to select or deselect individual files without holding Ctrl or Shift. "
            "Drag to select multiple files."
        )
        self.select_mode.toggled.connect(self.grid.set_select_mode)
        self.select_mode.setChecked(self.preference("interaction/select_mode", False))
        filters = row(
            middle,
            self.count,
            self.kind,
            QLabel("Orientation"),
            self.orientation,
            self.sort,
            self.invert_all,
            self.select_mode,
        )
        for control in (self.kind, self.orientation, self.sort):
            filters.setStretchFactor(control, 1)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Search filenames, paths, people and labels…")
        pack_button = QToolButton()
        pack_button.setDefaultAction(self.pack_action)
        pack_button.setToolButtonStyle(Qt.ToolButtonTextOnly)
        row(
            middle,
            self.search,
            button("Select all", self.grid.selectAll),
            button("Select none", self.grid.clearSelection),
            button("Invert selection", self.grid.invert_selection),
            pack_button,
        ).setStretch(0, 1)
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self.media_menu)
        middle.addWidget(self.grid, 1)
        self.details = QLabel("Double-click a thumbnail to open the original.")
        self.details.setWordWrap(True)
        self.details.setTextFormat(Qt.PlainText)
        self.details.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.colors = QComboBox()
        self.colors.setAccessibleName("Dominant colors")
        row(middle, self.details, self.colors).setStretch(0, 1)
        self.tabs = QTabWidget()
        self.split.addWidget(self.tabs)
        right = QWidget()
        self.tabs.addTab(right, "Casting")
        self.labels = Labels()
        detector = self.labels.detector
        detector.setCurrentIndex(
            detector.findData(self.preference("labels/detector", OBJECT_MODEL))
        )
        self.tabs.addTab(self.labels, "Labels")
        self.labels.run_all.clicked.connect(self.run_labels)
        self.labels.run_all.setToolTip(self.detect_labels.toolTip())
        self.labels.requested.connect(self.indexer.relabel)
        self.labels.changed.connect(self.refresh)
        self.color_filters = Colors(self.preference("colors/distance", 12))
        self.tabs.addTab(self.color_filters, "Colors")
        self.color_filters.changed.connect(self.refresh)
        self.preview.isolate_color.connect(self.isolate_color)
        self.groups = Groups(self.settings)
        self.setup_group_controls()
        self.tabs.addTab(self.groups, "Groups")
        self.groups.changed.connect(self.refresh)
        self.quality = Quality()
        self.tabs.addTab(self.quality, "Quality")
        self.tabs.setMinimumWidth(self.tabs.tabBar().sizeHint().width() + 32)
        self.quality.changed.connect(self.refresh)
        self.tabs.setCurrentIndex(self.preference("panel", 0))
        cast = QVBoxLayout(right)
        self.casting = QLabel("Casting")
        cast.addWidget(self.casting)
        self.mode = combo(["Identities", "All faces", "Selected media"])
        cast.addWidget(self.mode)
        self.face_confidence = QDoubleSpinBox()
        self.face_confidence.setRange(0.0, 1.0)
        self.face_confidence.setSingleStep(0.05)
        self.face_confidence.setValue(
            self.preference("casting/faceConfidence", DEFAULT_FACE_CONFIDENCE)
        )
        self.face_confidence.setAccessibleName("Face confidence")
        self.face_confidence.setToolTip(
            "Lower to detect more faces, including possible false positives. "
            "Raise to keep only stronger detections. Click Detect Faces to apply."
        )
        row(cast, QLabel("Face confidence"), self.face_confidence)
        self.run_casting = button("Detect Faces in all folders", self.run_faces)
        self.run_casting.setToolTip(self.detect_faces.toolTip())
        cast.addWidget(self.run_casting)
        self.applied_confidence = self.face_confidence.value()
        self.confidence_hint = QLabel("Run face detection to apply changes")
        self.confidence_hint.hide()
        cast.addWidget(self.confidence_hint)
        self.face_confidence.valueChanged.connect(
            lambda value: self.confidence_hint.setVisible(value != self.applied_confidence)
        )
        self.distance = QSlider(Qt.Horizontal)
        self.distance.setRange(0, 100)
        self.distance.setValue(distance)
        self.distance.setAccessibleName("Face distance")
        self.distance.setToolTip("Average cosine distance between face groups")
        self.distance_value = QLabel(f"{distance / 100:.2f}")
        row(cast, QLabel("Face distance"), self.distance, self.distance_value)
        row(cast, QLabel("Stricter"), QLabel("Merge more →"))
        self.group_timer = QTimer(self, interval=120, singleShot=True)
        self.group_timer.timeout.connect(
            lambda: self.regroupRequested.emit(self.distance.value())
        )
        self.distance.valueChanged.connect(self.distance_changed)
        self.cast = CastingGrid(108, 152)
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
        self.preview.identity_menu_requested.connect(self.identity_menu)
        cast.addWidget(self.cast, 1)
        self.exclusion_hint = QLabel(
            "Click to include any matching identity. Ctrl+click to exclude. Repeat to undo."
        )
        self.exclusion_hint.setWordWrap(True)
        cast.addWidget(self.exclusion_hint)
        self.match = QLabel()
        self.match.setWordWrap(True)
        cast.addWidget(self.match)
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
        self.split.setSizes([252, 780, 368])
        self.split.setStretchFactor(1, 1)
        if not no_profile and self.settings.contains("geometry"):
            self.restoreGeometry(self.settings.value("geometry"))
            self.split.restoreState(self.settings.value("split"))
        if not no_profile and self.settings.contains("dockState"):
            self.restoreState(self.settings.value("dockState"))
            self.preview.split.restoreState(self.settings.value("preview/split"))
        self.mode.setCurrentIndex(self.preference("casting/mode", 0))
        self.labels.mode.setCurrentIndex(self.preference("labels/mode", 0))
        self.color_filters.mode.setCurrentIndex(self.preference("colors/mode", 0))
        self.groups.mode.setCurrentIndex(self.preference("groups/mode", 0))
        if same_session:
            self.restore_filters()
        self.timer = QTimer(self, interval=200, singleShot=True)
        self.timer.timeout.connect(self.refresh)
        self.tabs.currentChanged.connect(self.tab_changed)
        for control in self.controls.values():
            control.valueChanged.connect(lambda: self.timer.start())
        self.search.textChanged.connect(lambda: self.timer.start())
        self.sort.activated.connect(self.change_order)
        self.kind.currentIndexChanged.connect(self.refresh)
        self.orientation.currentIndexChanged.connect(self.refresh)
        self.invert_all.toggled.connect(self.invert_filters)
        self.threshold.valueChanged.connect(self.refresh)
        self.grid.selectionModel().currentChanged.connect(self.selected)
        self.grid.selectionModel().selectionChanged.connect(self.update_pack_action)
        self.grid.doubleClicked.connect(
            lambda index: QDesktopServices.openUrl(
                QUrl.fromLocalFile(index.data(Qt.UserRole)["path"])
            )
        )
        self.mode.currentIndexChanged.connect(self.show_cast)
        self.cast.clicked.connect(self.select_person)
        self.identities, self.faces = [], []
        self.selected()
        self.show_cast()
        if self.roots.topLevelItemCount():
            self.load_media()

    def setup_group_controls(self):
        layout = self.groups.layout()
        grouping = QGroupBox("Group membership")
        layout.insertWidget(0, grouping)
        form = QFormLayout(grouping)
        radius = QDoubleSpinBox()
        radius.setDecimals(4)
        radius.setRange(0.0001, 2)
        radius.setSingleStep(0.01)
        radius.setValue(self.preference("Radius", 0.25))
        radius.setToolTip("Maximum visual distance between neighboring files.")
        minimum = QSpinBox()
        minimum.setRange(1, 10000)
        minimum.setValue(self.preference("Min. neighbors", 3))
        minimum.setToolTip("Number of files within the radius, including the file itself.")
        form.addRow("Radius", radius)
        form.addRow("Min. neighbors", minimum)
        hint = QLabel("Increase radius or lower the minimum to group more files.")
        hint.setWordWrap(True)
        form.addRow(hint)
        self.controls = {"Radius": radius, "Min. neighbors": minimum}

        self.weight_toggle = QToolButton()
        self.weight_toggle.setText("Similarity weights")
        self.weight_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.weight_toggle.setArrowType(Qt.RightArrow)
        self.weight_toggle.setCheckable(True)
        self.weight_toggle.setToolTip("Adjust how groups and similar results are calculated.")
        layout.insertWidget(1, self.weight_toggle)
        weights = QScrollArea()
        weights.setWidgetResizable(True)
        weights.setMaximumHeight(260)
        fields = QWidget()
        weights.setWidget(fields)
        form = QFormLayout(fields)
        scope = QLabel(
            "Weights affect grouping and “Find similar to selected”. "
            "Higher values count more. Zero ignores a feature."
        )
        scope.setWordWrap(True)
        form.addRow(scope)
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

        order = QGroupBox("Result order")
        layout.insertWidget(3, order)
        actions = QVBoxLayout(order)
        self.similar = button("Find similar to selected", self.nearest)
        self.similar.setToolTip("Rank results by visual distance from the selected file.")
        actions.addWidget(self.similar)
        row(
            actions,
            button("Sort by group", self.cluster),
            button("Name order", self.restore_order),
        )

    def tab_changed(self):
        if self.tabs.currentWidget() is self.groups:
            self.refresh()

    def restore_filters(self):
        s = self.settings
        if s.contains("session/allIdentities"):
            self.all_identities = s.value("session/allIdentities", type=bool)
        self.roots.setCurrentItem(
            self.roots.topLevelItem(s.value("session/folderRow", type=int))
        )
        self.search.setText(s.value("session/search", type=str))
        self.kind.setCurrentText(s.value("session/kind", type=str))
        self.orientation.setCurrentText(s.value("session/orientation", "All", type=str))
        self.invert_all.setChecked(s.value("session/invertFilters", False, type=bool))
        self.labels.search.setText(s.value("session/labelSearch", type=str))
        self.labels.included = set(s.value("session/includedLabels", type=list))
        self.labels.excluded = set(s.value("session/excludedLabels", type=list))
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
            "labels": self.labels.list,
            "colors": self.color_filters.list,
            "groups": self.groups.list,
            "quality": self.quality.scroll,
            "sources": self.roots,
            "sidebar": self.split.widget(0),
        }

    def save_session(self):
        s = self.settings
        s.remove("session")
        if self.all_identities is not None:
            s.setValue("session/allIdentities", self.all_identities)
        s.setValue("session/folderRow", self.roots.indexOfTopLevelItem(self.roots.currentItem()))
        s.setValue("session/search", self.search.text())
        s.setValue("session/kind", self.kind.currentText())
        s.setValue("session/orientation", self.orientation.currentText())
        s.setValue("session/invertFilters", self.invert_all.isChecked())
        s.setValue("session/isolated", self.isolated)
        s.setValue("session/reverseMatch", self.reverse_match)
        s.setValue("session/labelSearch", self.labels.search.text())
        s.setValue("session/includedLabels", sorted(self.labels.included))
        s.setValue("session/excludedLabels", sorted(self.labels.excluded))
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
            s.setValue("session/color", self.colors.currentIndex())
        for name, view in self.scroll_views().items():
            s.setValue("session/scroll/" + name, view.verticalScrollBar().value())

    def restore_positions(self):
        for name, view in self.scroll_views().items():
            if view not in (self.split.widget(0), self.quality.scroll):
                view.doItemsLayout()
            view.verticalScrollBar().setValue(
                self.settings.value("session/scroll/" + name, type=int)
            )

    def show_theme(self):
        dialog = ThemeDialog(self.themes, self.settings, self)
        dialog.exec()
        self.labels.populate()
        self.color_filters.populate()
        self.groups.populate()
        self.quality.populate()
        dialog.deleteLater()

    def insert_folder(self, path, recursive):
        item = QTreeWidgetItem([path, ""])
        item.setToolTip(0, path)
        item.setToolTip(1, "Include media in all subfolders")
        item.setCheckState(1, Qt.Checked if recursive else Qt.Unchecked)
        self.roots.addTopLevelItem(item)

    def source_items(self):
        for i in range(self.roots.topLevelItemCount()):
            yield self.roots.topLevelItem(i)

    def folders(self):
        return [item.text(0) for item in self.source_items()]

    def distance_changed(self, value):
        self.distance_value.setText(f"{value / 100:.2f}")
        self.group_timer.start()

    def add_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Add folder")
        if path and Path(path) not in map(Path, self.folders()):
            self.insert_folder(path, recursive=False)
            self.load_media()

    def remove_folder(self):
        if self.roots.selectedItems():
            self.roots.takeTopLevelItem(self.roots.indexOfTopLevelItem(self.roots.currentItem()))
            self.sources_changed()

    def sources_changed(self):
        self.load_media()
        # Hide removed paths immediately, while discovery runs in the indexer.
        items = [
            item for item in self.grid.cards.items
            if in_sources(Path(item["path"]), self.scan_roots)
        ]
        if len(items) != self.grid.cards.rowCount():
            self.display_items(items, preserve=True)

    def open_folder(self):
        folder = Path(self.roots.selectedItems()[0].text(0)).absolute()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def folder_menu(self, position):
        item = self.roots.itemAt(position)
        if item is None:
            return
        self.roots.setCurrentItem(item, 0, QItemSelectionModel.ClearAndSelect)
        menu = QMenu(self.roots)
        menu.addAction("Reveal in File Explorer", self.open_folder)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.roots.viewport().mapToGlobal(position))

    def load_media(self):
        self.scan("Media refresh", "Loading media", set())

    def run_faces(self):
        self.applied_confidence = self.face_confidence.value()
        self.confidence_hint.hide()
        self.scan("Face detection", "Detecting faces", {"faces"})

    def run_labels(self):
        self.scan("Label detection", "Detecting labels", {"objects"})

    def set_processing(self, active):
        self.scanning = active
        self.cancel.setEnabled(active)
        self.cancel.setVisible(active)
        for control in (
            self.refresh_media, self.detect_faces, self.detect_labels,
            self.run_casting, self.labels.run_all,
        ):
            control.setEnabled(not active)

    def scan(self, task, action, processors):
        self.task = task
        self.action = action
        self.stop.set()
        self.stop = Event()
        self.set_processing(True)
        self.cancel.setText(f"Stop {task.lower()}")
        self.activity.report(f"{task} · Discovering media…")
        self.activity.bar.setRange(0, 0)
        self.scan_counts = None
        self.pack_action.setEnabled(False)
        self.scan_roots = {
            Path(item.text(0)).resolve(): item.checkState(1) == Qt.Checked
            for item in self.source_items()
        }
        for root in self.scan_roots:
            self.activity.log(f"Source folder: {root}")
        self.scanRequested.emit(
            self.scan_roots,
            self.stop,
            self.distance.value(),
            self.frame_count.value(),
            self.labels.detector.currentData(),
            self.applied_confidence,
            processors,
        )

    def stop_scan(self):
        self.stop.set()
        self.activity.report(f"Stopping {self.task.lower()}…")

    def indexing(self, stop, path):
        if stop is self.stop:
            self.activity.log(f"{self.action} · {path}")

    def progress(self, stop, i, total, new):
        if stop is not self.stop:
            return
        if not self.scanning:
            self.activity.report(f"Library updated · {total} files")
            return
        if self.scan_counts is None:
            self.activity.log(f"Found {total} files · {i} cached · {total - i} to process")
        self.scan_counts = i, total, new
        self.activity.progress(i, total)
        if not stop.is_set():
            self.activity.status.setText(
                f"{self.action} · {i} / {total} files · {new} updated · {i - new} reused"
            )

    def finished(self, stop):
        if stop is not self.stop:
            return
        self.set_processing(False)
        self.update_pack_action()
        self.cancel.setText("Stop")
        if self.scan_counts is None:
            self.activity.progress(0, 0)
            self.activity.report(
                f"{self.task} stopped during discovery · Showing saved media for current sources"
            )
            return
        done, total, updated = self.scan_counts
        state = f"{self.task} stopped" if stop.is_set() else f"{self.task} complete"
        if not total:
            self.activity.progress(1, 1)
        self.activity.report(
            f"{state} · {done} / {total} files · {updated} updated · {done - updated} reused"
        )

    def loaded(self, stop, identities, faces, objects, colors, quality_counts, media_ids):
        if stop is not self.stop:
            return
        self.active = stop
        self.labels.set_index(objects)
        self.color_filters.set_index(colors)
        self.quality.counts = quality_counts
        self.quality.populate()
        self.identities, self.faces = identities, faces
        self.face_by_id = {f["id"]: f for f in faces}
        if self.restoring:
            self.restore_anchors(media_ids)
        self.included_faces.intersection_update(self.face_by_id)
        self.excluded_faces.intersection_update(self.face_by_id)
        if self.face not in self.face_by_id:
            self.face = None
        if self.reference not in media_ids:
            self.reference = None
        self.ready = True
        self.show_cast()
        query = self.refresh()
        if self.packing and self.moved is not None:
            self.pack_query = query

    def update_filter_tabs(self):
        for name, panel in (
            ("Labels", self.labels),
            ("Colors", self.color_filters),
            ("Groups", self.groups),
            ("Quality", self.quality),
        ):
            active = len(panel.included) + len(panel.excluded)
            if panel is self.quality:
                active += panel.has_range()
            self.tabs.setTabText(
                self.tabs.indexOf(panel), f"{name} ({active})" if active else name
            )

    def refresh(self):
        if self.ready:
            self.update_filter_tabs()
            query = Query(
                self.search.text(),
                self.kind.currentText(),
                self.sort.currentText(),
                tuple(self.controls[k].value() for k in WEIGHTS),
                self.controls["Radius"].value(),
                self.controls["Min. neighbors"].value(),
                self.reference,
                tuple(self.included_faces),
                self.face,
                self.threshold.value(),
                included_labels=frozenset(self.labels.included),
                excluded_labels=frozenset(self.labels.excluded),
                included_colors=self.color_filters.shades(self.color_filters.included),
                excluded_colors=self.color_filters.shades(self.color_filters.excluded),
                show_groups=self.tabs.currentWidget() is self.groups,
                included_groups=frozenset(self.groups.included),
                excluded_groups=frozenset(self.groups.excluded),
                group_names=tuple(self.groups.names.items()),
                quality=self.quality.query(),
                excluded_faces=tuple(self.excluded_faces),
                has_faces=self.all_identities,
                isolated=self.isolated,
                reverse_match=self.reverse_match,
                orientation=self.orientation.currentText(),
            )
            self.queryRequested.emit(self.active, query)
            return query

    def show_results(self, stop, query, items, group_index, groups):
        if stop is not self.stop:
            return
        moved = None
        if self.packing:
            if query is not self.pack_query:
                return
            moved = self.moved
            self.pack_query = None
            self.packing = False
            self.split.setEnabled(True)
            self.menuBar().setEnabled(True)
        if group_index is not None:
            self.groups.set_groups(group_index, groups)
            self.update_filter_tabs()
        preserve = self.last_query == query
        self.last_query = query
        self.display_items(items, preserve, moved)

    def display_items(self, items, preserve, moved=None):
        offset = self.grid.verticalScrollBar().value()
        previous = self.grid.current()
        self.count.setText(str(len(items)))
        self.update_pack_action()
        if preserve and self.grid.cards.insert_new(items):
            if previous and (
                moved is not None or previous != self.grid.current()
            ):
                self.selected()
            elif previous:
                self.labels.update_run()
            return
        self.grid.cards.replace(items)
        self.update_pack_action()
        if self.restoring or previous:
            path = (
                self.settings.value("session/path", type=str)
                if self.restoring
                else previous["path"]
            )
            if moved:
                path = moved.get(path, path)
            for i, item in enumerate(items):
                if item["path"] == path:
                    self.grid.setCurrentIndex(self.grid.cards.index(i))
                    break
        self.selected()
        if self.restoring:
            self.restoring = False
            if self.grid.current():
                self.colors.setCurrentIndex(
                    self.settings.value("session/color", type=int)
                )
            QTimer.singleShot(0, self, self.restore_positions)
        elif preserve:
            self.grid.verticalScrollBar().setValue(offset)
        else:
            self.grid.scrollToTop()

    def selected(self):
        item = self.grid.current()
        self.preview.display(item)
        self.labels.selected(item)
        self.color_filters.selected(item)
        self.groups.selected(item)
        self.similar.setEnabled(bool(item))
        self.colors.clear()
        self.colors.setVisible(bool(item))
        if item:
            for rgb in item["colors"]:
                color = QColor(*rgb)
                self.colors.addItem(color.name())
                self.colors.setItemData(
                    self.colors.count() - 1, color, Qt.DecorationRole
                )
            timing = (
                f"{item['duration']:.2f}s · Frames analyzed: {item['frame_count']}  ·  "
                if item["kind"] == "Video"
                else ""
            )
            self.details.setToolTip(
                ", ".join(f"{s:.3f}s" for s in item["sample_times"])
            )
            self.details.setText(
                f"{item['path']}\n{timing}{item['width']} × {item['height']}  ·  {item['tags']}"
            )
        else:
            self.details.setToolTip("")
            self.details.setText("Double-click a thumbnail to open the original.")
        if self.mode.currentIndex() == 2:
            self.show_cast()

    def show_cast(self):
        items = self.identities if self.mode.currentIndex() == 0 else self.faces
        if self.mode.currentIndex() == 2:
            item = self.grid.current()
            items = [f for f in self.faces if item and f["media"] == item["media"]]
        if self.cast.cards.items != items:
            self.cast.cards.replace(items)
        self.casting.setText(f"Casting · {len(items)}")
        self.sync_cast()

    def people_for(self, anchors):
        return {self.face_by_id[i]["person"] for i in anchors}

    def sync_cast(self):
        if self.all_identities is not None:
            selection = QItemSelection()
            cards = self.cast.cards
            cards.excluded = set()
            if self.all_identities:
                if cards.items:
                    selection.select(cards.index(0), cards.index(len(cards.items) - 1))
                self.match.setText("All identities included · With faces")
            else:
                cards.excluded = {i["person"] for i in self.identities}
                self.match.setText("All identities excluded · Without faces")
            self.cast.selectionModel().select(
                selection, QItemSelectionModel.ClearAndSelect
            )
            self.cast.viewport().update()
            self.tabs.setTabText(0, "Casting (all)")
            self.invert_cast.setEnabled(True)
            self.clear_cast.setEnabled(True)
            self.near_face.setEnabled(False)
            self.rename.setEnabled(False)
            return
        if not self.included_faces:
            self.isolated = False
        excluded = self.people_for(self.excluded_faces)
        if self.isolated:
            excluded = {i["person"] for i in self.identities} - self.people_for(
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
        self.cast.cards.excluded = excluded
        selection = QItemSelection()
        for row_number, item in enumerate(self.cast.cards.items):
            if item["person"] in included:
                index = self.cast.cards.index(row_number)
                selection.select(index, index)
        self.cast.selectionModel().select(selection, QItemSelectionModel.ClearAndSelect)
        self.cast.viewport().update()
        total = len(included) + len(excluded)
        self.tabs.setTabText(0, f"Casting ({total})" if total else "Casting")
        self.match.setText(
            f"Exclude similar to face #{self.face} · {len(included)} included"
            if self.face is not None and self.reverse_match
            else f"Similar to face #{self.face} · {len(excluded)} excluded"
            if self.face is not None
            else f"{len(included)} included · {len(excluded)} excluded"
        )
        self.invert_cast.setEnabled(bool(total))
        self.clear_cast.setEnabled(bool(total))
        single = len(included) == 1 and not self.reverse_match
        self.near_face.setEnabled(single)
        self.rename.setEnabled(single)
        if single:
            self.chosen = self.face_by_id[min(active)]

    def update_pack_action(self):
        self.pack_action.setEnabled(
            not self.scanning
            and self.active is self.stop
            and self.grid.selectionModel().hasSelection()
        )

    def show_updates(self):
        self.update_dialog = UpdateDialog(self)
        self.update_dialog.finished.connect(self.update_dialog.deleteLater)
        self.update_dialog.finished.connect(self.update_closed)
        self.update_dialog.open()

    def update_closed(self):
        self.update_dialog = None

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
            explorer.install()
            self.activity.log("Installed Open in FootageFinder in File Explorer")
            QMessageBox.information(
                self, title, "Installed. On Windows 11, look under Show more options."
            )

    def show_pack_settings(self):
        dialog = PackSettingsDialog(self.settings, self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()

    def show_pack_dialog(self):
        paths = [Path(i.data(Qt.UserRole)["path"]) for i in self.grid.selectedIndexes()]
        dialog = PackToFolderDialog(self, paths, self.scan_roots)
        dialog.setAttribute(Qt.WA_DeleteOnClose)

        def start():
            self.packing = True
            self.moved = None
            self.split.setEnabled(False)
            self.menuBar().setEnabled(False)
            self.pack_total = len(paths)
            self.pack_done = self.pack_skipped = 0
            self.pack_verb = "Copied" if dialog.copy_mode.isChecked() else "Moved"
            self.activity.progress(0, self.pack_total)
            action = "Copying" if dialog.copy_mode.isChecked() else "Moving"
            self.activity.report(f"Pack to Folder · {action} {self.pack_total} files")
            for parent in dialog.groups:
                self.activity.log(f"Destination: {parent / dialog.folder_name.text()}")
            self.preview.display(None)
            self.packRequested.emit(
                dialog.groups,
                dialog.folder_name.text(),
                dialog.copy_mode.isChecked(),
                self.folder_merge.ask_pack,
                self.preview.image.pool,
            )

        dialog.accepted.connect(start)
        dialog.open()

    def pack_progress(self, transferred, message):
        self.pack_done += 1
        if not transferred:
            self.pack_skipped += 1
        self.activity.progress(self.pack_done, self.pack_total)
        self.activity.status.setText(f"Packing {self.pack_done} / {self.pack_total} files")
        self.activity.log(message)

    def pack_finished(self, moved, complete):
        self.moved = moved
        state = "complete" if complete else "cancelled"
        self.activity.report(
            f"Pack to Folder {state} · {self.pack_verb} {self.pack_done - self.pack_skipped}"
            f" of {self.pack_total} files · {self.pack_skipped} skipped"
        )

    def media_menu(self, position):
        index = self.grid.indexAt(position)
        if not index.isValid():
            return
        selection = self.grid.selectionModel()
        if not selection.isSelected(index):
            selection.setCurrentIndex(index, QItemSelectionModel.ClearAndSelect)
        paths = [i.data(Qt.UserRole)["path"] for i in selection.selectedIndexes()]
        title = "Delete Files" if len(paths) == 1 else f"Delete Files ({len(paths)})"
        menu = QMenu(self.grid)
        menu.addAction(title, lambda: self.delete_files(paths))
        menu.addAction(self.pack_action)
        path = str(Path(index.data(Qt.UserRole)["path"]).absolute())
        menu.addAction(
            "Reveal in File Explorer", lambda: Popen(["explorer.exe", "/select,", path])
        )
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.grid.viewport().mapToGlobal(position))

    def delete_files(self, paths):
        target = paths[0] if len(paths) == 1 else f"{len(paths)} selected files"
        answer = QMessageBox.question(
            self,
            "Delete Files",
            f"Move {target} to the Recycle Bin?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            if self.grid.current() and self.grid.current()["path"] in paths:
                self.preview.display(None)
            self.deleteRequested.emit(paths, self.preview.image.pool)

    def isolate_color(self, key):
        panel = self.color_filters
        panel.included = {panel.representative[key]}
        panel.excluded.clear()
        panel.mode.setCurrentIndex(2)
        panel.search.clear()
        self.tabs.setCurrentWidget(panel)
        panel.apply_filters()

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
        self.tabs.setCurrentIndex(0)
        # Isolation can remove the current file when other people appear in it.
        if self.mode.currentIndex() == 2:
            self.mode.setCurrentIndex(0)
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
                i["id"] for i in self.identities if i["person"] not in selected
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
        self.toggle_identity(index.data(Qt.UserRole), False)

    def toggle_exclusion(self, item):
        self.toggle_identity(item, True)

    def toggle_identity(self, item, exclude):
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
        selected = item["person"] in self.people_for(target)
        for anchors in (self.included_faces, self.excluded_faces):
            anchors.difference_update(
                {i for i in anchors if self.face_by_id[i]["person"] == item["person"]}
            )
        if not selected:
            target.add(item["id"])
        self.apply_cast()

    def apply_cast(self):
        self.sync_cast()
        self.refresh()

    def invert_filters(self):
        # Only publish the combined query.
        with (
            QSignalBlocker(self.labels),
            QSignalBlocker(self.color_filters),
            QSignalBlocker(self.groups),
            QSignalBlocker(self.quality),
        ):
            self.labels.swap()
            self.color_filters.swap()
            self.groups.swap()
            self.quality.swap()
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
        self.reference = self.grid.current()["media"]
        self.refresh()

    def change_order(self):
        self.reference = None
        self.refresh()

    def cluster(self):
        self.sort.setCurrentText("Visual clusters")
        self.change_order()

    def restore_order(self):
        self.sort.setCurrentText("Name")
        self.change_order()

    def closeEvent(self, event):
        if self.packing or (
            self.update_dialog is not None and self.update_dialog.future is not None
        ):
            event.ignore()
            return
        if self.update_dialog is not None:
            self.update_dialog.close()
        self.stop.set()
        self.preview.display(None)
        self.preview.image.pool.waitForDone()
        self.closing.emit()
        self.threads[2].quit()
        for thread in self.threads:
            thread.wait()
        if self.settings is not None:
            self.save_profile()
        super().closeEvent(event)

    def save_profile(self):
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("dockState", self.saveState())
        self.settings.setValue("preview/split", self.preview.split.saveState())
        self.settings.setValue("split", self.split.saveState())
        self.settings.setValue("folders", self.folders())
        self.settings.setValue(
            "nonRecursiveFolders",
            [item.text(0) for item in self.source_items() if item.checkState(1) == Qt.Unchecked],
        )
        self.settings.setValue("sort", self.sort.currentText())
        self.settings.setValue("interaction/select_mode", self.select_mode.isChecked())
        self.settings.setValue("cosine", self.threshold.value())
        self.settings.setValue("casting/faceConfidence", self.face_confidence.value())
        self.settings.setValue("faceDistance", self.distance.value())
        self.settings.setValue("framesPerVideo", self.frame_count.value())
        self.settings.setValue("panel", self.tabs.currentIndex())
        self.settings.setValue("casting/mode", self.mode.currentIndex())
        self.settings.setValue("labels/mode", self.labels.mode.currentIndex())
        self.settings.setValue("labels/detector", self.labels.detector.currentData())
        self.settings.setValue("colors/mode", self.color_filters.mode.currentIndex())
        self.settings.setValue("colors/distance", self.color_filters.distance.value())
        self.settings.setValue("groups/mode", self.groups.mode.currentIndex())
        if not self.restoring:
            self.save_session()
        for key, widget in self.controls.items():
            self.settings.setValue(key, widget.value())
        self.settings.sync()
