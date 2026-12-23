"""Native Windows file drags with a decision before a move reaches Drop."""

import pythoncom
import win32api
import win32con
import win32gui
import winerror
from win32com.server.util import wrap
from win32com.shell import shell

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QCheckBox, QLabel, QMessageBox

COPY, MOVE, LINK = 1, 2, 4
DECISION = "actions/dragMove"


def choose_transfer(parent, count, destinations=()):
    settings = parent.settings
    if settings is not None and settings.contains(DECISION):
        return settings.value(DECISION, type=int)
    dialog = QMessageBox(parent if destinations else None)
    dialog.setWindowFlag(Qt.WindowStaysOnTopHint, True)
    dialog.setWindowTitle("File transfer")
    dialog.setTextFormat(Qt.PlainText)
    dialog.setText(f"Move {count} selected file{'s' if count != 1 else ''}?")
    if destinations:
        dialog.setInformativeText("\n".join(str(folder) for folder in destinations))
    buttons = {}
    for effect, title in ((MOVE, "Move files"), (COPY, "Copy files"), (LINK, "Create links")):
        buttons[dialog.addButton(title, QMessageBox.ActionRole)] = effect
    cancel = dialog.addButton(QMessageBox.Cancel)
    dialog.setEscapeButton(cancel)
    dialog.setDefaultButton(cancel)
    remember = QCheckBox("Remember my decision")
    remember.setEnabled(settings is not None)
    dialog.setCheckBox(remember)
    dialog.exec()
    if dialog.clickedButton() not in buttons:
        return 0
    decision = buttons[dialog.clickedButton()]
    if remember.isChecked():
        settings.setValue(DECISION, decision)
    return decision


class DragBadge(QLabel):
    def __init__(self, count):
        super().__init__(None, Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowTransparentForInput
                         | Qt.WindowDoesNotAcceptFocus | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet("background:#16344a; color:white; border:1px solid #92cfed;"
                           "border-radius:5px; padding:4px 8px; font-weight:600")
        self.suffix = f"  × {count}" if count > 1 else ""
        self.effect = None
        self.update_effect(COPY)

    def update_effect(self, effect):
        if effect != self.effect:
            self.effect = effect
            self.setText(effect + self.suffix if isinstance(effect, str) else {
                COPY: "＋ Copy", MOVE: "? Move", LINK: "↗ Link", 0: "⊘ Unavailable"
            }[effect] + self.suffix)
            self.adjustSize()
        self.move(QCursor.pos() + QPoint(18, 22))


class DropSource:
    _com_interfaces_ = [pythoncom.IID_IDropSource]
    _public_methods_ = ["QueryContinueDrag", "GiveFeedback"]

    def __init__(self, badge, grid, approved=0, target=None):
        self.badge = badge
        self.grid = grid
        self.target = target
        self.approved = approved
        self.effect = 0
        self.releasing = False
        self.pending = False
        self.committed = False
        self.point = None

    def QueryContinueDrag(self, escape, keys):
        if escape:
            return winerror.DRAGDROP_S_CANCEL
        if keys & win32con.MK_LBUTTON:
            return 0
        if not self.releasing:
            # Let OLE do a final DragOver with the release modifiers before
            # deciding. Post only to this drag loop, never to another process.
            self.releasing = True
            self.point = win32api.GetCursorPos()
            post_mouse(win32con.WM_LBUTTONUP, keys, self.point)
            return 0
        if self.effect == MOVE and not self.approved:
            self.pending = True
            return winerror.DRAGDROP_S_CANCEL
        if not self.effect or (self.approved and self.effect != self.approved):
            return winerror.DRAGDROP_S_CANCEL
        if self.approved:
            point = win32api.GetCursorPos()
            if (win32gui.WindowFromPoint(point), point) != self.target:
                return winerror.DRAGDROP_S_CANCEL
        self.committed = True
        return winerror.DRAGDROP_S_DROP

    def GiveFeedback(self, effect):
        allowed = effect & (MOVE | COPY | LINK)
        self.effect = MOVE if allowed & MOVE else COPY if allowed & COPY else allowed
        display = self.effect if self.grid.drop_action is None else self.grid.drop_action
        self.badge.update_effect("→ Move" if display == MOVE and self.approved else display)
        if self.effect == MOVE and not self.approved:
            win32gui.SetCursor(win32gui.LoadCursor(0, win32con.IDC_ARROW))
            return 0
        return winerror.DRAGDROP_S_USEDEFAULTCURSORS


def post_mouse(message, keys, point):
    win32api.PostThreadMessage(win32api.GetCurrentThreadId(), message, keys, win32api.MAKELONG(point[0] & 0xffff, point[1] & 0xffff))


def shell_files(paths):
    items = [shell.SHILCreateFromPath(str(path), 0)[0] for path in paths]
    return shell.SHCreateDataObject([], items, None, pythoncom.IID_IDataObject)


def drag_files(parent, paths):
    data = shell_files(paths)
    badge = DragBadge(len(paths))
    source = DropSource(badge, parent.grid)
    badge.show()
    effect = pythoncom.DoDragDrop(data, wrap(source, pythoncom.IID_IDropSource), COPY | MOVE | LINK)
    badge.hide()
    if not source.pending:
        return effect
    # End the original negotiation before opening a dialog. Offer only the
    # authorized effect to the same target at the original release point.
    point = source.point
    target = win32gui.WindowFromPoint(point)
    choice = choose_transfer(parent, len(paths))
    if not choice or win32gui.WindowFromPoint(point) != target:
        return 0
    if win32api.GetCursorPos() != point:
        win32api.SetCursorPos(point)
    approved = DropSource(badge, parent.grid, choice, (target, point))
    modifiers = {MOVE: win32con.MK_SHIFT, COPY: win32con.MK_CONTROL,
                 LINK: win32con.MK_CONTROL | win32con.MK_SHIFT}[choice]
    post_mouse(win32con.WM_MOUSEMOVE, modifiers | win32con.MK_LBUTTON, point)
    post_mouse(win32con.WM_LBUTTONUP, modifiers, point)
    pythoncom.DoDragDrop(data, wrap(approved, pythoncom.IID_IDropSource), choice)
    # Explorer can perform the move itself and report NONE to prevent
    # the source deleting the originals. Refresh without deleting anything.
    return choice if approved.committed else 0
