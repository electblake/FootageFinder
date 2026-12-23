from functools import lru_cache
from pathlib import Path

import qt_themes
from PySide6.QtCore import (
    QAbstractListModel,
    QItemSelection,
    QItemSelectionModel,
    QMimeData,
    QModelIndex,
    QPoint,
    QSize,
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import QKeySequence, QBrush, QIcon, QPainter, QPalette, QPen, QPixmap, qGray
from PySide6.QtWidgets import QApplication, QListView, QStyle, QStyledItemDelegate

from .search import NO_IDENTITY
from .file_drag import COPY, MOVE, drag_files


@lru_cache(maxsize=1)
def no_identity_icon():
    image = QPixmap(92, 92)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QPen(Qt.gray, 4))
    painter.drawEllipse(16, 16, 60, 60)
    painter.drawLine(25, 67, 67, 25)
    painter.end()
    return QIcon(image)


@lru_cache(maxsize=384)
def thumbnail(blob):
    image = QPixmap()
    image.loadFromData(blob)
    return QIcon(image)


def exclusion_brush(role):
    theme = qt_themes.get_theme()
    if role == Qt.BackgroundRole:
        return QBrush(theme.red)
    return QBrush(
        max(
            (theme.text, theme.base),
            key=lambda color: abs(qGray(color.rgb()) - qGray(theme.red.rgb())),
        )
    )


class Cards(QAbstractListModel):
    def __init__(self):
        super().__init__()
        self.items = []
        self.excluded = set()

    def replace(self, items):
        self.beginResetModel()
        self.items = items
        self.endResetModel()

    def insert_new(self, items):
        """Keep existing Qt indexes alive when a scan extends the current sort."""
        old = self.items
        if len(items) < len(old):
            return False
        runs = []
        previous = 0
        for i, item in enumerate(items):
            if previous < len(old) and old[previous]["path"] == item["path"]:
                previous += 1
            elif runs and runs[-1][1] == i:
                runs[-1][1] += 1
            else:
                runs.append([i, i + 1])
        if previous != len(old):
            return False
        for start, end in runs:
            self.beginInsertRows(QModelIndex(), start, end - 1)
            old[start:start] = items[start:end]
            self.endInsertRows()
        self.items = items
        if items:
            self.dataChanged.emit(self.index(0), self.index(len(items) - 1))
        return True

    def rowCount(self, parent=None):
        return 0 if parent is not None and parent.isValid() else len(self.items)

    def data(self, index, role):
        if not index.isValid():
            return None
        item = self.items[index.row()]
        face = "person" in item
        excluded = face and item["person"] in self.excluded
        if role == Qt.UserRole:
            return item
        if role == Qt.DecorationRole:
            if face and item["person"] == NO_IDENTITY:
                return no_identity_icon()
            return thumbnail(item["crop" if face else "thumb"])
        if excluded and role in (Qt.BackgroundRole, Qt.ForegroundRole):
            return exclusion_brush(role)
        if role == Qt.AccessibleTextRole and not face:
            return item["title"]
        if role == Qt.DisplayRole and face:
            caption = "Excluded" if excluded else str(item["count"])
            return f"{item['title']}\n{caption}"
        if role == Qt.ToolTipRole:
            if not face:
                return item["path"] + "\n" + item["tags"]
            if item["person"] == NO_IDENTITY:
                return None
            return f"ID {item['person']} / Face {item['id']} at {item['seconds']:.1f}s"


class MediaCards(Cards):
    def flags(self, index):
        flags = super().flags(index)
        return flags | Qt.ItemIsDragEnabled if index.isValid() else flags

    def mimeTypes(self):
        return ["text/uri-list"]

    def paths(self, indexes):
        return list(dict.fromkeys(
            Path(self.items[row]["path"]).absolute() for row in sorted({index.row() for index in indexes})
        ))

    def mimeData(self, indexes):
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(str(path)) for path in self.paths(indexes)])
        return data


class Grid(QListView):
    model_type = Cards

    def __init__(self):
        super().__init__()
        self.cards = self.model_type()
        self.setModel(self.cards)
        self.setViewMode(QListView.IconMode)
        self.setResizeMode(QListView.Adjust)

    def current(self):
        return self.currentIndex().data(Qt.UserRole)


class MediaDelegate(QStyledItemDelegate):
    width = 208
    masonry = False

    def sizeHint(self, option, index):
        if self.masonry:
            item = index.model().items[index.row()]
            return QSize(self.width, round(self.width * item["height"] / item["width"]))
        return QSize(self.width, self.width * 3 // 4)

    def paint(self, painter, option, index):
        rect = option.rect
        selected = option.state & QStyle.State_Selected
        painter.fillRect(
            rect,
            option.palette.highlight() if selected else option.palette.alternateBase(),
        )
        area = rect.adjusted(3, 3, -3, -3) if selected else rect
        icon = index.data(Qt.DecorationRole)
        pixmap = icon.pixmap(icon.availableSizes()[0])
        size = pixmap.size().scaled(area.size(), Qt.KeepAspectRatio)
        target = QStyle.alignedRect(option.direction, Qt.AlignCenter, size, area)
        painter.save()
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawPixmap(target, pixmap)
        painter.restore()


class MediaGrid(Grid):
    moved = Signal()
    drag_paths = ()
    drop_action = None
    press = None
    model_type = MediaCards

    def __init__(self):
        super().__init__()
        self.setMovement(QListView.Free)
        self.covers = MediaDelegate(self)
        self.setItemDelegate(self.covers)
        self.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.setSelectionMode(QListView.ExtendedSelection)
        self.setDragDropMode(QListView.DragOnly)
        self.setDefaultDropAction(Qt.CopyAction)

    def set_layout(self, mode):
        current = self.currentIndex()
        visible = self.viewport().rect().intersects(self.visualRect(current))
        self.covers.masonry = mode == "Masonry"
        self.doItemsLayout()
        if visible:
            self.scrollTo(current)

    def doItemsLayout(self):
        gap = 6
        width = self.viewport().width()
        columns = max(1, round((width + gap) / (208 + gap)))
        self.covers.width = (width + gap) // columns - gap
        super().doItemsLayout()
        heights = [0] * columns
        for row in range(self.cards.rowCount()):
            index = self.cards.index(row)
            column = heights.index(min(heights))
            x = column * (self.covers.width + gap)
            self.setPositionForIndex(QPoint(x, heights[column]), index)
            heights[column] += self.rectForIndex(index).height() + gap
        self.resizeContents(width, max(0, max(heights) - gap))
        self.updateGeometries()

    def set_select_mode(self, enabled):
        self.setSelectionMode(
            QListView.MultiSelection if enabled else QListView.ExtendedSelection
        )

    def copy_files(self):
        indexes = self.selectedIndexes()
        if indexes:
            data = self.cards.mimeData(indexes)
            data.setData('application/x-qt-windows-mime;value="Preferred DropEffect"', COPY.to_bytes(4, "little"))
            QApplication.clipboard().setMimeData(data)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.Copy):
            self.copy_files()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event):
        self.press = None
        index = self.indexAt(event.position().toPoint())
        if event.button() == Qt.RightButton and index.isValid():
            if not self.selectionModel().isSelected(index):
                self.selectionModel().setCurrentIndex(index, QItemSelectionModel.ClearAndSelect)
            event.accept()
            return
        if event.button() == Qt.LeftButton and index.isValid() and not event.modifiers():
            if self.selectionMode() == QListView.MultiSelection or self.selectionModel().isSelected(index):
                self.press = (event.position().toPoint(), index)
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.press is not None:
            start, index = self.press
            if (event.position().toPoint() - start).manhattanLength() >= QApplication.startDragDistance():
                self.press = None
                if not self.selectionModel().isSelected(index):
                    self.selectionModel().setCurrentIndex(index, QItemSelectionModel.ClearAndSelect)
                self.startDrag(Qt.CopyAction)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.press is not None and event.button() == Qt.LeftButton:
            _, index = self.press
            self.press = None
            command = (QItemSelectionModel.Toggle if self.selectionMode() == QListView.MultiSelection
                       else QItemSelectionModel.ClearAndSelect)
            self.selectionModel().setCurrentIndex(index, command)
            return
        super().mouseReleaseEvent(event)

    def startDrag(self, actions):
        self.drag_paths = tuple(self.cards.paths(self.selectedIndexes()))
        effect = drag_files(self.window(), self.drag_paths)
        self.drag_paths = ()
        self.drop_action = None
        if effect == MOVE:
            self.moved.emit()

    def invert_selection(self):
        count = self.cards.rowCount()
        if count:
            selection = QItemSelection(self.cards.index(0), self.cards.index(count - 1))
            self.selectionModel().select(selection, QItemSelectionModel.Toggle)


class CastingGrid(Grid):
    excludeClicked = Signal(object)
    excluding = False

    def __init__(self, width, height):
        super().__init__()
        self.setMovement(QListView.Static)
        self.setIconSize(QSize(width - 16, height - 52))
        self.setGridSize(QSize(width, height))
        self.setUniformItemSizes(True)
        self.setWordWrap(False)
        self.setTextElideMode(Qt.ElideMiddle)
        self.setVerticalScrollMode(QListView.ScrollPerPixel)

    def initViewItemOption(self, option):
        super().initViewItemOption(option)
        # Included identities remain active filters when focus leaves Casting.
        palette = option.palette
        for role in (QPalette.Highlight, QPalette.HighlightedText):
            palette.setBrush(
                QPalette.Inactive, role, palette.brush(QPalette.Active, role)
            )
        option.palette = palette

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and event.modifiers() & Qt.ControlModifier:
            self.excluding = True
            index = self.indexAt(event.position().toPoint())
            if index.isValid():
                self.excludeClicked.emit(index.data(Qt.UserRole))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self.excluding and event.button() == Qt.LeftButton:
            self.excluding = False
            event.accept()
            return
        super().mouseReleaseEvent(event)
