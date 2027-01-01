import json

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLineEdit, QStyle, QTabBar, QTabWidget, QToolButton

from .grid import MediaGrid


class TitleEditor(QLineEdit):
    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.deleteLater()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.hide()
            self.deleteLater()
            return
        super().keyPressEvent(event)


class MediaTabs(QTabWidget):
    discard = Signal(object)

    def selections(self):
        return [self.widget(i) for i in range(1, self.count())]

    def next_title(self):
        titles = {self.tabText(i) for i in range(1, self.count())}
        number = 1
        while f"Selected {number}" in titles:
            number += 1
        return f"Selected {number}"

    def add_selection(self, title, paths, items):
        grid = MediaGrid()
        grid.paths = paths
        grid.matches = items
        index = self.addTab(grid, title)
        close = QToolButton()
        close.setAutoRaise(True)
        close.setAccessibleName("Close tab")
        close.setIcon(self.style().standardIcon(QStyle.SP_TitleBarCloseButton))
        close.clicked.connect(lambda: self.close_selection(grid))
        self.tabBar().setTabButton(index, QTabBar.RightSide, close)
        return grid

    def close_selection(self, grid):
        if isinstance(grid.paths, dict):
            self.discard.emit(grid.matches.database)
        self.removeTab(self.indexOf(grid))
        grid.deleteLater()

    def rename_selection(self, index):
        if index < 1:
            return
        bar = self.tabBar()
        grid = self.widget(index)
        editor = TitleEditor(self.tabText(index), bar)
        editor.setGeometry(bar.tabRect(index))
        editor.selectAll()
        editor.show()
        editor.setFocus()

        def commit():
            title = editor.text().strip()
            if title:
                self.setTabText(self.indexOf(grid), title)

        editor.returnPressed.connect(commit)
        editor.editingFinished.connect(editor.deleteLater)

    def serialize(self):
        return json.dumps([[self.tabText(self.indexOf(grid)), grid.paths] for grid in self.selections()])
