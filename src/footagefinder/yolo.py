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
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .models import BUILTINS, DETECTORS, YoloRun, detector_names, export_detector, export_lock, session


class YoloControls(QWidget):
    def __init__(self, cuda):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.automatic = "CUDA" if cuda else "CPU"
        self.device = QComboBox()
        self.device.setAccessibleName("YOLO device")
        self.device.addItem(f"Auto ({self.automatic})", "Auto")
        self.device.addItem("CPU", "CPU")
        self.device.addItem("CUDA", "CUDA")
        self.device.model().item(2).setEnabled(cuda)
        self.device.setToolTip(
            "Applies to the next Labels or Poses run." if cuda else
            "CUDA requires the CUDA 13.0 setup option and a compatible NVIDIA GPU."
        )
        self.threads = QSpinBox()
        self.threads.setAccessibleName("YOLO CPU threads")
        self.threads.setRange(0, 256)
        self.threads.setSpecialValueText("Auto")
        self.threads.setToolTip("Threads per inference. Auto uses the physical core count.")
        layout.addWidget(QLabel("Device"))
        layout.addWidget(self.device, 1)
        layout.addWidget(QLabel("CPU threads"))
        layout.addWidget(self.threads)

    def sync_with(self, other):
        self.device.currentIndexChanged.connect(other.device.setCurrentIndex)
        other.device.currentIndexChanged.connect(self.device.setCurrentIndex)
        self.threads.valueChanged.connect(other.threads.setValue)
        other.threads.valueChanged.connect(self.threads.setValue)

    def run(self, model, pose_model=None):
        device = self.device.currentData()
        return YoloRun(model, self.automatic if device == "Auto" else device, self.threads.value(), pose_model)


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


def download_checkpoint(folder, value, progress):
    url = hugging_face_url(value)
    file = Path(folder) / unquote(url.rsplit("/", 1)[1])
    with urlopen(url) as response, file.open("wb") as output:
        while chunk := response.read(1024 * 1024):
            output.write(chunk)
            progress(f"Downloaded {QLocale().formattedDataSize(output.tell())}")
    return file


def install(data, source, value, progress):
    data.mkdir(parents=True, exist_ok=True)
    if source == "Ultralytics":
        checkpoint = data / Path(value).name
        if checkpoint.suffix != ".pt":
            checkpoint = checkpoint.with_name(checkpoint.name + ".pt")
        export_detector(data, checkpoint)
        return checkpoint.with_suffix(".onnx")

    with TemporaryDirectory(dir=data) as folder:
        if source == "Hugging Face":
            file = download_checkpoint(folder, value, progress)
            progress("Preparing model")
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
    ready = Signal(str, int, int, str)
    progress = Signal(str)

    def __init__(self, operation, parent):
        super().__init__(parent)
        self.operation = operation

    def run(self):
        for path in self.operation(self.progress.emit):
            with export_lock:
                model = session(path)
                count = len(detector_names(model))
                task = model.get_modelmeta().custom_metadata_map["task"]
            self.ready.emit(path.name, path.stat().st_size, count, task)


class ModelItem(QTableWidgetItem):
    def __lt__(self, other):
        if self.column() == 0:
            return self.checkState().value < other.checkState().value
        return self.data(Qt.UserRole) < other.data(Qt.UserRole)


class ManageYolo(QDialog):
    idle = Signal()

    def __init__(self, data, enabled, parent):
        super().__init__(parent)
        self.data = data
        self.setWindowTitle("Manage YOLO")
        self.resize(880, 610)
        layout = QVBoxLayout(self)
        self.table = table = QTableWidget(0, 5)
        table.setHorizontalHeaderLabels(["Enabled", "Model", "Labels", "Download", "Task"])
        table.verticalHeader().hide()
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setAlternatingRowColors(True)
        for column, width in enumerate((95, 320, 95, 150)):
            table.setColumnWidth(column, width)
        layout.addWidget(table)
        self.checks = {}
        self.pose_models = parent.pose_models.copy()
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
        self.job = None
        self.reader = None
        self.downloads = {}
        for row, (source, field) in enumerate(
            (("Ultralytics", self.name), ("Hugging Face", self.hub))
        ):
            fields.addWidget(QLabel(source), row, 0)
            fields.addWidget(field, row, 1)
            button = QPushButton("Download")
            self.downloads[field] = button
            field.textChanged.connect(self.update_downloads)
            button.clicked.connect(partial(self.download, source, field))
            fields.addWidget(button, row, 2)
        fields.addWidget(QLabel("Local file"), 2, 0)
        fields.addWidget(
            QLabel("Only load .pt and .onnx models from trusted sources."), 2, 1
        )
        self.browse_button = QPushButton("Browse…")
        self.browse_button.clicked.connect(self.browse)
        fields.addWidget(self.browse_button, 2, 2)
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
        self.update_downloads()
        if installed:
            self.status.setText("Reading model labels")
            self.reader = ModelJob(lambda progress: installed, self)
            self.reader.ready.connect(self.read_labels)
            self.reader.finished.connect(self.finished_reading)
            self.reader.start()

    def busy(self):
        return self.job is not None or self.reader is not None

    def finished_reading(self):
        self.reader.deleteLater()
        self.reader = None
        if self.job is None:
            self.status.setText(self.notice)
            self.idle.emit()

    def update_downloads(self):
        available = self.job is None
        for field, button in self.downloads.items():
            button.setEnabled(available and bool(field.text().strip()))
        self.browse_button.setEnabled(available)
        for button in self.table.findChildren(QToolButton):
            button.setEnabled(available)

    def read_labels(self, name, size, count, task):
        self.table.setSortingEnabled(False)
        row = self.checks[name].row()
        self.set_details(row, size, count)
        self.set_task(name, task)
        self.table.setSortingEnabled(True)

    def set_task(self, name, task):
        if task == "pose":
            self.pose_models.add(name)
        else:
            self.pose_models.discard(name)
        self.table.setItem(self.checks[name].row(), 4, QTableWidgetItem(task.capitalize()))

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
        if name in BUILTINS:
            self.set_task(name, BUILTINS[name][1])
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
        self.status.setText("Downloading" if source == "Hugging Face" else f"Preparing {Path(value).name}")
        self.job = ModelJob(
            lambda progress: [install(self.data, source, value, progress)],
            self,
        )
        self.update_downloads()
        self.job.progress.connect(self.status.setText)
        self.job.ready.connect(self.installed)
        self.job.finished.connect(self.finished_job)
        self.job.start()

    def finished_job(self):
        self.job.deleteLater()
        self.job = None
        self.update_downloads()
        self.status.setText("Reading model labels" if self.reader else self.notice)
        if self.reader is None:
            self.idle.emit()

    def reject(self):
        for name, item in self.checks.items():
            item.setCheckState(Qt.Checked if name in self.parent().enabled else Qt.Unchecked)
        super().reject()

    def installed(self, name, size, count, task):
        self.table.setSortingEnabled(False)
        if name in self.checks:
            row = self.checks[name].row()
            self.table.removeCellWidget(row, 3)
            self.set_details(row, size, count)
        else:
            self.add_model(name, Path(name).stem, True, size, count)
        self.set_task(name, task)
        self.table.setSortingEnabled(True)
        self.table.scrollToItem(self.checks[name])
