"""Directory checkpoints for an explicitly requested media refresh."""

import json
import os
import sqlite3
from pathlib import Path
from contextlib import closing

from .catalog import MEDIA_EXTENSIONS


def scan_folders(root, recursive, journal, stop, deliver, progress):
    """Publish complete directories. A stopped directory never replaces its checkpoint."""
    with closing(sqlite3.connect(journal)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS directories (
            root TEXT, path TEXT, modified INTEGER, children TEXT, names TEXT, indexed INTEGER,
            PRIMARY KEY(root,path)) WITHOUT ROWID""")
        db.execute("CREATE INDEX IF NOT EXISTS directory_path ON directories(path)")
        priority = set()
        for name, in db.execute("SELECT path FROM directories WHERE root=? AND indexed=0", (str(root),)):
            path = Path(name)
            priority.add(path)
            priority.update(path.parents)
        waiting = [root]
        while waiting and not stop.is_set():
            folder = waiting.pop()
            progress(root, folder, 0)
            stamp = folder.stat().st_mtime_ns
            cached = db.execute(
                "SELECT children,names FROM directories WHERE root=? AND path=? AND modified=?",
                (str(root), str(folder), stamp),
            ).fetchone()
            files = []
            if cached is None:
                children = []
                with os.scandir(folder) as entries:
                    for index, entry in enumerate(entries):
                        if index and index % 256 == 0:
                            progress(root, folder, len(files))
                        if stop.is_set():
                            return
                        if entry.is_dir(follow_symlinks=False):
                            children.append(entry.name)
                        elif os.path.splitext(entry.name)[1].lower() in MEDIA_EXTENSIONS and entry.is_file():
                            stat = entry.stat()
                            files.append((entry.name, stat.st_size, stat.st_mtime_ns))
                with db:
                    db.execute("INSERT OR REPLACE INTO directories VALUES(?,?,?,?,?,0)",
                               (str(root), str(folder), stamp, json.dumps(children),
                                json.dumps([name for name, _, _ in files])))
            else:
                children, names = map(json.loads, cached)
                # Editing file contents need not change the parent directory timestamp.
                for index, name in enumerate(names):
                    if index and index % 256 == 0:
                        progress(root, folder, index)
                    if stop.is_set():
                        return
                    stat = (folder / name).stat()
                    files.append((name, stat.st_size, stat.st_mtime_ns))
            if not stop.is_set():
                deliver(root, folder, files, cached is not None)
            if recursive:
                children = [folder / name for name in children]
                if priority:
                    children.sort(key=lambda child: child not in priority)
                waiting.extend(reversed(children))


def record_batches(journal, folders):
    with closing(sqlite3.connect(journal)) as db, db:
        db.executemany("UPDATE directories SET indexed=? WHERE path=?",
                       ((complete, str(folder)) for folder, complete in folders.items()))


def finish_discovery(journal, roots):
    with closing(sqlite3.connect(journal)) as db, db:
        db.executemany("DELETE FROM directories WHERE root=?", ((str(root),) for root in roots))
