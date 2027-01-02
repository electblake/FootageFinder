"""Application-wide preferences."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QGroupBox, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QPushButton, QSpinBox, QVBoxLayout,
)

from .catalog import FRAME_QUALITY
from .file_drag import DECISION
from . import power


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
        self.power_saving = QCheckBox("Disable Windows power saving for FootageFinder")
        self.power_saving.setChecked(parent.preference(power.PREFERENCE,True))
        form.addRow(self.power_saving)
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
        self.history_limit = QSpinBox()
        self.history_limit.setRange(0, 2_147_483_647)
        self.history_limit.setValue(parent.search.limit)
        form.addRow("History limit", self.history_limit)
        self.clear_searches = QPushButton("Clear recent searches")
        self.clear_searches.clicked.connect(parent.search.clear_history)
        form.addRow(self.clear_searches)
        sources = QGroupBox("Source folders")
        source_form = QFormLayout(sources)
        self.scan_display = QComboBox()
        self.scan_display.addItems(["Percentage","Counts"])
        self.scan_display.setCurrentText(parent.preference("sources/scanDisplay","Percentage"))
        source_form.addRow("Scan and Display",self.scan_display)
        layout.addWidget(sources)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def forget_drag(self):
        self.parentWidget().settings.remove(DECISION)
        self.reset_drag.setEnabled(False)

    def accept(self):
        window = self.parentWidget()
        window.search.set_limit(self.history_limit.value())
        window.frame_analysis.frame_count.setValue(self.frames.value())
        window.frame_analysis.frame_quality.setCurrentText(self.quality.currentText())
        if self.power_saving.isChecked() != window.preference(power.PREFERENCE,True):
            window.settings.setValue(power.PREFERENCE,self.power_saving.isChecked())
            window.apply_power_preference()
        mode = self.scan_display.currentText()
        window.settings.setValue("sources/scanDisplay",mode)
        window.sources.set_count_mode(mode)
        window.save_frame_preferences()
        window.settings.sync()
        super().accept()
