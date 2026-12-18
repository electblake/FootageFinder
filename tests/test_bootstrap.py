import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


class BootstrapTest(unittest.TestCase):
    def test_model_only_leaves_running_app_untouched(self):
        bootstrap = Path(__file__).resolve().parents[1] / "packaging/bootstrap.py"
        with (
            patch.object(sys, "argv", [str(bootstrap), "FootageFinderTest", "cu130", "--model-only"]),
            patch("venv.EnvBuilder") as builder,
            patch("subprocess.run") as run,
        ):
            runpy.run_path(str(bootstrap))

        builder.return_value.create.assert_called_once()
        runtime = builder.return_value.create.call_args.args[0]
        self.assertEqual(runtime.name, "model-runtime")
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertEqual(command[0], runtime / "Scripts/python.exe")
        self.assertIn("--require-hashes", command)
        self.assertEqual(command[-4:], [
            "-r", bootstrap.with_name("export.lock"), "-r", bootstrap.with_name("cu130.lock"),
        ])
