"""Saved results from explicit grouping, owned by the catalog view worker."""
from hashlib import sha256
import json
import sqlite3
import zlib

import numpy as np


class GroupCache:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS hierarchy(id INTEGER PRIMARY KEY, tree BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS membership(
                face INTEGER PRIMARY KEY, signature BLOB NOT NULL, hierarchy INTEGER NOT NULL, ordinal INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS visual(scope TEXT, signature BLOB, result BLOB NOT NULL,
                PRIMARY KEY(scope, signature));
            CREATE TEMP TABLE requested(face INTEGER PRIMARY KEY, signature BLOB);
        """)

    @staticmethod
    def signature(face):
        return sha256(face["media"].to_bytes(8, "little") + face["embedding"]).digest()

    def save_tree(self, faces, tree):
        if tree is None:
            return
        with self.db:
            key = self.db.execute("INSERT INTO hierarchy(tree) VALUES(?)", (tree.tobytes(),)).lastrowid
            self.db.executemany("INSERT OR REPLACE INTO membership VALUES(?,?,?,?)",
                                ((f["id"], self.signature(f), key, i) for i, f in enumerate(faces)))
            self.db.execute("DELETE FROM hierarchy WHERE id NOT IN (SELECT hierarchy FROM membership)")

    def read_trees(self, faces):
        with self.db:
            self.db.execute("DELETE FROM requested")
            self.db.executemany("INSERT INTO requested VALUES(?,?)",
                                ((f["id"], self.signature(f)) for f in faces))
            matches = dict((face, (tree, row)) for face, tree, row in self.db.execute("""
                SELECT face,hierarchy,ordinal FROM requested JOIN membership USING(face,signature)
            """))
            trees = {key: np.frombuffer(blob, dtype=np.float64).reshape(-1, 4)
                     for key, blob in self.db.execute("""
                         SELECT id,tree FROM hierarchy WHERE id IN (
                             SELECT hierarchy FROM requested JOIN membership USING(face,signature))
                     """)}
        return matches, trees

    @staticmethod
    def visual_key(items, features, query):
        scope = json.dumps((query.order, query.weights, query.minimum, query.eps))
        digest = sha256()
        versions = {}
        for item in items:
            path = item["path"]
            version = sha256(item["media"].to_bytes(8, "little") + features[item["media"]].tobytes()).hexdigest()
            versions[path] = version
            digest.update(path.encode() + b"\0" + bytes.fromhex(version))
        return (scope, digest.digest()), versions

    def read_visual(self, key):
        row = self.db.execute("SELECT result FROM visual WHERE scope=? AND signature=?", key).fetchone()
        if row:
            return json.loads(zlib.decompress(row[0]))

    def previous_visual(self, scope):
        row = self.db.execute("SELECT result FROM visual WHERE scope=? ORDER BY rowid DESC LIMIT 1", (scope,)).fetchone()
        if row:
            return json.loads(zlib.decompress(row[0]))

    def save_visual(self, key, groups):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO visual VALUES(?,?,?)",
                            (*key, zlib.compress(json.dumps(groups).encode())))
