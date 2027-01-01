"""Application-wide preferences."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QPushButton, QSpinBox, QVBoxLayout,
)

from .catalog import FRAME_QUALITY
from .file_drag import DECISION


class ApplicationSettings(QDialog):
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
        form = QFormLayout()
        layout.addLayout(form)
        analysis = parent.frame_analysis
        self.frames = QSpinBox()
        self.frames.setRange(analysis.frame_count.minimum(), analysis.frame_count.maximum())
        self.frames.setValue(analysis.frame_count.value())
        self.frames.setToolTip(analysis.frame_count.toolTip())
        form.addRow("Frames per video", self.frames)
        self.quality = QComboBox()
        self.quality.addItems(list(FRAME_QUALITY))
        self.quality.setCurrentText(analysis.frame_quality.currentText())
        self.quality.setToolTip(analysis.frame_quality.toolTip())
        form.addRow("Saved analysis frame quality", self.quality)
        self.grid_limit = QSpinBox()
        self.grid_limit.setRange(64, 8192)
        self.grid_limit.setValue(parent.grid.cards.display_limit)
        form.addRow("Grid display limit", self.grid_limit)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def forget_drag(self):
        self.parentWidget().settings.remove(DECISION)
        self.reset_drag.setEnabled(False)

    def accept(self):
        window = self.parentWidget()
        window.frame_analysis.frame_count.setValue(self.frames.value())
        window.frame_analysis.frame_quality.setCurrentText(self.quality.currentText())
        window.grid.set_display_limit(self.grid_limit.value())
        window.settings.setValue("grid/displayLimit", self.grid_limit.value())
        window.save_frame_preferences()
        window.settings.sync()
        super().accept()
