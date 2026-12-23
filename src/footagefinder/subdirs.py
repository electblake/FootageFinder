import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QModelIndex, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QStyle, QVBoxLayout

from .labels import FilterControls, FilterList, FilterModel
from .file_drag import COPY, LINK, MOVE
from .themes import compact


def group_subdirs(roots):
    groups = defaultdict(list)
    for root in roots:
        with os.scandir(root) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    groups[entry.name.casefold()].append(Path(entry.path))
    return dict(groups)


class SubdirModel(FilterModel):
    def data(self, index, role):
        if index.isValid():
            key = self.keys[index.row()]
            paths = self.panel.groups[key]
            if role == Qt.DisplayRole:
                return paths[0].name
            if role == Qt.ToolTipRole:
                return "\n".join(map(str, paths))
            if role == Qt.SizeHintRole:
                return self.panel.list.gridSize()
            if role == Qt.DecorationRole:
                return self.panel.list.folder_icon
        return super().data(index, role)


class SubdirList(FilterList):
    packRequested = Signal(str, object, int)

    def __init__(self):
        super().__init__()
        self.folder_icon = self.style().standardIcon(QStyle.SP_DirIcon)
        self.setDragDropMode(FilterList.DropOnly)
        self.target = QModelIndex()

    def dragEnterEvent(self, event):
        window = self.window()
        # A native OLE drag has no Qt source widget. Only accept the
        # exact paths in this window's active grid drag.
        paths = tuple(Path(url.toLocalFile()) for url in event.mimeData().urls())
        if window.pack_action.isEnabled() and paths and (
            event.source() is window.grid or paths == window.grid.drag_paths
        ):
            event.setDropAction(Qt.CopyAction)
            event.accept()

    @staticmethod
    def operation(keys):
        if keys & Qt.AltModifier or (keys & Qt.ControlModifier and keys & Qt.ShiftModifier):
            return LINK
        return COPY if keys & Qt.ControlModifier else MOVE

    def dragMoveEvent(self, event):
        self.target = self.indexAt(event.position().toPoint())
        self.window().grid.drop_action = self.operation(event.modifiers()) if self.target.isValid() else 0
        self.viewport().update()
        if self.target.isValid():
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.target = QModelIndex()
        self.window().grid.drop_action = None
        self.viewport().update()

    def dropEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        self.target = QModelIndex()
        self.window().grid.drop_action = None
        self.viewport().update()
        if index.isValid() and self.window().pack_action.isEnabled():
            paths = [Path(url.toLocalFile()) for url in event.mimeData().urls()]
            action = self.operation(event.modifiers())
            # The pack queue owns the transfer. Never ask OLE to move a
            # second time or approve an unresolved internal destination.
            event.setDropAction(Qt.CopyAction)
            event.accept()
            self.packRequested.emit(index.data(Qt.DisplayRole), paths, action)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.target.isValid():
            with QPainter(self.viewport()) as painter:
                painter.setPen(QPen(self.palette().text(), 2))
                painter.drawRect(self.visualRect(self.target).adjusted(1, 1, -1, -1))


class Subdirs(FilterControls):
    def __init__(self):
        super().__init__()
        self.groups = {}
        self.poll = QTimer(self, interval=25)
        self.poll.timeout.connect(self.finish)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        heading = QHBoxLayout()
        layout.addLayout(heading)
        heading.addWidget(compact(QLabel("Subdirs")), 1)
        self.clear = compact(QPushButton("Clear"))
        self.clear.setToolTip("Clear subdirectory filters")
        self.clear.clicked.connect(self.clear_filters)
        heading.addWidget(self.clear)
        self.list = compact(SubdirList())
        self.list.setAccessibleName("Subdirs")
        self.model = SubdirModel(self)
        self.list.setModel(self.model)
        self.list.setFlow(FilterList.LeftToRight)
        self.list.setSelectionMode(FilterList.NoSelection)
        self.list.setWrapping(True)
        self.list.setResizeMode(FilterList.Adjust)
        self.list.setUniformItemSizes(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(FilterList.ScrollPerPixel)
        self.list.toggled.connect(self.toggle)
        layout.addWidget(self.list)
        self.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_grid()

    def fit_grid(self):
        count = len(self.groups)
        if not count:
            return
        frame = 2 * self.list.frameWidth()
        # QListView wraps a cell that ends exactly at the viewport edge.
        width = self.width() - frame - 1
        columns = max(1, width // self.cell_width)
        scrolls = count > 3 * columns
        self.list.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn if scrolls else Qt.ScrollBarAlwaysOff)
        if scrolls:
            width -= self.list.verticalScrollBar().sizeHint().width()
            columns = max(1, width // self.cell_width)
        rows = min(3, (count + columns - 1) // columns)
        height = self.list.fontMetrics().height() + 6
        self.list.setGridSize(QSize(width // columns, height))
        self.list.setFixedHeight(rows * height + frame)

    def scan(self, roots):
        self.poll.stop()
        if roots:
            pool = ThreadPoolExecutor(max_workers=1)
            self.pending = pool.submit(group_subdirs, roots)
            pool.shutdown(wait=False)
            self.poll.start()
        elif self.groups or self.included or self.excluded:
            self.set_groups({})

    def finish(self):
        if self.pending.done():
            self.poll.stop()
            self.set_groups(self.pending.result())

    def set_groups(self, groups):
        self.model.beginResetModel()
        self.groups = groups
        self.model.keys = sorted(groups)
        self.included.intersection_update(groups)
        self.excluded.intersection_update(groups)
        self.model.endResetModel()
        if groups:
            self.list.ensurePolished()
            font = self.list.fontMetrics()
            self.list.setIconSize(QSize(font.height(), font.height()))
            longest = max(font.horizontalAdvance(paths[0].name) for paths in groups.values())
            self.cell_width = font.height() + 14 + min(longest, font.averageCharWidth() * 24)
            self.fit_grid()
        self.setVisible(bool(groups))
        self.apply_filters()

    def populate(self):
        self.clear.setEnabled(bool(self.included or self.excluded))
        if self.groups:
            self.model.dataChanged.emit(self.model.index(0), self.model.index(len(self.groups) - 1))

    def paths(self, keys):
        return frozenset(path for key in keys for path in self.groups[key])
