"""Independent censorship-effect filters and model library."""

from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSlider, QTableWidgetItem

from .labels import YoloFilters
from .models import export_detector, export_lock
from .yolo import ManageYolo, YoloControls, download_checkpoint, install, model_details

KITSUMED = "kitsumed-yolo11m.onnx"
LADA = "ladaapp/lada/resolve/bcf461d46d9a98981fc64b815df5178f42215cdf/"
PRESETS = {
    KITSUMED: (
        "Kitsumed YOLO11m Censorship Detection",
        "kitsumed/yolov11m_seg-2d-censorship-detection/resolve/"
        "3acab0bd97658a9c63fcb4a577eec815e4b38641/best.pt",
    ),
    "lada-v4-fast.onnx": (
        "Lada Mosaic Detection v4 Fast", LADA + "lada_mosaic_detection_model_v4_fast.pt",
    ),
    "lada-v4-accurate.onnx": (
        "Lada Mosaic Detection v4 Accurate", LADA + "lada_mosaic_detection_model_v4_accurate.pt",
    ),
}


def model_titles(folder):
    titles = {name: title for name, (title, _) in PRESETS.items()}
    for path in sorted(folder.glob("*.onnx")):
        titles.setdefault(path.name, path.stem)
    return titles


def ensure_checkpoint(data, name, progress, stopped):
    target = data / "censorships" / name
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as folder:
        checkpoint = download_checkpoint(folder, PRESETS[name][1], progress, stopped)
        if stopped():
            return
        progress("Preparing model", 0, 0)
        export_detector(data, checkpoint)
        with export_lock:
            if not stopped() and not target.exists():
                checkpoint.with_suffix(".onnx").rename(target)


class CensorshipManager(ManageYolo):
    queue_title = "Censorship models"
    available_models = staticmethod(model_titles)

    def model_sources(self):
        return (("Hugging Face", self.hub),)

    def preset_request(self, name):
        return "Preset", name

    def prepare_model(self, source, value, progress, stopped):
        if source == "Preset":
            ensure_checkpoint(self.data.parent, value, progress, stopped)
            if not stopped():
                yield value, *model_details(self.data / value)
            return

        # Use the application's export runtime while keeping imports in this library.
        self.data.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=self.data) as folder:
            if source == "Hugging Face":
                path = download_checkpoint(folder, value, progress, stopped)
            else:
                path = Path(value)
            if stopped():
                return
            if path.suffix.lower() == ".pt":
                progress("Preparing model", 0, 0)
                if source == "Local file":
                    path = Path(copyfile(path, Path(folder) / path.name))
                export_detector(self.data.parent, path)
                path = path.with_suffix(".onnx")
            if path.name in PRESETS:
                path = Path(copyfile(path, Path(folder) / ("Imported " + path.name)))
            yield from install(self.data, "Local file", str(path), progress, stopped)

    def set_task(self, name, task):
        check = self.checks[name]
        self.table.setItem(check.row(), 4, QTableWidgetItem(task.capitalize()))
        if task not in {"segment", "detect"}:
            check.setCheckState(Qt.Unchecked)
            check.setFlags(check.flags() & ~Qt.ItemIsEnabled)

    def check_all(self, state):
        for item in self.checks.values():
            if item.flags() & Qt.ItemIsEnabled:
                item.setCheckState(state)


class Censorships(YoloFilters):
    models_changed = Signal()
    available_models = staticmethod(model_titles)

    def __init__(self, data, cuda, window):
        super().__init__("censorship", data / "censorships", window.settings)
        self.indexes = {}
        self.manager = None
        self.pose_models = set()
        self.segment_models = set()
        self.manage.clicked.connect(self.manage_models)
        self.yolo = YoloControls(cuda)
        self.layout().insertWidget(2, self.yolo)
        device = self.yolo.device
        if cuda:
            device.setToolTip("Applies to the next Censorships run.")
        device.setCurrentIndex(device.findData(window.preference("censorships/device", "Auto")))
        self.yolo.threads.setValue(window.preference("censorships/threads", 4))
        self.confidence = QSlider(Qt.Horizontal)
        self.confidence.setRange(1, 100)
        self.confidence.setValue(window.preference("censorships/confidence", 35))
        self.confidence.setAccessibleName("Minimum confidence")
        self.confidence_value = QLabel()
        row = QHBoxLayout()
        row.addWidget(QLabel("Minimum confidence"))
        row.addWidget(self.confidence, 1)
        row.addWidget(self.confidence_value)
        self.layout().insertLayout(3, row)
        self.confidence.valueChanged.connect(self.refilter)
        self.enabled = window.preference("censorships/enabled", list(PRESETS))
        self.populate_models(self.enabled, window.preference("censorships/detector", KITSUMED))

    def manage_models(self):
        if self.manager is None:
            self.manager = CensorshipManager(self.data, self.enabled, self)
            self.manager.setWindowTitle("Manage YOLO — Censorships")
            self.manager.accepted.connect(self.save_manager)
            self.manager.finished.connect(self.release_manager)
            self.manager.idle.connect(self.release_manager)
        self.manager.show()
        self.manager.raise_()
        self.manager.activateWindow()

    def save_manager(self):
        self.enabled = self.manager.enabled_models()
        self.populate_models(self.enabled, self.detector.currentData())
        self.models_changed.emit()

    def release_manager(self):
        if not self.manager.isVisible() and not self.manager.busy():
            self.manager.deleteLater()
            self.manager = None

    def set_indexes(self, indexes):
        self.indexes = indexes
        cutoff = self.confidence.value() / 100
        self.confidence_value.setText(f"{self.confidence.value()}%")
        visible = {}
        for label, entry in indexes.get(self.detector.currentData(), {}).items():
            if "score_counts" in entry:
                count = sum(n for score, n in entry["score_counts"].items() if score >= cutoff)
            else:
                count = sum(score >= cutoff for score in entry["scores"])
            if count:
                thumb = entry["thumb"] if entry["preview_score"] >= cutoff else None
                visible[label] = {"count": count, "thumb": thumb}
        self.set_index(visible)

    def refilter(self):
        self.set_indexes(self.indexes)
        self.changed.emit()

    def select_model(self):
        self.set_indexes(self.indexes)
        super().select_model()
