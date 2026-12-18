"""Manage the ONNX detectors shared by the Labels panel and indexer."""

from functools import partial
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from urllib.parse import quote, unquote, urlsplit
from urllib.request import urlopen

from PySide6.QtCore import QLocale, Qt, QThread, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
)

from .models import DETECTORS, detector_names, export_detector, session


def download_icon(color):
    pixmap = QPixmap()
    pixmap.loadFromData(
        f"""
        <svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 24 24">
          <path fill="none" stroke="{color.name()}" stroke-width="2" stroke-linecap="round"
                stroke-linejoin="round" d="M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5"/>
        </svg>
    """.encode()
    )
    return QIcon(pixmap)


def detectors(data):
    models = DETECTORS.copy()
    for path in sorted(data.glob("*.onnx")):
        models.setdefault(path.name, path.stem)
    return models


def hugging_face_url(value):
    path = unquote(urlsplit(value).path).strip("/")
    owner, repo, file = path.split("/", 2)
    if file.startswith(("blob/", "resolve/")):
        file = file.split("/", 1)[1]
    else:
        file = "main/" + file
    return "https://huggingface.co/" + quote(f"{owner}/{repo}/resolve/{file}")


def install(data, source, value):
    data.mkdir(parents=True, exist_ok=True)
    if source == "Ultralytics":
        checkpoint = data / Path(value).name
        if checkpoint.suffix != ".pt":
            checkpoint = checkpoint.with_name(checkpoint.name + ".pt")
        model = checkpoint.with_suffix(".onnx")
        if not model.exists():
            export_detector(data, checkpoint)
        return model

    with TemporaryDirectory(dir=data) as folder:
        if source == "Hugging Face":
            url = hugging_face_url(value)
            file = Path(folder) / unquote(url.rsplit("/", 1)[1])
            with urlopen(url) as response, file.open("wb") as output:
                copyfileobj(response, output)
        else:
            file = Path(folder) / Path(value).name
            with Path(value).open("rb") as original, file.open("wb") as output:
                copyfileobj(original, output)
        if file.suffix.lower() == ".pt":
            export_detector(data, file)
        exported = file.with_suffix(".onnx")
        model = data / exported.name
        number = 1
        while (
            model.exists()
            or model.with_suffix(".pt").exists()
            or model.name in DETECTORS
        ):
            number += 1
            model = data / f"{exported.stem} ({number}).onnx"
        if file.suffix.lower() == ".pt":
            file.rename(model.with_suffix(".pt"))
        exported.rename(model)
        return model


class ModelJob(QThread):
    ready = Signal(str, int, int)

    def __init__(self, operation, parent):
        super().__init__(parent)
        self.operation = operation

    def run(self):
        for path in self.operation():
            self.ready.emit(
                path.name, path.stat().st_size, len(detector_names(session(path)))
            )


class ModelItem(QTableWidgetItem):
    def __lt__(self, other):
        if self.column() == 0:
            return self.checkState().value < other.checkState().value
        return self.data(Qt.UserRole) < other.data(Qt.UserRole)


class ManageYolo(QDialog):
    def __init__(self, data, enabled, parent):
        super().__init__(parent)
        self.data = data
        self.setWindowTitle("Manage YOLO")
        self.resize(760, 610)
        layout = QVBoxLayout(self)
        self.table = table = QTableWidget(0, 4)
        table.setHorizontalHeaderLabels(["Enabled", "Model", "Labels", "Download"])
        table.verticalHeader().hide()
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setAlternatingRowColors(True)
        for column, width in enumerate((95, 320, 95, 150)):
            table.setColumnWidth(column, width)
        layout.addWidget(table)
        self.checks = {}
        self.download_icon = download_icon(table.palette().buttonText().color())
        installed = []
        for name, title in detectors(data).items():
            path = data / name
            size = path.stat().st_size if path.exists() else 0
            if size:
                installed.append(path)
            self.add_model(name, title, name in enabled, size)
        table.sortItems(1)
        table.setSortingEnabled(True)

        self.add_box = QGroupBox("Add a model")
        fields = QGridLayout(self.add_box)
        layout.addWidget(self.add_box)
        self.name = QLineEdit()
        self.name.setPlaceholderText("yolo11n.pt")
        self.hub = QLineEdit()
        self.hub.setPlaceholderText("owner/repo/path/model.pt or Hugging Face file URL")
        for row, (source, field) in enumerate(
            (("Ultralytics", self.name), ("Hugging Face", self.hub))
        ):
            fields.addWidget(QLabel(source), row, 0)
            fields.addWidget(field, row, 1)
            button = QPushButton("Download")
            button.setEnabled(False)
            field.textChanged.connect(
                lambda text, b=button: b.setEnabled(bool(text.strip()))
            )
            button.clicked.connect(partial(self.download, source, field))
            fields.addWidget(button, row, 2)
        fields.addWidget(QLabel("Local file"), 2, 0)
        fields.addWidget(
            QLabel("Only load .pt and .onnx models from trusted sources."), 2, 1
        )
        browse = QPushButton("Browse…")
        browse.clicked.connect(self.browse)
        fields.addWidget(browse, 2, 2)
        self.notice = "Downloads and imports are kept even if you cancel."
        self.status = QLabel(self.notice)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        for caption, state in (
            ("Enable all", Qt.Checked),
            ("Disable all", Qt.Unchecked),
        ):
            button = QPushButton(caption)
            button.clicked.connect(partial(self.check_all, state))
            actions.addWidget(button)
        actions.addStretch()
        actions.addWidget(self.buttons)
        self.job = None
        if installed:
            self.run_job("Reading model labels…", lambda: installed, self.read_labels)

    def read_labels(self, name, size, count):
        row = self.checks[name].row()
        self.set_details(row, size, count)

    def add_model(self, name, title, enabled, size, count=None):
        row = self.table.rowCount()
        self.table.insertRow(row)
        check = ModelItem()
        check.setCheckState(Qt.Checked if enabled else Qt.Unchecked)
        self.checks[name] = check
        self.table.setItem(row, 0, check)
        item = QTableWidgetItem(title)
        item.setToolTip(name)
        self.table.setItem(row, 1, item)
        self.set_details(row, size, count)
        if not size:
            button = QToolButton()
            button.setIcon(self.download_icon)
            button.setAccessibleName(f"Download {title}")
            button.setToolTip(f"Download {title}")
            button.clicked.connect(partial(self.start, "Ultralytics", Path(name).stem))
            self.table.setCellWidget(row, 3, button)

    def set_details(self, row, size, count):
        labels = ModelItem(str(count) if count is not None else "—")
        labels.setData(Qt.UserRole, count if count is not None else -1)
        self.table.setItem(row, 2, labels)
        download = ModelItem(QLocale().formattedDataSize(size) if size else "")
        download.setData(Qt.UserRole, size)
        self.table.setItem(row, 3, download)

    def check_all(self, state):
        for item in self.checks.values():
            item.setCheckState(state)

    def enabled_models(self):
        return [
            name
            for name, item in self.checks.items()
            if item.checkState() == Qt.Checked
        ]

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import YOLO model", "", "YOLO (*.pt *.onnx)"
        )
        if path:
            self.start("Local file", path)

    def download(self, source, field):
        self.start(source, field.text().strip())

    def start(self, source, value):
        self.run_job(
            f"Preparing {Path(value).name}…",
            lambda: [install(self.data, source, value)],
            self.installed,
        )

    def run_job(self, status, operation, callback):
        self.status.setText(status)
        self.setEnabled(False)
        self.job = ModelJob(operation, self)
        self.job.ready.connect(callback)
        self.job.finished.connect(self.finished_job)
        self.job.start()

    def finished_job(self):
        self.setEnabled(True)
        self.status.setText(self.notice)
        self.job.deleteLater()
        self.job = None

    def reject(self):
        if self.job is None:
            super().reject()

    def installed(self, name, size, count):
        self.table.setSortingEnabled(False)
        if name in self.checks:
            row = self.checks[name].row()
            self.table.removeCellWidget(row, 3)
            self.set_details(row, size, count)
        else:
            self.add_model(name, Path(name).stem, True, size, count)
        self.table.setSortingEnabled(True)
        self.table.scrollToItem(self.checks[name])
