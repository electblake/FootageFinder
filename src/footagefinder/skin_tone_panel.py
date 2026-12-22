from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QPushButton

from .labels import FilterPanel
from .skin_tones import CHART_ALIASES, SWATCHES


class SkinTones(FilterPanel):
    def __init__(self):
        super().__init__("skin tone")
        sheet = QPixmap(str(Path(__file__).with_name("skin-tone-portraits.jpg")))
        self.portraits = {}
        for i, (name, color) in enumerate(SWATCHES.items()):
            portrait = sheet.copy(i % 6 * 64, i // 6 * 96, 64, 96)
            with QPainter(portrait) as painter:
                painter.fillRect(0, 85, 64, 11, QColor(color))
            self.portraits[name] = portrait
        self.list.setIconSize(QSize(48, 72))
        actions = QHBoxLayout()
        self.run_all = QPushButton("Detect Skin Tones")
        self.manage = QPushButton("Manage YOLO")
        actions.addWidget(self.run_all)
        actions.addWidget(self.manage)
        self.layout().insertLayout(0, actions)
        self.set_counts({})

    def set_counts(self, counts):
        self.set_index({name: counts.get(name, 0) for name in SWATCHES})

    def caption(self, key):
        color = SWATCHES[key]
        rgb = ", ".join(str(int(color[i:i + 2], 16)) for i in (1, 3, 5))
        return f"{key} ({self.index[key]})\n{color}  ·  RGB {rgb}"

    def search_text(self, key):
        category, _ = key.rsplit(" ", 1)
        return f"{key} {CHART_ALIASES[category]} {SWATCHES[key]}"

    def decoration(self, key):
        return self.portraits[key]
