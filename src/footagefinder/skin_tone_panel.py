from PySide6.QtCore import QSize
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSpinBox

from .labels import FilterList, FilterModel, YoloFilters
from .skin_tones import OPTION_COLORS, SECTIONS, SKIN_MODEL
from .thumbnail_controls import ThumbnailControls


class SkinTones(YoloFilters):
    def __init__(self, labels, settings):
        super().__init__("skin tone", labels.data, settings)
        self.manage.clicked.connect(labels.manage_models)
        self.detector.setToolTip("")
        self.run_all.setToolTip("")
        labels.models_changed.connect(self.refresh_models)
        self.sections = {}
        layout = self.layout()
        views = []
        for title in SECTIONS:
            if title == "Category":
                view, model = self.list, self.model
            else:
                view = FilterList()
                model = FilterModel(self)
                view.setModel(model)
                view.setSelectionMode(FilterList.NoSelection)
                view.toggled.connect(self.toggle)
                layout.insertWidget(layout.indexOf(self.run_all) - 1, view, 1)
            view.setAccessibleName(title)
            view.setIconSize(QSize(24, 24))
            views.append(view)
            heading = QHBoxLayout()
            heading.addWidget(QLabel(title))
            heading.addStretch()
            button = QPushButton("Clear")
            button.setAccessibleName(f"Clear {title}")
            button.clicked.connect(lambda checked=False, section=title: self.clear_section(section))
            heading.addWidget(button)
            layout.insertLayout(layout.indexOf(view), heading)
            self.sections[title] = model, button
        self.thumbnails = ThumbnailControls(views)
        layout.insertLayout(layout.indexOf(self.list) - 1, self.thumbnails)
        self.thumbnails.sort.currentIndexChanged.connect(self.populate)
        self.refresh_models()
        row = QHBoxLayout()
        row.addWidget(QLabel("Minimum confidence"))
        self.threshold = QSpinBox()
        self.threshold.setRange(0, 100)
        self.threshold.setSuffix("%")
        self.threshold.setSingleStep(5)
        self.threshold.setAccessibleName("Minimum face confidence")
        if settings is not None:
            self.threshold.setValue(settings.value("skin/threshold", 0, type=int))
        self.threshold.valueChanged.connect(self.changed)
        row.addWidget(self.threshold)
        self.layout().insertLayout(2, row)

    def refresh_models(self):
        models = {SKIN_MODEL} if (self.data / SKIN_MODEL).is_file() else set()
        self.populate_models(models, SKIN_MODEL)

    def set_index(self, index):
        self.index = index
        self.populate()

    def populate(self):
        active = self.included | self.excluded
        term = self.search.text().casefold()
        total = 0
        for section, (model, button) in self.sections.items():
            model.beginResetModel()
            model.keys = [key for key in SECTIONS[section]
                          if key in active or (self.index.get(key, 0) and term in key.casefold())]
            if self.thumbnails.sort.currentText() == "Matches":
                model.keys.sort(key=lambda key: -self.index.get(key, 0))
            model.endResetModel()
            button.setEnabled(not active.isdisjoint(SECTIONS[section]))
            total += len(model.keys)
        self.summary.setText(str(total))
        self.clear.setEnabled(bool(active))
        self.invert.setEnabled(bool(active))

    def clear_section(self, section):
        self.included.difference_update(SECTIONS[section])
        self.excluded.difference_update(SECTIONS[section])
        self.apply_filters()

    def caption(self, key):
        return f"{key} ({self.index.get(key, 0)})"

    def decoration(self, key):
        return QColor(OPTION_COLORS[key])
