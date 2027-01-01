"""Search imported packs and filter the library by saved sticker matches."""

from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout, QInputDialog, QLabel, QPushButton, QSlider,
)

from .grid import thumbnail
from .labels import FilterPanel
from .pack_picker import PackPicker


class Overlays(FilterPanel):
    def __init__(self, folder, sensitivity):
        super().__init__("sticker")
        self.session_folder = TemporaryDirectory() if folder is None else None
        self.folder = Path(self.session_folder.name) if folder is None else folder
        self.packs = {}
        self.variants = defaultdict(list)
        self.names = {}
        self.counts = defaultdict(int)
        self.scores = []
        self.file_counts = None
        self.processing = False
        self.import_button = QPushButton("Import packs…")
        self.import_button.clicked.connect(self.choose_packs)
        self.remove_pack_button = QPushButton("Remove pack…")
        self.remove_pack_button.clicked.connect(self.choose_pack_to_remove)
        self.clear_packs_button = QPushButton("Clear packs")
        self.clear_packs_button.clicked.connect(self.clear_packs)
        self.run_all = QPushButton("Detect Overlays")
        buttons = QHBoxLayout()
        buttons.addWidget(self.import_button)
        buttons.addWidget(self.remove_pack_button)
        buttons.addWidget(self.clear_packs_button)
        buttons.addWidget(self.run_all)
        self.layout().insertLayout(0, buttons)
        self.sensitivity = QSlider(Qt.Horizontal)
        self.sensitivity.setRange(0, 100)
        self.sensitivity.setValue(sensitivity)
        self.sensitivity.setToolTip("Higher sensitivity includes weaker matches.")
        self.value = QLabel()
        row = QHBoxLayout()
        row.addWidget(QLabel("Sensitivity"))
        row.addWidget(self.sensitivity, 1)
        row.addWidget(self.value)
        self.layout().insertLayout(1, row)
        self.sensitivity.valueChanged.connect(self.refilter)
        if folder is not None:
            for path in sorted(folder.glob("*.zip")):
                self.load_pack(path, importing=False)
        self.rebuild()

    def choose_packs(self):
        picker = PackPicker(self)
        if picker.exec():
            if picker.files:
                self.import_packs(picker.files)
            else:
                with TemporaryDirectory() as folder:
                    paths = picker.download(Path(folder))
                    if paths:
                        self.import_packs(paths)
        picker.deleteLater()

    def release_packs(self):
        # Qt can still request decorations while processing pending layout events.
        self.list.setModel(None)
        for archive, _ in self.packs.values():
            archive.close()
        if self.session_folder is not None:
            self.session_folder.cleanup()

    def import_packs(self, paths):
        for path in paths:
            self.load_pack(path, importing=True)
        self.rebuild()
        self.changed.emit()

    def choose_pack_to_remove(self):
        name, accepted = QInputDialog.getItem(
            self, "Remove overlay pack", "Imported pack", sorted(self.packs), 0, False,
        )
        if accepted:
            self.remove_packs([name])

    def remove_packs(self, names):
        for name in names:
            archive, _ = self.packs.pop(name)
            archive.close()
            if self.folder is not None:
                Path(archive.filename).unlink()
        self.rebuild()
        self.changed.emit()

    def clear_packs(self):
        self.search.clear()
        self.remove_packs(list(self.packs))

    def load_pack(self, source, *, importing):
        with ZipFile(source) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        name = manifest["pack"]
        if name in self.packs:
            self.packs[name][0].close()
        if importing and self.folder is not None:
            self.folder.mkdir(parents=True, exist_ok=True)
            target = self.folder / (sha256(name.encode()).hexdigest() + ".zip")
            copyfile(source, target)
            source = target
        self.packs[name] = ZipFile(source), manifest["images"]

    def rebuild(self):
        self.variants.clear()
        self.names.clear()
        self.keys = {}
        for pack, (archive, images) in self.packs.items():
            for entry in images:
                key, file = entry["id"], entry["file"]
                token = f"{pack}/{key}/{archive.getinfo(file).CRC:08x}"
                self.variants[key].append((token, archive, file))
                self.keys[token] = key
                self.names[key] = entry["name"]
        self.import_button.setToolTip("\n".join(self.packs))
        self.set_index({
            key: " ".join(file.rsplit("/", 1)[-1] for _, _, file in self.variants[key])
            for key in sorted(self.names, key=self.names.get)
        })
        self.set_scores(self.scores, self.file_counts)

    def templates(self):
        return {
            token: archive.read(file)
            for key in self.included | self.excluded
            for token, archive, file in self.variants[key]
        }

    def set_processing(self, active):
        self.processing = active
        self.import_button.setEnabled(not active)
        self.remove_pack_button.setEnabled(bool(self.packs) and not active)
        self.clear_packs_button.setEnabled(bool(self.packs) and not active)
        self.run_all.setEnabled(bool(self.included or self.excluded))

    def populate(self):
        super().populate()
        self.set_processing(self.processing)

    def set_scores(self, scores, file_counts=None):
        self.file_counts = file_counts
        self.scores = scores
        self.best = {}
        for media, results in scores:
            best = {}
            for token, hit in results.items():
                if token in self.keys:
                    key = self.keys[token]
                    if key not in best or hit[0] > best[key][0]:
                        best[key] = hit
            self.best[media] = best
        self.update_matches()

    def update_matches(self):
        self.matches = defaultdict(set)
        self.counts = defaultdict(int)
        sensitivity = self.sensitivity.value()
        self.value.setText(f"{sensitivity}%")
        # Map the slider to a maximum RMS color error of 0–40% per channel.
        threshold = 1 - sensitivity / 250
        for media, _ in self.scores:
            for key, (score, _) in self.best[media].items():
                if score >= threshold:
                    self.matches[key].add(media)
                    self.counts[key] += self.file_counts[media] if self.file_counts is not None else 1
        if self.model.keys:
            self.model.dataChanged.emit(
                self.model.index(0), self.model.index(len(self.model.keys) - 1), [Qt.DisplayRole]
            )

    def refilter(self):
        self.update_matches()
        self.changed.emit()

    def details(self, media):
        if media in self.best:
            for key, (score, seconds) in self.best[media].items():
                if media in self.matches[key]:
                    yield key, self.names[key], score, seconds, self.decoration(key)

    def media(self, selection):
        return frozenset().union(*(self.matches[key] for key in selection))

    def search_text(self, key):
        return self.index[key]

    def caption(self, key):
        return f"{self.names[key]} ({self.counts[key]})"

    def decoration(self, key):
        _, archive, file = self.variants[key][0]
        return thumbnail(archive.read(file))
