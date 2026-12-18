"""Dockable operation status and session log."""

from collections import deque
from datetime import datetime, timedelta
from itertools import count
from math import ceil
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


class LoadRate:
    def __init__(self):
        # Seven counts span the last six progress intervals.
        self.samples = deque(maxlen=7)

    def status(self, done, total):
        now = monotonic()
        self.samples.append((now, done))
        start, initial = self.samples[0]
        if done == initial or now == start:
            return "0 it/s · ETA —"
        rate = (done - initial) / (now - start)
        eta = timedelta(seconds=ceil((total - done) / rate))
        return f"{rate:.3g} it/s · ETA {eta}"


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
