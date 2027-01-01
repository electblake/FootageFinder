from PySide6.QtWidgets import QComboBox, QFormLayout


def thumbnail_size_selector():
    selector = QComboBox()
    for label, scale in (("Tiny", 0.4), ("Small", 0.64), ("Medium", 1.0), ("Large", 1.5), ("XL", 2.0)):
        selector.addItem(label, scale)
    selector.setCurrentText("Medium")
    return selector


class ThumbnailControls(QFormLayout):
    def __init__(self, views):
        super().__init__()
        self.views = [(view, view.iconSize(), view.gridSize()) for view in views]
        self.thumbnail_size = thumbnail_size_selector()
        self.addRow("Thumbnail Size", self.thumbnail_size)
        self.sort = QComboBox()
        self.sort.addItems(["Default", "Matches"])
        self.addRow("Sort", self.sort)
        self.thumbnail_size.currentIndexChanged.connect(self.resize_tiles)

    def remember(self, settings, panel):
        for name, combo in (("thumbnailSize", self.thumbnail_size), ("sort", self.sort)):
            key = f"filters/{panel}/{name}"
            combo.setCurrentText(settings.value(key, combo.currentText(), type=str))
            combo.currentTextChanged.connect(lambda value, key=key: settings.setValue(key, value))

    def resize_tiles(self):
        for view, icon, cell in self.views:
            size = icon * self.thumbnail_size.currentData()
            view.setIconSize(size)
            if cell.isValid():
                view.setGridSize(cell - icon + size)
