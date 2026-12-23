"""Select optional overlay packs from the manifest shipped with this app."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from urllib.parse import quote
from urllib.request import urlopen

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QHeaderView, QProgressDialog,
    QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

MANIFEST = Path(__file__).with_name("overlay-packs.json")
RELEASES = "https://github.com/electblake/FootageFinder/releases/download"


def download_packs(entries, directory, progress, canceled, releases=RELEASES):
    paths = []
    received = 0
    for entry in entries:
        path = directory / entry["filename"]
        url = f"{releases}/{quote(entry['tag'])}/{quote(path.name)}"
        digest = hashlib.sha256()
        with urlopen(url, timeout=60) as response, path.open("xb") as output:
            while chunk := response.read(1024 * 1024):
                if canceled():
                    return []
                output.write(chunk)
                digest.update(chunk)
                received += len(chunk)
                progress(entry["name"], received)
        if digest.hexdigest() != entry["sha256"] or path.stat().st_size != entry["size"]:
            raise ValueError(f"Downloaded pack does not match manifest: {path.name}")
        paths.append(path)
    return paths


class PackPicker(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Import overlay packs")
        self.files = []
        self.list = QTreeWidget()
        self.list.setRootIsDecorated(False)
        self.list.setHeaderLabels(["Pack", "Download size"])
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.list.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        entries = json.loads(MANIFEST.read_text(encoding="utf8"))
        for entry in sorted(entries.values(), key=lambda item: item["name"].casefold()):
            row = QTreeWidgetItem([entry["name"], f"{entry['size'] / 1024**2:.1f} MiB"])
            row.setData(0, Qt.UserRole, entry)
            row.setCheckState(0, Qt.Unchecked)
            self.list.addTopLevelItem(row)
        local = QPushButton("Import local ZIPs…")
        local.clicked.connect(self.choose_files)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        download = buttons.addButton("Download", QDialogButtonBox.AcceptRole)
        download.setEnabled(False)
        self.list.itemChanged.connect(lambda: download.setEnabled(bool(self.checked())))
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        buttons.addButton(local, QDialogButtonBox.ActionRole)
        layout = QVBoxLayout(self)
        layout.addWidget(self.list)
        layout.addWidget(buttons)
        self.resize(470, 470)

    def checked(self):
        rows = (self.list.topLevelItem(i) for i in range(self.list.topLevelItemCount()))
        return [row.data(0, Qt.UserRole) for row in rows if row.checkState(0) == Qt.Checked]

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Import overlay packs", "", "Overlay packs (*.zip)")
        if paths:
            self.files = list(map(Path, paths))
            self.accept()

    def download(self, directory):
        entries = self.checked()
        total = sum(entry["size"] for entry in entries)
        dialog = QProgressDialog("Downloading packs", "Cancel", 0, 1000, self.parentWidget())
        dialog.setWindowTitle("Import overlay packs")
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        canceled = Event()
        dialog.canceled.connect(canceled.set)
        state = (entries[0]["name"], 0)

        def progress(name, received):
            nonlocal state
            state = name, received

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(download_packs, entries, directory, progress, canceled.is_set)
            loop = QEventLoop()
            def update():
                name, received = state
                dialog.setLabelText(name)
                dialog.setValue(received * 1000 // total)
                if future.done():
                    loop.quit()
            timer = QTimer()
            timer.timeout.connect(update)
            timer.start(100)
            dialog.show()
            loop.exec()
            timer.stop()
            dialog.close()
            dialog.deleteLater()
            return future.result()
