"""Preview-based filters for observed hair shades."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QListView

from .hair import SHADES
from .labels import YoloFilters
from .skin_tones import SKIN_MODEL
from .thumbnail_controls import ThumbnailControls


class HairColors(YoloFilters):
    def __init__(self, labels, settings):
        super().__init__("hair color", labels.data, settings)
        self.detector.setToolTip("YOLO Human Parsing segments visible hair in each sampled frame.")
        self.manage.clicked.connect(labels.manage_models)
        labels.models_changed.connect(self.refresh_models)
        self.list.setViewMode(QListView.IconMode)
        self.list.setMovement(QListView.Static)
        self.list.setResizeMode(QListView.Adjust)
        self.list.setWordWrap(True)
        self.list.setToolTip("Click a shade to include it. Ctrl-click to exclude it.")
        self.search.setPlaceholderText("Find a shade by name or code…")
        self.list.setIconSize(QSize(112, 100))
        self.list.setGridSize(QSize(150, 155))
        controls = ThumbnailControls([self.list])
        self.thumbnail_size = controls.thumbnail_size
        self.sort = controls.sort
        self.layout().insertLayout(self.layout().indexOf(self.list), controls)
        self.sort.currentIndexChanged.connect(self.populate)
        self.refresh_models()

    def visible_keys(self):
        keys = super().visible_keys()
        if self.sort.currentText() == "Matches":
            return keys
        visible = set(keys)
        return (key for key in SHADES if key in visible)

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
            size = self.list.iconSize()
            tile = QPixmap(size)
            tile.fill(self.palette().base().color())
            painter = QPainter(tile)
            strip = round(size.height() * 0.09)
            height = size.height() - strip - 1
            photo = photo.scaled(size.width(), height, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            painter.drawPixmap((size.width() - photo.width()) // 2, (height - photo.height()) // 2, photo)
            painter.fillRect(0, height + 1, size.width(), strip, QColor(*entry["rgb"]))
            painter.end()
            return QIcon(tile)
