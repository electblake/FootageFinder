"""Dockable preview of the current library selection."""

from datetime import datetime
from pathlib import Path

from PIL import Image, ImageOps
from PIL.ImageQt import ImageQt
from PySide6.QtCore import QSignalBlocker, QSize, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import QColor, QImage, QPalette, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QDockWidget,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .grid import exclusion_brush, thumbnail
from .poses import skeleton
from .quality import quality_label
from .skin_inspector import SkinInspector


class PreviewImage(QLabel):
    loaded = Signal(str, QImage)

    def __init__(self):
        super().__init__()
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.loaded.connect(self.show_image)
        self.path = None
        self.source = QPixmap()
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.setMinimumHeight(90)

    def display(self, path):
        self.pool.clear()
        self.path = path
        self.source = QPixmap()
        if path is None:
            self.setText("Select an image or video")
        else:
            self.clear()
            self.pool.start(lambda: self.decode(path))

    def decode(self, path):
        with Image.open(path) as original:
            image = ImageOps.exif_transpose(original).convert("RGBA")
            self.loaded.emit(path, ImageQt(image).copy())

    def show_image(self, path, image):
        if path == self.path:
            self.source = QPixmap.fromImage(image)
            self.fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.source.isNull():
            self.fit()

    def fit(self):
        ratio = self.devicePixelRatioF()
        scaled = self.source.scaled(
            self.contentsRect().size() * ratio,
            Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(ratio)
        self.setPixmap(scaled)


class VideoPreview(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.screen = QVideoWidget()
        self.screen.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        layout.addWidget(self.screen, 1)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.play = QPushButton("Play")
        self.position = QSlider(Qt.Horizontal)
        self.position.setAccessibleName("Video position")
        controls.addWidget(self.play)
        controls.addWidget(self.position, 1)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.screen)
        self.play.clicked.connect(self.toggle)
        self.player.playingChanged.connect(
            lambda playing: self.play.setText("Pause" if playing else "Play")
        )
        self.player.durationChanged.connect(self.position.setMaximum)
        self.player.positionChanged.connect(self.update_position)
        self.position.valueChanged.connect(self.player.setPosition)
        self.initial_seek = False
        self.player.mediaStatusChanged.connect(self.media_status)

    def display(self, path):
        self.initial_seek = path is not None
        self.player.setSource(QUrl.fromLocalFile(path) if path else QUrl())

    def media_status(self, status):
        if self.initial_seek and status == QMediaPlayer.LoadedMedia:
            self.initial_seek = False
            self.player.pause()
            self.player.setPosition(self.player.duration() // 2)

    def update_position(self, position):
        with QSignalBlocker(self.position):
            self.position.setValue(position)

    def toggle(self):
        if self.player.isPlaying():
            self.player.pause()
        else:
            self.player.play()

    def hideEvent(self, event):
        self.player.pause()
        super().hideEvent(event)


class PreviewDetails(QDockWidget):
    filter_requested = Signal(str, object, str)

    def __init__(self, parent):
        super().__init__("Preview Details", parent)
        self.setObjectName("PreviewDetails")
        self.setMinimumWidth(245)
        self.split = QSplitter(Qt.Vertical)
        self.viewer = QStackedWidget()
        self.split.addWidget(self.viewer)
        self.image = PreviewImage()
        self.video = VideoPreview()
        self.viewer.addWidget(self.image)
        self.viewer.addWidget(self.video)
        self.source = None
        self.image.display(None)
        self.table = QTableWidget(0, 2)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.details_menu)
        self.split.addWidget(self.table)
        self.split.setSizes([400, 440])
        self.split.setChildrenCollapsible(False)
        self.table.setHorizontalHeaderLabels(["Property", "Value"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideMiddle)
        self.table.setAlternatingRowColors(True)
        self.table.setIconSize(QSize(32, 32))
        self.table.setVerticalScrollMode(QTableWidget.ScrollPerPixel)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.media = None
        self.inspect = QPushButton("Inspect face samples…")
        self.inspect.clicked.connect(self.inspect_samples)
        self.inspect.hide()
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.split, 1)
        layout.addWidget(self.inspect)
        self.inspect_hair = QPushButton("Inspect hair samples…")
        self.inspect_hair.clicked.connect(lambda: self.inspect_samples(hair=True))
        self.inspect_hair.hide()
        layout.addWidget(self.inspect_hair)
        self.setWidget(panel)

    def inspect_samples(self, *, hair=False):
        dialog = SkinInspector(self.current_item, self.parentWidget().indexer, self, hair=hair)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()

    def details_menu(self, position):
        value = self.table.indexAt(position).siblingAtColumn(1)
        target = value.data(Qt.UserRole)
        if target is None:
            return
        kind, key = target
        menu = QMenu(self.table)
        for action in ("Isolate", "Include", "Exclude"):
            title = f"Isolate to {kind}" if action == "Isolate" else action
            menu.addAction(title, lambda checked=False, a=action: self.filter_requested.emit(kind, key, a))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.table.viewport().mapToGlobal(position))

    def add(self, key, value, decoration=None):
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setItem(row, 0, QTableWidgetItem(key))
        cell = QTableWidgetItem(value)
        cell.setToolTip(value)
        if decoration is not None:
            cell.setData(Qt.DecorationRole, decoration)
        self.table.setItem(row, 1, cell)
        return cell

    def show_filters(self, included, excluded):
        palette = self.table.palette()
        for row in range(self.table.rowCount()):
            cell = self.table.item(row, 1)
            target = cell.data(Qt.UserRole)
            if target is None:
                continue
            if target in excluded:
                state = "Excluded"
                background = exclusion_brush(Qt.BackgroundRole)
                foreground = exclusion_brush(Qt.ForegroundRole)
            elif target in included:
                state = "Included"
                background = palette.brush(QPalette.Active, QPalette.Highlight)
                foreground = palette.brush(QPalette.Active, QPalette.HighlightedText)
            else:
                state = ""
                background = foreground = None
            value = cell.toolTip()
            cell.setText(f"{state} · {value}" if state else value)
            for column in (0, 1):
                part = self.table.item(row, column)
                part.setData(Qt.BackgroundRole, background)
                part.setData(Qt.ForegroundRole, foreground)

    def display(self, item, overlays=()):
        offset = self.table.verticalScrollBar().value()
        self.table.setRowCount(0)
        self.current_item = item
        self.inspect_hair.setVisible(bool(item and item["hair"]))
        self.inspect.setVisible(bool(item and any(s["box"] for s in item["observations"])))
        source = (item["path"], item["modified"]) if item else None
        if source != self.source:
            self.source = source
            video = item is not None and item["kind"] == "Video"
            self.video.display(item["path"] if video else None)
            self.image.display(item["path"] if item and not video else None)
            self.viewer.setCurrentWidget(self.video if video else self.image)
        if item is None:
            self.media = None
            return
        video = item["kind"] == "Video"
        self.add("Name", item["title"])
        self.add("Type", Path(item["path"]).suffix[1:].upper())
        self.add("Dimensions", f"{item['width']} × {item['height']} px")
        self.add("Size", f"{item['size']:,} bytes")
        if video:
            self.add("Duration", f"{item['duration']:.3f} s")
            if item["quality"]:
                self.add("Estimated quality", quality_label(item["quality"][0]))
                self.add("Resolution", quality_label(item["quality"][1]))
                self.add("Video codec", item["codec"].upper())
                self.add("Frame rate", f"{item['fps']:.3f} fps")
                self.add("Video bitrate", f"{item['bitrate'] / 1e6:.3f} Mbps")
            self.add("Active samples", str(item["frame_count"]))
            self.add("Saved frames", str(item["saved_frames"])).setToolTip(
                "All distinct frames saved for this video, including earlier scans."
            )
            self.add(
                "Sample times", ", ".join(f"{s:.3f} s" for s in item["sample_times"])
            )
        if item["caption"]:
            self.add("Result", item["caption"])
        faces = item["faces"]
        self.add("Faces", str(len(faces)))
        self.add("Identities", str(len({f["person"] for f in faces})))
        for face in sorted(faces, key=lambda f: (f["seconds"], -f["score"])):
            name = (
                f"{face['name']} (ID {face['person']})"
                if face["name"]
                else face["title"]
            )
            text = f"{name} ({face['score']:.1%})"
            if video:
                text += f" at {face['seconds']:.3f} s"
            cell = self.add(f"Face #{face['id']}", text, thumbnail(face["crop"]))
            cell.setData(Qt.UserRole, ("Identity", face["id"]))
        for hair in item["hair"]:
            code = hair["shade"]
            color = QColor(*hair["rgb"]).name().upper()
            text = f"{color} · nearest shade {code}"
            if video:
                text += f" at {hair['seconds']:.3f} s"
            cell = self.add("Hair color", text, thumbnail(hair["preview"]))
            cell.setData(Qt.UserRole, ("Hair color", code))
        sample = item["skin_sample"]
        if sample is not None:
            tone, = item["skin_tones"]
            text = tone
            if sample["score"] is not None:
                text += f" ({sample['score']:.1%})"
            if video:
                text += f" at {sample['seconds']:.3f} s"
            cell = self.add("Skin tone", text, QColor(*sample["rgb"]))
            cell.setData(Qt.UserRole, ("Skin tone", tone))
        for model in item["object_models"]:
            self.add("YOLO model", model)
        for key, pose in item["poses"].items():
            text = f"{pose['model']} ({pose['score']:.1%})"
            if video:
                text += f" at {pose['seconds']:.3f} s"
            cell = self.add(f"Pose {pose['number']}", text, skeleton(pose["points"]))
            cell.setData(Qt.UserRole, ("Pose", key))
        self.add("Labels", str(len(item["detections"])))
        for label, score in sorted(
            item["detections"].items(), key=lambda pair: -pair[1]
        ):
            count, seconds = item["label_hits"][label]
            text = f"{label} ({score:.1%})"
            if video:
                text += f" at {seconds:.3f} s"
            self.add(f"Label × {count}", text).setData(Qt.UserRole, ("Label", label))
        for key, name, score, seconds, icon in overlays:
            text = f"{name} ({score:.1%})"
            if video:
                text += f" at {seconds:.3f} s"
            self.add("Overlay", text, icon).setData(Qt.UserRole, ("Overlay", key))
        for i, rgb in enumerate(item["colors"], 1):
            color = QColor(*rgb)
            key = color.name().upper()
            self.add(f"Color {i}", key, color).setData(Qt.UserRole, ("Color", key))
        self.add(
            "Modified",
            datetime.fromtimestamp(item["modified"] / 1e9).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
        )
        self.add("Path", item["path"])
        self.add("Media ID", str(item["media"]))
        if self.media == item["media"]:
            self.table.verticalScrollBar().setValue(offset)
        self.media = item["media"]
