"""Dockable operation status and session log."""

from collections import deque
from datetime import datetime, timedelta
from itertools import count
from math import ceil
from pathlib import Path
from time import monotonic

from PySide6.QtCore import Qt, QTimer, Signal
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

from .jobs import Job, ScanJob, WorkQueue


def log_name(value):
    path = Path(value)
    return path.name or path.drive.rsplit("\\", 1)[-1]


class LoadRate:
    def __init__(self):
        # Seven counts span the last six progress intervals.
        self.samples = deque(maxlen=7)

    def status(self, done, total, now, unit="files/s"):
        if self.samples and done < self.samples[-1][1]:
            self.samples.clear()
        self.samples.append((now, done))
        start, initial = self.samples[0]
        if done == initial or now == start:
            return ""
        rate = (done - initial) / (now - start)
        eta = timedelta(seconds=ceil((total - done) / rate))
        return f"{rate:.3g} {unit}, {eta} remaining"


class Trace:
    ids = count(1)

    def __init__(self, activity, task):
        self.activity = activity
        self.task = task
        self.id = next(self.ids)
        self.started = monotonic()

    def __call__(self, message, *, visible=False):
        elapsed = (monotonic() - self.started) * 1000
        write = self.activity.log if visible else self.activity.diagnose
        write(f"{self.task} id={self.id} {message} run_ms={elapsed:.2f}")


class QueueControls(QWidget):
    def __init__(self, activity):
        super().__init__()
        self.activity = activity
        self.job = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.pause = QPushButton("Pause")
        self.stop = QPushButton("Stop")
        self.clear = QPushButton("Clear")
        self.clear.setToolTip("Remove waiting items and let active items finish.")
        self.stop.setToolTip("Remove waiting items and cancel active work.")
        self.pause.setToolTip("Pause dispatch after active items finish.")
        for button, action in ((self.pause, "pause"), (self.stop, "stop"), (self.clear, "clear")):
            layout.addWidget(button)
            button.clicked.connect(lambda checked, action=action: self.invoke(action))

    def invoke(self, action):
        getattr(self.job, action)()
        self.activity.controlled.emit(self.job)
        self.activity.display()

    def bind(self, job):
        self.job = job
        self.setVisible(job is not None and job.ending != "Stopping")
        if job is not None:
            sorting = isinstance(job, WorkQueue) and job.current and job.current.query is not None
            self.pause.setToolTip("Pause sorting." if sorting else "Pause dispatch after active items finish.")
            self.pause.setText("Resume" if job.paused else "Pause")
            self.pause.setEnabled(not job.ending)
            self.clear.setEnabled(not job.ending)


class Activity(QDockWidget):
    controlled = Signal(object)

    def __init__(self, parent):
        super().__init__("Activity", parent)
        self.setObjectName("Activity")
        body = QWidget()
        self.setWidget(body)
        layout = QVBoxLayout(body)
        self.rows = QVBoxLayout()
        layout.addLayout(self.rows)
        self.active = {}
        self.show_idle_bar = True
        self.status_job = None
        self.controls = []
        self.labels = []
        self.bars = []
        self.add_row()
        self.bar = self.bars[0]
        self.bar.setAccessibleName("Activity progress")
        self.bar.setValue(0)
        self.sort_reports = {}
        self.display()
        self.clock = QTimer(self, interval=1000)
        self.clock.timeout.connect(self.display)

        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        controls.addWidget(self.status, 1)
        self.copy = QPushButton("Copy output")
        self.clear = QPushButton("Clear logs")
        self.follow = QPushButton("Follow")
        self.follow.setCheckable(True)
        self.follow.setChecked(True)
        self.appending_log = False
        self.cancel = QPushButton("Stop")
        self.cancel.setEnabled(False)
        self.cancel.hide()
        controls.addWidget(self.cancel)
        controls.addWidget(self.copy)
        controls.addWidget(self.clear)
        controls.addWidget(self.follow)

        self.diagnostics = deque(maxlen=8192)
        self.output = QPlainTextEdit(readOnly=True)
        self.output.setAccessibleName("Activity log")
        self.output.setLineWrapMode(QPlainTextEdit.NoWrap)
        layout.addWidget(self.output, 1)
        self.copy.setContextMenuPolicy(Qt.ActionsContextMenu)
        self.copy.addAction("Copy diagnostics", self.copy_diagnostics)
        self.copy.clicked.connect(self.copy_output)
        self.clear.clicked.connect(self.clear_logs)
        self.follow.toggled.connect(self.follow_log)
        self.output.verticalScrollBar().valueChanged.connect(self.log_scrolled)

    def follow_log(self, checked):
        if checked:
            bar = self.output.verticalScrollBar()
            bar.setValue(bar.maximum())

    def log_scrolled(self, value):
        if not self.appending_log and value < self.output.verticalScrollBar().maximum():
            self.follow.setChecked(False)

    def set_status(self, job, message):
        if job is None or not job.task.dismissed:
            self.status_job = job
            self.status.setText(message)
            self.status.setVisible(bool(message))

    def clear_logs(self):
        self.diagnostics.clear()
        self.output.clear()
        self.status.clear()
        if not any(not job.task.log_only for job in self.active):
            self.labels[0].clear()
            self.bar.setAccessibleName("Activity progress")
            self.bar.setRange(0, 1)
            self.bar.setFormat("")
            self.bar.reset()

    def observe(self, name, stage, *, background=False):
        job = Job(name, background=background)
        job.task.stage = stage
        self.begin(job, controllable=False)
        return job

    def complete(self, job, count):
        self.update_task(job, count, count)
        self.finish(job)

    def begin(self, job, *, controllable=True, locked=None):
        self.show_idle_bar = True
        self.active[job] = controllable, locked
        if locked is not None:
            locked.setEnabled(False)
        self.log(f"[{job.task.name}] Started")
        self.clock.start()
        self.display()

    def update_task(self, job, done, total, step=None):
        task = job.task
        task.worked |= done > 0 or bool(step and step[1] > 0)
        task.done, task.total, task.step = done, total, step
        self.display()

    def finish(self, job, outcome="Completed", *, report_status=True):
        controllable, locked = self.active.pop(job)
        if locked is not None and all(other is not locked for _, other in self.active.values()):
            locked.setEnabled(True)
        task = job.task
        if job.ending == "Stopping":
            outcome = "Stopped"
        elif job.ending == "Clearing":
            outcome = "Cleared"
        self.sort_reports.pop(job, None)
        summary = f"{task.name} {outcome} {task.done}/{task.total} in {monotonic()-task.start:.2f}s"
        self.log(summary)
        task.dismissed = (outcome.lower() in {"stopped", "cleared", "superseded", "cancelled"}
                          and not (task.worked or task.done or (task.step and task.step[1])))
        if task.dismissed and self.status_job is job:
            self.status.clear()
            self.status_job = None
        if not self.active:
            self.show_idle_bar = not task.dismissed
            self.clock.stop()
            if report_status and not task.log_only and (controllable or not task.background):
                self.set_status(job, summary)
        self.display()

    def add_row(self):
        row = QHBoxLayout()
        self.rows.addLayout(row)
        controls = QueueControls(self)
        label = QLabel()
        bar = QProgressBar()
        row.addWidget(label)
        row.addWidget(bar, 1)
        row.addWidget(controls, 0, Qt.AlignRight)
        self.labels.append(label)
        self.controls.append(controls)
        self.bars.append(bar)

    def display(self):
        jobs = sorted((job for job in self.active if not job.task.log_only),
                      key=lambda job: job.task.background)
        if any(job.task.step and job.task.step[0] == "Samples" for job in jobs):
            jobs.sort(key=lambda job: isinstance(job, WorkQueue) and job.current is not None
                      and job.current.query is not None)
        rows = []
        step_rates = {}
        compact_rows = set()
        for job in jobs:
            task = job.task
            if isinstance(job, WorkQueue) and job.current is not None:
                work = job.current
                unit = work.phase or ("Faces" if work.query is None else "Waiting for catalog")
                done, total = work.done, work.total
                now = monotonic()
                if work.phase and 0 < done < total:
                    seconds = (now - work.phase_start) * (total - done) / done
                    unit += f" ({timedelta(seconds=ceil(seconds))} remaining)"
                    last_phase, last_time = self.sort_reports.get(job, ("", 0))
                    if now - task.start >= 2 and (last_phase != work.phase or now - last_time >= 10):
                        self.log(f"{task.name} {work.stage} · {unit} · {done}/{total}")
                        self.sort_reports[job] = work.phase, now
                task.worked |= done > 0
                task.step = (unit, done, total)
            elapsed = int(monotonic() - task.start)
            state = job.ending or ("Paused" if job.paused else task.stage)
            name = f"{task.name} {state}  {elapsed // 60:02}:{elapsed % 60:02}"
            compact = task.total == 1 and (self.active[job][0] or isinstance(job, WorkQueue))
            if compact:
                name += "  1 item"
                compact_rows.add(len(rows))
            separate_step = task.step and (compact or len(jobs) == 1 or task.step[0] == "Samples")
            if task.step and not separate_step:
                unit, done, total = task.step
                name += f"  {unit}"
                if total:
                    name += f" {done}/{total}"
            if not compact and isinstance(job, WorkQueue) and job.current and job.current.query is not None and task.step:
                unit, done, total = task.step
                if job.task.total > 1:
                    name += f"  [{task.done + 1}/{task.total}]"
                if len(jobs) == 1:
                    name += f"  {unit}"
                rows.append((job if self.active[job][0] else None, name, done, total))
                continue
            if task.rate:
                step_rates[len(rows)] = task.rate
            rows.append((job if self.active[job][0] else None, name, task.done, task.total))
            if separate_step:
                if task.step_rate:
                    step_rates[len(rows)] = task.step_rate
                child = job.sample_queue if isinstance(job, ScanJob) and task.step[0] == "Samples" else None
                rows.append((child, *task.step))
        while len(self.bars) < len(rows):
            self.add_row()
        for i, bar in enumerate(self.bars):
            visible = i < len(rows)
            bar.setVisible((visible or (i == 0 and self.show_idle_bar)) and i not in compact_rows)
            self.labels[i].setVisible(visible)
            if visible:
                job, name, done, total = rows[i]
                self.labels[i].setText(name)
                bar.setAccessibleName(name)
                bar.setRange(0, total)
                bar.setValue(done)
                percent = "<1%" if 0 < done * 100 < total else "%p%"
                bar.setFormat(f"%v / %m  ({percent})" + (f"  {step_rates[i]}" if i in step_rates else ""))
                self.controls[i].bind(job)
            else:
                self.controls[i].bind(None)
                if i == 0 and bar.maximum() == 0:
                    self.progress(0, 1)

    def copy_output(self):
        QApplication.clipboard().setText(self.output.toPlainText())

    def diagnose(self, message):
        self.diagnostics.append(f"{datetime.now().isoformat(timespec='milliseconds')}  {message}")

    def copy_diagnostics(self):
        QApplication.clipboard().setText("\n".join(self.diagnostics))

    def log(self, message):
        self.diagnose(message)
        bar = self.output.verticalScrollBar()
        position = bar.value()
        self.appending_log = True
        self.output.appendPlainText(f"{datetime.now().isoformat(timespec='milliseconds')}  {message}")
        bar.setValue(bar.maximum() if self.follow.isChecked() else position)
        self.appending_log = False

    def progress(self, done, total, format_text="%v / %m  (%p%)"):
        if self.active:
            return
        self.bar.setRange(0, max(1, total))
        self.bar.setFormat(format_text)
        self.bar.setValue(done)
