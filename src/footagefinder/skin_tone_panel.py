from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QPushButton

from .labels import FilterPanel
from .skin_tones import CHART_ALIASES, SWATCHES


class SkinTones(FilterPanel):
    def __init__(self):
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
        actions = QHBoxLayout()
        self.run_all = QPushButton("Detect Skin Tones")
        self.manage = QPushButton("Manage YOLO")
        actions.addWidget(self.run_all)
        actions.addWidget(self.manage)
        self.layout().insertLayout(0, actions)
        self.show_unmatched = QCheckBox("Show unmatched skin tones")
        self.show_unmatched.toggled.connect(self.populate)
        self.layout().insertWidget(2, self.show_unmatched)
        self.set_counts({})

    def set_counts(self, counts):
        self.set_index({name: counts.get(name, 0) for name in SWATCHES})

    def visible_keys(self):
        if self.show_unmatched.isChecked():
            return self.index
        return (tone for tone, count in self.index.items() if count > 0)

    def caption(self, key):
        color = SWATCHES[key]
        rgb = ", ".join(str(int(color[i:i + 2], 16)) for i in (1, 3, 5))
        return f"{key} ({self.index[key]})\n{color}  ·  RGB {rgb}"

    def search_text(self, key):
        category, _ = key.rsplit(" ", 1)
        return f"{key} {CHART_ALIASES[category]} {SWATCHES[key]}"

    def decoration(self, key):
        return self.portraits[key]
