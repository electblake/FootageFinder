from PySide6.QtCore import QPointF, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout

from .labels import FilterControls, FilterList, FilterModel
from .yolo import detectors


# COCO joints, with separate colors for the torso and each side.
LIMBS = (
    ("#e4e9ef", ((0, 1), (0, 2), (1, 3), (2, 4), (5, 6), (11, 12))),
    ("#63caff", ((5, 7), (7, 9), (5, 11), (11, 13), (13, 15))),
    ("#ffb66c", ((6, 8), (8, 10), (6, 12), (12, 14), (14, 16))),
)


def skeleton(points):
    image = QPixmap(76, 76)
    image.fill(QColor("#202933"))
    joints = {i: QPointF(38 + x * 66, 38 + y * 66)
              for i, (x, y, score) in enumerate(points) if score >= 0.5}
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    for color, pairs in LIMBS:
        painter.setPen(QPen(QColor(color), 2))
        for a, b in pairs:
            if a in joints and b in joints:
                painter.drawLine(joints[a], joints[b])
    painter.setPen(Qt.NoPen)
    painter.setBrush(Qt.white)
    for point in joints.values():
        painter.drawEllipse(point, 1.6, 1.6)
    painter.end()
    return QIcon(image)


class Poses(FilterControls):
    requested = Signal(int, str, str, object)

    def __init__(self, labels, current, distance):
        super().__init__()
        self.labels = labels
        self.media = None
        self.groups = None
        self.index = {}
        layout = QVBoxLayout(self)
        self.detector = QComboBox()
        self.detector.setAccessibleName("Pose model")
        self.detector.setPlaceholderText("No pose models enabled")
        layout.addWidget(self.detector)
        manage = QPushButton("Manage YOLO")
        manage.clicked.connect(labels.manage_models)
        layout.addWidget(manage)
        self.distance = QSlider(Qt.Horizontal)
        self.distance.setAccessibleName("Pose distance")
        self.distance.setRange(0, 100)
        self.distance.setValue(distance)
        self.distance.setToolTip("Lower for tighter groups. Raise to merge similar limb directions.")
        self.distance_value = QLabel(f"{distance / 100:.2f}")
        row = QHBoxLayout()
        row.addWidget(QLabel("Pose distance"))
        row.addWidget(self.distance, 1)
        row.addWidget(self.distance_value)
        layout.addLayout(row)
        self.timer = QTimer(self, interval=120, singleShot=True)
        self.timer.timeout.connect(self.changed)
        self.distance.valueChanged.connect(self.distance_changed)
        self.summary = QLabel()
        layout.addWidget(self.summary)
        self.list = FilterList()
        self.model = FilterModel(self)
        self.list.setModel(self.model)
        self.list.setViewMode(FilterList.IconMode)
        self.list.setMovement(FilterList.Static)
        self.list.setResizeMode(FilterList.Adjust)
        self.list.setSelectionMode(FilterList.NoSelection)
        self.list.setIconSize(QSize(76, 76))
        self.list.setGridSize(QSize(106, 112))
        self.list.setVerticalScrollMode(FilterList.ScrollPerPixel)
        self.list.toggled.connect(self.toggle)
        layout.addWidget(self.list, 1)
        actions = QHBoxLayout()
        self.invert = QPushButton("Invert filters")
        self.clear = QPushButton("Clear filters")
        self.invert.clicked.connect(self.swap)
        self.clear.clicked.connect(self.clear_filters)
        actions.addWidget(self.invert)
        actions.addWidget(self.clear)
        layout.addLayout(actions)
        self.populate()
        self.run = QPushButton("Detect poses in selected media")
        self.run_all = QPushButton("Detect Poses")
        self.layout().addWidget(self.run)
        self.layout().addWidget(self.run_all)
        self.run.clicked.connect(self.detect_selected)
        self.detector.currentIndexChanged.connect(self.update_run)
        self.set_models(current)
        labels.models_changed.connect(self.reload_models)

    def reload_models(self):
        self.set_models(self.detector.currentData())

    def set_models(self, current):
        with QSignalBlocker(self.detector):
            self.detector.clear()
            for name, title in detectors(self.labels.data).items():
                if name in self.labels.enabled and name in self.labels.pose_models:
                    self.detector.addItem(title, name)
            if self.detector.count():
                self.detector.setCurrentIndex(0)
                if current in self.labels.enabled and current in self.labels.pose_models:
                    self.detector.setCurrentIndex(self.detector.findData(current))
        self.detector.setEnabled(bool(self.detector.count()))
        self.update_run()

    def update_run(self):
        name = self.detector.currentData()
        available = name is not None and not self.labels.processing and not self.labels.packing
        self.run_all.setEnabled(available)
        self.run.setEnabled(available and self.media is not None and name not in self.media["complete_poses"])

    def detect_selected(self):
        self.run.setEnabled(False)
        self.requested.emit(self.media["media"], self.media["path"], self.media["kind"],
                            self.yolo.run(self.detector.currentData()))

    def selected(self, item):
        self.media = item
        self.update_run()

    def distance_changed(self, value):
        self.distance_value.setText(f"{value / 100:.2f}")
        self.timer.start()

    def set_groups(self, groups):
        self.groups = groups
        self.included.intersection_update(groups.by_pose)
        self.excluded.intersection_update(groups.by_pose)
        self.populate()

    def populate(self):
        self.model.beginResetModel()
        if self.groups is not None:
            # Keep the original anchors when groups merge, so splitting restores them.
            anchors = {self.groups.by_pose[k]: k for k in sorted(self.included)}
            anchors.update((self.groups.by_pose[k], k) for k in sorted(self.excluded))
            self.index = {anchors.get(k, k): entry for k, entry in self.groups.entries.items()}
        self.model.keys = sorted(self.index, key=lambda k: -self.index[k]["count"])
        self.model.endResetModel()
        count = len(self.index)
        self.summary.setText("1 pose group" if count == 1 else f"{count} pose groups")
        self.invert.setEnabled(bool(self.included or self.excluded))
        self.clear.setEnabled(self.invert.isEnabled())

    def toggle(self, key, exclude):
        # A click changes the whole visible group, including any merged selections.
        by_pose = self.groups.by_pose
        for selected in (self.included, self.excluded):
            selected.difference_update({k for k in selected if k != key and by_pose[k] == by_pose[key]})
        super().toggle(key, exclude)

    def caption(self, key):
        count = self.index[key]["count"]
        return "1 file" if count == 1 else f"{count:,} files"

    def decoration(self, key):
        return skeleton(self.index[key]["points"])
