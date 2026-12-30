"""Storage owned by FootageFinder. The indexer performs catalog maintenance."""

import re
from contextlib import closing
from pathlib import Path

import apsw
from platformdirs import user_cache_path


FACES = "Face detections"
UNNAMED = """ WHERE (media, seconds) NOT IN (
    SELECT media, seconds FROM faces WHERE person IS NOT NULL
)"""

# Deletion order matters for the sample-to-frame foreign key.
TABLES = {
    "Video analysis frames": ("video_samples", "video_frames"),
    "Video keyframe positions": ("video_keyframes",),
    "Video quality measurements": ("video_encoding",),
    FACES: ("face_runs", "faces"),
    "Label and segment detections": ("label_scan_thresholds", "object_runs", "objects"),
    "Hair color samples": ("hair_samples", "hair_frames"),
    "Skin tone samples": ("skin_faces", "skin_runs", "skin_portraits", "skin_frames"),
    "Censorship detections": ("censorship_previews", "censorship_runs"),
    "Pose detections": ("pose_frames",),
    "Depth profiles": ("depth_profiles",),
    "Audio detections": ("audio_runs",),
    "Overlay detections": ("overlay_runs",),
}
UPDATES = "Update downloads"
MAINTENANCE = {"Check Integrity": "PRAGMA integrity_check", "Optimize": "PRAGMA optimize", "Compact": "VACUUM"}
INSTALLER = re.compile(r"FootageFinder-Windows-x64-Setup-\d+\.\d+\.\d+\.(exe|part)")


def update_files():
    root = user_cache_path("FootageFinder", appauthor=False, ensure_exists=True)
    for folder in root.glob("update-????????"):
        if folder.is_dir() and not folder.is_symlink() and not folder.is_junction():
            for path in folder.iterdir():
                if INSTALLER.fullmatch(path.name) and path.is_file() and not path.is_symlink():
                    yield path


def cache_sizes(catalog, downloads=None):
    # Include each table's indexes and overflow pages. Empty tree roots
    # belong to the schema and remain allocated even after a VACUUM.
    with closing(apsw.Connection(
        str(catalog.data / "library.sqlite3"), flags=apsw.SQLITE_OPEN_READONLY
    )) as reader:
        sizes = dict(reader.execute("""
            SELECT s.tbl_name, sum(CASE WHEN d.ncell = 0 THEN 0 ELSE d.pgsize END)
            FROM dbstat AS d JOIN sqlite_schema AS s ON s.name = d.name
            WHERE d.aggregate = TRUE
            GROUP BY s.tbl_name
        """))
    result = {name: sum(sizes[table] for table in tables) for name, tables in TABLES.items()}
    result[UPDATES] = sum(path.stat().st_size for path in (update_files() if downloads is None else downloads))
    return result


def has_unnamed_runs(catalog):
    return any(
        catalog.db.execute(f"SELECT 1 FROM {table}{UNNAMED} LIMIT 1").fetchone() is not None
        for table in TABLES[FACES]
    )


def clear_cache(catalog, name):
    if name == UPDATES:
        for path in update_files():
            path.unlink()
        return

    db = catalog.db
    with db:
        for table in TABLES[name]:
            # A named face is a user annotation. Keep its entire detection
            # run so a later scan cannot duplicate faces in the same frame.
            condition = UNNAMED if name == FACES else ""
            db.execute(f"DELETE FROM {table}{condition}")


def storage(catalog):
    db = catalog.db
    path = Path(db.execute("PRAGMA database_list").fetchone()[2])
    wal = path.with_name(path.name + "-wal")
    free = db.execute("PRAGMA freelist_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
    downloads = list(update_files())
    sizes = cache_sizes(catalog, downloads)
    removable = {name for name, size in sizes.items() if size}
    if not has_unnamed_runs(catalog):
        removable.discard(FACES)
    if downloads:
        removable.add(UPDATES)
    return path, (path.stat().st_size, wal.stat().st_size if wal.exists() else 0, free), sizes, removable


def maintain(catalog, action):
    rows = catalog.db.execute(MAINTENANCE[action]).fetchall()
    if action == "Compact":
        catalog.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    if action == "Check Integrity":
        return "\n".join(str(row[0]) for row in rows)
    return f"{action} completed"
