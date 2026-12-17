"""Dockable operation status and session log."""

from datetime import datetime
from itertools import count
from time import monotonic

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class Trace:
    ids = count(1)

    def __init__(self, activity, task):
        self.activity = activity
        self.task = task
        self.id = next(self.ids)
        self.started = monotonic()

    def __call__(self, message):
        elapsed = (monotonic() - self.started) * 1000
        self.activity.log(f"{self.task} id={self.id} {message} run_ms={elapsed:.2f}")


class Activity(QDockWidget):
    def __init__(self, parent):
        super().__init__("Activity", parent)
        self.setObjectName("Activity")
        body = QWidget()
        self.setWidget(body)
        layout = QVBoxLayout(body)
        self.bar = QProgressBar()
        self.bar.setAccessibleName("Activity progress")
        self.bar.setValue(0)
        layout.addWidget(self.bar)

        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        controls.addWidget(self.status, 1)
        self.copy = QPushButton("Copy output")
        self.clear = QPushButton("Clear logs")
        self.cancel = QPushButton("Stop")
        self.cancel.setEnabled(False)
        self.cancel.hide()
        controls.addWidget(self.cancel)
        controls.addWidget(self.copy)
        controls.addWidget(self.clear)

        self.output = QPlainTextEdit(readOnly=True)
        self.output.setAccessibleName("Activity log")
        self.output.setLineWrapMode(QPlainTextEdit.NoWrap)
        layout.addWidget(self.output, 1)
        self.copy.clicked.connect(self.copy_output)
        self.clear.clicked.connect(self.output.clear)

    def copy_output(self):
        QApplication.clipboard().setText(self.output.toPlainText())

    def log(self, message):
        self.output.appendPlainText(f"{datetime.now().isoformat(timespec='milliseconds')}  {message}")

    def progress(self, done, total):
        self.bar.setRange(0, max(1, total))
        self.bar.setValue(done)
