import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QItemSelectionModel, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDockWidget,
    QHeaderView,
    QMenu,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .sources import add_folder_actions


def folder_name(path):
    return path.anchor if path == path.parent else path.name


def child_directories(roots):
    children = set()
    for root in roots:
        with os.scandir(root) as entries:
            children.update(
                Path(entry.path) for entry in entries if entry.is_dir(follow_symlinks=False)
            )
    return children


class PathFilters(QDockWidget):
    changed = Signal()

    def __init__(self, parent):
        super().__init__("Path filters", parent)
        self.setObjectName("PathFilters")
        self.history = set(map(Path, parent.preference("paths/history", [])))
        self.recursive = set(parent.preference("paths/recursive", []))
        self.excluded = set()
        self.groups = {}
        self.roots = set()
        self.children_paths = set()
        self.dismissed = set()
        self.poll = QTimer(self, interval=25)
        self.poll.timeout.connect(self.finish_scan)

        body = QWidget()
        self.setWidget(body)
        layout = QVBoxLayout(body)
        self.tree = QTreeWidget()
        self.tree.setSelectionMode(QTreeWidget.ExtendedSelection)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.folder_menu)
        self.tree.setRootIsDecorated(False)
        self.tree.setHeaderLabels(["Folder", "Recursive"])
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.itemChanged.connect(self.toggle)
        layout.addWidget(self.tree)
        self.sources = QCheckBox("Include source folders")
        self.sources.setChecked(parent.preference("paths/sources", False))
        self.sources.toggled.connect(self.refresh)
        layout.addWidget(self.sources)
        self.subfolders = QCheckBox("Include subfolder dirs")
        self.subfolders.setChecked(parent.preference("paths/subfolders", False))
        self.subfolders.toggled.connect(self.scan_children)
        self.subfolders.toggled.connect(self.changed)
        layout.addWidget(self.subfolders)

    def save(self, settings):
        settings.setValue("paths/sources", self.sources.isChecked())
        settings.setValue("paths/subfolders", self.subfolders.isChecked())
        settings.setValue("paths/recursive", sorted(self.recursive))

    def record(self, destinations, settings):
        self.history.update(destinations)
        self.dismissed.difference_update(self.history)
        self.save_history(settings)
        self.populate()

    def save_history(self, settings):
        if settings is not None:
            settings.setValue("paths/history", sorted(map(str, self.history)))

    def folder_menu(self, position):
        item = self.tree.itemAt(position)
        if item is None:
            return
        if not item.isSelected():
            self.tree.setCurrentItem(item, 0, QItemSelectionModel.ClearAndSelect)
        keys = {row.text(0).casefold() for row in self.tree.selectedItems()}
        paths = [path for key in keys for path in self.groups[key]]
        menu = QMenu(self.tree)
        add_folder_actions(menu, paths)
        menu.addAction("Remove", lambda: self.remove_filters(keys, paths))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.tree.viewport().mapToGlobal(position))

    def remove_filters(self, keys, paths):
        self.history.difference_update(paths)
        self.save_history(self.parent().settings)
        self.dismissed.update(paths)
        self.excluded.difference_update(keys)
        self.recursive.difference_update(keys)
        self.refresh()

    def set_roots(self, roots):
        previous = self.groups.keys()
        self.roots = set(roots)
        self.children_paths = {p for p in self.children_paths if p.parent in self.roots}
        self.scan_children()
        # Drop orphaned names immediately, even while the remaining roots are scanned.
        removed = previous - self.groups.keys()
        self.excluded.difference_update(removed)
        self.recursive.difference_update(removed)

    def scan_children(self):
        self.poll.stop()
        if self.subfolders.isChecked() and self.roots:
            pool = ThreadPoolExecutor(max_workers=1)
            self.scan = pool.submit(child_directories, self.roots)
            pool.shutdown(wait=False)
            self.poll.start()
        else:
            self.children_paths.clear()
        self.populate()

    def finish_scan(self):
        if self.scan.done():
            self.poll.stop()
            self.children_paths = self.scan.result()
            self.refresh()

    def refresh(self):
        self.populate()
        self.changed.emit()

    def populate(self):
        paths = self.history | self.children_paths
        if self.sources.isChecked():
            paths.update(self.roots)
        if not self.poll.isActive():
            self.dismissed.intersection_update(paths)
        paths.difference_update(self.dismissed)
        groups = defaultdict(list)
        for path in sorted(paths):
            groups[folder_name(path).casefold()].append(path)
        if not self.poll.isActive():
            self.excluded.intersection_update(groups)
        if groups == self.groups:
            return
        self.groups = groups
        with QSignalBlocker(self.tree):
            self.tree.clear()
            for key, folders in sorted(self.groups.items()):
                item = QTreeWidgetItem([folder_name(folders[0]), ""])
                item.setToolTip(0, "\n".join(map(str, folders)))
                item.setCheckState(0, Qt.Unchecked if key in self.excluded else Qt.Checked)
                item.setCheckState(1, Qt.Checked if key in self.recursive else Qt.Unchecked)
                self.tree.addTopLevelItem(item)

    def pending_exclusions(self):
        return self.poll.isActive() and bool(self.excluded)

    def toggle(self, item, column):
        key = item.text(0).casefold()
        names = self.excluded if column == 0 else self.recursive
        active = Qt.Unchecked if column == 0 else Qt.Checked
        if item.checkState(column) == active:
            names.add(key)
        else:
            names.discard(key)
        self.changed.emit()

    def filters(self):
        direct, recursive = set(), set()
        for key in self.excluded & self.groups.keys():
            paths = recursive if key in self.recursive else direct
            paths.update(self.groups[key])
        return frozenset(direct), frozenset(recursive)
