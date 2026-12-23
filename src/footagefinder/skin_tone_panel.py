from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDoubleSpinBox, QFormLayout, QHBoxLayout, QPushButton, QSlider, QSpinBox,
    QToolButton, QWidget,
)

from .grid import thumbnail
from .labels import FilterPanel
from .skin_tones import CHART_ALIASES, MAX_DISTANCE, SWATCHES, TIE_MARGIN, Sampling


class SkinTones(FilterPanel):
    def __init__(self, preference):
        super().__init__("skin tone")
        actions = QHBoxLayout()
        self.run_all = QPushButton("Detect Skin Tones")
        self.manage = QPushButton("Manage YOLO")
        actions.addWidget(self.run_all)
        actions.addWidget(self.manage)
        self.layout().insertLayout(0, actions)
        self.options = QToolButton()
        self.options.setText("Options")
        self.options.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.options.setArrowType(Qt.RightArrow)
        self.options.setCheckable(True)
        self.layout().insertWidget(1, self.options)
        self.fields = QWidget()
        self.fields.hide()
        self.layout().insertWidget(2, self.fields)
        self.options.toggled.connect(self.fields.setVisible)
        self.options.toggled.connect(
            lambda opened: self.options.setArrowType(Qt.DownArrow if opened else Qt.RightArrow)
        )
        form = QFormLayout(self.fields)
        form.setContentsMargins(0, 0, 0, 0)
        line = QHBoxLayout()
        self.maximum = QDoubleSpinBox()
        self.maximum.setRange(0, 100)
        self.maximum.setDecimals(1)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 1000)
        for widget in (self.slider, self.maximum):
            widget.setAccessibleName("Maximum color distance (ΔE76)")
            widget.setToolTip("Smaller values require a closer match. Distant colors get no match.")
            line.addWidget(widget)
        self.slider.valueChanged.connect(lambda n: self.maximum.setValue(n / 10))
        self.maximum.valueChanged.connect(lambda n: self.slider.setValue(round(n * 10)))
        self.maximum.setValue(preference("skin/maximum", MAX_DISTANCE))
        form.addRow("Max ΔE76", line)
        self.margin = QDoubleSpinBox()
        self.margin.setRange(0, 100)
        self.margin.setSingleStep(.1)
        self.margin.setValue(preference("skin/margin", TIE_MARGIN))
        self.margin.setToolTip("Zero keeps only the closest swatch. Extra filter matches must also meet Max ΔE76.")
        form.addRow("Near-tie margin", self.margin)
        self.maximum.valueChanged.connect(self.changed)
        self.margin.valueChanged.connect(self.changed)
        self.confidence = QDoubleSpinBox()
        self.confidence.setRange(.01, .99)
        self.confidence.setSingleStep(.05)
        self.confidence.setValue(preference("skin/confidence", Sampling.confidence))
        form.addRow("Face mask confidence", self.confidence)
        self.minimum = QSpinBox()
        self.minimum.setRange(1, 1000000)
        self.minimum.setValue(preference("skin/minimum", Sampling.minimum))
        form.addRow("Min. usable pixels", self.minimum)
        for control in (self.confidence, self.minimum):
            control.setToolTip("Run Detect Skin Tones again to apply this setting.")
        self.set_matches({}, {})

    def sampling(self):
        return Sampling(self.confidence.value(), self.minimum.value())

    def save(self, settings):
        for key in ("maximum", "margin", "confidence", "minimum"):
            settings.setValue(f"skin/{key}", getattr(self, key).value())

    def reset_matching(self):
        self.maximum.setValue(MAX_DISTANCE)
        self.margin.setValue(TIE_MARGIN)

    def set_matches(self, counts, portraits):
        self.matched_portraits = portraits
        self.index = dict(sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])))
        self.populate()

    def visible_keys(self):
        return (tone for tone, count in self.index.items() if count > 0)

    def caption(self, key):
        return f"{key} ({self.index[key]})"

    def search_text(self, key):
        category, _ = key.rsplit(" ", 1)
        return f"{key} {CHART_ALIASES[category]} {SWATCHES[key]}"

    def decoration(self, key):
        if key in self.matched_portraits:
            return thumbnail(self.matched_portraits[key])
