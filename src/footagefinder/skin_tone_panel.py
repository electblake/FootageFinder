from PySide6.QtWidgets import QHBoxLayout, QLabel, QSpinBox

from .labels import YoloFilters
from .skin_tones import CHART_ALIASES, SKIN_MODEL, SWATCHES


class SkinTones(YoloFilters):
    def __init__(self, labels, settings):
        super().__init__("skin tone", labels.data, settings)
        self.manage.clicked.connect(labels.manage_models)
        self.detector.setToolTip("")
        self.run_all.setToolTip("")
        labels.models_changed.connect(self.refresh_models)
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

    def visible_keys(self):
        return self.index.keys()

    def caption(self, key):
        return f"{key} ({self.index[key]['count']})"

    def search_text(self, key):
        category, _ = key.rsplit(" ", 1)
        return f"{key} {CHART_ALIASES[category]} {SWATCHES[key]}"
