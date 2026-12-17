from collections import Counter

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .labels import FilterControls, FilterList, FilterModel
from .quality import SECTIONS, QualityFilter


class Quality(FilterControls):
    def __init__(self):
        super().__init__()
        self.counts = Counter()
        layout = QVBoxLayout(self)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        body = QWidget()
        sections = QVBoxLayout(body)
        sections.setContentsMargins(0, 0, 0, 0)
        self.scroll.setWidget(body)
        layout.addWidget(self.scroll)
        self.lists = {}
        for title, keys in SECTIONS.items():
            group = QGroupBox(title)
            sections.addWidget(group)
            rows = QVBoxLayout(group)
            view = FilterList()
            self.lists[title] = view
            model = FilterModel(self)
            model.keys = list(keys)
            view.setModel(model)
            view.setSelectionMode(FilterList.NoSelection)
            view.setUniformItemSizes(True)
            view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            view.toggled.connect(self.toggle)
            rows.addWidget(view)
        self.lists["Quality Presets"].setToolTip(
            "Estimated from video bits per pixel per frame and codec. "
            "Low-motion clips can look good at low bitrates."
        )
        form = QFormLayout()
        bitrate_layout = self.lists["Video Bitrate"].parentWidget().layout()
        bitrate_layout.addLayout(form)
        self.minimum = QDoubleSpinBox()
        self.maximum = QDoubleSpinBox()
        for label, spin in (("Minimum", self.minimum), ("Maximum", self.maximum)):
            spin.setRange(0, 100000)
            spin.setDecimals(3)
            spin.setSpecialValueText("Any")
            spin.setSuffix(" Mbps")
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(self.range_changed)
            form.addRow(label, spin)
        self.outside = QCheckBox("Exclude custom range")
        self.outside.toggled.connect(self.apply_filters)
        bitrate_layout.addWidget(self.outside)
        sections.addStretch()
        hint = QLabel(
            "Click to include. Ctrl+click to exclude. Match any within a section and all across sections."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.invert = QPushButton("Invert filters")
        self.clear = QPushButton("Clear filters")
        actions.addWidget(self.invert)
        actions.addWidget(self.clear)
        self.invert.clicked.connect(self.swap)
        self.clear.clicked.connect(self.clear_filters)
        self.populate()

    def caption(self, key):
        return f"{key}  ·  {self.counts[key]:,}"

    def decoration(self, key):
        return None

    def has_range(self):
        return bool(self.minimum.value() or self.maximum.value())

    def range_changed(self):
        if not self.has_range():
            with QSignalBlocker(self.outside):
                self.outside.setChecked(False)
        self.apply_filters()

    def populate(self):
        for view in self.lists.values():
            model = view.model()
            model.dataChanged.emit(model.index(0), model.index(model.rowCount() - 1))
            view.setFixedHeight(
                view.sizeHintForRow(0) * model.rowCount() + 2 * view.frameWidth()
            )
        self.outside.setEnabled(self.has_range())
        active = bool(self.included or self.excluded or self.has_range())
        self.clear.setEnabled(active)
        self.invert.setEnabled(active)

    def swap(self):
        if self.has_range():
            with QSignalBlocker(self.outside):
                self.outside.toggle()
        super().swap()

    def clear_filters(self):
        with (
            QSignalBlocker(self.minimum),
            QSignalBlocker(self.maximum),
            QSignalBlocker(self.outside),
        ):
            self.minimum.setValue(0)
            self.maximum.setValue(0)
            self.outside.setChecked(False)
        super().clear_filters()

    def query(self):
        return QualityFilter(
            tuple(
                frozenset(selected)
                for keys in SECTIONS.values()
                if (selected := self.included.intersection(keys))
            ),
            frozenset(self.excluded),
            round(self.minimum.value() * 1e6),
            round(self.maximum.value() * 1e6),
            self.outside.isChecked(),
        )
