import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from io import BytesIO
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock, get_ident
from time import monotonic
from unittest.mock import patch

import av
import numpy as np
from PIL import Image
from PySide6.QtCore import (
    QEvent,
    QMimeData,
    QItemSelectionModel,
    QPoint,
    QPointF,
    QSettings,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    QUrl,
)
from PySide6.QtGui import (
    QContextMenuEvent,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QIcon,
    QPalette,
)
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStyleOptionViewItem,
    QSystemTrayIcon,
    QTabBar,
    QToolButton,
    QTreeWidget,
)
from pack_fixture import write_pack
from test_library import raised_arm, standing_pose, write_clip

from footagefinder import APP_ICON
from footagefinder.activity import LoadRate
from footagefinder.app_settings import ApplicationSettings
from footagefinder.cache import TABLES, UPDATES, cache_sizes, clear_cache, has_unnamed_runs
from footagefinder.jobs import Job, ScanJob, ScanRequest, WorkItem, WorkQueue
from footagefinder.catalog import DATA, Catalog, image_preview, jpeg, segment_frame
from footagefinder.gpu import GpuDialog
from footagefinder.grid import MediaGrid, decode_images, exclusion_brush, thumbnail
from footagefinder.instance import Instance
from footagefinder.labels import Colors
from footagefinder.models import DETECTORS, OBJECT_MODEL, YoloRun
from footagefinder.pack import PACK_MERGE, PackToFolderDialog, pack_file, pack_files, pack_groups
from footagefinder.preview import PreviewDetails
from footagefinder.scan_process import ScanManager, ScanTasks
from footagefinder.search import Library, squared_distances
from footagefinder.file_drag import COPY, DECISION, LINK, MOVE, DragBadge, choose_transfer
from footagefinder.skin_tones import SKIN_MODEL, SkinSample
from footagefinder.subdirs import Subdirs
from footagefinder.themes import ThemeDialog
from footagefinder.window import Window
from footagefinder.workers import Indexer
from footagefinder.yolo import ManageYolo, hugging_face_url


class BusyTasks(ScanTasks):
    def poses(self, rgb, model):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        (self.data / "child.pid").write_text(str(child.pid))
        while True:
            pass


class BusyManager(ScanManager):
    pass


BusyManager.register("tasks", BusyTasks)


class SessionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def use_local_tasks(self):
        # Keep patched detector and filesystem calls in the test process.
        manager = self.enterContext(patch("footagefinder.workers.ScanManager"))
        manager.return_value.tasks.side_effect = ScanTasks

    def open_window(self, folders, *, refresh=True, restore_timeout=15):
        window = Window(folders, data=self.config, config=self.config)
        # Drop the native widget tree after the test's window.close cleanups.
        self.addCleanup(self.app.sendPostedEvents, window, QEvent.Type.DeferredDelete)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        window.setAttribute(Qt.WA_DontShowOnScreen)
        window.show()
        if folders and refresh:
            window.sources.refresh_media.click()
        self.wait_for(lambda: window.last_query is not None, timeout=restore_timeout)
        self.app.processEvents()
        self.assertTrue(window.ready)
        return window

    def tray_window(self, root):
        w = Window([], data=root, config=root)
        self.addCleanup(w.close)
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.show()
        return w

    def test_second_launch_restores_window_and_forwards_folders(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        w = self.tray_window(root)
        with patch.object(Path, "home", return_value=root):
            primary = Instance()
            second = Instance()
        self.assertTrue(primary.lock.tryLock(0))
        self.addCleanup(primary.lock.unlock)
        self.assertTrue(primary.listen(primary.name))
        self.addCleanup(primary.close)
        primary.attach(w)
        self.assertFalse(second.lock.tryLock(0))

        for folders in ([], [str(root)]):
            w.hide()
            with patch.object(w.sources, "add_folders") as add:
                process = subprocess.Popen(
                    [sys.executable, "-m", "footagefinder", "--no-profile", *folders],
                    env={**os.environ, "USERPROFILE": str(root), "HOME": str(root)},
                )
                self.addCleanup(process.wait)
                self.addCleanup(process.terminate)
                deadline = monotonic() + 10
                while w.isHidden() and monotonic() < deadline:
                    QTest.qWait(20)
                self.assertTrue(w.isVisible())
                self.assertEqual(process.wait(timeout=5), 0)
                if folders:
                    add.assert_called_once_with(folders)
                else:
                    add.assert_not_called()

        primary.close()
        primary.lock.unlock()
        self.assertTrue(second.lock.tryLock(0))
        second.lock.unlock()

    @patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True)
    @patch.object(QApplication, "quit")
    def test_tray_restore_and_quit(self, quit_app, available):
        w = self.tray_window(Path(self.enterContext(TemporaryDirectory())))
        show = self.enterContext(patch.object(w.tray, "show"))
        hide = self.enterContext(patch.object(w.tray, "hide"))
        restore, quit_action = w.tray.contextMenu().actions()

        def minimize():
            w.showMinimized()
            self.app.sendPostedEvents(w, QEvent.Type.MetaCall)
            self.assertTrue(w.isHidden())

        w.showMaximized()
        minimize()
        show.assert_called_once()
        self.assertFalse(w.stop.is_set())
        w.tray.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)
        self.assertTrue(w.isVisible() and w.isMaximized())
        self.assertFalse(w.isMinimized())
        hide.assert_called_once()
        w.showNormal()
        minimize()
        restore.trigger()
        self.assertTrue(w.isVisible())
        self.assertFalse(w.isMinimized() or w.isMaximized())
        minimize()
        with patch.object(w, "packing", True):
            quit_action.trigger()
        quit_app.assert_not_called()
        self.assertEqual(hide.call_count, 2)
        quit_action.trigger()
        quit_app.assert_called_once()
        self.assertEqual(hide.call_count, 3)
        self.assertTrue(w.settings.contains("geometry"))
        self.assertFalse(any(thread.isRunning() for thread in w.threads))

    @patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True)
    def test_minimize_to_tray_preference(self, available):
        root = Path(self.enterContext(TemporaryDirectory()))
        w = self.tray_window(root)
        view = next(a.menu() for a in w.menuBar().actions() if a.text() == "&View")
        action = next(a for a in view.actions() if a.text() == "Minimize to Tray")
        self.assertTrue(action.isCheckable() and action.isChecked())
        action.trigger()
        w.showMinimized()
        self.app.sendPostedEvents(w, QEvent.Type.MetaCall)
        self.assertTrue(w.isVisible() and w.isMinimized())
        self.assertFalse(w.tray.isVisible())
        w.close()

        reopened = self.tray_window(root)
        self.assertFalse(reopened.tray_action.isChecked())
        reopened.tray_action.trigger()
        reopened.close()
        self.assertTrue(self.tray_window(root).tray_action.isChecked())

    @patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=False)
    def test_minimize_without_tray_and_close_before_hide(self, available):
        w = self.tray_window(Path(self.enterContext(TemporaryDirectory())))
        show = self.enterContext(patch.object(w.tray, "show"))
        w.showMinimized()
        self.app.sendPostedEvents(w, QEvent.Type.MetaCall)
        self.assertTrue(w.isVisible() and w.isMinimized())
        available.return_value = True
        w.showNormal()
        w.showMinimized()
        w.close()
        self.app.sendPostedEvents(w, QEvent.Type.MetaCall)
        show.assert_not_called()

    def wait_for(self, condition, *, timeout=15, update_display=True):
        deadline = monotonic() + timeout
        requested = set()
        while not condition():
            self.app.processEvents()
            # Drive the manual display action in workflows that inspect the refreshed grid.
            if update_display:
                for window in self.app.topLevelWidgets():
                    if (isinstance(window, Window) and not window.closing_work.is_set()
                            and (window.pending_display_data or window.scanning and window.ready and window not in requested)):
                        window.update_display.click()
                        requested.add(window)
            self.assertLess(monotonic(), deadline)
            QTest.qWait(5)

    def test_no_profile(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        config = root / "profile"
        with patch("footagefinder.window.QSettings") as settings:
            empty = Window([], data=root, config=config, no_profile=True)
            self.assertEqual(empty.sources.folders(), [])
            empty.close()
            self.assertFalse(config.exists())
            config.mkdir()
            existing = config / "settings.ini"
            existing.write_text("[General]\nframesPerVideo=7\n", encoding="utf8")
            source = root / "photos"
            source.mkdir()
            Image.new("RGB", (96, 96), "blue").save(source / "blue.png")
            shutil.copyfile(DATA / OBJECT_MODEL, root / OBJECT_MODEL)
            window = Window([str(source)], data=root, config=config, no_profile=True)
            self.addCleanup(window.close)
            window.sources.refresh_media.click()
            self.wait_for(lambda: len(window.grid.cards.items) == 1)
            self.assertEqual(window.frame_analysis.frame_count.value(), 1)
            self.assertEqual(window.sources.folders(), [str(source)])
            window.frame_analysis.frame_count.setValue(3)
            dialog = ThemeDialog(window.themes, window.settings, window)
            dialog.apply_theme()
            with patch(
                "footagefinder.labels.QInputDialog.getText", return_value=("Demo", True)
            ):
                window.groups.rename("1", {"aliases": {}, "title": "Cluster 1"})
            self.assertEqual(window.groups.names, {"1": "Demo"})
            window.close()
            settings.assert_not_called()
            self.assertEqual(
                existing.read_text(encoding="utf8"), "[General]\nframesPerVideo=7\n"
            )
            self.assertFalse((root / "library.sqlite3").exists())

    def test_application_settings_save_and_cancel(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("footagefinder.cache.user_cache_path", return_value=root))
        w = self.tray_window(root)
        menu = next(action.menu() for action in w.menuBar().actions() if action.text() == "&File")
        action = next(item for item in menu.actions() if item.text() == "Application Settings…")
        w.settings.setValue(DECISION, COPY)
        action.trigger()
        dialog = self.app.activeModalWidget()
        self.assertIsInstance(dialog, ApplicationSettings)
        dialog.reset_drag.click()
        self.assertFalse(w.settings.contains(DECISION))
        w.grid_limit.setValue(192)
        dialog.frames.setValue(7)
        dialog.quality.setCurrentText("Medium")
        dialog.accept()
        self.assertEqual(w.frame_analysis.frame_count.value(), 7)
        self.assertEqual(w.frame_analysis.frame_quality.currentText(), "Medium")
        action.trigger()
        dialog = self.app.activeModalWidget()
        dialog.frames.setValue(3)
        dialog.quality.setCurrentText("Low")
        dialog.reject()
        self.assertEqual(w.frame_analysis.frame_count.value(), 7)
        self.assertEqual(w.frame_analysis.frame_quality.currentText(), "Medium")
        w.close()
        reopened = self.tray_window(root)
        self.assertEqual(reopened.grid.cards.display_limit, 192)
        self.assertEqual(reopened.frame_analysis.frame_count.value(), 7)
        self.assertEqual(reopened.frame_analysis.frame_quality.currentText(), "Medium")

    def test_scan_and_display_percentages(self):
        from PySide6.QtWidgets import QStyleOptionViewItem
        source = self.sample_library()
        w = self.open_window([str(source)],refresh=False)
        panel = w.sources
        row = next(panel.source_items())
        def painted(column):
            delegate = panel.roots.itemDelegateForColumn(column)
            option = QStyleOptionViewItem()
            delegate.initStyleOption(option,panel.roots.indexFromItem(row,column))
            return option.text
        panel.update_disk_counts({source:True},{source:1000})
        panel.set_totals({source:800})
        panel.set_counts(panel.RESULTS,{source:200})
        self.assertEqual((painted(panel.TOTAL),painted(panel.RESULTS)),("80%","20%"))
        self.assertEqual(row.text(panel.DISK),"1000")
        panel.update_disk_counts({source:True},{source:2000})
        self.assertEqual((painted(panel.TOTAL),painted(panel.RESULTS)),("40%","10%"))
        dialog = ApplicationSettings(w)
        dialog.scan_display.setCurrentText("Counts")
        dialog.accept()
        self.assertEqual((painted(panel.TOTAL),painted(panel.RESULTS)),("800","200"))
        w.close()
        reopened = self.open_window([],refresh=False)
        self.assertFalse(reopened.sources.roots.percentage)

    def test_settings_apply_power_policy_during_refresh(self):
        self.use_local_tasks()
        source = self.sample_library()
        w = self.open_window([str(source)],refresh=False)
        def startup(window):
            return [line for line in window.activity.output.toPlainText().splitlines()
                    if "Process execution-speed throttling" in line]
        self.assertEqual(len(startup(w)),1)
        self.assertIn("True. Process execution-speed throttling: disabled",startup(w)[0])
        started, release = Event(), Event()
        original = ScanTasks.discover
        def discover(tasks,roots,threads,persistent):
            started.set()
            release.wait(15)
            return original(tasks,roots,threads,persistent)
        with patch.object(ScanTasks,"discover",discover):
            w.load_media()
            self.wait_for(started.is_set)
            job = w.scan_job
            self.assertFalse(w.database_action.isEnabled())
            w.settings_action.trigger()
            dialog = self.app.activeModalWidget()
            self.assertTrue(dialog.power_saving.isChecked())
            dialog.power_saving.setChecked(False)
            dialog.accept()
            self.assertIs(w.scan_job,job)
            self.assertTrue(w.scanning)
            release.set()
            self.wait_for(lambda: not w.scanning)
        w.close()
        w = self.open_window([],refresh=False)
        self.assertEqual(len(startup(w)),1)
        self.assertIn("False. Process execution-speed throttling: system managed", startup(w)[0])
        w.settings_action.trigger()
        dialog = self.app.activeModalWidget()
        self.assertFalse(dialog.power_saving.isChecked())
        dialog.power_saving.setChecked(True)
        dialog.accept()
        w.close()
        w = self.open_window([],refresh=False)
        self.assertIn("True. Process execution-speed throttling: disabled",startup(w)[0])

    def test_drag_and_remove_selection_members(self):
        source = self.sample_library()
        w = self.open_window([str(source)],refresh=False)
        tabs = w.media_tabs
        bar = tabs.tabBar()
        paths = [item["path"] for item in w.grid.cards.items]
        self.assertGreater(w.pager.mapToGlobal(QPoint()).y(),w.grid.viewport().mapToGlobal(QPoint()).y())
        def drop(paths, index=None, cancel=False):
            grid = w.active_grid()
            grid.drag_paths = tuple(map(Path,paths))
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(path) for path in paths])
            args = (Qt.CopyAction | Qt.MoveAction,mime,Qt.LeftButton,Qt.NoModifier)
            enter = QDragEnterEvent(QPointF(bar.tabRect(0).center()),*args)
            QApplication.sendEvent(bar,enter)
            self.assertTrue(enter.isAccepted())
            self.assertEqual(tabs.tabText(tabs.count()-1),"+ New selection")
            target = tabs.count()-1 if index is None else index
            point = bar.tabRect(target).center()
            move = QDragMoveEvent(QPointF(point),*args)
            QApplication.sendEvent(bar,move)
            self.assertEqual(bar.highlight,target)
            if cancel:
                from PySide6.QtGui import QDragLeaveEvent
                QApplication.sendEvent(bar,QDragLeaveEvent())
            else:
                event = QDropEvent(QPointF(point),*args)
                QApplication.sendEvent(bar,event)
                self.assertTrue(event.isAccepted())
            grid.drag_paths = ()
            self.assertIsNone(bar.placeholder)
        drop(paths,cancel=True)
        self.assertEqual(tabs.count(),1)
        drop(paths)
        first = w.active_grid()
        self.assertEqual(first.paths,paths)
        self.assertGreater(first.pager.mapToGlobal(QPoint()).y(),first.viewport().mapToGlobal(QPoint()).y())
        drop(paths[:1])
        second = w.active_grid()
        tabs.setCurrentWidget(first)
        drop(paths,index=2)
        self.assertIs(w.active_grid(),second)
        self.assertEqual(second.paths,paths)
        tabs.setCurrentWidget(first)
        def remove(rows):
            first.clearSelection()
            for row in rows:
                first.selectionModel().select(first.cards.index(row),QItemSelectionModel.Select)
            w.media_menu(first.visualRect(first.cards.index(rows[0])).center())
            menu = self.app.activePopupWidget()
            next(action for action in menu.actions() if action.text() == "Remove from this tab").trigger()
            menu.close()
        remove([1])
        self.assertEqual(first.paths,[paths[0],paths[2]])
        remove([0,1])
        self.assertFalse(first.paths)
        w.close()
        w = self.open_window([],refresh=False)
        self.wait_for(lambda: w.media_tabs.widget(2).cards.rowCount() == 3)
        self.assertEqual(w.media_tabs.widget(1).paths,[])
        self.assertEqual(w.media_tabs.widget(2).paths,paths)
        self.assertEqual(w.grid.cards.rowCount(),3)
        self.assertTrue(all(Path(path).is_file() for path in paths))

    def test_frame_analysis_and_media_library_layout(self):
        self.use_local_tasks()
        source = self.sample_library()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        dock = w.frame_analysis
        self.assertTrue(dock.isVisible())
        self.assertEqual(w.dockWidgetArea(dock), Qt.LeftDockWidgetArea)
        self.assertGreater(dock.geometry().top(), w.sources.geometry().bottom())
        self.assertTrue(dock.isAncestorOf(dock.frame_count))
        self.assertIs(w.split.widget(0), w.media_tabs)
        self.assertEqual(w.media_tabs.tabText(0), "Media Library")
        self.assertTrue(w.media_tabs.tabBar().isVisible())
        self.assertFalse(w.media_tabs.tabsClosable())
        library = w.media_tabs.widget(0)
        for control in (w.grid, w.search, w.sort, w.subdirs, w.count, w.details):
            self.assertTrue(library.isAncestorOf(control))
        self.assertFalse(library.isAncestorOf(w.tabs))
        w.grid.setCurrentIndex(w.grid.cards.index(1))
        selected = w.grid.selectedIndexes()
        path = w.grid.current()["path"]
        scans = QSignalSpy(w.scanRequested)
        w.open_selection.click()
        self.assertEqual(w.media_tabs.currentIndex(), 1)
        w.media_tabs.setCurrentIndex(0)
        self.assertEqual(w.grid.selectedIndexes(), selected)
        self.assertEqual(w.grid.current()["path"], path)
        self.assertEqual(w.details.text(), Path(path).name)
        self.assertEqual(w.details.toolTip(), path)
        self.assertEqual(scans.count(), 0)
        dock.frame_count.setValue(2)
        dock.frame_quality.setCurrentText("Low")
        dock.toggleViewAction().trigger()
        w.sources.refresh_media.click()
        request = scans.at(0)[0]
        self.assertEqual((request.frame_count, request.frame_quality), (2, "Low"))
        self.wait_for(lambda: not w.scanning)
        w.close()
        reopened = self.open_window([], refresh=False)
        self.assertTrue(reopened.frame_analysis.isHidden())
        self.assertEqual(reopened.frame_analysis.frame_count.value(), 2)
        self.assertEqual(reopened.frame_analysis.frame_quality.currentText(), "Low")

        # Save the layout as an older profile would, without a Frame Analysis entry.
        reopened.frame_analysis.setObjectName("UnrelatedLegacyDock")
        reopened.addDockWidget(Qt.RightDockWidgetArea, reopened.sources)
        reopened.close()
        migrated = self.open_window([], refresh=False)
        self.assertEqual(migrated.dockWidgetArea(migrated.sources), Qt.RightDockWidgetArea)
        self.assertTrue(migrated.frame_analysis.isVisible())
        self.assertEqual(migrated.frame_analysis.frame_count.value(), 2)

    def test_manage_database_clear_isolated_caches(self):
        self.use_local_tasks()
        source = self.sample_library()
        photo = source / "1.jpg"
        original = photo.read_bytes()
        root = self.config / "cache"
        folder = root / "update-abcdefgh"
        folder.mkdir(parents=True)
        installer = folder / "FootageFinder-Windows-x64-Setup-0.31.0.exe"
        installer.write_bytes(b"x" * 2048)
        other = folder / "personal.png"
        other.write_bytes(original)
        self.enterContext(patch("footagefinder.cache.user_cache_path", return_value=root))
        c = Catalog(self.config)
        with c.db:
            c.db.execute("INSERT INTO objects VALUES(1,0,'Tree',0.9,NULL,?)", (OBJECT_MODEL,))
            c.db.execute("INSERT INTO pose_frames VALUES(1,'pose',0,'[]')")
        c.db.close()
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and "Tree" in w.labels.index)
        w.settings.setValue("test/preserved", "yes")
        help_menu = next(action.menu() for action in w.menuBar().actions() if action.text() == "&Help")
        self.assertEqual(help_menu.actions()[-1].text(), "Manage Database…")
        help_menu.actions()[-1].trigger()
        dialog = self.app.activeModalWidget()
        self.wait_for(lambda: not dialog.status.text())
        labels = "Label and segment detections"
        poses = "Pose detections"
        before = dialog.sizes[poses].text()
        self.assertTrue(dialog.clear_buttons[poses].isEnabled())
        self.assertTrue(dialog.clear_buttons[labels].isEnabled())
        self.assertEqual(set(dialog.sizes), {*TABLES, UPDATES})
        self.assertEqual(dialog.sizes[UPDATES].toolTip(), "2,048 bytes")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            dialog.clear_buttons[labels].click()
            self.assertTrue(dialog.clear_buttons[labels].isEnabled())
            self.assertIn("Tree", w.labels.index)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            dialog.clear_buttons[labels].click()
            self.wait_for(lambda: not dialog.busy and "Tree" not in w.labels.index)
            self.assertEqual(dialog.sizes[labels].toolTip(), "0 bytes")
            self.assertFalse(dialog.clear_buttons[labels].isEnabled())
            self.assertEqual(dialog.sizes[poses].text(), before)
            self.assertTrue(installer.exists())
            dialog.clear_buttons[UPDATES].click()
            self.wait_for(lambda: not dialog.busy)
            self.assertFalse(installer.exists())
            self.assertEqual(other.read_bytes(), original)
            self.assertEqual(dialog.sizes[UPDATES].toolTip(), "0 bytes")
        self.assertTrue(dialog.isVisible())
        dialog.reject()
        self.assertEqual(w.settings.value("test/preserved"), "yes")
        self.assertEqual(photo.read_bytes(), original)
        w.close()
        c = Catalog(self.config)
        self.addCleanup(c.db.close)
        for table in ("object_runs", "objects"):
            self.assertEqual(c.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual(c.db.execute("SELECT people FROM pose_frames").fetchone()[0], "[]")
        self.assertEqual(c.db.execute("SELECT count(*) FROM files").fetchone()[0], 3)

    def test_manage_database_maintenance_on_populated_catalog(self):
        source = self.sample_library()
        self.enterContext(patch("footagefinder.cache.user_cache_path", return_value=self.config))
        photo = source / "1.jpg"
        original = photo.read_bytes()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        w.database_action.trigger()
        dialog = self.app.activeModalWidget()
        self.wait_for(lambda: not dialog.busy)
        path = self.config / "library.sqlite3"
        self.assertEqual(Path(dialog.path.text()), path)
        c = Catalog(self.config)
        self.addCleanup(c.db.close)
        db = c.db
        media = db.execute("SELECT id FROM media LIMIT 1").fetchone()[0]
        with db:
            db.execute("INSERT INTO people(id,name) VALUES(99,'Keep')")
            db.execute("INSERT INTO faces(media,seconds,person) VALUES(?,0,99)", (media,))
            db.execute("INSERT INTO pose_frames VALUES(?,'pose',0,'[]')", (media,))
            db.execute("CREATE TABLE compact_fixture (payload BLOB)")
            db.execute("INSERT INTO compact_fixture VALUES(zeroblob(1048576))")
            db.execute("DROP TABLE compact_fixture")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        initial_size = path.stat().st_size
        dialog.refresh.click()
        self.wait_for(lambda: not dialog.busy)
        self.assertNotEqual(dialog.measurements[2].toolTip(), "0 bytes")
        self.assertFalse(dialog.clear_buttons["Face detections"].isEnabled())
        for action, expected in (("Check Integrity", "ok"), ("Optimize", "Optimize completed"),
                                 ("Compact", "Compact completed")):
            dialog.actions[action].click()
            self.assertFalse(any(button.isEnabled() for button in dialog.actions.values()))
            self.assertFalse(dialog.refresh.isEnabled())
            self.wait_for(lambda: not dialog.busy)
            self.assertEqual(dialog.status.text(), expected)
        self.assertLess(path.stat().st_size, initial_size)
        self.assertEqual(dialog.measurements[2].toolTip(), "0 bytes")
        self.assertEqual(dialog.measurements[0].toolTip(), f"{path.stat().st_size:,} bytes")
        dialog.reject()
        w.database_action.trigger()
        reopened = self.app.activeModalWidget()
        self.wait_for(lambda: not reopened.busy)
        self.assertEqual(reopened.measurements[2].toolTip(), "0 bytes")
        self.assertEqual(db.execute("SELECT count(*) FROM files").fetchone()[0], 3)
        self.assertEqual(db.execute("SELECT name FROM people JOIN faces ON people.id=faces.person").fetchone()[0], "Keep")
        self.assertEqual(db.execute("SELECT people FROM pose_frames").fetchone()[0], "[]")
        self.assertEqual(photo.read_bytes(), original)
        reopened.reject()

    def test_cache_protects_names_and_rebuilds_video(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("footagefinder.cache.user_cache_path", return_value=root))
        source = root / "media"
        source.mkdir()
        write_clip(source / "clip.mp4")
        c = Catalog(root)
        self.addCleanup(c.db.close)
        c.processors = set()
        c.scan([source], lambda *_: None, Event())
        db = c.db
        media, seconds = db.execute("SELECT media, seconds FROM video_samples").fetchone()
        with db:
            db.execute("INSERT INTO people(id,name) VALUES(1,'Keep')")
            db.execute("INSERT INTO faces(media,seconds,person) VALUES(?,?,1)", (media, seconds))
            db.execute("INSERT INTO faces(media,seconds) VALUES(?,100)", (media,))
            db.executemany("INSERT INTO face_runs VALUES(?,?,0.5)", [(media, seconds), (media, 100)])
        self.assertTrue(has_unnamed_runs(c))
        clear_cache(c, "Face detections")
        self.assertFalse(has_unnamed_runs(c))
        self.assertEqual([tuple(row) for row in db.execute("SELECT person,seconds FROM faces")],
                         [(1, seconds)])
        self.assertEqual([row[0] for row in db.execute("SELECT seconds FROM face_runs")], [seconds])
        sizes = cache_sizes(c)
        self.assertGreater(sizes["Video analysis frames"], 0)
        clear_cache(c, "Video analysis frames")
        remaining = cache_sizes(c)
        self.assertEqual(remaining["Video analysis frames"], 0)
        self.assertEqual(remaining["Video keyframe positions"], sizes["Video keyframe positions"])
        self.assertEqual(remaining["Face detections"], sizes["Face detections"])
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        c.scan([source], lambda *_: None, Event())
        self.assertGreater(cache_sizes(c)["Video analysis frames"], 0)
        self.assertEqual(db.execute("SELECT name FROM people").fetchone()[0], "Keep")

    def test_updates_from_help(self):
        w = Window([], no_profile=True)
        self.addCleanup(w.close)
        menu = next(a.menu() for a in w.menuBar().actions() if a.text() == "&Help")
        action = next(a for a in menu.actions() if a.text() == "Check for updates…")
        with patch("footagefinder.updates.latest_release", return_value={"tag_name": "v0.0.0"}) as latest:
            action.trigger()
            dialog = w.update_dialog
            self.assertTrue(dialog.isVisible())
            self.assertFalse(dialog.check_button.isEnabled())
            self.assertEqual(dialog.progress.maximum(), 0)
            self.assertIn(dialog.job, w.activity.active)
            action.trigger()
            self.assertIs(w.update_dialog, dialog)
            self.wait_for(lambda: dialog.future is None)
            self.assertTrue(dialog.check_button.isEnabled())
            self.assertEqual(dialog.status.text(), "FootageFinder is up to date.")
            action.trigger()
            self.assertIsNone(dialog.future)
            latest.assert_called_once_with()
            dialog.check_button.click()
            self.wait_for(lambda: dialog.future is None)
            self.assertEqual(latest.call_count, 2)
            dialog.reject()
            self.assertIsNone(w.update_dialog)
            action.trigger()
            self.assertIsNot(w.update_dialog, dialog)
            self.wait_for(lambda: w.update_dialog.future is None)
            self.assertEqual(latest.call_count, 3)

    def test_install_gpu_from_help(self):
        w = Window([], no_profile=True)
        self.addCleanup(w.close)
        menu = next(a.menu() for a in w.menuBar().actions() if a.text() == "&Help")
        action = next(a for a in menu.actions() if a.text() == "Install GPU support…")
        action.trigger()
        dialog = w.findChild(GpuDialog)
        self.assertEqual(
            [dialog.backend.itemData(i) for i in range(dialog.backend.count())],
            ["cpu", "cu118", "cu126", "cu128", "cu130"],
        )
        self.assertEqual(dialog.backend.currentData(), "cu130")
        dialog.backend.setCurrentIndex(2)
        queue = Job("Background work", background=True)
        w.activity.begin(queue)
        w.activity.update_task(queue, 3, 7)
        with (
            patch("footagefinder.gpu.winreg") as registry,
            patch("footagefinder.gpu.subprocess.Popen") as popen,
        ):
            registry.QueryValueEx.return_value = (r"C:\FootageFinder", 1)
            process = popen.return_value.__enter__.return_value
            process.stdout = [
                "@step 1 Preparing runtime\n", "Progress 2500000000 of 5000000000\n",
                "@step 2 Installing runtime\n", "@activity 4 0:12\n",
            ]
            process.wait.return_value = 0
            values = QSignalSpy(dialog.progress.valueChanged)
            seen = []
            update = w.activity.update_task

            def record(job, done, total):
                update(job, done, total)
                seen.append((job.task.stage, done, total, w.activity.controls[1].job))

            with patch.object(w.activity, "update_task", record):
                dialog.install.click()
                dialog.install.click()
                self.assertFalse(dialog.install.isEnabled())
                self.assertIn("GPU setup", w.activity.labels[0].text())
                self.assertIsNone(w.activity.controls[0].job)
                self.wait_for(dialog.close_button.isEnabled)
            self.assertIn(("Preparing runtime", 50, 100, queue), seen)
            self.assertIn(("Installing runtime", 0, 0, queue), seen)
            self.assertEqual(list(w.activity.active), [queue])
            self.assertEqual(w.activity.bar.value(), 3)
            self.assertIs(w.activity.controls[0].job, queue)
            w.activity.finish(queue)
            popen.assert_called_once()
            self.assertIn([50], [values.at(i) for i in range(values.count())])
            self.assertEqual(dialog.progress.value(), 100)
            self.assertIn("Restart FootageFinder", dialog.status.text())
            self.assertEqual(popen.call_args.args[0][-2:], ["cu126", "--model-only"])
            self.assertEqual(registry.SetValueEx.call_args.args[-1], "cu126")
        dialog.close()

    def test_install_explorer_from_help(self):
        w = Window([], no_profile=True)
        self.addCleanup(w.close)
        menu = next(a.menu() for a in w.menuBar().actions() if a.text() == "&Help")
        action = next(a for a in menu.actions() if a.text() == "Install in File Explorer")
        with (
            patch("footagefinder.window.explorer.install", return_value={"Drive": "test-command"}) as install,
            patch.object(QMessageBox, "question", side_effect=[QMessageBox.No, QMessageBox.Yes]),
            patch.object(QMessageBox, "information") as confirmation,
        ):
            action.trigger()
            install.assert_not_called()
            action.trigger()
            install.assert_called_once_with()
            confirmation.assert_called_once()
            self.assertIn("Open in FootageFinder", "\n".join(w.activity.diagnostics))
            self.assertIn("registered key=Drive", "\n".join(w.activity.diagnostics))

    def test_overlay_filters(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "media"
        source.mkdir()
        packs = self.config
        sticker = write_pack(packs / "Twemoji.zip", "Twemoji")
        write_pack(packs / "Google-Noto.zip", "Google-Noto", "gold")
        photo = Image.new("RGB", (240, 180), "#47708b")
        photo.save(source / "plain.png")
        photo.paste(sticker, (7, 89), sticker)
        photo.save(source / "photo.png")
        write_clip(source / "clip.mp4", sticker.resize((42, 42)))
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        panel = w.overlays
        w.tabs.setCurrentWidget(panel)
        panel.import_packs([packs / "Twemoji.zip", packs / "Google-Noto.zip"])
        panel.search.setText("TEARS OF JOY")
        self.assertIn("1f602", panel.model.keys)
        panel.toggle("1f602", False)
        self.assertEqual(len(panel.templates()), 2)
        # Let the initial inclusion query finish before detection publishes matches.
        self.wait_for(lambda: w.grid.cards.rowCount() == 0)
        panel.run_all.click()
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 2)
        self.assertEqual({Path(i["path"]).name for i in w.grid.cards.items}, {"photo.png", "clip.mp4"})
        self.assertEqual(panel.counts["1f602"], 2)
        video = next(i for i, item in enumerate(w.grid.cards.items) if item["kind"] == "Video")
        w.grid.setCurrentIndex(w.grid.cards.index(video))
        table = w.preview.table
        (cell,) = table.findItems("Overlay", Qt.MatchExactly)
        value = table.item(cell.row(), 1)
        self.assertIn("Included · face with tears of joy", value.text())
        self.assertIn(" at ", value.text())
        panel.sensitivity.setValue(0)
        self.wait_for(lambda: w.grid.cards.rowCount() == 0)
        panel.sensitivity.setValue(35)
        self.wait_for(lambda: w.grid.cards.rowCount() == 2)
        panel.run_all.click()
        self.wait_for(lambda: not w.scanning)
        self.assertEqual(w.scan_counts, (3, 3, 0))
        panel.toggle("1f602", True)
        self.wait_for(lambda: w.grid.cards.rowCount() == 1)
        self.assertEqual(Path(w.grid.cards.items[0]["path"]).name, "plain.png")
        panel.clear.click()
        self.wait_for(lambda: w.grid.cards.rowCount() == 3)
        panel.sensitivity.setValue(36)
        panel.toggle("1f602", False)
        self.wait_for(lambda: w.grid.cards.rowCount() == 2)
        w.close()
        restored = self.open_window([])
        self.addCleanup(restored.close)
        self.wait_for(lambda: restored.grid.cards.rowCount() == 2)
        self.assertEqual(restored.overlays.sensitivity.value(), 36)
        self.assertEqual(restored.overlays.search.text(), "TEARS OF JOY")
        self.assertEqual(restored.overlays.included, {"1f602"})
        self.assertEqual(len(restored.overlays.templates()), 2)
        panel = restored.overlays
        with patch("footagefinder.overlay_panel.QInputDialog.getItem", return_value=("Twemoji", True)):
            panel.remove_pack_button.click()
        self.assertEqual(len(panel.templates()), 1)
        self.assertIn("1f602", panel.included)
        self.assertEqual(panel.search.text(), "TEARS OF JOY")
        self.assertEqual(len(list(panel.folder.glob("*.zip"))), 1)
        panel.clear_packs_button.click()
        self.wait_for(lambda: restored.grid.cards.rowCount() == 3)
        self.assertFalse(panel.model.keys or panel.included or panel.excluded or panel.templates())
        self.assertFalse(panel.run_all.isEnabled() or panel.clear_packs_button.isEnabled())
        self.assertEqual(list(panel.folder.glob("*.zip")), [])
        restored.close()
        reopened = self.open_window([])
        self.assertFalse(reopened.overlays.packs or reopened.overlays.included)
        reopened.overlays.import_packs([packs / "Twemoji.zip"])
        self.assertIn("1f602", reopened.overlays.model.keys)
        self.assertTrue(reopened.overlays.clear_packs_button.isEnabled())

    def test_audio_labels_and_filters(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "media"
        source.mkdir()
        write_clip(source / "clip.mp4")
        Image.new("RGB", (96, 96), "blue").save(source / "still.png")
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 2)
        panel = w.audio
        w.tabs.setCurrentWidget(panel)
        self.assertEqual(w.tabs.tabText(w.tabs.currentIndex()), "Audio")

        panel.toggle("Talking", False)

        def change_labels():
            dialog = self.app.activeModalWidget()
            dialog.table.item(0, 0).setText("Speech")
            dialog.table.removeRow(3)
            dialog.add_label()
            dialog.table.setFocus()
            dialog.table.item(3, 0).setText("Traffic")
            dialog.table.item(3, 1).setText("cars driving past")
            dialog.save.click()

        QTimer.singleShot(0, change_labels)
        panel.manage.click()
        self.assertEqual(panel.included, {"Speech"})
        panel.clear_filters()
        self.assertEqual(panel.labels["Traffic"], "cars driving past")
        self.assertNotIn("Applause", panel.labels)
        scores = dict.fromkeys(panel.labels.values(), 0.01)
        scores[panel.labels["Speech"]] = 0.85
        with patch.object(ScanTasks, "audio", return_value=scores) as classify:
            panel.run_all.click()
            self.wait_for(lambda: not w.scanning and panel.index["Speech"] == 1)
            classify.assert_called_once_with(source / "clip.mp4", tuple(sorted(scores)))
            panel.run_all.click()
            self.wait_for(lambda: not w.scanning)
            classify.assert_called_once()
        panel.toggle("Speech", False)
        self.wait_for(lambda: w.grid.cards.rowCount() == 1)
        self.assertEqual(w.grid.cards.items[0]["title"], "clip.mp4")
        panel.threshold.setValue(0.9)
        self.wait_for(lambda: w.grid.cards.rowCount() == 0)
        panel.threshold.setValue(0.5)
        panel.toggle("Speech", True)
        self.wait_for(lambda: w.grid.cards.rowCount() == 1 and
                      w.grid.cards.items[0]["title"] == "still.png")
        w.close()
        restored = self.open_window([])
        self.addCleanup(restored.close)
        self.assertEqual(restored.audio.labels, panel.labels)
        self.assertEqual(restored.audio.excluded, {"Speech"})

    def test_duration_filters_and_grid_footer(self):
        from footagefinder.file_scope import BrowseQuery

        root = self.sample_library()
        catalog = Catalog(self.config)
        self.addCleanup(catalog.db.close)
        long_name = "long-file-name-" * 9 + ".mp4"
        with catalog.db:
            for media, seconds in enumerate((29.9, 30, 120, 120.1, None), 4):
                catalog.db.execute("""INSERT INTO media(id,kind,width,height,duration,thumb,features,palette)
                    SELECT ?, 'Video',width,height,?,thumb,features,palette FROM media WHERE id=1""",
                    (media, seconds))
                path = root / (long_name if media == 5 else f"{media}.mp4")
                catalog.db.execute("INSERT INTO files VALUES(?,1,1,?)", (str(path), media))
        w = self.open_window([str(root)], refresh=False)
        scan = QSignalSpy(w.scanRequested)
        def check(minimum, maximum, ids):
            w.min_duration.setText(minimum)
            w.max_duration.setText(maximum)
            self.wait_for(lambda: {row["media"] for row in w.grid.cards.items} == set(ids))
            query = BrowseQuery.from_filters({root: True}, w.last_query)
            self.assertEqual(query.count(catalog.db), len(ids))
            pages = [name for offset in range(len(ids)) for name in query.page(catalog.db, offset + 1, 1)]
            self.assertEqual(set(pages), {row["path"] for row in w.grid.cards.items})
        check("00:00:30", "", [5, 6, 7])
        check("00:00:30", "00:02:00", [5, 6])
        check("", "00:02:00", [4, 5, 6])
        check("", "", range(1, 9))
        for button in (w.clear_all, w.reset):
            check("00:00:30", "00:02:00", [5, 6])
            button.click()
            self.wait_for(lambda: w.grid.cards.rowCount() == 8)
            self.assertFalse(w.min_duration.text() or w.max_duration.text())
        items = list(w.grid.cards.items)
        tab = w.add_selection_tab("Review", [row["path"] for row in items], items)
        for grid in (w.grid, tab):
            if grid is tab:
                w.media_tabs.setCurrentWidget(tab)
            self.app.processEvents()
            before = grid.pager.geometry()
            index = next(i for i, row in enumerate(grid.cards.items) if row["title"] == long_name)
            grid.setCurrentIndex(grid.cards.index(index))
            self.app.processEvents()
            self.assertEqual(grid.filename.text(), long_name)
            self.assertLess(grid.filename.geometry().bottom(), grid.pager.geometry().top())
            self.assertEqual(grid.pager.geometry(), before)
        self.assertEqual(scan.count(), 0)

    def test_grid_max_depth_uses_enabled_sources_without_scanning(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "Projects" / "Shoot"
        day = source / "Day1"
        clips = day / "Clips"
        clips.mkdir(parents=True)
        Image.new("RGB", (80, 72), "red").save(source / "a.jpg")
        Image.new("RGB", (80, 72), "blue").save(day / "b.jpg")
        write_clip(clips / "c.mp4")

        def check_depth(window, depth, expected):
            window.max_depth.setValue(depth)
            self.wait_for(lambda: {i["title"] for i in window.grid.cards.items} == set(expected))
            self.assertEqual(window.count.text(), f"1–{len(expected)} of {len(expected)}" if expected else "0")

        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        self.assertEqual(w.max_depth.value(), -1)
        scans = QSignalSpy(w.scanRequested)
        for depth, count in ((0, 1), (1, 2), (2, 3), (-1, 3)):
            check_depth(w, depth, ["a.jpg", "b.jpg", "c.mp4"][:count])
            self.assertEqual(next(w.sources.source_items()).text(w.sources.RESULTS), str(count))
        for clear in (w.clear_all, w.reset):
            check_depth(w, 0, ["a.jpg"])
            clear.click()
            self.wait_for(lambda: w.grid.cards.rowCount() == 3)
            self.assertEqual(w.max_depth.value(), -1)
        self.assertEqual(scans.count(), 0)
        w.close()
        w = self.open_window([str(source), str(day)])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        check_depth(w, 0, ["a.jpg", "b.jpg"])
        check_depth(w, 1, ["a.jpg", "b.jpg", "c.mp4"])

    def test_nested_source_results_use_media_identity(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        parent = self.config / "library"
        child = parent / "photos"
        child.mkdir(parents=True)
        photo = child / "one.png"
        alias = parent / "copy.png"
        Image.new("RGB", (80, 72), "red").save(photo)
        shutil.copyfile(photo, alias)
        detector = self.enterContext(patch("footagefinder.catalog.Models")).return_value.objects
        detector.return_value = [("Phone", 0.9, None)]
        w = self.open_window([str(parent)])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 2)
        w.scan("Selected", "Detecting", {"objects"}, selected=[str(photo)])
        self.wait_for(lambda: not w.scanning)
        w.labels.toggle("Phone", False)
        self.wait_for(lambda: len(w.grid.cards.items) == 2 and all("Phone" in i["objects"] for i in w.grid.cards.items))
        self.assertEqual(len({i["media"] for i in w.grid.cards.items}), 1)
        for root, count in ((child, 1), (parent, 2)):
            w.close()
            w = self.open_window([str(root)])
            self.wait_for(lambda: not w.scanning)
            w.sources.auto_labels.setChecked(True)
            w.sources.refresh_media.click()
            self.wait_for(lambda: not w.scanning and len(w.grid.cards.items) == count)
            self.assertTrue(all("Phone" in i["objects"] for i in w.grid.cards.items))
            self.assertIn(f"0 updated, {count} reused", w.activity.status.text())
        detector.assert_called_once()

    def test_child_video_scan_reused_under_recursive_parent(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        parent = self.config / "videos"
        child = parent / "clips"
        child.mkdir(parents=True)
        write_clip(child / "clip.mp4")
        sample = self.enterContext(patch.object(ScanTasks, "sample", autospec=True, side_effect=ScanTasks.sample))
        digest = self.enterContext(patch.object(ScanTasks, "digest", autospec=True, side_effect=ScanTasks.digest))
        detector = self.enterContext(patch("footagefinder.catalog.Models")).return_value.objects
        detector.return_value = [("Phone", 0.9, None)]
        w = self.open_window([str(child)])
        self.wait_for(lambda: not w.scanning)
        w.sources.auto_labels.click()
        w.sources.refresh_media.click()
        self.wait_for(lambda: not w.scanning and "Phone" in w.labels.index)
        media = w.grid.cards.items[0]["media"]
        w.close()
        w = self.open_window([str(parent)])
        self.wait_for(lambda: not w.scanning)
        self.assertEqual(w.grid.cards.items[0]["media"], media)
        self.assertEqual(w.labels.caption("Phone"), "Phone (1)")
        self.assertIn("0 updated, 1 reused", w.activity.status.text())
        w.sources.add_folders([str(child)])
        self.wait_for(lambda: not w.scanning)
        self.assertEqual(len(w.grid.cards.items), 1)
        sample.assert_called_once()
        digest.assert_called_once()
        detector.assert_called_once()

    def test_grid_tracks_source_folders(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "media"
        nested = source / "nested"
        sibling = self.config / "media-old"
        nested.mkdir(parents=True)
        sibling.mkdir()
        for folder, color in ((source, "red"), (nested, "blue"), (sibling, "green")):
            Image.new("RGB", (96, 96), color).save(folder / f"{color}.png")

        w = self.open_window([str(source), str(sibling)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        old_stop, old_query, old_items = w.stop, w.last_query, w.grid.cards.items

        def titles():
            return {item["title"] for item in w.grid.cards.items}

        def add(folder):
            with patch(
                "footagefinder.sources.QFileDialog.getExistingDirectory",
                return_value=str(folder),
            ):
                w.add_source.trigger()

        add(nested)
        w.sources.roots.setCurrentItem(w.sources.roots.topLevelItem(0))
        w.sources.remove_folder()
        self.assertEqual(titles(), {"blue.png", "green.png"})
        w.show_results(old_stop, old_query, old_items, None, None, None, ({}, {}), {}, None, {})
        self.assertEqual(titles(), {"blue.png", "green.png"})
        w.sources.roots.setCurrentItem(w.sources.roots.topLevelItem(0))
        w.sources.remove_folder()
        self.assertEqual(titles(), {"blue.png"})
        w.sources.roots.setCurrentItem(w.sources.roots.topLevelItem(0))
        w.sources.remove_folder()
        self.assertFalse(titles())
        self.wait_for(lambda: not w.scanning and w.active is w.stop)
        add(source)
        self.wait_for(lambda: not w.scanning and titles() == {"red.png"})
        item = w.sources.roots.topLevelItem(0)
        self.assertEqual(item.checkState(0), Qt.Checked)
        self.assertEqual(item.checkState(2), Qt.Unchecked)
        item.setCheckState(2, Qt.Checked)
        self.wait_for(lambda: not w.scanning and titles() == {"red.png", "blue.png"})
        self.assertIn("2 reused", w.activity.status.text())
        item.setCheckState(2, Qt.Unchecked)
        self.wait_for(lambda: not w.scanning and w.active is w.stop and titles() == {"red.png"})
        w.close()

        reopened = self.open_window([])
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.sources.roots.topLevelItem(0).checkState(2), Qt.Unchecked)
        self.assertEqual([i["title"] for i in reopened.grid.cards.items], ["red.png"])

    def test_enabled_sources(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        folders = [self.config / name for name in ("First", "Second")]
        for folder in folders:
            folder.mkdir()
            Image.new("RGB", (96, 96), "blue").save(folder / f"{folder.name}.png")

        paths = list(map(str, folders))
        w = self.open_window(paths)
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 2)
        first = w.sources.roots.topLevelItem(0)
        first.setCheckState(0, Qt.Unchecked)
        self.assertEqual([i["title"] for i in w.grid.cards.items], ["Second.png"])
        self.wait_for(lambda: not w.scanning and w.active is w.stop)
        self.assertEqual(w.scan_roots, {folders[1]: True})
        w.close()

        reopened = self.open_window([])
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.sources.folders(), paths)
        first, second = reopened.sources.source_items()
        self.assertEqual(first.checkState(0), Qt.Unchecked)
        self.assertEqual(first.checkState(2), Qt.Checked)
        second.setCheckState(0, Qt.Unchecked)
        self.assertEqual(reopened.grid.cards.rowCount(), 0)
        first.setCheckState(0, Qt.Checked)
        self.wait_for(lambda: not reopened.scanning and reopened.grid.cards.rowCount() == 1)
        self.assertEqual(reopened.grid.cards.items[0]["title"], "First.png")

        roots = reopened.sources.roots
        changes = QSignalSpy(reopened.sources.changed)
        for name, count in (("Enable All", 2), ("Disable All", 0), ("Enable All", 2)):
            roots.customContextMenuRequested.emit(roots.visualItemRect(first).center())
            menu = self.app.activePopupWidget()
            next(action for action in menu.actions() if action.text() == name).trigger()
            menu.close()
            self.wait_for(lambda: not reopened.scanning and reopened.grid.cards.rowCount() == count)
        self.assertEqual(changes.count(), 3)
        self.assertEqual(reopened.sources.folders(), paths)

    def test_subdir_grid_wraps_and_scrolls(self):
        panel = Subdirs()
        self.addCleanup(panel.close)
        panel.setAttribute(Qt.WA_DontShowOnScreen)
        panel.set_groups({str(i): [Path(f"Folder {i:02}")] for i in range(12)})
        view = panel.list
        for columns, rows, scrolls in ((12, 1, False), (6, 2, False), (4, 3, False),
                                       (3, 3, True), (4, 3, False)):
            panel.resize(columns * panel.cell_width + 2 * view.frameWidth() + 1, panel.height())
            self.app.processEvents()
            view.doItemsLayout()
            self.app.processEvents()
            self.assertEqual(view.viewport().height(), rows * view.gridSize().height())
            self.assertEqual(view.verticalScrollBar().isVisible(), scrolls)
            self.assertEqual(view.horizontalScrollBar().maximum(), 0)
            last = panel.model.index(11)
            view.scrollTo(last)
            self.assertTrue(view.viewport().rect().contains(view.visualRect(last)))

    def test_drop_selection_on_subdir(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        root = self.config / "Media"
        (root / "Final Cuts").mkdir(parents=True)
        paths = [root / f"{i}.png" for i in range(2)]
        for path in paths:
            Image.new("RGB", (96, 96), "blue").save(path)
        w = self.open_window([str(root)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 2)
        next(w.sources.source_items()).setCheckState(3, Qt.Checked)
        self.wait_for(lambda: w.subdirs.model.keys == ["final cuts"])
        w.settings.setValue("actions/pack_folder_name", ["Previous"])
        w.grid.selectAll()
        view = w.subdirs.list
        index = view.model().index(0)
        self.assertEqual(index.data(), "Final Cuts")
        self.assertFalse(index.data(Qt.DecorationRole).isNull())

        class GridEnter(QDragEnterEvent):
            def source(self):
                return w.grid

        data = w.grid.cards.mimeData(w.grid.selectedIndexes())
        point = QPointF(view.visualRect(index).center())
        args = (point, Qt.CopyAction, data, Qt.LeftButton, Qt.NoModifier)
        for event_type in (GridEnter, QDragMoveEvent, QDropEvent):
            event = event_type(*args)
            QApplication.sendEvent(view.viewport(), event)
            self.assertTrue(event.isAccepted())
            self.app.processEvents()
        dialog = self.app.activeModalWidget()
        self.assertIsInstance(dialog, PackToFolderDialog)
        self.assertCountEqual(dialog.paths, paths)
        self.assertEqual(dialog.folder_name.text(), "Final Cuts")
        self.assertIn(str(root / "Final Cuts"), dialog.preview.toPlainText())
        dialog.reject()
        self.assertTrue(all(path.exists() for path in paths))
        self.assertFalse(w.subdirs.included or w.subdirs.excluded)

    def test_subdir_filters(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        a, b = self.config / "First", self.config / "Second"
        for folder, name in ((a / "Rushes", "one"), (b / "rushes" / "Day", "two"),
                             (b / "Other", "three"), (a, "root")):
            folder.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (96, 96), "blue").save(folder / f"{name}.png")
        w = self.open_window([str(a), str(b)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 4)
        first, second = w.sources.source_items()
        panel = w.subdirs
        self.assertTrue(panel.isHidden())
        scan = w.stop
        first.setCheckState(3, Qt.Checked)
        self.wait_for(lambda: panel.model.keys == ["rushes"])
        self.assertIs(w.stop, scan)

        def click(key, modifier=Qt.NoModifier):
            index = panel.model.index(panel.model.keys.index(key))
            point = panel.list.visualRect(index).center()
            QTest.mouseClick(panel.list.viewport(), Qt.LeftButton, modifier, point)

        def expect(*names):
            self.wait_for(lambda: {Path(i["path"]).stem for i in w.grid.cards.items} == set(names))

        click("rushes")
        expect("one")
        second.setCheckState(3, Qt.Checked)
        expect("one", "two")
        self.assertEqual(panel.model.keys, ["other", "rushes"])
        click("other")
        expect("one", "two", "three")
        click("rushes", Qt.ControlModifier)
        expect("three")
        click("other")
        expect("root", "three")
        w.invert_all.click()
        expect("one", "two")
        w.close()
        w = self.open_window([])
        self.addCleanup(w.close)
        panel = w.subdirs
        self.assertEqual(panel.included, {"rushes"})
        expect("one", "two")
        panel.clear.click()
        expect("one", "two", "three", "root")
        first, second = w.sources.source_items()
        second.setCheckState(0, Qt.Unchecked)
        self.wait_for(lambda: panel.model.keys == ["rushes"])
        first.setCheckState(3, Qt.Unchecked)
        self.assertTrue(panel.isHidden())

    def test_unfiltered_source_results(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        root = self.config / "root"
        nested = root / "nested"
        empty = self.config / "empty"
        ten = self.config / "ten"
        for folder, count in ((root, 2), (nested, 3), (empty, 0), (ten, 10)):
            folder.mkdir()
            for i in range(count):
                Image.new("RGB", (64, 64), "red").save(folder / f"{i}.png")
        w = self.open_window(list(map(str, (root, nested, empty, ten))))
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 15)
        panel = w.sources
        tree = panel.roots
        column = panel.RESULTS
        self.assertEqual(tree.headerItem().text(column), "Display")
        self.assertEqual(tree.headerItem().text(panel.TOTAL), "Scan")
        self.assertEqual(tree.headerItem().text(panel.DISK), "Disk")
        self.assertEqual([row.text(panel.DISK) for row in panel.source_items()], ["5", "3", "0", "10"])
        parent, child, unused, large = panel.source_items()
        self.assertFalse(parent.flags() & Qt.ItemIsEditable)
        self.assertEqual([row.text(column) for row in panel.source_items()], ["5", "3", "0", "10"])
        w.search.setText("no-such-title")
        self.wait_for(lambda: not w.grid.cards.rowCount())
        self.assertEqual((parent.text(column), child.text(column)), ("0", "0"))
        self.assertEqual((parent.text(panel.TOTAL), child.text(panel.TOTAL)), ("5", "3"))
        self.assertEqual((parent.text(panel.DISK), child.text(panel.DISK)), ("5", "3"))
        w.search.clear()
        self.wait_for(lambda: w.grid.cards.rowCount() == 15)
        changes = QSignalSpy(panel.changed)
        recursion_changes = QSignalSpy(panel.recursive_changed)
        tree.sortItems(column, Qt.AscendingOrder)
        parent.setCheckState(panel.RECURSIVE, Qt.Unchecked)
        self.wait_for(lambda: not w.scanning and parent.text(column) == "2")
        self.assertEqual(parent.text(panel.DISK), "2")
        self.assertEqual(list(panel.source_items()), [unused, parent, child, large])
        tree.sortItems(column, Qt.DescendingOrder)
        self.assertEqual(list(panel.source_items()), [large, child, parent, unused])
        child.setCheckState(panel.ENABLED, Qt.Unchecked)
        self.wait_for(lambda: not w.scanning and child.text(column) == "0")
        self.assertEqual(parent.checkState(panel.RECURSIVE), Qt.Unchecked)
        self.assertEqual(child.checkState(panel.ENABLED), Qt.Unchecked)
        self.assertEqual(child.text(panel.TOTAL), "3")
        self.assertEqual((changes.count(), recursion_changes.count()), (1, 1))
        w.close()
        reopened = self.open_window([])
        self.addCleanup(reopened.close)
        self.assertEqual([row.text(column) for row in reopened.sources.source_items()],
                         ["10", "2", "0", "0"])
        self.assertEqual(sorted(row.text(panel.DISK) for row in reopened.sources.source_items()),
                         ["0", "10", "2", "3"])
        self.assertEqual(reopened.grid.cards.rowCount(), 12)

    def test_source_images_checkbox(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        root = self.config / "mixed"
        child = root / "nested"
        child.mkdir(parents=True)
        photo = Image.new("RGB", (32, 32), "blue")
        photo.save(root / "indexed.png")
        w = self.open_window([str(root), str(child)])
        panel = w.sources
        parent, nested = panel.source_items()
        header = panel.roots.header()
        self.assertEqual(header.visualIndex(panel.IMAGES) + 1, header.visualIndex(panel.SUBDIRS))
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 1)
        photo.save(root / "skipped.png")
        photo.save(child / "included.png")
        write_clip(root / "clip.mp4")
        tree = panel.roots
        index = tree.indexFromItem(parent, panel.IMAGES)
        tree.scrollTo(index)
        rect = tree.visualRect(index)
        QTest.mouseClick(tree.viewport(), Qt.LeftButton, pos=rect.center())
        self.assertEqual(parent.text(panel.IMAGES), "✓")
        panel.set_folder_option([parent], panel.IMAGES, Qt.Unchecked)
        self.assertEqual(parent.checkState(panel.IMAGES), Qt.Unchecked)
        self.assertEqual(w.grid.cards.rowCount(), 1)
        w.sources.refresh_media.click()
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        self.assertEqual({Path(item["path"]).name for item in w.grid.cards.items},
                         {"indexed.png", "included.png", "clip.mp4"})
        self.assertEqual((parent.text(panel.DISK), parent.text(panel.TOTAL)), ("4", "3"))
        w.close()
        reopened = self.open_window([])
        panel = reopened.sources
        parent, nested = panel.source_items()
        self.assertEqual(parent.checkState(panel.IMAGES), Qt.Unchecked)
        self.assertEqual(nested.checkState(panel.IMAGES), Qt.Checked)
        parent.setCheckState(panel.IMAGES, Qt.Checked)
        reopened.sources.refresh_media.click()
        self.wait_for(lambda: not reopened.scanning and reopened.grid.cards.rowCount() == 4)

    def test_source_option_symbols_and_bulk_menu(self):
        self.use_local_tasks()
        source = self.sample_library()
        other = self.config / "empty"
        other.mkdir()
        w = self.open_window([str(source), str(other)])
        self.wait_for(lambda: not w.scanning)
        panel = w.sources
        rows = list(panel.source_items())
        tree = panel.roots
        self.assertEqual(rows[0].data(panel.ENABLED, Qt.CheckStateRole), Qt.Checked.value)
        for column in (panel.RECURSIVE, panel.IMAGES, panel.SUBDIRS):
            index = tree.indexFromItem(rows[0], column)
            before = index.data()
            tree.scrollTo(index)
            QTest.mouseClick(tree.viewport(), Qt.LeftButton, pos=tree.visualRect(index).center())
            QTest.keyClick(tree, Qt.Key_Space)
            self.assertEqual(index.data(), before)
            self.assertIsNone(index.data(Qt.CheckStateRole))
        for row in rows:
            row.setSelected(True)
        changed = QSignalSpy(panel.images_changed)
        for column in (panel.IMAGES, panel.RECURSIVE, panel.SUBDIRS):
            label = panel.roots.headerItem().text(column)
            states = [("Disable", Qt.Unchecked, "☐"), ("Enable", Qt.Checked, "✓")]
            if column == panel.SUBDIRS:
                states.reverse()
            for verb, state, symbol in states:
                panel.folder_menu(panel.roots.visualItemRect(rows[0]).center())
                menu = self.app.activePopupWidget()
                action = next(item for item in menu.actions() if item.text() == f"{verb} {label}")
                self.assertTrue(action.isEnabled())
                action.trigger()
                menu.close()
                for item in rows:
                    self.assertEqual(item.text(column), symbol)
                    self.assertEqual(item.checkState(column), state)
                    self.assertIsNone(item.data(column, Qt.CheckStateRole))
                self.wait_for(lambda: not w.scanning)
        self.assertEqual(changed.count(), 2)

    def test_source_headers_follow_individual_widths_and_restore(self):
        from PySide6.QtWidgets import QStyleOptionHeader

        self.use_local_tasks()
        w = self.open_window([str(self.sample_library())])
        self.wait_for(lambda: not w.scanning)
        panel = w.sources
        titles = {panel.RESULTS: ("Display", "Dsp"), panel.TOTAL: ("Scan", "Scn"), panel.DISK: ("Disk", "Dsk"),
                  panel.RECURSIVE: ("Recursive", "Rec"), panel.SUBDIRS: ("Subdirs", "Sub"),
                  panel.IMAGES: ("Images", "Img")}

        def painted(header, column):
            option = QStyleOptionHeader()
            header.initStyleOption(option)
            header.initStyleOptionForIndex(option, column)
            return option.text

        header = panel.roots.header()
        header.setSortIndicator(panel.RESULTS, Qt.DescendingOrder)
        header.moveSection(header.visualIndex(panel.RESULTS), 1)
        expected = {}
        for column, (full, compact) in titles.items():
            header.resizeSection(column, 220)
            self.assertEqual(painted(header, column), full)
            header.resizeSection(column, header.minimumSectionSize())
            self.assertEqual(painted(header, column), compact)
            if column in (panel.IMAGES, panel.TOTAL):
                header.resizeSection(column, 220)
            expected[column] = (header.sectionSize(column), painted(header, column))
        w.close()
        restored = self.open_window([]).sources.roots
        header = restored.header()
        self.assertEqual(header.visualIndex(panel.RESULTS), 1)
        self.assertEqual(header.sortIndicatorSection(), panel.RESULTS)
        for column, (width, caption) in expected.items():
            self.assertEqual((header.sectionSize(column), painted(header, column)), (width, caption))
            self.assertEqual(restored.headerItem().data(column, Qt.AccessibleTextRole), titles[column][0])

    def test_upgraded_source_header_scrolls_to_images_and_disk(self):
        self.use_local_tasks()
        source = self.sample_library()
        old_tree = QTreeWidget()
        old_tree.setColumnCount(6)
        old_tree.header().setStretchLastSection(False)
        old_tree.header().moveSection(5, 3)
        old_tree.setColumnWidth(1, 337)
        settings = QSettings(str(self.config / "settings.ini"), QSettings.IniFormat)
        settings.setValue("sources/header", old_tree.header().saveState())
        settings.sync()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        panel = w.sources
        tree = panel.roots
        tree.setFixedWidth(340)
        self.app.processEvents()
        row, = panel.source_items()
        for column in (panel.DISK, panel.IMAGES):
            index = tree.indexFromItem(row, column)
            tree.scrollTo(index)
            center = tree.visualRect(index).center()
            self.assertTrue(tree.viewport().rect().contains(center))
        QTest.mouseClick(tree.viewport(), Qt.LeftButton, pos=center)
        self.assertEqual(row.checkState(panel.IMAGES), Qt.Checked)
        self.wait_for(lambda: not w.scanning)

    def test_source_columns(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        folders = [self.config / name for name in ("Zulu", "Alpha")]
        for folder in folders:
            folder.mkdir()
        w = self.open_window(list(map(str, folders)))
        self.addCleanup(w.close)
        tree = w.sources.roots
        header = tree.header()
        self.assertTrue(header.sectionsMovable())
        self.assertTrue(header.isFirstSectionMovable())
        first = tree.topLevelItem(0)
        first.setCheckState(3, Qt.Checked)
        tree.sortItems(1, Qt.AscendingOrder)
        self.assertIs(tree.topLevelItem(1), first)
        tree.sortItems(3, Qt.DescendingOrder)
        self.assertIs(tree.topLevelItem(0), first)
        header.moveSection(0, 2)
        header.resizeSection(1, 218)
        w.close()
        reopened = self.open_window([])
        self.addCleanup(reopened.close)
        header = reopened.sources.roots.header()
        self.assertEqual(header.visualIndex(0), 2)
        self.assertEqual(header.sectionSize(1), 218)
        self.assertEqual(header.sortIndicatorSection(), 3)
        self.assertEqual(header.sortIndicatorOrder(), Qt.DescendingOrder)

    def test_drop_source_folders(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        first, second, third = (self.config / name for name in ("first", "second folder", "third"))
        for folder in (first, second, third):
            folder.mkdir()
        photo = second / "red.png"
        Image.new("RGB", (96, 96), "red").save(photo)
        w = self.open_window([str(first)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning)
        viewport = w.sources.roots.viewport()
        changes = QSignalSpy(w.sources.changed)
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in (first, photo, second, second, third)])
        args = (QPointF(10, 10), Qt.CopyAction | Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
        for _ in range(2):
            for event_type in (QDragEnterEvent, QDragMoveEvent, QDropEvent):
                event = event_type(*args)
                QApplication.sendEvent(viewport, event)
                self.assertTrue(event.isAccepted())
                self.assertEqual(event.dropAction(), Qt.CopyAction)
        self.assertEqual(changes.count(), 1)
        self.assertEqual(w.sources.folders(), [str(first), str(second), str(third)])
        self.assertEqual(w.scan_roots, {first: True, second: False, third: False})
        self.assertFalse(w.scanning)
        self.assertEqual(w.grid.cards.rowCount(), 0)
        w.sources.refresh_media.click()
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 1)
        mime.setUrls([QUrl.fromLocalFile(str(photo)), QUrl("https://example.org/")])
        event = QDragEnterEvent(*args)
        QApplication.sendEvent(viewport, event)
        self.assertFalse(event.isAccepted())

    def test_open_source_folder(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Window([], data=root, config=root, no_profile=True)
        self.addCleanup(w.close)
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.show()
        w.sources.insert_folder(str(root), recursive=False)
        w.sources.insert_folder(str(root / "other folder"), recursive=False)
        w.sources.roots.setCurrentItem(w.sources.roots.topLevelItem(0))
        with patch("footagefinder.window.QDesktopServices.openUrl") as open_url:
            w.sources.roots.itemDoubleClicked.emit(w.sources.roots.currentItem(), 1)
            self.assertEqual(Path(open_url.call_args.args[0].toLocalFile()), root)
            point = w.sources.roots.visualItemRect(w.sources.roots.topLevelItem(1)).center()
            w.sources.roots.customContextMenuRequested.emit(point)
            menu = self.app.activePopupWidget()
            (add, enable, disable, action, copy, rescan, recursive, direct, images, videos,
             subdirs, no_subdirs, remove, purge) = menu.actions()
            self.assertFalse(images.isEnabled())
            self.assertTrue(videos.isEnabled())
            self.assertFalse(enable.isEnabled())
            self.assertTrue(disable.isEnabled())
            self.assertEqual(copy.text(), "Copy path")
            with patch("footagefinder.sources.QApplication") as app:
                copy.trigger()
                app.clipboard().setText.assert_called_once_with(str(root / "other folder"))
            self.assertEqual(add.text(), "Add folder...")
            self.assertEqual(remove.text(), "Remove from list")
            self.assertEqual(purge.text(), "Remove from database…")
            self.assertEqual(action.text(), "Reveal in File Explorer")
            action.trigger()
            menu.close()
            self.assertEqual(
                Path(open_url.call_args.args[0].toLocalFile()), root / "other folder"
            )
        w.sources.roots.topLevelItem(0).setSelected(True)
        w.sources.roots.customContextMenuRequested.emit(point)
        menu = self.app.activePopupWidget()
        self.assertEqual(
            [a.text() for a in menu.actions()], ["Add folder...", "Enable All", "Disable All", "Rescan",
                                                 "Enable Recursive", "Disable Recursive", "Enable Images",
                                                 "Disable Images", "Enable Subdirs", "Disable Subdirs",
                                                 "Remove from list", "Remove from database…"]
        )
        menu.actions()[-2].trigger()
        menu.close()
        self.assertEqual(w.sources.folders(), [])

    def test_rescan_selected_source_folders(self):
        self.use_local_tasks()
        original = self.sample_library()
        w = self.open_window([str(original)])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        panel = w.sources
        panel.auto_faces.setChecked(False)
        selected = original.parent / "selected"
        nested = selected / "nested"
        nested.mkdir(parents=True)
        hidden = original.parent / "disabled"
        hidden.mkdir()
        first = panel.insert_folder(str(selected), recursive=True)
        second = panel.insert_folder(str(hidden), recursive=False, enabled=False)
        self.assertEqual((first.text(panel.DISK), second.text(panel.DISK)), ("", ""))
        first.setSelected(True)
        second.setSelected(True)
        for path in (nested / "new.png", hidden / "new.png", original / "unscanned.png"):
            Image.new("RGB", (32, 32), "blue").save(path)
        roots = panel.enabled_roots()
        panel.folder_menu(panel.roots.visualItemRect(first).center())
        menu = self.app.activePopupWidget()
        self.assertEqual(first.text(panel.TOTAL), "0")
        next(a for a in menu.actions() if a.text() == "Rescan").trigger()
        menu.close()
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 4)
        self.assertEqual(first.text(panel.DISK), "1")
        self.assertEqual(second.text(panel.DISK), "1")
        self.assertEqual(next(panel.source_items()).text(panel.DISK), "3")
        self.assertEqual(panel.enabled_roots(), roots)
        self.assertEqual(w.request.refresh_roots, {selected: True, hidden: False})
        catalog = Catalog(self.config)
        self.addCleanup(catalog.db.close)
        indexed = {Path(row[0]) for row in catalog.db.execute("SELECT path FROM files")}
        self.assertIn(hidden / "new.png", indexed)
        self.assertNotIn(original / "unscanned.png", indexed)
        self.assertEqual({Path(item["path"]) for item in w.grid.cards.items}, indexed - {hidden / "new.png"})

    def test_manage_source_folders_bulk_actions_and_catalog_counts(self):
        from footagefinder.sources import SourceManager

        source = self.sample_library()
        child = source / "nested"
        child.mkdir()
        other = source.parent / "outside"
        db = Catalog(self.config).db
        self.addCleanup(db.close)
        with db:
            db.executemany("INSERT INTO files VALUES(?,0,0,1)",
                           [(str(other / f"{i}.jpg"),) for i in range(2)])
            db.executemany("INSERT INTO files VALUES(?,0,0,1)",
                           ((str(other / str(i) / "sample.jpg"),) for i in range(10000)))
        w = self.open_window([str(source), str(child)], refresh=False)
        panel = w.sources
        panel.history.add(other / "previous")
        changed = QSignalSpy(panel.changed)
        restore = QSignalSpy(w.restoreRequested)
        panel.manage.click()
        manager = panel.findChild(SourceManager)
        self.wait_for(lambda: manager.proxy.rowCount() == 10004)
        self.assertEqual(panel.roots.topLevelItemCount(), 2)
        manager.search.setText("OUTSIDE")
        self.assertEqual(manager.proxy.rowCount(), 10002)
        first = manager.proxy.index(0, panel.FOLDER)
        self.assertEqual(first.data(), str(other))
        self.assertEqual(first.siblingAtColumn(panel.TOTAL).data(), 2)
        self.assertEqual(first.siblingAtColumn(panel.RESULTS).data(), 0)
        self.assertEqual((changed.count(), restore.count()), (0, 0))
        self.assertFalse(panel.show_all.isChecked())

        def trigger(action):
            manager.folder_menu(manager.table.visualRect(manager.table.currentIndex()).center())
            menu = self.app.activePopupWidget()
            next(a for a in menu.actions() if a.text() == action).trigger()
            menu.close()

        manager.table.setCurrentIndex(first)
        with patch("footagefinder.sources.QMessageBox.question", return_value=QMessageBox.Yes):
            trigger("Remove from database…")
        self.wait_for(lambda: w.restore_job is None and manager.proxy.rowCount() == 0)
        self.assertEqual(db.execute("SELECT count(*) FROM files").fetchone()[0], 3)
        manager.search.clear()
        manager.table.selectAll()
        trigger("Disable Images")
        self.assertTrue({source, child} <= panel.video_only)
        manager.remove_nested.click()
        self.assertEqual(panel.folders(), [str(source)])
        self.wait_for(lambda: w.restore_job is None)
        manager.table.selectAll()
        trigger("Remove from list")
        self.assertEqual(panel.folders(), [])
        self.assertEqual(db.execute("SELECT count(*) FROM files").fetchone()[0], 3)
        self.assertEqual(changed.count(), 2)
        manager.close()

    def test_remove_nested_sources(self):
        self.use_local_tasks()
        parent = self.sample_library()
        child = parent / "child"
        grandchild = child / "leaf"
        sibling = parent.with_name(parent.name + "-old")
        grandchild.mkdir(parents=True)
        sibling.mkdir()
        w = self.open_window(list(map(str, (grandchild, sibling, child, parent))))
        panel = w.sources
        row = next(item for item in panel.source_items() if item.text(panel.FOLDER) == str(parent))
        row.setCheckState(panel.RECURSIVE, Qt.Unchecked)
        self.wait_for(lambda: not w.scanning)
        panel.search.setText("leaf")
        changes = QSignalSpy(panel.changed)
        panel.remove_nested.click()
        self.assertEqual(set(map(Path, panel.folders())), {parent, sibling})
        self.assertFalse(panel.enabled_roots()[parent])
        panel.remove_nested.click()
        self.assertEqual(changes.count(), 1)
        self.wait_for(lambda: not w.scanning)
        w.close()
        reopened = self.open_window([])
        self.assertEqual(set(map(Path, reopened.sources.folders())), {parent, sibling})

    def test_light_icon(self):
        original = Path(__file__).resolve().parents[1] / "assets" / APP_ICON.name
        self.assertEqual(APP_ICON.read_bytes(), original.read_bytes())
        icon = QIcon(str(APP_ICON))
        for size in (16, 32, 48, 256):
            self.assertEqual(icon.pixmap(QSize(size, size), 1.0).width(), size)

    def test_preview_long_values(self):
        preview = PreviewDetails(None)
        self.addCleanup(preview.close)
        path = "C:/" + "long folder name/" * 20 + "photo.jpg"
        preview.add("Name", "photo.jpg")
        preview.add("Path", path)
        table = preview.table
        table.resizeRowsToContents()
        self.assertFalse(table.wordWrap())
        self.assertEqual(table.textElideMode(), Qt.ElideMiddle)
        self.assertEqual(table.rowHeight(1), table.rowHeight(0))
        self.assertEqual(table.item(1, 1).toolTip(), path)

    def test_grid_menu_filters_selected_detections(self):
        from footagefinder.catalog import Target
        from footagefinder.hair import HairSample
        from footagefinder.skin_tones import CHART_ALIASES

        self.use_local_tasks()
        source = self.sample_library()
        Image.new("RGB", (64, 64), "green").save(source / "4.png")
        catalog = Catalog(self.config)
        preview = jpeg(Image.new("RGB", (32, 32), "brown"))
        with catalog.db:
            for media, (shades, rgb, labels, pose) in enumerate((
                (("1", "1.80"), (217, 182, 179), ("Hat", "Coat"), standing_pose()),
                (("10",), (200, 143, 120), ("Hat",), raised_arm()),
                (("1",), (200, 143, 120), ("Coat",), standing_pose()),
            ), 1):
                target = Target(media, source / f"{media}.jpg", 0, False)
                box = (2, 2, 20, 20)
                catalog.save_hair(target, (64, 64), [
                    HairSample(box, .9, rgb, preview, 100, preview, key) for key in shades
                ])
                catalog.save_skin_tones(target, (64, 64), [
                    SkinSample(rgb, .9, preview, box, preview, 100, "")
                ])
                for label in labels:
                    catalog.db.execute("INSERT INTO objects VALUES(?,0,?,0.9,'[]',?)", (media, label, OBJECT_MODEL))
                person = dict(score=.9, box=[0, 0, 80, 80], points=pose.tolist())
                catalog.db.execute("INSERT INTO pose_frames VALUES(?,'pose',0,?)", (media, json.dumps([person])))
        catalog.db.close()
        w = self.open_window([str(source)])
        grid = w.grid
        self.wait_for(lambda: not w.scanning and grid.cards.rowCount() == 4)
        w.hair.distance.setValue(3)

        def open_menu(name):
            row = next(i for i, item in enumerate(grid.cards.items) if item["title"] == name)
            w.media_menu(grid.visualRect(grid.cards.index(row)).center())
            return self.app.activePopupWidget()

        def action(menu, name):
            return next(a for a in menu.actions() if a.text() == name)

        for field, panel, expected in (
            ("Hair color", w.hair, {"1", "1.80", "10"}),
            ("Skin tone category", w.skin_tones, {"Fair", "Tan"}),
            ("Skin tone", w.skin_tones, {CHART_ALIASES["Fair"], CHART_ALIASES["Tan"]}),
            ("Undertone", w.skin_tones, {"Cool", "Warm"}),
            ("Label", w.labels, {"Hat", "Coat"}),
        ):
            for exclude in (False, True):
                with self.subTest(field=field, exclude=exclude):
                    grid.selectAll()
                    menu = open_menu("4.png")
                    choices = action(action(menu, "Exclude" if exclude else "Include").menu(), field).menu()
                    choices.aboutToShow.emit()
                    self.assertEqual(len([a for a in choices.actions() if not a.isSeparator()]), 3)
                    emitted = QSignalSpy(panel.changed)
                    action(choices, "All").trigger()
                    menu.close()
                    self.assertEqual(emitted.count(), 1)
                    self.assertEqual(panel.excluded if exclude else panel.included, expected)
                    self.assertFalse(w.poses.included or w.poses.excluded)
                    self.wait_for(lambda: grid.cards.rowCount() == (1 if exclude else 3))
                    panel.clear_filters()
                    self.wait_for(lambda: grid.cards.rowCount() == 4)
        grid.clearSelection()
        menu = open_menu("4.png")
        includes = action(menu, "Include").menu()
        self.assertFalse({"Hair color", "Label", "Undertone"}.intersection(a.text() for a in includes.actions()))
        menu.close()
        menu = open_menu("1.jpg")
        choices = action(action(menu, "Include").menu(), "Label").menu()
        choices.aboutToShow.emit()
        action(choices, "Hat").trigger()
        menu.close()
        self.wait_for(lambda: grid.cards.rowCount() == 2)
        self.assertEqual(w.labels.included, {"Hat"})

    def test_display_detection_snapshots_all_filtered_rows(self):
        self.use_local_tasks()
        source = self.sample_library()
        first = self.open_window([str(source)])
        self.wait_for(lambda: not first.scanning)
        first.close()
        video = source / "match-video.mp4"
        db = Catalog(self.config).db
        with db:
            for i in range(100):
                path = video if i == 99 else source / f"match-{i}.jpg"
                db.execute("""INSERT INTO media(id,kind,width,height,thumb,palette,features)
                              SELECT ?,?,width,height,thumb,palette,features FROM media WHERE id=1""",
                           (i + 4, "Video" if path == video else "Image"))
                db.execute("INSERT INTO files VALUES(?,1,1,?)", (str(path), i + 4))
        db.close()
        w = self.open_window([])
        w.enable_faces.setChecked(True)
        self.wait_for(lambda: w.grid.cards.rowCount() == 103)
        w.search.setText("match-")
        self.wait_for(lambda: w.grid.cards.rowCount() == 100)
        items = w.grid.cards.items
        paths = tuple(item["path"] for item in items)
        w.grid.setFixedSize(512, 400)
        for i in (3, 7):
            w.grid.selectionModel().select(w.grid.cards.index(i), QItemSelectionModel.Select)
        w.grid.scrollToBottom()
        self.assertLess(len(w.grid.selectedIndexes()), 100)
        scans = QSignalSpy(w.scanRequested)
        with patch.object(w, "dispatch"):
            for panel, original, key in (
                (w.casting_panel, w.run_casting, "faces"), (w.labels, w.labels.run_all, "objects"),
                (w.segments, w.segments.run_all, "segments"), (w.hair, w.hair.run_all, "hair"),
                (w.skin_tones, w.skin_tones.run_all, "skin_tones"), (w.poses, w.poses.run_all, "poses"),
                (w.audio, w.audio.run_all, "audio"), (w.overlays, w.overlays.run_all, "overlays"),
                (w.censorships, w.censorships.run_all, "censorships"), (w.depth, w.depth.run_all, "depth"),
            ):
                with self.subTest(detector=key):
                    display = panel.run_display
                    self.assertEqual(display.text(), original.text() + " (display)")
                    missing = panel.run_missing
                    self.assertEqual(missing.text(), original.text() + " (missing)")
                    self.assertEqual(panel.layout().indexOf(missing), panel.layout().indexOf(display) + 1)
                    original.setEnabled(False)
                    self.assertFalse(display.isEnabled())
                    original.setEnabled(True)
                    self.assertTrue(display.isEnabled())
                    display.click()
                    missing.click()
                    original.click()
                    scoped, retry, full = w.manual[key].batches
                    expected = paths
                    if key == "audio":
                        expected = (str(video),)
                    elif key == "depth":
                        expected = tuple(path for path in paths if path != str(video))
                    self.assertEqual(scoped.selected, expected)
                    self.assertEqual(retry.selected, expected)
                    self.assertTrue(retry.retry_missing)
                    self.assertFalse(scoped.retry_missing)
                    self.assertEqual(full.selected, ())
            w.search.clear()
            self.wait_for(lambda: w.grid.cards.rowCount() == 103)
            self.assertEqual(w.manual["faces"].batches[0].selected, paths)
            w.search.setText("absent-result")
            self.wait_for(lambda: not w.grid.cards.rowCount())
            self.assertFalse(w.casting_panel.run_display.isEnabled())
            w.casting_panel.run_display.click()
            self.assertFalse(w.casting_panel.run_missing.isEnabled())
            self.assertEqual(len(w.manual["faces"].batches), 3)
        self.assertEqual(scans.count(), 0)

    def test_grid_detect_menu_targets(self):
        self.use_local_tasks()
        w = self.open_window([str(self.sample_library())])
        grid = w.grid
        self.wait_for(lambda: not w.scanning and grid.cards.rowCount() == 3)
        point = grid.visualRect(grid.cards.index(2)).center()
        panels = (w.labels, w.segments, w.hair, w.skin_tones, w.censorships, w.poses)
        for panel in panels:
            with QSignalBlocker(panel.detector):
                panel.detector.clear()
        w.media_menu(point)
        menu = self.app.activePopupWidget()
        self.assertNotIn("Detect…", [a.text() for a in menu.actions()])
        menu.close()
        for panel in panels:
            with QSignalBlocker(panel.detector):
                panel.detector.addItem("Enabled")
        names = ["Labels", "Segments", "Hair Colors", "Skin Tones", "Censorships", "Poses"]
        with patch.object(w, "scan") as scan:
            for multiple in (False, True):
                if multiple:
                    grid.selectAll()
                else:
                    grid.setCurrentIndex(grid.cards.index(0))
                w.media_menu(point)
                menu = self.app.activePopupWidget()
                detect = next(a.menu() for a in menu.actions() if a.text() == "Detect…")
                self.assertEqual([a.text() for a in detect.actions()], names)
                expected = [i["path"] for i in (grid.cards.items if multiple else grid.cards.items[2:3])]
                for action, processor in zip(detect.actions(), ("objects", "objects", "hair", "skin_tones", "censorships", "poses")):
                    action.trigger()
                    self.assertEqual(scan.call_args.args[2], {processor})
                    self.assertEqual(scan.call_args.kwargs["selected"], expected)
                    self.assertEqual(scan.call_args.kwargs.get("segments", False), action.text() == "Segments")
                menu.close()

    def test_file_drag_menu(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "media"
        source.mkdir()
        paths = [source / name for name in ("a café.png", "b 二.mp4", "c.png")]
        for i in (0, 2):
            Image.new("RGB", (96, 96), ("red" if i else "blue")).save(paths[i])
        write_clip(paths[1])
        w = self.open_window([str(source)])
        grid = w.grid
        self.wait_for(lambda: not w.scanning and grid.cards.rowCount() == 3)
        # The row-based clicks below expect filename order; Default keeps catalog order.
        w.restore_order()
        self.wait_for(lambda: [Path(item["path"]) for item in grid.cards.items] == paths)
        clip = QApplication.clipboard()
        for mode in (False, True):
            grid.set_select_mode(mode)
            grid.clearSelection()
            def point(row):
                return grid.visualRect(grid.cards.index(row)).center()
            for i in (0, 1):
                QTest.mouseClick(grid.viewport(), Qt.LeftButton, Qt.NoModifier if mode else Qt.ControlModifier, point(i))
            for index, expected in ((0, paths[:2]), (2, paths[2:])):
                QTest.mouseClick(grid.viewport(), Qt.RightButton, Qt.NoModifier, point(index))
                for label in ("Copy files", "Copy file paths"):
                    w.media_menu(point(index))
                    menu = self.app.activePopupWidget()
                    next(a for a in menu.actions() if a.text() == label).trigger()
                    menu.close()
                    if label == "Copy files":
                        self.assertEqual([Path(url.toLocalFile()) for url in clip.mimeData().urls()], expected)
                    else:
                        self.assertEqual(clip.text().splitlines(), list(map(str, expected)))
        w.search.setText("text")
        w.search.selectAll()
        QTest.keyClick(w.search, Qt.Key_C, Qt.ControlModifier)
        self.assertEqual(clip.text(), "text")
        clip.clear()

    def test_file_drag_approval_is_bound_to_release_position(self):
        import winerror
        from footagefinder.file_drag import DropSource

        for point, window, expected in (
            ((80, 120), 17, winerror.DRAGDROP_S_DROP),
            ((80, 150), 17, winerror.DRAGDROP_S_CANCEL),
            ((80, 120), 18, winerror.DRAGDROP_S_CANCEL),
        ):
            with self.subTest(point=point, window=window):
                source = DropSource(None, None, MOVE, (17, (80, 120)))
                source.releasing = True
                source.effect = MOVE
                with patch("footagefinder.file_drag.win32api.GetCursorPos", return_value=point), \
                     patch("footagefinder.file_drag.win32gui.WindowFromPoint", return_value=window):
                    self.assertEqual(source.QueryContinueDrag(False, 0), expected)
                self.assertEqual(source.committed, expected == winerror.DRAGDROP_S_DROP)

    def test_file_drag_decisions(self):
        w = self.open_window([str(self.sample_library())])
        for choice, text in ((0, "Cancel"), (COPY, "Copy files"), (LINK, "Create links"), (MOVE, "Move files")):
            def decide():
                dialog = self.app.activeModalWidget()
                self.assertIn("2", dialog.text())
                self.assertIn(str(self.config), dialog.informativeText())
                self.assertFalse(dialog.checkBox().isChecked())
                dialog.checkBox().click()
                next(b for b in dialog.buttons() if b.text().replace("&", "") == text).click()

            QTimer.singleShot(0, decide)
            self.assertEqual(choose_transfer(w, 2, [self.config]), choice)
            self.assertEqual(w.settings.contains(DECISION), bool(choice))
            if choice:
                self.assertEqual(choose_transfer(w, 3), choice)
                w.settings.remove(DECISION)
        QTimer.singleShot(0, lambda: QTest.keyClick(self.app.activeModalWidget(), Qt.Key_Escape))
        self.assertEqual(choose_transfer(w, 2), 0)
        for count in (1, 12):
            badge = DragBadge(count)
            for effect in (COPY, MOVE, LINK, 0):
                badge.update_effect(effect)
                self.assertEqual(str(count) in badge.text(), count > 1)
            badge.close()

    def test_file_drag_subdirs(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        folders = [self.config / name for name in ("First", "Second")]
        paths = []
        for i, folder in enumerate(folders):
            folder.mkdir()
            path = folder / f"café {i}.png"
            Image.new("RGB", (96, 96), ("blue", "red")[i]).save(path)
            paths.append(path)
        w = self.open_window(list(map(str, folders)))
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 2)
        w.grid.selectAll()
        for choice, name in ((0, "Cancelled"), (COPY, "Copies"), (LINK, "Links"), (MOVE, "Moves")):
            with patch("footagefinder.window.choose_transfer", return_value=choice) as choose:
                w.show_pack_dialog(name, paths, MOVE)
                dialog = self.app.activeModalWidget()
                dialog.copy_mode.setChecked(False)
                dialog.accept()
                choose.assert_called_once_with(w, 2, [folder / name for folder in dialog.groups])
                self.wait_for(lambda: not w.packing)
            for path in paths:
                self.assertEqual(path.exists(), choice != MOVE)
                target = path.parent / name / path.name
                if choice == LINK:
                    import pythoncom
                    from win32com.shell import shell
                    shortcut = pythoncom.CoCreateInstance(
                        shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink
                    )
                    shortcut.QueryInterface(pythoncom.IID_IPersistFile).Load(str(target) + ".lnk")
                    self.assertEqual(Path(shortcut.GetPath(0)[0]), path)
                else:
                    self.assertEqual(target.exists(), bool(choice))
            if choice != MOVE:
                w.grid.selectAll()

    def test_shift_range_and_file_drag(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        paths = [root / f"café #{i}.{ext}" for i, ext in enumerate(["jpg", "mp4"] * 4)]
        thumb = jpeg(Image.new("RGB", (96, 96), "red"))

        class DragProbe(MediaGrid):
            def startDrag(self, actions):
                self.actions = actions
                self.payload = self.cards.mimeData(self.selectedIndexes())

        grid = DragProbe()
        self.addCleanup(grid.close)
        grid.setAttribute(Qt.WA_DontShowOnScreen)
        grid.resize(590, 570)
        grid.cards.replace(
            [
                {
                    "title": p.name,
                    "path": str(p),
                    "thumb": thumb,
                    "caption": "Media",
                    "tags": "",
                }
                for p in paths
            ]
        )
        grid.show()
        self.app.processEvents()
        viewport = grid.viewport()

        def center(row):
            return grid.visualRect(grid.cards.index(row)).center()

        def drag(row, expected):
            point = center(row)
            end = point + QPoint(self.app.startDragDistance() + 10, 0)
            grid.payload = None
            QTest.mousePress(viewport, Qt.LeftButton, Qt.NoModifier, point)
            QTest.mouseMove(viewport, end)
            QTest.mouseRelease(viewport, Qt.LeftButton, Qt.NoModifier, end)
            self.assertEqual(grid.actions, Qt.CopyAction)
            self.assertEqual(grid.payload.formats(), ["text/uri-list"])
            self.assertEqual(
                [Path(url.toLocalFile()) for url in grid.payload.urls()], expected
            )

        QTest.mouseClick(viewport, Qt.LeftButton, Qt.NoModifier, center(1))
        QTest.mouseClick(viewport, Qt.LeftButton, Qt.ShiftModifier, center(6))
        drag(3, paths[1:7])
        drag(0, paths[:1])
        grid.set_select_mode(True)
        QTest.mouseClick(viewport, Qt.LeftButton, Qt.NoModifier, center(4))
        drag(4, [paths[0], paths[4]])
        drag(3, [paths[3]])
        clip = QApplication.clipboard()
        clip.setText("unchanged")
        grid.clearSelection()
        QTest.keyClick(grid, Qt.Key_C, Qt.ControlModifier)
        self.assertEqual(clip.text(), "unchanged")
        for row in (3, 0):
            QTest.mouseClick(viewport, Qt.LeftButton, Qt.NoModifier, center(row))
        QTest.keyClick(grid, Qt.Key_C, Qt.ControlModifier)
        grid.clearSelection()
        copied = clip.mimeData()
        self.assertEqual([Path(url.toLocalFile()) for url in copied.urls()], [paths[0], paths[3]])
        self.assertEqual(bytes(copied.data('application/x-qt-windows-mime;value="Preferred DropEffect"')),
                         COPY.to_bytes(4, "little"))
        clip.clear()

    def test_saved_selection_tabs(self):
        source = self.sample_library()
        catalog = Catalog(self.config)
        with catalog.db:
            for i in range(100):
                path = source / f"extra-{i}.jpg"
                path.hardlink_to(source / "1.jpg")
                stat = path.stat()
                catalog.db.execute("INSERT INTO files VALUES(?,?,?,?)",
                                   (str(path), stat.st_size, stat.st_mtime_ns, 1))
        catalog.db.close()
        window = self.open_window([str(source)], refresh=False)
        self.wait_for(lambda: window.grid.cards.rowCount() == 103)
        grid = window.grid
        tabs = window.media_tabs
        paths = [item["path"] for item in grid.cards.items]
        self.assertFalse(grid.viewport().rect().intersects(grid.visualRect(grid.cards.index(102))))
        grid.clearSelection()
        self.assertFalse(window.open_selection.isEnabled())
        grid.selectionModel().setCurrentIndex(grid.cards.index(102), QItemSelectionModel.ClearAndSelect)
        grid.selectionModel().select(grid.cards.index(0), QItemSelectionModel.Select)
        window.open_selection.click()
        first = window.active_grid()
        self.assertEqual(first.paths, [paths[0], paths[102]])
        self.assertEqual(tabs.tabText(1), "Selected 1")
        first.selectionModel().setCurrentIndex(first.cards.index(1), QItemSelectionModel.ClearAndSelect)
        self.assertEqual(window.preview.media, first.current()["media"])
        window.media_menu(first.visualRect(first.currentIndex()).center())
        menu = first.findChild(QMenu)
        next(a for a in menu.actions() if a.text() == "Copy file paths").trigger()
        self.assertEqual(QApplication.clipboard().text(), paths[102])
        menu.close()
        tabs.setCurrentIndex(0)
        self.assertEqual(sorted(i.row() for i in grid.selectedIndexes()), [0, 102])
        grid.selectionModel().setCurrentIndex(grid.cards.index(1), QItemSelectionModel.ClearAndSelect)
        window.open_selection.click()
        self.assertEqual(tabs.tabText(2), "Selected 2")
        self.assertEqual(window.active_grid().paths, [paths[1]])
        bar = tabs.tabBar()
        tabs.setCurrentIndex(1)
        for key, expected in ((Qt.Key_Escape, "Selected 1"), (Qt.Key_Return, "Review")):
            QTest.mouseDClick(bar, Qt.LeftButton, pos=bar.tabRect(1).center())
            editor = next(e for e in bar.findChildren(QLineEdit) if e.isVisible())
            self.assertEqual(editor.selectedText(), "Selected 1")
            editor.setText("Review")
            QTest.keyClick(editor, key)
            self.app.processEvents()
            self.assertEqual(tabs.tabText(1), expected)
        tabs.setCurrentIndex(0)
        window.search.setText("no matching filename")
        self.wait_for(lambda: not grid.cards.items)
        window.close()

        restored = self.open_window([], refresh=False)
        tabs = restored.media_tabs
        self.wait_for(lambda: tabs.widget(1).cards.rowCount() == 2)
        self.assertEqual([tabs.tabText(i) for i in (1, 2)], ["Review", "Selected 2"])
        self.assertEqual([[i["path"] for i in g.cards.items] for g in tabs.selections()],
                         [[paths[0], paths[102]], [paths[1]]])
        tabs.tabBar().tabButton(1, QTabBar.RightSide).click()
        restored.close()
        final = self.open_window([], refresh=False)
        tabs = final.media_tabs
        self.wait_for(lambda: tabs.widget(1).cards.rowCount() == 1)
        self.assertEqual(tabs.count(), 2)
        self.assertEqual(tabs.tabText(1), "Selected 2")
        tabs.setCurrentIndex(1)
        tabs.tabBar().tabButton(1, QTabBar.RightSide).click()
        self.assertIs(final.active_grid(), final.grid)

    def test_selection_page_boundaries_and_transfers(self):
        root = self.sample_library()
        catalog = Catalog(self.config)
        with catalog.db:
            for i in range(198):
                path = root / f"extra-{i}.jpg"
                path.hardlink_to(root / "1.jpg")
                stat = path.stat()
                catalog.db.execute("INSERT INTO files VALUES(?,?,?,?)",
                                   (str(path), stat.st_size, stat.st_mtime_ns, 1))
        catalog.db.close()
        w = self.open_window([str(root)], refresh=False)
        library = w.grid
        self.wait_for(lambda: library.cards.rowCount() == 201)
        rows = list(library.cards.items)
        paths = [row["path"] for row in rows]
        tab = w.add_selection_tab("Review", paths[:101], rows[:101])
        dest = w.add_selection_tab("Keep", paths[:1], rows[:1])
        w.media_tabs.setCurrentWidget(tab)
        tab.pager.limit.setValue(101)
        resets = QSignalSpy(tab.cards.modelReset)
        tab.pager.limit.setValue(100)
        self.assertEqual(resets.count(), 0)
        self.assertEqual(tab.cards.items, rows[:100])
        tab.pager.last.click()
        self.assertEqual(tab.cards.items, rows[100:101])
        self.assertFalse(tab.pager.last.isEnabled())
        w.media_tabs.setCurrentWidget(dest)
        w.media_tabs.setCurrentWidget(tab)
        self.assertEqual(tab.pager.number.value(), 2)
        tab.pager.first.click()
        self.assertFalse(tab.pager.first.isEnabled())
        self.wait_for(lambda: not tab.cards.loading and bool(tab.cards.pixmaps))
        ready = QSignalSpy(tab.cards.thumbnails_ready)
        QTest.qWait(200)
        self.assertEqual(ready.count(), 0)

        def transfer(grid, clicked, label, destination):
            w.media_tabs.setCurrentIndex(0 if grid is library else w.media_tabs.indexOf(grid))
            QApplication.processEvents()
            w.media_menu(grid.visualRect(grid.cards.index(clicked)).center())
            menu = QApplication.activePopupWidget()
            sub = next(a.menu() for a in menu.actions() if a.text() == label)
            next(a for a in sub.actions() if a.text() == destination).trigger()
            menu.close()

        for i in (0, 1):
            tab.selectionModel().select(tab.cards.index(i), QItemSelectionModel.Select)
        transfer(tab, 0, "Move to…", "Keep")
        self.assertEqual(dest.paths, paths[:2])
        self.assertEqual(tab.paths, paths[2:101])
        transfer(library, 2, "Copy to…", "Keep")
        self.assertEqual(dest.paths, paths[:3])
        self.assertEqual(tab.paths, paths[2:101])
        library.pager.last.click()
        self.wait_for(lambda: library.cards.items == rows[200:])
        library.pager.number.setValue(2)
        self.wait_for(lambda: library.cards.items == rows[100:200])
        library.pager.first.click()
        self.wait_for(lambda: library.cards.items == rows[:100])
        w.close()
        restored = self.open_window([], refresh=False)
        review, keep = restored.media_tabs.selections()
        self.wait_for(lambda: keep.cards.rowCount() == 3)
        self.assertEqual(review.paths, paths[2:101])
        self.assertEqual(keep.paths, paths[:3])
        self.assertTrue(all(Path(path).is_file() for path in paths))
        restored.edit_disk_selection(review)
        restored.edit_disk_selection(keep)
        self.wait_for(lambda: len(review.matches) == 99 and len(keep.matches) == 3)
        restored.transfer_selection(review, keep, review.matches, True)
        self.wait_for(lambda: not review.cards.rowCount() and keep.cards.rowCount() == 100)
        self.assertEqual(keep.matches.page(1, 101), paths[:101])
        self.assertEqual(keep.pager.number.maximum(), 2)
        self.assertFalse(review.pager.first.isEnabled() or review.pager.last.isEnabled())
        restored.close()
        reopened = self.open_window([], refresh=False)
        review, keep = reopened.media_tabs.selections()
        self.wait_for(lambda: keep.cards.rowCount() == 100)
        keep.pager.last.click()
        self.wait_for(lambda: [row["path"] for row in keep.cards.items] == paths[100:101])
        self.assertEqual(len(review.matches), 0)

    def test_media_thumbnail_presets_preserve_page_selection_and_anchor(self):
        w = self.open_window([str(self.sample_library())], refresh=False)
        grid = w.grid
        selector = w.media_thumbnail_size
        self.assertEqual(selector.accessibleName(), "Thumbnail size")
        self.assertEqual(selector.toolTip(), "Thumbnail size")
        self.assertEqual(selector.currentText(), "Medium")
        self.assertEqual([selector.itemText(i) for i in range(selector.count())], ["Tiny", "Small", "Medium", "Large", "XL"])
        self.assertGreater(selector.x(), w.display.x())
        item = grid.cards.items[0]
        matches = []
        for i in range(1000):
            path = self.config / f"tile-{i}.jpg"
            path.hardlink_to(item["path"])
            matches.append(dict(item, path=str(path), width=120, height=180 if i % 2 else 80))
        w.display_items(matches, preserve=False, shown_counts={})
        w.pager.number.setValue(2)
        grid.resize(920, 480)
        query = w.latest_query
        scans = QSignalSpy(w.scanRequested)
        for layout in ("Grid", "Masonry"):
            w.display.setCurrentText(layout)
            current = grid.cards.index(100)
            grid.setCurrentIndex(current)
            grid.scrollTo(current)
            medium = grid.columns
            for size in ("Tiny", "Small", "Large", "XL", "Medium"):
                _, row, top = grid.visible_anchor()
                selector.setCurrentText(size)
                rect = grid.visualRect(grid.cards.index(row))
                self.assertTrue(rect.intersects(grid.viewport().rect()))
                self.assertEqual(rect.top(), max(top, 1 - rect.height()))
                if size == "Medium":
                    self.assertEqual(grid.columns, medium)
                elif size in ("Tiny", "Small"):
                    self.assertGreater(grid.columns, medium)
                else:
                    self.assertLess(grid.columns, medium)
                if layout == "Masonry":
                    card = grid.cards.items[row]
                    self.assertEqual(rect.height(), round(rect.width() * card["height"] / card["width"]))
                self.assertEqual(grid.selectedIndexes(), [current])
                self.assertEqual(w.pager.number.value(), 2)
                self.assertIs(grid.matches, matches)
        selector.setCurrentText("Large")
        w.display.setCurrentText("Grid")
        self.assertEqual(selector.currentText(), "Large")
        w.open_selected_tab()
        self.assertEqual(w.active_grid().target_width, grid.target_width)
        tab = w.add_selection_tab("Review", [row["path"] for row in matches], matches)
        w.media_tabs.setCurrentWidget(tab)
        tab.pager.number.setValue(2)
        for layout in ("Masonry", "Grid"):
            w.display.setCurrentText(layout)
            index = tab.cards.index(100)
            tab.setCurrentIndex(index)
            tab.scrollTo(index)
            for size in ("Tiny", "XL"):
                _, row, top = tab.visible_anchor()
                selector.setCurrentText(size)
                rect = tab.visualRect(tab.cards.index(row))
                self.assertTrue(rect.intersects(tab.viewport().rect()))
                self.assertEqual(rect.top(), max(top, 1 - rect.height()))
                self.assertEqual(tab.selectedIndexes(), [index])
                self.assertEqual(tab.pager.number.value(), 2)
                tiles = [tab.visualRect(tab.cards.index(i)) for i in tab.rows_in(tab.viewport().rect())]
                for i, tile in enumerate(tiles):
                    self.assertGreaterEqual(tile.left(), 0)
                    self.assertLess(tile.right(), tab.viewport().width())
                    self.assertFalse(any(tile.intersects(other) for other in tiles[i+1:]))
        self.assertEqual(w.active_grid().target_width, grid.target_width)
        self.assertIs(w.latest_query, query)
        self.assertEqual(scans.count(), 0)

    def test_media_layouts(self):
        grid = MediaGrid()
        self.addCleanup(grid.close)
        grid.setAttribute(Qt.WA_DontShowOnScreen)
        grid.resize(430, 600)
        grid.cards.replace([
            dict(title="image.png", width=w, height=h, thumb=jpeg(Image.new("RGB", (w, h))))
            for w, h in [(60, 90), (90, 45), (60, 60)]
        ])
        grid.show()
        self.app.processEvents()
        first, second, third = [grid.cards.index(i) for i in range(3)]
        self.assertIsNone(first.data(Qt.DisplayRole))
        self.assertEqual(first.data(Qt.AccessibleTextRole), "image.png")
        tile = grid.visualRect(first)
        self.assertEqual(tile.height(), tile.width() * 3 // 4)
        self.assertEqual(grid.visualRect(third).left(), tile.left())
        grid.setCurrentIndex(second)
        grid.set_layout("Masonry")
        portrait = grid.visualRect(first)
        landscape = grid.visualRect(second)
        self.assertEqual(portrait.height(), round(portrait.width() * 1.5))
        self.assertEqual(landscape.height(), round(landscape.width() / 2))
        self.assertEqual(grid.visualRect(third).topLeft(), landscape.bottomLeft() + QPoint(0, 7))
        self.assertEqual(grid.indexAt(grid.visualRect(third).center()), third)
        grid.set_layout("Grid")
        self.assertEqual(grid.visualRect(first), tile)
        self.assertEqual(grid.selectedIndexes(), [second])

        grid.cards.replace(grid.cards.items * 12)
        grid.doItemsLayout()
        current = grid.cards.index(28)
        grid.setCurrentIndex(current)
        grid.scrollTo(current)
        grid.set_layout("Masonry")
        self.assertTrue(grid.viewport().rect().contains(grid.visualRect(current).center()))

    def test_grid_display_limit_keeps_all_catalog_results_reachable(self):
        source = self.sample_library()
        catalog = Catalog(self.config)
        count = 2400
        with catalog.db:
            catalog.db.executemany("""INSERT INTO media(id,kind,width,height,thumb,palette,features)
                SELECT ?,kind,width,height,thumb,palette,features FROM media WHERE id=1""",
                ((i + 4,) for i in range(count)))
            catalog.db.executemany("INSERT INTO files VALUES(?,?,?,?)", (
                (str(source / f"fixture-{i:05}.jpg"), 128, 2_000_000_000_000_000_000 + i, i + 4)
                for i in range(count)
            ))
        catalog.db.close()
        w = self.open_window([str(source)], refresh=False, restore_timeout=60)
        grid = w.grid
        self.wait_for(lambda: grid.cards.rowCount() == 384)
        scans = QSignalSpy(w.scanRequested)
        for layout in ("Grid", "Masonry"):
            grid.set_layout(layout)
            for limit in (384, 64):
                w.grid_limit.setValue(limit)
                w.pager.number.setValue(1)
                first = grid.cards.items[0]["path"]
                pages = (count + 2) // limit + 1
                self.assertEqual(w.pager.pages.text(), f"of {pages}")
                w.pager.next.click()
                self.assertNotEqual(grid.cards.items[0]["path"], first)
                self.assertEqual(grid.cards.rowCount(), limit)
                w.pager.number.setValue(pages)
                self.assertEqual(grid.cards.rowCount(), (count + 3) % limit)
                self.assertFalse(w.pager.next.isEnabled())
                w.select_all_matches()
                self.assertEqual(len(list(grid.selected_items())), count + 3)
                w.select_none.click()
                self.assertFalse(list(grid.selected_items()))
            w.search.setText("fixture-02399")
            self.wait_for(lambda: grid.cards.rowCount() == 1)
            self.assertEqual(grid.cards.items[0]["path"], str(source / "fixture-02399.jpg"))
            w.sort.setCurrentText("Newest")
            w.search.clear()
            self.wait_for(lambda: grid.cards.rowCount() == 64)
            self.assertEqual(grid.cards.items[0]["title"], "fixture-02399.jpg")
            self.assertEqual(next(w.sources.source_items()).text(w.sources.RESULTS), str(count + 3))
        self.assertEqual(scans.count(), 0)

    def test_indexed_restore_filters_across_pages(self):
        source = self.sample_library()
        catalog = Catalog(self.config)
        with catalog.db as db:
            db.executemany("INSERT INTO files VALUES(?,256,1,?)",
                           ((str(source / f"alias-{i:05}.jpg"), 1 + i % 2) for i in range(8300)))
            db.execute("INSERT INTO people(id,name) VALUES(11,'Alex')")
            db.execute("""INSERT INTO faces(media,person,seconds,score,crop,embedding)
                          SELECT id,11,0,1,thumb,? FROM media WHERE id=2""",
                       (np.ones(3,"f").tobytes(),))
            db.execute("INSERT INTO objects VALUES(2,0,'hat',.85,'[]',?)", (OBJECT_MODEL,))
        catalog.db.close()
        w = self.open_window([str(source)],refresh=False)
        self.wait_for(lambda: w.catalog_match_count == 8303 and len(w.identities) == 1)
        self.assertEqual(w.labels.indexes[OBJECT_MODEL]["hat"]["score_counts"], {.85: 4151})
        w.search.setText("alex")
        self.wait_for(lambda: w.catalog_match_count == 4151)
        self.assertEqual({item["media"] for item in w.grid.cards.items}, {2})
        w.pager.number.setValue(11)
        self.wait_for(lambda: w.grid.cards.rowCount() == 311)
        self.assertEqual(w.count.text(), "3,841–4,151 of 4,151")
        w.select_all_matches()
        w.open_selected_tab()
        saved = w.active_grid()
        self.wait_for(lambda: saved.cards.rowCount() == 384)
        self.assertEqual(len(saved.matches),4151)
        saved.pager.number.setValue(11)
        self.wait_for(lambda: saved.cards.rowCount() == 311)
        self.assertEqual([item["path"] for item in saved.cards.items],
                         [item["path"] for item in w.grid.cards.items])
        self.assertEqual(sum(len(batch) for batch in saved.matches.targets("Image")),4151)
        from footagefinder.pack import PackSelection
        from footagefinder.jobs import DeleteQueue, TransferQueue
        pack = PackSelection(saved.matches)
        self.assertEqual({folder: len(group) for folder,group in pack.groups([source],0).items()}, {source:4151})
        transfers = TransferQueue()
        transfers.append_stream(pack.transfers("review",True,False,False),len(pack))
        self.assertEqual(len(transfers.waiting),512)
        seen = set()
        while transfers.waiting:
            item = transfers.take()
            self.assertEqual(item.first,not seen)
            seen.add(item.source)
            self.assertEqual(item.last_in_batch,len(seen) == 4151)
            transfers.complete()
            transfers.fill()
        self.assertEqual(len(seen),4151)
        recycle = DeleteQueue()
        recycle.add_matches(saved.matches)
        recycle.add_matches(saved.matches)
        recycle.fill()
        while recycle.waiting:
            self.assertLessEqual(len(recycle.waiting),512)
            recycle.take()
            recycle.complete()
            recycle.fill()
        self.assertEqual((recycle.task.done,recycle.task.total),(4151,4151))
        recycle.seen.close()
        membership = saved.matches.database
        w.media_tabs.close_selection(saved)
        self.wait_for(lambda: not membership.exists())
        w.search.setText("absent")
        w.clear_all.click()
        self.wait_for(lambda: w.catalog_match_count == 8303)
        self.assertEqual(w.grid.cards.rowCount(), 384)

    def test_page_jump_on_quarter_million_matches(self):
        w = self.open_window([str(self.sample_library())], refresh=False)
        sample = w.grid.cards.items[0]
        matches = [dict(sample, path=str(i), media=i) for i in range(250000)]
        w.display_items(matches, preserve=False, shown_counts={})
        self.assertEqual(w.pager.pages.text(), "of 652")
        for mode in ("Grid", "Masonry"):
            w.grid.set_layout(mode)
            w.pager.number.setValue(100)
            self.assertEqual(w.count.text(), "38,017–38,400 of 250,000")
            self.assertEqual([item["media"] for item in w.grid.cards.items], list(range(38016, 38400)))
            w.pager.number.setValue(652)
            self.assertEqual(w.grid.cards.rowCount(), 16)
            self.assertFalse(w.pager.next.isEnabled())
            w.pager.number.setValue(1)
        w.display_items([], preserve=False, shown_counts={})
        self.assertEqual(w.pager.pages.text(), "of 0")
        for control in (w.pager.previous, w.pager.number, w.pager.next):
            self.assertFalse(control.isEnabled())

    def test_large_viewport_renders_more_tiles_than_display_limit(self):
        grid = MediaGrid()
        self.addCleanup(grid.close)
        grid.set_display_limit(64)
        grid.resize(2100, 1450)
        blob = jpeg(Image.new("RGB", (32, 32), "red"))
        grid.cards.replace([dict(path=str(i), title=str(i), width=32, height=32, cluster_color=1,
                                 thumb=blob + i.to_bytes(2, "little")) for i in range(600)])
        grid.show()
        for row in (0, 599, 280):
            grid.scrollTo(grid.cards.index(row))
            self.wait_for(lambda: grid.rendered == set(grid.rows_in(grid.viewport().rect()))
                          and not grid.cards.active_batches)
            self.assertGreater(len(grid.rendered), grid.cards.display_limit)
            self.assertLessEqual(len(grid.cards.pixmaps), 64)
            self.assertLessEqual(len(grid.cards.resident), 64)
        index = next(grid.cards.index(i) for i in grid.rendered
                     if grid.viewport().rect().contains(grid.visualRect(grid.cards.index(i))))
        rect = grid.visualRect(index)
        point = QPoint(rect.left() + 5, rect.center().y())
        for enabled in (True, False):
            grid.set_cluster_borders(enabled)
            image = grid.viewport().grab().toImage()
            color = image.pixelColor(point * image.devicePixelRatio())
            self.assertEqual(abs(color.hsvHue() - 137) <= 1, enabled)

    def test_large_grid_decodes_visible_thumbnails_without_blocking_refresh(self):
        source = self.sample_library()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning and len(w.grid.cards.items) == 3)
        grid = w.grid
        item = grid.cards.items[0]
        items = [dict(item, path=f"{row}.mp4", thumb=item["thumb"] + row.to_bytes(4, "little"))
                 for row in range(28000)]
        entered, release = Event(), Event()
        threads = set()

        def hold(blobs, receiver):
            threads.add(get_ident())
            entered.set()
            release.wait(15)
            decode_images(blobs, receiver)

        with patch("footagefinder.grid.decode_images", hold):
            self.addCleanup(release.set)
            grid.cards.replace(items)
            self.wait_for(entered.is_set)
            last = grid.cards.index(len(items) - 1)
            grid.scrollTo(last)
            self.app.processEvents()
            self.assertTrue(grid.visualRect(last).intersects(grid.viewport().rect()))
            self.assertLessEqual(len(grid.cards.loading), 16)
            self.assertNotIn(get_ident(), threads)
            Image.new("RGB", (72, 64), "purple").save(source / "fresh.png")
            w.load_media()
            self.wait_for(lambda: not w.scanning and grid.cards.rowCount() == 4)
            release.set()
            self.wait_for(lambda: grid.cards.active_batches == 0)
        self.assertEqual({Path(i["path"]).name for i in grid.cards.items}, {"1.jpg", "2.jpg", "3.jpg", "fresh.png"})

    def test_grid_selection_tracks_latest_paths_across_refresh_and_reorder(self):
        w = self.open_window([str(self.sample_library())])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        grid = w.grid
        a, b, c = grid.cards.items
        d = dict(c, path=str(self.config / "fourth.jpg"))
        grid.set_select_mode(False)

        def click(item, modifier=Qt.NoModifier):
            index = grid.cards.index(grid.cards.items.index(item))
            grid.scrollTo(index)
            QTest.mouseClick(grid.viewport(), Qt.LeftButton, modifier, grid.visualRect(index).center())

        def selected_paths():
            return {index.data(Qt.UserRole)["path"] for index in grid.selectedIndexes()}

        click(a)
        click(c, Qt.ControlModifier)
        w.display_items([d, a, b, c], preserve=True)
        self.assertEqual(selected_paths(), {a["path"], c["path"]})
        click(a, Qt.ControlModifier)
        click(b, Qt.ControlModifier)
        click(c, Qt.ShiftModifier)
        self.assertEqual(selected_paths(), {b["path"], c["path"]})
        w.display_items([c, d, b, a], preserve=False)
        self.assertEqual(grid.current()["path"], c["path"])
        self.assertEqual(grid.anchor.data(Qt.UserRole)["path"], b["path"])
        self.assertEqual(selected_paths(), {b["path"], c["path"]})
        grid.copy_files()
        self.assertEqual({url.toLocalFile() for url in QApplication.clipboard().mimeData().urls()},
                         {Path(p).as_posix() for p in selected_paths()})
        with patch("footagefinder.grid.drag_files", return_value=0) as dragged:
            grid.startDrag(Qt.CopyAction)
        self.assertEqual(set(map(str, dragged.call_args.args[1])), selected_paths())
        grid.scrollTo(grid.cards.index(0))
        w.media_menu(grid.visualRect(grid.cards.index(0)).center())
        menu = QApplication.activePopupWidget()
        next(action for action in menu.actions() if action.text() == "Copy file paths").trigger()
        self.assertEqual(set(QApplication.clipboard().text().splitlines()), selected_paths())
        menu.close()
        w.display_items([a, d, b], preserve=True)
        self.assertEqual(selected_paths(), {b["path"]})
        click(a, Qt.ShiftModifier)
        self.assertEqual(selected_paths(), {a["path"], d["path"], b["path"]})

    def test_interleaved_grid_batch_preserves_selection_and_masonry_positions(self):
        w = self.open_window([str(self.sample_library())])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        grid = w.grid
        sample = grid.cards.items[0]
        items = []
        for i in range(96):
            path = self.config / f"{i}.jpg"
            path.write_bytes(sample["thumb"])
            items.append(dict(sample, path=str(path), height=100 + i))
        w.display_items(items[::2], preserve=False)
        grid.set_layout("Masonry")
        grid.setCurrentIndex(grid.cards.index(12))
        grid.selectionModel().select(grid.cards.index(18), grid.selectionModel().SelectionFlag.Select)
        inserted = QSignalSpy(grid.cards.rowsInserted)
        w.display_items(items, preserve=True)
        self.assertEqual(inserted.count(), 0)
        self.assertEqual(grid.current()["path"], items[24]["path"])
        self.assertEqual(sorted(i.row() for i in grid.selectedIndexes()), [24, 36])
        grid.scrollTo(grid.cards.index(36))
        self.assertEqual(grid.indexAt(grid.visualRect(grid.cards.index(36)).center()).row(), 36)

    def test_filter_scroll_anchor_and_empty_results(self):
        w = self.open_window([str(self.sample_library())])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        w.grid_limit.setValue(2048)
        grid = w.grid
        sample = grid.cards.items[0]
        items = [dict(sample, path=str(self.config / f"{i}.jpg"), height=100 + i % 43)
                 for i in range(1800)]
        for mode in ("Grid", "Masonry"):
            grid.set_layout(mode)
            w.display_items(items, preserve=False)
            for position in (900, 1650):
                grid.scrollTo(grid.cards.index(position), grid.ScrollHint.PositionAtTop)
                bar = grid.verticalScrollBar()
                bar.setValue(bar.value() + 11)
                _, row, top = grid.visible_anchor()
                retained = items[row - 30:]
                w.display_items(retained, preserve=False, anchor_filter=True)
                self.assertEqual(grid.visualRect(grid.cards.index(30)).top(), top)
                # Scroll again before filtering out the new first visible item.
                bar.setValue(bar.value() + 215)
                _, row, top = grid.visible_anchor()
                kept = retained[:row] + retained[row + 1:]
                w.display_items(kept, preserve=False, anchor_filter=True)
                self.assertEqual(grid.visualRect(grid.cards.index(row)).top(), top)
                _, row, top = grid.visible_anchor()
                name = kept[row]["path"]
                w.display_items([], preserve=False, anchor_filter=True)
                self.app.processEvents()
                w.display_items([], preserve=True, anchor_filter=True)
                w.display_items(items, preserve=False, anchor_filter=True)
                self.app.processEvents()
                restored = next(i for i, item in enumerate(items) if item["path"] == name)
                self.assertEqual(grid.visualRect(grid.cards.index(restored)).top(), top)
            w.display_items(items[::-1], preserve=False)
            self.assertEqual(grid.verticalOffset(), 0)

    def test_media_selection_bar(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        shutil.copyfile(DATA / OBJECT_MODEL, self.config / OBJECT_MODEL)
        folder = self.config / "clips"
        folder.mkdir()
        for i in range(3):
            Image.new("RGB", (96, 96), "blue").save(folder / f"{i}.png")
        w = self.open_window([str(folder)])
        self.addCleanup(w.close)
        grid = w.grid
        self.wait_for(lambda: not w.scanning and grid.cards.rowCount() == 3)
        self.assertEqual(w.count.text(), "1–3 of 3")
        w.display.setCurrentText("Masonry")
        tile = grid.visualRect(grid.cards.index(0))
        self.assertEqual(tile.height(), tile.width())
        buttons = {b.text(): b for b in w.findChildren(QPushButton)}

        def click(index):
            point = grid.visualRect(grid.cards.index(index)).center()
            QTest.mouseClick(grid.viewport(), Qt.LeftButton, Qt.NoModifier, point)

        w.select_mode.click()
        self.assertTrue(grid.dragEnabled())
        click(0)
        click(1)
        self.assertEqual(len(grid.selectedIndexes()), 2)
        click(0)
        self.assertEqual(grid.selectedIndexes(), [grid.cards.index(1)])
        buttons["Invert selection"].click()
        self.assertEqual({i.row() for i in grid.selectedIndexes()}, {0, 2})
        self.assertFalse(w.invert_all.isChecked())
        self.assertEqual(w.select_none.text(), "Select none (2)")
        w.select_none.click()
        self.assertEqual(w.select_none.text(), "Select none (0)")
        self.assertFalse(grid.selectedIndexes())
        self.assertFalse(w.pack_action.isEnabled())
        buttons["Select all matches"].click()
        self.assertEqual(len(grid.selectedIndexes()), 3)
        self.assertTrue(w.pack_action.isEnabled())
        w.select_mode.click()
        self.assertTrue(grid.dragEnabled())
        click(0)
        self.assertEqual(grid.selectedIndexes(), [grid.cards.index(0)])

    def test_pack_destinations(self):
        media = Path("Media")
        day = media / "Day1"
        a, b = day / "CameraA", day / "CameraB"
        interviews = Path("Interviews")
        paths = [a / "one.png", b / "two.png", interviews / "three.png"]
        roots = [media, interviews]
        self.assertEqual(
            pack_groups(paths, roots, 0), {day: paths[:2], interviews: paths[2:]}
        )
        self.assertEqual(pack_groups(paths, roots, 1), {p.parent: [p] for p in paths})
        self.assertEqual(
            pack_groups(paths, roots, 2), {media: paths[:2], interviews: paths[2:]}
        )
        self.assertEqual(
            pack_groups(paths[:2], [media, a], 2), {a: paths[:1], media: paths[1:2]}
        )

    def test_pack_collisions(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        paths = []
        for name in ("a", "b", "c", "d", "e"):
            folder = root / name
            folder.mkdir()
            path = folder / "clip.mp4"
            path.write_text(name)
            paths.append(path)
        answers = iter(["skip", "replace", "cancel"])
        outcomes = []
        for item in pack_files({root: paths}, "Packed", False):
            result = pack_file(item, lambda *_: next(answers))
            outcomes.append(result)
            if result == "cancel":
                break
        self.assertEqual(outcomes, ["Moved", "skip", "Moved", "cancel"])
        self.assertEqual((root / "Packed" / "clip.mp4").read_text(), "c")
        self.assertEqual([p.exists() for p in paths], [False, True, False, True, True])

    def test_pack_queue_boundaries(self):
        self.use_local_tasks()
        for action in ("clear", "stop", "resume"):
            with self.subTest(action=action):
                self.config = Path(self.enterContext(TemporaryDirectory()))
                root = self.config / "media"
                root.mkdir()
                first = root / "blue.png"
                second = root / "red.png"
                for path in (first, second):
                    Image.new("RGB", (96, 96), path.stem).save(path)
                w = self.open_window([str(root)])
                self.addCleanup(w.close)
                self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 2)
                started, release = Event(), Event()
                self.addCleanup(release.set)

                def hold(item, ask):
                    started.set()
                    release.wait(10)
                    return pack_file(item, ask)

                def submit(path, name, copy):
                    row = next(i for i, card in enumerate(w.grid.cards.items)
                               if Path(card["path"]) == path)
                    w.grid.setCurrentIndex(w.grid.cards.index(row))
                    self.assertTrue(w.pack_action.isEnabled())
                    w.pack_action.trigger()
                    dialog = self.app.activeModalWidget()
                    dialog.folder_name.setText(name)
                    dialog.copy_mode.setChecked(copy)
                    dialog.accept()

                with patch("footagefinder.workers.pack_file", hold):
                    submit(first, "Copies", True)
                    self.wait_for(started.is_set)
                    self.assertTrue(w.grid.isEnabled())
                    submit(second, "Moves", False)
                    job = w.pack_job
                    self.assertEqual(job.task.total, 2)
                    controls = w.activity.controls[0]
                    controls.pause.click()
                    release.set()
                    self.wait_for(lambda: job.task.done == 1 and not w.publishing_pack)
                    self.assertFalse((root / "Moves").exists())
                    self.assertEqual(w.grid.cards.rowCount(), 3)
                    if action == "resume":
                        controls.pause.click()
                    elif action == "clear":
                        controls.clear.click()
                    else:
                        controls.stop.click()
                    self.wait_for(lambda: not w.packing)
                expected = {first, root / "Copies" / first.name,
                            root / "Moves" / second.name if action == "resume" else second}
                self.assertEqual(set(root.rglob("*.png")), expected)
                self.assertEqual({Path(card["path"]) for card in w.grid.cards.items}, expected)
                self.assertEqual(job.task.done, 2 if action == "resume" else 1)
                self.assertEqual(job.task.total, 2)
                w.close()
                catalog = Catalog(self.config)
                self.assertEqual({Path(path) for path, in catalog.db.execute("SELECT path FROM files")}, expected)
                catalog.db.close()

    def test_pack_during_media_discovery(self):
        self.use_local_tasks()
        root = self.sample_library()
        w = self.open_window([str(root)], refresh=False)
        started, release = Event(), Event()
        original = ScanTasks.discover

        def hold_discovery(tasks, *args):
            started.set()
            release.wait(30)
            return original(tasks, *args)

        with patch.object(ScanTasks, "discover", hold_discovery):
            self.addCleanup(release.set)
            w.sources.refresh_media.click()
            self.wait_for(started.is_set)
            scan = w.scan_job
            w.grid.setCurrentIndex(w.grid.cards.index(0))
            source = Path(w.grid.current()["path"])
            w.pack_action.trigger()
            dialog = self.app.activeModalWidget()
            self.assertIsInstance(dialog, PackToFolderDialog)
            dialog.folder_name.setText("Moved")
            w.grid.setCurrentIndex(w.grid.cards.index(1))
            dialog.accept()
            pack = w.pack_job
            self.assertIn(scan, w.activity.active)
            self.assertIn(pack, w.activity.active)
            for widget in (w.search, w.tabs, w.sort, w.sources, w.menuBar()):
                self.assertTrue(widget.isEnabled())
            self.wait_for(lambda: not w.packing)
            self.assertTrue(w.scanning)
            self.assertEqual(pack.task.done, 1)
            target = root / "Moved" / source.name
            self.assertTrue(target.is_file())
            release.set()
            self.wait_for(lambda: not w.scanning)
            w.request_display()
            self.wait_for(lambda: target in [Path(row["path"]) for row in w.grid.cards.items])
            paths = [Path(row["path"]) for row in w.grid.cards.items]
            self.assertNotIn(source, paths)
            self.assertEqual(paths.count(target), 1)
            catalog = Catalog(self.config)
            self.addCleanup(catalog.db.close)
            stored = {Path(path) for path, in catalog.db.execute("SELECT path FROM files")}
            self.assertEqual(stored, set(paths))

    def test_stop_detection_during_bulk_pack(self):
        self.use_local_tasks()
        source = self.sample_library()
        catalog = Catalog(self.config)
        with catalog.db:
            catalog.db.execute("DELETE FROM object_runs")
        catalog.db.close()
        w = self.open_window([str(source)], refresh=False)
        detecting, transferring, release = Event(), Event(), Event()
        self.addCleanup(release.set)

        def detect(*args):
            detecting.set()
            release.wait(30)
            return []

        def copy(item, ask):
            transferring.set()
            release.wait(30)
            return pack_file(item, ask)

        with patch("footagefinder.catalog.Models") as models, patch("footagefinder.workers.pack_file", copy):
            models.return_value.objects.side_effect = detect
            w.labels.run_all.click()
            self.wait_for(detecting.is_set)
            w.select_all_matches()
            selected = [Path(row["path"]) for row in w.grid.cards.items]
            w.pack_action.trigger()
            self.wait_for(lambda: isinstance(self.app.activeModalWidget(), PackToFolderDialog))
            dialog = self.app.activeModalWidget()
            dialog.folder_name.setText("Copies")
            dialog.copy_mode.setChecked(True)
            dialog.accept()
            self.wait_for(transferring.is_set)
            self.assertEqual(w.pack_job.task.total, len(selected))
            w.sources.stop.click()
            self.wait_for(lambda: not w.scanning)
            self.assertTrue(w.packing)
            release.set()
            self.wait_for(lambda: not w.packing)
            self.assertTrue(all((source / "Copies" / path.name).is_file() for path in selected))

    def test_partial_pack(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        roots = [self.config / name for name in ("A", "B", "C")]
        for root in roots:
            root.mkdir()
            Image.new("RGB", (96, 96), "blue").save(root / f"{root.name}.png")
        w = self.open_window(list(map(str, roots)))
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        w.grid.selectAll()
        w.pack_action.trigger()
        dialog = self.app.activeModalWidget()
        dialog.mode.setCurrentIndex(2)
        dialog.folder_name.setText("Picks")
        first, skipped, cancelled = dialog.groups
        for root in (skipped, cancelled):
            (root / "Picks").mkdir()
            shutil.copyfile(root / f"{root.name}.png", root / "Picks" / f"{root.name}.png")
        with patch.object(w.folder_merge, "ask_pack", side_effect=["merge", "skip", "cancel"]):
            dialog.accept()
            self.wait_for(lambda: not w.packing)
        self.assertEqual(
            {Path(i["path"]).parent for i in w.grid.cards.items},
            {first / "Picks", skipped, cancelled},
        )
        w.close()
        reopened = self.open_window([])
        self.addCleanup(reopened.close)
        self.assertFalse(reopened.scanning)
        self.assertEqual(reopened.grid.cards.rowCount(), 3)
        reopened.sources.refresh_media.click()
        self.wait_for(lambda: not reopened.scanning and reopened.grid.cards.rowCount() == 5)
        self.assertEqual(
            {Path(i["path"]).parent for i in reopened.grid.cards.items},
            {first / "Picks", skipped, cancelled, skipped / "Picks", cancelled / "Picks"},
        )

    def test_pack_media(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        shutil.copyfile(DATA / OBJECT_MODEL, self.config / OBJECT_MODEL)
        root = self.config / "Media"
        day = root / "Day1"
        interviews = self.config / "Interviews"
        for folder in (day / "A", day / "B", interviews):
            folder.mkdir(parents=True)
            Image.new("RGB", (96, 96), "blue").save(folder / f"{folder.name}.png")
        w = self.open_window([str(root), str(interviews)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and len(w.grid.cards.items) == 3)
        w.grid.setCurrentIndex(w.grid.cards.index(0))
        w.grid.selectAll()
        w.pack_action.trigger()
        dialog = self.app.activeModalWidget()
        self.assertIsInstance(dialog, PackToFolderDialog)
        self.assertEqual(dialog.mode.currentIndex(), 0)
        self.assertEqual(set(dialog.groups), {day, interviews})
        dialog.suggest("a")
        self.wait_for(lambda: not dialog.poll.isActive())
        dialog.suggest("a")
        dialog.suggest("missing")
        dialog.suggest("")
        log = "\n".join(w.activity.diagnostics)
        self.assertIn(f"Pack to Folder find id={dialog.trace.id} start", log)
        self.assertIn(f"group files=2 parent={day.name}", log)
        self.assertIn(f"scandir parent={day.name} entries=2 directories=2 new_names=2", log)
        self.assertIn("parents_scanned=2/2 limit_reached=False unique=2", log)
        self.assertIn("query='a' scan_pending=True candidates=0 matches=0", log)
        self.assertIn("query='a' scan_pending=False candidates=2 matches=1 names=['A']", log)
        self.assertIn("query='missing' scan_pending=False candidates=2 matches=0", log)
        dialog.mode.setCurrentIndex(1)
        self.assertEqual(len(dialog.groups), 3)
        dialog.mode.setCurrentIndex(2)
        dialog.folder_name.setText("B-Roll")
        self.assertIn(str(root / "B-Roll"), dialog.preview.toPlainText())
        dialog.accept()
        self.wait_for(
            lambda: (
                not w.packing
                and all(
                    Path(i["path"]).parent.name == "B-Roll" for i in w.grid.cards.items
                )
            )
        )
        self.assertEqual(
            {Path(i["path"]) for i in w.grid.cards.items},
            {
                root / "B-Roll" / "A.png",
                root / "B-Roll" / "B.png",
                interviews / "B-Roll" / "Interviews.png",
            },
        )
        self.assertFalse((day / "A" / "A.png").exists())
        self.assertEqual([row.text(w.sources.RESULTS) for row in w.sources.source_items()], ["2", "1"])
        self.assertIn("Moved 3 of 3", w.activity.status.text())
        self.assertIn("accepted=True name='B-Roll' copy=False parents=2", "\n".join(w.activity.diagnostics))
        self.assertIn("folder=B-Roll target=A.png media_id=", "\n".join(w.activity.diagnostics))
        self.assertNotIn(str(root), w.activity.output.toPlainText())
        self.assertEqual(w.preview.source[0], w.grid.current()["path"])
        self.wait_for(lambda: not w.preview.image.source.isNull())
        w.grid.selectAll()
        w.settings.setValue("actions/pack_subfolder_limit", 2)
        w.pack_action.trigger()
        dialog = self.app.activeModalWidget()
        self.assertEqual(dialog.folder_name.selectedText(), "B-Roll")
        self.assertEqual(dialog.mode.currentIndex(), 2)
        dialog.suggest("roll")
        self.wait_for(lambda: not dialog.poll.isActive())
        self.assertEqual(dialog.names.stringList(), ["B-Roll", "Day1"])
        self.assertIn(
            "limit_reached=True unique=2 recent_duplicates=1 added=['Day1']",
            "\n".join(w.activity.diagnostics),
        )
        dialog.suggest("")
        dialog.folder_name.setText("Copies")
        dialog.copy_mode.setChecked(True)
        (root / "Copies").mkdir()
        (interviews / "Copies").mkdir()
        dialog.accept()
        self.wait_for(lambda: isinstance(self.app.activeModalWidget(), QMessageBox))
        question = self.app.activeModalWidget()
        question.checkBox().setChecked(True)
        question.button(QMessageBox.Yes).click()
        self.wait_for(lambda: len(w.grid.cards.items) == 6)
        self.assertEqual(w.settings.value(PACK_MERGE), "merge")
        self.assertIn("Copied 3 of 3", w.activity.status.text())
        log = "\n".join(w.activity.diagnostics)
        self.assertIn("decision=merge origin=prompt", log)
        self.assertIn("decision=merge origin=settings", log)
        self.assertIn("result=complete action=Copied transferred=3/3 skipped=0 unprocessed=0", log)
        self.assertEqual(w.activity.bar.maximum(), 3)
        self.assertEqual(w.activity.bar.value(), 3)
        self.wait_for(lambda: not w.preview.image.source.isNull())
        self.assertTrue(all(Path(i["path"]).is_file() for i in w.grid.cards.items))
        w.close()
        reopened = self.open_window([])
        self.addCleanup(reopened.close)
        self.wait_for(lambda: not reopened.scanning and reopened.grid.cards.rowCount() == 6)
        self.assertEqual(
            {Path(i["path"]).parent for i in reopened.grid.cards.items},
            {base / name for base in (root, interviews) for name in ("B-Roll", "Copies")},
        )

    def test_original_preview_video_and_grid_actions(self):
        folder = self.enterContext(TemporaryDirectory())
        self.config = Path(folder)
        source = self.config / "media"
        source.mkdir()
        shutil.copyfile(DATA / OBJECT_MODEL, self.config / OBJECT_MODEL)
        for name in ("one", "two"):
            Image.new("RGB", (960, 480), "red").save(source / f"{name}.png")
        write_clip(source / "video.mp4")
        catalog = Catalog(self.config)
        catalog.scan([source], lambda *_: None, Event())
        catalog.db.close()
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        grid = w.grid
        grid.setCurrentIndex(grid.cards.index(2))
        video = w.preview.video
        table = w.preview.table
        properties = {
            table.item(i, 0).text(): table.item(i, 1).text()
            for i in range(table.rowCount())
        }
        self.assertEqual(properties["Active samples"], "1")
        self.assertEqual(properties["Saved frames"], "1")
        self.wait_for(
            lambda: video.position.maximum() == 7000 and video.position.value() == 3500
        )
        self.wait_for(lambda: video.screen.videoSink().videoFrame().isValid())
        video.play.click()
        self.wait_for(lambda: video.position.value() > 3500)
        self.assertEqual(video.play.text(), "Pause")
        video.play.click()
        self.assertFalse(video.player.isPlaying())
        QTest.keyClick(video.position, Qt.Key_Home)
        self.wait_for(lambda: video.player.position() == 0)
        grid.setCurrentIndex(grid.cards.index(0))
        self.wait_for(lambda: w.preview.image.source.width() == 960)
        self.assertTrue(video.player.source().isEmpty())

        def menu_at(row):
            viewport = grid.viewport()
            point = grid.visualRect(grid.cards.index(row)).center()
            QTest.mouseClick(viewport, Qt.RightButton, Qt.NoModifier, point)
            self.app.sendEvent(
                viewport,
                QContextMenuEvent(
                    QContextMenuEvent.Mouse, point, viewport.mapToGlobal(point)
                ),
            )
            return self.app.activePopupWidget()

        menu = menu_at(1)
        self.assertEqual(menu.actions()[0].text(), "Delete Files")
        self.assertEqual(grid.selectedIndexes(), [grid.cards.index(1)])
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            menu.actions()[0].trigger()
        menu.close()
        w.search.setText(".png")
        self.wait_for(lambda: len(grid.cards.items) == 2)
        QTest.keyClick(grid, Qt.Key_A, Qt.ControlModifier)
        self.assertEqual(len(grid.selectedIndexes()), 2)
        menu = menu_at(0)
        self.assertEqual(menu.actions()[0].text(), "Delete Files (2)")
        reveal = menu.actions()[-1]
        self.assertEqual(reveal.text(), "Reveal in File Explorer")
        with patch("footagefinder.window.Popen") as launch:
            reveal.trigger()
            launch.assert_called_once_with(
                ["explorer.exe", "/select,", str(source / "one.png")]
            )
        self.assertEqual(len(grid.selectedIndexes()), 2)

        recycled_items = [(Path(item["path"]).name, item["media"]) for item in grid.cards.items]
        def trash(paths):
            for path in paths:
                Path(path).rename(self.config / Path(path).name)

        with (
            patch("footagefinder.workers.send2trash", trash),
            patch.object(QMessageBox, "question", return_value=QMessageBox.Yes),
        ):
            menu.actions()[0].trigger()
            menu.close()
            self.wait_for(lambda: w.delete_job is None and not grid.cards.items
                          and w.sources.roots.topLevelItem(0).text(w.sources.TOTAL) == "1")
        self.assertEqual(w.sources.roots.topLevelItem(0).text(w.sources.RESULTS), "0")
        self.assertEqual(w.sources.roots.topLevelItem(0).text(w.sources.TOTAL), "1")
        self.assertEqual(list(source.iterdir()), [source / "video.mp4"])
        self.assertIn("recycled=2 remaining=1 run_ms=", "\n".join(w.activity.diagnostics))
        for filename, media_id in recycled_items:
            self.assertIn(f"recycled {filename} media_id={media_id}", "\n".join(w.activity.diagnostics))
        w.search.clear()
        self.wait_for(lambda: len(grid.cards.items) == 1)
        w.frame_analysis.frame_count.setValue(3)
        w.sources.refresh_media.click()
        self.wait_for(lambda: not w.scanning and grid.cards.items[0]["frame_count"] == 3)
        self.assertEqual(w.sources.roots.topLevelItem(0).text(w.sources.RESULTS), "1")

    def test_recycle_queue_appends_batches_and_controls_pending_files(self):
        self.use_local_tasks()
        root = self.sample_library()
        w = self.open_window([str(root)])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        names = sorted(str(p) for p in root.glob("*.jpg"))
        entered, release = Event(), Event()
        recycled = []

        def recycle(paths):
            entered.set()
            release.wait(10)
            for path in paths:
                Path(path).rename(self.config / Path(path).name)
                recycled.append(path)

        with patch("footagefinder.workers.send2trash", recycle), patch.object(
            QMessageBox, "question", return_value=QMessageBox.Yes
        ):
            w.grid.selectAll()
            with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
                w.delete_files(names[:1])
            self.assertEqual(w.select_none.text(), "Select none (3)")
            w.delete_files(names[:1])
            self.assertEqual(w.grid.cards.rowCount(), 2)
            self.assertEqual(w.select_none.text(), "Select none (2)")
            self.wait_for(entered.is_set)
            w.delete_job.pause()
            w.delete_files(names)
            self.assertEqual(w.grid.cards.rowCount(), 0)
            self.assertEqual(w.select_none.text(), "Select none (0)")
            w.delete_job.pause()
            job = w.delete_job
            self.assertEqual(job.task.total, 3)
            controls = next(c for c in w.activity.controls if c.job is job)
            controls.pause.click()
            release.set()
            self.wait_for(lambda: job.task.done == 1)
            self.assertEqual(recycled, names[:1])
            controls.clear.click()
            self.wait_for(lambda: w.delete_job is None and w.grid.cards.rowCount() == 2)
            entered.clear()
            release.clear()
            w.delete_files(names[1:])
            self.wait_for(entered.is_set)
            controls = next(c for c in w.activity.controls if c.job is w.delete_job)
            controls.pause.click()
            controls.pause.click()
            controls.stop.click()
            release.set()
            self.wait_for(lambda: w.delete_job is None and w.grid.cards.rowCount() == 1)
            self.assertEqual(recycled, names[:2])
            self.assertTrue(Path(names[2]).is_file())

    def test_recycle_failure_restores_only_current_matches(self):
        self.use_local_tasks()
        root = self.sample_library()
        w = self.open_window([str(root)])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        paths = [item["path"] for item in w.grid.cards.items]
        entered, release = Event(), Event()
        error = PermissionError("file in use")

        def recycle(names):
            entered.set()
            release.wait(15)
            raise error

        with patch("footagefinder.workers.send2trash", recycle), patch.object(
            QMessageBox, "question", return_value=QMessageBox.Yes
        ), patch.object(sys, "excepthook") as report:
            w.grid.selectAll()
            w.delete_files(paths[:2])
            self.wait_for(entered.is_set)
            self.assertEqual(w.select_none.text(), "Select none (1)")
            w.search.setText(Path(paths[0]).name)
            self.wait_for(lambda: w.grid.cards.rowCount() == 0)
            release.set()
            self.wait_for(lambda: w.delete_job is None and report.called)
            self.assertIs(report.call_args.args[1], error)
            self.assertEqual([item["path"] for item in w.grid.cards.items], paths[:1])
            self.assertEqual(w.select_none.text(), "Select none (0)")
            self.assertTrue(all(Path(path).is_file() for path in paths))

    def test_refresh_finishes_without_grid_or_ui_dispatch(self):
        source = self.sample_library()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        entered, release, indexed = Event(), Event(), Event()
        self.addCleanup(release.set)
        search = Library.search

        def hold_search(library, query):
            entered.set()
            release.wait(15)
            return search(library, query)

        w.indexer.finished.connect(lambda stop: indexed.set(), Qt.DirectConnection)
        with patch.object(Library, "search", hold_search):
            w.refresh()
            self.wait_for(entered.is_set)
            Image.new("RGB", (90, 90), "blue").save(source / "fresh.png")
            w.load_media()
            # No Qt events are pumped here. The grid worker is independently blocked.
            self.assertTrue(indexed.wait(12))
            self.wait_for(lambda: not w.scanning)
            self.assertTrue(w.sources.refresh_media.isEnabled())
            release.set()
            self.wait_for(lambda: w.grid.cards.rowCount() == 4)

    def test_scan_threads_saved_before_window_closes(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        first = Window([], data=self.config, config=self.config)
        self.addCleanup(first.close)
        first.sources.scan_threads.setValue(15)
        persisted = QSettings(str(self.config / "settings.ini"), QSettings.IniFormat)
        self.assertEqual(persisted.value("scanThreads", type=int), 15)
        second = Window([], data=self.config, config=self.config)
        self.addCleanup(second.close)
        self.assertEqual(second.sources.scan_threads.value(), 15)

    def test_startup_and_added_sources_only_browse_the_catalog(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        first, second = self.config / "first", self.config / "second"
        nested = second / "nested"
        for folder in (first, second, nested):
            folder.mkdir()
            for color in ("red", "blue"):
                Image.new("RGB", (96, 96), color).save(folder / f"{color}.png")
        catalog = Catalog(self.config)
        catalog.processors = set()
        catalog.scan([first, second], lambda *_: None, Event())
        catalog.db.close()
        for folder in (first, second):
            (folder / "red.png").unlink()

        started, release = Event(), Event()

        def blocked_read(tasks, roots, workers, persistent):
            started.set()
            release.wait(15)
            return original(tasks, roots, workers, persistent)

        def visible():
            return {Path(item["path"]) for item in w.grid.cards.items}

        original = ScanTasks.discover
        with patch.object(ScanTasks, "discover", blocked_read):
            w = self.open_window([str(first)], refresh=False)
            self.addCleanup(w.close)
            self.addCleanup(release.set)
            self.assertFalse(started.is_set())
            self.assertFalse(w.scanning)
            self.assertEqual(visible(), {first / "red.png", first / "blue.png"})
            w.sources.refresh_media.click()
            self.wait_for(started.is_set)
            release.set()
            self.wait_for(lambda: not w.scanning and visible() == {first / "blue.png"})

            started.clear()
            release.clear()
            with patch(
                "footagefinder.sources.QFileDialog.getExistingDirectory", return_value=str(second)
            ):
                w.add_source.trigger()
            self.wait_for(lambda: len(visible()) == 3)
            self.assertFalse(started.is_set())
            self.assertFalse(w.scanning)
            remaining = {first / "blue.png", second / "blue.png"}
            self.assertEqual(visible(), remaining | {second / "red.png"})
            w.sources.refresh_media.click()
            self.wait_for(started.is_set)
            release.set()
            self.wait_for(lambda: not w.scanning and visible() == remaining)

    def test_source_browsing_and_manual_detection_do_not_discover_media(self):
        self.use_local_tasks()
        cached = self.sample_library()
        fresh = self.config / "fresh"
        fresh.mkdir()
        Image.new("RGB", (64, 64), "red").save(fresh / "new.png")
        with patch.object(ScanTasks, "discover", autospec=True, side_effect=ScanTasks.discover) as discover:
            w = self.open_window([str(cached)], refresh=False)
            w.enable_faces.setChecked(True)
            scans = QSignalSpy(w.scanRequested)
            w.sources.auto_faces.setChecked(True)
            w.sources.add_folders([str(fresh)])
            rows = list(w.sources.source_items())
            for state in (Qt.Unchecked, Qt.Checked, Qt.Unchecked):
                w.sources.set_folder_option(rows, w.sources.RECURSIVE, state)
                w.sources.set_folder_option(rows, w.sources.SUBDIRS, state)
            rows[0].setCheckState(w.sources.ENABLED, Qt.Unchecked)
            self.wait_for(lambda: w.restore_job is None and w.grid.cards.rowCount() == 0)
            rows[0].setCheckState(w.sources.ENABLED, Qt.Checked)
            self.wait_for(lambda: w.restore_job is None and w.grid.cards.rowCount() == 3)
            w.grid.moved.emit()
            w.sources.show_all.click()
            w.update_display.click()
            self.wait_for(lambda: w.restore_job is None)
            self.assertEqual(scans.count(), 0)
            w.close()
            restored = self.open_window([])
            self.assertEqual(restored.grid.cards.rowCount(), 3)
            with patch("footagefinder.catalog.Models") as models:
                models.return_value.faces.return_value = []
                restored.run_casting.click()
                self.wait_for(lambda: not restored.scanning)
                self.assertEqual(models.return_value.faces.call_count, 3)
                discover.assert_not_called()
                restored.sources.refresh_media.click()
                self.wait_for(lambda: not restored.scanning and restored.grid.cards.rowCount() == 4)
                self.assertEqual(discover.call_count, 1)

    def test_bulk_recursive_changes_apply_to_next_manual_scan(self):
        self.use_local_tasks()
        source = self.sample_library()
        other = source.parent / "other"
        child = other / "child"
        child.mkdir(parents=True)
        Image.new("RGB", (64, 64), "blue").save(child / "nested.png")
        w = self.open_window([str(source), str(other)])
        self.wait_for(lambda: not w.scanning)
        panel = w.sources
        rows = list(panel.source_items())
        for row in rows:
            row.setSelected(True)
        entered, release = Event(), Event()
        calls = []

        def discover(tasks, roots, workers, persistent):
            calls.append(dict(roots))
            entered.set()
            release.wait(15)
            return original(tasks, roots, workers, persistent)

        original = ScanTasks.discover
        with patch.object(ScanTasks, "discover", discover):
            w.load_media()
            self.wait_for(entered.is_set)
            active = w.scan_job
            panel.folder_menu(panel.roots.visualItemRect(rows[0]).center())
            menu = self.app.activePopupWidget()
            next(a for a in menu.actions() if a.text() == "Disable Recursive").trigger()
            menu.close()
            self.assertTrue(all(row.checkState(panel.RECURSIVE) == Qt.Unchecked for row in rows))
            self.wait_for(lambda: all(item["title"] != "nested.png" for item in w.grid.cards.items))
            rows[1].setCheckState(panel.RECURSIVE, Qt.Checked)
            self.wait_for(lambda: any(item["title"] == "nested.png" for item in w.grid.cards.items))
            self.assertFalse(release.is_set())
            self.assertIs(w.scan_job, active)
            self.assertFalse(w.stop.is_set())
            release.set()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(len(calls), 1)
            w.sources.refresh_media.click()
            self.wait_for(lambda: len(calls) == 2 and not w.scanning)
        self.assertEqual(calls[-1], {source: False, other: True})
        self.wait_for(lambda: any(item["title"] == "nested.png" for item in w.grid.cards.items))

    def test_manual_refresh_resumes_directory_batches_after_restart(self):
        from footagefinder.discovery import scan_folders

        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        first, last = self.config / "first", self.config / "last"
        first.mkdir()
        last.mkdir()
        unchanged = first / "unchanged"
        unchanged.mkdir()
        photo = unchanged / "photo.png"
        removed = first / "removed.png"
        original = last / "last.png"
        for path, color in zip((photo, removed, original), ("red", "blue", "white")):
            Image.new("RGB", (48, 64), color).save(path)
        w = self.open_window([str(first), str(last)], refresh=False)
        w.sources.set_folder_option(list(w.sources.source_items()), w.sources.RECURSIVE, Qt.Checked)
        entered, released = Event(), Event()
        self.addCleanup(released.set)

        def slow(root, recursive, journal, stop, deliver, progress):
            if root == last:
                entered.set()
                released.wait(15)
                return
            scan_folders(root, recursive, journal, stop, deliver, progress)

        with patch("footagefinder.discovery.scan_folders", slow):
            w.load_media()
            self.wait_for(entered.is_set)
            self.wait_for(lambda: w.scan_counts and w.scan_counts[2] == 2)
            w.sources.stop.click()
            self.wait_for(lambda: not w.scanning)
            released.set()
        w.close()
        removed.unlink()
        Image.new("RGB", (72, 96), "blue").save(photo)
        added = first / "added.png"
        Image.new("RGB", (48, 64), "green").save(added)
        seen = {}
        def resumed(root, recursive, journal, stop, deliver, progress):
            def record(source, folder, entries, reused):
                seen[folder] = reused
                deliver(source, folder, entries, reused)
            scan_folders(root, recursive, journal, stop, record, progress)
        with patch("footagefinder.discovery.scan_folders", resumed):
            w = self.open_window([], refresh=False)
            self.assertFalse(seen)
            w.load_media()
            self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        self.assertTrue(seen[unchanged])
        self.assertFalse(seen[first])
        self.assertFalse(seen[last])
        result = {Path(r["path"]): (r["width"], r["height"]) for r in w.grid.cards.items}
        self.assertEqual(result, {photo: (72, 96), added: (48, 64), original: (48, 64)})

    def test_stop_during_blocked_discovery(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "private-discovery-root"
        other = self.config / "other"
        for folder in (source, other):
            folder.mkdir()
            Image.new("RGB", (96, 96), "red").save(folder / "known.png")
        catalog = Catalog(self.config)
        catalog.processors = set()
        catalog.scan([source, other], lambda *_: None, Event())
        catalog.db.close()
        Image.new("RGB", (96, 96), "blue").save(source / "new.png")
        started, release = Event(), Event()

        def blocked_read(tasks, roots, workers, persistent):
            tasks.discovery_position = str(source), 1, 0, 0, 1, 0
            started.set()
            release.wait(15)
            return []

        original = ScanTasks.discover
        with patch.object(ScanTasks, "discover", blocked_read):
            w = Window([str(source)], data=self.config, config=self.config)
            self.addCleanup(w.close)
            self.addCleanup(release.set)
            w.sources.refresh_media.click()
            self.wait_for(lambda: started.is_set() and w.grid.cards.rowCount() == 1)
            self.assertTrue(w.scanning)
            w.grid.setCurrentIndex(w.grid.cards.index(0))
            self.assertTrue(w.sources.stop.isEnabled())
            self.wait_for(lambda: "Folders 1 · Media files 0" in w.activity.status.text())
            self.assertNotIn(source.name, w.activity.status.text())
            started_stop = monotonic()
            w.sources.stop.click()
            self.assertFalse(w.activity.cancel.isEnabled())
            self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 1)
            self.assertLess(monotonic() - started_stop, 2)
            self.assertEqual(w.grid.current()["title"], "known.png")
            self.assertEqual(Path(w.grid.cards.items[0]["path"]), source / "known.png")
            self.assertFalse(w.activity.status.text())
            self.assertTrue(w.activity.bar.isHidden())
            self.assertIn("stop requested phase=discovery", "\n".join(w.activity.diagnostics))
            self.assertIn("stopped phase=discovery sources=1", "\n".join(w.activity.diagnostics))
            for copy in (w.activity.copy_output, w.activity.copy_diagnostics):
                copy()
                for private in (source.name, "known.png", "new.png"):
                    self.assertNotIn(private, QApplication.clipboard().text())
            self.assertTrue(w.sources.refresh_media.isEnabled())
            self.assertFalse(w.sources.stop.isEnabled())

        w.sources.refresh_media.click()
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 2)
        self.assertIn("1 reused", w.activity.status.text())
        release.set()

    def test_reprocessing_keeps_grid_and_selection(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "images"
        source.mkdir()
        for color in ("red", "blue"):
            Image.new("RGB", (96, 96), color).save(source / f"{color}.png")
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 2)
        w.grid.setCurrentIndex(w.grid.cards.index(1))
        resets = QSignalSpy(w.grid.cards.modelReset)
        with patch("footagefinder.catalog.Models") as models:
            models.return_value.objects.return_value = [("Person", 0.9, [0, 0, 1, 1])]
            models.return_value.faces.return_value = []
            for button in (w.labels.run_all, w.run_casting, w.sources.refresh_media):
                if button is w.sources.refresh_media:
                    for path in source.iterdir():
                        path.touch()
                button.click()
                self.wait_for(lambda: not w.scanning and w.active is w.stop)
                self.wait_for(lambda: (
                    w.grid.cards.rowCount() == 2
                    and all(i["objects"] == {"Person"} for i in w.grid.cards.items)
                ))
                self.assertEqual(resets.count(), 0)
                self.assertEqual(w.grid.current()["title"], "red.png")
                self.assertEqual(w.labels.index["Person"]["count"], 2)
                self.assertEqual(sum(w.worker.library.palettes.values()), 2)

    def test_failed_scan_releases_worker(self):
        data = Path(self.enterContext(TemporaryDirectory()))
        indexer = Indexer(data, in_memory=True)
        released = QSignalSpy(indexer.released)
        details = QSignalSpy(indexer.scan_problem)
        workers = []

        def fail_batch(stop):
            workers.append(indexer.manager._process)
            raise RuntimeError("inference failed for private-file.mp4")

        with patch.object(indexer, "index_batch", fail_batch):
            with self.assertRaisesRegex(RuntimeError, "inference failed"):
                request = ScanRequest("Refresh", "Loading", {}, 50, 1, "High",
                                      YoloRun(None, "CPU", 1), 0.5, 1, 1, frozenset(), True, (), {})
                indexer.scan(request, Event(), ScanJob(request))
        self.addCleanup(indexer.catalog.db.close)
        self.assertEqual(details.at(details.count() - 1)[1], "Scan failed (RuntimeError)")
        self.assertFalse(workers[0].is_alive())
        self.assertEqual(released.count(), 1)
        self.assertIsNone(indexer.manager)
        self.assertIsNone(indexer.catalog.models)

    def test_abrupt_app_exit_terminates_scan_worker(self):
        import _winapi

        script = """
import os
from footagefinder.scan_process import ScanManager

manager = ScanManager()
manager.start()
print(manager._process.pid, flush=True)
input()
os._exit(9)
"""
        with subprocess.Popen(
            [sys.executable, "-c", script],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ) as app:
            pid = int(app.stdout.readline())
            worker = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
            self.addCleanup(_winapi.CloseHandle, worker)
            app.communicate("\n")
            self.assertEqual(app.returncode, 9)
            self.assertEqual(_winapi.WaitForSingleObject(worker, 5000), _winapi.WAIT_OBJECT_0)

    def test_stop_terminates_scan_process_tree(self):
        import _winapi

        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "images"
        source.mkdir()
        Image.new("RGB", (96, 96), "blue").save(source / "blue.png")
        with patch("footagefinder.workers.ScanManager", BusyManager):
            w = self.open_window([str(source)])
            self.addCleanup(w.close)
            self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 1)
            self.assertIsNone(w.indexer.manager)
            w.poses.run_all.click()
            pid = self.config / "child.pid"
            self.wait_for(lambda: pid.exists() and pid.stat().st_size)
            worker = w.indexer.manager._process
            child = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, int(pid.read_text()))
            self.addCleanup(_winapi.CloseHandle, child)
            clicked = monotonic()
            w.sources.stop.click()
            self.wait_for(lambda: not w.scanning)
            self.assertLess(monotonic() - clicked, 1)
            self.assertFalse(worker.is_alive())
            self.assertEqual(_winapi.WaitForSingleObject(child, 0), _winapi.WAIT_OBJECT_0)
            self.assertEqual(w.grid.cards.rowCount(), 1)
        w.sources.refresh_media.click()
        self.wait_for(lambda: not w.scanning)
        self.assertIn("1 reused", w.activity.status.text())
        self.assertIsNone(w.indexer.manager)

    def test_stop_detection_keeps_known_media(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "images"
        source.mkdir()
        for color in ("blue", "red"):
            Image.new("RGB", (96, 96), color).save(source / f"{color}.png")
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 2)
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def detect(rgb, model):
            started.set()
            release.wait(15)
            return []

        with patch("footagefinder.catalog.Models") as models:
            detector = models.return_value.objects
            detector.side_effect = detect
            w.labels.run_all.click()
            self.wait_for(started.is_set)
            self.wait_for(lambda: w.active is w.stop)
            w.search.setText("blue.png")
            self.wait_for(lambda: w.grid.cards.rowCount() == 1)
            self.assertEqual(w.grid.cards.items[0]["title"], "blue.png")
            w.search.clear()
            self.wait_for(lambda: w.grid.cards.rowCount() == 2)
            clicked = monotonic()
            w.activity.cancel.click()
            self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 2)
            self.assertLess(monotonic() - clicked, 1)
            detector.assert_called_once()
            release.set()
            w.labels.run_all.click()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(detector.call_count, 3)
            self.assertIn("2 updated", w.activity.status.text())

    def test_live_search_stop_and_resume(self):
        with TemporaryDirectory() as folder:
            self.config = Path(folder)
            source = self.config / "images"
            source.mkdir()
            shutil.copyfile(DATA / OBJECT_MODEL, self.config / OBJECT_MODEL)
            for color in ("red", "blue"):
                Image.new("RGB", (96, 96), color).save(source / f"{color}.png")
            catalog = Catalog(self.config)
            catalog.scan([source], lambda *_: None, Event())
            catalog.db.close()
            # An uncached file sorts first. Existing results must still be searchable
            # while analysis is in flight, and Stop must work before inference ends.
            Image.new("RGB", (96, 96), "green").save(source / "a.png")
            Image.new("RGB", (96, 96), "white").save(source / "b.png")
            started = Event()
            release = Event()
            original = Catalog.analyze_image

            def held_analysis(catalog, media, path, pool, stop):
                started.set()
                release.wait(15)
                original(catalog, media, path, pool, stop)

            with patch.object(Catalog, "analyze_image", held_analysis):
                w = self.open_window([str(source)])
                self.wait_for(started.is_set)
                self.assertTrue(w.scanning)
                self.assertEqual(w.activity.bar.maximum(), 2)
                self.assertEqual(w.activity.bar.value(), 0)
                self.assertEqual(w.scan_job.task.stage, "Indexing images")
                self.assertTrue(w.activity.status.text())
                for control in (
                    w.grid,
                    w.search,
                    w.labels,
                    w.cast,
                    w.frame_analysis.frame_count,

                    w.activity.cancel,
                ):
                    self.assertTrue(control.isEnabled())
                self.assertFalse(w.sources.refresh_media.isEnabled())
                self.assertEqual(len(w.grid.cards.items), 2)
                status = w.activity.status.text()
                w.sort.setCurrentText("Brightness")
                w.sort.activated.emit(w.sort.currentIndex())
                self.wait_for(lambda: w.last_query.order == "Brightness")
                self.assertEqual(w.activity.status.text(), status)
                self.assertEqual(w.activity.bar.maximum(), 2)
                self.assertEqual(w.activity.bar.value(), 0)
                w.restore_order()
                self.wait_for(lambda: w.last_query.order == "Name")
                w.search.setText("red.png")
                self.wait_for(lambda: len(w.grid.cards.items) == 1)
                self.assertEqual(w.grid.cards.items[0]["title"], "red.png")
                w.search.clear()
                self.wait_for(lambda: len(w.grid.cards.items) == 2)
                w.grid.setCurrentIndex(w.grid.cards.index(1))
                w.activity.cancel.click()
                release.set()
                self.wait_for(lambda: not w.scanning and len(w.grid.cards.items) == 3)
                self.assertEqual(w.grid.current()["title"], "red.png")
                self.assertIn("Media refresh stopped", w.activity.status.text())
                w.close()

            with patch("footagefinder.workers.ScanManager") as manager:
                w = self.open_window([])
                manager.assert_not_called()
            self.assertFalse(w.scanning)
            self.assertFalse(w.sources.stop.isEnabled())
            self.assertTrue(w.sources.refresh_media.isEnabled())
            self.assertEqual(len(w.grid.cards.items), 3)
            w.sources.refresh_media.click()
            self.wait_for(lambda: not w.scanning and len(w.grid.cards.items) == 4)
            self.assertIn("3 reused", w.activity.status.text())
            w.sources.refresh_media.click()
            self.wait_for(lambda: not w.scanning)
            self.assertIn("0 updated", w.activity.status.text())
            self.assertIn("4 reused", w.activity.status.text())
            w.close()

    def test_recent_media_load_rate(self):
        rate = LoadRate()
        self.assertEqual(rate.status(100, 240, 0), "")
        self.assertEqual(rate.status(102, 240, 10), "0.2 files/s, 0:11:30 remaining")
        for timestamp, done in enumerate(range(104, 114, 2), 11):
            rate.status(done, 240, timestamp)
        self.assertEqual(rate.status(114, 240, 16), "2 files/s, 0:01:03 remaining")

    def test_batch_rate_after_delayed_ui_delivery(self):
        rate = LoadRate()
        with patch("footagefinder.activity.monotonic", return_value=100):
            self.assertEqual(rate.status(60, 120, 1), "")
            self.assertEqual(rate.status(75, 120, 6), "3 files/s, 0:00:15 remaining")
            self.assertEqual(rate.status(90, 120, 11), "3 files/s, 0:00:10 remaining")

    def test_restore_sort_and_regroup_keep_background_queue(self):
        self.use_local_tasks()
        first = self.open_window([str(self.sample_library())])
        self.wait_for(lambda: not first.scanning)
        first.close()
        w = Window([], data=self.config, config=self.config)
        self.addCleanup(w.close)
        w.setAttribute(Qt.WA_DontShowOnScreen)
        activity = w.activity
        restore = w.restore_job
        self.assertIn(restore, activity.active)
        queue = Job("Background work", background=True)
        activity.begin(queue)
        activity.update_task(queue, 2, 8)
        w.show()
        self.wait_for(lambda: w.last_query is not None)
        self.assertEqual((restore.task.done, restore.task.total), (3, 3))
        self.assertNotIn(restore, activity.active)
        started, release = Event(), Event()
        self.addCleanup(release.set)
        original = Library.regroup

        def hold(library, distance):
            if distance == 31:
                started.set()
                release.wait(10)
            original(library, distance)

        with patch.object(Library, "regroup", hold):
            w.distance.setValue(31)
            self.wait_for(started.is_set)
            older = w.regroup_job
            w.distance.setValue(32)
            self.wait_for(lambda: w.regroup_job is not None and w.regroup_job is not older)
            latest = w.regroup_job
            self.assertNotIn(older, activity.active)
            for order in ("Newest", "Hue"):
                w.sort.setCurrentText(order)
                w.sort.activated.emit(w.sort.currentIndex())
            self.assertIn(latest, activity.active)
            self.assertIn(w.sort_job, activity.active)
            self.assertIs(activity.controls[2].job, queue)
            self.assertEqual(activity.bars[2].value(), 2)
            before = activity.status.text()
            w.deleted(lambda _: None, 1, 2)
            self.assertEqual(activity.status.text(), before)
            self.assertIn("1 moved to Recycle Bin", activity.output.toPlainText())
            release.set()
            self.wait_for(lambda: w.regroup_job is None and w.sort_trace is None)
        self.assertEqual(w.last_query.order, "Hue")
        self.assertEqual(w.worker.library.distance, 32)
        self.assertEqual(list(activity.active), [queue])
        self.assertIs(activity.controls[0].job, queue)
        self.assertEqual((activity.bar.value(), activity.bar.maximum()), (2, 8))
        activity.finish(queue)

    def test_manual_display_on_empty_launch_and_catalog_restore(self):
        self.use_local_tasks()
        source = self.sample_library()
        empty = self.tray_window(self.config)
        self.assertTrue(empty.update_display.isEnabled())
        scans = QSignalSpy(empty.scanRequested)
        publications = QSignalSpy(empty.updateDisplayRequested)
        empty.update_display.click()
        self.app.processEvents()
        self.assertEqual(empty.grid.cards.rowCount(), 0)
        self.assertEqual(scans.count(), 0)
        self.assertEqual(publications.count(), 0)
        empty.close()

        populated = self.open_window([str(source)])
        self.wait_for(lambda: not populated.scanning and populated.grid.cards.rowCount() == 3)
        populated.close()
        restored = self.open_window([])
        scans = QSignalSpy(restored.scanRequested)
        queries = QSignalSpy(restored.queryRequested)
        for count in (1, 2):
            self.assertTrue(restored.update_display.isEnabled())
            restored.update_display.click()
            self.wait_for(lambda: queries.count() == count and restored.pending_grid_stop is None,
                          update_display=False)
            self.assertEqual(restored.grid.cards.rowCount(), 3)
        self.assertEqual(scans.count(), 0)

    def test_update_display_applies_pending_changes_once(self):
        self.use_local_tasks()
        source = self.sample_library()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        self.assertTrue(w.update_display.isEnabled())
        Image.new("RGB", (64, 64), "blue").save(source / "extra.png")
        batches = QSignalSpy(w.indexer.batch)
        queries = QSignalSpy(w.queryRequested)
        w.sources.refresh_media.click()
        self.wait_for(lambda: not w.scanning and w.update_display.isEnabled(), update_display=False)
        self.assertEqual(w.grid.cards.rowCount(), 3)
        self.assertEqual((batches.count(), queries.count()), (0, 0))
        w.update_display.click()
        self.wait_for(lambda: w.grid.cards.rowCount() == 4, update_display=False)
        self.assertTrue(w.update_display.isEnabled())
        self.assertEqual((batches.count(), queries.count()), (1, 1))
        w.sources.refresh_media.click()
        self.wait_for(lambda: not w.scanning, update_display=False)
        self.assertTrue(w.update_display.isEnabled())
        Image.new("RGB", (64, 64), "green").save(source / "another.png")
        w.sources.refresh_media.click()
        w.scan_job.paused = True
        w.sort.setCurrentText("Name")
        w.sort.activated.emit(w.sort.currentIndex())
        self.assertTrue(w.update_display.isEnabled())
        w.update_display.click()
        self.wait_for(lambda: w.last_query.order == "Name", update_display=False)
        self.assertTrue(w.scanning)
        self.assertTrue(w.update_display.isEnabled())
        w.scan_job.paused = False
        self.wait_for(lambda: not w.scanning and w.update_display.isEnabled(), update_display=False)
        self.assertEqual(w.grid.cards.rowCount(), 4)
        w.update_display.click()
        self.wait_for(lambda: w.grid.cards.rowCount() == 5, update_display=False)
        self.assertTrue(w.update_display.isEnabled())

    def test_rescan_reuses_visual_neighbors_on_display_update(self):
        self.use_local_tasks()
        source = self.sample_library()
        w = self.open_window([str(source)])
        w.enable_clusters.click()
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        w.sort.setCurrentText("Visual clusters")
        w.sort.activated.emit(w.sort.currentIndex())
        self.wait_for(lambda: w.last_query.order == "Visual clusters")
        original = w.worker.library
        Image.new("RGB", (64, 64), "blue").save(source / "0.png")
        with patch("footagefinder.search.squared_distances", wraps=squared_distances) as distances:
            w.sources.refresh_media.click()
            self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 4)
        self.assertIs(w.worker.library, original)
        self.assertIs(w.worker.library.visual_neighbors, original.visual_neighbors)
        comparisons = sum(len(call.args[0]) * len(call.args[1]) for call in distances.call_args_list)
        self.assertEqual(comparisons, 4**2 - 3**2)

    def test_display_clusters_only_compares_filtered_grid_items(self):
        w = self.open_window([str(self.sample_library())])
        w.enable_clusters.click()
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        w.search.setText("1.jpg")
        self.wait_for(lambda: w.grid.cards.rowCount() == 1)
        display = "Visual cluster (display)"
        self.assertEqual(w.sort.findText(display), w.sort.findText("Visual clusters") + 1)
        with patch("footagefinder.search.squared_distances", wraps=squared_distances) as distances:
            w.sort.setCurrentText(display)
            w.sort.activated.emit(w.sort.currentIndex())
            self.wait_for(lambda: w.last_query.order == display)
            self.assertEqual([(len(a.args[0]), len(a.args[1])) for a in distances.call_args_list], [(1, 1)])
            self.assertEqual(w.grid.cards.items[0]["caption"], "Ungrouped")
            distances.reset_mock()
            w.search.setText("no matching filename")
            self.wait_for(lambda: w.grid.cards.rowCount() == 0)
            distances.assert_not_called()
            w.search.clear()
            self.wait_for(lambda: w.grid.cards.rowCount() == 3)
            self.assertEqual(w.worker.library.visual_neighbors.matrix.shape[0], 3)

    def test_scan_batches_display_pending_visual_sort_before_catching_up(self):
        w = self.open_window([str(self.sample_library())])
        w.enable_clusters.click()
        self.wait_for(lambda: not w.scanning)
        w.search.setText("no matching filename")
        self.wait_for(lambda: w.grid.cards.rowCount() == 0)
        w.search.clear()
        w.timer.stop()
        w.sort.setCurrentText("Visual clusters")
        displayed = []
        display = w.display_items

        def record(items, *args, **kwargs):
            display(items, *args, **kwargs)
            displayed.append((w.last_query, w.grid.cards.rowCount()))

        with patch.object(w, "display_items", record):
            first = w.refresh()
            for _ in range(5):
                self.assertIs(w.refresh(from_batch=True), first)
            self.wait_for(lambda: len(displayed) >= 2)
        self.assertIs(displayed[0][0], first)
        self.assertIsNot(displayed[1][0], first)
        self.assertEqual([count for _, count in displayed], [3, 3])

    def test_sort_activity_tracks_latest_request(self):
        w = self.open_window([str(self.sample_library())])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning)
        started, release = Event(), Event()
        self.addCleanup(release.set)
        search = Library.search

        def hold_sort(library, query):
            if query.order == "Hue":
                query.work.begin_phase("Sorting", 100)
                query.work.done = 25
                started.set()
                release.wait(15)
            return search(library, query)

        def select(order):
            w.sort.setCurrentText(order)
            w.sort.activated.emit(w.sort.currentIndex())

        with patch.object(Library, "search", hold_sort):
            select("Newest")
            first = w.sort_trace.id
            select("Hue")
            latest = w.sort_trace.id
            self.wait_for(started.is_set)
            self.app.processEvents()
            w.activity.display()
            row = next(i for i, controls in enumerate(w.activity.controls) if controls.job is w.sort_job)
            self.assertEqual(w.activity.bars[row].maximum(), 100)
            self.assertEqual(w.activity.bars[row].value(), 25)
            self.assertIn("remaining", w.activity.labels[row].text())
            self.assertEqual(w.activity.status.text(), "Sorting")
            self.assertEqual(w.sort_job.task.total, 2)
            self.assertEqual(w.grid.viewport().cursor().shape(), Qt.BusyCursor)
            self.assertEqual(w.last_query.order, "Default")
            release.set()
            self.wait_for(lambda: w.last_query.order == "Hue")

        self.assertEqual(w.activity.status.text(), "Sort complete")
        self.assertEqual(w.activity.bar.value(), w.activity.bar.maximum())
        self.assertNotEqual(w.sort.cursor().shape(), Qt.BusyCursor)
        self.assertNotEqual(w.grid.viewport().cursor().shape(), Qt.BusyCursor)
        output = "\n".join(w.activity.diagnostics)
        self.assertEqual(first, latest)
        self.assertIn(f"Sort id={latest} start", output)
        self.assertIn(f"Sort id={latest} result=complete run_ms=", output)

    def test_sort_queue_buttons(self):
        w = self.open_window([str(self.sample_library())])
        self.wait_for(lambda: not w.scanning and not w.pending_display_data
                      and w.pending_grid_stop is None)
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        search = Library.search
        orders = []

        def run(library, query):
            if query.work:
                orders.append(query.order)
                query.work.begin_phase("Sorting", len(library.items))
                entered.set()
                release.wait(10)
            return search(library, query)

        def select(order):
            w.sort.setCurrentText(order)
            w.sort.activated.emit(w.sort.currentIndex())

        with patch.object(Library, "search", run):
            select("Newest")
            self.wait_for(entered.is_set)
            controls = next(c for c in w.activity.controls if c.job is w.sort_job)
            controls.pause.click()
            select("Hue")
            release.set()
            self.assertTrue(w.sort_job.current.paused)
            self.assertEqual(orders, ["Newest"])
            controls.pause.click()
            self.wait_for(lambda: w.sort_trace is None)
            self.assertEqual(orders, ["Newest", "Hue"])
            for button in ("clear", "stop"):
                entered.clear()
                release.clear()
                select("Brightness")
                self.wait_for(entered.is_set)
                controls = next(c for c in w.activity.controls if c.job is w.sort_job)
                select("Largest")
                getattr(controls, button).click()
                release.set()
                self.wait_for(lambda: w.sort_trace is None)
                self.assertEqual(w.last_query.order, "Brightness")
                self.assertNotIn("Largest", orders)

    def test_waiting_catalog_sort_controls(self):
        from footagefinder.workers import Worker

        root = self.sample_library()
        catalog = Catalog(self.config)
        with catalog.db:
            catalog.db.executemany("INSERT INTO files VALUES(?,1,1,1)",
                                   ((str(root / f"extra-{i}.jpg"),) for i in range(8192)))
        catalog.db.close()
        w = self.open_window([str(root)], refresh=False)
        self.wait_for(lambda: w.catalog_browsing and len(w.grid.matches) == 8195)
        original = Worker.read_catalog_page
        for action in ("stop", "clear", "resume"):
            with self.subTest(action=action):
                entered, release = Event(), Event()

                def hold(worker, *args):
                    entered.set()
                    release.wait(15)
                    return original(worker, *args)

                with patch.object(Worker, "read_catalog_page", hold):
                    w.search.setText(action)
                    self.wait_for(entered.is_set)
                    job = w.auto_sort
                    self.wait_for(lambda: job in w.activity.active)
                    controls = next(c for c in w.activity.controls if c.job is job)
                    self.assertTrue(controls.isVisible())
                    self.assertEqual(job.task.step[0], "Waiting for catalog")
                    controls.pause.click()
                    work = job.current
                    self.assertTrue(work.paused)
                    if action == "resume":
                        controls.pause.click()
                        self.assertFalse(work.paused)
                    else:
                        getattr(controls, action).click()
                        self.assertTrue(work.cancelled())
                        self.assertNotIn(job, w.activity.active)
                    release.set()
                    self.wait_for(lambda: job is not w.auto_sort)
                w.search.clear()
                self.wait_for(lambda: len(w.grid.matches) == 8195 and w.pending_grid_stop is None)

    def test_clustering_queue_buttons(self):
        w = self.open_window([str(self.sample_library())])
        first, second, third = [WorkItem("Clustering", w.stop, 2) for _ in range(3)]
        w.group_started(w.stop, first, 2)
        controls = next(c for c in w.activity.controls if c.job is w.group_queue)
        controls.pause.click()
        w.group_started(w.stop, second, 2)
        w.group_finished(first, 2, True)
        self.assertFalse(second.ready.is_set())
        controls.pause.click()
        self.assertTrue(second.start())
        w.group_started(w.stop, third, 2)
        controls.clear.click()
        self.assertFalse(third.start())
        self.assertFalse(second.stopped())
        controls.stop.click()
        self.assertTrue(second.stopped())
        w.group_finished(second, 2, False)
        w.group_finished(third, 2, False)
        self.assertIsNone(w.group_queue)
        self.assertFalse(w.group_jobs)

    def test_restore_reports_loaded_rows_and_ignores_superseded_progress(self):
        source = self.sample_library()
        catalog = Catalog(self.config)
        with catalog.db:
            catalog.db.executemany("INSERT INTO files VALUES(?,?,?,?)",
                                   ((str(source / f"extra-{i}.jpg"), 16, 0, 1) for i in range(600)))
            catalog.db.executemany("INSERT INTO objects(media,seconds,model,label,score) VALUES(1,0,?,?,?)",
                                   ((OBJECT_MODEL, "car", 0.9) for _ in range(3000)))
        catalog.db.close()
        w = Window([str(source)], data=self.config, config=self.config)
        self.addCleanup(w.close)
        progress = QSignalSpy(w.worker.restore_progress)
        scans = QSignalSpy(w.scanRequested)
        self.wait_for(lambda: w.restore_job is None and w.grid.cards.rowCount() == 384)
        events = [progress.at(i) for i in range(progress.count())]
        counts = [count for _, stage, count, _ in events if stage == "Loading saved media"]
        self.assertEqual(counts, sorted(counts))
        self.assertEqual((counts[0], counts[-1]), (0, 603))
        self.assertEqual(events[-1][1], "Preparing filters")
        labels = [n for _, stage, n, _ in events if stage == "Reading saved object labels"]
        self.assertEqual((labels[0], labels[-1]), (0, 3000))
        self.assertTrue(any(0 < n < 3000 for n in labels))
        for name in ("faces", "skin samples", "hair samples", "object labels"):
            self.assertIn(f"Reading saved {name} completed", w.activity.output.toPlainText())
        old = w.stop
        w.restore_sources()
        w.catalog_restore_progress(old, "Loading saved media", 500, monotonic())
        self.assertEqual(w.restore_job.task.done, 0)
        self.wait_for(lambda: w.restore_job is None)
        self.assertEqual(scans.count(), 0)

    def test_stopping_zero_work_removes_only_its_activity(self):
        w = self.open_window([str(self.sample_library())])
        self.wait_for(lambda: not w.scanning)
        dock = w.activity
        for concurrent in (False, True):
            job = dock.observe("Catalog restore", "Loading saved media")
            dock.update_task(job, 0, 107733)
            dock.set_status(job, "Loading saved media")
            if concurrent:
                other = dock.observe("Other job", "Processing")
                dock.update_task(other, 3, 4)
                dock.set_status(other, "Other status")
            job.stop()
            dock.finish(job)
            self.assertIn("Catalog restore Stopped 0/107733", dock.output.toPlainText())
            if concurrent:
                self.assertEqual(dock.status.text(), "Other status")
                self.assertEqual([bar.value() for bar in dock.bars if not bar.isHidden()], [3])
                dock.finish(other)
            else:
                self.assertEqual(dock.status.text(), "")
                self.assertTrue(all(widget.isHidden() for widget in [*dock.labels, *dock.bars, *dock.controls]))
        job = dock.observe("Catalog restore", "Loading saved media")
        dock.update_task(job, 1, 107733)
        self.assertIn("<1%", dock.bar.text())
        job.stop()
        dock.finish(job)
        self.assertFalse(dock.bar.isHidden())

    def test_search_history_popup_and_preferences(self):
        source = self.sample_library()
        w = self.open_window([str(source)], refresh=False)
        field = w.search
        from PySide6.QtWidgets import QToolButton
        buttons = {b.accessibleName(): b for b in field.findChildren(QToolButton)}
        arrow = buttons["Show recent searches"]
        close = buttons["Dismiss recent searches"]
        self.assertLess(arrow.x(), close.x())
        queries = ['"1.jpg" OR "2.jpg"', '3.jpg']
        for query in queries:
            field.setFocus()
            field.selectAll()
            QTest.keyClicks(field, query)
            QTest.keyClick(field, Qt.Key_Return)
        self.assertEqual(field.history.stringList(), queries[::-1])
        arrow.click()
        popup = field.suggestions.popup()
        self.assertTrue(popup.isVisible())
        QTest.keyClick(popup, Qt.Key_Escape)
        self.assertFalse(popup.isVisible())
        self.assertEqual(field.text(), queries[1])
        field.selectAll()
        QTest.keyClicks(field, "1.jp")
        self.assertTrue(popup.isVisible())
        self.assertEqual(field.suggestions.completionCount(), 1)
        QTest.keyClick(popup, Qt.Key_Down)
        QTest.keyClick(popup, Qt.Key_Return)
        self.assertEqual(field.text(), queries[0])
        self.wait_for(lambda: len(w.grid.matches) == 2)
        self.assertEqual(field.history.stringList(), queries)
        arrow.click()
        QTest.mouseClick(close, Qt.LeftButton)
        self.assertFalse(popup.isVisible())
        self.assertEqual(field.text(), queries[0])
        arrow.click()
        second = popup.model().index(1, 0)
        QTest.mouseClick(popup.viewport(), Qt.LeftButton, pos=popup.visualRect(second).center())
        self.assertEqual(field.text(), queries[1])
        self.assertEqual(field.history.stringList(), queries[::-1])
        w.close()
        w = self.open_window([], refresh=False)
        field = w.search
        self.assertEqual(field.history.stringList(), queries[::-1])
        settings = ApplicationSettings(w)
        self.assertEqual(settings.history_limit.value(), 100)
        settings.history_limit.setValue(1)
        settings.accept()
        self.assertEqual(field.history.stringList(), queries[1:])
        before = (field.text(), w.latest_query)
        settings = ApplicationSettings(w)
        settings.clear_searches.click()
        self.assertEqual(field.history.stringList(), [])
        self.assertEqual((field.text(), w.latest_query), before)
        self.assertEqual(w.preference("search/history", []), [])
        self.assertEqual(w.preference("search/historyLimit", 100), 1)
        settings.reject()

    def test_follow_live_activity_log(self):
        w = self.open_window([str(self.sample_library())], refresh=False)
        dock = w.activity
        bar = dock.output.verticalScrollBar()
        stream = QTimer(dock)
        stream.timeout.connect(lambda: dock.log("stream entry"))
        stream.start(5)
        self.addCleanup(stream.stop)
        self.wait_for(lambda: bar.maximum() > 10)
        self.assertTrue(dock.follow.isChecked())
        self.assertEqual(bar.value(), bar.maximum())
        bar.triggerAction(bar.SliderAction.SliderPageStepSub)
        self.assertFalse(dock.follow.isChecked())
        position, end = bar.value(), bar.maximum()
        self.wait_for(lambda: bar.maximum() >= end + 3)
        self.assertEqual(bar.value(), position)
        dock.follow.click()
        self.assertEqual(bar.value(), bar.maximum())
        dock.follow.click()
        position = bar.value()
        self.wait_for(lambda: bar.maximum() >= position + 3)
        self.assertEqual(bar.value(), position)

    def test_activity_dock(self):
        w = self.open_window([str(self.sample_library())])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning)
        dock = w.activity
        self.assertEqual(w.windowTitle(), f"FootageFinder v{version('footagefinder')}")
        self.assertEqual(w.dockWidgetArea(dock), Qt.BottomDockWidgetArea)
        self.assertEqual([bar for bar in w.findChildren(QProgressBar) if bar.isVisible()], [dock.bar])
        self.assertEqual(dock.bar.text(), "0 / 0")
        output = "\n".join(dock.diagnostics)
        self.assertIn(f"Media refresh id={w.scan_trace.id} start sources=1", output)
        self.assertIn("start sources=1", output)
        self.assertIn("plan total=3 cached=3 pending=0", output)
        self.assertIn("result=complete processed=3/3 updated=0 reused=3 unprocessed=0 run_ms=", output)
        with patch("footagefinder.activity.QApplication") as app:
            dock.copy.click()
            app.clipboard().setText.assert_called_once_with(dock.output.toPlainText())
            self.assertNotIn("run_ms=", dock.output.toPlainText())
            dock.copy.actions()[0].trigger()
            app.clipboard().setText.assert_called_with(output)
        dock.clear.click()
        self.assertEqual(dock.output.toPlainText(), "")
        self.assertEqual(dock.status.text(), "")
        self.assertEqual(dock.bar.text(), "")
        for outcome in ("Completed", "Stopped", "Cleared"):
            job = Job("Index")
            dock.begin(job)
            dock.update_task(job, 2, 4)
            dock.clear.click()
            self.assertEqual((dock.bar.value(), dock.bar.maximum()), (2, 4))
            self.assertIs(dock.controls[0].job, job)
            dock.finish(job, outcome)
            dock.output.clear()
            dock.clear.click()
            self.assertEqual((dock.status.text(), dock.bar.text()), ("", ""))
            self.assertEqual(dock.bar.accessibleName(), "Activity progress")
        dock.toggleViewAction().trigger()
        self.assertFalse(dock.isVisible())
        dock.toggleViewAction().trigger()
        self.assertTrue(dock.isVisible())

    def sample_library(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "images"
        source.mkdir()
        catalog = Catalog(self.config)
        for i, palette in enumerate(
            ("[[255,0,0],[0,0,255]]", "[[255,0,0]]", "[[0,0,255]]"), 1
        ):
            path = source / f"{i}.jpg"
            blob = jpeg(Image.new("RGB", (64, 64), "red"))
            path.write_bytes(blob)
            catalog.db.execute(
                """INSERT INTO media(id,kind,width,height,thumb,palette,features)
                VALUES(?,'Image',64,64,?,?,?)""",
                (i, blob, palette, np.eye(1, 219, int(i == 3), dtype="f").tobytes()),
            )
            catalog.db.execute(
                "INSERT INTO files VALUES(?,?,?,?)",
                (str(path.resolve()), len(blob), path.stat().st_mtime_ns, i),
            )
            catalog.db.execute(
                "INSERT INTO object_runs VALUES(?,?,0)", (i, OBJECT_MODEL)
            )
        catalog.db.commit()
        catalog.db.close()
        return source

    def test_cluster_switch_suspends_sort_filters_and_borders(self):
        source = self.sample_library()
        w = self.open_window([str(source)], refresh=False)
        self.assertFalse(w.enable_clusters.isChecked())
        with patch("footagefinder.search.VisualGroups") as build:
            w.tabs.setCurrentWidget(w.groups)
            w.enable_clusters.click()
            w.reset.click()
            self.wait_for(lambda: w.last_query is w.latest_query and w.last_query.show_groups)
            build.assert_not_called()
        w.cluster_borders.click()
        w.controls["Min. neighbors"].setValue(2)
        w.cluster()
        self.wait_for(lambda: w.last_query.order == "Visual clusters")
        w.groups.toggle("ungrouped", True)
        self.wait_for(lambda: w.grid.cards.rowCount() == 2)
        with patch("footagefinder.search.VisualGroups") as build:
            w.sort.setCurrentText("Default")
            w.change_order()
            self.wait_for(lambda: w.last_query.order == "Default")
            self.assertEqual(w.grid.cards.rowCount(), 2)
            w.cluster()
            self.wait_for(lambda: w.last_query.order == "Visual clusters")
            w.enable_clusters.click()
            self.wait_for(lambda: w.last_query.order == "Default" and w.grid.cards.rowCount() == 3)
            self.assertEqual(w.groups.excluded, {"ungrouped"})
            self.assertFalse(w.grid.cluster_borders)
            w.close()
            restored = self.open_window([], refresh=False)
            self.assertFalse(restored.enable_clusters.isChecked())
            self.assertEqual(restored.sort.currentText(), "Default")
            self.assertEqual(restored.groups.excluded, {"ungrouped"})
            self.assertEqual(restored.grid.cards.rowCount(), 3)
            build.assert_not_called()
        restored.enable_clusters.click()
        self.wait_for(lambda: restored.last_query.order == "Visual clusters")
        self.assertEqual(restored.grid.cards.rowCount(), 2)
        self.assertTrue(restored.grid.cluster_borders)

    def test_default_cancels_active_and_queued_cluster_sort(self):
        w = self.open_window([str(self.sample_library())], refresh=False)
        w.enable_clusters.click()
        started = Event()
        def hold(items, features, query, weights, cache):
            started.set()
            self.assertTrue(query.work.canceled.wait(5))

        with patch("footagefinder.search.VisualGroups", side_effect=hold) as build:
            w.cluster()
            self.wait_for(started.is_set)
            w.sort.setCurrentText("Visual cluster (display)")
            w.change_order()
            w.sort.setCurrentText("Default")
            w.change_order()
            self.wait_for(lambda: w.last_query is w.latest_query and w.pending_grid_stop is None)
            self.assertEqual(w.last_query.order, "Default")
            self.assertEqual(build.call_count, 1)
            self.assertIsNone(w.sort_trace)
            self.assertEqual(w.grid.cards.rowCount(), 3)

    def test_saved_grouping_reuses_hierarchy_and_cluster_scope(self):
        from footagefinder.search import face_tree
        source = self.sample_library()
        db = Catalog(self.config).db
        with db:
            for i in range(4, 1204):
                db.execute("""INSERT INTO media(id,kind,width,height,thumb,palette,features)
                    SELECT ?,kind,width,height,thumb,palette,features FROM media WHERE id=?""", (i, 1+i%3))
                db.execute("INSERT INTO files VALUES(?,?,?,?)", (str(source / f"saved-{i}.jpg"), 128, i, i))
                db.execute("""INSERT INTO faces(media,seconds,score,crop,embedding)
                    SELECT id,0,1,thumb,? FROM media WHERE id=?""", (np.eye(2, dtype="f")[i%2].tobytes(), i))
        db.close()
        with (patch("footagefinder.workers.face_tree", wraps=face_tree) as trees,
              patch("footagefinder.search.squared_distances", wraps=squared_distances) as neighbors,
              patch.object(ScanTasks, "faces") as detect):
            w = self.open_window([str(source)], refresh=False)
            self.wait_for(lambda: len(w.identities) == 2)
            w.enable_clusters.click()
            w.cluster()
            self.wait_for(lambda: w.last_query.order == "Visual clusters")
            order = [(i["path"], i.get("cluster_key")) for i in w.grid.cards.items]
            self.assertGreater(neighbors.call_count, 0)
            w.close()
            neighbors.reset_mock()
            restored = self.open_window([], refresh=False)
            self.assertEqual(order, [(i["path"], i.get("cluster_key")) for i in restored.grid.cards.items])
            self.assertEqual(len(restored.identities), 2)
            restored.tabs.setCurrentWidget(restored.casting_panel)
            restored.distance.setValue(40)
            restored.search.setText("saved-12")
            self.wait_for(lambda: restored.last_query.text == "saved-12")
            restored.search.clear()
            self.wait_for(lambda: len(restored.grid.matches) == 1203)
            restored.regroup_button.click()
            restored.close()
            db = Catalog(self.config).db
            with db:
                db.execute("""INSERT INTO faces(media,seconds,score,crop,embedding)
                    SELECT id,0,1,thumb,? FROM media WHERE id=1""", (np.float32([0, 1]).tobytes(),))
            db.close()
            updated = self.open_window([], refresh=False)
            self.wait_for(lambda: len(updated.identities) == 2 and trees.call_count == 2)
            self.assertEqual(sum(identity["count"] for identity in updated.identities), 1201)
            neighbors.assert_not_called()
            detect.assert_not_called()


    def test_group_similarity_controls(self):
        w = self.open_window([str(self.sample_library())])
        w.enable_clusters.click()
        self.addCleanup(w.close)
        w.tabs.setCurrentWidget(w.groups)
        self.assertTrue(w.controls["Radius"].isVisible())
        radius = w.controls["Radius"]
        self.assertEqual((radius.minimum(), radius.maximum()), (1, 20000))
        radius.setValue(1)
        QTest.keyClick(radius, Qt.Key_Right)
        self.assertEqual(w.radius_value.text(), "0.0002")
        radius.setValue(20000)
        self.assertEqual(w.radius_value.text(), "2.0000")
        radius.setValue(2500)
        self.assertFalse(w.controls["RGB"].isVisible())
        w.weight_toggle.click()
        self.assertTrue(w.controls["RGB"].isVisible())
        w.grid.setCurrentIndex(w.grid.cards.index(0))
        w.similar.click()
        self.wait_for(lambda: w.grid.cards.items[0]["caption"].startswith("Distance"))
        w.controls["RGB"].setValue(1.25)
        self.wait_for(lambda: w.last_query.weights[0] == 1.25)
        self.assertEqual(w.last_query.reference, 1)
        self.assertTrue(w.last_query.show_groups)
        w.close()
        restored = self.open_window([])
        self.addCleanup(restored.close)
        self.assertEqual(restored.controls["RGB"].value(), 1.25)

    def test_cluster_actions_use_visible_members_and_keep_other_selections(self):
        source = self.sample_library()
        catalog = Catalog(self.config)
        with catalog.db:
            for i in range(4, 84):
                shutil.copyfile(source / "1.jpg", source / f"visible-{i}.jpg")
                catalog.db.execute("""INSERT INTO media(id,kind,width,height,thumb,palette,features)
                    SELECT ?,kind,width,height,thumb,palette,features FROM media WHERE id=?""",
                                   (i, 1 if i < 44 else 3))
                catalog.db.execute("INSERT INTO files VALUES(?,1,1,?)", (str(source / f"visible-{i}.jpg"), i))
        catalog.db.close()
        w = self.open_window([str(source)], refresh=False)
        w.enable_clusters.click()
        w.grid.setFixedSize(480, 300)
        w.search.setText("visible-")
        w.controls["Min. neighbors"].setValue(2)
        self.assertFalse(w.cluster_borders.isChecked())
        w.cluster_borders.click()
        grid = w.grid

        def trigger(label):
            grid.scrollTo(grid.cards.index(0))
            point = grid.visualRect(grid.cards.index(0)).center()
            QTest.mouseClick(grid.viewport(), Qt.RightButton, Qt.NoModifier, point)
            w.media_menu(point)
            menu = self.app.activePopupWidget()
            cluster = next(a.menu() for a in menu.actions() if a.text() == "Cluster")
            next(a for a in cluster.actions() if a.text() == label).trigger()
            menu.close()

        for order in ("Visual clusters", "Visual cluster (display)"):
            w.sort.setCurrentText(order)
            w.sort.activated.emit(w.sort.currentIndex())
            self.wait_for(lambda: w.last_query.order == order and len(grid.cards.items) == 80)
            key = grid.cards.items[0]["cluster_key"]
            paths = [i["path"] for i in grid.cards.items if i["cluster_key"] == key]
            self.assertEqual(len(paths), 40)
            other = grid.cards.index(79)
            grid.setCurrentIndex(other)
            trigger("Add to selection")
            self.assertEqual(w.select_none.text(), "Select none (41)")
            trigger("Remove from selection")
            self.assertEqual(grid.selectedIndexes(), [other])
            trigger("Copy file paths")
            self.assertEqual(QApplication.clipboard().text().splitlines(), paths)
            trigger("Copy files")
            self.assertEqual([u.toLocalFile() for u in QApplication.clipboard().mimeData().urls()],
                             [Path(p).as_posix() for p in paths])
            QApplication.clipboard().clear()
            trigger("Pack to Folder…")
            dialog = w.findChild(PackToFolderDialog)
            self.assertEqual(dialog.paths, list(map(Path, paths)))
            dialog.reject()
            self.app.sendPostedEvents(dialog, QEvent.DeferredDelete)
            trigger("Select")
            self.assertEqual(w.select_none.text(), "Select none (40)")
            trigger("Include")
            self.wait_for(lambda: [i["path"] for i in grid.cards.items] == paths)
            w.groups.clear_filters()
            self.wait_for(lambda: len(grid.cards.items) == 80)
            trigger("Exclude")
            self.wait_for(lambda: len(grid.cards.items) == 40 and not set(paths).intersection(
                i["path"] for i in grid.cards.items))
            w.groups.clear_filters()
            self.wait_for(lambda: len(grid.cards.items) == 80)
        w.close()
        reopened = self.open_window([], refresh=False)
        self.assertTrue(reopened.cluster_borders.isChecked())

    def test_group_filters_and_rename(self):
        source = self.sample_library()
        w = self.open_window([str(source)])
        w.enable_clusters.click()
        self.addCleanup(w.close)
        panel = w.groups
        w.tabs.setCurrentWidget(panel)
        w.cluster()
        self.wait_for(lambda: panel.model.keys == ["ungrouped"])
        w.controls["Min. neighbors"].setValue(2)
        self.wait_for(lambda: panel.model.keys == ["1", "ungrouped"])
        self.assertEqual(panel.caption("1"), "Cluster 1 (2)")
        viewport = panel.list.viewport()
        point = panel.list.visualRect(panel.model.index(0)).center()
        self.app.sendEvent(
            viewport,
            QContextMenuEvent(
                QContextMenuEvent.Mouse, point, viewport.mapToGlobal(point)
            ),
        )
        menu = self.app.activePopupWidget()
        action, reset = menu.actions()
        self.assertFalse(reset.isEnabled())
        self.assertEqual(action.text(), "Rename Cluster")
        with patch(
            "footagefinder.labels.QInputDialog.getText", return_value=("Sunsets", True)
        ):
            action.trigger()
        menu.close()
        self.wait_for(lambda: panel.caption("1") == "Sunsets (2)")
        QTest.mouseClick(viewport, Qt.LeftButton, Qt.NoModifier, point)
        self.wait_for(lambda: len(w.grid.cards.items) == 2)
        w.invert_all.click()
        self.wait_for(lambda: len(w.grid.cards.items) == 1)
        self.assertEqual(w.grid.cards.items[0]["media"], 3)
        panel.clear.click()
        w.cluster()
        self.wait_for(
            lambda: (
                [i["caption"] for i in w.grid.cards.items]
                == ["Sunsets", "Sunsets", "Ungrouped"]
            )
        )
        w.controls["Radius"].setValue(15000)
        self.wait_for(lambda: panel.caption("1") == "Sunsets (3)")
        w.controls["Radius"].setValue(2500)
        self.wait_for(lambda: panel.caption("1") == "Sunsets (2)")
        panel.toggle("ungrouped", True)
        self.wait_for(lambda: len(w.grid.cards.items) == 2)
        w.close()
        w = self.open_window([])
        self.addCleanup(w.close)
        self.assertEqual(w.groups.excluded, {"ungrouped"})
        self.assertEqual(w.groups.caption("1"), "Sunsets (2)")
        self.assertEqual(len(w.grid.cards.items), 2)
        controls = w.groups.thumbnails
        controls.sort.setCurrentText("Matches")
        controls.thumbnail_size.setCurrentText("Large")
        self.assertEqual(w.groups.excluded, {"ungrouped"})
        self.assertEqual(w.groups.model.keys[0], "1")
        self.assertEqual(w.groups.summary.text(), "1")
        w.groups.save_name("1", w.groups.index["1"], "")
        self.wait_for(lambda: w.groups.caption("1") == "Cluster 1 (2)")
        w.controls["Radius"].setValue(1234)
        w.close()
        settings = QSettings(str(self.config / "settings.ini"), QSettings.IniFormat)
        settings.setValue("panelOrder", ["Groups", "Labels", "Segments"])
        settings.setValue("hiddenPanels", ["Groups"])
        settings.sync()
        migrated = self.open_window([])
        self.assertEqual(migrated.tabs.tabBar().tabData(0), "Clusters")
        self.assertFalse(migrated.tabs.isTabVisible(0))
        self.assertEqual(migrated.controls["Radius"].value(), 1234)
        self.assertEqual(migrated.groups.thumbnails.thumbnail_size.currentText(), "Large")
        self.assertEqual(migrated.groups.thumbnails.sort.currentText(), "Matches")

    def test_auto_detection_only_fills_missing_runs(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "photos"
        source.mkdir()
        Image.new("RGB", (96, 96), "red").save(source / "red.png")
        with patch("footagefinder.catalog.Models") as models:
            detector = models.return_value
            detector.faces.return_value = ()
            detector.objects.return_value = ()
            detector.poses.return_value = ()
            w = self.open_window([str(source)])
            w.enable_faces.setChecked(True)
            self.addCleanup(w.close)
            self.wait_for(lambda: not w.scanning)
            layout = w.sources.scroll.widget().layout()
            faces, labels = w.sources.auto_faces, w.sources.auto_labels
            self.assertEqual((faces.text(), labels.text()), ("Auto Detect Faces", "Auto Detect Labels"))
            poses = w.sources.auto_poses
            self.assertEqual(poses.text(), "Auto Detect Poses")
            self.assertEqual(layout.indexOf(faces), layout.indexOf(w.sources.show_all) - 3 - len(w.sources.auto_detectors))
            self.assertEqual(layout.indexOf(labels), layout.indexOf(faces) + 1)
            self.assertEqual(layout.indexOf(poses), layout.indexOf(labels) + 1)
            for offset, (key, checkbox) in enumerate(w.sources.auto_detectors.items(), 1):
                self.assertEqual(layout.indexOf(checkbox), layout.indexOf(poses) + offset)
                self.assertFalse(checkbox.isChecked(), key)
            self.assertFalse(poses.isChecked())
            self.assertFalse(faces.isChecked())
            self.assertFalse(labels.isChecked())

            def refresh():
                w.sources.refresh_media.click()
                self.wait_for(lambda: not w.scanning)
                return detector.faces.call_count, detector.objects.call_count, detector.poses.call_count

            faces.click()
            self.assertEqual(refresh(), (1, 0, 0))
            faces.click()
            labels.click()
            self.assertEqual(refresh(), (1, 1, 0))
            poses.click()
            self.assertEqual(refresh(), (1, 1, 1))
            faces.click()
            Image.new("RGB", (96, 96), "blue").save(source / "blue.png")
            self.assertEqual(refresh(), (2, 2, 2))
            self.assertEqual(detector.objects.call_args.args[1], OBJECT_MODEL)
            self.assertEqual(detector.poses.call_args.args[1], "yolo11n-pose.onnx")
            self.assertEqual(refresh(), (2, 2, 2))
            w.close()
            w = self.open_window([str(source)])
            self.addCleanup(w.close)
            self.wait_for(lambda: not w.scanning)
            self.assertTrue(w.sources.auto_faces.isChecked())
            self.assertTrue(w.sources.auto_labels.isChecked())
            self.assertTrue(w.sources.auto_poses.isChecked())
            self.assertEqual(refresh(), (2, 2, 2))

    def test_depth_groups_survive_regrouping(self):
        self.use_local_tasks()
        source = self.sample_library()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        depth = self.enterContext(patch.object(
            ScanTasks, "depth", side_effect=lambda path: np.full(18, int(path.stem), np.float32)
        ))
        w.tabs.setCurrentWidget(w.depth)
        w.depth.distance.setValue(0)
        w.depth.run_all.click()
        self.wait_for(lambda: not w.scanning and len(w.depth.index) == 3)
        anchor = w.depth.model.keys[-1]
        w.depth.toggle(anchor, False)
        self.wait_for(lambda: len(w.grid.cards.items) == 1)
        w.depth.distance.setValue(100)
        self.wait_for(lambda: len(w.depth.index) == 1 and len(w.grid.cards.items) == 3)
        w.depth.distance.setValue(0)
        self.wait_for(lambda: len(w.depth.index) == 3 and len(w.grid.cards.items) == 1)
        self.assertEqual(w.depth.included, {anchor})
        self.assertEqual(depth.call_count, 3)

    def test_refresh_configured_detectors_together(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "media"
        source.mkdir()
        write_clip(source / "clip.mp4")
        Image.new("RGB", (96, 96), "red").save(source / "still.png")
        (self.config / SKIN_MODEL).touch()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        (self.config / "parse.onnx").touch()
        w.labels.segment_models.add("parse.onnx")
        w.labels.set_models([OBJECT_MODEL, "parse.onnx"], OBJECT_MODEL)
        w.labels.models_changed.emit()
        pack = self.config / "Twemoji.zip"
        write_pack(pack, "Twemoji")
        w.overlays.import_packs([pack])
        w.overlays.toggle("1f602", False)
        w.sources.auto_labels.click()
        depth = self.enterContext(patch.object(ScanTasks, "depth", return_value=np.ones(18, np.float32)))
        for checkbox in w.sources.auto_detectors.values():
            self.assertTrue(checkbox.isEnabled(), checkbox.text())
            checkbox.click()
        self.enterContext(patch("footagefinder.censorships.ensure_checkpoint"))
        models = self.enterContext(patch("footagefinder.catalog.Models")).return_value
        models.hair_segments.return_value = []
        models.face_segments.return_value = None, []
        models.objects.return_value = []
        audio = self.enterContext(patch.object(ScanTasks, "audio", return_value={}))
        w.sources.refresh_media.click()
        self.wait_for(lambda: not w.scanning)
        self.assertEqual({call.args[1] for call in models.objects.call_args_list},
                         {OBJECT_MODEL, "parse.onnx", "censorships/kitsumed-yolo11m.onnx"})
        self.assertEqual(models.objects.call_count, 6)
        self.assertEqual(models.hair_segments.call_count, 2)
        self.assertEqual(models.face_segments.call_count, 2)
        depth.assert_called_once_with(source / "still.png")
        self.assertEqual(audio.call_args.args[0], source / "clip.mp4")
        audio.assert_called_once()
        catalog = Catalog(self.config)
        self.addCleanup(catalog.db.close)
        self.assertEqual(catalog.db.execute("SELECT count(*) FROM overlay_runs").fetchone()[0], 2)
        w.sources.refresh_media.click()
        self.wait_for(lambda: not w.scanning)
        self.assertEqual(models.objects.call_count, 6)
        self.assertEqual(models.hair_segments.call_count, 2)
        self.assertEqual(models.face_segments.call_count, 2)
        audio.assert_called_once()
        depth.assert_called_once()
        w.audio.labels["Traffic"] = "passing vehicles"
        w.audio.reapply()
        other = next(key for key in w.overlays.variants if key != "1f602")
        w.overlays.toggle(other, True)
        w.sources.refresh_media.click()
        self.wait_for(lambda: not w.scanning)
        self.assertEqual(audio.call_count, 2)
        self.assertIn("passing vehicles", audio.call_args.args[1])
        self.assertEqual(catalog.db.execute("SELECT count(*) FROM overlay_runs").fetchone()[0], 4)
        self.assertEqual(models.objects.call_count, 6)
        self.assertEqual(models.hair_segments.call_count, 2)
        self.assertEqual(models.face_segments.call_count, 2)
        w.close()
        with patch("footagefinder.labels.model_details", return_value=(1, 1, "segment")):
            restored = self.open_window([])
        self.assertTrue(all(check.isChecked() for check in restored.sources.auto_detectors.values()))

    def test_search_reference_preserves_grid(self):
        from footagefinder.search_help import SearchSyntax
        from PySide6.QtWidgets import QTableWidget
        w = self.open_window([str(self.sample_library())], refresh=False)
        w.search.setText('1.jpg OR 2.jpg')
        self.wait_for(lambda: w.grid.cards.rowCount() == 2)
        w.grid.selectAll()
        before = [item["path"] for item in w.grid.selected_items()]
        menu = next(action.menu() for action in w.menuBar().actions() if "Help" in action.text())
        next(action for action in menu.actions() if action.text() == "Search Syntax…").trigger()
        dialog = w.findChild(SearchSyntax)
        table = dialog.findChild(QTableWidget)
        self.assertEqual(table.rowCount(),11)
        self.assertEqual(dialog.windowTitle(),"Search Syntax")
        self.assertTrue(table.cellWidget(0,0).textInteractionFlags() & Qt.TextSelectableByMouse)
        self.assertFalse(dialog.copy.isEnabled())
        QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=table.visualItemRect(table.item(3, 2)).center())
        self.assertTrue(dialog.copy.isEnabled())
        dialog.copy.click()
        self.assertEqual(QApplication.clipboard().text(), '"dark brown"')
        point = table.visualItemRect(table.item(4, 1)).center()
        event = QContextMenuEvent(QContextMenuEvent.Mouse, point, table.viewport().mapToGlobal(point))
        QApplication.sendEvent(table.viewport(), event)
        popup = self.app.activePopupWidget()
        self.assertEqual([row.row() for row in table.selectionModel().selectedRows()], [4])
        action, = popup.actions()
        self.assertEqual(action.text(), "Copy search")
        action.trigger()
        popup.close()
        self.assertEqual(QApplication.clipboard().text(), "(brunette OR brown) AND portrait")
        self.assertTrue(dialog.isVisible())
        table.clearSelection()
        self.assertFalse(dialog.copy.isEnabled())
        dialog.close()
        self.assertEqual(w.search.text(),'1.jpg OR 2.jpg')
        self.assertEqual([item["path"] for item in w.grid.selected_items()],before)

    def test_source_history_is_passive_until_enabled(self):
        self.use_local_tasks()
        source = self.sample_library()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        empty = self.config / "empty"
        removed = self.config / "removed"
        disabled = self.config / "disabled"
        for path in (empty, removed, disabled):
            path.mkdir()
        w.sources.add_folders(list(map(str, (empty, removed, disabled))))
        self.wait_for(lambda: not w.scanning)
        rows = {Path(i.text(w.sources.FOLDER)): i for i in w.sources.source_items()}
        rows[disabled].setCheckState(w.sources.ENABLED, Qt.Unchecked)
        self.wait_for(lambda: not w.scanning)
        w.sources.roots.clearSelection()
        rows[empty].setSelected(True)
        rows[removed].setSelected(True)
        w.sources.remove_folder()
        self.wait_for(lambda: not w.scanning)
        w.close()
        w = self.open_window([])
        self.wait_for(lambda: not w.scanning)
        scans = QSignalSpy(w.scanRequested)
        w.sources.show_all.click()
        self.assertCountEqual(w.sources.folders(), [str(source), str(disabled)])
        self.assertEqual(scans.count(), 0)
        self.assertEqual(w.grid.cards.rowCount(), 3)
        previous = next(i for i in w.sources.all_rows() if i.text(w.sources.FOLDER) == str(empty))
        self.assertIn("Previous source", previous.toolTip(w.sources.FOLDER))
        tree = w.sources.roots
        index = tree.indexFromItem(previous, w.sources.IMAGES)
        tree.scrollTo(index)
        QTest.mouseClick(tree.viewport(), Qt.LeftButton, pos=tree.visualRect(index).center())
        self.assertEqual(previous.text(w.sources.IMAGES), "✓")
        w.sources.set_folder_option([previous], w.sources.IMAGES, Qt.Unchecked)
        self.assertEqual(previous.checkState(w.sources.IMAGES), Qt.Unchecked)
        self.assertEqual(scans.count(), 0)
        previous.setCheckState(w.sources.ENABLED, Qt.Checked)
        self.wait_for(lambda: not w.scanning)
        self.assertIn(empty, w.sources.video_only)
        self.assertEqual(scans.count(), 0)
        w.sources.show_all.click()
        self.assertCountEqual(w.sources.folders(), [str(source), str(empty), str(disabled)])
        self.assertEqual(w.sources.roots.topLevelItemCount(), 3)

    def test_labels_lower_threshold_rescans_legacy_runs(self):
        self.use_local_tasks()
        source = self.sample_library()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        detector = self.enterContext(patch("footagefinder.catalog.Models")).return_value
        detector.objects.return_value = [("Phone", .30, None), ("Tie", .25, None)]
        w.labels.confidence.setValue(25)
        w.labels.run_all.click()
        self.wait_for(lambda: not w.scanning and "Phone" in w.labels.index)
        self.assertNotIn("Tie", w.labels.index)
        w.labels.toggle("Phone", False)
        self.wait_for(lambda: w.grid.cards.rowCount() == 3)
        w.labels.confidence.setValue(35)
        self.wait_for(lambda: w.grid.cards.rowCount() == 0)
        w.labels.confidence.setValue(25)
        self.wait_for(lambda: w.grid.cards.rowCount() == 3)
        self.assertEqual(w.labels.caption("Phone"), "Phone (3)")
        self.assertEqual(detector.objects.call_count, 3)

    def test_source_path_search_and_filtered_bulk_actions(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        photos = self.config / "Photo Library"
        nested = photos / "Imports"
        video = self.config / "Video"
        removed = self.config / "Photos Archive"
        for folder in (nested, video, removed):
            folder.mkdir(parents=True)
        w = self.open_window(list(map(str, (photos, nested, video, removed))))
        self.wait_for(lambda: not w.scanning)
        panel = w.sources
        rows = {Path(i.text(panel.FOLDER)): i for i in panel.source_items()}
        panel.roots.setCurrentItem(rows[removed])
        panel.remove_folder()
        self.wait_for(lambda: not w.scanning)
        panel.roots.setCurrentItem(rows[video])
        roots = panel.enabled_roots()
        changes = QSignalSpy(panel.changed)
        panel.search.setText("pHoTo")
        panel.show_all.click()

        def visible():
            return {Path(item.text(panel.FOLDER)) for item in panel.all_rows() if not item.isHidden()}

        self.assertEqual(visible(), {photos, nested, removed})
        self.assertFalse(rows[video].isSelected())
        self.assertEqual(panel.enabled_roots(), roots)
        self.assertEqual(changes.count(), 0)
        panel.roots.selectAll()
        self.assertEqual({Path(row.text(panel.FOLDER)) for row in panel.roots.selectedItems()}, visible())
        panel.folder_menu(panel.roots.visualItemRect(rows[photos]).center())
        menu = self.app.activePopupWidget()
        next(a for a in menu.actions() if a.text() == "Disable matching").trigger()
        menu.close()
        self.wait_for(lambda: not w.scanning)
        self.assertEqual(set(panel.enabled_roots()), {video})
        self.assertNotIn(str(removed), panel.folders())
        panel.search.setText("PHOTO LIBRARY")
        self.assertEqual(visible(), {photos, nested})
        panel.set_all_sources(Qt.Checked)
        self.wait_for(lambda: not w.scanning)
        self.assertEqual(panel.enabled_roots(), roots)
        panel.search.setText("no matches")
        self.assertEqual(visible(), set())
        panel.search.clear()
        self.assertEqual(visible(), {photos, nested, video, removed})

    def test_source_splitter_resizes_list_and_scrolls_controls(self):
        w = self.open_window([str(self.sample_library())])
        panel = w.sources
        panel.setFloating(True)
        panel.resize(480, 620)
        self.app.processEvents()
        split = panel.split
        handle = split.handle(1)
        def drag(delta):
            point = handle.rect().center()
            target = handle.mapToGlobal(point + QPoint(0, delta))
            QTest.mousePress(handle, Qt.LeftButton, Qt.NoModifier, point)
            QTest.mouseMove(handle, handle.mapFromGlobal(target))
            QTest.mouseRelease(handle, Qt.LeftButton, Qt.NoModifier, handle.mapFromGlobal(target))
            self.app.processEvents()

        buttons = (panel.refresh_media, panel.stop)
        positions = [button.mapToGlobal(QPoint()) for button in buttons]
        original = panel.roots.height()
        drag(180)
        self.assertGreater(panel.roots.height(), original)
        bar = panel.scroll.verticalScrollBar()
        self.assertTrue(bar.isVisible())
        bar.setValue(bar.maximum())
        viewport = panel.scroll.viewport()
        self.assertTrue(viewport.rect().contains(panel.show_all.mapTo(viewport, panel.show_all.rect().center())))
        self.assertEqual([button.mapToGlobal(QPoint()) for button in buttons], positions)
        self.assertTrue(all(button.isVisible() for button in buttons))
        drag(-500)
        self.assertLess(panel.roots.height(), original)
        self.assertFalse(bar.isVisible())
        self.assertFalse(panel.roots.verticalScrollBar().isVisible())

    def test_purge_source_removes_only_its_catalog_results(self):
        self.use_local_tasks()
        source = self.sample_library()
        other = self.config / "images-other"
        other.mkdir()
        shared = other / "shared.jpg"
        shared.write_bytes((source / "1.jpg").read_bytes())
        catalog = Catalog(self.config)
        self.addCleanup(catalog.db.close)
        db = catalog.db
        with db:
            db.execute("INSERT INTO files SELECT ?,size,?,media FROM files WHERE path=?",
                       (str(shared), shared.stat().st_mtime_ns, str(source / "1.jpg")))
            db.executemany("INSERT INTO objects VALUES(?,0,'Phone',0.8,NULL,?)",
                           [(1, OBJECT_MODEL), (2, OBJECT_MODEL)])
        w = self.open_window([str(source), str(other)])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 4)
        panel = w.sources
        panel.show_all.click()
        item = next(i for i in panel.source_items() if Path(i.text(panel.FOLDER)) == source)
        panel.roots.setCurrentItem(item)
        panel.remove_folder()
        self.wait_for(lambda: w.restore_job is None and w.grid.cards.rowCount() == 1)
        item = next(i for i in panel.all_rows() if Path(i.text(panel.FOLDER)) == source)
        point = panel.roots.visualItemRect(item).center()
        for answer in (QMessageBox.Cancel, QMessageBox.Yes):
            panel.folder_menu(point)
            menu = self.app.activePopupWidget()
            action = menu.actions()[-1]
            self.assertEqual(action.text(), "Remove from database…")
            self.assertTrue(action.isEnabled())
            with patch("footagefinder.sources.QMessageBox.question", return_value=answer):
                action.trigger()
            menu.close()
            if answer == QMessageBox.Cancel:
                self.assertEqual(db.execute("SELECT count(*) FROM files").fetchone()[0], 4)
        self.wait_for(lambda: w.restore_job is None)
        self.assertEqual([r[0] for r in db.execute("SELECT path FROM files")], [str(shared)])
        self.assertEqual([r[0] for r in db.execute("SELECT id FROM media")], [1])
        self.assertEqual([r[0] for r in db.execute("SELECT media FROM objects")], [1])
        self.assertEqual([r[0] for r in db.execute("SELECT media FROM object_runs")], [1])
        self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        self.assertNotIn(source, panel.history)
        self.assertEqual([i.text(panel.FOLDER) for i in panel.all_rows()], [str(other)])
        self.assertTrue((source / "2.jpg").is_file())
        w.close()
        restored = self.open_window([])
        restored.sources.show_all.click()
        self.assertEqual([i.text(panel.FOLDER) for i in restored.sources.all_rows()], [str(other)])

    def test_source_folder_processors(self):
        self.use_local_tasks()
        dimension_probe = self.enterContext(patch.object(ScanTasks, "dimensions", autospec=True))
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "photos"
        source.mkdir()
        Image.new("RGB", (96, 96), "red").save(source / "red.png")
        with patch("footagefinder.catalog.Models") as models:
            w = self.open_window([str(source)])
            w.enable_faces.setChecked(True)
            self.addCleanup(w.close)
            self.wait_for(lambda: not w.scanning and len(w.grid.cards.items) == 1)
            models.assert_not_called()
            models.return_value.objects.return_value = [("Person", 0.9, [0, 0, 1, 1])]
            models.return_value.faces.return_value = [
                (np.zeros((32, 32, 3), dtype="uint8"), np.float32([1, 0]), 0.8, [0, 0, 1, 1])
            ]
            self.assertEqual(w.sources.refresh_media.text(), "Refresh Media")
            self.assertEqual(w.dockWidgetArea(w.sources), Qt.LeftDockWidgetArea)
            self.assertEqual(w.sources.findChildren(QPushButton), [w.sources.manage, w.sources.remove_nested, w.sources.refresh_media, w.sources.stop])
            self.assertFalse(w.sources.stop.isEnabled())
            source_layout = w.sources.widget().layout()
            self.assertIs(source_layout.itemAt(source_layout.count() - 3).widget(), w.sources.remove_nested)
            self.assertIs(source_layout.itemAt(source_layout.count() - 2).widget(), w.sources.refresh_media)
            for panel, action in (
                (w.sources.widget(), w.sources.stop),
                (w.sources.scroll.widget(), w.sources.show_all),
                (w.casting_panel, w.casting_panel.run_missing),
                (w.labels, w.labels.run_missing),
                (w.poses, w.poses.run_missing),
            ):
                layout = panel.layout()
                self.assertIs(layout.itemAt(layout.count() - 1).widget(), action)
            for button in w.tabs.findChildren(QPushButton):
                self.assertNotIn("selected media", button.text().lower())
            self.assertEqual(w.run_casting.text(), "Detect Faces")
            self.assertEqual(w.labels.run_all.text(), "Detect Labels")
            w.labels.run_all.click()
            self.wait_for(lambda: not w.scanning and "Person" in w.labels.index)
            self.assertIn("Label detection complete", w.activity.status.text())
            log = "\n".join(w.activity.diagnostics)
            self.assertIn(f"Label detection id={w.scan_trace.id} start", log)
            self.assertIn(f"processors=['objects'] model={OBJECT_MODEL!r}", log)
            detection_log = log.split(f"Label detection id={w.scan_trace.id} start", 1)[1]
            self.assertIn("result=complete processed=1/1 updated=1", detection_log)
            self.assertNotIn("index start files=", detection_log)
            self.assertNotIn("discovery files=", detection_log)
            self.assertNotIn(str(source), detection_log)
            dimension_probe.assert_not_called()
            models.return_value.faces.assert_not_called()
            w.run_casting.click()
            self.wait_for(lambda: not w.scanning and len(w.faces) == 1)
            self.assertEqual(w.casting.text(), "1 identity")
            self.assertEqual(w.labels.summary.text(), "1")
            self.assertIn("Face detection complete", w.activity.status.text())
            log = "\n".join(w.activity.diagnostics)
            self.assertIn(f"Face detection id={w.scan_trace.id} start", log)
            self.assertIn(f"face_confidence={w.applied_confidence} face_threads={w.face_threads.value()}", log)
            self.assertIn("Person", w.labels.index)
            w.sources.refresh_media.click()
            self.wait_for(lambda: not w.scanning and len(w.faces) == 1)
            self.assertIn("Person", w.labels.index)
            models.return_value.objects.assert_called_once()
            models.return_value.faces.assert_called_once()

    def test_pose_models_and_filters(self):
        self.use_local_tasks()
        source = self.sample_library()
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning)
        panel = w.poses
        w.tabs.setCurrentWidget(panel)
        self.assertEqual(panel.detector.count(), 15)
        self.assertEqual(panel.detector.currentData(), "yolo11n-pose.onnx")
        self.assertGreaterEqual(w.labels.detector.findData("yolo11n-cls.onnx"), 0)
        w.labels.manage.click()
        manager = w.labels.manager
        for family in ("yolov8", "yolo11", "yolo26"):
            for size in "nsmlx":
                name = f"{family}{size}-pose.onnx"
                row = manager.checks[name].row()
                self.assertEqual(manager.table.item(row, 4).text(), "Pose")
                self.assertFalse(manager.table.cellWidget(row, 3).icon().isNull())
                self.assertEqual(w.labels.detector.findData(name), -1)
                self.assertFalse((self.config / name).exists())
        manager.reject()
        w.grid.setCurrentIndex(w.grid.cards.index(0))
        joints = standing_pose()
        with patch("footagefinder.catalog.Models") as models:
            poses = models.return_value.poses
            similar = joints.copy()
            similar[9, 0] -= 5
            poses.side_effect = [[(0.9, [0, 0, 80, 80], joints)],
                                 [(0.9, [0, 0, 80, 80], similar)],
                                 [(0.9, [0, 0, 80, 80], raised_arm())]]
            panel.run_all.click()
            self.wait_for(lambda: not w.scanning and len(panel.index) == 2)
            self.assertEqual(poses.call_args.args[1], "yolo11n-pose.onnx")
            self.assertEqual(poses.call_count, 3)
        self.assertFalse(w.labels.index)
        self.assertEqual(len(panel.model.keys), 2)
        key = panel.model.keys[0]
        self.assertEqual(panel.caption(key), "2 files")
        self.assertFalse(panel.decoration(key).isNull())
        w.search.setText("1.jpg")
        self.wait_for(lambda: len(panel.index) == 1)
        self.assertEqual(panel.caption(panel.model.keys[0]), "1 file")
        w.search.clear()
        self.wait_for(lambda: len(panel.index) == 2)
        point = panel.list.visualRect(panel.model.index(0)).center()
        QTest.mouseClick(panel.list.viewport(), Qt.LeftButton, Qt.NoModifier, point)
        self.wait_for(lambda: w.grid.cards.rowCount() == 2)
        panel.distance.setValue(2)
        self.wait_for(lambda: w.grid.cards.rowCount() == 1)
        self.assertEqual(len(panel.index), 3)
        panel.distance.setValue(100)
        self.wait_for(lambda: w.grid.cards.rowCount() == 3)
        self.assertEqual(len(panel.index), 1)
        panel.distance.setValue(2)
        self.wait_for(lambda: w.grid.cards.rowCount() == 1)
        w.invert_all.click()
        self.wait_for(lambda: w.grid.cards.rowCount() == 2)
        self.assertEqual(panel.excluded, {key})
        w.close()
        reopened = self.open_window([])
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.poses.excluded, {key})
        self.assertEqual(reopened.poses.distance.value(), 2)
        self.assertEqual(reopened.grid.cards.rowCount(), 2)
        reopened.poses.clear.click()
        self.wait_for(lambda: reopened.grid.cards.rowCount() == 3)

    def test_casting_master_with_saved_auto_preference(self):
        self.use_local_tasks()
        source = self.sample_library()
        settings = QSettings(str(self.config / "settings.ini"), QSettings.IniFormat)
        settings.setValue("autoDetectFaces", True)
        settings.sync()
        db = Catalog(self.config).db
        with db:
            db.execute("INSERT INTO people(id,name) VALUES(99,'Saved')")
            db.execute("""INSERT INTO faces(media,seconds,score,crop,embedding,person)
                          SELECT id,0,1,thumb,?,99 FROM media WHERE id=1""", (np.float32([1, 0]).tobytes(),))
            db.execute("INSERT INTO face_runs VALUES(1,0,0.55)")
        db.close()
        with patch("footagefinder.catalog.Models") as models:
            detect = models.return_value.faces
            detect.return_value = []
            w = self.open_window([str(source)], refresh=False)
            self.assertFalse(w.enable_faces.isChecked())
            self.assertTrue(w.sources.auto_faces.isChecked())
            self.assertFalse(w.sources.auto_faces.isEnabled())
            w.tabs.setCurrentWidget(w.casting_panel)
            w.distance.setValue(50)
            self.assertEqual(w.identities[0]["title"], "Saved")
            for button in (w.run_casting, w.casting_panel.run_display, w.casting_panel.run_missing):
                self.assertFalse(button.isEnabled())
            w.run_faces([str(source / "2.jpg")])
            w.load_media()
            self.wait_for(lambda: not w.scanning)
            detect.assert_not_called()
            w.enable_faces.click()
            self.assertFalse(w.scanning)
            w.load_media()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(detect.call_count, 2)
            w.load_media()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(detect.call_count, 2)
            w.close()
            restored = self.open_window([], refresh=False)
            self.assertTrue(restored.enable_faces.isChecked())
            self.assertEqual(restored.identities[0]["title"], "Saved")

    def test_disabling_faces_during_mixed_refresh(self):
        self.use_local_tasks()
        source = self.sample_library()
        db = Catalog(self.config).db
        with db:
            db.execute("DELETE FROM object_runs")
        db.close()
        w = self.open_window([str(source)], refresh=False)
        w.enable_faces.click()
        w.sources.auto_faces.setChecked(True)
        w.sources.auto_labels.setChecked(True)
        w.face_threads.setValue(1)
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def face(*args):
            entered.set()
            release.wait(10)
            return []

        with patch("footagefinder.catalog.Models") as models:
            models.return_value.faces.side_effect = face
            models.return_value.objects.return_value = []
            w.load_media()
            self.wait_for(entered.is_set)
            w.run_faces([str(source / "2.jpg")])
            self.assertIn("faces", w.manual)
            w.enable_faces.click()
            self.assertNotIn("faces", w.manual)
            self.assertFalse(w.stop.is_set())
            self.assertEqual(w.scan_job.auto_faces.ending, "Stopping")
            release.set()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(models.return_value.faces.call_count, 1)
            self.assertEqual(models.return_value.objects.call_count, 3)

    def test_casting_device_controls_manual_and_auto_detection(self):
        self.use_local_tasks()
        source = self.sample_library()
        with patch("footagefinder.window.cuda_available", return_value=True):
            w = self.open_window([str(source)])
            w.enable_faces.setChecked(True)
        self.wait_for(lambda: not w.scanning)
        self.assertEqual(w.face_device.currentText(), "Auto (CUDA)")
        with patch("footagefinder.catalog.Models") as factory:
            models = factory.return_value
            models.faces.return_value = []
            w.run_casting.click()
            self.wait_for(lambda: not w.scanning)
            models.configure_faces.assert_called_with("CUDA")
            w.face_device.setCurrentIndex(w.face_device.findData("CPU"))
            w.sources.auto_faces.setChecked(True)
            w.sources.refresh_media.click()
            self.wait_for(lambda: not w.scanning)
            models.configure_faces.assert_called_with("CPU")
        self.assertEqual(w.labels.yolo.device.currentData(), "Auto")
        w.close()
        with patch("footagefinder.window.cuda_available", return_value=False):
            reopened = self.open_window([])
        self.assertEqual(reopened.face_device.currentText(), "CPU")
        reopened.face_device.setCurrentIndex(0)
        self.assertEqual(reopened.face_device.currentText(), "Auto (CPU)")
        self.assertFalse(reopened.face_device.model().item(reopened.face_device.findData("CUDA")).isEnabled())

    def test_shared_yolo_controls(self):
        self.use_local_tasks()
        source = self.sample_library()
        with patch("footagefinder.window.cuda_available", return_value=True):
            w = self.open_window([str(source)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning)
        labels, poses = w.labels.yolo, w.poses.yolo
        self.assertEqual(labels.device.currentData(), "Auto")
        self.assertEqual(poses.threads.value(), 4)
        w.depth.yolo.threads.setValue(3)
        self.assertEqual(poses.threads.value(), 3)
        self.assertEqual(labels.threads.value(), 3)
        with patch("footagefinder.catalog.Models") as factory:
            models = factory.return_value
            models.poses.return_value = ()
            models.objects.return_value = ()
            models.batch.side_effect = lambda images, model, poses: [() for _ in images]
            models.depth.return_value = np.ones(18, np.float32)
            w.depth.run_all.click()
            self.wait_for(lambda: not w.scanning)
            models.configure_yolo.assert_called_once_with(YoloRun(None, "CUDA", 3))
            self.assertTrue(models.depth.called)
            models.configure_yolo.reset_mock()
            w.poses.run_all.click()
            labels.device.setCurrentIndex(labels.device.findData("CPU"))
            self.assertEqual(poses.device.currentData(), "CPU")
            self.wait_for(lambda: not w.scanning)
            models.configure_yolo.assert_called_once_with(YoloRun(None, "CUDA", 3, "yolo11n-pose.onnx"))
            labels.threads.setValue(0)
            self.assertEqual(poses.threads.value(), 0)
            w.labels.run_all.click()
            self.wait_for(lambda: not w.scanning)
            models.configure_yolo.assert_called_with(YoloRun(OBJECT_MODEL, "CPU", 0))
        self.assertEqual(w.face_threads.value(), 1)
        self.assertEqual(w.sources.scan_threads.value(), 1)
        w.close()
        reopened = self.open_window([])
        self.addCleanup(reopened.close)
        for panel in (reopened.labels, reopened.poses, reopened.depth):
            self.assertEqual(panel.yolo.device.currentData(), "CPU")
            self.assertFalse(panel.yolo.device.model().item(2).isEnabled())
            self.assertEqual(panel.yolo.threads.value(), 0)
            panel.yolo.device.setCurrentIndex(0)
            self.assertEqual(panel.yolo.run(OBJECT_MODEL).device, "CPU")
            panel.yolo.device.setCurrentIndex(1)

    def test_manage_yolo(self):
        source = self.sample_library()
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning)
        panel = w.labels
        panel.manage.click()
        dialog = panel.manager
        self.assertIsInstance(dialog, ManageYolo)
        self.assertFalse(dialog.isModal())
        table = dialog.table
        self.assertEqual(table.rowCount(), len(DETECTORS) + 1)
        self.assertFalse(dialog.checks[SKIN_MODEL].flags() & Qt.ItemIsUserCheckable)
        table.setColumnWidth(1, 270)
        self.assertEqual(table.columnWidth(1), 270)
        table.sortItems(1, Qt.DescendingOrder)
        dialog.check_all(Qt.Unchecked)
        model = "yolo11n.onnx"
        item = dialog.checks[model]
        item.setCheckState(Qt.Checked)
        self.assertEqual(dialog.enabled_models(), [model])

        def export(data, checkpoint):
            self.assertEqual(checkpoint.name, "yolo11n.pt")
            checkpoint.write_bytes(b"checkpoint")
            checkpoint.with_suffix(".onnx").write_bytes(b"model")

        with (
            patch("footagefinder.yolo.export_detector", export),
            patch("footagefinder.yolo.session") as session,
        ):
            session.return_value.get_modelmeta.return_value.custom_metadata_map = {
                "names": "{0: 'cat', 1: 'dog'}", "task": "detect"
            }
            table.cellWidget(item.row(), 3).click()
            self.wait_for(lambda: dialog.job is None)
            self.assertIsNone(table.cellWidget(item.row(), 3))
            self.assertEqual(table.item(item.row(), 3).data(Qt.UserRole), 5)
            self.assertEqual(table.item(item.row(), 2).text(), "2")
            local = source / "custom.onnx"
            local.write_bytes(b"custom")
            dialog.start("Local file", str(local))
            self.wait_for(lambda: dialog.job is None)
            self.assertEqual((self.config / local.name).read_bytes(), b"custom")
            self.assertTrue(local.exists())
            self.assertEqual(dialog.enabled_models(), [model, local.name])
            table.sortItems(3, Qt.DescendingOrder)
            self.assertEqual(dialog.checks[local.name].row(), 0)
            dialog.check_all(Qt.Checked)
            self.assertEqual(len(dialog.enabled_models()), len(DETECTORS) + 1)
            dialog.check_all(Qt.Unchecked)
            dialog.accept()
            self.assertEqual(panel.detector.count(), 0)
            self.assertFalse(w.sources.auto_labels.isEnabled())
            self.assertFalse(w.sources.auto_poses.isEnabled())
            self.assertFalse(panel.run_all.isEnabled())
        w.close()
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning)
        self.assertEqual(w.labels.detector.count(), 0)
        self.assertFalse(w.labels.run_all.isEnabled())
        w.labels.set_models([local.name], None)
        self.assertEqual(w.labels.detector.currentData(), local.name)
        self.assertTrue(w.labels.run_all.isEnabled())

    def test_manage_yolo_during_processing(self):
        w = self.open_window([str(self.sample_library())])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning)
        w.set_processing(True)
        panel = w.labels
        panel.manage.click()
        dialog = panel.manager
        dialog.check_all(Qt.Unchecked)
        dialog.checks["yolo11n.onnx"].setCheckState(Qt.Checked)
        dialog.accept()
        self.assertEqual(panel.detector.currentData(), "yolo11n.onnx")
        self.assertTrue(panel.run_all.isEnabled())
        w.set_processing(False)
        self.assertTrue(panel.run_all.isEnabled())
        w.set_packing(True)
        w.tabs.setCurrentWidget(panel)
        panel.manage.click()
        self.assertTrue(panel.manager.isVisible())
        panel.manager.accept()
        self.assertTrue(panel.run_all.isEnabled())
        w.set_packing(False)
        self.assertTrue(panel.run_all.isEnabled())

    def test_hugging_face_download(self):
        w = self.open_window([str(self.sample_library())])
        self.addCleanup(w.close)
        panel = w.labels
        panel.manage.click()
        dialog = panel.manager
        url = "https://huggingface.co/MnLgt/yolo-human-parse/blob/main/yolo-human-parse-epoch-125.pt"
        dialog.hub.setText(url)
        release = Event()
        self.addCleanup(release.set)

        def export(data, checkpoint):
            release.wait(15)
            checkpoint.with_suffix(".onnx").write_bytes(b"export")

        response = BytesIO(b"checkpoint")
        response.headers = {"Content-Length": "10"}
        with (
            patch("footagefinder.yolo.urlopen", return_value=response) as download,
            patch("footagefinder.yolo.export_detector", export),
            patch("footagefinder.yolo.session") as session,
        ):
            session.return_value.get_modelmeta.return_value.custom_metadata_map = {
                "names": "{0: 'hat'}", "task": "segment"
            }
            dialog.downloads[dialog.hub].click()
            self.wait_for(lambda: "Preparing model" in dialog.status.text())
            download.assert_called_once_with(url.replace("/blob/", "/resolve/"))
            self.assertTrue(dialog.table.isEnabled())
            self.assertFalse(dialog.downloads[dialog.hub].isEnabled())
            dialog.check_all(Qt.Unchecked)
            dialog.reject()
            panel.manage.click()
            self.assertIs(dialog, panel.manager)
            self.assertEqual(dialog.enabled_models(), list(DETECTORS))
            release.set()
            self.wait_for(lambda: dialog.job is None)
            dialog.accept()
        self.assertIn("yolo-human-parse-epoch-125.onnx", panel.enabled)
        self.assertEqual(w.segments.detector.currentData(), "yolo-human-parse-epoch-125.onnx")
        self.assertEqual(panel.detector.findData("yolo-human-parse-epoch-125.onnx"), -1)
        self.assertEqual((self.config / Path(url).name).read_bytes(), b"checkpoint")

    def test_yolo_queue_boundaries(self):
        self.use_local_tasks()
        w = self.open_window([str(self.sample_library())])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning)
        w.labels.manage.click()
        dialog = w.labels.manager
        for action in ("resume", "clear", "stop"):
            with self.subTest(action=action):
                release = Event()
                self.addCleanup(release.set)

                class Download(BytesIO):
                    headers = {"Content-Length": "10"}

                    def read(self, size):
                        if self.tell():
                            release.wait(10)
                        return super().read(size)

                local = self.config / "images" / f"local-{action}.onnx"
                local.write_bytes(b"local")
                name = f"download-{action}.onnx"
                with (patch("footagefinder.yolo.urlopen", return_value=Download(b"checkpoint")),
                      patch("footagefinder.yolo.session") as session):
                    session.return_value.get_modelmeta.return_value.custom_metadata_map = {
                        "names": "{0: 'hat'}", "task": "detect"
                    }
                    dialog.start("Hugging Face", f"owner/repo/{name}")
                    self.wait_for(lambda: dialog.step.value() == 10)
                    self.assertTrue(dialog.browse_button.isEnabled())
                    dialog.start("Local file", str(local))
                    job = dialog.queue
                    self.assertEqual(job.task.total, 2)
                    self.assertIs(w.activity.controls[0].job, job)
                    dialog.controls.pause.click()
                    self.assertEqual(w.activity.controls[0].pause.text(), "Resume")
                    if action == "resume":
                        release.set()
                        self.wait_for(lambda: dialog.job is None)
                        self.assertTrue(dialog.busy())
                        self.assertNotIn(local.name, dialog.checks)
                        self.assertEqual(job.task.done, 1)
                        w.activity.controls[0].pause.click()
                    elif action == "clear":
                        w.activity.controls[0].clear.click()
                        release.set()
                    else:
                        dialog.controls.stop.click()
                        release.set()
                    self.wait_for(lambda: not dialog.busy())
                    self.assertEqual(job.task.done, {"stop": 0, "clear": 1, "resume": 2}[action])
                    self.assertEqual(name in dialog.checks, action != "stop")
                    self.assertEqual((self.config / name).exists(), action != "stop")
                    self.assertEqual(local.name in dialog.checks, action == "resume")
                    self.assertNotIn(job, w.activity.active)
        dialog.accept()

    def test_hugging_face_path(self):
        expected = "https://huggingface.co/org/repo/resolve/main/files/best.pt"
        self.assertEqual(hugging_face_url("org/repo/files/best.pt"), expected)
        self.assertEqual(hugging_face_url(expected.replace("/resolve/", "/blob/")), expected)

    def test_label_filters_follow_detector_across_sources(self):
        source = self.sample_library()
        catalog = Catalog(self.config)
        catalog.db.execute(
            "INSERT INTO objects VALUES(1,0,'Person',0.9,'[]',?)", (OBJECT_MODEL,)
        )
        catalog.db.commit()
        catalog.db.close()
        w = self.open_window([str(source)])
        panel = w.labels
        panel.toggle("Person", False)
        panel.toggle("Dog", True)
        self.wait_for(lambda: len(w.grid.cards.items) == 1)
        second = "yolo11n.onnx"
        panel.detector.setCurrentIndex(panel.detector.findData(second))
        self.assertFalse(panel.included or panel.excluded)
        panel.toggle("Person", False)
        panel.swap()
        self.wait_for(lambda: len(w.grid.cards.items) == 3)
        w.close()

        other = self.config / "other"
        other.mkdir()
        w = self.open_window([str(other)])
        panel = w.labels
        self.assertEqual(panel.excluded, {"Person"})
        panel.detector.setCurrentIndex(panel.detector.findData(OBJECT_MODEL))
        w.sources.refresh_media.click()
        self.wait_for(lambda: not w.scanning)
        self.assertEqual(panel.included, {"Person"})
        self.assertEqual(panel.excluded, {"Dog"})
        self.assertEqual(panel.model.keys, ["Dog", "Person"])
        self.assertEqual(panel.caption("Person"), "Person (0)")
        w.close()

        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        self.assertEqual([item["media"] for item in w.grid.cards.items], [1])
        w.labels.clear_filters()
        self.assertEqual(w.labels.model.keys, ["Person"])
        self.wait_for(lambda: len(w.grid.cards.items) == 3)

    def test_censorships_filters_and_model_state(self):
        self.use_local_tasks()
        source = self.sample_library()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        panel = w.censorships
        self.assertEqual(panel.detector.currentText(), "Kitsumed YOLO11m Censorship Detection")
        self.assertEqual(panel.detector.count(), 3)
        self.assertEqual(panel.run_all.text(), "Detect Censorships")
        self.enterContext(patch("footagefinder.censorships.ensure_checkpoint"))
        models = self.enterContext(patch("footagefinder.catalog.Models"))
        detect = models.return_value.objects
        detect.side_effect = [
            [("Censor Bar", 0.9, (10, 10, 20, 10)), ("Censor Bar", 0.8, (0, 0, 5, 5))],
            [("Pixelation", 0.8, None)], [],
        ]
        panel.run_all.click()
        self.wait_for(lambda: not w.scanning and "Pixelation" in panel.index)
        self.assertEqual((w.activity.bar.value(), w.activity.bar.maximum()), (1, 1))
        self.assertEqual(detect.call_args.args[1], "censorships/kitsumed-yolo11m.onnx")
        self.assertEqual(set(panel.model.keys), {"Censor Bar", "Pixelation"})
        self.assertEqual(Image.open(BytesIO(panel.index["Censor Bar"]["thumb"])).size, (28, 14))
        self.assertIsNone(panel.index["Pixelation"]["thumb"])
        self.assertFalse(w.labels.index or w.segments.index)
        matches = set()
        for label in ("Censor Bar", "Pixelation"):
            self.assertEqual(panel.caption(label), f"{label} (1)")
            panel.toggle(label, False)
            self.wait_for(lambda: len(w.grid.cards.items) == 1)
            matches.add(w.grid.cards.items[0]["media"])
            panel.invert.click()
            self.wait_for(lambda: len(w.grid.cards.items) == 2)
            panel.clear.click()
            self.wait_for(lambda: len(w.grid.cards.items) == 3)
        self.assertEqual(len(matches), 2)
        self.assertEqual(panel.confidence.value(), 35)
        panel.toggle("Pixelation", False)
        panel.confidence.setValue(80)
        self.assertEqual(panel.caption("Pixelation"), "Pixelation (1)")
        self.wait_for(lambda: len(w.grid.cards.items) == 1)
        panel.confidence.setValue(85)
        self.wait_for(lambda: not w.grid.cards.items)
        self.assertEqual(panel.caption("Pixelation"), "Pixelation (0)")
        self.assertEqual(panel.caption("Censor Bar"), "Censor Bar (1)")
        panel.confidence.setValue(25)
        self.wait_for(lambda: len(w.grid.cards.items) == 1)
        panel.clear.click()
        panel.run_all.click()
        self.wait_for(lambda: not w.scanning)
        self.assertEqual(detect.call_count, 3)
        panel.detector.setCurrentIndex(panel.detector.findData("lada-v4-fast.onnx"))
        self.assertFalse(panel.model.keys)
        detect.side_effect = None
        detect.return_value = [("mosaic_sfw_head", 0.8, None)]
        panel.run_all.click()
        self.wait_for(lambda: not w.scanning and panel.caption("mosaic_sfw_head") == "mosaic_sfw_head (3)")
        self.assertEqual(panel.caption("mosaic_sfw_head"), "mosaic_sfw_head (3)")
        self.assertEqual(detect.call_count, 6)
        w.close()
        panel = self.open_window([]).censorships
        self.assertEqual(panel.confidence.value(), 25)
        self.assertEqual(panel.model.keys, ["mosaic_sfw_head"])
        panel.detector.setCurrentIndex(panel.detector.findData("kitsumed-yolo11m.onnx"))
        self.assertEqual(set(panel.model.keys), {"Censor Bar", "Pixelation"})

    def test_censorships_video_and_import(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "videos"
        source.mkdir()
        write_clip(source / "clip.mp4")
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        panel = w.censorships
        panel.manage.click()
        dialog = panel.manager
        with patch("footagefinder.yolo.model_details", return_value=(5, 1, "detect")):
            path = source / "custom.onnx"
            path.write_bytes(b"model")
            dialog.start("Local file", str(path))
            self.wait_for(lambda: dialog.job is None)
            dialog.accept()
        panel.detector.setCurrentIndex(panel.detector.findData("custom.onnx"))
        self.assertEqual(w.labels.detector.findData("custom.onnx"), -1)
        w.frame_analysis.frame_count.setValue(3)
        with patch("footagefinder.catalog.Models") as models:
            detect = models.return_value.objects
            detect.side_effect = [
                [("Blur", 0.95, None)], [("Blur", 0.8, (0, 0, 20, 10))], []
            ]
            panel.run_all.click()
            self.wait_for(lambda: not w.scanning and panel.index.get("Blur", {}).get("thumb"))
            self.assertEqual(detect.call_count, 3)
            self.assertEqual(panel.caption("Blur"), "Blur (1)")
            self.assertEqual(Image.open(BytesIO(panel.index["Blur"]["thumb"])).size, (24, 12))
            panel.confidence.setValue(85)
            self.assertEqual(panel.caption("Blur"), "Blur (1)")
            self.assertIsNone(panel.decoration("Blur"))

    def test_segment_detection_and_filters(self):
        self.use_local_tasks()
        source = self.sample_library()
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        panel = w.segments
        self.assertFalse(panel.detector.isEnabled())
        self.assertFalse(panel.run_all.isEnabled())
        self.assertEqual(panel.detector.placeholderText(), "No models enabled")
        panel.manage.click()
        dialog = w.labels.manager
        with patch("footagefinder.yolo.model_details", return_value=(5, 4, "segment")):
            for name in ("parse.onnx", "other.onnx"):
                path = source / name
                path.write_bytes(b"model")
                dialog.start("Local file", str(path))
                self.wait_for(lambda: dialog.job is None)
            dialog.accept()
        self.assertEqual(panel.detector.count(), 2)
        self.assertEqual(panel.run_all.text(), "Detect Segments")
        panel.detector.setCurrentIndex(panel.detector.findData("parse.onnx"))
        with patch("footagefinder.catalog.Models") as models:
            detect = models.return_value.objects
            detect.side_effect = [
                [("Hair", 0.9, None), ("Hair", 0.8, None)],
                [("Background", 0.8, None)], [("", 0.7, None), ("Empty", 0.9, None)],
            ]
            panel.run_all.click()
            self.wait_for(lambda: not w.scanning and set(panel.index) == {"Hair", "Background", "", "Empty"})
            self.assertEqual(detect.call_args.args[1], "parse.onnx")
            self.assertTrue(panel.ignore.isChecked())
            self.assertEqual(panel.model.keys, ["Hair"])
            self.assertEqual(panel.caption("Hair"), "Hair (1)")
            self.assertFalse(w.labels.index)
            panel.ignore.click()
            self.assertEqual(set(panel.model.keys), {"Hair", "Background", "", "Empty"})
            panel.search.setText("air")
            self.assertEqual(panel.model.keys, ["Hair"])
            panel.search.clear()
            panel.toggle("Background", False)
            panel.toggle("", True)
            self.wait_for(lambda: len(w.grid.cards.items) == 1)
            panel.ignore.click()
            self.assertFalse(panel.included or panel.excluded)
            self.wait_for(lambda: len(w.grid.cards.items) == 3)
            panel.toggle("Hair", False)
            self.wait_for(lambda: len(w.grid.cards.items) == 1)
            panel.invert.click()
            self.wait_for(lambda: len(w.grid.cards.items) == 2)
            self.assertEqual(detect.call_count, 3)
            panel.detector.setCurrentIndex(panel.detector.findData("other.onnx"))
            self.assertFalse(panel.model.keys or panel.excluded)
            self.wait_for(lambda: len(w.grid.cards.items) == 3)
            detect.side_effect = None
            detect.return_value = [("Hair", 0.7, None)]
            panel.run_all.click()
            self.wait_for(lambda: not w.scanning and panel.caption("Hair") == "Hair (3)")
            panel.detector.setCurrentIndex(panel.detector.findData("parse.onnx"))
            self.assertEqual(panel.caption("Hair"), "Hair (1)")
            self.assertEqual(panel.excluded, {"Hair"})
            self.wait_for(lambda: len(w.grid.cards.items) == 2)
        w.close()
        with patch("footagefinder.labels.model_details", return_value=(5, 4, "segment")):
            w = self.open_window([])
        self.addCleanup(w.close)
        self.assertEqual(w.segments.excluded, {"Hair"})
        self.assertEqual(len(w.grid.cards.items), 2)
        w.segments.clear.click()
        self.wait_for(lambda: len(w.grid.cards.items) == 3)

    def test_detector_selection(self):
        self.use_local_tasks()
        source = self.sample_library()
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        detector = w.labels.detector
        self.assertEqual(detector.currentData(), OBJECT_MODEL)
        second = "yolo11n.onnx"
        detector.setCurrentIndex(detector.findData(second))
        w.grid.setCurrentIndex(w.grid.cards.index(0))
        self.assertEqual(w.grid.current()["object_models"], [OBJECT_MODEL])
        with patch("footagefinder.catalog.Models") as models:
            models.return_value.objects.return_value = [("Person", 0.9, [0, 0, 1, 1])]
            w.labels.run_all.click()
            self.wait_for(lambda: not w.scanning and second in w.grid.current()["object_models"])
            self.assertEqual(models.return_value.objects.call_args.args[1], second)
            detector.setCurrentIndex(detector.findData(OBJECT_MODEL))
            detector.setCurrentIndex(detector.findData(second))
            self.assertEqual(
                set(w.grid.current()["object_models"]), {second, OBJECT_MODEL}
            )
            w.close()
            w = self.open_window([])
            self.addCleanup(w.close)
            self.assertEqual(w.labels.detector.currentData(), second)
            self.wait_for(lambda: not w.scanning and len(w.grid.cards.items) == 3)
            self.assertEqual(models.return_value.objects.call_count, 3)
            w.labels.run_all.click()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(models.return_value.objects.call_count, 3)
            models.return_value.faces.assert_not_called()

    def test_hair_cache_reused_across_restart_and_detection_scopes(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "mixed"
        source.mkdir()
        (self.config / SKIN_MODEL).touch()
        clip = source / "clip.mp4"
        write_clip(clip)
        Image.new("RGB", (64, 64), "green").save(source / "cached.jpg")
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        w.frame_analysis.frame_count.setValue(3)
        w.load_media()
        self.wait_for(lambda: not w.scanning)
        calls = []

        def no_hair(tasks, path, blob, *settings):
            calls.append(path.name)
            return (64, 64), []

        with patch.object(ScanTasks, "hair", no_hair):
            w.hair.run_all.click()
            self.wait_for(lambda: not w.scanning)
            self.assertCountEqual(calls, ["clip.mp4"] * 3 + ["cached.jpg"])
            w.close()
            w = self.open_window([])
            calls.clear()
            w.hair.run_all.click()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(calls, [])
            self.assertIn("no pending samples", w.activity.status.text())

            photo = source / "new.jpg"
            Image.new("RGB", (64, 64), "blue").save(photo)
            w.load_media()
            self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
            catalog = Catalog(self.config)
            self.addCleanup(catalog.db.close)
            with catalog.db:
                catalog.db.execute("""DELETE FROM hair_frames WHERE media=(SELECT media FROM files WHERE path=?)
                    AND seconds=(SELECT max(seconds) FROM video_samples)""", (str(clip),))
            w.search.setText("new.jpg")
            self.wait_for(lambda: w.grid.cards.rowCount() == 1)
            w.hair.run_display.click()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(calls, ["new.jpg"])
            w.run_hair((str(clip),))
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(calls, ["new.jpg", "clip.mp4"])
            w.hair.run_all.click()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(len(calls), 2)
            clear_cache(catalog, "Hair color samples")
            calls.clear()
            w.hair.run_all.click()
            self.wait_for(lambda: not w.scanning)
            self.assertCountEqual(calls, ["clip.mp4"] * 3 + ["cached.jpg", "new.jpg"])
            calls.clear()
            w.frame_analysis.frame_count.setValue(2)
            w.run_hair((str(clip),))
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(calls, ["clip.mp4", "clip.mp4"])
            calls.clear()
            w.run_hair((str(clip),))
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(calls, [])

    def test_hair_button_uses_catalog_frames_and_keeps_workers_busy(self):
        self.check_button_uses_catalog_frames_and_keeps_workers_busy("hair")

    def test_skin_tones_button_uses_catalog_frames_and_keeps_workers_busy(self):
        self.check_button_uses_catalog_frames_and_keeps_workers_busy("skin_tones")

    def check_button_uses_catalog_frames_and_keeps_workers_busy(self, processor):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "clips"
        source.mkdir()
        (self.config / SKIN_MODEL).touch()
        for i in range(3):
            write_clip(source / f"{i}.mp4", size=(96 + i * 16, 128))
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        w.sources.scan_threads.setValue(1)
        getattr(w, processor).yolo.threads.setValue(2)
        (source / "unindexed.mp4").write_bytes(b"not in the catalog")
        entered, release = Event(), Event()
        processed = []
        def analyze(tasks, path, blob, *settings):
            image = tasks.decode_saved(blob)
            if path.name == "0.mp4":
                entered.set()
                release.wait(12)
            processed.append(path.name)
            return image.shape[:2], []

        with patch.object(ScanTasks, processor, analyze), patch.object(ScanTasks, "discover") as discover, \
                patch.object(ScanTasks, "sample") as sample:
            self.addCleanup(release.set)
            getattr(w, processor).run_all.click()
            self.wait_for(entered.is_set)
            self.wait_for(lambda: w.queues[processor].offset == 2)
            self.assertEqual(w.queues[processor].limit, 2)
            self.assertCountEqual(processed, ["1.mp4", "2.mp4"])
            release.set()
            self.wait_for(lambda: not w.scanning)
            self.assertCountEqual(processed, ["0.mp4", "1.mp4", "2.mp4"])
            self.assertIn(f"catalog {processor} samples=3 workers=2", "\n".join(w.activity.diagnostics))
            discover.assert_not_called()
            sample.assert_not_called()

    def test_sample_queue_controls_and_compact_parent(self):
        self.use_local_tasks()
        source = self.sample_library()
        (self.config / SKIN_MODEL).touch()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        w.hair.yolo.threads.setValue(1)
        other = w.activity.observe("Other work", "Running")
        for action, count in (("resume", 3), ("clear", 1), ("stop", 1)):
            entered, release = Event(), Event()
            completed = []

            def analyze(tasks, path, blob, *settings):
                entered.set()
                release.wait(15)
                completed.append(path)
                return (64, 64), []

            catalog = Catalog(self.config)
            clear_cache(catalog, "Hair color samples")
            catalog.db.close()
            with self.subTest(action=action), patch.object(ScanTasks, "hair", analyze):
                self.addCleanup(release.set)
                w.hair.run_all.click()
                self.wait_for(entered.is_set)
                parent = w.manual["hair"]
                self.wait_for(lambda: parent.sample_queue is not None)
                queue = parent.sample_queue
                row = next(i for i,c in enumerate(w.activity.controls) if c.job is queue)
                self.assertEqual(w.activity.labels[row].text(), "Samples")
                parent_row = next(i for i,c in enumerate(w.activity.controls) if c.job is parent)
                self.assertTrue(w.activity.bars[parent_row].isHidden())
                self.assertIn("1 item", w.activity.labels[parent_row].text())
                controls = w.activity.controls[row]
                self.assertEqual([controls.layout().itemAt(i).widget().text() for i in range(3)],
                                 ["Pause", "Stop", "Clear"])
                controls.pause.click()
                release.set()
                self.wait_for(lambda: queue.offset == 1)
                self.assertFalse(parent.paused)
                self.assertEqual(controls.pause.text(), "Resume")
                self.assertTrue(w.activity.bars[row].isVisible())
                if action == "resume":
                    controls.pause.click()
                else:
                    getattr(controls, action).click()
                self.wait_for(lambda: not w.scanning)
                self.assertEqual(len(completed), count)
                self.assertFalse(parent.ending)
                self.assertIn(other, w.activity.active)
        w.activity.finish(other)

    def test_hair_button_resume_processes_only_waiting_samples(self):
        self.check_button_resume_processes_only_waiting_samples("hair")

    def test_skin_tones_button_resume_processes_only_waiting_samples(self):
        self.check_button_resume_processes_only_waiting_samples("skin_tones")

    def check_button_resume_processes_only_waiting_samples(self, processor):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "clips"
        source.mkdir()
        write_clip(source / "three.mp4")
        (self.config / SKIN_MODEL).touch()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 1)
        w.frame_analysis.frame_count.setValue(3)
        w.load_media()
        self.wait_for(lambda: not w.scanning)
        getattr(w, processor).yolo.threads.setValue(1)
        entered, release = Event(), Event()
        processed = []
        def analyze(tasks, path, blob, *settings):
            entered.set()
            release.wait(12)
            processed.append(path)
            return (64, 64), []

        with patch.object(ScanTasks, processor, analyze):
            self.addCleanup(release.set)
            getattr(w, processor).run_all.click()
            self.wait_for(entered.is_set)
            job = w.manual[processor]
            controls = next(c for c in w.activity.controls if c.job is job)
            if processor == "hair":
                queue = w.queues[processor]
                sort = w.activity.observe("Sort", "Running", background=True)
                start = monotonic()
                for i in range(8):
                    w.queue_progress(w.stop, queue, 102177 + i * 20, 103517, start + i)
                row = next(i for i, label in enumerate(w.activity.labels) if label.text() == "Samples")
                self.assertEqual(w.activity.bars[row].text(), "102317 / 103517  (98%)  20 it/s, 0:01:00 remaining")
                self.assertEqual((job.task.done, job.task.total), (0, 1))
                self.assertNotIn("samples", w.activity.status.text().lower())
                w.activity.finish(sort)
            controls.pause.click()
            if processor == "hair":
                self.assertNotIn("it/s", w.activity.bars[row].text())
            release.set()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(len(processed), 1)
            controls.pause.click()
            self.wait_for(lambda: processor not in w.manual)
            self.assertEqual(processed, [source / "three.mp4"] * 3)
            self.assertIn("3/3 samples processed", w.activity.status.text())
            if processor == "hair":
                entered.clear()
                w.hair.run_all.click()
                self.wait_for(lambda: processor not in w.manual)
                self.assertFalse(entered.is_set())
                self.assertEqual(len(processed), 3)
                self.assertFalse(any(bar.isVisible() and "it/s" in bar.text() for bar in w.activity.bars))
            catalog = Catalog(self.config)
            self.addCleanup(catalog.db.close)
            table = "hair_frames" if processor == "hair" else "skin_runs"
            self.assertEqual(catalog.db.execute(f"SELECT COUNT(DISTINCT seconds) FROM {table}").fetchone()[0], 3)

    def test_hair_threads_parallelize_shade_analysis(self):
        from footagefinder.hair import sample_hair
        from footagefinder.models import infer

        self.use_local_tasks()
        source = self.sample_library()
        shutil.copyfile(DATA / SKIN_MODEL, self.config / SKIN_MODEL)
        paths = [source / "1.jpg", source / "2.jpg"]
        with Image.open(Path(__file__).with_name("skin-tone-portraits.jpg")) as sheet:
            for offset, path in enumerate(paths):
                sheet.crop((offset, 0, 115 + offset, 176)).save(path)
        w = self.open_window([str(source)])
        w.hair.yolo.threads.setValue(1)
        w.run_hair(paths)
        self.wait_for(lambda: "hair" not in w.manual and sum(e["count"] for e in w.hair.index.values()) == 2,
                      timeout=60)
        expected = {key: entry["count"] for key, entry in w.hair.index.items()}
        workers = set()
        barrier = Barrier(2, timeout=5)
        sessions = set()
        inference_barrier = Barrier(2, timeout=10)

        def concurrent_infer(session, image):
            sessions.add(id(session))
            inference_barrier.wait()
            return infer(session, image)

        def analyze(*args):
            workers.add(get_ident())
            barrier.wait()
            return sample_hair(*args)

        catalog = Catalog(self.config)
        clear_cache(catalog, "Hair color samples")
        catalog.db.close()
        with (patch("footagefinder.hair.sample_hair", side_effect=analyze),
              patch("footagefinder.models.infer", side_effect=concurrent_infer)):
            w.hair.yolo.threads.setValue(2)
            w.run_hair(paths)
            self.wait_for(lambda: "hair" not in w.manual, timeout=60)
        self.assertEqual(len(workers), 2)
        self.assertEqual(len(sessions), 2)
        self.assertEqual({key: entry["count"] for key, entry in w.hair.index.items()}, expected)
        catalog = Catalog(self.config)
        stored = catalog.db.execute("SELECT shade FROM hair_samples ORDER BY media,ordinal").fetchall()
        self.assertTrue(stored)
        catalog.db.execute("ALTER TABLE hair_samples DROP COLUMN shade")
        catalog.db.close()
        migrated = Catalog(self.config)
        self.addCleanup(migrated.db.close)
        self.assertEqual(stored, migrated.db.execute("SELECT shade FROM hair_samples ORDER BY media,ordinal").fetchall())

    def test_thumbnail_and_sort_controls_across_filters(self):
        from footagefinder.skin_tones import SECTIONS

        w = self.open_window([str(self.sample_library())])
        for controls in (w.labels.thumbnails, w.skin_tones.thumbnails, w.cast_thumbnails, w.groups.thumbnails):
            combo = controls.thumbnail_size
            self.assertEqual([combo.itemText(i) for i in range(combo.count())], ["Tiny", "Small", "Medium", "Large", "XL"])
            self.assertEqual(combo.currentText(), "Medium")
            for name, scale in zip(("Tiny", "Small", "Medium", "Large", "XL"), (0.4, 0.64, 1, 1.5, 2)):
                combo.setCurrentText(name)
                for view, icon, cell in controls.views:
                    self.assertEqual(view.iconSize(), icon * scale)
                    if cell.isValid():
                        self.assertEqual(view.gridSize(), cell - icon + icon * scale)
        w.labels.set_index({"Zebra": {"count": 3, "thumb": None}, "Bird": {"count": 1, "thumb": None}})
        self.assertEqual(w.labels.model.keys, ["Bird", "Zebra"])
        w.labels.thumbnails.sort.setCurrentText("Matches")
        self.assertEqual(w.labels.model.keys, ["Zebra", "Bird"])
        a, b = list(SECTIONS["Category"])[:2]
        w.skin_tones.set_index({a: 1, b: 3})
        self.assertEqual(w.skin_tones.model.keys, [a, b])
        w.skin_tones.thumbnails.sort.setCurrentText("Matches")
        self.assertEqual(w.skin_tones.model.keys, [b, a])
        w.identities = [dict(id=i, person=i, title=str(i), count=n) for i, n in ((20, 4), (10, 1))]
        w.show_cast()
        self.assertEqual([c["id"] for c in w.cast.cards.items[:2]], [10, 20])
        w.cast_thumbnails.sort.setCurrentText("Matches")
        self.assertEqual([c["id"] for c in w.cast.cards.items[:2]], [20, 10])

    def test_filter_thumbnail_preferences_survive_restart(self):
        w = self.open_window([str(self.sample_library())])
        choices = [("Tiny", "Matches"), ("Large", "Default"), ("XL", "Matches"), ("Small", "Default")]

        def selectors(window):
            return [window.cast_thumbnails, window.labels.thumbnails, window.skin_tones.thumbnails, window.hair]

        for controls, (size, order) in zip(selectors(w), choices, strict=True):
            controls.thumbnail_size.setCurrentText(size)
            controls.sort.setCurrentText(order)
        w.close()
        reopened = self.open_window([])
        self.assertEqual([(c.thumbnail_size.currentText(), c.sort.currentText()) for c in selectors(reopened)], choices)

    def test_sort_progress_preserves_sample_row(self):
        from footagefinder.activity import Activity
        from footagefinder.search import Query

        activity = Activity(None)
        self.addCleanup(activity.close)
        hair = Job("Hair Color", background=True)
        activity.begin(hair)
        activity.update_task(hair, 0, 1, ("Samples", 399, 37297))
        for done in (400, 421):
            queue = WorkQueue("Sort")
            queue.append([WorkItem("Visual clusters", Event(), query=Query(order="Visual clusters"))])
            queue.dispatch().begin_phase("Counting matches", 40040)
            activity.begin(queue)
            activity.update_task(hair, 0, 1, ("Samples", done, 37297))
            self.assertEqual(activity.labels[1].text(), "Samples")
            self.assertEqual(activity.bars[1].value(), done)
            self.assertIn("Visual clusters", activity.labels[2].text())
            activity.finish(queue)
            self.assertEqual(activity.labels[1].text(), "Samples")
        activity.finish(hair)

    def test_hair_grid_sizes_and_sort(self):
        source = self.sample_library()
        panel = self.open_window([str(source)]).hair
        image = BytesIO()
        Image.new("RGB", (32, 24), "brown").save(image, format="PNG")
        entry = {"thumb": image.getvalue(), "rgb": (90, 50, 30)}
        panel.set_index({key: dict(entry, count=count) for key, count in
                         [("2", 4), ("1.80", 8), ("1", 1)]})
        self.assertEqual(panel.thumbnail_size.currentText(), "Medium")
        self.assertEqual(panel.model.keys, ["1", "1.80", "2"])
        panel.search.setText("black")
        panel.toggle("1", True)
        panel.sort.setCurrentText("Matches")
        self.assertEqual(panel.model.keys, ["1.80", "1"])
        widths = []
        self.assertEqual(panel.thumbnail_size.count(), 5)
        for name in ("Tiny", "Small", "Medium", "Large", "XL"):
            panel.thumbnail_size.setCurrentText(name)
            widths.append(panel.list.gridSize().width())
            self.assertEqual(panel.decoration("1").availableSizes(), [panel.list.iconSize()])
        self.assertEqual(widths, sorted(set(widths)))
        panel.sort.setCurrentText("Default")
        self.assertEqual(panel.model.keys, ["1", "1.80"])
        self.assertEqual(panel.excluded, {"1"})

    def test_shade_groups_on_populated_catalog(self):
        from footagefinder.catalog import Target
        from footagefinder.hair import HairSample
        from footagefinder.skin_tones import CHART_ALIASES

        self.use_local_tasks()
        source = self.sample_library()
        catalog = Catalog(self.config)
        preview = jpeg(Image.new("RGB", (32, 32), "brown"))
        with catalog.db:
            for i, (shades, rgb) in enumerate((
                (("1", "1.80"), (217, 182, 179)),
                (("1.80",), (214, 170, 163)),
                (("10",), (110, 87, 88)),
            ), 1):
                target = Target(i, source / f"{i}.jpg", 0, False)
                box = (2, 2, 20, 20)
                catalog.save_hair(target, (64, 64), [
                    HairSample(box, .9, rgb, preview, 100, preview, key) for key in shades
                ])
                catalog.save_skin_tones(target, (64, 64), [
                    SkinSample(rgb, .9, preview, box, preview, 100, "")
                ])
        catalog.db.close()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning and len(w.hair.index) == 3)
        hair, skin = w.hair, w.skin_tones
        def visible():
            return {item["media"] for item in w.grid.cards.items}
        hair.toggle("1", False)
        self.wait_for(lambda: visible() == {1})
        hair.distance.setValue(3)
        self.wait_for(lambda: visible() == {1, 2})
        self.assertEqual(hair.included, {"1", "1.80"})
        self.assertEqual(hair.index["1.80"]["count"], 2)
        hair.search.setText("1 black natural")
        self.assertEqual(hair.model.keys, ["1.80"])
        hair.search.clear()
        hair.toggle("1.80", True)
        self.wait_for(lambda: visible() == {3})
        hair.distance.setValue(0)
        self.assertEqual(hair.excluded, {"1", "1.80"})
        hair.clear.click()
        self.wait_for(lambda: visible() == {1, 2, 3})
        fair, light = CHART_ALIASES["Fair"], CHART_ALIASES["Light"]
        skin.distance.setValue(12)
        rep = skin.representative[fair]
        self.assertEqual(set(skin.members[rep]), {fair, light})
        self.assertEqual(skin.index[rep], 2)
        skin.toggle(rep, True)
        self.wait_for(lambda: visible() == {3})
        skin.toggle(rep, False)
        self.wait_for(lambda: visible() == {1, 2})
        skin.toggle("Light", False)
        self.wait_for(lambda: visible() == {2})
        skin.clear_section("Skin tone")
        self.assertEqual(skin.included, {"Light"})
        skin.distance.setValue(0)
        skin.clear_filters()
        self.wait_for(lambda: visible() == {1, 2, 3})
        self.assertEqual(skin.index[fair], 1)
        self.assertEqual(skin.index[light], 1)
        hair.distance.setValue(3)
        skin.distance.setValue(12)
        w.close()
        reopened = self.open_window([])
        self.assertEqual((reopened.hair.distance.value(), reopened.skin_tones.distance.value()), (3, 12))

    def test_hair_cards_scan_select_inspect_and_replace(self):
        from footagefinder.hair import sample_hair
        from footagefinder.skin_inspector import SkinInspector

        self.use_local_tasks()
        source = self.sample_library()
        (self.config / SKIN_MODEL).touch()
        w = self.open_window([str(source)])
        path = str(source / "1.jpg")
        rgb = np.full((64, 64, 3), (31, 20, 16), np.uint8)
        rgb[:, 32:] = (235, 203, 166)
        info = (np.ones(1, np.float32), 10, (0, 0))
        detections = [("Hair", .9, (0, 0, 32, 64), info), ("Hair", .8, (32, 0, 32, 64), info)]
        samples = list(sample_hair(rgb, detections, np.ones((1, 16, 16), np.float32), 10, (0, 0)))
        with patch("footagefinder.catalog.Models") as models:
            parse = models.return_value.hair_segments
            parse.return_value = samples
            w.run_hair((path,))
            self.wait_for(lambda: not w.scanning and len(w.hair.index) == 2)
            self.assertEqual(parse.call_count, 1)
            a, b = w.hair.model.keys
            self.assertFalse(w.hair.decoration(a).isNull())
            self.assertEqual(w.hair.index[a]["count"], 1)
            w.filter_from_preview("Hair color", a, "Include")
            self.wait_for(lambda: len(w.grid.cards.items) == 1)
            self.assertEqual(w.grid.cards.items[0]["path"], path)
            w.grid.setCurrentIndex(w.grid.cards.index(0))
            w.preview.inspect_hair.click()
            dialog = w.preview.findChild(SkinInspector)
            self.assertEqual(dialog.faces.count(), 2)
            self.assertIn("Nearest hair shade", dialog.info.text())
            dialog.close()
            w.hair.toggle(b, True)
            self.wait_for(lambda: not w.grid.cards.items)
            w.hair.clear.click()
            parse.return_value = []
            w.run_hair((path,))
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(parse.call_count, 1)
            self.assertEqual(set(w.hair.index), {a, b})
            w.run_hair()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(parse.call_count, 3)
            w.search.setText("2.jpg")
            self.wait_for(lambda: w.grid.cards.rowCount() == 1)
            parse.return_value = samples
            w.hair.run_missing.click()
            self.wait_for(lambda: not w.scanning and bool(w.grid.cards.items[0]["hair"]))
            self.assertEqual(parse.call_count, 4)
            w.hair.run_missing.click()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(parse.call_count, 4)
            w.search.clear()
            self.wait_for(lambda: w.grid.cards.rowCount() == 3)
            self.assertEqual([bool(i["hair"]) for i in sorted(w.grid.cards.items, key=lambda i: i["path"])],
                             [True, True, False])
            parse.return_value = []
            catalog = Catalog(self.config)
            clear_cache(catalog, "Hair color samples")
            catalog.db.close()
            w.run_hair()
            self.wait_for(lambda: not w.scanning and not w.hair.index)
            self.assertEqual(len(w.grid.cards.items), 3)

    def test_skin_tones_replace_results_independently_of_segments(self):
        self.use_local_tasks()
        source = self.sample_library()
        w = self.open_window([str(source)])
        self.assertFalse(w.skin_tones.model.keys)
        self.assertEqual(w.skin_tones.model.rowCount(), 0)
        self.assertFalse(w.skin_tones.index)
        self.assertEqual(w.skin_tones.threshold.value(), 0)
        self.assertEqual(w.skin_tones.threshold.suffix(), "%")
        self.assertFalse(w.skin_tones.run_all.isEnabled())
        w.skin_tones.manage.click()
        dialog = w.labels.manager
        response = BytesIO(b"checkpoint")
        response.headers = {"Content-Length": "10"}
        with (
            patch("footagefinder.yolo.urlopen", return_value=response),
            patch("footagefinder.yolo.export_detector",
                  side_effect=lambda data, checkpoint: checkpoint.with_suffix(".onnx").write_bytes(b"model")),
            patch("footagefinder.yolo.model_details", return_value=(5, 4, "segment")),
        ):
            dialog.table.cellWidget(dialog.checks[SKIN_MODEL].row(), 3).click()
            self.wait_for(lambda: dialog.job is None)
            dialog.accept()
        self.assertTrue(w.skin_tones.run_all.isEnabled())
        self.assertNotIn(SKIN_MODEL, w.labels.enabled)
        self.assertEqual(w.segments.detector.count(), 0)

        box = [8, 8, 48, 48]

        def sample(rgb, score, size):
            image = BytesIO()
            Image.new("RGBA", size, (*rgb, 255)).save(image, format="PNG")
            mask = BytesIO()
            Image.new("L", (48, 48), 2).save(mask, format="PNG")
            return SkinSample(rgb, score, image.getvalue(), tuple(box), mask.getvalue(), 48 * 48, "")

        first_fair = sample((217, 182, 179), .74, (20, 24))
        # The mocked detections below are assigned in filename order.
        w.skin_tones.yolo.threads.setValue(1)
        best_fair = sample(first_fair.rgb, .96, (24, 28))
        tan = sample((187, 145, 123), .65, (20, 24))
        deep = sample((110, 87, 88), .95, (20, 24))
        with patch("footagefinder.catalog.Models") as models:
            parse = models.return_value.face_segments
            parse.side_effect = [
                ([("Face", .95, box)], [first_fair, tan]),
                ([("Face", .95, box)], [first_fair]),
                ([("Face", .96, box)], [deep, best_fair]),
                ([], [deep]),
                ([], []), ([], []), ([], []), ([], []),
            ]
            model = "other-seg.onnx"
            (self.config / model).touch()
            w.labels.segment_models.update({SKIN_MODEL, model})
            w.labels.set_models([OBJECT_MODEL, model], OBJECT_MODEL)
            w.labels.models_changed.emit()
            models.return_value.objects.return_value = [("Other", .9, box)]
            w.run_segments((str(source / "1.jpg"),))
            self.wait_for(lambda: not w.scanning and "Other" in w.segments.index)
            parse.assert_not_called()
            self.assertNotIn("Fair", w.skin_tones.index)

            w.run_skin_tones((str(source / "1.jpg"),))
            self.wait_for(lambda: not w.scanning and "Fair" in w.skin_tones.index and w.skin_tones.index["Fair"] == 1)
            self.assertTrue(w.skin_tones.decoration("Fair").isValid())
            self.assertEqual(parse.call_count, 1)
            self.assertFalse(w.identities)
            w.labels.set_models([OBJECT_MODEL, SKIN_MODEL, model], OBJECT_MODEL)
            w.labels.models_changed.emit()
            w.segments.detector.setCurrentIndex(w.segments.detector.findData(SKIN_MODEL))
            self.assertFalse(w.segments.index)
            models.return_value.objects.return_value = [("Face", .95, box)]
            w.run_segments()
            self.wait_for(lambda: not w.scanning and w.segments.caption("Face") == "Face (3)")
            self.assertEqual(parse.call_count, 1)
            self.assertNotIn("Tan", w.skin_tones.index)
            w.run_skin_tones()
            self.assertFalse(w.skin_tones.model.keys)
            self.wait_for(lambda: not w.scanning and "Deep" in w.skin_tones.index and w.skin_tones.index["Deep"] == 1)
            self.assertEqual(w.segments.index["Face"]["count"], 3)
            counts = [w.skin_tones.index[tone] for tone in w.skin_tones.model.keys]
            self.assertEqual(counts, sorted(counts, reverse=True))
            self.assertEqual(w.skin_tones.model.keys[0], "Fair")
            self.assertEqual(counts[0], 2)
            self.assertEqual(w.skin_tones.model.keys, ["Fair", "Deep"])
            self.assertEqual(w.skin_tones.sections["Undertone"][0].keys, ["Cool"])

            w.skin_tones.toggle("Deep", False)
            self.wait_for(lambda: len(w.grid.cards.items) == 1)
            self.assertEqual(w.grid.cards.items[0]["title"], "3.jpg")
            self.assertEqual(w.skin_tones.caption("Deep"), "Deep (1)")
            self.assertEqual(w.skin_tones.included, {"Deep"})
            w.grid.setCurrentIndex(w.grid.cards.index(0))

            def properties():
                return [w.preview.table.item(i, 0).text() for i in range(w.preview.table.rowCount())]

            self.assertEqual(properties().count("Skin tone"), 1)
            self.assertNotIn("Sampled skin color", properties())
            self.assertIn("95.0%", w.preview.table.item(properties().index("Skin tone"), 1).text())
            w.skin_tones.threshold.setValue(96)
            self.wait_for(lambda: not w.grid.cards.items)
            self.assertEqual(w.skin_tones.index["Fair"], 1)
            w.skin_tones.threshold.setValue(95)
            self.wait_for(lambda: len(w.grid.cards.items) == 1)
            self.assertEqual(parse.call_count, 4)
            w.grid.setCurrentIndex(w.grid.cards.index(0))
            w.skin_tones.clear.click()
            w.skin_tones.threshold.setValue(0)
            self.wait_for(lambda: len(w.grid.cards.items) == 3)
            w.run_skin_tones((str(source / "3.jpg"),))
            self.assertFalse(w.skin_tones.index)
            self.assertNotIn("Skin tone", properties())
            self.wait_for(lambda: not w.scanning and "Deep" not in w.skin_tones.index
                          and w.skin_tones.index.get("Fair") == 2)
            self.assertEqual(w.skin_tones.index["Fair"], 2)
            self.assertNotIn("Skin tone", properties())
            self.assertEqual(parse.call_count, 5)
            w.run_skin_tones()
            self.assertFalse(w.skin_tones.model.keys)
            self.wait_for(lambda: not w.scanning and not any(
                item["observations"] for item in w.grid.cards.items))
            self.assertEqual(w.segments.caption("Face"), "Face (3)")
            models.return_value.faces.assert_not_called()

    def test_skin_tones_video_inspector(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "videos"
        source.mkdir()
        (self.config / SKIN_MODEL).touch()
        write_clip(source / "faces.mp4")
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 1)
        w.frame_analysis.frame_count.setValue(2)

        def detect(rgb, model, settings, lock):
            samples = []
            for x in (10, 80):
                mask = BytesIO()
                Image.new("L", (32, 32), 3).save(mask, format="PNG")
                color = tuple(np.rint(np.median(rgb[20:52, x:x+32], axis=(0, 1))).astype(int).tolist())
                samples.append(SkinSample(color, .85, mask.getvalue(), (x, 20, 32, 32),
                                          mask.getvalue(), 1024, ""))
            return [], samples

        with patch("footagefinder.catalog.Models") as models:
            models.return_value.face_segments.side_effect = detect
            w.skin_tones.run_all.click()
            self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 1
                          and len(w.grid.cards.items[0]["observations"]) == 4)
        w.grid.setCurrentIndex(w.grid.cards.index(0))
        w.preview.inspect.click()
        dialog = self.app.activeModalWidget()
        self.assertEqual(dialog.faces.count(), 4)
        for n in (3, 0, 2, 1):
            dialog.faces.setCurrentIndex(n)
            self.wait_for(lambda: dialog.image is not None)
            dialog.resize(650, 460)
            self.app.processEvents()
            x, y, width, height = dialog.sample["box"]
            region = dialog.image[y:y+height, x:x+width]
            median = np.median(region[dialog.codes >= 2], axis=0)
            self.assertEqual(tuple(np.rint(median)), dialog.sample["rgb"])
            self.assertIn("85.0%", dialog.info.text())
        dialog.layers[2].click()
        self.assertFalse(any(layer.isChecked() for layer in dialog.layers))
        dialog.close()

    def test_skin_tones_section_buttons_and_restore(self):
        source = self.sample_library()
        db = Catalog(self.config).db
        with db:
            db.execute("INSERT INTO skin_frames VALUES(1,0,'[[196,142,118]]')")
            db.execute("INSERT INTO skin_frames VALUES(2,0,'[[187,145,123]]')")
        db.close()
        w = self.open_window([str(source)])
        p = w.skin_tones
        group = "Tan / Caramel / Honey"
        w.tabs.setCurrentWidget(p)
        scan = w.stop
        for section, key in (("Undertone", "Golden"), ("Skin tone", group), ("Category", "Tan")):
            view = next(v for v in p.findChildren(type(p.list)) if v.accessibleName() == section)
            model = view.model()
            point = view.visualRect(model.index(model.keys.index(key))).center()
            QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, point)
        self.assertIs(w.stop, scan)
        self.wait_for(lambda: len(w.grid.cards.items) == 1)
        p.sections["Undertone"][1].click()
        self.wait_for(lambda: len(w.grid.cards.items) == 2)
        self.assertEqual(p.included, {"Tan", group})
        p.toggle("Olive", True)
        p.search.setText("Honey")
        self.assertEqual(p.sections["Skin tone"][0].keys, [group])
        self.assertIn("Olive", p.sections["Undertone"][0].keys)
        w.close()
        w = self.open_window([])
        p = w.skin_tones
        self.assertEqual(p.included, {"Tan", group})
        self.assertEqual(p.excluded, {"Olive"})
        p.invert.click()
        self.assertEqual(p.excluded, {"Tan", group})
        self.assertEqual(p.included, {"Olive"})
        p.invert.click()
        p.sections["Category"][1].click()
        self.assertEqual(p.included, {group})
        p.sections["Skin tone"][1].click()
        self.assertFalse(p.included)
        self.assertEqual(p.excluded, {"Olive"})
        p.clear.click()
        self.assertFalse(p.excluded)

    def test_skin_tones_seven_swatches_one_result(self):
        source = self.sample_library()
        db = Catalog(self.config).db
        with db:
            db.execute("INSERT INTO skin_frames VALUES(1,0,'[[183,150,136]]')")
        db.close()
        w = self.open_window([str(source)])
        w.grid.setCurrentIndex(w.grid.cards.index(0))
        self.assertEqual(w.skin_tones.model.keys, ["Medium"])
        self.assertEqual(sum(w.preview.table.item(i, 0).text() == "Skin tone"
                             for i in range(w.preview.table.rowCount())), 1)
        w.filter_from_preview("Skin tone", "Medium Olive", "Include")
        self.wait_for(lambda: len(w.grid.cards.items) == 1)
        w.skin_tones.clear.click()
        w.skin_tones.threshold.setValue(50)
        self.wait_for(lambda: not w.skin_tones.model.keys)
        w.close()
        w = self.open_window([])
        self.assertEqual(w.skin_tones.threshold.value(), 50)
        self.assertFalse(w.skin_tones.model.keys)
        w.reset.click()
        self.wait_for(lambda: w.skin_tones.model.keys == ["Medium"])

    def test_parallel_media_scan(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "photos"
        source.mkdir()
        w = Window([], data=self.config, config=self.config)
        self.addCleanup(w.close)
        self.assertEqual(w.sources.scan_threads.value(), 1)
        self.assertFalse(w.sources.stop.isEnabled())
        w.sources.scan_threads.setValue(2)
        for name, color in (("a", "red"), ("b", "blue"), ("c", "green"), ("d", "green")):
            Image.new("RGB", (96, 96), color).save(source / f"{name}.png")
        barrier = Barrier(2, timeout=5)
        workers = set()

        def preview(path, pixels):
            if path.stem in ("a", "b"):
                workers.add(get_ident())
                barrier.wait()
            return image_preview(path, pixels)

        with patch("footagefinder.catalog.image_preview", side_effect=preview) as prepare:
            w.sources.add_folders([str(source)])
            w.sources.refresh_media.click()
            self.assertTrue(w.sources.stop.isEnabled())
            self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 4)
            self.assertEqual(prepare.call_count, 3)
        self.assertEqual(len(workers), 2)
        self.assertEqual(len({item["media"] for item in w.grid.cards.items}), 3)
        self.assertFalse(w.sources.stop.isEnabled())
        w.close()
        reopened = self.open_window([])
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.sources.scan_threads.value(), 2)
        self.wait_for(lambda: not reopened.scanning and reopened.grid.cards.rowCount() == 4)
        self.assertIn("4 reused", reopened.activity.status.text())

    def test_video_discovery_retains_excluded_images_and_detects_missing_paths(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        indexer = Indexer(root)
        photo = root / "photo.jpg"
        clip = root / "clip.mp4"
        removed = root / "removed.mp4"
        alternate_spelling = root / "REMOVED.mp4"
        indexer.paths = [photo, clip, removed, alternate_spelling]
        indexer.kind = "Video"
        indexer.video_only_scan = True
        indexer.image_roots = {}
        eligible, missing = indexer.plan_listing(
            {root: [(photo.name, 20, 100), (clip.name, 40, 200), ("new.MOV", 80, 300)]}, Event()
        )
        self.assertEqual(eligible, {clip: (40, 200), root / "new.MOV": (80, 300)})
        self.assertEqual(list(map(str, missing)), [str(removed), str(alternate_spelling)])

    def test_media_type_refresh_filters_before_reading_dimensions(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "mixed"
        source.mkdir()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        photo, video = source / "one.PNG", source / "two.mp4"
        Image.new("RGB", (96, 128), "blue").save(photo)
        write_clip(video, size=(96, 128))
        probe = self.enterContext(patch.object(ScanTasks, "dimensions", autospec=True, side_effect=ScanTasks.dimensions))
        digest = self.enterContext(patch.object(ScanTasks, "digest", autospec=True, side_effect=ScanTasks.digest))
        w.orientation.setCurrentText("Portrait")
        w.kind.setCurrentText("Image")
        folder, = w.sources.source_items()
        folder.setCheckState(w.sources.IMAGES, Qt.Unchecked)
        self.wait_for(lambda: not w.scanning)
        probe.assert_not_called()
        digest.assert_not_called()
        for kind, path in (("Video", video), ("Image", photo)):
            w.kind.setCurrentText(kind)
            if kind == "Image":
                folder.setCheckState(w.sources.IMAGES, Qt.Checked)
            w.load_media()
            self.wait_for(lambda: not w.scanning and [i["path"] for i in w.grid.cards.items] == [str(path)])
            self.assertEqual([call.args[1] for call in probe.call_args_list], [path])
            self.assertEqual([call.args[1] for call in digest.call_args_list], [path])
            self.assertEqual(Path(w.grid.cards.items[0]["path"]), path)
            probe.reset_mock()
            digest.reset_mock()
        w.kind.setCurrentText("All media")
        w.load_media()
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 2)
        probe.assert_not_called()
        digest.assert_not_called()

    def test_manual_detectors_respect_media_type_and_orientation(self):
        from footagefinder.jobs import QueueJob

        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "mixed"
        source.mkdir()
        for name, size in (("wide", (128, 96)), ("tall", (96, 128))):
            Image.new("RGB", size, "red").save(source / f"{name}.png")
            write_clip(source / f"{name}.mp4", size=size)
        w = self.open_window([str(source)])
        w.enable_faces.setChecked(True)
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 4)
        selected = tuple(str(path) for path in source.iterdir())
        catalog = Catalog(self.config)
        self.addCleanup(catalog.db.close)
        with catalog.db:
            catalog.db.execute("INSERT INTO skin_frames SELECT id,0,'[]' FROM media")
        pack = self.config / "Twemoji.zip"
        write_pack(pack, "Twemoji")
        w.overlays.import_packs([pack])
        w.overlays.toggle("1f602", False)
        self.enterContext(patch("footagefinder.censorships.ensure_checkpoint"))
        with patch.object(QueueJob, "enqueue", autospec=True, return_value=False) as enqueue:
            for processor, kind, orientation, selection, expected in (
                ("faces", "Image", "Portrait", (), "tall.png"),
                ("poses", "Video", "Landscape", selected, "wide.mp4"),
                ("skin_tones", "Image", "Landscape", selected, "wide.png"),
                ("hair", "Video", "Portrait", (), "tall.mp4"),
                ("objects", "Video", "Landscape", selected, "wide.mp4"),
                ("segments", "Image", "Landscape", selected, "wide.png"),
                ("overlays", "Image", "Portrait", selected, "tall.png"),
                ("censorships", "Video", "Portrait", selected, "tall.mp4"),
                ("depth", "Image", "Landscape", (), "wide.png"),
                ("audio", "Video", "Landscape", (), "wide.mp4"),
            ):
                with self.subTest(processor=processor):
                    w.kind.setCurrentText(kind)
                    w.orientation.setCurrentText(orientation)
                    if processor == "segments":
                        w.run_segments(selection)
                    else:
                        w.scan("Detection", "Detecting", {processor}, selected=selection)
                    self.wait_for(lambda: processor not in w.manual)
                    self.assertEqual([call.args[2].path.name for call in enqueue.call_args_list], [expected])
                    enqueue.reset_mock()
            remaining = {Path(path).name for path, in catalog.db.execute(
                "SELECT path FROM files JOIN skin_frames USING(media)")}
            self.assertEqual(remaining, {"tall.png", "wide.mp4", "tall.mp4"})
            w.kind.setCurrentText("Video")
            w.orientation.setCurrentText("Portrait")
            w.scan("Media refresh", "Loading media", {"audio", "hair", "skin_tones"}, missing_only=True)
            self.wait_for(lambda: not w.scanning)
            self.assertEqual({(call.args[0].processor, call.args[2].path.name) for call in enqueue.call_args_list},
                             {(key, "tall.mp4") for key in ("audio", "hair", "skin_tones")})

    def test_orientation_refresh_reads_dimensions_before_sampling(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "mixed"
        source.mkdir()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        portrait = source / "portrait.mp4"
        landscape = source / "landscape.mp4"
        write_clip(portrait, size=(96, 128))
        write_clip(landscape)
        invalid = source / "invalid.mp4"
        invalid.write_bytes(b"broken")
        sample = self.enterContext(patch.object(ScanTasks, "sample", autospec=True, side_effect=ScanTasks.sample))
        digest = self.enterContext(patch.object(ScanTasks, "digest", autospec=True, side_effect=ScanTasks.digest))
        probe = self.enterContext(patch.object(ScanTasks, "dimensions", autospec=True, side_effect=ScanTasks.dimensions))
        w.orientation.setCurrentText("Portrait")
        w.load_media()
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 1)
        self.assertEqual([call.args[1] for call in sample.call_args_list], [portrait])
        self.assertEqual([call.args[1] for call in digest.call_args_list], [portrait])
        self.assertEqual(w.scan_counts, (2, 2, 1))
        self.assertRegex(w.activity.output.toPlainText(), r"Failed item \d+ \(Unreadable media\)")
        invalid.unlink()
        probe.reset_mock()
        w.orientation.setCurrentText("Landscape")
        w.load_media()
        self.wait_for(lambda: not w.scanning and [i["path"] for i in w.grid.cards.items] == [str(landscape)])
        probe.assert_not_called()
        self.assertEqual([call.args[1] for call in sample.call_args_list], [portrait, landscape])
        self.assertEqual(Path(w.grid.cards.items[0]["path"]), landscape)
        self.assertEqual(w.scan_counts, (1, 1, 1))

    def test_dimension_progress_with_slow_first_probe(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "mixed"
        source.mkdir()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        w.sources.scan_threads.setValue(2)
        w.orientation.setCurrentText("Portrait")
        for n in range(130):
            (source / f"{n}.png").touch()

        threads, calls = set(), []
        lock, slow, second = Lock(), Event(), Event()
        def probe(tasks, path):
            with lock:
                calls.append(path)
                index = len(calls)
                threads.add(get_ident())
            if index == 1:
                slow.wait(10)
            elif index == 2:
                second.wait(10)
            return (128, 64)

        with patch.object(ScanTasks, "dimensions", probe):
            self.addCleanup(slow.set)
            self.addCleanup(second.set)
            w.load_media()
            self.wait_for(lambda: len(calls) == 2)
            QTest.qWait(250)
            second.set()
            self.wait_for(lambda: len(calls) == 130 and "files/s" in w.activity.bar.text())
            self.assertEqual("Reading dimensions", w.scan_job.task.stage)
            self.assertIn("remaining", w.activity.bar.text())
            self.assertEqual(len(threads), 2)
            slow.set()
            self.wait_for(lambda: not w.scanning)

    def test_portrait_refresh_rechecks_changed_files_after_restart(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "photos"
        source.mkdir()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        square = source / "changed.jpg"
        Image.new("RGB", (96, 96), "red").save(square)
        w.orientation.setCurrentText("Portrait")
        w.load_media()
        self.wait_for(lambda: not w.scanning)
        self.assertEqual(w.scan_counts, (0, 0, 0))
        w.close()
        reopened = self.open_window([])
        exif = Image.Exif()
        exif[274] = 6
        Image.new("RGB", (640, 320), "green").save(square, exif=exif)
        reopened.load_media()
        self.wait_for(lambda: not reopened.scanning and reopened.grid.cards.rowCount() == 1)
        self.assertEqual(reopened.scan_counts, (1, 1, 1))
        self.assertEqual(reopened.orientation.currentText(), "Portrait")

    def test_damaged_images_do_not_stop_refresh_or_detection_batch(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "photos"
        source.mkdir()
        bad, good = source / "bad.jpg", source / "good.jpg"
        for path, color in ((bad, "red"), (good, "blue")):
            Image.new("RGB", (128, 192), color).save(path)
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 2)
        bad.write_bytes(bad.read_bytes()[:-16])
        detector = self.enterContext(patch("footagefinder.catalog.Models")).return_value.objects
        detector.return_value = [("Phone", 0.9, None)]
        w.scan("Selected", "Detecting", {"objects"}, selected=[str(bad), str(good)])
        self.wait_for(lambda: not w.scanning and "Phone" in w.labels.index)
        self.assertRegex("\n".join(w.activity.diagnostics), r"Skipped objects for item \d+ \(analysis failed\)")
        detector.assert_called_once()
        (source / "broken.png").write_bytes(b"not an image")
        w.orientation.setCurrentText("Portrait")
        w.load_media()
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 1)
        self.assertEqual(w.scan_failures, 2)
        self.assertNotIn(str(source), w.activity.output.toPlainText())
        self.assertEqual(Path(w.grid.cards.items[0]["path"]), good)

    def test_refresh_skips_audio_only_mp4_and_indexes_new_video(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "private-audio-root"
        source.mkdir()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        audio = source / "audio.mp4"
        with av.open(str(audio), "w") as output:
            stream = output.add_stream("aac", rate=48000)
            frame = av.AudioFrame.from_ndarray(np.zeros((2, 1024), dtype=np.float32), format="fltp", layout="stereo")
            frame.sample_rate = 48000
            output.mux(stream.encode(frame))
            output.mux(stream.encode())
        clip = source / "new.mp4"
        for i, orientation in enumerate(("Portrait", "Portrait", "Any Orientation", "Landscape")):
            if i == 1:
                write_clip(clip, size=(96, 128))
            w.orientation.setCurrentText(orientation)
            w.load_media()
            self.wait_for(lambda: not w.scanning)
            self.assertIn("1 skipped", w.activity.status.text())
            self.assertEqual(w.scan_failures, 0)
            trace = "\n".join(w.activity.diagnostics)
            self.assertRegex(trace, r"Skipped item \d+ \(no video stream\)")
            for copy in (w.activity.copy_output, w.activity.copy_diagnostics):
                copy()
                for private in (source.name, clip.name, audio.name):
                    self.assertNotIn(private, QApplication.clipboard().text())
            expected = int(i > 0 and orientation != "Landscape")
            self.wait_for(lambda: w.grid.cards.rowCount() == expected)
            self.assertEqual(next(w.sources.source_items()).text(w.sources.TOTAL), str(int(i > 0)))

    def test_refresh_skips_missing_video_decoders_across_batches(self):
        for orientation in ("Any Orientation", "Portrait"):
            with self.subTest(orientation=orientation):
                self.config = Path(self.enterContext(TemporaryDirectory()))
                source = self.config / "videos"
                source.mkdir()
                names = ("a.mp4", "b.mp4", "c.mp4", "d.mp4", "e.mp4")
                for i, name in enumerate(names):
                    path = source / name
                    write_clip(path, size=(64 + 8 * i, 128))
                    if name in ("c.mp4", "d.mp4"):
                        # Keep the video track but remove the codec identifiers.
                        path.write_bytes(path.read_bytes().replace(b"mp4v", b"zzzz").replace(b"esds", b"free"))
                        with av.open(str(path)) as container:
                            self.assertIsNone(container.streams.video[0].cctx)
                w = self.open_window([str(source)], refresh=False)
                w.sources.scan_threads.setValue(2)
                w.orientation.setCurrentText(orientation)
                w.sources.refresh_media.click()
                self.wait_for(lambda: not w.scanning)
                self.assertEqual(w.scan_failures, 2)
                self.assertIn("3 updated, 0 reused, 2 failed", w.activity.status.text())
                self.assertEqual(w.activity.output.toPlainText().count("(Unreadable media)"), 2)
                catalog = Catalog(self.config)
                rows = catalog.db.execute("SELECT path,width,height FROM files JOIN media ON media=id").fetchall()
                catalog.db.close()
                self.assertEqual({(Path(p).name, x, y) for p, x, y in rows},
                                 {("a.mp4", 64, 128), ("b.mp4", 72, 128), ("e.mp4", 96, 128)})
                w.close()

    def test_refresh_continues_after_corrupt_video_and_indexes_replacement(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "videos"
        source.mkdir()
        invalid = source / "b.mp4"
        invalid.write_bytes(b"invalid video")
        for name in ("a", "c"):
            Image.new("RGB", (96, 96), "red" if name == "a" else "blue").save(source / f"{name}.png")
        window = Window([], data=self.config, config=self.config)
        self.addCleanup(window.close)
        window.sources.scan_threads.setValue(3)
        window.sources.add_folders([str(source)])
        window.sources.refresh_media.click()
        self.wait_for(lambda: not window.scanning and window.grid.cards.rowCount() == 2)
        self.assertRegex(window.activity.output.toPlainText(), r"Failed item \d+ \(Unreadable media\)")
        for copy in (window.activity.copy_output, window.activity.copy_diagnostics):
            copy()
            output = QApplication.clipboard().text()
            for private in (str(source), source.name + chr(92), invalid.name, "a.png", "c.png"):
                self.assertNotIn(private, output)
        self.assertIn("2 updated, 0 reused, 1 failed", window.activity.status.text())
        self.assertEqual(window.scan_counts, (3, 3, 2))

        write_clip(invalid)
        window.load_media()
        self.wait_for(lambda: not window.scanning and window.grid.cards.rowCount() == 3)
        self.assertEqual(window.scan_counts, (3, 3, 1))
        self.assertIn("1 updated, 2 reused", window.activity.status.text())

        invalid.write_bytes(b"damaged replacement")
        window.load_media()
        self.wait_for(lambda: not window.scanning and window.grid.cards.rowCount() == 2)
        self.assertEqual(window.scan_counts, (3, 3, 0))
        self.assertIn("0 updated, 2 reused, 1 failed", window.activity.status.text())

    def test_refresh_reports_stalled_second_item_and_resumption(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "private-source-sentinel"
        source.mkdir()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning)
        w.sources.scan_threads.setValue(2)
        for width in (64, 96):
            write_clip(source / f"private-{width}.mp4", size=(width, 128))
        release = Event()
        measure = ScanTasks.measure_index

        def held_read(tasks, path, stage):
            advance = measure(tasks, path, stage)
            if stage == "Demuxing video" and path == list(tasks.index_readings)[1]:
                def record_read(done):
                    advance(done)
                    release.wait(20)
                return record_read
            return advance

        with patch.object(ScanTasks, "measure_index", held_read):
            w.sources.refresh_media.click()
            self.wait_for(lambda: "No progress for" in w.activity.status.text(), update_display=False)
            self.assertIn("Item 2 · Demuxing video", w.activity.status.text())
            self.assertGreater(w.index_watch.reading[2], 0)
            self.assertEqual(w.scan_job.task.done, 1)
            self.assertEqual(w.scan_job.task.total, 2)
            self.assertEqual(w.scan_job.task.rate, "")
            self.assertTrue(w.sources.stop.isEnabled())
            self.assertNotIn("private-", w.activity.status.text())
            release.set()
            self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 2)
        for copy in (w.activity.copy_output, w.activity.copy_diagnostics):
            copy()
            text = QApplication.clipboard().text()
            for transition in ("slow stage=", "resumed", "outcome=updated"):
                self.assertEqual(text.count(f"item=2 {transition}"), 1)
            self.assertNotIn("private-", text)

    def test_stop_parallel_media_scan(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "photos"
        source.mkdir()
        Image.new("RGB", (96, 96), "red").save(source / "known.png")
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 1)
        w.sources.scan_threads.setValue(2)
        for color in ("blue", "green", "white"):
            Image.new("RGB", (96, 96), color).save(source / f"{color}.png")
        release = Event()
        self.addCleanup(release.set)
        started = Event()
        barrier = Barrier(2, action=started.set, timeout=5)

        def preview(path, pixels):
            result = image_preview(path, pixels)
            barrier.wait()
            release.wait(10)
            return result

        with patch("footagefinder.catalog.image_preview", side_effect=preview) as prepare:
            w.sources.refresh_media.click()
            self.wait_for(started.is_set)
            clicked = monotonic()
            w.sources.stop.click()
            self.assertFalse(w.sources.stop.isEnabled())
            self.assertFalse(w.activity.cancel.isEnabled())
            self.wait_for(lambda: not w.scanning)
            self.assertLess(monotonic() - clicked, 1)
            self.assertEqual(prepare.call_count, 2)
            self.assertEqual([i["title"] for i in w.grid.cards.items], ["known.png"])
        w.sources.refresh_media.click()
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 4)
        self.assertIn("3 updated, 1 reused", w.activity.status.text())
        release.set()

    def test_stop_during_video_seek(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "videos"
        source.mkdir()
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning)
        write_clip(source / "clip.mp4")
        started, release, done = Event(), Event(), Event()
        self.addCleanup(release.set)

        def seek(*args):
            started.set()
            release.wait(10)
            result = segment_frame(*args)
            done.set()
            return result

        with patch("footagefinder.catalog.segment_frame", side_effect=seek):
            w.sources.refresh_media.click()
            self.wait_for(started.is_set)
            clicked = monotonic()
            w.activity.cancel.click()
            self.wait_for(lambda: not w.scanning)
            self.assertLess(monotonic() - clicked, 1)
            self.assertEqual(w.grid.cards.rowCount(), 0)
            self.assertTrue(w.sources.refresh_media.isEnabled())
        release.set()
        self.wait_for(done.is_set)
        w.sources.refresh_media.click()
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 1)
        self.assertIn("1 updated", w.activity.status.text())

    def test_manual_queue_yields_and_selected_requests_append(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "media"
        source.mkdir()
        write_clip(source / "clip.mp4")
        paths = [source / "blue.png", source / "red.png"]
        for path in paths:
            Image.new("RGB", (96, 96), path.stem).save(path)
        w = self.open_window([str(source)])
        w.enable_faces.setChecked(True)
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning)
        w.face_threads.setValue(1)
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def detect(*args):
            started.set()
            release.wait(10)
            return []

        scores = dict.fromkeys(w.audio.labels.values(), 0.1)
        with (patch("footagefinder.catalog.Models") as models,
              patch.object(ScanTasks, "audio", return_value=scores) as audio):
            models.return_value.faces.side_effect = detect
            models.return_value.objects.return_value = []
            models.return_value.poses.return_value = []
            w.run_casting.click()
            self.wait_for(started.is_set)
            token = w.stop
            w.audio.run_all.click()
            self.assertIs(w.stop, token)
            self.assertFalse(token.is_set())
            audio_label = next(label for label, controls in zip(w.activity.labels, w.activity.controls)
                               if controls.job is w.manual["audio"])
            self.assertIn("Waiting", audio_label.text())
            w.activity.controls[0].pause.click()
            release.set()
            self.wait_for(lambda: not w.scanning and "audio" not in w.manual)
            audio.assert_called_once()
            self.assertTrue(w.manual["faces"].paused)
            w.activity.controls[0].clear.click()
            self.assertFalse(w.manual)
            for processor in ("objects", "poses"):
                for path in [*paths, paths[0]]:
                    w.scan("Selected", "Detecting", {processor}, selected=[str(path)])
                job = w.manual[processor]
                self.assertEqual(job.task.total, 3)
                self.wait_for(lambda: processor not in w.manual)
                self.assertEqual(job.task.done, 3)
                self.assertEqual((w.activity.bar.value(), w.activity.bar.maximum()), (3, 3))
            self.assertEqual(models.return_value.objects.call_count, 2)
            self.assertEqual(models.return_value.poses.call_count, 2)
            self.wait_for(lambda: w.grid.cards.rowCount() == 3)

    def test_refresh_pause_clear_and_resume(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "images"
        source.mkdir()
        Image.new("RGB", (96, 96), "red").save(source / "red.png")
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 1)
        for color in ("blue", "green"):
            Image.new("RGB", (96, 96), color).save(source / f"{color}.png")
        started, release = Event(), Event()
        self.addCleanup(release.set)
        original = ScanTasks.discover

        def discover(tasks, roots, workers, persistent):
            started.set()
            release.wait(10)
            return original(tasks, roots, workers, persistent)

        with patch.object(ScanTasks, "discover", discover):
            w.load_media()
            self.wait_for(started.is_set)
            w.activity.controls[0].clear.click()
            release.set()
            self.wait_for(lambda: not w.scanning and w.latest_query is w.last_query)
            self.assertEqual([item["title"] for item in w.grid.cards.items], ["red.png"])
        w.load_media()
        controls = w.activity.controls[0]
        controls.pause.click()
        self.wait_for(lambda: w.scan_counts == (1, 3, 0))
        self.assertEqual(controls.pause.text(), "Resume")
        controls.clear.click()
        self.wait_for(lambda: not w.scanning)
        self.assertEqual(w.scan_counts, (1, 3, 0))
        w.load_media()
        controls.pause.click()
        self.wait_for(lambda: w.scan_counts == (1, 3, 0))
        controls.pause.click()
        self.wait_for(lambda: not w.scanning)
        self.assertEqual(w.scan_counts, (3, 3, 2))
        self.assertEqual((w.activity.bar.value(), w.activity.bar.maximum()), (2, 2))
        shutil.copyfile(source / "blue.png", source / "copy.png")
        w.load_media()
        self.wait_for(lambda: not w.scanning and w.scan_counts == (4, 4, 0))
        self.assertEqual((w.activity.bar.value(), w.activity.bar.maximum()), (1, 1))
        self.assertIn("4 reused", w.activity.status.text())

    def test_detector_controls_leave_other_queues_running(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "images"
        source.mkdir()
        for color in ("red", "blue"):
            Image.new("RGB", (96, 96), color).save(source / f"{color}.png")
        w = self.open_window([str(source)])
        w.enable_faces.setChecked(True)
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning)
        w.sources.auto_faces.setChecked(True)
        w.sources.auto_labels.setChecked(True)
        w.sources.auto_poses.setChecked(True)
        w.face_threads.setValue(1)
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def faces(*args):
            started.set()
            release.wait(10)
            return []

        with patch("footagefinder.catalog.Models") as models:
            detector = models.return_value
            detector.faces.side_effect = faces
            detector.objects.return_value = detector.poses.return_value = []
            w.sources.refresh_media.click()
            self.wait_for(started.is_set)
            self.wait_for(lambda: len(w.activity.active) == 2 and w.queues["faces"].task.total == 2)
            self.assertEqual(w.queues["objects"].task.done, 2)
            self.assertEqual(w.queues["poses"].task.done, 2)
            self.assertTrue(w.scanning)
            self.assertFalse(w.sources.refresh_media.isEnabled())
            controls = w.activity.controls[1]
            self.assertIs(controls.job, w.queues["faces"])
            controls.pause.click()
            controls.clear.click()
            self.assertIn("Clearing", w.activity.labels[1].text())
            release.set()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(detector.faces.call_count, 1)
            self.assertIn("Faces Cleared 1/2", w.activity.output.toPlainText())
            self.assertIn("queue_db_ms=", "\n".join(w.activity.diagnostics))
            w.sources.refresh_media.click()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(detector.faces.call_count, 2)
            self.assertEqual(detector.objects.call_count, 2)
            self.assertEqual(detector.poses.call_count, 2)

    def test_parallel_face_detection(self):
        self.use_local_tasks()
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "photos"
        source.mkdir()
        for name, color in (("a", "red"), ("b", "red"), ("c", "blue")):
            Image.new("RGB", (96, 96), color).save(source / f"{name}.png")
        workers = set()
        barrier = Barrier(2, timeout=5)

        def detect(rgb, threshold, previous):
            workers.add(get_ident())
            barrier.wait()
            return [(rgb, np.float32([1, 0]), 0.9, [0, 0, 1, 1])]

        with patch("footagefinder.catalog.Models") as models:
            models.return_value.faces.side_effect = detect
            w = self.open_window([str(source)])
            w.enable_faces.setChecked(True)
            self.addCleanup(w.close)
            self.wait_for(lambda: not w.scanning)
            w.face_threads.setValue(2)
            w.run_casting.click()
            self.wait_for(lambda: not w.scanning and len(w.faces) == 2)
            self.assertEqual(len(workers), 2)
            self.wait_for(lambda: len(w.identities) == 1)
            self.wait_for(lambda: "Face grouping Completed" in w.activity.output.toPlainText())
            w.run_casting.click()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(models.return_value.faces.call_count, 2)

    def test_casting_face_confidence(self):
        self.use_local_tasks()
        source = self.sample_library()
        db = Catalog(self.config).db
        db.execute("DROP TABLE face_runs")
        db.commit()
        db.close()
        with patch("footagefinder.catalog.Models") as models:
            models.return_value.faces.return_value = [
                (np.zeros((32, 32, 3), dtype="uint8"), np.float32([1, 0]), 0.5, [0, 0, 1, 1])
            ]
            w = self.open_window([str(source)])
            w.enable_faces.setChecked(True)
            self.addCleanup(w.close)
            self.assertEqual(w.face_threads.value(), 1)
            w.face_threads.setValue(2)
            self.assertEqual(w.face_confidence.value(), 0.55)
            models.return_value.faces.assert_not_called()
            w.face_confidence.setValue(0.4)
            self.assertFalse(w.confidence_hint.isHidden())
            w.run_casting.click()
            self.wait_for(lambda: not w.scanning and len(w.faces) == 3)
            self.assertTrue(w.confidence_hint.isHidden())
            self.assertEqual(models.return_value.faces.call_args.args[1:], (0.4, 0.55))
            w.close()
            reopened = self.open_window([str(source)])
            self.addCleanup(reopened.close)
            self.assertEqual(reopened.face_threads.value(), 2)
            self.assertEqual(reopened.face_confidence.value(), 0.4)
            self.assertEqual(len(reopened.faces), 3)
            self.assertEqual(models.return_value.faces.call_count, 3)

    def test_memory_panel_follows_visibility_and_preserves_results(self):
        self.use_local_tasks()
        gb = 2**30
        with patch("footagefinder.memory.MemoryUsage") as provider:
            usage = provider.return_value
            usage.sample.return_value = ((12 * gb, 32 * gb), (6 * gb, 24 * gb))
            w = self.open_window([str(self.sample_library())])
            self.addCleanup(w.close)
            self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
            panel = w.memory
            self.assertEqual(panel.ram.text, "RAM  12.00 / 32.00 GB (38%)")
            self.assertEqual(panel.vram.text, "VRAM  6.00 / 24.00 GB (25%)")
            self.assertNotEqual(panel.ram.color, panel.vram.color)
            for width, tab in ((350, w.labels), (700, w.poses)):
                w.split.setSizes([800, width])
                w.tabs.setCurrentWidget(tab)
                self.app.processEvents()
                self.assertTrue(panel.isVisible())
                self.assertLess(panel.geometry().bottom(), w.tabs.y())
                for bar in (panel.ram, panel.vram):
                    self.assertGreater(bar.width(), bar.fontMetrics().horizontalAdvance(bar.text))
            panel.timer.setInterval(20)
            usage.sample.return_value = ((8 * gb, 32 * gb), (18 * gb, 24 * gb))
            self.wait_for(lambda: panel.vram.fraction == 0.75)
            panel.timer.setInterval(60000)
            paths = [i["path"] for i in w.grid.cards.items]
            for resource in ("RAM", "VRAM"):
                before = usage.sample.call_count
                panel.buttons[resource].click()
                self.wait_for(panel.buttons[resource].isEnabled)
                self.assertGreater(usage.sample.call_count, before)
                self.assertEqual(paths, [i["path"] for i in w.grid.cards.items])
                self.assertFalse(w.scanning)
            w.hide()
            self.assertFalse(panel.timer.isActive())
            usage.close.assert_called_once_with()
            w.show()
            self.assertTrue(panel.timer.isActive())
            w.close()

    def test_clear_memory_during_detection(self):
        self.use_local_tasks()
        w = self.open_window([str(self.sample_library())])
        self.addCleanup(w.close)
        self.wait_for(lambda: not w.scanning and w.grid.cards.rowCount() == 3)
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def detect(rgb, model):
            started.set()
            release.wait(15)
            return []

        with patch("footagefinder.catalog.Models") as factory:
            factory.return_value.poses.side_effect = detect
            w.poses.run_all.click()
            self.wait_for(started.is_set)
            tasks = w.indexer.catalog.tasks
            self.assertGreater(tasks.frame_bytes, 0)
            stop = w.stop
            for resource in ("VRAM", "RAM"):
                button = w.memory.buttons[resource]
                button.click()
                self.wait_for(button.isEnabled)
                self.assertIs(stop, w.stop)
                self.assertTrue(w.scanning)
                self.assertFalse(stop.is_set())
                self.assertEqual(w.grid.cards.rowCount(), 3)
                self.assertEqual(tasks.frame_bytes > 0, resource == "VRAM")
            release.set()
            self.wait_for(lambda: not w.scanning)
            self.assertEqual(factory.return_value.poses.call_count, 3)
        w.close()
        catalog = Catalog(self.config)
        self.addCleanup(catalog.db.close)
        self.assertEqual(catalog.db.execute("SELECT count(*) FROM object_runs").fetchone()[0], 3)
        self.assertEqual(catalog.db.execute("SELECT count(*) FROM pose_frames").fetchone()[0], 3)

    def test_filter_tab_hover_close_and_reopen_from_open_menu(self):
        w = self.open_window([str(self.sample_library())])
        w.hide()
        w.setAttribute(Qt.WA_DontShowOnScreen, False)
        w.show()
        self.app.processEvents()
        menu = w.filter_menu
        bar = w.tabs.tabBar()
        for action in menu.actions():
            action.setChecked(action.text() in ("Colors", "Hair Color"))
        index = w.tabs.indexOf(w.hair)
        other = w.tabs.indexOf(w.filter_panels["Colors"])
        close = bar.tabButton(index, QTabBar.RightSide).findChild(QToolButton)
        QTest.mouseMove(bar, bar.tabRect(other).center())
        self.assertFalse(close.isVisible())
        QTest.mouseMove(bar, bar.tabRect(index).center())
        self.assertTrue(close.isVisible())
        QTest.mouseMove(close, close.rect().center())
        self.assertTrue(close.isVisible())
        QTest.mouseClick(close, Qt.LeftButton)
        hair = next(a for a in menu.actions() if a.text() == "Hair Color")
        self.assertFalse(hair.isChecked())
        self.assertFalse(w.tabs.isTabVisible(index))
        view = menu.parentWidget()
        view.popup(w.menuBar().mapToGlobal(QPoint()))
        view.setActiveAction(menu.menuAction())
        QTest.keyClick(view, Qt.Key_Right)
        for action in (hair, next(a for a in menu.actions() if a.text() == "Colors")):
            QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(action).center())
            self.assertTrue(menu.isVisible())
            self.assertTrue(view.isVisible())
        self.assertTrue(w.tabs.isTabVisible(index))
        self.assertFalse(w.tabs.isTabVisible(other))
        menu.close()
        view.close()

    def test_filter_actions_visibility_and_order(self):
        w = self.open_window([str(self.sample_library())])
        actions = {a.text(): a for a in w.filter_menu.actions()}
        self.assertEqual(list(actions), sorted(actions, key=str.casefold))
        self.assertIn("Hair Color", actions)
        self.assertIn("Depth", actions)
        self.assertEqual(len(actions), 13)
        self.assertTrue(all(a.isChecked() for a in actions.values()))
        w.tabs.setCurrentWidget(w.labels)
        w.tabs.tabBar().moveTab(w.tabs.indexOf(w.labels), 4)
        actions["Labels"].trigger()
        self.assertFalse(w.tabs.isTabVisible(4))
        w.filter_from_preview("Label", "Tree", "Exclude")
        self.assertFalse(w.labels.isVisible())
        self.assertTrue(w.tabs.isTabVisible(w.tabs.currentIndex()))
        for action in actions.values():
            action.setChecked(False)
        self.assertTrue(w.tabs.isHidden())
        actions["Labels"].trigger()
        self.assertTrue(w.tabs.isVisible())
        self.assertIs(w.tabs.currentWidget(), w.labels)
        self.assertEqual(w.tabs.currentIndex(), 4)
        w.close()
        w = self.open_window([])
        self.assertEqual([a.text() for a in w.filter_menu.actions() if a.isChecked()], ["Labels"])
        self.assertIs(w.tabs.currentWidget(), w.labels)
        for action in w.filter_menu.actions():
            action.setChecked(True)
        self.assertTrue(all(w.tabs.isTabVisible(i) for i in range(w.tabs.count())))

    def test_filter_actions_clear_tab_and_hidden_selection(self):
        source = self.sample_library()
        db = Catalog(self.config).db
        with db:
            db.execute("INSERT INTO objects VALUES(1,0,'Tree',0.9,NULL,?)", (OBJECT_MODEL,))
            db.execute("INSERT INTO skin_frames VALUES(1,0,'[[205,161,143]]')")
            db.execute("INSERT INTO skin_frames VALUES(2,0,'[[205,161,143]]')")
            db.execute(
                """INSERT INTO faces(media,score,seconds,crop,embedding)
                SELECT id,1,0,thumb,? FROM media WHERE id=3""",
                (np.ones(2, dtype="f").tobytes(),),
            )
        db.close()
        w = self.open_window([str(source)])
        w.tabs.tabBar().moveTab(w.tabs.indexOf(w.labels), 4)
        w.filter_all(False)
        w.skin_tones.toggle("Medium", False)
        w.labels.toggle("Tree", True)
        w.labels.search.setText("missing")
        self.wait_for(lambda: [i["media"] for i in w.grid.cards.items] == [2])
        w.labels.clear.click()
        self.wait_for(lambda: {i["media"] for i in w.grid.cards.items} == {1, 2})
        self.assertEqual(w.tabs.tabText(4), "Labels")
        self.assertEqual(w.skin_tones.included, {"Medium"})
        self.assertIs(w.all_identities, False)
        w.clear_cast.click()
        w.skin_tones.clear.click()
        w.sort.setCurrentText("Largest")
        w.threshold.setValue(0.65)
        w.kind.setCurrentIndex(1)
        w.labels.toggle("Tree", False)
        w.invert_all.click()
        self.wait_for(lambda: {i["media"] for i in w.grid.cards.items} == {2, 3})
        next(a for a in w.filter_menu.actions() if a.text() == "Labels").trigger()
        self.assertTrue(w.labels.excluded)
        w.grid.selectAll()
        w.clear_all.click()
        self.wait_for(lambda: len(w.grid.cards.items) == 3)
        self.assertEqual({i.data(Qt.UserRole)["media"] for i in w.grid.selectedIndexes()}, {2, 3})
        self.assertFalse(w.invert_all.isChecked() or w.labels.excluded)
        self.assertEqual(w.kind.currentIndex(), 0)
        self.assertEqual(w.sort.currentText(), "Largest")
        self.assertEqual(w.threshold.value(), 0.65)
        self.assertFalse(w.tabs.isTabVisible(4))

    def test_filter_actions_reset_and_persistence(self):
        w = self.open_window([str(self.sample_library())])
        w.enable_clusters.click()
        w.tabs.tabBar().moveTab(0, 5)
        w.kind.setCurrentIndex(1)
        w.filter_all(False)
        for name, panel in w.filter_panels.items():
            w.tabs.setCurrentWidget(panel)
            buttons = [b for b in panel.findChildren(QPushButton) if b.text() == "Clear filters"]
            self.assertEqual(len(buttons), 1, name)
            self.assertTrue(buttons[0].isVisible(), name)
            if panel is w.casting_panel:
                continue
            panel.excluded.add("4.3" if panel is w.hair else "hidden")
            panel.populate()
            buttons[0].click()
            self.assertFalse(panel.excluded, name)
            self.assertIs(w.all_identities, False)
            self.assertEqual(w.kind.currentIndex(), 1)
        w.sort.setCurrentText("Visual clusters")
        w.reference = 1
        w.search.setText("absent")
        w.orientation.setCurrentIndex(2)
        w.quality.minimum.setValue(5)
        w.controls["Radius"].setValue(6000)
        w.controls["RGB"].setValue(1.1)
        w.audio.threshold.setValue(0.8)
        w.overlays.sensitivity.setValue(60)
        w.threshold.setValue(0.6)
        w.poses.distance.setValue(30)
        w.color_filters.distance.setValue(25)
        w.segments.ignore.setChecked(False)
        next(action for action in w.filter_menu.actions() if action.text() == "Casting").trigger()
        w.reset.click()
        self.wait_for(lambda: w.last_query == w.latest_query and len(w.grid.cards.items) == 3)
        w.close()
        w = self.open_window([])
        self.assertEqual(w.sort.currentText(), "Default")
        self.assertIsNone(w.reference)
        self.assertIsNone(w.all_identities)
        self.assertFalse(w.search.text() or w.quality.has_range())
        self.assertEqual(w.orientation.currentIndex(), 0)
        self.assertEqual(w.controls["Radius"].value(), 2500)
        self.assertEqual(w.controls["RGB"].value(), 2)
        self.assertEqual(w.audio.threshold.value(), 0.5)
        self.assertEqual(w.overlays.sensitivity.value(), 35)
        self.assertEqual(w.threshold.value(), 0.35)
        self.assertEqual(w.poses.distance.value(), 12)
        self.assertEqual(w.color_filters.distance.value(), 12)
        self.assertTrue(w.segments.ignore.isChecked())
        self.assertFalse(w.tabs.isTabVisible(5))

    def test_view_filter_visibility_controls_auto_detect_checkboxes(self):
        w = self.open_window([str(self.sample_library())])
        w.enable_faces.setChecked(True)
        actions = {action.text(): action for action in w.filter_menu.actions()}
        checks = {"Casting": w.sources.auto_faces, "Labels": w.sources.auto_labels,
                  "Poses": w.sources.auto_poses, "Depth": w.sources.auto_detectors["depth"],
                  "Hair Color": w.sources.auto_detectors["hair"], "Skin Tones": w.sources.auto_detectors["skin_tones"],
                  "Segments": w.sources.auto_detectors["segments"], "Audio": w.sources.auto_detectors["audio"],
                  "Overlays": w.sources.auto_detectors["overlays"], "Censorships": w.sources.auto_detectors["censorships"]}
        w.sources.auto_faces.setChecked(True)
        for name, checkbox in checks.items():
            action = actions[name]
            action.setChecked(False)
            self.assertTrue(checkbox.isHidden(), name)
            action.setChecked(True)
            self.assertFalse(checkbox.isHidden(), name)
        actions["Casting"].setChecked(False)
        w.close()
        w = self.open_window([])
        self.assertTrue(w.sources.auto_faces.isHidden())
        self.assertTrue(w.sources.auto_faces.isChecked())
        self.assertFalse(w.sources.auto_labels.isHidden())
        next(action for action in w.filter_menu.actions() if action.text() == "Casting").trigger()
        self.assertFalse(w.sources.auto_faces.isHidden())
        self.assertTrue(w.sources.auto_faces.isChecked())

    def test_filter_tab_order(self):
        w = self.open_window([str(self.sample_library())])
        self.assertTrue(w.tabs.isMovable())
        w.tabs.setCurrentWidget(w.labels)
        w.tabs.tabBar().moveTab(1, 3)
        self.assertIs(w.tabs.currentWidget(), w.labels)
        w.close()

        w = self.open_window([])
        self.addCleanup(w.close)
        self.assertIs(w.tabs.widget(3), w.labels)
        self.assertIs(w.tabs.currentWidget(), w.labels)
        self.assertIs(w.tabs.widget(1), w.segments)
        self.assertIs(w.tabs.widget(2), w.color_filters)

    def test_filter_lists_ignore_old_view_modes(self):
        w = self.open_window([str(self.sample_library())])
        for panel in ("casting", "colors", "groups"):
            w.settings.setValue(f"{panel}/mode", 2)
        w.close()
        w = self.open_window([])
        self.addCleanup(w.close)
        self.assertEqual(w.cast_thumbnails.thumbnail_size.currentText(), "Medium")
        self.assertEqual(w.cast_thumbnails.sort.currentText(), "Default")
        self.assertEqual(w.groups.thumbnails.thumbnail_size.currentText(), "Medium")
        self.assertEqual(w.groups.thumbnails.sort.currentText(), "Default")
        for panel in (w.color_filters, w.quality):
            self.assertEqual(panel.findChildren(type(w.labels.detector)), [])
        self.assertEqual(w.color_filters.model.keys, ["#FF0000", "#0000FF"])
        w.tabs.setCurrentWidget(w.groups)
        self.assertEqual(w.groups.model.keys, [])
        w.grid.setCurrentIndex(w.grid.cards.index(1))
        self.assertEqual(w.groups.model.keys, [])
        self.assertEqual(w.color_filters.model.keys, ["#FF0000", "#0000FF"])

    def test_casting_without_any_faces(self):
        w = self.open_window([str(self.sample_library())])
        self.addCleanup(w.close)
        index = w.cast.cards.index(0)
        self.assertEqual(index.data(), "No Identity\n3")
        w.toggle_exclusion(index.data(Qt.UserRole))
        self.wait_for(lambda: not w.grid.cards.items)
        w.invert_cast.click()
        self.wait_for(lambda: len(w.grid.cards.items) == 3)

    def test_no_identity_casting(self):
        source = self.sample_library()
        db = Catalog(self.config).db
        db.execute(
            """INSERT INTO faces(media,score,seconds,crop,embedding)
            SELECT id,1,0,thumb,? FROM media WHERE id=1""",
            (np.ones(2, dtype="f").tobytes(),),
        )
        db.commit()
        db.close()
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        index = w.cast.cards.index(1)
        self.assertEqual(index.data(), "No Identity\n2")
        self.assertFalse(index.data(Qt.DecorationRole).isNull())
        item = index.data(Qt.UserRole)
        w.isolate_identity(item["id"])
        self.wait_for(lambda: {i["media"] for i in w.grid.cards.items} == {2, 3})
        self.assertFalse(w.rename.isEnabled())
        self.assertFalse(w.near_face.isEnabled())
        w.close()
        w = self.open_window([])
        self.addCleanup(w.close)
        self.assertEqual({i["media"] for i in w.grid.cards.items}, {2, 3})
        w.invert_cast.click()
        self.wait_for(lambda: [i["media"] for i in w.grid.cards.items] == [1])
        w.clear_cast.click()
        self.wait_for(lambda: len(w.grid.cards.items) == 3)
        w.toggle_exclusion(item)
        self.wait_for(lambda: [i["media"] for i in w.grid.cards.items] == [1])
        w.select_person(w.cast.cards.index(1))
        self.wait_for(lambda: len(w.grid.cards.items) == 2)
        w.select_person(w.cast.cards.index(0))
        self.wait_for(lambda: len(w.grid.cards.items) == 3)
        w.include_all.click()
        self.wait_for(lambda: [i["media"] for i in w.grid.cards.items] == [1])
        self.assertEqual(w.cast.selectedIndexes(), [w.cast.cards.index(0)])

    def test_distance_changes_isolated_media(self):
        source = self.sample_library()
        db = Catalog(self.config).db
        with db:
            for media, vector in enumerate(([1, 0], [.6, .8], [-1, 0]), 1):
                db.execute("""INSERT INTO faces(media,score,seconds,crop,embedding)
                              SELECT id,1,0,thumb,? FROM media WHERE id=?""",
                           (np.float32(vector).tobytes(), media))
        db.close()
        w = self.open_window([str(source)], refresh=False)
        w.distance.setValue(18)
        self.wait_for(lambda: len(w.identities) == 3 and w.worker.library.distance == 18)
        w.isolate_identity(1)
        for distance, expected in ((18, {1}), (68, {1, 2}), (18, {1})):
            w.distance.setValue(distance)
            self.wait_for(lambda: {item["media"] for item in w.grid.cards.items} == expected)

    def test_preview_isolate_identity(self):
        source = self.sample_library()
        db = Catalog(self.config).db
        for media, person in [(1, 0), (2, 1), (2, 0), (3, 1)]:
            db.execute(
                """INSERT INTO faces(media,score,seconds,crop,embedding)
                SELECT id,1,0,thumb,? FROM media WHERE id=?""",
                (np.eye(2, dtype="f")[person].tobytes(), media),
            )
        db.commit()
        db.close()
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        self.wait_for(lambda: len(w.identities) == 2)
        w.tabs.tabBar().moveTab(0, 2)
        w.tabs.setCurrentWidget(w.labels)
        w.grid.setCurrentIndex(w.grid.cards.index(1))
        self.assertEqual(w.cast.cards.rowCount(), 2)
        table = w.preview.table
        (label,) = table.findItems("Face #3", Qt.MatchExactly)
        self.trigger_preview_action(
            table, table.item(label.row(), 1), "Isolate to Identity"
        )
        self.wait_for(lambda: [i["media"] for i in w.grid.cards.items] == [1])
        self.assertTrue(w.isolated)
        self.assertEqual(w.included_faces, {3})
        w.grid.setCurrentIndex(w.grid.cards.index(0))
        (face,) = table.findItems("Face #1", Qt.MatchExactly)
        self.assertTrue(table.item(face.row(), 1).text().startswith("Included · "))
        self.assertIs(w.tabs.currentWidget(), w.casting_panel)
        self.assertEqual(w.tabs.tabText(2), "Casting (2)")
        self.assertEqual(w.tabs.tabText(0), "Labels")
        self.assertEqual(w.cast.cards.rowCount(), 2)
        self.assertEqual(len(w.cast.selectedIndexes()), 1)

    def test_preview_isolate_color(self):
        w = self.open_window([str(self.sample_library())])
        self.addCleanup(w.close)
        panel = w.color_filters
        panel.toggle("#FF0000", False)
        self.wait_for(lambda: len(w.grid.cards.items) == 2)
        w.grid.setCurrentIndex(w.grid.cards.index(0))
        panel.search.setText("ff00")
        table = w.preview.table
        (cell,) = table.findItems("#0000FF", Qt.MatchExactly)
        self.trigger_preview_action(table, cell, "Isolate to Color")
        self.assertIs(w.tabs.currentWidget(), panel)
        self.assertEqual(panel.model.keys, ["#FF0000", "#0000FF"])
        self.assertEqual(panel.included, {"#0000FF"})
        self.wait_for(lambda: [i["media"] for i in w.grid.cards.items] == [1, 3])

    def test_preview_filters(self):
        source = self.sample_library()
        db = Catalog(self.config).db
        for media in (1, 2):
            person = dict(score=1 / media, box=[0, 0, 80, 80], points=standing_pose().tolist())
            db.execute("INSERT INTO pose_frames VALUES(?, 'pose', 0, ?)", (media, json.dumps([person])))
            db.execute("INSERT INTO objects VALUES(?,0,'Red coat',0.9,'[]',?)", (media, OBJECT_MODEL))
            db.execute(
                """INSERT INTO faces(media,score,seconds,crop,embedding)
                SELECT id,1,0,thumb,? FROM media WHERE id=?""",
                (np.float32([1, 0]).tobytes(), media),
            )
        db.commit()
        db.close()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning and w.pending_grid_stop is None)
        self.addCleanup(w.close)
        w.regroup_button.click()
        self.wait_for(lambda: len(w.identities) == 1)
        table = w.preview.table

        def apply(row, action, expected):
            (cell,) = table.findItems(row, Qt.MatchExactly)
            self.trigger_preview_action(table, cell, action)
            value = table.item(cell.row(), 1)
            if action == "Exclude":
                self.assertEqual(value.text(), f"Excluded · {value.toolTip()}")
                self.assertEqual(cell.background(), exclusion_brush(Qt.BackgroundRole))
            else:
                self.assertEqual(value.text(), f"Included · {value.toolTip()}")
                self.assertEqual(cell.background(), table.palette().brush(QPalette.Active, QPalette.Highlight))
            self.assertEqual(cell.background(), value.background())
            self.wait_for(lambda: [i["media"] for i in w.grid.cards.items] == expected)

        for row, kind, panel in (
            ("Pose 1", "Pose", w.poses),
            ("Label × 1", "Label", w.labels),
            ("Color 1", "Color", w.color_filters),
            ("Face #1", "Identity", w.casting_panel),
        ):
            with self.subTest(kind=kind):
                w.grid.setCurrentIndex(w.grid.cards.index(0))
                apply(row, "Include", [1, 2])
                self.assertIs(w.tabs.currentWidget(), panel)
                w.grid.setCurrentIndex(w.grid.cards.index(0))
                apply(row, "Include", [1, 2])
                if panel is not w.casting_panel:
                    self.assertEqual(len(panel.included), 1)
                    apply(row, f"Isolate to {kind}", [1, 2])
                else:
                    self.assertEqual(w.included_faces, {1})
                # Exclude the same pose group using a different file's skeleton.
                w.grid.setCurrentIndex(w.grid.cards.index(1 if panel is w.poses else 0))
                (cell,) = table.findItems(row, Qt.MatchExactly)
                self.assertTrue(table.item(cell.row(), 1).text().startswith("Included · "))
                apply(row, "Exclude", [3])
                if panel is w.casting_panel:
                    w.clear_cast.click()
                else:
                    panel.clear.click()
                self.wait_for(lambda: w.grid.cards.rowCount() == 3)
                w.grid.setCurrentIndex(w.grid.cards.index(0))
                (cell,) = table.findItems(row, Qt.MatchExactly)
                self.assertIsNone(cell.data(Qt.BackgroundRole))
                value = table.item(cell.row(), 1)
                self.assertEqual(value.text(), value.toolTip())

    def trigger_preview_action(self, table, cell, title):
        table.scrollToItem(cell)
        point = table.visualItemRect(cell).center()
        viewport = table.viewport()
        self.app.sendEvent(
            viewport,
            QContextMenuEvent(
                QContextMenuEvent.Mouse, point, viewport.mapToGlobal(point)
            ),
        )
        menu = self.app.activePopupWidget()
        actions = {a.text(): a for a in menu.actions()}
        self.assertEqual(list(actions)[1:], ["Include", "Exclude"])
        actions[title].trigger()
        menu.close()

    def test_color_order(self):
        panel = Colors(0)
        expected = [
            "#000000", "#000001", "#808080", "#FDFFFE", "#FFFFFF",
            "#800002", "#FF0000", "#FFFF00", "#00FF00", "#0000FF",
        ]
        panel.set_index({(key,): 1 for key in reversed(expected)})
        self.assertEqual(panel.model.keys, expected)
        panel.included = set(expected[::2])
        panel.excluded = set(expected[1::2])
        panel.populate()
        self.assertEqual(panel.model.keys, expected)
        panel.search.setText("ff")
        self.assertEqual(panel.model.keys, [k for k in expected if "FF" in k])

    def test_isolate_grouped_shade(self):
        source = self.sample_library()
        catalog = Catalog(self.config)
        catalog.db.execute("UPDATE media SET palette='[[254,0,0]]' WHERE id=2")
        catalog.db.commit()
        catalog.db.close()
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        panel = w.color_filters
        self.assertEqual(panel.index, {"#FE0000": 2, "#0000FF": 2})
        w.filter_from_preview("Color", "#FF0000", "Isolate")
        self.assertEqual(panel.included, {"#FE0000"})
        self.wait_for(lambda: [i["media"] for i in w.grid.cards.items] == [1, 2])
        w.grid.setCurrentIndex(w.grid.cards.index(0))
        self.assertEqual(len(w.preview.table.findItems("Included · #FF0000", Qt.MatchExactly)), 1)
        panel.distance.setValue(0)
        self.wait_for(lambda: [i["media"] for i in w.grid.cards.items] == [2])
        panel.distance.setValue(12)
        panel.invert.click()
        self.wait_for(lambda: [i["media"] for i in w.grid.cards.items] == [3])

    def test_grouped_colors(self):
        panel = Colors()
        black, near, blue = "#000000", "#020001", "#0000FF"
        panel.set_index({(black, near): 2, (black,): 3, (near, blue): 1})
        self.assertEqual(panel.index, {black: 6, blue: 1})
        panel.search.setText("020001")
        self.assertEqual(panel.model.keys, [black])
        panel.search.clear()
        self.assertEqual(panel.model.keys, [black, blue])
        panel.toggle(black, False)
        self.assertEqual(panel.shades(panel.included), {black, near})
        panel.distance.setValue(0)
        self.assertEqual(panel.index, {black: 5, near: 3, blue: 1})
        self.assertEqual(panel.shades(panel.included), {black})
        panel.toggle(near, True)
        panel.distance.setValue(15)
        self.assertFalse(panel.included)
        self.assertEqual(panel.shades(panel.excluded), {black, near})

    def test_quality(self):
        self.config = Path(self.enterContext(TemporaryDirectory()))
        source = self.config / "media"
        source.mkdir()
        write_clip(source / "clip.mp4")
        Image.new("RGB", (160, 120), "red").save(source / "photo.png")
        catalog = Catalog(self.config)
        catalog.processors = set()
        catalog.scan([source], lambda *_: None, Event())
        catalog.db.close()
        w = self.open_window([str(source)])
        self.wait_for(lambda: not w.scanning and w.pending_grid_stop is None)
        self.addCleanup(w.close)
        panel = w.quality
        w.tabs.setCurrentWidget(panel)
        self.app.processEvents()
        self.assertEqual(panel.counts["Below SD"], 1)

        def click(section, row, modifier=Qt.NoModifier):
            view = panel.lists[section]
            point = view.visualRect(view.model().index(row)).center()
            QTest.mouseClick(view.viewport(), Qt.LeftButton, modifier, point)

        def expect(*names):
            self.wait_for(lambda: [i["title"] for i in w.grid.cards.items] == list(names))

        click("Resolution", 6)
        expect("clip.mp4")
        click("Quality Presets", 0)
        expect()
        click("Quality Presets", 2)
        click("Quality Presets", 1)
        expect("clip.mp4")
        click("Video Bitrate", 4, Qt.ControlModifier)
        expect()
        panel.clear.click()
        expect("clip.mp4", "photo.png")
        panel.minimum.setValue(2)
        expect()
        panel.invert.click()
        expect("clip.mp4", "photo.png")
        w.invert_all.click()
        expect()
        panel.minimum.setValue(0)
        panel.maximum.setValue(2)
        click("Resolution", 6)
        click("Video Bitrate", 0, Qt.ControlModifier)
        expect("clip.mp4")
        w.close()
        w = self.open_window([])
        self.addCleanup(w.close)
        self.assertIs(w.tabs.currentWidget(), w.quality)
        self.assertEqual(w.quality.maximum.value(), 2)
        self.assertEqual(w.quality.included, {"Below SD"})
        self.assertEqual(w.quality.excluded, {"Very High · 50+ Mbps"})
        expect("clip.mp4")
        w.quality.clear.click()
        expect("clip.mp4", "photo.png")

    def test_colors(self):
        source = self.sample_library()
        w = self.open_window([str(source)])
        self.addCleanup(w.close)
        panel = w.color_filters
        w.tabs.setCurrentWidget(panel)
        self.app.processEvents()
        red, blue = "#FF0000", "#0000FF"
        panel.distance.setValue(17)
        self.assertEqual(panel.index, {red: 2, blue: 2})
        w.grid.setCurrentIndex(w.grid.cards.index(1))
        self.assertEqual(panel.model.keys, [red, blue])

        def click(key, modifier):
            index = panel.model.index(panel.model.keys.index(key))
            self.assertEqual(index.data(Qt.DecorationRole).name().upper(), key)
            QTest.mouseClick(
                panel.list.viewport(),
                Qt.LeftButton,
                modifier,
                panel.list.visualRect(index).center(),
            )

        def expect(ids):
            self.wait_for(lambda: [item["media"] for item in w.grid.cards.items] == ids)

        click(red, Qt.NoModifier)
        expect([1, 2])
        click(blue, Qt.ControlModifier)
        expect([2])
        panel.invert.click()
        expect([3])
        w.invert_all.click()
        expect([2])
        panel.search.setText("ff00")
        self.assertEqual(panel.model.keys, [red])
        w.close()
        w = self.open_window([])
        self.addCleanup(w.close)
        panel = w.color_filters
        self.assertEqual(w.tabs.currentWidget(), panel)
        self.assertEqual(panel.distance.value(), 17)
        self.assertEqual((panel.included, panel.excluded), ({red}, {blue}))
        self.assertEqual(panel.search.text(), "ff00")
        expect([2])
        panel.clear.click()
        expect([1, 2, 3])

    def test_restore_filtered_selection_and_clear(self):
        with TemporaryDirectory() as folder:
            self.config = Path(folder)
            source = self.config / "images"
            source.mkdir()
            catalog = Catalog(self.config)
            db = catalog.db
            for i, color in enumerate(("red", "blue", "green", "yellow", "white"), 1):
                path = source / f"{color}.jpg"
                blob = jpeg(Image.new("RGB", (64, 64), color))
                path.write_bytes(blob)
                db.execute(
                    """INSERT INTO media(id,kind,width,height,thumb,palette,features)
                    VALUES(?,'Image',64,64,?,'[[10,20,30]]',?)""",
                    (i, blob, np.ones(219, "f").tobytes()),
                )
                db.execute(
                    "INSERT INTO files VALUES(?,?,?,?)",
                    (str(path.resolve()), len(blob), path.stat().st_mtime_ns, i),
                )
                db.execute(
                    "INSERT INTO faces(media,score,seconds,crop,embedding) VALUES(?,1,0,?,?)",
                    (i, blob, np.eye(5, dtype="f")[i - 1].tobytes()),
                )
                db.execute("INSERT INTO object_runs VALUES(?,?,0)", (i, OBJECT_MODEL))
                db.execute(
                    "INSERT INTO objects VALUES(?,0,?,0.9,'[]',?)",
                    (i, color, OBJECT_MODEL),
                )
            db.commit()
            db.close()

            w = self.open_window([str(source)])
            self.assertEqual(w.frame_analysis.frame_count.value(), 1)
            self.assertEqual(w.frame_analysis.frame_quality.currentText(), "High")
            w.frame_analysis.frame_quality.setCurrentText("Low")
            w.frame_analysis.frame_count.setValue(10)
            w.grid.setCurrentIndex(w.grid.cards.index(2))
            table = w.preview.table
            self.assertTrue(w.preview.isVisible())
            self.wait_for(lambda: not w.preview.image.pixmap().isNull())
            properties = {
                table.item(i, 0).text(): table.item(i, 1).text()
                for i in range(table.rowCount())
            }
            self.assertEqual(properties["Name"], "red.jpg")
            self.assertNotIn("Saved frames", properties)
            self.assertEqual(properties["Dimensions"], "64 × 64 px")
            self.assertEqual(properties["Faces"], "1")
            self.assertIn("red", properties["Label × 1"])
            w.preview.close()
            w.nearest()

            def click_identity(row, modifier=Qt.NoModifier):
                index = w.cast.cards.index(row)
                w.cast.scrollTo(index)
                QTest.mouseClick(
                    w.cast.viewport(),
                    Qt.LeftButton,
                    modifier,
                    w.cast.visualRect(index).center(),
                )

            click_identity(0)
            click_identity(1)
            click_identity(2, Qt.ControlModifier)
            click_identity(3, Qt.ControlModifier)
            w.search.setFocus()
            option = QStyleOptionViewItem()
            w.cast.initViewItemOption(option)
            for role in (QPalette.Highlight, QPalette.HighlightedText):
                self.assertEqual(
                    option.palette.brush(QPalette.Inactive, role),
                    w.cast.palette().brush(QPalette.Active, role),
                )
            self.assertEqual(w.included_faces, {1, 2})
            self.assertEqual(w.excluded_faces, {3, 4})
            self.assertFalse(w.rename.isEnabled())
            w.invert_cast.click()
            self.assertEqual(w.included_faces, {3, 4})
            self.assertEqual(w.excluded_faces, {1, 2})
            w.invert_cast.click()
            w.kind.setCurrentText("Image")
            self.assertEqual(w.display.currentText(), "Grid")
            w.display.setCurrentText("Masonry")
            self.assertEqual(w.orientation.currentText(), "Any Orientation")
            w.orientation.setCurrentText("Landscape")
            w.search.setText("red")
            w.labels.toggle("red", False)
            w.labels.toggle("blue", True)
            w.invert_all.click()
            self.assertEqual(w.included_faces, {3, 4})
            self.assertEqual(w.excluded_faces, {1, 2})
            self.assertEqual(w.cast.cards.excluded, {1, 2})
            self.assertEqual(w.labels.included, {"blue"})
            self.assertEqual(w.labels.excluded, {"red"})
            self.assertEqual(w.kind.currentText(), "Image")
            self.assertEqual(w.search.text(), "red")
            w.invert_all.click()
            self.assertCountEqual(
                w.labels.findChildren(type(w.labels.detector)),
                [w.labels.detector, w.labels.yolo.device, w.labels.thumbnails.thumbnail_size, w.labels.thumbnails.sort]
            )
            w.labels.search.setText("re")
            w.tabs.setCurrentIndex(1)
            w.close()

            w = self.open_window([])
            self.assertEqual(w.frame_analysis.frame_count.value(), 10)
            self.assertEqual(w.frame_analysis.frame_quality.currentText(), "Low")
            self.assertEqual(w.grid.current()["title"], "red.jpg")
            self.assertFalse(w.preview.isVisible())
            w.preview.toggleViewAction().trigger()
            self.assertEqual(w.preview.table.item(0, 1).text(), "red.jpg")
            self.assertEqual(len(w.grid.cards.items), 1)
            self.assertEqual(
                (w.reference, w.included_faces, w.excluded_faces), (1, {1, 2}, {3, 4})
            )
            self.assertEqual(w.labels.included, {"red"})
            self.assertEqual(w.labels.excluded, {"blue"})
            self.assertEqual(w.labels.search.text(), "re")
            self.assertEqual(w.search.text(), "red")
            self.assertEqual(w.kind.currentText(), "Image")
            self.assertEqual(w.orientation.currentText(), "Landscape")
            self.assertEqual(w.display.currentText(), "Masonry")
            self.assertTrue(w.grid.covers.masonry)
            self.assertEqual(w.tabs.currentIndex(), 1)
            w.clear_cast.click()
            self.assertEqual(w.labels.included, {"red"})
            w.labels.clear_filters()
            w.search.clear()
            w.restore_order()
            w.close()

            w = self.open_window([])
            self.assertEqual(len(w.grid.cards.items), 5)
            self.assertFalse(w.included_faces)
            self.assertIsNone(w.reference)
            self.assertFalse(w.excluded_faces or w.labels.included or w.labels.excluded)
            w.include_all.click()
            index = w.cast.cards.index(2)
            point = w.cast.visualRect(index).center()
            viewport = w.cast.viewport()
            self.app.sendEvent(
                viewport,
                QContextMenuEvent(
                    QContextMenuEvent.Mouse, point, viewport.mapToGlobal(point)
                ),
            )
            menu = self.app.activePopupWidget()
            (action,) = menu.actions()
            self.assertEqual(action.text(), "Isolate to Identity")
            action.trigger()
            menu.close()
            self.wait_for(lambda: len(w.grid.cards.items) == 1)
            self.assertEqual(w.grid.cards.items[0]["media"], 3)
            self.assertEqual(w.cast.cards.excluded, {1, 2, 4, 5})
            self.assertEqual(w.cast.selectedIndexes(), [index])
            w.close()
            w = self.open_window([])
            self.assertTrue(w.isolated)
            self.assertEqual([i["media"] for i in w.grid.cards.items], [3])
            w.exclude_all.click()
            self.wait_for(lambda: not w.grid.cards.items)
            self.assertEqual(len(w.cast.cards.excluded), 5)
            w.invert_cast.click()
            self.wait_for(lambda: len(w.grid.cards.items) == 5)
            self.assertEqual(len(w.cast.selectedIndexes()), 5)
            w.exclude_all.click()
            w.invert_all.click()
            w.close()

            w = self.open_window([])
            self.assertTrue(w.invert_all.isChecked())
            self.assertIs(w.all_identities, True)
            w.invert_all.click()
            self.wait_for(lambda: not w.grid.cards.items)
            self.assertIs(w.all_identities, False)
            self.assertEqual(w.grid.cards.items, [])
            w.labels.toggle("red", False)
            w.include_all.click()
            self.wait_for(lambda: len(w.grid.cards.items) == 1)
            self.assertEqual(w.grid.cards.items[0]["title"], "red.jpg")
            w.clear_cast.click()
            self.assertIsNone(w.all_identities)
            self.assertEqual(w.labels.included, {"red"})
            w.close()
