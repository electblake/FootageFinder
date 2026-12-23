from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QPushButton, QSlider, QSpinBox,
)

from .grid import thumbnail
from .labels import FilterPanel
from .skin_tones import CHART_ALIASES, MAX_DISTANCE, SWATCHES, TIE_MARGIN, Sampling


class SkinTones(FilterPanel):
    def __init__(self, preference):
        super().__init__("skin tone")
        sheet = QPixmap(str(Path(__file__).with_name("skin-tone-portraits.jpg")))
        self.portraits = {}
        # The sheet preserves each chart row's crop proportions at twice display size.
        widths = (115, 118, 130, 139)
        for i, (name, color) in enumerate(SWATCHES.items()):
            row, column = divmod(i, 6)
            width = widths[row]
            portrait = QPixmap(width, 194)
            portrait.fill(QColor(color))
            with QPainter(portrait) as painter:
                painter.drawPixmap(0, 0, sheet.copy(column * 140, row * 176, width, 176))
            portrait.setDevicePixelRatio(2)
            self.portraits[name] = portrait
        self.list.setIconSize(QSize(70, 97))
        self.list.setUniformItemSizes(False)
        actions = QHBoxLayout()
        self.run_all = QPushButton("Detect Skin Tones")
        self.manage = QPushButton("Manage YOLO")
        actions.addWidget(self.run_all)
        actions.addWidget(self.manage)
        self.layout().insertLayout(0, actions)
        self.show_unmatched = QCheckBox("Show unmatched skin tones")
        self.show_unmatched.toggled.connect(self.populate)
        self.layout().insertWidget(2, self.show_unmatched)
        form = QFormLayout()
        self.layout().insertLayout(1, form)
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
        form.addRow(QLabel("Sampling · run Detect again to apply"))
        self.confidence = QDoubleSpinBox()
        self.confidence.setRange(.01, .99)
        self.confidence.setSingleStep(.05)
        self.confidence.setValue(preference("skin/confidence", Sampling.confidence))
        form.addRow("Face mask confidence", self.confidence)
        self.minimum = QSpinBox()
        self.minimum.setRange(1, 1000000)
        self.minimum.setValue(preference("skin/minimum", Sampling.minimum))
        form.addRow("Min. usable pixels", self.minimum)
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
        tones = sorted(SWATCHES, key=lambda tone: -counts.get(tone, 0))
        self.set_index({tone: counts.get(tone, 0) for tone in tones})

    def visible_keys(self):
        if self.show_unmatched.isChecked():
            return self.index
        return (tone for tone, count in self.index.items() if count > 0 or tone in self.included or tone in self.excluded)

    def caption(self, key):
        color = SWATCHES[key]
        rgb = ", ".join(str(int(color[i:i + 2], 16)) for i in (1, 3, 5))
        return f"{key} ({self.index[key]})\n{color}  ·  RGB {rgb}"

    def search_text(self, key):
        category, _ = key.rsplit(" ", 1)
        return f"{key} {CHART_ALIASES[category]} {SWATCHES[key]}"

    def decoration(self, key):
        if key in self.matched_portraits:
            return thumbnail(self.matched_portraits[key])
        if not self.index[key]:
            return self.portraits[key]
