"""Casting-style include and exclude controls for YOLO detections and palette colors."""

from collections import Counter

import cv2
import numpy as np
from PySide6.QtCore import QAbstractListModel, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QCheckBox,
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
from .thumbnail_controls import ThumbnailControls
from .models import BUILTINS, POSE_MODELS
from .yolo import ManageYolo, detectors, model_details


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
        if role == Qt.ToolTipRole and isinstance(panel, GroupedShadeFilters):
            return panel.search_text(key)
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
        self.set_filter(label, exclude, toggle=True)

    def set_filter(self, label, exclude, *, toggle=False):
        self.change_filter(label, exclude, toggle=toggle)
        self.apply_filters()

    def set_filters(self, labels, exclude):
        for label in labels:
            self.change_filter(label, exclude)
        self.apply_filters()

    def change_filter(self, label, exclude, *, toggle=False):
        target, other = (
            (self.excluded, self.included)
            if exclude
            else (self.included, self.excluded)
        )
        other.discard(label)
        if toggle and label in target:
            target.remove(label)
        else:
            target.add(label)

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
    def __init__(self, noun):
        super().__init__()
        self.index = {}
        layout = QVBoxLayout(self)
        self.summary = QLabel()
        header = QHBoxLayout()
        header.addWidget(self.summary)
        layout.addLayout(header)
        self.search = QLineEdit()
        self.search.setPlaceholderText(f"Find a {noun}…")
        self.search.setClearButtonEnabled(True)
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

    def search_text(self, key):
        return key

    def visible_keys(self):
        return self.index.keys()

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
        super().__init__("cluster")
        self.list.setViewMode(QListView.IconMode)
        self.list.setResizeMode(QListView.Adjust)
        self.list.setMovement(QListView.Static)
        self.list.setIconSize(QSize(92, 100))
        self.list.setGridSize(QSize(108, 152))
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.thumbnails = ThumbnailControls([self.list])
        self.layout().insertLayout(0, self.thumbnails)
        self.thumbnails.sort.currentTextChanged.connect(self.populate)
        self.settings = settings
        self.names = {}
        if settings is not None:
            settings.beginGroup("groupNames")
            self.names = {
                key: settings.value(key, type=str) for key in settings.childKeys()
            }
            settings.endGroup()
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.menu)

    def visible_keys(self):
        if self.thumbnails.sort.currentText() == "Matches":
            return sorted(self.index, key=lambda key: -self.index[key]["count"])
        return self.index.keys()

    def populate(self):
        super().populate()
        self.summary.setText(str(sum(key != "ungrouped" for key in self.model.keys)))

    def set_groups(self, index, groups):
        self.excluded = groups.resolve(self.excluded)
        self.included = groups.resolve(self.included) - self.excluded
        self.set_index(index)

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
        menu.addAction("Rename Cluster", lambda: self.rename(key, entry))
        menu.addAction("Reset name", lambda: self.save_name(key, entry, "")).setEnabled(bool(entry["aliases"]))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.list.viewport().mapToGlobal(position))

    def rename(self, key, entry):
        name, ok = QInputDialog.getText(
            self,
            "Rename Cluster",
            "Display name",
            text=entry["title"],
        )
        if ok:
            self.save_name(key, entry, name.strip())

    def save_name(self, key, entry, name):
        for anchor in entry["aliases"]:
            del self.names[anchor]
        if name:
            self.names[key] = name
        if self.settings is not None:
            for anchor in entry["aliases"]:
                self.settings.remove(f"groupNames/{anchor}")
            if name:
                self.settings.setValue(f"groupNames/{key}", name)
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
    return representative_groups(keys, points, distance)


def representative_groups(keys, points, distance):
    tree = cKDTree(points)
    taken = set()
    groups = {}
    for i, key in enumerate(keys):
        if i not in taken:
            neighbors = set(tree.query_ball_point(points[i], distance)) - taken
            groups[key] = [keys[j] for j in sorted(neighbors)]
            taken.update(neighbors)
    return groups


def distance_control(layout, position, title, value):
    row = QHBoxLayout()
    row.addWidget(QLabel(title))
    slider = QSlider(Qt.Horizontal)
    spin = QSpinBox()
    for widget in (slider, spin):
        widget.setRange(0, 50)
        widget.setValue(value)
        widget.setAccessibleName(title)
        widget.setToolTip("Maximum CIELAB distance from the displayed swatch.")
        row.addWidget(widget)
    slider.valueChanged.connect(spin.setValue)
    spin.valueChanged.connect(slider.setValue)
    layout.insertLayout(position, row)
    return spin


class Colors(FilterPanel):
    def __init__(self, distance=12):
        super().__init__("color")
        self.palettes = {}
        self.counts = Counter()
        self.members = {}
        self.representative = {}
        self.search.setPlaceholderText("Find a color by hex code…")
        self.distance = distance_control(self.layout(), 1, "Color distance", distance)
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

    def caption(self, key):
        return f"{key} ({self.index[key]})"

    def decoration(self, key):
        return QColor(key)


class YoloFilters(FilterPanel):
    available_models = staticmethod(detectors)

    def __init__(self, noun, data, settings):
        super().__init__(noun)
        self.data = data
        self.packing = False
        self.filters = {}
        if settings is not None:
            settings.beginGroup(f"{noun}s/filters")
            for name in settings.childGroups():
                self.filters[name] = (
                    set(settings.value(f"{name}/included", type=list)),
                    set(settings.value(f"{name}/excluded", type=list)),
                )
            settings.endGroup()
        self.detector = QComboBox()
        self.detector.setAccessibleName(f"YOLO {noun} model")
        self.detector.setToolTip(
            f"Used for {noun} detection in enabled source folders. "
            f"New models download on first use. {noun.title()}s from earlier models are kept."
        )
        self.layout().insertWidget(0, self.detector)
        self.manage = QPushButton("Manage YOLO")
        self.layout().insertWidget(1, self.manage)
        self.run_all = QPushButton(f"Detect {noun.title()}s")
        self.run_all.setToolTip(f"Detect {noun}s in enabled source folders using the selected model.")
        self.layout().addWidget(self.run_all)
        self.detector.currentIndexChanged.connect(self.select_model)

    def populate_models(self, models, current):
        with QSignalBlocker(self.detector):
            self.detector.clear()
            for name, title in self.available_models(self.data).items():
                if name in models:
                    self.detector.addItem(title, name)
            if self.detector.count():
                self.detector.setCurrentIndex(self.detector.findData(current) if current in models else 0)
        self.detector.setEnabled(bool(self.detector.count()))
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

    def set_index(self, index):
        self.index = dict(sorted(index.items(), key=lambda pair: (-pair[1]["count"], pair[0])))
        self.populate()

    def visible_keys(self):
        yield from self.index
        yield from sorted((self.included | self.excluded) - self.index.keys())

    def update_run(self):
        self.run_all.setEnabled(bool(self.detector.count()) and not self.packing)

    def caption(self, key):
        count = self.index[key]["count"] if key in self.index else 0
        return f"{self.search_text(key)} ({count})"

    def decoration(self, key):
        if key in self.index and self.index[key]["thumb"] is not None:
            return thumbnail(self.index[key]["thumb"])


class GroupedShadeFilters(YoloFilters):
    def add_distance(self, title, settings, setting, position):
        self.members = {}
        self.representative = {}
        value = settings.value(setting, 0, type=int) if settings is not None else 0
        self.distance = distance_control(self.layout(), position, title, value)
        self.distance.valueChanged.connect(self.regroup)

    def group_shades(self, counts, lab):
        active = self.included | self.excluded
        keys = sorted((counts.keys() | active) & lab.keys(), key=lambda k: (-counts.get(k, 0), k))
        if self.distance.value() and keys:
            self.members = representative_groups(keys, [lab[k] for k in keys], self.distance.value())
        else:
            self.members = {k: [k] for k in keys}
        self.representative = {k: rep for rep, group in self.members.items() for k in group}
        before = self.included.copy(), self.excluded.copy()
        for group in self.members.values():
            if not self.excluded.isdisjoint(group):
                self.excluded.update(group)
                self.included.difference_update(group)
            elif not self.included.isdisjoint(group):
                self.included.update(group)
        return before != (self.included, self.excluded)

    def change_filter(self, label, exclude, *, toggle=False):
        rep = self.representative.get(label, label)
        members = self.members.get(rep, (label,))
        target, other = (self.excluded, self.included) if exclude else (self.included, self.excluded)
        other.difference_update(members)
        if toggle and rep in target:
            target.difference_update(members)
        else:
            target.update(members)


class Labels(YoloFilters):
    models_changed = Signal()

    def __init__(self, data, enabled, current, settings):
        super().__init__("label", data, settings)
        self.thumbnails = ThumbnailControls([self.list])
        self.layout().insertLayout(self.layout().indexOf(self.list), self.thumbnails)
        self.thumbnails.sort.currentIndexChanged.connect(self.populate)
        self.indexes = {}
        self.confidence = QSlider(Qt.Horizontal)
        self.confidence.setRange(1, 100)
        self.confidence.setAccessibleName("Minimum confidence")
        self.confidence.setValue(settings.value("labels/confidence", 35, type=int) if settings is not None else 35)
        self.confidence_value = QLabel()
        row = QHBoxLayout()
        row.addWidget(QLabel("Minimum confidence"))
        row.addWidget(self.confidence, 1)
        row.addWidget(self.confidence_value)
        self.layout().insertLayout(2, row)
        self.confidence.valueChanged.connect(self.refilter)
        self.manager = None
        self.manage.clicked.connect(self.manage_models)
        self.pose_models = POSE_MODELS.copy()
        self.segment_models = set()
        if settings is not None:
            self.pose_models.update(settings.value("poses/customModels", [], type=list))
            self.segment_models.update(settings.value("segments/models", [], type=list))
        for name in set(enabled) - BUILTINS.keys() - self.pose_models:
            if model_details(data / name)[2] == "segment":
                self.segment_models.add(name)
            else:
                self.segment_models.discard(name)
        self.set_models(enabled, current)

    def visible_keys(self):
        keys = super().visible_keys()
        if self.thumbnails.sort.currentText() == "Matches":
            return keys
        return sorted(keys, key=str.casefold)

    def set_indexes(self, indexes):
        self.indexes = indexes
        cutoff = self.confidence.value() / 100
        self.confidence_value.setText(f"{self.confidence.value()}%")
        visible = {}
        for label, entry in indexes.get(self.detector.currentData(), {}).items():
            if "score_counts" in entry:
                count = sum(n for score, n in entry["score_counts"].items() if score > cutoff)
            else:
                count = sum(score > cutoff for score in entry["scores"])
            if count:
                visible[label] = dict(entry, count=count)
        self.set_index(visible)

    def select_model(self):
        self.set_indexes(self.indexes)
        super().select_model()

    def refilter(self):
        self.set_indexes(self.indexes)
        self.changed.emit()

    def set_models(self, enabled, current):
        self.enabled = enabled
        self.label_models = [
            name for name in enabled if name not in self.pose_models and name not in self.segment_models
        ]
        self.populate_models(self.label_models, current)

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
        self.segment_models = self.manager.segment_models.copy()
        self.set_models(self.manager.enabled_models(), self.detector.currentData())
        self.models_changed.emit()

    def release_manager(self):
        if not self.manager.isVisible() and not self.manager.busy():
            self.manager.deleteLater()
            self.manager = None


class Segments(YoloFilters):
    def __init__(self, labels, current, settings):
        super().__init__("segment", labels.data, settings)
        self.labels = labels
        self.manage.clicked.connect(labels.manage_models)
        self.ignore = QCheckBox("Ignore background and empty segments")
        self.ignore.setChecked(
            True if settings is None else settings.value("segments/ignore", True, type=bool)
        )
        self.ignore.toggled.connect(self.apply_filters)
        self.layout().insertWidget(2, self.ignore)
        self.indexes = {}
        labels.models_changed.connect(self.refresh_models)
        self.set_models(current)

    def refresh_models(self):
        self.set_models(self.detector.currentData())

    def set_models(self, current):
        self.populate_models(self.labels.segment_models.intersection(self.labels.enabled), current)

    def set_indexes(self, indexes):
        self.indexes = indexes
        self.set_index(indexes.get(self.detector.currentData(), {}))

    def select_model(self):
        self.set_indexes(self.indexes)
        super().select_model()

    def visible_keys(self):
        for key in super().visible_keys():
            if not self.ignore.isChecked() or not self.ignored(key):
                yield key

    @staticmethod
    def ignored(key):
        return key.strip().casefold() in {"", "background", "empty"}

    def apply_filters(self):
        if self.ignore.isChecked():
            for values in (self.included, self.excluded):
                values.difference_update({key for key in values if self.ignored(key)})
        super().apply_filters()

    def search_text(self, key):
        return key if key.strip() else "(blank)"
