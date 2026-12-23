"""Install a YOLO runtime using the Windows setup bootstrap."""

import os
import subprocess
import sys
import winreg
from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QVBoxLayout,
)

from .models import export_lock


def cuda_title(version):
    scope = "export and inference" if version == "13.0" else "export only"
    title = f"CUDA {version} ({scope})"
    toolkit = "CUDA_PATH_V" + version.replace(".", "_")
    for name in ("CUDA_HOME", "CUDA_PATH", toolkit):
        if name in os.environ and os.environ[name]:
            path = Path(os.environ[name])
            if (name == toolkit or path.name == f"v{version}") and (path / "bin/nvcc.exe").is_file():
                return title + " (toolkit detected)"
    return title


class RuntimeInstall(QThread):
    output = Signal(str)
    installed = Signal()

    def __init__(self, product, backend, parent):
        super().__init__(parent)
        self.product = product
        self.backend = backend

    def run(self):
        with export_lock, winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, rf"Software\electblake\{self.product}\Setup",
            0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE,
        ) as setup:
            stage = Path(winreg.QueryValueEx(setup, "Directory")[0])
            with subprocess.Popen(
                [
                    stage / "runtime/tools/python.exe", "-I", stage / "bootstrap.pyz",
                    self.product, self.backend, "--model-only",
                ],
                cwd=stage,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            ) as process:
                for line in process.stdout:
                    self.output.emit(line.strip())
                subprocess.CompletedProcess(process.args, process.wait()).check_returncode()
            winreg.SetValueEx(setup, "Backend", 0, winreg.REG_SZ, self.backend)
            self.installed.emit()


class GpuDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.activity = parent.activity
        self.setWindowTitle("Install GPU support")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            "Choose a YOLO runtime. CUDA requires a compatible NVIDIA driver\n"
            "and several GB of disk space. Choose CUDA 13.0 for Labels, Poses and Depth."
        ))
        self.backend = QComboBox()
        self.backend.setAccessibleName("YOLO runtime")
        self.backend.addItem("CPU", "cpu")
        for version in ("11.8", "12.6", "12.8", "13.0"):
            self.backend.addItem(cuda_title(version), "cu" + version.replace(".", ""))
        self.backend.setCurrentIndex(self.backend.findData("cu130"))
        layout.addWidget(self.backend)
        self.progress = QProgressBar()
        self.progress.setValue(0)
        layout.addWidget(self.progress)
        self.status = QLabel()
        self.status.hide()
        layout.addWidget(self.status)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(300)
        self.log.hide()
        layout.addWidget(self.log)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.install = buttons.addButton("Install", QDialogButtonBox.ActionRole)
        self.install.clicked.connect(self.start)
        buttons.rejected.connect(self.reject)
        self.close_button = buttons.button(QDialogButtonBox.Close)
        layout.addWidget(buttons)
        self.worker = None

    def start(self):
        self.install.setEnabled(False)
        self.close_button.setEnabled(False)
        self.backend.setEnabled(False)
        self.status.setText("Preparing installation")
        self.job = self.activity.observe("GPU setup", self.status.text())
        self.status.show()
        self.log.show()
        self.progress.setRange(0, 0)
        # Setup places the running venv directly under the product's data folder.
        self.worker = RuntimeInstall(Path(sys.prefix).parent.name, self.backend.currentData(), self)
        self.worker.output.connect(self.update_progress)
        self.worker.installed.connect(self.installed)
        self.worker.finished.connect(self.finished_install)
        self.worker.start()

    def update_progress(self, line):
        if line.startswith("@step "):
            self.status.setText(line.split(" ", 2)[2])
            self.progress.setRange(0, 0)
        elif line.startswith("@activity "):
            _, count, elapsed = line.split()
            self.status.setText(f"Elapsed time {elapsed} · Packages installed {count}")
        elif line.startswith("Progress "):
            current, total = map(int, line[9:].split(" of "))
            self.progress.setRange(0, 100 if total else 0)
            if total:
                self.progress.setValue(current * 100 // total)
        else:
            self.progress.setRange(0, 0)
            self.log.appendPlainText(line)
        self.job.task.stage = self.status.text()
        total = self.progress.maximum()
        self.activity.update_task(self.job, self.progress.value() if total else 0, total)

    def installed(self):
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self.status.setText("Installation complete. Restart FootageFinder to use the new runtime.")
        self.activity.complete(self.job, 100)

    def finished_install(self):
        self.close_button.setEnabled(True)
        if self.progress.maximum() == 0:
            self.progress.setRange(0, 100)

    def busy(self):
        return self.worker is not None and self.worker.isRunning()

    def reject(self):
        if not self.busy():
            super().reject()
