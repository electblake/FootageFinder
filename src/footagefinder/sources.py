import json
from collections import Counter
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, QTimer, QItemSelectionModel, QRect, QSignalBlocker, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QHeaderView,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStyle,
    QStyleOptionHeader,
    QStyledItemDelegate,
    QTableView,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .catalog import FRAME_QUALITY


def open_folder(path):
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.absolute())))


def add_folder_actions(menu, paths):
    if len(paths) == 1:
        path = paths[0].absolute()
        menu.addAction("Reveal in File Explorer", lambda: open_folder(path))
        menu.addAction("Copy path", lambda: QApplication.clipboard().setText(str(path)))


class FolderHeader(QHeaderView):
    compact_titles = {"Recursive": "Rec", "Subdirs": "Sub", "Images": "Img",
                      "Display": "Dsp", "Scan": "Scn", "Disk": "Dsk"}

    def initStyleOptionForIndex(self, option, column):
        super().initStyleOptionForIndex(option, column)
        title = self.model().headerData(column, Qt.Horizontal, Qt.DisplayRole)
        if title in self.compact_titles:
            section = QStyleOptionHeader(option)
            section.rect = QRect(0, 0, self.sectionSize(column), self.height())
            label = self.style().subElementRect(QStyle.SE_HeaderLabel, section, self)
            fits = option.fontMetrics.horizontalAdvance(title) <= label.width()
            option.text = title if fits else self.compact_titles[title]


class SourceCountDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option,index)
        if self.parent().percentage:
            disk = index.siblingAtColumn(SourceFolders.DISK).data()
            option.text = f"{index.data() / disk:.0%}" if disk else ""


class FolderList(QTreeWidget):
    foldersDropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setHeader(FolderHeader(Qt.Horizontal, self))
        self.setDragDropMode(QTreeWidget.DropOnly)
        self.fit_columns = True

    def showEvent(self, event):
        super().showEvent(event)
        if self.fit_columns:
            header = self.header()
            folder = SourceFolders.FOLDER
            space = self.viewport().width() - header.length() + header.sectionSize(folder)
            header.resizeSection(folder, max(header.sectionSizeHint(folder), space))
            self.fit_columns = False

    def dragEnterEvent(self, event):
        if event.possibleActions() & Qt.CopyAction and any(
            url.isLocalFile() and Path(url.toLocalFile()).is_dir()
            for url in event.mimeData().urls()
        ):
            event.setDropAction(Qt.CopyAction)
            event.accept()

    def dragMoveEvent(self, event):
        event.setDropAction(Qt.CopyAction)
        event.accept()

    def dropEvent(self, event):
        folders = [
            url.toLocalFile() for url in event.mimeData().urls()
            if url.isLocalFile() and Path(url.toLocalFile()).is_dir()
        ]
        if folders and event.possibleActions() & Qt.CopyAction:
            event.setDropAction(Qt.CopyAction)
            event.accept()
            self.foldersDropped.emit(folders)


class FolderItem(QTreeWidgetItem):
    def setCheckState(self, column, state):
        if column in (SourceFolders.RECURSIVE, SourceFolders.IMAGES, SourceFolders.SUBDIRS):
            self.setText(column, "✓" if state == Qt.Checked else "☐")
        else:
            super().setCheckState(column, state)

    def checkState(self, column):
        if column in (SourceFolders.RECURSIVE, SourceFolders.IMAGES, SourceFolders.SUBDIRS):
            return Qt.Checked if self.text(column) == "✓" else Qt.Unchecked
        return super().checkState(column)

    def __lt__(self, other):
        column = self.treeWidget().sortColumn()
        if column in (SourceFolders.RESULTS, SourceFolders.TOTAL, SourceFolders.DISK):
            left, right = self.data(column, Qt.DisplayRole), other.data(column, Qt.DisplayRole)
            if self.treeWidget().percentage and column != SourceFolders.DISK:
                first = self.data(SourceFolders.DISK,Qt.DisplayRole)
                second = other.data(SourceFolders.DISK,Qt.DisplayRole)
                left = (left / first, left) if first else None
                right = (right / second, right) if second else None
            return (left is not None, left) < (right is not None, right)
        if column == SourceFolders.FOLDER:
            return self.text(column).casefold() < other.text(column).casefold()
        return self.checkState(column).value < other.checkState(column).value


class FrameAnalysis(QDockWidget):
    def __init__(self, parent, frames, frame_quality):
        super().__init__("Frame Analysis", parent)
        self.setObjectName("FrameAnalysis")
        content = QWidget()
        content.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self.frame_count = QSpinBox()
        self.frame_count.setRange(1, 2_147_483_647)
        self.frame_count.setValue(frames)
        self.frame_count.setToolTip(
            "Refresh Media to sample the middle of each equal segment. Two frames sample 25% and 75%."
        )
        form = QFormLayout(content)
        form.addRow("Frames per video", self.frame_count)
        self.frame_quality = QComboBox()
        self.frame_quality.addItems(list(FRAME_QUALITY))
        self.frame_quality.setCurrentText(frame_quality)
        self.frame_quality.setToolTip(
            "Applies to new video frames only. Saved frames are reused.\n"
            "Maximum long edge and JPEG quality\n"
            + "\n".join(f"{name} — {edge} px, {quality}" for name, (edge, quality) in FRAME_QUALITY.items())
        )
        form.addRow("Saved analysis frame quality", self.frame_quality)
        self.setWidget(content)


class SourceFolders(QDockWidget):
    ENABLED, FOLDER, RECURSIVE, SUBDIRS, RESULTS, TOTAL, DISK, IMAGES = range(8)
    stats_requested = Signal()
    catalog_stats = Signal(object)
    stats_changed = Signal(int)
    changed = Signal()
    recursive_changed = Signal()
    images_changed = Signal()
    subdirs_changed = Signal()
    purge_requested = Signal(object)
    rescan_requested = Signal(object)

    def __init__(self, parent, folders, direct_only, disabled, scan_threads, catalog_path):
        super().__init__("Source folders", parent)
        self.setObjectName("SourceFolders")
        self.split = QSplitter(Qt.Vertical)
        self.split.setChildrenCollapsible(False)
        body = QWidget()
        dock_layout = QVBoxLayout(body)
        dock_layout.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search folder paths")
        self.search.setAccessibleName("Search folder paths")
        self.search.setClearButtonEnabled(True)
        dock_layout.addWidget(self.search)
        dock_layout.addWidget(self.split)
        self.setWidget(body)
        self.roots = FolderList()
        self.roots.percentage = parent.preference("sources/scanDisplay","Percentage") == "Percentage"
        delegate = SourceCountDelegate(self.roots)
        for column in (self.TOTAL,self.RESULTS):
            self.roots.setItemDelegateForColumn(column,delegate)
        self.roots.setHorizontalScrollMode(QTreeWidget.ScrollPerPixel)
        self.roots.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.search.textChanged.connect(self.filter_paths)
        self.roots.setSelectionMode(QTreeWidget.ExtendedSelection)
        self.roots.foldersDropped.connect(self.add_folders)
        self.roots.setRootIsDecorated(False)
        self.roots.setHeaderLabels(["Use", "Folder", "Recursive", "Subdirs", "Display", "Scan", "Disk", "Images"])
        titles = self.roots.headerItem()
        for column in (self.RECURSIVE, self.SUBDIRS, self.IMAGES, self.RESULTS, self.TOTAL, self.DISK):
            titles.setData(column, Qt.AccessibleTextRole, titles.text(column))
            if column in (self.RECURSIVE, self.SUBDIRS, self.IMAGES):
                titles.setToolTip(column, titles.text(column))
        self.roots.headerItem().setToolTip(self.RESULTS, "Items shown in the grid")
        self.roots.headerItem().setToolTip(self.TOTAL, "Items indexed in the database")
        self.roots.headerItem().setToolTip(self.DISK, "Media files found on disk during folder discovery")
        self.counts = {}
        self.disk_scopes = {}
        header = self.roots.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setSectionsMovable(True)
        header.setFirstSectionMovable(True)
        header.setSortIndicator(-1, Qt.AscendingOrder)
        self.roots.setSortingEnabled(True)
        for column in (self.ENABLED, self.RECURSIVE, self.SUBDIRS, self.RESULTS, self.TOTAL, self.DISK, self.IMAGES):
            header.resizeSection(column, header.sectionSizeHint(column))
        if parent.settings is not None and parent.settings.contains("sources/header"):
            # Qt can restore an older header's total length even after adding columns.
            # Copy its user settings onto the live header so the scroll range includes every section.
            saved_tree = QTreeWidget()
            saved_tree.setColumnCount(header.count())
            saved = saved_tree.header()
            saved.setStretchLastSection(False)
            saved.restoreState(parent.settings.value("sources/header"))
            for position in range(header.count()):
                column = saved.logicalIndex(position)
                header.moveSection(header.visualIndex(column), position)
                header.resizeSection(column, saved.sectionSize(column))
            header.setSortIndicator(saved.sortIndicatorSection(), saved.sortIndicatorOrder())
            if not parent.settings.contains("sources/headerWithTotals"):
                header.moveSection(header.visualIndex(self.TOTAL), header.visualIndex(self.RESULTS) + 1)
            if not parent.settings.contains("sources/headerWithDisk"):
                header.moveSection(header.visualIndex(self.DISK), header.visualIndex(self.TOTAL) + 1)
                header.resizeSection(self.TOTAL, max(header.sectionSize(self.TOTAL), header.sectionSizeHint(self.TOTAL)))
            self.roots.fit_columns = False
        header.setStretchLastSection(False)
        self.roots.setMinimumHeight(header.sizeHint().height() + self.roots.fontMetrics().height()
                                    + self.roots.horizontalScrollBar().sizeHint().height() + 8)
        if parent.settings is None or not parent.settings.contains("sources/headerWithImages"):
            header.moveSection(header.visualIndex(self.IMAGES), header.visualIndex(self.SUBDIRS))
        self.roots.setTextElideMode(Qt.ElideLeft)
        self.roots.setContextMenuPolicy(Qt.CustomContextMenu)
        self.roots.customContextMenuRequested.connect(self.folder_menu)
        subdirs = set(map(Path, parent.preference("sources/subdirs", [])))
        self.video_only = set(map(Path, parent.preference("sources/videoOnly", [])))
        self.catalog_path = catalog_path
        self.settings = parent.settings
        self.history = set(map(Path, parent.preference("sources/history", [])))
        self.history.update(map(Path, parent.preference("folders", [])))
        self.history.update(map(Path, folders))
        self.show_all = QCheckBox("Show all sources")
        self.show_all.toggled.connect(self.refresh_history)
        for folder in folders:
            path = Path(folder)
            self.insert_folder(folder, path not in direct_only, path not in disabled, path in subdirs)
        self.roots.itemChanged.connect(self.source_changed)
        saved_disk = parent.preference("sources/diskCounts", "")
        if saved_disk:
            scopes, direct = json.loads(saved_disk)
            self.update_disk_counts({Path(p): recursive for p, recursive in scopes.items()},
                                    {Path(p): count for p, count in direct.items()})
        self.roots.itemDoubleClicked.connect(self.open_source)
        self.split.addWidget(self.roots)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        controls = QWidget()
        layout = QVBoxLayout(controls)
        layout.setAlignment(Qt.AlignTop)
        self.split.addWidget(self.scroll)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 0)
        form = QFormLayout()
        self.scan_threads = QSpinBox()
        self.scan_threads.setRange(1, 64)
        self.scan_threads.setValue(scan_threads)
        form.addRow("Scan threads", self.scan_threads)
        layout.addLayout(form)
        self.auto_faces = QCheckBox("Auto Detect Faces")
        self.auto_labels = QCheckBox("Auto Detect Labels")
        self.auto_poses = QCheckBox("Auto Detect Poses")
        layout.addWidget(self.auto_faces)
        layout.addWidget(self.auto_labels)
        layout.addWidget(self.auto_poses)
        self.auto_detectors = {}
        for key, title in (("skin_tones", "Skin Tones"), ("hair", "Hair Color"), ("segments", "Segments"),
                           ("audio", "Audio"), ("overlays", "Overlays"), ("censorships", "Censorships"), ("depth", "Depth")):
            checkbox = QCheckBox(f"Auto Detect {title}")
            checkbox.setChecked(parent.preference(f"sources/auto/{key}", False))
            self.auto_detectors[key] = checkbox
            layout.addWidget(checkbox)
        self.manage = QPushButton("Manage Source Folders")
        self.manage.clicked.connect(self.manage_folders)
        dock_layout.addWidget(self.manage)
        self.remove_nested = QPushButton("Remove Nested Sources")
        self.remove_nested.setToolTip("Remove configured folders that have a parent in the source list. Parent settings are preserved.")
        self.remove_nested.clicked.connect(self.remove_nested_sources)
        dock_layout.addWidget(self.remove_nested)
        self.refresh_media = QPushButton("Refresh Media")
        self.refresh_media.setToolTip(
            "Load photos and videos, previews, colors and visual similarity data. "
            "Automatic detection skips previously processed photos and video frames."
        )
        dock_layout.addWidget(self.refresh_media)
        self.stop = QPushButton("Stop")
        self.stop.setEnabled(False)
        dock_layout.addWidget(self.stop)
        layout.addWidget(self.show_all)
        self.scroll.setWidget(controls)
        self.split.setSizes([self.roots.sizeHint().height(), controls.sizeHint().height()])
        if self.settings is not None and self.settings.contains("sources/split"):
            self.split.restoreState(self.settings.value("sources/split"))
        self.remember_folders()

    def manage_folders(self):
        dialog = SourceManager(self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()

    def remember_folders(self):
        self.history.update(map(Path, self.folders()))
        if self.settings is not None:
            self.settings.setValue("sources/history", sorted(map(str, self.history)))

    def refresh_history(self):
        existing = {Path(item.text(self.FOLDER)): item for item in self.all_rows()
                    if item.data(self.FOLDER, Qt.UserRole)}
        historical = set()
        if self.show_all.isChecked():
            historical.update(self.history)
            if self.TOTAL in self.counts:
                historical.update(self.counts[self.TOTAL][0])
            historical.difference_update(map(Path, self.folders()))
        removed = existing.keys() - historical
        added = historical - existing.keys()
        if not (added or removed):
            return
        with QSignalBlocker(self.roots):
            sorting = self.roots.isSortingEnabled()
            self.roots.setSortingEnabled(False)
            for path in removed:
                self.roots.takeTopLevelItem(self.roots.indexOfTopLevelItem(existing[path]))
            for path in sorted(added):
                item = self.insert_folder(str(path), False, False)
                item.setData(self.FOLDER, Qt.UserRole, True)
                for column in (self.RECURSIVE, self.SUBDIRS):
                    item.setText(column, "")
                font = item.font(self.FOLDER)
                font.setItalic(True)
                item.setFont(self.FOLDER, font)
                origin = "Previous source" if path in self.history else "Indexed containing folder"
                item.setToolTip(self.FOLDER, f"{origin}\n{path}")
            self.roots.setSortingEnabled(sorting)

    def open_source(self, item, column):
        if column == self.FOLDER:
            open_folder(Path(item.text(self.FOLDER)))

    def source_changed(self, item, column):
        if column == self.IMAGES:
            self.record_images([item])
            return
        if item.data(self.FOLDER, Qt.UserRole):
            if column == self.ENABLED and item.checkState(column) == Qt.Checked:
                with QSignalBlocker(self.roots):
                    item.setData(self.FOLDER, Qt.UserRole, None)
                    item.setToolTip(self.FOLDER, item.text(self.FOLDER))
                    font = item.font(self.FOLDER)
                    font.setItalic(False)
                    item.setFont(self.FOLDER, font)
                    for field in (self.RECURSIVE, self.SUBDIRS):
                        item.setCheckState(field, Qt.Unchecked)
                self.remember_folders()
                self.changed.emit()
            return
        if column == self.SUBDIRS:
            self.subdirs_changed.emit()
        elif column == self.RECURSIVE:
            self.update_disk_row(item)
            self.recursive_changed.emit()
        elif column == self.ENABLED:
            self.changed.emit()

    def insert_folder(self, path, recursive, enabled=True, subdirs=False):
        item = FolderItem(["", path, "", ""])
        for column in (self.RESULTS, self.TOTAL, self.DISK):
            self.set_count(item, column, Path(path).absolute(), recursive)
            item.setTextAlignment(column, Qt.AlignRight | Qt.AlignVCenter)
        item.setToolTip(self.ENABLED, "Include this source in the grid and scans")
        item.setCheckState(self.ENABLED, Qt.Checked if enabled else Qt.Unchecked)
        item.setToolTip(self.FOLDER, path)
        item.setToolTip(self.RECURSIVE, "Include media in all subfolders")
        item.setCheckState(self.RECURSIVE, Qt.Checked if recursive else Qt.Unchecked)
        item.setCheckState(self.IMAGES, Qt.Unchecked if Path(path).absolute() in self.video_only else Qt.Checked)
        item.setToolTip(self.SUBDIRS, "Show immediate subfolders as filters below search")
        item.setCheckState(self.SUBDIRS, Qt.Checked if subdirs else Qt.Unchecked)
        self.roots.addTopLevelItem(item)
        item.setHidden(self.search.text().casefold() not in path.casefold())
        return item

    def filter_paths(self, text):
        term = text.casefold()
        for item in self.all_rows():
            hidden = term not in item.text(self.FOLDER).casefold()
            if hidden and item.isSelected():
                item.setSelected(False)
            item.setHidden(hidden)

    def visible_sources(self):
        return (item for item in self.source_items() if not item.isHidden())

    def set_count(self, item, column, folder, recursive):
        item.setData(column, Qt.DisplayRole, self.count_for(column, folder, recursive))

    def count_for(self, column, folder, recursive):
        if column == self.DISK and not (
            (folder in self.disk_scopes and (not recursive or self.disk_scopes[folder]))
            or any(self.disk_scopes.get(parent) for parent in folder.parents)
        ):
            return None
        count = 0
        if column in self.counts:
            direct, tree = self.counts[column]
            count = (tree if recursive else direct)[folder]
        return count

    def set_count_mode(self, mode):
        self.roots.percentage = mode == "Percentage"
        header = self.roots.header()
        self.roots.sortItems(header.sortIndicatorSection(),header.sortIndicatorOrder())
        self.roots.viewport().update()

    @Slot(object)
    def set_totals(self, counts):
        self.set_counts(self.TOTAL, counts)
        if self.show_all.isChecked():
            self.refresh_history()

    def update_disk_row(self, row):
        self.set_count(row, self.DISK, Path(row.text(self.FOLDER)).absolute(),
                       row.checkState(self.RECURSIVE) == Qt.Checked)

    @Slot(object, object)
    def update_disk_counts(self, roots, counts):
        direct = Counter()
        if self.DISK in self.counts:
            for directory, n in self.counts[self.DISK][0].items():
                if directory not in roots and not any(roots.get(parent) for parent in directory.parents):
                    direct[directory] = n
        direct.update(counts)
        for folder, recursive in roots.items():
            self.disk_scopes[folder] = recursive or self.disk_scopes.get(folder, False)
        self.set_counts(self.DISK, direct)
        if self.roots.percentage:
            header = self.roots.header()
            if header.sortIndicatorSection() in (self.RESULTS,self.TOTAL):
                self.roots.sortItems(header.sortIndicatorSection(),header.sortIndicatorOrder())
            self.roots.viewport().update()
        if self.settings is not None:
            self.settings.setValue("sources/diskCounts", json.dumps((
                {str(p): recursive for p, recursive in self.disk_scopes.items()},
                {str(p): n for p, n in direct.items()},
            )))

    def set_counts(self, column, counts):
        direct = Counter()
        tree = Counter()
        for directory, n in counts.items():
            path = Path(directory)
            direct[path] += n
            tree[path] += n
            for parent in path.parents:
                tree[parent] += n
        self.counts[column] = direct, tree
        with QSignalBlocker(self.roots):
            # Updating a sorted column can move rows while we iterate.
            for item in list(self.all_rows()):
                folder = Path(item.text(self.FOLDER)).absolute()
                self.set_count(item, column, folder, item.checkState(self.RECURSIVE) == Qt.Checked)

        self.stats_changed.emit(column)

    def source_items(self):
        return (item for item in self.all_rows() if not item.data(self.FOLDER, Qt.UserRole))

    def all_rows(self):
        for i in range(self.roots.topLevelItemCount()):
            yield self.roots.topLevelItem(i)

    def folders(self):
        return [item.text(self.FOLDER) for item in self.source_items()]

    def folders_with_state(self, column, state):
        return [
            item.text(self.FOLDER) for item in self.source_items()
            if item.checkState(column) == state
        ]

    def enabled_roots(self):
        return {
            Path(item.text(self.FOLDER)).absolute(): item.checkState(self.RECURSIVE) == Qt.Checked
            for item in self.source_items() if item.checkState(self.ENABLED) == Qt.Checked
        }

    def subdir_roots(self):
        return [
            Path(item.text(self.FOLDER)).absolute() for item in self.source_items()
            if item.checkState(self.ENABLED) == Qt.Checked and item.checkState(self.SUBDIRS) == Qt.Checked
        ]

    def add_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Add folder")
        if path:
            self.add_folders([path])

    def add_folders(self, paths):
        existing = set(map(Path, self.folders()))
        new = [path for path in dict.fromkeys(map(Path, paths)) if path not in existing]
        for path in new:
            self.insert_folder(str(path), recursive=False)
        if new:
            self.remember_folders()
            self.refresh_history()
            self.changed.emit()

    def remove_folder(self):
        selected = [item for item in self.roots.selectedItems() if not item.data(self.FOLDER, Qt.UserRole)]
        self.remove_rows(selected)

    def remove_rows(self, selected):
        for item in selected:
            self.roots.takeTopLevelItem(self.roots.indexOfTopLevelItem(item))
        if selected:
            self.refresh_history()
            self.changed.emit()

    def remove_nested_sources(self):
        rows = [(Path(item.text(self.FOLDER)).absolute(), item) for item in self.source_items()]
        folders = {path for path, _ in rows}
        nested = [item for path, item in rows if any(parent in folders for parent in path.parents)]
        if nested:
            with QSignalBlocker(self.roots):
                for item in nested:
                    self.roots.takeTopLevelItem(self.roots.indexOfTopLevelItem(item))
            self.refresh_history()
            self.changed.emit()

    def confirm_purge(self, folders):
        message = ("Permanently remove these folders, their subfolders and their results from the database?"
                   "\nMedia files stay on disk.\n\n" + "\n".join(map(str, folders)))
        if QMessageBox.question(self, "Remove from database", message,
                                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
            return
        roots = set(folders)
        with QSignalBlocker(self.roots):
            for item in list(self.all_rows()):
                path = Path(item.text(self.FOLDER))
                if path in roots or roots.intersection(path.parents):
                    self.roots.takeTopLevelItem(self.roots.indexOfTopLevelItem(item))
        self.history = {p for p in self.history if p not in roots and not roots.intersection(p.parents)}
        self.remember_folders()
        if self.settings is not None:
            self.settings.setValue("folders", self.folders())
        self.purge_requested.emit(roots)

    def set_all_sources(self, state):
        self.set_enabled_rows(list(self.visible_sources()), state)

    def set_enabled_rows(self, rows, state):
        with QSignalBlocker(self.roots):
            for item in rows:
                item.setCheckState(self.ENABLED, state)
        self.changed.emit()

    def set_folder_option(self, rows, column, state):
        with QSignalBlocker(self.roots):
            for row in rows:
                row.setCheckState(column, state)
                if column == self.RECURSIVE:
                    self.update_disk_row(row)
        if column == self.IMAGES:
            self.record_images(rows)
        elif column == self.RECURSIVE:
            self.recursive_changed.emit()
        else:
            self.subdirs_changed.emit()

    def record_images(self, rows):
        for row in rows:
            path = Path(row.text(self.FOLDER)).absolute()
            if row.checkState(self.IMAGES) == Qt.Checked:
                self.video_only.discard(path)
            else:
                self.video_only.add(path)
        self.save_images(rows)

    def save_images(self, rows):
        self.stats_changed.emit(self.IMAGES)
        if self.settings is not None:
            self.settings.setValue("sources/videoOnly", sorted(map(str, self.video_only)))
        if any(row.checkState(self.ENABLED) == Qt.Checked for row in rows):
            self.images_changed.emit()

    def folder_menu(self, position):
        item = self.roots.itemAt(position)
        if item is not None and not item.isSelected():
            self.roots.setCurrentItem(item, self.FOLDER, QItemSelectionModel.ClearAndSelect)
        selected = self.roots.selectedItems() if item is not None else []
        paths = [Path(row.text(self.FOLDER)).absolute() for row in selected]
        self.show_folder_menu(self.roots, position, paths, list(self.visible_sources()), self.search.text())

    def show_folder_menu(self, view, position, paths, visible, search):
        menu = QMenu(view)
        menu.addAction("Add folder...", self.add_folder)
        states = {row.checkState(self.ENABLED) for row in visible}
        scope = "matching" if search else "All"
        for verb, state in (("Enable", Qt.Checked), ("Disable", Qt.Unchecked)):
            action = menu.addAction(f"{verb} {scope}", lambda checked=False, state=state:
                                    self.set_enabled_rows(visible, state))
            action.setEnabled(any(current != state for current in states))
        if paths:
            by_path = {Path(row.text(self.FOLDER)).absolute(): row for row in self.all_rows()}
            rows = [by_path[path] for path in paths if path in by_path and not by_path[path].data(self.FOLDER, Qt.UserRole)]
            roots = {path: path in by_path and by_path[path].checkState(self.RECURSIVE) == Qt.Checked for path in paths}
            add_folder_actions(menu, paths)
            rescan = menu.addAction("Rescan", lambda: self.rescan_requested.emit(roots))
            rescan.setEnabled(self.refresh_media.isEnabled())
            for column in (self.RECURSIVE, self.IMAGES, self.SUBDIRS):
                label = self.roots.headerItem().text(column)
                for verb, state in (("Enable", Qt.Checked), ("Disable", Qt.Unchecked)):
                    action = menu.addAction(f"{verb} {label}")
                    if column == self.IMAGES:
                        action.triggered.connect(lambda checked=False, state=state: self.set_image_paths(paths, state))
                        action.setEnabled(any((path not in self.video_only) != (state == Qt.Checked) for path in paths))
                    else:
                        action.triggered.connect(lambda checked=False, column=column, state=state:
                                                 self.set_folder_option(rows, column, state))
                        action.setEnabled(any(row.checkState(column) != state for row in rows))
            if rows:
                menu.addAction("Remove from list", lambda: self.remove_rows(rows))
            purge = menu.addAction("Remove from database…", lambda: self.confirm_purge(paths))
            purge.setEnabled(not self.parentWidget().scanning and self.parentWidget().restore_job is None)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(view.viewport().mapToGlobal(position))

    def set_image_paths(self, paths, state):
        selected = set(paths)
        if state == Qt.Checked:
            self.video_only.difference_update(selected)
        else:
            self.video_only.update(selected)
        rows = [row for row in self.all_rows() if Path(row.text(self.FOLDER)).absolute() in selected]
        with QSignalBlocker(self.roots):
            for row in rows:
                row.setCheckState(self.IMAGES, state)
        self.save_images(rows)


class ManagedFolders(QAbstractTableModel):
    def __init__(self, panel, parent):
        super().__init__(parent)
        self.panel = panel
        self.paths = []
        self.totals = None
        self.request_timer = QTimer(self, singleShot=True, interval=500)
        self.reading_stats = False
        self.stats_due = False
        self.request_timer.timeout.connect(self.request_stats)
        panel.catalog_stats.connect(self.set_totals)
        self.reload()
        self.request_stats()
        for signal in (panel.changed, panel.recursive_changed, panel.subdirs_changed, panel.purge_requested):
            signal.connect(self.reload)
        panel.stats_changed.connect(self.update_stats)

    def reload(self):
        panel = self.panel
        configured = {Path(row.text(panel.FOLDER)).absolute(): row for row in panel.source_items()}
        folders = configured.keys() | panel.history
        if self.totals is not None:
            folders.update(self.totals[0])
        self.configured = configured
        if len(folders) != len(self.paths) or not folders.issuperset(self.paths):
            self.beginResetModel()
            self.paths = sorted(folders)
            self.endResetModel()
        elif self.paths:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.paths)-1, self.columnCount()-1))

    def request_stats(self):
        if self.reading_stats:
            self.stats_due = True
        else:
            self.reading_stats = True
            self.panel.stats_requested.emit()

    def set_totals(self, totals):
        self.reading_stats = False
        self.totals = totals
        self.reload()
        if self.stats_due:
            self.stats_due = False
            self.request_timer.start()

    def update_stats(self, column):
        if column == self.panel.TOTAL:
            self.request_timer.start()
        elif self.paths:
            self.dataChanged.emit(self.index(0, column), self.index(len(self.paths)-1, column))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.paths)

    def columnCount(self, parent=QModelIndex()):
        return self.panel.roots.columnCount()

    def headerData(self, section, orientation, role):
        if orientation == Qt.Horizontal and role in (Qt.DisplayRole, Qt.ToolTipRole):
            return self.panel.roots.headerItem().data(section, role)
        return super().headerData(section, orientation, role)

    def data(self, index, role):
        panel = self.panel
        path = self.paths[index.row()]
        column = index.column()
        if column == panel.FOLDER and role in (Qt.DisplayRole, Qt.ToolTipRole):
            return str(path)
        row = self.configured.get(path)
        if column == panel.ENABLED:
            state = row.checkState(column) if row is not None else Qt.Unchecked
            if role == Qt.CheckStateRole:
                return state
            if role == Qt.UserRole:
                return state.value
        if column == panel.FOLDER and role == Qt.UserRole:
            return str(path).casefold()
        if role in (Qt.DisplayRole, Qt.UserRole):
            if column in (panel.RESULTS, panel.TOTAL, panel.DISK):
                recursive = row is not None and row.checkState(panel.RECURSIVE) == Qt.Checked
                if column == panel.TOTAL:
                    return self.totals[int(recursive)][path] if self.totals is not None else None
                return panel.count_for(column, path, recursive)
            if column == panel.IMAGES:
                return "☐" if path in panel.video_only else "✓"
            if row is not None:
                return row.text(column)

    def flags(self, index):
        flags = super().flags(index)
        if index.column() == self.panel.ENABLED:
            flags |= Qt.ItemIsUserCheckable
        return flags

    def setData(self, index, value, role):
        if index.column() != self.panel.ENABLED or role != Qt.CheckStateRole:
            return False
        path = self.paths[index.row()]
        row = self.configured.get(path)
        if row is None:
            self.panel.add_folders([path])
        else:
            row.setCheckState(index.column(), Qt.CheckState(value))
        return True


class SourceManager(QDialog):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.setWindowTitle("Manage Source Folders")
        self.resize(1000, 600)
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText(panel.search.placeholderText())
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.model = ManagedFolders(panel, self)
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setSortRole(Qt.UserRole)
        self.proxy.setFilterKeyColumn(panel.FOLDER)
        self.proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.search.textChanged.connect(self.proxy.setFilterFixedString)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.ExtendedSelection)
        self.table.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setSectionResizeMode(panel.FOLDER, QHeaderView.Stretch)
        for column in range(self.model.columnCount()):
            if column != panel.FOLDER:
                self.table.setColumnWidth(column, max(50, self.table.horizontalHeader().sectionSizeHint(column)))
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.folder_menu)
        self.table.doubleClicked.connect(self.open_source)
        layout.addWidget(self.table)
        self.remove_nested = QPushButton(panel.remove_nested.text())
        self.remove_nested.clicked.connect(panel.remove_nested_sources)
        layout.addWidget(self.remove_nested)

    def path_at(self, index):
        return self.model.paths[self.proxy.mapToSource(index).row()]

    def open_source(self, index):
        if index.column() == self.panel.FOLDER:
            open_folder(self.path_at(index))

    def folder_menu(self, position):
        index = self.table.indexAt(position)
        selection = self.table.selectionModel()
        paths = []
        if index.isValid():
            if not selection.isSelected(index):
                selection.setCurrentIndex(index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
            paths = [self.path_at(row) for row in selection.selectedRows()]
        term = self.search.text().casefold()
        visible = [row for path, row in self.model.configured.items() if term in str(path).casefold()]
        self.panel.show_folder_menu(self.table, position, paths, visible, term)
