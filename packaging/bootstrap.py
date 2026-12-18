"""Provision the two private environments using the installer's Python."""

import subprocess
import sys
import venv
from pathlib import Path
from threading import Event, Thread
from time import monotonic, time_ns

from platformdirs import user_data_path

stage = Path(sys.argv[0]).resolve().parent
data = user_data_path(sys.argv[1], appauthor=False)
backend = sys.argv[2]


def activity(done, folder):
    """Keep the installer updated while pip is quietly unpacking large wheels."""
    start = monotonic()
    since = time_ns()
    site = data / folder / "Lib/site-packages"
    while not done.wait(1):
        seconds = int(monotonic() - start)
        installed = sum(
            record.stat().st_mtime_ns >= since
            for record in site.glob("*.dist-info/RECORD")
        )
        print(f"@activity {installed} {seconds // 60}:{seconds % 60:02d}", flush=True)


def install(folder, step, title, *locks):
    environment = data / folder
    print(f"@step {step} Preparing Python for {title}", flush=True)
    venv.EnvBuilder(with_pip=True).create(environment)
    pip = [
        environment / "Scripts/python.exe",
        "-I",
        "-u",
        "-m",
        "pip",
        "--isolated",
        "--disable-pip-version-check",
        "--retries",
        "0",
    ]
    print(f"@step {step + 1} Installing {title}", flush=True)
    # The CPU and GPU wheels own the same onnxruntime files.
    if folder == "venv" and any((environment / "Lib/site-packages").glob("onnxruntime-*.dist-info")):
        subprocess.run([*pip, "uninstall", "-y", "onnxruntime"], check=True)
    done = Event()
    monitor = Thread(target=activity, args=(done, folder), daemon=True)
    monitor.start()
    subprocess.run(
        [
            *pip,
            "install",
            "--index-url",
            "https://pypi.org/simple",
            "--only-binary=:all:",
            "--require-hashes",
            "--progress-bar",
            "raw",
            *(arg for lock in locks for arg in ("-r", stage / lock)),
        ],
        check=True,
    )
    done.set()
    monitor.join()
    return pip


if "--model-only" not in sys.argv[3:]:
    app_pip = install("venv", 1, "application dependencies", "requirements.txt")
    print("@step 3 Installing FootageFinder", flush=True)
    wheel = stage / (stage / "app-wheel.txt").read_text(encoding="utf-8")
    subprocess.run(
        [*app_pip, "install", "--no-index", "--no-deps", "--force-reinstall", wheel], check=True
    )
install(
    "model-runtime",
    4,
    f"PyTorch and YOLO ({backend})",
    "export.lock",
    f"{backend}.lock",
)
