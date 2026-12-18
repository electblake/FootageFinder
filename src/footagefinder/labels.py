"""Casting-style include and exclude controls for YOLO detections and palette colors."""

from collections import Counter

import cv2
import numpy as np
from PySide6.QtCore import QAbstractListModel, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QMenu,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from scipy.spatial import cKDTree

from .grid import exclusion_brush, thumbnail
from .models import POSE_MODELS
from .yolo import ManageYolo, detectors


class FilterModel(QAbstractListModel):
    """Create decorations only for visible rows, even with thousands of colors."""

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.keys = []

    def rowCount(self, parent=None):
        return 0 if parent is not None and parent.isValid() else len(self.keys)

    def data(self, index, role):
        if not index.isValid():
            return None
        key = self.keys[index.row()]
        panel = self.panel
        if role == Qt.UserRole:
            return key
        if role == Qt.DisplayRole:
            caption = panel.caption(key)
            return caption + " (excluded)" if key in panel.excluded else caption
        if role == Qt.DecorationRole:
            return panel.decoration(key)
        if role in (Qt.BackgroundRole, Qt.ForegroundRole):
            if key in panel.excluded:
                return exclusion_brush(role)
            if key in panel.included:
                color = (
                    QPalette.Highlight
                    if role == Qt.BackgroundRole
                    else QPalette.HighlightedText
                )
                return panel.palette().brush(QPalette.Active, color)


class FilterList(QListView):
    toggled = Signal(str, bool)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            item = self.indexAt(event.position().toPoint())
            if item.isValid():
                self.toggled.emit(
                    item.data(Qt.UserRole), bool(event.modifiers() & Qt.ControlModifier)
                )
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if (
            event.key() in (Qt.Key_Space, Qt.Key_Return)
            and self.currentIndex().isValid()
        ):
            self.toggled.emit(
                self.currentIndex().data(Qt.UserRole),
                bool(event.modifiers() & Qt.ControlModifier),
            )
            return
        super().keyPressEvent(event)


class FilterControls(QWidget):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.included = set()
        self.excluded = set()

    def toggle(self, label, exclude):
        target, other = (
            (self.excluded, self.included)
            if exclude
            else (self.included, self.excluded)
        )
        other.discard(label)
        target.symmetric_difference_update({label})
        self.apply_filters()

    def swap(self):
        self.included, self.excluded = self.excluded, self.included
        self.apply_filters()

    def clear_filters(self):
        self.included.clear()
        self.excluded.clear()
        self.apply_filters()

    def apply_filters(self):
        self.populate()
        self.changed.emit()


class FilterPanel(FilterControls):
    def __init__(self, noun, *, show_mode=True):
        super().__init__()
        self.index = {}
        self.media = None
        layout = QVBoxLayout(self)
        self.mode = None
        self.summary = QLabel()
        header = QHBoxLayout()
        header.addWidget(self.summary)
        layout.addLayout(header)
        self.search = QLineEdit()
        self.search.setPlaceholderText(f"Find a {noun}…")
        self.search.setClearButtonEnabled(True)
        if show_mode:
            self.mode = QComboBox()
            self.mode.addItem(f"All {noun}s", "all")
            self.mode.addItem("Selected media", "selected")
            self.mode.addItem("Active filters", "active")
            self.mode.currentIndexChanged.connect(self.populate)
            header.addWidget(self.mode, 1)
            layout.addWidget(self.search)
        else:
            header.addWidget(self.search, 1)
        self.list = FilterList()
        self.model = FilterModel(self)
        self.list.setModel(self.model)
        self.list.setUniformItemSizes(True)
        self.list.setIconSize(QSize(52, 42))
        self.list.setSelectionMode(QListView.NoSelection)
        layout.addWidget(self.list, 1)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.invert = QPushButton("Invert filters")
        self.clear = QPushButton("Clear filters")
        actions.addWidget(self.invert)
        actions.addWidget(self.clear)
        self.search.textChanged.connect(self.populate)
        self.list.toggled.connect(self.toggle)
        self.clear.clicked.connect(self.clear_filters)
        self.invert.clicked.connect(self.swap)

    def set_index(self, index):
        self.index = index
        self.included.intersection_update(index)
        self.excluded.intersection_update(index)
        self.populate()

    def selected(self, item):
        self.media = item
        if self.mode is not None and self.mode.currentData() == "selected":
            self.populate()

    def selected_keys(self):
        return self.media[self.media_key]

    def active_keys(self):
        return sorted(self.included | self.excluded)

    def search_text(self, key):
        return key

    def visible_keys(self):
        mode = self.mode.currentData() if self.mode is not None else "all"
        if mode == "selected":
            keys = self.selected_keys() if self.media else ()
        elif mode == "active":
            keys = self.active_keys()
        else:
            return self.index.keys()
        return (key for key in keys if key in self.index)

    def populate(self):
        scroll = self.list.verticalScrollBar()
        offset = scroll.value()
        term = self.search.text().casefold()
        self.model.beginResetModel()
        self.model.keys = [
            key for key in self.visible_keys() if term in self.search_text(key).casefold()
        ]
        self.model.endResetModel()
        scroll.setValue(offset)
        self.summary.setText(str(len(self.model.keys)))
        self.invert.setEnabled(bool(self.included or self.excluded))
        self.clear.setEnabled(self.invert.isEnabled())


class Groups(FilterPanel):
    def __init__(self, settings):
        super().__init__("group")
        self.settings = settings
        self.groups = None
        self.names = {}
        if settings is not None:
            settings.beginGroup("groupNames")
            self.names = {
                key: settings.value(key, type=str) for key in settings.childKeys()
            }
            settings.endGroup()
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.menu)

    def set_groups(self, index, groups):
        self.groups = groups
        self.excluded = groups.resolve(self.excluded)
        self.included = groups.resolve(self.included) - self.excluded
        self.set_index(index)

    def selected_keys(self):
        media = str(self.media["media"])
        if self.groups is None or media not in self.groups.by_media:
            return ()
        return (self.groups.by_media[media],)

    def search_text(self, key):
        return self.index[key]["title"]

    def caption(self, key):
        return f"{self.search_text(key)} ({self.index[key]['count']})"

    def decoration(self, key):
        return thumbnail(self.index[key]["thumb"])

    def menu(self, position):
        index = self.list.indexAt(position)
        if not index.isValid():
            return
        key = index.data(Qt.UserRole)
        entry = self.index[key]
        menu = QMenu(self.list)
        menu.addAction("Rename Group", lambda: self.rename(key, entry))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.list.viewport().mapToGlobal(position))

    def rename(self, key, entry):
        name, ok = QInputDialog.getText(
            self,
            "Rename Group",
            "Display name (leave blank to reset)",
            text=entry["title"],
        )
        if ok:
            for anchor in entry["aliases"]:
                del self.names[anchor]
            if name.strip():
                self.names[key] = name.strip()
            if self.settings is not None:
                for anchor in entry["aliases"]:
                    self.settings.remove(f"groupNames/{anchor}")
                if name.strip():
                    self.settings.setValue(f"groupNames/{key}", name.strip())
                self.settings.sync()
            self.changed.emit()


# Linearize 8-bit sRGB once for relative luminance comparisons.
_LINEAR = tuple(
    v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    for v in (i / 255 for i in range(256))
)


def color_order(key):
    color = QColor(key)
    r, g, b, _ = color.getRgb()
    luminance = 0.2126 * _LINEAR[r] + 0.7152 * _LINEAR[g] + 0.0722 * _LINEAR[b]
    # Keep near-grays together and center the first 15-degree hue band on red.
    spread = max(r, g, b) - min(r, g, b)
    family = -1 if spread <= 8 else (color.hue() + 7) % 360 // 15
    return family, luminance, r, g, b


def color_groups(counts, distance):
    """Seed groups with common shades and bound each member's CIELAB distance."""
    if not distance or not counts:
        return {key: [key] for key in counts}
    keys = sorted(counts, key=lambda key: (-counts[key], key))
    rgb = np.frombuffer(bytes.fromhex("".join(k[1:] for k in keys)), np.uint8)
    lab = cv2.cvtColor(rgb.reshape(-1, 1, 3).astype("f") / 255, cv2.COLOR_RGB2Lab)
    points = lab.reshape(-1, 3)
    tree = cKDTree(points)
    taken = set()
    groups = {}
    for i, key in enumerate(keys):
        if i not in taken:
            neighbors = set(tree.query_ball_point(points[i], distance)) - taken
            groups[key] = [keys[j] for j in neighbors]
            taken.update(neighbors)
    return groups


class Colors(FilterPanel):
    media_key = "color_keys"

    def __init__(self, distance=12):
        super().__init__("color")
        self.palettes = {}
        self.counts = Counter()
        self.members = {}
        self.representative = {}
        self.search.setPlaceholderText("Find a color by hex code…")
        controls = QHBoxLayout()
        self.layout().insertLayout(1, controls)
        controls.addWidget(QLabel("Color distance"))
        slider = QSlider(Qt.Horizontal)
        self.distance = QSpinBox()
        for widget in (slider, self.distance):
            widget.setRange(0, 50)
            widget.setValue(distance)
            widget.setAccessibleName("Color distance")
            widget.setToolTip("Maximum CIELAB distance from the displayed swatch.")
            controls.addWidget(widget)
        slider.valueChanged.connect(self.distance.setValue)
        self.distance.valueChanged.connect(slider.setValue)
        self.distance.valueChanged.connect(self.change_distance)

    def set_index(self, palettes):
        self.palettes = palettes
        self.counts = Counter()
        for palette, files in palettes.items():
            for key in palette:
                self.counts[key] += files
        self.regroup()

    def change_distance(self):
        self.regroup()
        if self.included or self.excluded:
            self.changed.emit()

    def regroup(self):
        self.members = color_groups(self.counts, self.distance.value())
        self.representative = {
            shade: key for key, shades in self.members.items() for shade in shades
        }
        self.excluded = self.group_keys(self.excluded)
        self.included = self.group_keys(self.included) - self.excluded
        index = Counter()
        for palette, files in self.palettes.items():
            for key in self.group_keys(palette):
                index[key] += files
        super().set_index({key: index[key] for key in sorted(index, key=color_order)})

    def group_keys(self, keys):
        return {self.representative[k] for k in keys if k in self.representative}

    def shades(self, groups):
        return frozenset(shade for key in groups for shade in self.members[key])

    def search_text(self, key):
        return " ".join(self.members[key])

    def selected_keys(self):
        return sorted(self.group_keys(super().selected_keys()), key=color_order)

    def active_keys(self):
        return sorted(self.included | self.excluded, key=color_order)

    def caption(self, key):
        return f"{key} ({self.index[key]})"

    def decoration(self, key):
        return QColor(key)


class Labels(FilterPanel):
    requested = Signal(int, str, str, object)
    models_changed = Signal()

    def __init__(self, data, enabled, current, settings):
        super().__init__("label", show_mode=False)
        self.data = data
        self.manager = None
        self.processing = False
        self.packing = False
        self.pose_models = POSE_MODELS.copy()
        self.filters = {}
        if settings is not None:
            self.pose_models.update(settings.value("poses/customModels", [], type=list))
            settings.beginGroup("labels/filters")
            for name in settings.childGroups():
                self.filters[name] = (
                    set(settings.value(f"{name}/included", type=list)),
                    set(settings.value(f"{name}/excluded", type=list)),
                )
            settings.endGroup()
        self.detector = QComboBox()
        self.detector.setAccessibleName("YOLO label model")
        self.detector.setToolTip(
            "Used for label detection in all folders or on the selected file. New models download on first use. Labels from earlier models are kept."
        )
        self.layout().insertWidget(0, self.detector)
        self.manage = QPushButton("Manage YOLO")
        self.manage.clicked.connect(self.manage_models)
        self.layout().insertWidget(1, self.manage)
        self.run_all = QPushButton("Detect Labels")
        self.run_all.setToolTip("Detect labels in enabled source folders using the selected model.")
        self.run = QPushButton("Label selected media")
        self.run.setToolTip(
            "Run YOLO on the selected image or all sampled video frames"
        )
        self.run.setEnabled(False)
        self.layout().addWidget(self.run)
        self.layout().addWidget(self.run_all)
        self.run.clicked.connect(self.label_selected)
        self.detector.currentIndexChanged.connect(self.select_model)
        self.set_models(enabled, current)

    def set_models(self, enabled, current):
        self.enabled = enabled
        self.label_models = [name for name in enabled if name not in self.pose_models]
        with QSignalBlocker(self.detector):
            self.detector.clear()
            for name, title in detectors(self.data).items():
                if name in self.label_models:
                    self.detector.addItem(title, name)
            if self.label_models:
                self.detector.setCurrentIndex(self.detector.findData(current) if current in self.label_models else 0)
        self.detector.setEnabled(bool(self.label_models))
        self.detector.setPlaceholderText("No models enabled")
        self.select_model()

    def select_model(self):
        name = self.detector.currentData()
        self.included, self.excluded = self.filters.get(name, (set(), set()))
        self.update_run()
        self.apply_filters()

    def apply_filters(self):
        self.filters[self.detector.currentData()] = self.included, self.excluded
        super().apply_filters()

    def manage_models(self):
        if self.manager is None:
            self.manager = ManageYolo(self.data, self.enabled, self)
            self.manager.accepted.connect(self.save_manager)
            self.manager.finished.connect(self.release_manager)
            self.manager.idle.connect(self.release_manager)
        self.manager.show()
        self.manager.raise_()
        self.manager.activateWindow()

    def save_manager(self):
        self.pose_models = self.manager.pose_models.copy()
        self.set_models(self.manager.enabled_models(), self.detector.currentData())
        self.models_changed.emit()

    def release_manager(self):
        if not self.manager.isVisible() and not self.manager.busy():
            self.manager.deleteLater()
            self.manager = None

    def label_selected(self):
        self.run.setEnabled(False)
        self.requested.emit(
            self.media["media"],
            self.media["path"],
            self.media["kind"],
            self.yolo.run(self.detector.currentData()),
        )

    def set_index(self, index):
        self.index = dict(sorted(index.items(), key=lambda pair: (-pair[1]["count"], pair[0])))
        self.populate()

    def visible_keys(self):
        yield from self.index
        yield from sorted((self.included | self.excluded) - self.index.keys())

    def selected(self, item):
        super().selected(item)
        self.update_run()

    def update_run(self):
        self.run_all.setEnabled(bool(self.label_models) and not self.processing and not self.packing)
        done = (
            self.media is not None
            and self.detector.currentData() in self.media["complete_models"]
        )
        self.run.setText(
            "Already labeled with this model" if done else "Label selected media"
        )
        self.run.setEnabled(bool(self.label_models) and self.media is not None and not done and not self.packing)

    def caption(self, key):
        count = self.index[key]["count"] if key in self.index else 0
        return f"{key} ({count})"

    def decoration(self, key):
        if key in self.index:
            return thumbnail(self.index[key]["thumb"])
