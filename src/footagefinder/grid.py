from bisect import bisect_right
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

import qt_themes
from PySide6.QtCore import (
    QAbstractListModel,
    QItemSelection,
    QItemSelectionModel,
    QMimeData,
    QModelIndex,
    QPersistentModelIndex,
    QObject,
    QRect,
    QThreadPool,
    QSize,
    Qt,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QColor, QImage, QRegion, QKeySequence, QBrush, QIcon, QPainter, QPalette, QPen, QPixmap, qGray
from PySide6.QtWidgets import QAbstractItemView, QApplication, QListView, QStyle, QStyledItemDelegate

from .search import NO_IDENTITY
from .file_drag import COPY, MOVE, drag_files

DEFAULT_DISPLAY_LIMIT = 384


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
                # Many disjoint insertions repeatedly shift the same list and
                # update Qt selection ranges. Publish those in one model reset.
                if len(runs) > 32:
                    return False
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


class DecodedThumbnails(QObject):
    ready = Signal(object)


def decode_images(blobs, receiver):
    receiver.ready.emit([(blob, QImage.fromData(blob)) for blob in blobs])


class MediaCards(Cards):
    thumbnails_ready = Signal()

    def __init__(self):
        super().__init__()
        self.pixmaps = OrderedDict()
        self.loading = set()
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.decoded = DecodedThumbnails()
        self.decoded.ready.connect(self.store_images, Qt.QueuedConnection)
        self.active_batches = 0
        self.display_limit = DEFAULT_DISPLAY_LIMIT
        self.wanted = set()
        self.resident = {}
        self.generation = 0
        self.window_bounds = None
        self.modelAboutToBeReset.connect(self.reset_window)
        self.dataChanged.connect(self.reset_window)
        self.rowsAboutToBeInserted.connect(self.reset_window)

    def set_selection_page(self, rows):
        # Changing the limit often only adds or removes rows at the end.
        # Keep the visible indexes and their decoded thumbnails in place.
        common = min(len(rows), len(self.items))
        if self.items[:common] != rows[:common]:
            self.replace(rows)
        elif len(rows) < len(self.items):
            self.beginRemoveRows(QModelIndex(), common, len(self.items) - 1)
            self.items = rows
            self.reset_window()
            self.endRemoveRows()
        elif len(rows) > len(self.items):
            self.beginInsertRows(QModelIndex(), common, len(rows) - 1)
            self.items = rows
            self.endInsertRows()

    def reset_window(self, *_):
        self.generation += 1
        self.window_bounds = None
        self.resident.clear()
        self.wanted.clear()

    def load_window(self, visible, rendered):
        if not visible:
            self.reset_window()
            self.pixmaps.clear()
            return
        first, last = min(visible), max(visible)
        count = min(len(self.items), self.display_limit)
        start = min(max(0, (first + last - count + 1) // 2), len(self.items) - count)
        stop = start + count
        # A large viewport can display more tiles than the resident card budget.
        # Those tiles are decoded in windows and composited into one viewport image.
        outstanding = [row for row in visible if row not in rendered]
        if rendered or len(outstanding) > count:
            self.window_bounds = None
            self.resident = {row: self.items[row]["thumb"] for row in outstanding[:count]}
        elif self.window_bounds != (start, stop):
            self.window_bounds = start, stop
            rows = dict.fromkeys([*outstanding, *range(start, stop)])
            self.resident = {row: self.items[row]["thumb"] for row in list(rows)[:count]}
        self.wanted = set(self.resident.values())
        for blob in self.pixmaps.keys() - self.wanted:
            del self.pixmaps[blob]
        self.request_images([self.items[row]["thumb"] for row in outstanding[:count]]
                            + list(self.resident.values()))

    def request_images(self, visible):
        missing = [blob for blob in dict.fromkeys(visible)
                   if blob not in self.pixmaps and blob not in self.loading]
        while missing and self.active_batches < self.pool.maxThreadCount():
            batch, missing = missing[:8], missing[8:]
            self.loading.update(batch)
            self.active_batches += 1
            # Only immutable encoded bytes and QImages cross the thread boundary.
            self.pool.start(lambda batch=batch, receiver=self.decoded: decode_images(batch, receiver))

    @Slot(object)
    def store_images(self, images):
        self.active_batches -= 1
        for blob, image in images:
            self.loading.remove(blob)
            if blob in self.wanted:
                self.pixmaps[blob] = QPixmap.fromImage(image)
            while len(self.pixmaps) > self.display_limit:
                self.pixmaps.popitem(last=False)
        self.thumbnails_ready.emit()

    def data(self, index, role):
        if role == Qt.DecorationRole and index.isValid():
            pixmap = self.pixmaps.get(self.items[index.row()]["thumb"])
            return QIcon(pixmap) if pixmap is not None else None
        return super().data(index, role)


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
        return self.file_mime(self.paths(indexes))

    @staticmethod
    def file_mime(paths):
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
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

    def paint_tile(self, painter, rect, palette, selected, pixmap):
        painter.fillRect(rect, palette.highlight() if selected else palette.alternateBase())
        if pixmap is not None:
            area = rect.adjusted(3, 3, -3, -3) if selected else rect
            size = pixmap.size().scaled(area.size(), Qt.KeepAspectRatio)
            target = QStyle.alignedRect(Qt.LeftToRight, Qt.AlignCenter, size, area)
            painter.drawPixmap(target, pixmap)


class MediaGrid(QAbstractItemView):
    moved = Signal()
    drag_paths = ()
    drop_action = None
    press = None
    gap = 6

    def __init__(self):
        super().__init__()
        self.cards = MediaCards()
        self.matches = []
        self.all_matches_selected = False
        self.cluster_borders = False
        self.context_selection = None
        self.anchor = QPersistentModelIndex()
        self.scrollbar_anchor = None
        self.covers = MediaDelegate(self)
        self.target_width = MediaDelegate.width
        self.columns = 1
        self.viewport_image = None
        self.viewport_key = None
        self.rendered = set()
        self.pages = OrderedDict()
        self.page_tops = []
        self.layout_count = 0
        self.layout_items = None
        self.layout_width = 0
        self.content_height = 0
        self.setItemDelegate(self.covers)
        self.setModel(self.cards)
        self.cards.thumbnails_ready.connect(self.viewport().update)
        self.cards.dataChanged.connect(self.scheduleDelayedItemsLayout)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragOnly)
        self.setDefaultDropAction(Qt.CopyAction)

    @property
    def matches(self):
        return self.cards.matches

    @matches.setter
    def matches(self, items):
        self.cards.matches = items

    def selected_items(self):
        if self.all_matches_selected:
            return iter(self.matches)
        return (i.data(Qt.UserRole) for i in sorted(self.selectedIndexes(), key=lambda i: i.row()))

    def current(self):
        return self.currentIndex().data(Qt.UserRole)

    def set_cluster_borders(self, enabled):
        self.cluster_borders = enabled
        self.viewport().update()

    @Slot(str)
    def clear_memory(self, resource):
        if resource == "RAM":
            self.cards.pixmaps.clear()
            self.viewport().update()

    def set_layout(self, mode):
        current = self.currentIndex()
        visible = self.viewport().rect().intersects(self.visualRect(current))
        self.covers.masonry = mode == "Masonry"
        self.layout_items = None
        self.doItemsLayout()
        if visible:
            self.scrollTo(current)

    def set_thumbnail_scale(self, scale):
        width = round(MediaDelegate.width * scale)
        if width == self.target_width:
            return
        anchor = self.visible_anchor()
        self.target_width = width
        self.layout_items = None
        self.doItemsLayout()
        if anchor is not None:
            _, row, top = anchor
            rect = self.visualRect(self.cards.index(row))
            top = max(top, 1 - rect.height())
            self.verticalScrollBar().setValue(self.verticalOffset() + rect.top() - top)
        self.viewport().update()

    def set_display_limit(self, count):
        self.cards.display_limit = count
        while len(self.cards.pixmaps) > count:
            self.cards.pixmaps.popitem(last=False)
        self.cards.reset_window()
        self.layout_items = None
        self.doItemsLayout()
        self.viewport().update()

    def masonry_page(self, number):
        if number in self.pages:
            self.pages.move_to_end(number)
            return self.pages[number]
        first = number * self.page_size
        end = min(first + self.page_size, self.layout_count)
        heights = [0] * self.columns
        positions = []
        for row in range(first, end):
            item = self.cards.items[row]
            col = heights.index(min(heights))
            height = max(1, round(self.covers.width * item["height"] / item["width"]))
            positions.append((col, heights[col], height))
            heights[col] += height + self.gap
        self.pages[number] = positions
        while len(self.pages) > self.cards.display_limit // self.page_size:
            self.pages.popitem(last=False)
        # Retain one height per measured page after evicting its tile positions.
        delta = max(heights) - (self.page_tops[number + 1] - self.page_tops[number])
        if delta:
            offset = self.verticalOffset()
            bar = self.verticalScrollBar()
            at_bottom = bar.maximum() > 0 and offset == bar.maximum()
            before_view = self.page_tops[number + 1] <= offset
            for i in range(number + 1, len(self.page_tops)):
                self.page_tops[i] += delta
            self.content_height = self.page_tops[-1] - self.gap
            bar.setMaximum(max(0, self.content_height - self.viewport().height()))
            if at_bottom:
                bar.setValue(bar.maximum())
            elif before_view:
                bar.setValue(offset + delta)
        return positions

    def updateGeometries(self):
        width = max(1, self.viewport().width())
        self.columns = max(1, round((width + self.gap) / (self.target_width + self.gap)))
        self.covers.width = max(1, (width + self.gap) // self.columns - self.gap)
        items = self.cards.items
        if self.covers.masonry:
            if self.layout_items is not items or self.layout_width != width or self.layout_count != len(items):
                self.pages.clear()
                self.page_size = min(128, max(1, self.cards.display_limit // 3))
                self.layout_items = items
                self.layout_width = width
                self.layout_count = len(items)
                self.page_tops = [0]
                for start in range(0, len(items), self.page_size):
                    count = min(self.page_size, len(items) - start)
                    lines = (count + self.columns - 1) // self.columns
                    self.page_tops.append(self.page_tops[-1] + lines * self.row_pitch())
                self.content_height = max(0, self.page_tops[-1] - self.gap)
        else:
            lines = (len(items) + self.columns - 1) // self.columns
            self.content_height = max(0, lines * self.row_pitch() - self.gap)
            self.layout_items = None
            self.pages.clear()
            self.page_tops.clear()
        bar = self.verticalScrollBar()
        bar.setPageStep(self.viewport().height())
        bar.setSingleStep(max(1, self.row_pitch() // 4))
        bar.setRange(0, max(0, self.content_height - bar.pageStep()))

    def row_pitch(self):
        return max(1, self.covers.width * 3 // 4) + self.gap

    def horizontalOffset(self):
        return 0

    def verticalOffset(self):
        return self.verticalScrollBar().value()

    def isIndexHidden(self, index):
        return False

    def visualRect(self, index):
        if not index.isValid():
            return QRect()
        row = index.row()
        if self.covers.masonry:
            if self.layout_items is not self.cards.items or self.layout_count != len(self.cards.items):
                self.updateGeometries()
            number, local = divmod(row, self.page_size)
            col, top, height = self.masonry_page(number)[local]
            top += self.page_tops[number]
        else:
            line, col = divmod(row, self.columns)
            top = line * self.row_pitch()
            height = self.row_pitch() - self.gap
        return QRect(col * (self.covers.width + self.gap), top - self.verticalOffset(),
                     self.covers.width, height)

    def rows_in(self, rect):
        count = len(self.cards.items)
        top = max(0, rect.top() + self.verticalOffset())
        bottom = rect.bottom() + self.verticalOffset()
        if self.covers.masonry:
            number = max(0, bisect_right(self.page_tops, top) - 1)
            while number + 1 < len(self.page_tops) and self.page_tops[number] <= bottom:
                positions = self.masonry_page(number)
                page_top = self.page_tops[number]
                top = rect.top() + self.verticalOffset()
                bottom = rect.bottom() + self.verticalOffset()
                for local, (_, y, height) in enumerate(positions):
                    if page_top + y <= bottom and page_top + y + height > top:
                        yield number * self.page_size + local
                number += 1
        else:
            yield from range(top // self.row_pitch() * self.columns,
                             min(count, (bottom // self.row_pitch() + 1) * self.columns))

    def indexAt(self, point):
        rect = QRect(point, QSize(1, 1))
        for row in self.rows_in(rect):
            index = self.cards.index(row)
            if self.visualRect(index).contains(point):
                return index
        return QModelIndex()

    def paintEvent(self, event):
        self.executeDelayedItemsLayout()
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        selection = self.selectionModel()
        palette = self.palette()
        viewport = self.viewport().rect()
        visible = list(self.rows_in(viewport))
        composite = len(visible) > self.cards.display_limit
        key = (self.cards.generation, self.verticalOffset(), self.covers.masonry, self.covers.width, viewport.size())
        if not composite or key != self.viewport_key:
            self.rendered.clear()
            self.viewport_image = QPixmap(viewport.size()) if composite else None
            self.viewport_key = key
            if composite:
                self.viewport_image.fill(Qt.transparent)
        if composite:
            canvas = QPainter(self.viewport_image)
            canvas.setRenderHint(QPainter.SmoothPixmapTransform)
            for row in visible:
                if row in self.rendered:
                    continue
                pixmap = self.cards.pixmaps.get(self.cards.items[row]["thumb"])
                rect = self.visualRect(self.cards.index(row))
                self.covers.paint_tile(canvas, rect, palette, False, pixmap)
                if pixmap is not None:
                    self.rendered.add(row)
            canvas.end()
            painter.drawPixmap(0, 0, self.viewport_image)
        for row in visible:
            index = self.cards.index(row)
            selected = selection.isSelected(index)
            if composite:
                if selected:
                    painter.setPen(QPen(palette.highlight(), 3))
                    painter.drawRect(self.visualRect(index).adjusted(1, 1, -2, -2))
            else:
                pixmap = self.cards.pixmaps.get(self.cards.items[row]["thumb"])
                self.covers.paint_tile(painter, self.visualRect(index), palette, selected, pixmap)
            item = self.cards.items[row]
            if self.cluster_borders and "cluster_color" in item:
                color = QColor.fromHsv(item["cluster_color"] * 137 % 360, 180, 235)
                painter.setPen(QPen(color, 2))
                painter.drawRect(self.visualRect(index).adjusted(5, 5, -6, -6))
        painter.end()
        self.cards.load_window(visible, self.rendered)

    def scrollTo(self, index, hint=QAbstractItemView.EnsureVisible):
        self.executeDelayedItemsLayout()
        rect = self.visualRect(index)
        if rect.isEmpty():
            return
        height = self.viewport().height()
        if self.covers.masonry:
            # Resolve the neighboring page heights before positioning a distant
            # row. It may share the new viewport with an unmeasured page.
            number = index.row() // self.page_size
            for direction in (-1, 1):
                page = number + direction
                measured = 0
                while 0 <= page < len(self.page_tops) - 1 and measured < height:
                    self.masonry_page(page)
                    measured += self.page_tops[page + 1] - self.page_tops[page]
                    page += direction
            rect = self.visualRect(index)
        if hint == self.ScrollHint.PositionAtCenter:
            delta = rect.center().y() - height // 2
        elif hint == self.ScrollHint.PositionAtTop or rect.top() < 0:
            delta = rect.top()
        elif hint == self.ScrollHint.PositionAtBottom or rect.bottom() >= height:
            delta = rect.bottom() + 1 - height
        else:
            return
        self.verticalScrollBar().setValue(self.verticalOffset() + delta)

    def visible_anchor(self):
        self.executeDelayedItemsLayout()
        viewport = self.viewport().rect()
        for row in sorted(self.rows_in(viewport)):
            rect = self.visualRect(self.cards.index(row))
            if rect.intersects(viewport):
                return (item["path"] for item in self.cards.items), row, rect.top()

    def restore_visible_anchor(self, anchor):
        paths, original_row, top = anchor
        rows = {item["path"]: row for row, item in enumerate(self.cards.items)}
        # Break ties in favor of the next item in the previous grid order.
        nearest = min(((abs(i - original_row), -i, rows[path]) for i, path in enumerate(paths)
                       if path in rows), default=None)
        if nearest is not None:
            self.doItemsLayout()
            index = self.cards.index(nearest[2])
            rect = self.visualRect(index)
            self.verticalScrollBar().setValue(self.verticalOffset() + rect.top() - top)
            bar = self.verticalScrollBar()
            # Qt can reveal the scrollbar after a model reset. Its width changes
            # the tile height and therefore the pixel position of distant rows.
            self.scrollbar_anchor = (
                (QPersistentModelIndex(index), top, bar.value())
                if bar.maximum() and not bar.isVisible() else None
            )

    def resizeEvent(self, event):
        anchor = self.scrollbar_anchor
        self.scrollbar_anchor = None
        restore = anchor and anchor[0].isValid() and self.verticalOffset() == anchor[2]
        super().resizeEvent(event)
        if hasattr(self, "page_header"):
            height = self.page_header.sizeHint().height()
            self.page_header.setGeometry(0, self.height()-height, self.width(), height)
        if restore:
            self.doItemsLayout()
            rect = self.visualRect(QModelIndex(anchor[0]))
            self.verticalScrollBar().setValue(self.verticalOffset() + rect.top() - anchor[1])

    def moveCursor(self, action, modifiers):
        row = self.currentIndex().row()
        last = len(self.cards.items) - 1
        page = max(1, self.viewport().height() // self.row_pitch()) * self.columns
        cursor = QAbstractItemView.CursorAction
        moves = {cursor.MoveLeft: -1, cursor.MoveRight: 1, cursor.MoveUp: -self.columns,
                 cursor.MoveDown: self.columns, cursor.MovePageUp: -page, cursor.MovePageDown: page,
                 cursor.MovePrevious: -1, cursor.MoveNext: 1}
        if row < 0 or action == cursor.MoveHome:
            row = 0
        elif action == cursor.MoveEnd:
            row = last
        else:
            row += moves[action]
        return self.cards.index(min(last, max(0, row)))

    def currentChanged(self, current, previous):
        if not QApplication.keyboardModifiers() & Qt.ShiftModifier:
            self.anchor = QPersistentModelIndex(current)
        super().currentChanged(current, previous)

    def setSelection(self, rect, command):
        selection = QItemSelection()
        rect = rect.normalized()
        shift = QApplication.keyboardModifiers() & Qt.ShiftModifier
        current = self.currentIndex()
        if shift and current.isValid() and self.anchor.isValid():
            first, last = sorted((self.anchor.row(), current.row()))
            selection.select(self.cards.index(first), self.cards.index(last))
            self.selectionModel().select(selection, command)
            return
        for row in self.rows_in(rect):
            index = self.cards.index(row)
            if self.visualRect(index).intersects(rect):
                selection.select(index, index)
        self.selectionModel().select(selection, command)

    def visualRegionForSelection(self, selection):
        region = QRegion()
        for row in self.rows_in(self.viewport().rect()):
            index = self.cards.index(row)
            if selection.contains(index):
                region |= self.visualRect(index)
        return region

    def set_select_mode(self, enabled):
        self.setSelectionMode(
            QListView.MultiSelection if enabled else QListView.ExtendedSelection
        )

    def copy_files(self):
        self.copy_paths([Path(item["path"]) for item in self.selected_items()])

    def copy_paths(self, paths):
        if paths:
            data = self.cards.file_mime(paths)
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
        if not event.modifiers() & Qt.ShiftModifier:
            self.anchor = QPersistentModelIndex(index)
        elif event.button() == Qt.LeftButton and self.anchor.isValid() and index.isValid():
            first, last = sorted((self.anchor.row(), index.row()))
            command = (QItemSelectionModel.Select if event.modifiers() & Qt.ControlModifier
                       else QItemSelectionModel.ClearAndSelect)
            self.selectionModel().setCurrentIndex(index, QItemSelectionModel.NoUpdate)
            self.selectionModel().select(QItemSelection(self.cards.index(first), self.cards.index(last)), command)
            event.accept()
            return
        if event.button() == Qt.RightButton and index.isValid():
            self.context_selection = None
            if self.cluster_borders and "cluster_key" in index.data(Qt.UserRole):
                self.context_selection = set(self.cards.paths(self.selectedIndexes()))
            if not self.selectionModel().isSelected(index):
                self.selectionModel().setCurrentIndex(index, QItemSelectionModel.ClearAndSelect)
            event.accept()
            return
        if event.button() == Qt.LeftButton and index.isValid() and not event.modifiers():
            if self.selectionMode() == QListView.MultiSelection or self.selectionModel().isSelected(index):
                self.press = (event.position().toPoint(), QPersistentModelIndex(index))
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.press is not None:
            start, index = self.press
            if (event.position().toPoint() - start).manhattanLength() >= QApplication.startDragDistance():
                self.press = None
                if not index.isValid():
                    return
                if not self.selectionModel().isSelected(index):
                    self.selectionModel().setCurrentIndex(index, QItemSelectionModel.ClearAndSelect)
                self.startDrag(Qt.CopyAction)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.press is not None and event.button() == Qt.LeftButton:
            _, index = self.press
            self.press = None
            if not index.isValid():
                return
            command = (QItemSelectionModel.Toggle if self.selectionMode() == QListView.MultiSelection
                       else QItemSelectionModel.ClearAndSelect)
            self.selectionModel().setCurrentIndex(index, command)
            return
        super().mouseReleaseEvent(event)

    def startDrag(self, actions):
        self.drag_paths = tuple(Path(item["path"]) for item in self.selected_items())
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
