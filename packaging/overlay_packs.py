"""Prepare overlay release metadata and list the assets owned by one tag."""
import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from zipfile import ZipFile

MANIFEST = Path(__file__).resolve().parents[1] / "src/footagefinder/overlay-packs.json"


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(manifest, staging, tag):
    entries = json.loads(manifest.read_text(encoding="utf8"))
    for archive in sorted(staging.glob("*.zip")):
        key = archive.stem.casefold()
        digest = sha256(archive)
        if key in entries and entries[key]["sha256"] == digest:
            continue
        with ZipFile(archive) as pack:
            name = json.loads(pack.read("manifest.json"))["pack"]
        entries[key] = dict(name=name, tag=tag, filename=archive.name,
                            size=archive.stat().st_size, sha256=digest)
    manifest.write_text(json.dumps(entries, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
                        encoding="utf8", newline="\n")


def release_assets(entries, tag, staging):
    return [staging / entry["filename"] for entry in entries.values() if entry["tag"] == tag]


def verify_release(entries, tag):
    expected = {entry["filename"]: (entry["size"], "sha256:" + entry["sha256"])
                for entry in entries.values() if entry["tag"] == tag}
    installer = Path("dist") / f"FootageFinder-Windows-x64-Setup-{tag.removeprefix('v')}.exe"
    for path in (installer, installer.with_suffix(".exe.sha256")):
        expected[path.name] = path.stat().st_size, "sha256:" + sha256(path)
    release_id = subprocess.check_output(
        ["gh", "release", "view", tag, "--json", "databaseId", "--jq", ".databaseId"], text=True).strip()
    release = json.loads(subprocess.check_output(
        ["gh", "api", f"repos/electblake/FootageFinder/releases/{release_id}"]))
    actual = {asset["name"]: (asset["size"], asset["digest"]) for asset in release["assets"]}
    if actual != expected:
        raise ValueError(f"Asset filenames, sizes or checksums differ on {tag}")
    print(f"Verified {len(actual)} release assets on {tag}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "assets", "verify"))
    parser.add_argument("tag")
    parser.add_argument("--staging", type=Path, default=Path("build/overlay-packs"))
    args = parser.parse_args()
    if args.operation == "prepare":
        prepare(MANIFEST, args.staging, args.tag)
    entries = json.loads(MANIFEST.read_text(encoding="utf8"))
    if args.operation == "verify":
        verify_release(entries, args.tag)
    else:
        for path in release_assets(entries, args.tag, args.staging):
            print(path)
