"""Provision the two private environments using the installer's Python."""

import subprocess
import sys
import venv
from pathlib import Path

from platformdirs import user_data_path

stage = Path(sys.argv[0]).resolve().parent
data = user_data_path(sys.argv[1], appauthor=False)
backend = sys.argv[2]


def install(folder, *locks):
    environment = data / folder
    venv.EnvBuilder(with_pip=True).create(environment)
    pip = [
        environment / "Scripts/python.exe",
        "-I",
        "-m",
        "pip",
        "--isolated",
        "--disable-pip-version-check",
        "--retries",
        "0",
        "install",
    ]
    subprocess.run(
        [
            *pip,
            "--index-url",
            "https://pypi.org/simple",
            "--only-binary=:all:",
            "--require-hashes",
            "--progress-bar",
            "off",
            *(arg for lock in locks for arg in ("-r", stage / lock)),
        ],
        check=True,
    )
    return pip


app_pip = install("venv", "requirements.txt")
wheel = stage / (stage / "app-wheel.txt").read_text(encoding="utf-8")
subprocess.run(
    [*app_pip, "--no-index", "--no-deps", "--force-reinstall", wheel], check=True
)
install("model-runtime", "export.lock", f"{backend}.lock")
