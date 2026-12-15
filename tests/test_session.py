import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image
from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from footagefinder.catalog import Catalog, jpeg
from footagefinder.models import OBJECT_MODEL
from footagefinder.window import Window


class SessionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication([])

    def open_window(self, folders):
        window = Window(folders, data=self.config, config=self.config)
        window.setAttribute(Qt.WA_DontShowOnScreen)
        loop = QEventLoop()
        window.worker.results.connect(loop.quit)
        QTimer.singleShot(5000, loop, loop.quit)
        window.show()
        loop.exec()
        self.app.processEvents()
        self.assertTrue(window.ready)
        return window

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
                    """INSERT INTO media(id,kind,width,height,thumb,palette,features,starred)
                    VALUES(?,'Image',64,64,?,'[[10,20,30]]',?,1)""",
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
                db.execute("INSERT INTO object_runs VALUES(?,?)", (i, OBJECT_MODEL))
                db.execute("INSERT INTO objects VALUES(?,0,?,0.9,'[]')", (i, color))
            db.commit()
            db.close()

            w = self.open_window([str(source)])
            w.grid.setCurrentIndex(w.grid.cards.index(2))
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
            self.assertEqual(w.included_faces, {1, 2})
            self.assertEqual(w.excluded_faces, {3, 4})
            self.assertFalse(w.rename.isEnabled())
            w.invert_cast.click()
            self.assertEqual(w.included_faces, {3, 4})
            self.assertEqual(w.excluded_faces, {1, 2})
            w.invert_cast.click()
            w.kind.setCurrentText("Image")
            w.search.setText("red")
            w.starred.setChecked(True)
            w.mode.setCurrentIndex(1)
            w.labels.toggle("red", False)
            w.labels.toggle("blue", True)
            w.labels.mode.setCurrentIndex(2)
            w.labels.search.setText("re")
            w.tabs.setCurrentIndex(1)
            w.close()

            w = self.open_window([])
            self.assertEqual(w.grid.current()["title"], "red.jpg")
            self.assertEqual(len(w.grid.cards.items), 1)
            self.assertEqual(
                (w.reference, w.included_faces, w.excluded_faces), (1, {1, 2}, {3, 4})
            )
            self.assertEqual(w.labels.included, {"red"})
            self.assertEqual(w.labels.excluded, {"blue"})
            self.assertEqual(w.labels.search.text(), "re")
            self.assertEqual(w.search.text(), "red")
            self.assertTrue(w.starred.isChecked())
            self.assertEqual(w.kind.currentText(), "Image")
            self.assertEqual(
                (
                    w.mode.currentIndex(),
                    w.labels.mode.currentIndex(),
                    w.tabs.currentIndex(),
                ),
                (1, 2, 1),
            )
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
            w.close()
