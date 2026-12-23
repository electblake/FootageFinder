"""Review a single measurement on the frame that produced it."""

from io import BytesIO

import cv2
import numpy as np
from PIL import Image
from PIL.ImageQt import ImageQt
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout,
)

from .catalog import still_image
from .skin_tones import match_color


class SkinInspector(QDialog):
    request_frame = Signal(object, object, object)

    def __init__(self, item, indexer, parent):
        super().__init__(parent)
        self.setWindowTitle(f"Face samples — {item['title']}")
        self.resize(860, 720)
        self.item = item
        self.samples = sorted(item["observations"], key=lambda s: (s["seconds"], s["ordinal"]))
        self.request_frame.connect(indexer.load_sample)
        indexer.sample_ready.connect(self.receive)
        layout = QVBoxLayout(self)
        self.faces = QComboBox()
        layout.addWidget(self.faces)
        names = {face["id"]: face["title"] for face in item["faces"]}
        for i, sample in enumerate(self.samples):
            identity = names[sample["face_id"]] if sample["face_id"] is not None else "Unassigned"
            label = f"{sample['seconds']:.3f} s · Face {sample['ordinal'] + 1} · {identity}"
            current = sample == item["skin_sample"]
            self.faces.addItem(label + " · Current result" if current else label)
            if current:
                self.faces.setCurrentIndex(i)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.layers = []
        for label in ("Face mask", "Excluded pixels", "Sampled pixels"):
            control = QCheckBox(label)
            controls.addWidget(control)
            self.layers.append(control)
            control.toggled.connect(self.render)
        self.image = None
        self.layers[2].setChecked(True)
        self.canvas = QLabel(alignment=Qt.AlignCenter)
        self.canvas.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        layout.addWidget(self.canvas, 1)
        layout.addWidget(QLabel("Cyan forehead   ·   Green left cheek   ·   Gold right cheek   ·   Red excluded"))
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.info)
        self.faces.currentIndexChanged.connect(self.select)
        self.select()

    def select(self):
        self.sample = sample = self.samples[self.faces.currentIndex()]
        self.token = object()
        self.image = None
        self.canvas.clear()
        self.codes = cv2.imdecode(np.frombuffer(sample["mask"], np.uint8), cv2.IMREAD_GRAYSCALE)
        x, y, w, h = sample["box"]
        maximum, margin = self.item["skin_limits"]
        lines = [
            f"Face at ({x}, {y}) · {w} × {h} px · Confidence {sample['score']:.2f} "
            f"(minimum {sample['confidence']:.2f}) · {sample['pixels']} usable pixels "
            f"(minimum {sample['minimum']})",
            f"Maximum ΔE76 {maximum:g} · Near-tie margin {margin:g}",
        ]
        if sample["reason"]:
            lines.append(sample["reason"])
        else:
            rgb = sample["rgb"]
            color = "#" + "".join(f"{c:02X}" for c in rgb)
            match = match_color(rgb, maximum, margin)
            lines.append(f"Median RGB {rgb} · {color} · Nearest {match.closest} · ΔE76 {match.distance:.2f}")
            lines.append("Accepted · " + ", ".join(match.accepted) if match.accepted
                         else "Rejected · Nearest swatch exceeds the maximum distance")
        self.info.setText("\n".join(lines))
        if self.item["kind"] == "Video":
            self.request_frame.emit(self.token, self.item["media"], sample["seconds"])
        else:
            self.image = np.asarray(still_image(self.item["path"]))
            self.render()

    def receive(self, token, blob):
        if token is self.token:
            self.image = np.asarray(Image.open(BytesIO(blob)).convert("RGB"))
            self.render()

    def render(self):
        if self.image is None:
            return
        pixels = self.image.copy()
        x, y, w, h = self.sample["box"]
        region = pixels[y:y+h, x:x+w]
        face, excluded, selected = (control.isChecked() for control in self.layers)
        if face:
            contours, _ = cv2.findContours((self.codes > 0).astype(np.uint8),
                                           cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            cv2.drawContours(region, contours, -1, (140, 160, 255), max(1, w // 120))
        if excluded:
            region[self.codes == 1] = (245, 65, 70)
        if selected:
            for code, color in enumerate(((0, 220, 255), (75, 255, 75), (255, 192, 0)), 2):
                region[self.codes == code] = color
        self.pixmap = QPixmap.fromImage(ImageQt(Image.fromarray(pixels)))
        self.fit()

    def fit(self):
        self.canvas.setPixmap(self.pixmap.scaled(
            self.canvas.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
        ))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.image is not None:
            self.fit()
