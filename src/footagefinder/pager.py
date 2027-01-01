from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSpinBox, QWidget


class Pager(QWidget):
    changed = Signal(int)
    limit_changed = Signal(int)

    def __init__(self, limit, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.limit = QSpinBox()
        self.limit.setRange(64, 8192)
        self.limit.setValue(limit)
        self.limit.setKeyboardTracking(False)
        self.limit.setAccessibleName("Grid limit")
        self.first = QPushButton("First")
        self.last = QPushButton("Last")
        self.previous = QPushButton("Previous")
        self.number = QSpinBox()
        self.number.setKeyboardTracking(False)
        self.number.setAccessibleName("Page")
        self.pages = QLabel()
        self.next = QPushButton("Next")
        for control in (QLabel("Grid limit"), self.limit, self.first, self.previous, QLabel("Page"),
                        self.number, self.pages, self.next, self.last):
            layout.addWidget(control)
        self.number.valueChanged.connect(self.changed)
        self.first.clicked.connect(lambda: self.number.setValue(1))
        self.last.clicked.connect(lambda: self.number.setValue(self.number.maximum()))
        self.previous.clicked.connect(self.number.stepDown)
        self.next.clicked.connect(self.number.stepUp)
        self.limit.valueChanged.connect(self.limit_changed)
        self.update_range(0, 1)

    def update_range(self, count, page):
        limit = self.limit.value()
        pages = (count + limit - 1) // limit
        with QSignalBlocker(self.number):
            self.number.setRange(1, max(1, pages))
            self.number.setValue(page)
        page = self.number.value()
        self.pages.setText(f"of {pages:,}")
        self.number.setEnabled(bool(count))
        self.first.setEnabled(page > 1)
        self.last.setEnabled(page < pages)
        self.previous.setEnabled(page > 1)
        self.next.setEnabled(page < pages)
        first = (page - 1) * limit
        return first, min(count, first + limit)
