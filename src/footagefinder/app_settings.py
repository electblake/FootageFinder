"""Application-wide cache preferences and storage usage."""

from functools import partial

from PySide6.QtCore import QLocale, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGridLayout, QGroupBox,
    QLabel, QMessageBox, QPushButton, QSpinBox, QVBoxLayout,
)

from .cache import FACES, TABLES, UPDATES
from .catalog import FRAME_QUALITY
from .file_drag import DECISION


class ApplicationSettings(QDialog):
    clear_requested = Signal(str)
    inspect_requested = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Application Settings")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setMinimumWidth(510)
        layout = QVBoxLayout(self)
        self.reset_drag = QPushButton("Forget drag-and-drop decision")
        self.reset_drag.setEnabled(parent.settings.contains(DECISION))
        self.reset_drag.clicked.connect(self.forget_drag)
        layout.addWidget(self.reset_drag)
        cache = QGroupBox("Cache")
        layout.addWidget(cache)
        body = QVBoxLayout(cache)
        form = QFormLayout()
        body.addLayout(form)
        source = parent.sources
        self.frames = QSpinBox()
        self.frames.setRange(source.frame_count.minimum(), source.frame_count.maximum())
        self.frames.setValue(source.frame_count.value())
        self.frames.setToolTip(source.frame_count.toolTip())
        form.addRow("Frames per video", self.frames)
        self.quality = QComboBox()
        self.quality.addItems(list(FRAME_QUALITY))
        self.quality.setCurrentText(source.frame_quality.currentText())
        self.quality.setToolTip(source.frame_quality.toolTip())
        form.addRow("Saved analysis frame quality", self.quality)
        body.addWidget(QLabel("Refresh Media applies the frame count. Quality applies to new frames."))

        grid = QGridLayout()
        body.addLayout(grid)
        grid.addWidget(QLabel("<b>Cached data</b>"), 0, 0)
        grid.addWidget(QLabel("<b>Disk usage</b>"), 0, 1, Qt.AlignRight)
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
            button.setEnabled(False)
            button.clicked.connect(partial(self.clear_cache, name))
            grid.addWidget(button, row, 2)

        note = QLabel("Clear takes effect immediately, even if you cancel. Frames with named "
                      "faces keep their face detections. Sizes include database indexes.")
        note.setWordWrap(True)
        body.addWidget(note)
        self.status = QLabel("Measuring disk usage…")
        body.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.clearing = False
        self.inspect_requested.connect(parent.indexer.inspect_caches)
        self.clear_requested.connect(parent.indexer.clear_cache)
        parent.indexer.cache_sizes_ready.connect(self.show_sizes)
        self.inspect_requested.emit()

    def forget_drag(self):
        self.parentWidget().settings.remove(DECISION)
        self.reset_drag.setEnabled(False)

    def show_sizes(self, sizes, unnamed_runs):
        for name, count in sizes.items():
            label = self.sizes[name]
            label.setText(QLocale().formattedDataSize(count))
            label.setToolTip(f"{count:,} bytes")
            self.clear_buttons[name].setEnabled(unnamed_runs if name == FACES else count > 0)
        self.clearing = False
        self.buttons.setEnabled(True)
        self.status.clear()

    def clear_cache(self, name):
        message = f"Clear {name.lower()}? This cannot be undone."
        if name == "Video analysis frames":
            message += "\nRefresh Media to rebuild frames and show saved video detections again."
        if QMessageBox.question(self, "Clear cache", message, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) == QMessageBox.Yes:
            self.clearing = True
            self.status.setText(f"Clearing {name.lower()}…")
            self.buttons.setEnabled(False)
            for button in self.clear_buttons.values():
                button.setEnabled(False)
            self.clear_requested.emit(name)

    def reject(self):
        if not self.clearing:
            super().reject()

    def accept(self):
        window = self.parentWidget()
        window.sources.frame_count.setValue(self.frames.value())
        window.sources.frame_quality.setCurrentText(self.quality.currentText())
        window.save_frame_preferences()
        window.settings.sync()
        super().accept()
