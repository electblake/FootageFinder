"""Casting-style include and exclude controls for YOLO detections."""

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .grid import exclusion_brush, thumbnail


class LabelList(QListWidget):
    toggled = Signal(str, bool)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            item = self.itemAt(event.position().toPoint())
            if item:
                self.toggled.emit(
                    item.data(Qt.UserRole), bool(event.modifiers() & Qt.ControlModifier)
                )
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Space, Qt.Key_Return) and self.currentItem():
            self.toggled.emit(
                self.currentItem().data(Qt.UserRole),
                bool(event.modifiers() & Qt.ControlModifier),
            )
            return
        super().keyPressEvent(event)


class Labels(QWidget):
    changed = Signal()
    requested = Signal(int, str, str)

    def __init__(self):
        super().__init__()
        self.included = set()
        self.excluded = set()
        self.index = [{}, {}]
        self.media = None
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("YOLOv8n · Open Images V7"))
        self.mode = QComboBox()
        self.mode.addItems(["All labels", "Selected media", "Active filters"])
        layout.addWidget(self.mode)
        self.frames = QCheckBox("Include later video frames")
        self.frames.setToolTip(
            "Off uses the video thumbnail. On also includes frames sampled every five seconds."
        )
        layout.addWidget(self.frames)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Find a label…")
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.list = LabelList()
        self.list.setIconSize(QSize(52, 42))
        self.list.setSelectionMode(QListWidget.MultiSelection)
        layout.addWidget(self.list, 1)
        self.summary = QLabel()
        layout.addWidget(self.summary)
        hint = QLabel(
            "Click to include any matching label. Ctrl+click to exclude. Click again to undo."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.invert = QPushButton("Invert filters")
        self.clear = QPushButton("Clear filters")
        actions.addWidget(self.invert)
        actions.addWidget(self.clear)
        self.run = QPushButton("Label selected media")
        self.run.setToolTip("Run YOLO on the selected image or saved video thumbnail")
        self.run.setEnabled(False)
        layout.addWidget(self.run)
        self.mode.currentIndexChanged.connect(self.populate)
        self.search.textChanged.connect(self.populate)
        self.frames.toggled.connect(self.source_changed)
        self.list.toggled.connect(self.toggle)
        self.clear.clicked.connect(self.clear_filters)
        self.invert.clicked.connect(self.swap)
        self.run.clicked.connect(self.label_selected)

    def label_selected(self):
        self.run.setEnabled(False)
        self.requested.emit(self.media["media"], self.media["path"], self.media["kind"])

    def set_index(self, index):
        self.index = index
        self.reconcile()

    def reconcile(self):
        available = self.index[self.frames.isChecked()]
        self.included.intersection_update(available)
        self.excluded.intersection_update(available)
        self.populate()

    def source_changed(self):
        self.reconcile()
        self.changed.emit()

    def selected(self, item):
        self.media = item
        self.run.setEnabled(bool(item))
        if self.mode.currentIndex() == 1:
            self.populate()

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

    def populate(self):
        scroll = self.list.verticalScrollBar()
        offset = scroll.value()
        self.list.clear()
        frames = self.frames.isChecked()
        entries = self.index[frames]
        term = self.search.text().casefold()
        mode = self.mode.currentIndex()
        for label, entry in sorted(
            entries.items(), key=lambda pair: (-pair[1]["count"], pair[0])
        ):
            if term not in label.casefold():
                continue
            if mode == 2 and label not in self.included and label not in self.excluded:
                continue
            if mode == 1:
                if not self.media or label not in self.media["detections"]:
                    continue
                score = self.media["detections"][label][frames]
                if score is None:
                    continue
                caption = f"{label} · {score:.0%}"
                blob = self.media["thumb"]
            else:
                caption = f"{label} · {entry['count']}"
                blob = entry["thumb"]
            if label in self.excluded:
                caption += " · Excluded"
            item = QListWidgetItem(thumbnail(blob), caption, self.list)
            item.setData(Qt.UserRole, label)
            item.setSelected(label in self.included)
            if label in self.excluded:
                item.setBackground(exclusion_brush(Qt.BackgroundRole))
                item.setForeground(exclusion_brush(Qt.ForegroundRole))
        scroll.setValue(offset)
        self.summary.setText(
            f"{self.list.count()} labels · {len(self.included)} included · {len(self.excluded)} excluded"
        )
        self.invert.setEnabled(bool(self.included or self.excluded))
        self.clear.setEnabled(self.invert.isEnabled())
