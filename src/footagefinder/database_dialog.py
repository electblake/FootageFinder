"""Interactive storage and maintenance for the active catalog."""

from functools import partial

from PySide6.QtCore import QLocale, Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QGridLayout, QHBoxLayout,
    QLabel, QMessageBox, QPushButton, QVBoxLayout,
)

from .cache import MAINTENANCE, TABLES, UPDATES


class ManageDatabase(QDialog):
    inspect_requested = Signal()
    clear_requested = Signal(str)
    maintenance_requested = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Manage Database")
        self.setAttribute(Qt.WA_DeleteOnClose)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.path = QLabel()
        self.path.setTextFormat(Qt.PlainText)
        self.path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        form.addRow("Database path", self.path)
        self.measurements = []
        for title in ("Database file", "Write-ahead log", "Reusable space"):
            label = QLabel()
            form.addRow(title, label)
            self.measurements.append(label)

        grid = QGridLayout()
        layout.addLayout(grid)
        grid.addWidget(QLabel("Cached data"), 0, 0)
        grid.addWidget(QLabel("Disk usage"), 0, 1, Qt.AlignRight)
        grid.setColumnStretch(0, 1)
        self.sizes = {}
        self.clear_buttons = {}
        for row, name in enumerate((*TABLES, UPDATES), 1):
            grid.addWidget(QLabel(name), row, 0)
            size = self.sizes[name] = QLabel()
            size.setAccessibleName(f"{name} disk usage")
            grid.addWidget(size, row, 1, Qt.AlignRight)
            button = self.clear_buttons[name] = QPushButton("Clear")
            button.setAutoDefault(False)
            button.setAccessibleName(f"Clear {name.lower()}")
            button.clicked.connect(partial(self.clear_cache, name))
            grid.addWidget(button, row, 2)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.actions = {}
        for name in MAINTENANCE:
            button = self.actions[name] = QPushButton(name)
            button.clicked.connect(partial(self.maintain, name))
            actions.addWidget(button)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.refresh = self.buttons.addButton("Refresh", QDialogButtonBox.ActionRole)
        self.buttons.rejected.connect(self.reject)
        self.refresh.clicked.connect(self.inspect)
        layout.addWidget(self.buttons)
        self.inspect_requested.connect(parent.indexer.inspect_caches)
        self.clear_requested.connect(parent.indexer.clear_cache)
        self.maintenance_requested.connect(parent.indexer.maintain_database)
        parent.indexer.cache_sizes_ready.connect(self.show_sizes)
        self.inspect()

    def start(self, status):
        self.busy = True
        self.status.setText(status)
        self.status.show()
        for button in (*self.clear_buttons.values(), *self.actions.values(), self.buttons):
            button.setEnabled(False)

    def inspect(self):
        self.start("Measuring disk usage…")
        self.inspect_requested.emit()

    def maintain(self, name):
        self.start(name + "…")
        self.maintenance_requested.emit(name)

    def clear_cache(self, name):
        message = f"Clear {name.lower()}? This cannot be undone."
        if QMessageBox.question(self, "Clear cache", message, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) == QMessageBox.Yes:
            self.start(f"Clearing {name.lower()}…")
            self.clear_requested.emit(name)

    def show_sizes(self, storage, result):
        path, measurements, sizes, removable = storage
        self.path.setText(str(path))
        for label, count in zip(self.measurements, measurements, strict=True):
            self.show_bytes(label, count)
        for name, count in sizes.items():
            self.show_bytes(self.sizes[name], count)
        for name, button in self.clear_buttons.items():
            button.setEnabled(name in removable)
        for button in (*self.actions.values(), self.buttons):
            button.setEnabled(True)
        self.status.setText(result)
        self.status.setVisible(bool(result))
        self.busy = False

    @staticmethod
    def show_bytes(label, count):
        label.setText(QLocale().formattedDataSize(count))
        label.setToolTip(f"{count:,} bytes")

    def reject(self):
        if not self.busy:
            super().reject()
