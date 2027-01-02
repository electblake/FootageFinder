"""Media Library search history."""
from PySide6.QtCore import QEvent, QStringListModel, Qt, Signal
from PySide6.QtWidgets import QCompleter, QLineEdit, QStyle, QToolButton


class MediaSearch(QLineEdit):
    submitted = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.settings = window.settings
        self.limit = window.preference("search/historyLimit", 100)
        self.history = QStringListModel(window.preference("search/history", []), self)
        self.suggestions = QCompleter(self.history, self)
        self.suggestions.setWidget(self)
        self.suggestions.setCaseSensitivity(Qt.CaseInsensitive)
        self.suggestions.setFilterMode(Qt.MatchContains)
        self.suggestions.activated[str].connect(self.choose)
        self.suggestions.popup().installEventFilter(self)
        for icon, name, action in (
            (QStyle.SP_TitleBarCloseButton, "Dismiss recent searches", self.suggestions.popup().hide),
            (QStyle.SP_ArrowDown, "Show recent searches", self.show_history),
        ):
            item = self.addAction(self.style().standardIcon(icon), QLineEdit.TrailingPosition)
            item.setText(name)
            item.setToolTip(name)
            button = next(b for b in self.findChildren(QToolButton) if b.defaultAction() is item)
            button.setAccessibleName(name)
            item.triggered.connect(action)
        self.pending_text = None
        self.textEdited.connect(self.suggest)
        self.editingFinished.connect(self.finish_edit)
        self.returnPressed.connect(self.submit)

    def show_history(self, checked=False):
        self.setFocus()
        self.complete("")

    def complete(self, prefix):
        self.suggestions.setCompletionPrefix(prefix)
        self.suggestions.complete()

    def suggest(self, text):
        self.pending_text = text
        self.complete(text)

    def choose(self, text):
        self.setText(text)
        self.submit()

    def submit(self):
        self.suggestions.popup().hide()
        self.remember(self.text())
        self.pending_text = None
        self.submitted.emit()

    def finish_edit(self):
        if self.pending_text == self.text():
            self.remember(self.pending_text)
        self.pending_text = None

    def remember(self, text):
        if text.strip():
            entries = self.history.stringList()
            self.save([text, *(entry for entry in entries if entry != text)])

    def save(self, entries):
        entries = entries[:self.limit]
        self.history.setStringList(entries)
        if self.settings is not None:
            self.settings.setValue("search/history", entries)

    def set_limit(self, limit):
        self.limit = limit
        self.settings.setValue("search/historyLimit", limit)
        self.save(self.history.stringList())

    def clear_history(self):
        self.pending_text = None
        self.suggestions.popup().hide()
        self.save([])

    def eventFilter(self, watched, event):
        if event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if watched is self.suggestions.popup() and watched.currentIndex().isValid():
                self.choose(watched.currentIndex().data())
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Down, Qt.Key_Up) and not self.suggestions.popup().isVisible():
            self.show_history()
            count = self.suggestions.completionCount()
            if count:
                row = 0 if event.key() == Qt.Key_Down else count - 1
                self.suggestions.popup().setCurrentIndex(self.suggestions.completionModel().index(row, 0))
            return
        super().keyPressEvent(event)
