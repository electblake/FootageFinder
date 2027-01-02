from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QHeaderView, QLabel, QMenu, QTableWidget, QTableWidgetItem, QVBoxLayout


EXAMPLES = (
    ("brunette or brown", ("brunette.jpg","brown.jpg","brunette-brown.jpg"), ("blonde.jpg",)),
    ("brown AND portrait", ("portrait-brown.jpg",), ("brown.jpg","portrait.jpg")),
    ("brown portrait", ("brown-studio-portrait.jpg",), ("studio-portrait.jpg",)),
    ('"dark brown"', ("dark brown.jpg",), ("dark warm brown.jpg",)),
    ("(brunette OR brown) AND portrait", ("brunette-portrait.jpg","brown-portrait.jpg"), ("brunette.jpg","portrait.jpg")),
    ("brown NOT blonde", ("brown.jpg",), ("brown-blonde.jpg",)),
    ('brown NOT "light brown"', ("dark brown.jpg",), ("light brown.jpg",)),
    ("(brown OR blonde) NOT studio", ("blonde-outdoors.jpg",), ("brown-studio.jpg",)),
    ('"or"', ("red or blue.jpg",), ("red and blue.jpg",)),
    ("brown", ("Brownstone/clip.mp4",), ("Beach/clip.mp4",)),
    ("alex AND beach", ("Person Alex, label beach",), ("Person Alex, label studio",)),
)


class SearchSyntax(QDialog):
    def __init__(self,parent):
        super().__init__(parent)
        self.setWindowTitle("Search Syntax")
        self.setAttribute(Qt.WA_DeleteOnClose)
        layout = QVBoxLayout(self)
        self.table = table = QTableWidget(len(EXAMPLES),3)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setSelectionMode(QTableWidget.SingleSelection)
        table.setContextMenuPolicy(Qt.CustomContextMenu)
        table.customContextMenuRequested.connect(self.search_menu)
        table.setHorizontalHeaderLabels(["Search","Includes","Excludes"])
        table.verticalHeader().hide()
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        for row,(query,includes,excludes) in enumerate(EXAMPLES):
            text = QLabel(query)
            text.setTextFormat(Qt.PlainText)
            text.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            text.setContextMenuPolicy(Qt.CustomContextMenu)
            text.customContextMenuRequested.connect(
                lambda pos, label=text: self.search_menu(label.mapTo(table.viewport(), pos))
            )
            table.setCellWidget(row,0,text)
            for column,values in enumerate((includes,excludes),1):
                table.setItem(row,column,QTableWidgetItem(", ".join(values)))
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        layout.addWidget(table)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.copy = buttons.addButton("Copy search", QDialogButtonBox.ActionRole)
        self.copy.setEnabled(False)
        self.copy.clicked.connect(self.copy_search)
        table.itemSelectionChanged.connect(
            lambda: self.copy.setEnabled(table.selectionModel().hasSelection())
        )
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(table.horizontalHeader().length()+48,table.verticalHeader().length()+112)

    def copy_search(self):
        row, = self.table.selectionModel().selectedRows()
        QApplication.clipboard().setText(self.table.cellWidget(row.row(), 0).text())

    def search_menu(self, position):
        index = self.table.indexAt(position)
        if index.isValid():
            self.table.selectRow(index.row())
            menu = QMenu(self.table)
            menu.addAction("Copy search", self.copy_search)
            menu.aboutToHide.connect(menu.deleteLater)
            menu.popup(self.table.viewport().mapToGlobal(position))
