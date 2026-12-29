"""Exercise the release tool and the import dialog against three release generations."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication
from footagefinder.overlay_panel import Overlays
from footagefinder.pack_picker import download_packs

from pack_fixture import write_pack


class PackReleaseTest(unittest.TestCase):
    def test_manifest_releases_and_offline_import(self):
        app = QApplication.instance() or QApplication([])
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        staging = root / "build/overlay-packs"
        staging.mkdir(parents=True)
        script = root / "packaging/overlay_packs.py"
        script.parent.mkdir()
        shutil.copyfile(Path(__file__).resolve().parents[1] / "packaging/overlay_packs.py", script)
        manifest = root / "src/footagefinder/overlay-packs.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text("{}")

        def release(tag):
            def command(action):
                return subprocess.check_output([sys.executable, script, action, tag], cwd=root,
                                               text=True).splitlines()
            command("prepare")
            assets = command("assets")
            target = root / tag
            target.mkdir()
            for path in assets:
                shutil.copyfile(root / path, target / Path(path).name)
            return {Path(path).name for path in assets}

        for name in ("Apple", "Samsung-One-UI"):
            write_pack(staging / f"{name}.zip", name)
        self.assertEqual(release("A"), {"Apple.zip", "Samsung-One-UI.zip"})
        write_pack(staging / "Apple.zip", "Apple", "red")
        write_pack(staging / "New.zip", "New")
        self.assertEqual(release("B"), {"Apple.zip", "New.zip"})
        previous = manifest.read_bytes()
        shutil.rmtree(staging)
        self.assertEqual(release("C"), set())
        self.assertEqual(manifest.read_bytes(), previous)

        requests = []
        downloads_finished = Event()
        self.addCleanup(downloads_finished.set)
        class Handler(SimpleHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                super().do_GET()
                # Let the download client finish reading before closing the loopback socket.
                downloads_finished.wait()

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=root)) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            address = f"http://127.0.0.1:{server.server_port}"
            imported = root / "imported"
            panel = Overlays(imported, 35)
            def select():
                picker = app.activeModalWidget()
                for index in range(picker.list.topLevelItemCount()):
                    row = picker.list.topLevelItem(index)
                    if row.text(0) in {"Apple", "Samsung-One-UI"}:
                        row.setCheckState(0, Qt.Checked)
                picker.accept()
            with (patch("footagefinder.pack_picker.MANIFEST", manifest),
                  patch("footagefinder.pack_picker.download_packs", partial(download_packs, releases=address))):
                QTimer.singleShot(0, select)
                panel.choose_packs()
            panel.release_packs()
            self.assertCountEqual(requests, ["/B/Apple.zip", "/A/Samsung-One-UI.zip"])
            entry = json.loads(previous)["apple"]
            (root / "B/Apple.zip").write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "does not match manifest"):
                download_packs([entry], root, lambda *_: None, lambda: False, releases=address)
            server.shutdown()
            thread.join()
        reopened = Overlays(imported, 35)
        self.addCleanup(reopened.release_packs)
        self.assertEqual(set(reopened.packs), {"Apple", "Samsung-One-UI"})
        reopened.toggle("1f602", False)
        self.assertEqual(len(reopened.templates()), 2)
        self.assertEqual({hashlib.sha256(p.read_bytes()).hexdigest() for p in imported.glob("*.zip")},
                         {json.loads(previous)[name]["sha256"] for name in ("apple", "samsung-one-ui")})
