import argparse
import hashlib
import importlib.metadata
import os
import subprocess
import tomllib
import zipfile
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument(
    "--iscc",
    type=Path,
    default=Path(os.environ["LOCALAPPDATA"]) / "Programs/Inno Setup 6/ISCC.exe",
)
parser.add_argument(
    "--test",
    action="store_true",
    help="Compile with an isolated installer identity and storage",
)
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
version = project["version"]
wheel_name = project["name"].replace("-", "_") + f"-{version}-py3-none-any.whl"
stage = root / "build/installer"
stage.mkdir(parents=True, exist_ok=True)
subprocess.run(
    ["uv", "build", "--wheel", "--out-dir", str(stage)], cwd=root, check=True
)
subprocess.run(
    [
        "uv",
        "export",
        "--locked",
        "--quiet",
        "--no-dev",
        "--no-emit-project",
        "--no-header",
        "--format",
        "requirements-txt",
        "--output-file",
        str(stage / "requirements.txt"),
    ],
    cwd=root,
    check=True,
)
(stage / "app-wheel.txt").write_text(wheel_name, encoding="utf-8")
with zipfile.ZipFile(stage / "bootstrap.pyz", "w", zipfile.ZIP_DEFLATED) as archive:
    archive.write(root / "packaging/bootstrap.py", "__main__.py")
    distribution = importlib.metadata.distribution("platformdirs")
    for file in distribution.files:
        if str(file).startswith("platformdirs/") and file.suffix == ".py":
            archive.write(distribution.locate_file(file), str(file))
        if ".dist-info/licenses/" in str(file):
            archive.write(distribution.locate_file(file), str(file))
subprocess.run(
    [
        args.iscc,
        "/Q",
        *(["/DTestBuild"] if args.test else []),
        f"/DMyAppVersion={version}",
        f"/DMyWheelName={wheel_name}",
        "packaging/installer.iss",
    ],
    cwd=root,
    check=True,
)
product = "FootageFinderTest" if args.test else "FootageFinder"
setup = root / "dist" / f"{product}-Windows-x64-Setup-{version}.exe"
digest = hashlib.sha256(setup.read_bytes()).hexdigest()
setup.with_suffix(".exe.sha256").write_text(
    f"{digest}  {setup.name}\n", encoding="ascii"
)
print(setup, digest)
