import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from threading import Event
from time import perf_counter

import pythoncom
from win32com.shell import shell

from PySide6.QtCore import (
    QEvent,
    QObject,
    QRegularExpression,
    QStringListModel,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
)

import sqlite3
from collections import Counter
from contextlib import closing
from tempfile import TemporaryDirectory
from weakref import finalize

from .file_scope import SavedSelection
from .activity import Trace, log_name


class PackSelection:
    """Pinned paths for a bulk transfer, with one count per containing directory."""
    def __init__(self, matches):
        self.directory = TemporaryDirectory(prefix="FootageFinder-pack-")
        self.cleanup = finalize(self,self.directory.cleanup)
        self.saved = SavedSelection(Path(self.directory.name) / "paths.sqlite3",len(matches))
        self.saved.capture(matches)
        self.counts = Counter(Path(path).parent for batch in self.saved.targets() for path in batch)
        self.total = sum(self.counts.values())

    def __len__(self):
        return self.total

    def contains(self, path):
        with closing(sqlite3.connect(self.saved.database)) as db:
            return db.execute("SELECT 1 FROM selection WHERE path=?",(str(path),)).fetchone() is not None

    def overlaps(self, other):
        with closing(sqlite3.connect(self.saved.database)) as db:
            db.execute("ATTACH DATABASE ? AS other", (str(other.saved.database),))
            return db.execute("SELECT 1 FROM selection JOIN other.selection USING(path) LIMIT 1").fetchone() is not None

    def groups(self, roots, mode):
        folders = {}
        for folder in self.counts:
            root = folder if mode == 1 else max((r for r in roots if r == folder or r in folder.parents),
                                                 key=lambda r: len(r.parts))
            folders.setdefault(root,[]).append(folder)
        self.destinations = {}
        counts = {}
        for root, group in folders.items():
            parent = Path(os.path.commonpath(group)) if mode == 0 else root
            counts[parent] = range(sum(self.counts[f] for f in group))
            self.destinations.update(dict.fromkeys(group,parent))
        return counts

    def transfers(self, name, copy, link, merge):
        seen = set()
        done = 0
        for batch in self.saved.targets():
            for path in map(Path,batch):
                parent = self.destinations[path.parent]
                done += 1
                yield Transfer(path,parent / name,copy,parent not in seen,done == len(self),link,merge)
                seen.add(parent)


def pack_groups(paths, roots, mode):
    groups = {}
    for path in paths:
        parent = (
            path.parent
            if mode == 1
            else max(
                (root for root in roots if root in path.parents),
                key=lambda root: len(root.parts),
            )
        )
        groups.setdefault(parent, []).append(path)
    if mode == 0:
        return {
            Path(os.path.commonpath([p.parent for p in files])): files
            for files in groups.values()
        }
    return groups


@dataclass(frozen=True)
class Transfer:
    source: Path
    destination: Path
    copy: bool
    first: bool
    last_in_batch: bool
    link: bool = False
    merge: bool = False

    @property
    def target(self):
        name = self.source.name + ".lnk" if self.link else self.source.name
        return self.destination / name


def pack_files(groups, name, copy_mode, *, link=False, merge=False):
    last_parent = next(reversed(groups))
    return [
        Transfer(source, parent / name, copy_mode, index == 0,
                 parent == last_parent and index == len(files) - 1, link, merge)
        for parent, files in groups.items()
        for index, source in enumerate(files)
    ]


def pack_file(item, ask):
    source, destination = item.source, item.destination
    if item.first:
        if destination.is_dir():
            if not item.merge and ask(destination.parent, destination, True) != "merge":
                return "cancel"
        else:
            destination.mkdir()
    target = item.target
    if source == target:
        return "skip"
    replace = target.exists()
    if replace:
        answer = ask(source, target, False)
        if answer != "replace":
            return answer
    if item.link:
        pythoncom.CoInitialize()
        shortcut = pythoncom.CoCreateInstance(
            shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink
        )
        shortcut.SetPath(str(source))
        shortcut.QueryInterface(pythoncom.IID_IPersistFile).Save(str(target), True)
        del shortcut
        pythoncom.CoUninitialize()
        return "Linked"
    if item.copy:
        with (
            source.open("rb") as incoming,
            target.open("wb" if replace else "xb") as outgoing,
        ):
            shutil.copyfileobj(incoming, outgoing)
        shutil.copystat(source, target)
    elif replace:
        source.replace(target)
    else:
        source.rename(target)
    return "Copied" if item.copy else "Moved"


def pack_subfolders(parents, limit):
    names = {}
    scans = []
    for parent in parents:
        started = perf_counter()
        entries_seen = directories = 0
        before = len(names)
        with os.scandir(parent) as entries:
            for entry in entries:
                entries_seen += 1
                if entry.is_dir():
                    directories += 1
                    names.setdefault(entry.name.casefold(), entry.name)
                    if len(names) == limit:
                        break
        scans.append(
            f"scandir parent={log_name(parent)} entries={entries_seen} directories={directories} "
            f"new_names={len(names) - before} elapsed_ms={(perf_counter() - started) * 1000:.2f}"
        )
        if len(names) == limit:
            break
    return list(names.values()), scans


class PackSettingsDialog(QDialog):
    def __init__(self, settings, parent):
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("Pack to Folder Settings")
        layout = QFormLayout(self)
        self.recent = QSpinBox()
        self.subfolders = QSpinBox()
        for spin, label, key in (
            (self.recent, "&Recent folder names", "actions/pack_recent_limit"),
            (self.subfolders, "&Current subfolders", "actions/pack_subfolder_limit"),
        ):
            spin.setRange(0, 10000)
            spin.setValue(settings.value(key, 100, type=int))
            layout.addRow(label, spin)
        layout.addRow(QLabel("Set a limit to 0 to turn off that source."))
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def accept(self):
        self.settings.setValue("actions/pack_recent_limit", self.recent.value())
        self.settings.setValue("actions/pack_subfolder_limit", self.subfolders.value())
        self.settings.setValue(
            "actions/pack_folder_name",
            self.settings.value("actions/pack_folder_name", [], type=list)[
                : self.recent.value()
            ],
        )
        super().accept()


class PackToFolderDialog(QDialog):
    def __init__(self, parent, paths, roots):
        super().__init__(parent)
        self.setWindowTitle("Pack to Folder")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        label = QLabel("Enter the folder &name:")
        layout.addWidget(label)
        self.folder_name = QLineEdit()
        self.folder_name.setValidator(
            QRegularExpressionValidator(
                QRegularExpression(
                    r'(?!(?:\.|\.\.)$)[^<>:"/\\|?*\x00-\x1f]*[^<>:"/\\|?*\x00-\x1f. ]'
                ),
                self,
            )
        )
        label.setBuddy(self.folder_name)
        layout.addWidget(self.folder_name)
        self.paths = paths
        self.roots = roots
        self.mode = QComboBox()
        self.mode.addItems(
            [
                "Deepest common parent per source",
                "Each file’s parent folder",
                "Source media folder root",
            ]
        )
        self.mode.setCurrentIndex(parent.preference("actions/pack_destination", 0))
        layout.addWidget(QLabel("Create the folder in:"))
        layout.addWidget(self.mode)
        self.preview = QPlainTextEdit(readOnly=True)
        self.preview.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.preview.setMaximumHeight(105)
        layout.addWidget(self.preview)
        self.mode.currentIndexChanged.connect(self.change_destination)
        self.folder_name.textChanged.connect(self.update_preview)
        self.copy_mode = QCheckBox("&Copy files")
        layout.addWidget(self.copy_mode)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.folder_name.textChanged.connect(
            lambda: self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(
                self.folder_name.hasAcceptableInput()
            )
        )
        layout.addWidget(self.buttons)
        self.folder_name.setFocus()
        self.groups = {}

        self.settings = parent.settings
        self.recent_limit = parent.preference("actions/pack_recent_limit", 100)
        self.recent = parent.preference("actions/pack_folder_name", [])[
            : self.recent_limit
        ]
        self.limit = parent.preference("actions/pack_subfolder_limit", 100)
        if self.recent:
            self.folder_name.setText(self.recent[0])
            self.folder_name.selectAll()
        if self.settings is not None:
            self.accepted.connect(self.save_name)
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.finished.connect(
            lambda: self.executor.shutdown(wait=False, cancel_futures=True)
        )
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.load_subfolders)
        self.finished.connect(self.finish_find)
        self.names = QStringListModel(self.recent, self)
        self.completer = QCompleter(self.names, self)
        self.completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.completer.setWidget(self.folder_name)
        self.completer.popup().installEventFilter(self)
        self.completer.activated[str].connect(self.folder_name.setText)
        self.activity = parent.activity
        self.finished.connect(self.log_choice)
        self.change_destination()
        self.folder_name.textEdited.connect(self.suggest)

    def log_choice(self, result):
        self.trace(
            f"accepted={result == QDialog.DialogCode.Accepted} "
            f"name={self.folder_name.text()!r} copy={self.copy_mode.isChecked()} "
            f"parents={len(self.groups)} suggestions_started={self.started}"
        )

    def finish_find(self):
        if self.poll.isActive():
            self.trace("discard pending subfolder results")
        self.poll.stop()

    def change_destination(self):
        self.finish_find()
        self.trace = Trace(self.activity, "Pack to Folder find")
        started = perf_counter()
        self.trace(
            f"start mode={self.mode.currentText()!r} selected={len(self.paths)} "
            f"roots={[log_name(root) for root in self.roots]} recent_limit={self.recent_limit} "
            f"recent={self.recent!r} subfolder_limit={self.limit}"
        )
        self.groups = (self.paths.groups(self.roots,self.mode.currentIndex()) if isinstance(self.paths,PackSelection)
                       else pack_groups(self.paths, self.roots, self.mode.currentIndex()))
        self.trace(
            f"grouped parents={len(self.groups)} elapsed_ms={(perf_counter() - started) * 1000:.2f}"
        )
        for parent, files in self.groups.items():
            self.trace(f"group files={len(files)} parent={log_name(parent)}")
        self.update_preview()
        self.names.setStringList(self.recent)
        self.started = False

    def update_preview(self):
        name = self.folder_name.text()
        self.preview.setPlainText(
            "\n".join(
                f"{len(files)} × {parent / name}"
                for parent, files in self.groups.items()
            )
        )

    def start_suggestions(self):
        self.started = True
        if self.limit:
            self.scan_started = perf_counter()
            self.trace(f"scan scheduled parents={len(self.groups)} limit={self.limit}")
            self.scan = self.executor.submit(pack_subfolders, self.groups, self.limit)
            self.poll.start(15)
        else:
            self.trace("scan disabled subfolder_limit=0")

    def eventFilter(self, watched, event):
        if (
            event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and watched == self.completer.popup()
            and not watched.currentIndex().isValid()
        ):
            watched.hide()
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).click()
            return True
        return super().eventFilter(watched, event)

    def load_subfolders(self):
        if not self.scan.done():
            return
        self.poll.stop()
        folders, scans = self.scan.result()
        for message in scans:
            self.trace(message)
        known = {name.casefold() for name in self.recent}
        added = [name for name in folders if name.casefold() not in known]
        self.names.setStringList(self.recent + added)
        self.trace(
            f"scan parents_scanned={len(scans)}/{len(self.groups)} "
            f"limit_reached={len(folders) == self.limit} unique={len(folders)} "
            f"recent_duplicates={len(folders) - len(added)} added={added!r} "
            f"elapsed_ms={(perf_counter() - self.scan_started) * 1000:.2f}"
        )
        if (
            self.isVisible()
            and self.folder_name.isModified()
            and self.folder_name.hasFocus()
        ):
            self.suggest(self.folder_name.text())

    def suggest(self, text):
        if not self.started:
            self.start_suggestions()
        if text:
            self.completer.setCompletionPrefix(text)
            model = self.completer.completionModel()
            matches = [model.index(i, 0).data() for i in range(model.rowCount())]
            self.trace(
                f"query={text!r} scan_pending={self.poll.isActive()} "
                f"candidates={self.names.rowCount()} matches={len(matches)} names={matches!r}"
            )
            self.completer.complete()
        else:
            self.trace("query='' popup=hidden")
            self.completer.popup().hide()

    def save_name(self):
        settings = self.settings
        settings.setValue("actions/pack_destination", self.mode.currentIndex())
        name = self.folder_name.text()
        history = [name] + [
            other for other in self.recent if other.casefold() != name.casefold()
        ]
        settings.setValue("actions/pack_folder_name", history[: self.recent_limit])


PACK_MERGE = "remembered/pack_merge"


class PackMergeDialog(QMessageBox):
    # QMessageBox normally treats Escape and closing the window as clicking No.
    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        self.reject()


@dataclass
class MergeQuestion:
    source: Path
    destination: Path
    folder: bool
    source_created: str
    destination_created: str
    answered: Event = field(default_factory=Event)
    answer: str = ""


class FolderMerge(QObject):
    question = Signal(object)

    def __init__(self, parent):
        super().__init__(parent)
        self.question.connect(self.show_question)

    def ask_pack(self, source, destination, folder):
        question = MergeQuestion(
            source,
            destination,
            folder,
            datetime.fromtimestamp(source.stat().st_birthtime).strftime(
                "%Y-%m-%d %I:%M %p"
            ),
            datetime.fromtimestamp(destination.stat().st_birthtime).strftime(
                "%Y-%m-%d %I:%M %p"
            ),
        )
        self.question.emit(question)
        question.answered.wait()
        return question.answer

    def show_question(self, question):
        trace = self.parent().pack_trace
        trace(
            f"conflict folder={question.folder} source={question.source.name} "
            f"target={question.destination.name}"
        )
        if question.folder:
            settings = self.parent().settings
            if settings is not None and settings.contains(PACK_MERGE):
                question.answer = settings.value(PACK_MERGE)
                trace(f"decision={question.answer} origin=settings target={question.destination.name}")
                question.answered.set()
                return
            dialog = PackMergeDialog(self.parent())
            if settings is not None:
                dialog.setCheckBox(QCheckBox("Remember my decision", dialog))
        else:
            dialog = QMessageBox(self.parent())
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setIcon(QMessageBox.Icon.Warning)
        if question.folder:
            dialog.setWindowTitle("Confirm Folder Replace")
            dialog.setText(
                f"This destination already contains a folder named '{question.destination.name}'."
            )
            dialog.setInformativeText(
                f"Merge the selected files into this folder?\n\n{question.destination}\n"
                f"Date created: {question.destination_created}\n\n"
                "You’ll be asked before replacing any files with the same name."
            )
            yes = dialog.addButton(QMessageBox.StandardButton.Yes)
            no = dialog.addButton(QMessageBox.StandardButton.No)
            dialog.setDefaultButton(no)
            dialog.setEscapeButton(no)

            def answered():
                clicked = dialog.clickedButton()
                question.answer = "merge" if clicked is yes else "cancel"
                if (
                    settings is not None
                    and clicked in (yes, no)
                    and dialog.checkBox().isChecked()
                ):
                    settings.setValue(PACK_MERGE, question.answer)
                trace(f"decision={question.answer} origin=prompt target={question.destination.name}")
                question.answered.set()
        else:
            dialog.setWindowTitle("Replace or Skip File")
            dialog.setText(
                f"The destination already contains a file named '{question.destination.name}'."
            )
            dialog.setInformativeText(
                f"Replace this file?\n\n{question.destination}\nDate created: {question.destination_created}"
                f"\n\nWith this file:\n\n{question.source}\nDate created: {question.source_created}"
            )
            replace = dialog.addButton("&Replace", QMessageBox.ButtonRole.AcceptRole)
            skip = dialog.addButton("&Skip", QMessageBox.ButtonRole.NoRole)
            cancel = dialog.addButton(QMessageBox.StandardButton.Cancel)
            dialog.setDefaultButton(skip)
            dialog.setEscapeButton(cancel)

            def answered():
                clicked = dialog.clickedButton()
                question.answer = (
                    "replace"
                    if clicked is replace
                    else "skip"
                    if clicked is skip
                    else "cancel"
                )
                trace(f"decision={question.answer} target={question.destination.name}")
                question.answered.set()

        dialog.finished.connect(answered)
        dialog.open()
