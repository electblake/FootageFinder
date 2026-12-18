from pathlib import Path

from PySide6.QtCore import QItemSelectionModel, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QHeaderView,
    QMenu,
    QPushButton,
    QSpinBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)


def open_folder(path):
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.absolute())))


def add_folder_actions(menu, paths):
    if len(paths) == 1:
        path = paths[0].absolute()
        menu.addAction("Reveal in File Explorer", lambda: open_folder(path))
        menu.addAction("Copy path", lambda: QApplication.clipboard().setText(str(path)))


class FolderList(QTreeWidget):
    foldersDropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setDragDropMode(QTreeWidget.DropOnly)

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


class SourceFolders(QDockWidget):
    changed = Signal()

    def __init__(self, parent, folders, direct_only, frames, scan_threads):
        super().__init__("Source folders", parent)
        self.setObjectName("SourceFolders")
        body = QWidget()
        self.setWidget(body)
        layout = QVBoxLayout(body)
        self.roots = FolderList()
        self.roots.setSelectionMode(QTreeWidget.ExtendedSelection)
        self.roots.foldersDropped.connect(self.add_folders)
        self.roots.setRootIsDecorated(False)
        self.roots.setHeaderLabels(["Folder", "Recursive"])
        header = self.roots.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.roots.setMinimumHeight(110)
        self.roots.setTextElideMode(Qt.ElideLeft)
        self.roots.setContextMenuPolicy(Qt.CustomContextMenu)
        self.roots.customContextMenuRequested.connect(self.folder_menu)
        for folder in folders:
            self.insert_folder(folder, Path(folder) not in direct_only)
        self.roots.itemChanged.connect(lambda: self.changed.emit())
        self.roots.itemDoubleClicked.connect(lambda item: open_folder(Path(item.text(0))))
        layout.addWidget(self.roots, 1)
        self.frame_count = QSpinBox()
        self.frame_count.setRange(1, 2_147_483_647)
        self.frame_count.setValue(frames)
        self.frame_count.setToolTip(
            "Refresh Media to sample the middle of each equal segment. Two frames sample 25% and 75%."
        )
        form = QFormLayout()
        form.addRow("Frames per video", self.frame_count)
        self.scan_threads = QSpinBox()
        self.scan_threads.setRange(1, 64)
        self.scan_threads.setValue(scan_threads)
        form.addRow("Scan threads", self.scan_threads)
        layout.addLayout(form)
        self.auto_faces = QCheckBox("Auto Detect Faces")
        self.auto_labels = QCheckBox("Auto Detect Labels")
        layout.addWidget(self.auto_faces)
        layout.addWidget(self.auto_labels)
        self.refresh_media = QPushButton("Refresh Media")
        self.refresh_media.setToolTip(
            "Load photos and videos, previews, colors and visual similarity data. "
            "Automatic detection skips previously processed photos and video frames."
        )
        layout.addWidget(self.refresh_media)
        self.stop = QPushButton("Stop")
        self.stop.setEnabled(False)
        layout.addWidget(self.stop)

    def insert_folder(self, path, recursive):
        item = QTreeWidgetItem([path, ""])
        item.setToolTip(0, path)
        item.setToolTip(1, "Include media in all subfolders")
        item.setCheckState(1, Qt.Checked if recursive else Qt.Unchecked)
        self.roots.addTopLevelItem(item)

    def source_items(self):
        for i in range(self.roots.topLevelItemCount()):
            yield self.roots.topLevelItem(i)

    def folders(self):
        return [item.text(0) for item in self.source_items()]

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
            self.changed.emit()

    def remove_folder(self):
        selected = self.roots.selectedItems()
        for item in selected:
            self.roots.takeTopLevelItem(self.roots.indexOfTopLevelItem(item))
        if selected:
            self.changed.emit()

    def folder_menu(self, position):
        item = self.roots.itemAt(position)
        menu = QMenu(self.roots)
        menu.addAction("Add folder...", self.add_folder)
        if item is not None:
            if not item.isSelected():
                self.roots.setCurrentItem(item, 0, QItemSelectionModel.ClearAndSelect)
            add_folder_actions(menu, [Path(row.text(0)) for row in self.roots.selectedItems()])
            menu.addAction("Remove", self.remove_folder)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.roots.viewport().mapToGlobal(position))
