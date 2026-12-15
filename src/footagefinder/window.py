from pathlib import Path
from threading import Event

import qt_themes
from platformdirs import user_config_path
from PySide6.QtCore import (
    QItemSelection,
    QItemSelectionModel,
    QObject,
    QSettings,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
    Slot,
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
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .catalog import DATA, Catalog
from .grid import CastingGrid, Grid
from .labels import Labels
from .search import DEFAULT_DISTANCE, SORTS, WEIGHTS, Library, Query
from .themes import ThemeDialog

CONFIG = user_config_path("FootageFinder", appauthor=False)


class Worker(QObject):
    progress = Signal(int, int, int)
    loaded = Signal(object, object, object, object)
    results = Signal(object)

    def __init__(self, data, distance):
        super().__init__()
        self.distance = distance
        self.data = data
        self.catalog = None

    @Slot(object, object, int)
    def scan(self, roots, stop, distance):
        self.distance = distance
        if self.catalog is None:
            self.catalog = Catalog(self.data)
        self.catalog.scan([Path(p).resolve() for p in roots], self.progress.emit, stop)
        self.reload()

    def reload(self):
        self.library = Library(self.catalog.db, self.distance)
        self.publish()

    @Slot(int)
    def regroup(self, distance):
        self.distance = distance
        if self.catalog is not None:
            self.library.regroup(distance)
            self.publish()

    @Slot(object, str)
    def name_group(self, face_ids, name):
        self.catalog.name_group(face_ids, name)
        self.reload()

    def publish(self):
        self.loaded.emit(
            self.library.identities,
            list(self.library.faces.values()),
            self.library.label_index,
            self.library.features.keys(),
        )

    @Slot(int, str, str)
    def relabel(self, media, path, kind):
        self.catalog.relabel(media, path, kind)
        self.library.load_labels(self.catalog.db)
        self.library.set_label_source(self.library.all_frames)
        self.publish()

    @Slot(object)
    def search(self, query):
        self.results.emit(self.library.search(query))

    @Slot(str, object)
    def edit(self, sql, args):
        with self.catalog.db:
            self.catalog.db.execute(sql, args)
        self.reload()

    @Slot()
    def close(self):
        if self.catalog is not None:
            self.catalog.db.close()
        QThread.currentThread().quit()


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
    regroupRequested = Signal(int)
    nameRequested = Signal(object, str)
    scanRequested = Signal(object, object, int)
    queryRequested = Signal(object)
    edited = Signal(str, object)
    closing = Signal()

    def __init__(self, roots, data=DATA, config=CONFIG):
        super().__init__()
        self.setWindowTitle("FootageFinder")
        self.resize(1400, 880)
        config.mkdir(parents=True, exist_ok=True)
        self.settings = QSettings(str(config / "settings.ini"), QSettings.IniFormat)
        self.themes = qt_themes.get_themes()
        qt_themes.set_theme(
            self.themes[
                self.settings.value("appearance/theme", "github_light", type=str)
            ]
        )
        self.menuBar().addMenu("&View").addAction("&Theme...", self.show_theme)
        self.stop = Event()
        self.face = self.reference = None
        self.ready = False
        self.thread = QThread(self)
        distance = self.settings.value("faceDistance", DEFAULT_DISTANCE, type=int)
        self.worker = Worker(data, distance)
        self.regroupRequested.connect(self.worker.regroup)
        self.nameRequested.connect(self.worker.name_group)
        self.worker.moveToThread(self.thread)
        self.scanRequested.connect(self.worker.scan)
        self.queryRequested.connect(self.worker.search)
        self.edited.connect(self.worker.edit)
        self.closing.connect(self.worker.close)
        self.worker.progress.connect(self.progress)
        self.worker.loaded.connect(self.loaded)
        self.worker.results.connect(self.show_results)
        self.thread.finished.connect(self.worker.deleteLater)
        self.thread.start()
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
        self.roots = QListWidget()
        self.roots.setMaximumHeight(130)
        self.roots.setMinimumHeight(85)
        self.roots.setTextElideMode(Qt.ElideLeft)
        saved_folders = self.settings.value("folders", [], type=list)
        self.roots.addItems(roots or saved_folders)
        same_session = self.folders() == saved_folders and self.settings.contains(
            "session/search"
        )
        self.restoring = same_session and bool(self.roots.count())
        left.addWidget(self.roots)
        row(
            left,
            button("Add folder...", self.add_folder),
            button("Remove", self.remove_folder),
        )
        self.scan_button = button("Index folders", self.scan)
        self.cancel = button("Stop", self.stop.set)
        self.cancel.setEnabled(False)
        row(left, self.scan_button, self.cancel)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        left.addWidget(self.bar)
        self.status = QLabel("Add folders to begin")
        self.status.setWordWrap(True)
        left.addWidget(self.status)
        similarity = QGroupBox("Visual similarity")
        sidebar_layout.addWidget(similarity)
        left = QVBoxLayout(similarity)
        form = QFormLayout()
        left.addLayout(form)
        self.controls = {}
        for name, value in [*WEIGHTS.items(), ("Radius", 0.25), ("Min. neighbors", 3)]:
            control = QSpinBox() if name == "Min. neighbors" else QDoubleSpinBox()
            if name == "Min. neighbors":
                control.setRange(1, 10000)
            else:
                control.setDecimals(4 if name == "Radius" else 2)
                control.setRange(
                    0.0001 if name == "Radius" else 0, 2 if name == "Radius" else 10
                )
                control.setSingleStep(0.01 if name == "Radius" else 0.1)
            control.setValue(self.settings.value(name, value, type=type(value)))
            form.addRow(name, control)
            self.controls[name] = control
        left.addWidget(button("Cluster and sort", self.cluster))
        self.similar = button("Find similar to selected", self.nearest)
        left.addWidget(self.similar)
        left.addWidget(button("Restore name order", self.restore_order))
        sidebar_layout.addStretch()
        center = QWidget()
        self.split.addWidget(center)
        middle = QVBoxLayout(center)
        self.count = QLabel("Library")
        self.kind = combo(["All media", "Image", "Video"])
        self.sort = combo(SORTS)
        self.sort.setCurrentText(self.settings.value("sort", "Name"))
        self.starred = QCheckBox("Favorites only")
        row(middle, self.count, self.kind, self.starred, self.sort)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Search filenames, paths, people and objects…")
        middle.addWidget(self.search)
        self.grid = Grid(184, 180)
        middle.addWidget(self.grid, 1)
        self.details = QLabel("Double-click a thumbnail to open the original.")
        self.details.setWordWrap(True)
        self.details.setTextFormat(Qt.PlainText)
        self.details.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.colors = QComboBox()
        self.colors.setAccessibleName("Dominant colors")
        self.star = button("Favorite", self.favorite)
        row(middle, self.details, self.colors, self.star).setStretch(0, 1)
        self.tabs = QTabWidget()
        self.tabs.setMinimumWidth(285)
        self.split.addWidget(self.tabs)
        right = QWidget()
        self.tabs.addTab(right, "Casting")
        self.labels = Labels()
        self.tabs.addTab(self.labels, "Labels")
        self.labels.frames.setChecked(
            self.settings.value("labelFrames", False, type=bool)
        )
        self.labels.requested.connect(self.worker.relabel)
        self.labels.changed.connect(self.refresh)
        self.tabs.setCurrentIndex(self.settings.value("panel", 0, type=int))
        cast = QVBoxLayout(right)
        self.casting = QLabel("Casting")
        cast.addWidget(self.casting)
        self.mode = combo(["Identities", "All faces", "Selected media"])
        cast.addWidget(self.mode)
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
        self.face_by_id = {}
        self.cast.excludeClicked.connect(self.toggle_exclusion)
        cast.addWidget(self.cast, 1)
        self.exclusion_hint = QLabel(
            "Click to include any matching identity. Ctrl+click to exclude. Repeat to undo."
        )
        self.exclusion_hint.setWordWrap(True)
        cast.addWidget(self.exclusion_hint)
        self.match = QLabel()
        self.match.setWordWrap(True)
        cast.addWidget(self.match)
        self.invert_cast = button("Invert filters", self.invert_faces)
        self.clear_cast = button("Clear filters", self.clear_face)
        row(cast, self.invert_cast, self.clear_cast)
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(0.0, 1.0)
        self.threshold.setSingleStep(0.05)
        self.threshold.setValue(self.settings.value("cosine", 0.35, type=float))
        row(cast, QLabel("Min. cosine"), self.threshold)
        self.near_face = button("Find similar faces", self.find_face)
        self.rename = button("Name ID", self.name_person)
        row(cast, self.near_face, self.rename)
        self.split.setSizes([252, 780, 368])
        self.split.setStretchFactor(1, 1)
        if self.settings.contains("geometry"):
            self.restoreGeometry(self.settings.value("geometry"))
            self.split.restoreState(self.settings.value("split"))
        self.mode.setCurrentIndex(self.settings.value("casting/mode", 0, type=int))
        self.labels.mode.setCurrentIndex(
            self.settings.value("labels/mode", 0, type=int)
        )
        if same_session:
            self.restore_filters()
        self.timer = QTimer(self, interval=200, singleShot=True)
        self.timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.timer.start())
        self.sort.activated.connect(self.change_order)
        self.kind.currentIndexChanged.connect(self.refresh)
        self.starred.toggled.connect(self.refresh)
        self.threshold.valueChanged.connect(self.refresh)
        self.grid.selectionModel().currentChanged.connect(self.selected)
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
        if self.roots.count():
            self.scan()

    def restore_filters(self):
        s = self.settings
        self.roots.setCurrentRow(s.value("session/folderRow", type=int))
        self.search.setText(s.value("session/search", type=str))
        self.kind.setCurrentText(s.value("session/kind", type=str))
        self.starred.setChecked(s.value("session/favorites", type=bool))
        self.labels.search.setText(s.value("session/labelSearch", type=str))
        self.labels.included = set(s.value("session/includedLabels", type=list))
        self.labels.excluded = set(s.value("session/excludedLabels", type=list))

    def restore_anchors(self, media_ids):
        s = self.settings
        faces = self.face_by_id
        self.included_faces = faces.keys() & {
            int(i) for i in s.value("session/includedFaces", [], type=list)
        }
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
            "sources": self.roots,
            "sidebar": self.split.widget(0),
        }

    def save_session(self):
        s = self.settings
        s.remove("session")
        s.setValue("session/folderRow", self.roots.currentRow())
        s.setValue("session/search", self.search.text())
        s.setValue("session/kind", self.kind.currentText())
        s.setValue("session/favorites", self.starred.isChecked())
        s.setValue("session/labelSearch", self.labels.search.text())
        s.setValue("session/includedLabels", sorted(self.labels.included))
        s.setValue("session/excludedLabels", sorted(self.labels.excluded))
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
            if view is not self.split.widget(0):
                view.doItemsLayout()
            view.verticalScrollBar().setValue(
                self.settings.value("session/scroll/" + name, type=int)
            )

    def show_theme(self):
        dialog = ThemeDialog(self.themes, self.settings, self)
        dialog.exec()
        self.labels.populate()
        dialog.deleteLater()

    def folders(self):
        return [self.roots.item(i).text() for i in range(self.roots.count())]

    def distance_changed(self, value):
        self.distance_value.setText(f"{value / 100:.2f}")
        self.group_timer.start()

    def add_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Add folder")
        if path and path not in self.folders():
            self.roots.addItem(path)

    def remove_folder(self):
        self.roots.takeItem(self.roots.currentRow())

    def scan(self):
        self.group_timer.stop()
        self.stop.clear()
        self.ready = False
        self.cancel.setEnabled(True)
        self.scan_button.setEnabled(False)
        self.split.widget(1).setEnabled(False)
        self.split.widget(2).setEnabled(False)
        self.status.setText("Discovering media…")
        self.bar.setRange(0, 0)
        self.reference = None
        self.clear_face()
        self.scanRequested.emit(self.folders(), self.stop, self.distance.value())

    def progress(self, i, total, new):
        self.bar.setRange(0, total)
        self.bar.setValue(i)
        self.status.setText(f"{i} / {total} files · {new} new · {i - new} reused")

    def loaded(self, identities, faces, objects, media_ids):
        self.labels.set_index(objects)
        self.identities, self.faces = identities, faces
        self.face_by_id = {f["id"]: f for f in faces}
        if self.restoring:
            self.restore_anchors(media_ids)
        self.ready = True
        if self.bar.maximum() == 0:
            self.bar.setRange(0, 1)
            self.status.setText("No media found")
        if self.stop.is_set():
            self.status.setText("Stopped · " + self.status.text())
        self.cancel.setEnabled(False)
        self.scan_button.setEnabled(True)
        self.split.widget(1).setEnabled(True)
        self.split.widget(2).setEnabled(True)
        self.show_cast()
        self.refresh()

    def refresh(self):
        if self.ready:
            active = len(self.labels.included) + len(self.labels.excluded)
            self.tabs.setTabText(1, f"Labels ({active})" if active else "Labels")
            self.queryRequested.emit(
                Query(
                    self.search.text(),
                    self.kind.currentText(),
                    self.starred.isChecked(),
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
                    all_frames=self.labels.frames.isChecked(),
                    excluded_faces=tuple(self.excluded_faces),
                )
            )

    def show_results(self, items):
        previous = self.grid.current()
        self.grid.cards.replace(items)
        if self.restoring or previous:
            path = (
                self.settings.value("session/path", type=str)
                if self.restoring
                else previous["path"]
            )
            for i, item in enumerate(items):
                if item["path"] == path:
                    self.grid.setCurrentIndex(self.grid.cards.index(i))
                    break
        self.count.setText(f"Library · {len(items)}")
        self.selected()
        if self.restoring:
            self.restoring = False
            if self.grid.current():
                self.colors.setCurrentIndex(
                    self.settings.value("session/color", type=int)
                )
            QTimer.singleShot(0, self, self.restore_positions)
        else:
            self.grid.scrollToTop()

    def selected(self):
        item = self.grid.current()
        self.labels.selected(item)
        self.similar.setEnabled(bool(item))
        self.star.setEnabled(bool(item))
        self.colors.clear()
        self.colors.setVisible(bool(item))
        if item:
            for rgb in item["colors"]:
                color = QColor(*rgb)
                self.colors.addItem(color.name())
                self.colors.setItemData(
                    self.colors.count() - 1, color, Qt.DecorationRole
                )
            self.details.setText(
                f"{item['path']}\n{item['width']} × {item['height']}  ·  {item['tags']}"
            )
            self.star.setText("Unfavorite" if item["starred"] else "Favorite")
        else:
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
        excluded = self.people_for(self.excluded_faces)
        self.cast.cards.excluded = excluded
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
            f"Similar to face #{self.face} · {len(excluded)} excluded"
            if self.face is not None
            else f"{len(included)} included · {len(excluded)} excluded"
        )
        self.invert_cast.setEnabled(bool(total))
        self.clear_cast.setEnabled(bool(total))
        self.near_face.setEnabled(len(included) == 1)
        self.rename.setEnabled(len(included) == 1)
        if len(included) == 1:
            self.chosen = self.face_by_id[min(active)]

    def select_person(self, index):
        self.toggle_identity(index.data(Qt.UserRole), False)

    def toggle_exclusion(self, item):
        self.toggle_identity(item, True)

    def toggle_identity(self, item, exclude):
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

    def invert_faces(self):
        if self.face is not None:
            self.included_faces.add(self.face)
            self.face = None
        self.included_faces, self.excluded_faces = (
            self.excluded_faces,
            self.included_faces,
        )
        self.apply_cast()

    def find_face(self):
        self.reference = None
        self.included_faces.clear()
        self.face = self.chosen["id"]
        self.sort.setCurrentText("Name")
        self.apply_cast()

    def clear_face(self):
        self.face = None
        self.included_faces.clear()
        self.excluded_faces.clear()
        self.apply_cast()

    def name_person(self):
        item = self.chosen
        name, ok = QInputDialog.getText(
            self, "Casting", f"Name ID {item['person']}", text=item["title"]
        )
        if ok:
            self.nameRequested.emit(
                [f["id"] for f in self.faces if f["person"] == item["person"]], name
            )

    def favorite(self):
        item = self.grid.current()
        self.edited.emit(
            "UPDATE media SET starred=1-starred WHERE id=?", (item["media"],)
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
        self.stop.set()
        self.closing.emit()
        self.thread.wait()
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("split", self.split.saveState())
        self.settings.setValue("folders", self.folders())
        self.settings.setValue("sort", self.sort.currentText())
        self.settings.setValue("cosine", self.threshold.value())
        self.settings.setValue("faceDistance", self.distance.value())
        self.settings.setValue("labelFrames", self.labels.frames.isChecked())
        self.settings.setValue("panel", self.tabs.currentIndex())
        self.settings.setValue("casting/mode", self.mode.currentIndex())
        self.settings.setValue("labels/mode", self.labels.mode.currentIndex())
        if not self.restoring:
            self.save_session()
        for key, widget in self.controls.items():
            self.settings.setValue(key, widget.value())
        self.settings.sync()
        super().closeEvent(event)
