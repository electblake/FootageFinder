"""Prompt management and clip filters for CLAP."""

import json
from collections import Counter

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from .labels import FilterPanel

DEFAULT_LABELS = {
    "Talking": "speech",
    "Music": "music",
    "Laughter": "laughter",
    "Applause": "applause",
}


class ManageAudio(QDialog):
    def __init__(self, labels, parent):
        super().__init__(parent)
        self.setWindowTitle("Manage Audio Model")
        self.resize(510, 340)
        layout = QVBoxLayout(self)
        intro = QLabel(
            "CLAP compares each clip with your prompts. Double-click a cell to edit it. "
            "Use short descriptions such as “people cheering”. Run Detect Audio again "
            "after adding, changing or deleting prompts."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Label", "Prompt"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        layout.addWidget(self.table)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        add = QPushButton("Add Label")
        delete = QPushButton("Delete Label")
        actions.addWidget(add)
        actions.addWidget(delete)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        actions.addWidget(buttons, 1)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.save = buttons.button(QDialogButtonBox.Save)
        for name, prompt in labels.items():
            self.insert(name, prompt)
        add.clicked.connect(self.add_label)
        delete.clicked.connect(lambda: self.table.removeRow(self.table.currentRow()))
        self.table.itemSelectionChanged.connect(
            lambda: delete.setEnabled(bool(self.table.selectedItems()))
        )
        delete.setEnabled(False)
        self.table.itemChanged.connect(self.update_save)
        self.table.model().rowsRemoved.connect(self.update_save)

    def insert(self, name, prompt):
        row = self.table.rowCount()
        self.table.insertRow(row)
        label = QTableWidgetItem(name)
        label.setData(Qt.UserRole, name)
        self.table.setItem(row, 0, label)
        self.table.setItem(row, 1, QTableWidgetItem(prompt))

    def add_label(self):
        with QSignalBlocker(self.table):
            self.insert("", "")
        self.update_save()
        row = self.table.rowCount() - 1
        self.table.setCurrentCell(row, 0)
        self.table.editItem(self.table.item(row, 0))

    def labels(self):
        return {
            self.table.item(row, 0).text().strip(): self.table.item(row, 1).text().strip()
            for row in range(self.table.rowCount())
        }

    def selected_names(self, selection):
        return {
            item.text().strip()
            for row in range(self.table.rowCount())
            if (item := self.table.item(row, 0)).data(Qt.UserRole) in selection
        }

    def update_save(self):
        labels = self.labels()
        self.save.setEnabled(
            all(labels) and all(labels.values())
            and len(set(labels.values())) == len(labels) == self.table.rowCount()
        )


class Audio(FilterPanel):
    def __init__(self, settings):
        super().__init__("sound")
        self.settings = settings
        self.labels = DEFAULT_LABELS.copy()
        self.scores = []
        self.file_counts = None
        self.manage = QPushButton("Manage Audio Model")
        self.manage.clicked.connect(self.manage_labels)
        self.layout().insertWidget(0, self.manage)
        row = QHBoxLayout()
        row.addWidget(QLabel("Minimum score"))
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(0, 1)
        self.threshold.setSingleStep(0.05)
        self.threshold.setValue(0.5)
        self.threshold.setAccessibleName("Minimum audio score")
        row.addWidget(self.threshold)
        self.layout().insertLayout(1, row)
        self.run_all = QPushButton("Detect Audio")
        self.run_all.setToolTip("Classify video audio in enabled source folders using CLAP on CPU.")
        self.layout().addWidget(self.run_all)
        if settings is not None:
            if settings.contains("audio/labels"):
                self.labels = json.loads(settings.value("audio/labels"))
            self.threshold.setValue(settings.value("audio/threshold", 0.5, type=float))
        self.threshold.valueChanged.connect(self.reapply)
        self.reapply()

    def manage_labels(self):
        dialog = ManageAudio(self.labels, self)
        if dialog.exec():
            self.included = dialog.selected_names(self.included)
            self.excluded = dialog.selected_names(self.excluded)
            self.labels = dialog.labels()
            if self.settings is not None:
                self.settings.setValue("audio/labels", json.dumps(self.labels))
            self.reapply()
        dialog.deleteLater()

    def reapply(self):
        self.run_all.setEnabled(bool(self.labels))
        self.set_scores(self.scores, self.file_counts)
        self.changed.emit()

    def set_scores(self, scores, file_counts=None):
        self.file_counts = file_counts
        self.scores = scores
        self.matches = {name: set() for name in self.labels}
        counts = Counter()
        prompts = set(self.labels.values())
        threshold = self.threshold.value()
        for media, values in scores:
            # CLAP normalizes over the whole candidate set.
            if values.keys() == prompts:
                for name, prompt in self.labels.items():
                    if values[prompt] >= threshold:
                        self.matches[name].add(media)
                        counts[name] += file_counts[media] if file_counts is not None else 1
        self.set_index({name: counts[name] for name in self.labels})

    def media(self, labels):
        return frozenset().union(*(self.matches[name] for name in labels))

    def caption(self, key):
        return f"{key} ({self.index[key]})"

    def decoration(self, key):
        return None
