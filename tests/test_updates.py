import base64
import hashlib
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import Future
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QWidget

from footagefinder import updates
from footagefinder.activity import Activity
from footagefinder.jobs import Job


class UpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if QApplication.instance() is None:
            cls.app = QApplication([])

    def setUp(self):
        self.parent = QWidget()
        self.parent.activity = Activity(self.parent)
        with patch.object(updates, "version", return_value="0.1.2"):
            self.dialog = updates.UpdateDialog(self.parent)
        self.addCleanup(self.parent.close)
        self.addCleanup(self.dialog.close)

    def release(self, version="0.1.10"):
        return {
            "tag_name": "v" + version,
            "assets": [
                {
                    "name": f"FootageFinder-Windows-x64-Setup-{version}.exe",
                    "size": 2097155,
                    "digest": "sha256:" + hashlib.sha256(b"x" * 2097155).hexdigest(),
                    "browser_download_url": "https://example.invalid/setup.exe",
                }
            ],
        }

    def finish(self, result):
        self.dialog.future = Future()
        self.dialog.future.set_result(result)
        self.dialog.poll()

    def test_staged_buttons_numeric_versions_and_shutdown_order(self):
        dialog = self.dialog
        activity = self.parent.activity
        queue = Job("Detector", background=True)
        activity.begin(queue)
        activity.update_task(queue, 4, 9)
        self.assertFalse(dialog.download_button.isEnabled())
        self.assertFalse(dialog.install_button.isEnabled())
        pending = Future()
        with patch.object(dialog.executor, "submit", return_value=pending):
            dialog.check()
        self.assertFalse(dialog.check_button.isEnabled())
        self.assertEqual(dialog.progress.maximum(), 0)
        self.assertIn("Update check", activity.labels[0].text())
        self.assertIsNone(activity.controls[0].job)
        self.assertEqual(activity.bars[0].maximum(), 0)
        self.assertIs(activity.controls[1].job, queue)
        release = self.release()
        release["assets"].insert(0, {"name": "Apple.zip"})
        self.finish(release)
        self.assertEqual(dialog.asset, release["assets"][1])
        self.assertTrue(dialog.download_button.isEnabled())
        self.assertFalse(dialog.install_button.isEnabled())
        with patch.object(dialog.executor, "submit", return_value=pending):
            dialog.download()
        dialog.transferred[0] = 1048576
        dialog.poll()
        self.assertEqual(dialog.progress.value(), 499)
        self.assertIn("Update download", activity.labels[0].text())
        self.assertEqual(activity.bars[0].value(), 1048576)
        self.assertEqual(activity.bars[0].maximum(), 2097155)
        self.assertIs(activity.controls[1].job, queue)
        self.assertEqual(activity.bars[1].value(), 4)
        self.assertFalse(dialog.install_button.isEnabled())
        installer = (
            Path(self.enterContext(tempfile.TemporaryDirectory())) / "test-setup.exe"
        )
        partial = installer.with_suffix(".part")
        partial.touch()
        dialog.transferred[0] = dialog.asset["size"]
        self.finish((partial, dialog.asset["digest"]))
        self.assertEqual(list(activity.active), [queue])
        self.assertIs(activity.controls[0].job, queue)
        self.assertEqual(activity.bars[0].value(), 4)
        activity.finish(queue)
        self.assertTrue(dialog.install_button.isEnabled())
        self.assertEqual(dialog.progress.value(), 1000)
        sequence = []
        with (
            patch.object(
                updates,
                "install_after_exit",
                side_effect=lambda path: sequence.append(path),
            ),
            patch.object(
                self.parent, "close", side_effect=lambda: sequence.append("close")
            ),
        ):
            dialog.install()
        self.assertEqual(sequence, [installer, "close"])

    def test_unverified_download_cannot_install(self):
        with patch.object(self.dialog.executor, "submit", return_value=Future()):
            self.dialog.check()
        self.finish(self.release())
        with patch.object(self.dialog.executor, "submit", return_value=Future()):
            self.dialog.download()
        self.finish((Path("setup.exe"), "sha256:" + "0" * 64))
        self.assertFalse(self.dialog.install_button.isEnabled())

    def test_same_or_older_release_does_not_enable_download(self):
        for version in ("0.1.2", "0.1.1"):
            with patch.object(self.dialog.executor, "submit", return_value=Future()):
                self.dialog.check()
            self.finish(self.release(version))
            self.assertFalse(self.dialog.download_button.isEnabled())
            self.assertFalse(self.dialog.install_button.isEnabled())

    def test_busy_dialog_stays_open_and_failure_surfaces_unchanged(self):
        dialog = self.dialog
        with patch.object(dialog.executor, "submit", return_value=Future()):
            dialog.open()
        dialog.reject()
        self.assertTrue(dialog.isVisible())
        failure = OSError("network failed")
        dialog.future.set_exception(failure)
        with self.assertRaises(OSError) as raised:
            dialog.poll()
        self.assertIs(raised.exception, failure)
        self.assertFalse(dialog.install_button.isEnabled())
        dialog.reject()
        self.assertFalse(dialog.isVisible())

    def test_http_check_and_streamed_download_on_worker(self):
        payload = b"x" * 2097155
        release = self.release()
        requests = []
        downloads_finished = threading.Event()
        self.addCleanup(downloads_finished.set)

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.path, self.headers["User-Agent"]))
                body = (
                    json.dumps(release).encode() if self.path == "/latest" else payload
                )
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                # Let the download client finish reading before closing the loopback socket.
                downloads_finished.wait()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.01), daemon=True
        )
        thread.start()
        address = f"http://127.0.0.1:{server.server_port}"
        release["assets"][0]["browser_download_url"] = address + "/setup.exe"
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(updates, "RELEASE_URL", address + "/latest"),
            patch.object(updates, "user_cache_path", return_value=Path(temp)),
        ):
            self.dialog.open()
            self.assertEqual(self.dialog.future.result(timeout=10), release)
            self.dialog.poll()
            self.dialog.download()
            target, digest = self.dialog.future.result(timeout=10)
            self.assertEqual(digest, release["assets"][0]["digest"])
            self.dialog.poll()
            self.assertEqual(self.dialog.installer.read_bytes(), payload)
            self.assertEqual(self.dialog.installer.name, release["assets"][0]["name"])
            self.assertEqual(self.dialog.transferred[0], len(payload))
            self.assertFalse(target.with_suffix(".part").exists())
            self.assertTrue(self.dialog.install_button.isEnabled())
        self.assertEqual(
            requests, [("/latest", "FootageFinder"), ("/setup.exe", "FootageFinder")]
        )

    def test_handoff_waits_for_app_and_launcher_without_running_installer(self):
        # Use real Windows process handles and PowerShell, replacing only Setup
        # with a marker write. No application window or installer is launched.
        children = [
            subprocess.Popen(
                [sys.executable, "-c", "import sys; sys.stdin.buffer.read()"],
                stdin=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            for _ in range(2)
        ]
        for child in children:
            self.addCleanup(child.wait, timeout=10)
            self.addCleanup(child.stdin.close)
        with tempfile.TemporaryDirectory() as temp:
            marker = Path(temp) / "installer-started.txt"
            real_popen = subprocess.Popen

            def harmless_helper(args, **kwargs):
                script = base64.b64decode(args[-1]).decode("utf-16le")
                prefix, command = script.rsplit("Start-Process -FilePath ", 1)
                self.assertEqual(
                    command.strip(), "'" + str(Path(temp) / "setup.exe") + "'"
                )
                prefix = prefix.replace(
                    "    $wait.WaitOne()",
                    "    Write-Output 'waiting'\n    $wait.WaitOne()",
                )
                script = (
                    prefix
                    + "[IO.File]::WriteAllText('"
                    + str(marker).replace("'", "''")
                    + "', 'started')"
                )
                args[-1] = base64.b64encode(script.encode("utf-16le")).decode("ascii")
                return real_popen(args, stdout=subprocess.PIPE, **kwargs)

            with (
                patch.object(updates.os, "getpid", return_value=children[0].pid),
                patch.object(updates.os, "getppid", return_value=children[1].pid),
                patch.object(updates.subprocess, "Popen", side_effect=harmless_helper),
            ):
                helper = updates.install_after_exit(Path(temp) / "setup.exe")
            self.assertEqual(helper.stdout.readline().strip(), b"waiting")
            with self.assertRaises(subprocess.TimeoutExpired):
                helper.wait(timeout=0.05)
            self.assertFalse(marker.exists())
            children[0].stdin.close()
            children[0].wait(timeout=10)
            self.assertEqual(helper.stdout.readline().strip(), b"waiting")
            with self.assertRaises(subprocess.TimeoutExpired):
                helper.wait(timeout=0.05)
            self.assertFalse(marker.exists())
            children[1].stdin.close()
            children[1].wait(timeout=10)
            self.assertEqual(helper.wait(timeout=15), 0)
            helper.stdout.close()
            self.assertEqual(marker.read_text(), "started")


if __name__ == "__main__":
    unittest.main()
