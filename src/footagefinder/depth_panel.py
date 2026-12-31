from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSlider

from .grid import thumbnail
from .labels import FilterPanel


class DepthPanel(FilterPanel):
    def __init__(self, distance):
        super().__init__("depth group")
        self.groups = None
        self.by_media = {}
        self.distance = QSlider(Qt.Horizontal)
        self.distance.setAccessibleName("Depth distance")
        self.distance.setRange(0, 100)
        self.distance.setValue(distance)
        self.distance.setTracking(False)
        self.distance.setToolTip("Raise to merge groups with different distances and spatial layouts.")
        self.value = QLabel(f"{distance}%")
        row = QHBoxLayout()
        row.addWidget(QLabel("Depth distance"))
        row.addWidget(self.distance, 1)
        row.addWidget(self.value)
        self.layout().insertLayout(0, row)
        self.distance.valueChanged.connect(self.distance_changed)
        self.run_all = QPushButton("Detect Depth")
        self.run_all.setToolTip("Estimate still-image depth with Depth Anything V2 Metric Indoor Small.")
        self.layout().addWidget(self.run_all)
        self.populate()

    def distance_changed(self, value):
        self.value.setText(f"{value}%")
        self.changed.emit()

    def set_groups(self, groups):
        self.groups = groups
        self.by_media, entries = groups
        self.included.intersection_update(self.by_media)
        self.excluded.intersection_update(self.by_media)
        # Display the selected anchor when the slider merges selected groups.
        anchors = {self.by_media[k]: k for k in sorted(self.included)}
        anchors.update((self.by_media[k], k) for k in sorted(self.excluded))
        self.index = {
            anchors.get(key, key): dict(entry, title=f"Group {number}")
            for number, (key, entry) in enumerate(entries.items(), 1)
        }
        self.populate()

    def change_filter(self, key, exclude, *, toggle=False):
        for selected in (self.included, self.excluded):
            selected.difference_update({k for k in selected if k != key and
                                        self.by_media.get(k, k) == self.by_media.get(key, key)})
        super().change_filter(key, exclude, toggle=toggle)

    def search_text(self, key):
        return self.index[key]["title"]

    def caption(self, key):
        count = self.index[key]["count"]
        return f"{self.search_text(key)} ({count:,})"

    def decoration(self, key):
        return thumbnail(self.index[key]["thumb"])
