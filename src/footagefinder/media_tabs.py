import json

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPainter, QPen
from pathlib import Path
from PySide6.QtWidgets import QLineEdit, QStyle, QTabBar, QTabWidget, QToolButton, QWidget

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


class SelectionTabBar(QTabBar):
    def __init__(self, tabs):
        super().__init__(tabs)
        self.tabs = tabs
        self.setAcceptDrops(True)
        self.setChangeCurrentOnDrag(False)
        self.highlight = -1
        self.placeholder = None

    def dragEnterEvent(self, event):
        source = self.tabs.window().active_grid()
        paths = tuple(Path(url.toLocalFile()) for url in event.mimeData().urls())
        if paths and paths == source.drag_paths:
            if self.placeholder is None:
                self.placeholder = QWidget()
                self.tabs.addTab(self.placeholder, "+ New selection")
            event.setDropAction(Qt.CopyAction)
            event.accept()

    def dragMoveEvent(self, event):
        self.highlight = self.tabAt(event.position().toPoint())
        self.update()
        if self.highlight > 0:
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            event.ignore()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.highlight > 0:
            painter = QPainter(self)
            painter.setPen(QPen(self.palette().highlight().color(), 2))
            painter.drawRect(self.tabRect(self.highlight).adjusted(1,1,-2,-2))
            painter.end()

    def clear_drop(self):
        self.highlight = -1
        if self.placeholder is not None:
            self.tabs.removeTab(self.tabs.indexOf(self.placeholder))
            self.placeholder.deleteLater()
            self.placeholder = None
        self.update()

    def dragLeaveEvent(self, event):
        self.clear_drop()
        event.accept()

    def dropEvent(self, event):
        index = self.tabAt(event.position().toPoint())
        if self.placeholder is not None and index > 0:
            target = self.tabs.widget(index)
            new = target is self.placeholder
            paths = [url.toLocalFile() for url in event.mimeData().urls()]
            self.clear_drop()
            self.tabs.dropped.emit(None if new else target,paths)
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            self.clear_drop()
            event.ignore()


class MediaTabs(QTabWidget):
    discard = Signal(object)
    dropped = Signal(object,object)

    def __init__(self):
        super().__init__()
        self.setTabBar(SelectionTabBar(self))

    def selections(self):
        return [self.widget(i) for i in range(1, self.count()) if isinstance(self.widget(i), MediaGrid)]

    def next_title(self):
        titles = {self.tabText(i) for i in range(1, self.count())}
        number = 1
        while f"Selected {number}" in titles:
            number += 1
        return f"Selected {number}"

    def add_selection(self, title, paths, items):
        grid = MediaGrid()
        # A proportional tile shrinks when the scrollbar appears. Reserve its
        # width so a nearly full page cannot alternate between fitting and overflowing.
        grid.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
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
