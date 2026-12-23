"""Preview-based filters for observed hair shades."""

from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QListView

from .hair import SHADES
from .labels import YoloFilters
from .skin_tones import SKIN_MODEL


class HairColors(YoloFilters):
    def __init__(self, labels, settings):
        super().__init__("hair color", labels.data, settings)
        self.detector.setToolTip("YOLO Human Parsing segments visible hair in each sampled frame.")
        self.manage.clicked.connect(labels.manage_models)
        labels.models_changed.connect(self.refresh_models)
        self.list.setViewMode(QListView.IconMode)
        self.list.setMovement(QListView.Static)
        self.list.setIconSize(QSize(112, 100))
        self.list.setGridSize(QSize(150, 155))
        self.list.setWordWrap(True)
        self.list.setToolTip("Click a shade to include it. Ctrl-click to exclude it.")
        self.search.setPlaceholderText("Find a shade by name or code…")
        self.refresh_models()

    def refresh_models(self):
        models = {SKIN_MODEL} if (self.data / SKIN_MODEL).is_file() else set()
        self.populate_models(models, SKIN_MODEL)

    def search_text(self, key):
        row = SHADES[key]
        return " ".join(filter(None, (key, row["Depth_name"], row["Shade_family"])))

    def decoration(self, key):
        if key in self.index:
            entry = self.index[key]
            photo = QPixmap()
            photo.loadFromData(entry["thumb"])
            tile = QPixmap(112, 100)
            tile.fill(self.palette().base().color())
            painter = QPainter(tile)
            painter.drawPixmap((112 - photo.width()) // 2, (90 - photo.height()) // 2, photo)
            painter.fillRect(0, 91, 112, 9, QColor(*entry["rgb"]))
            painter.end()
            return QIcon(tile)
