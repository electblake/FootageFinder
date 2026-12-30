from PySide6.QtWidgets import QComboBox, QFormLayout


class ThumbnailControls(QFormLayout):
    def __init__(self, views):
        super().__init__()
        self.views = [(view, view.iconSize(), view.gridSize()) for view in views]
        self.thumbnail_size = QComboBox()
        for label, scale in (("Small", 0.64), ("Medium", 1.0), ("Large", 1.5)):
            self.thumbnail_size.addItem(label, scale)
        self.thumbnail_size.setCurrentText("Medium")
        self.addRow("Thumbnail Size", self.thumbnail_size)
        self.sort = QComboBox()
        self.sort.addItems(["Default", "Matches"])
        self.addRow("Sort", self.sort)
        self.thumbnail_size.currentIndexChanged.connect(self.resize_tiles)

    def resize_tiles(self):
        for view, icon, cell in self.views:
            size = icon * self.thumbnail_size.currentData()
            view.setIconSize(size)
            if cell.isValid():
                view.setGridSize(cell - icon + size)
