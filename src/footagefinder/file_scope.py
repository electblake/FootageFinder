"""Indexed file membership for bounded catalog reads."""
from dataclasses import dataclass, replace
from os import sep
from os.path import basename, dirname
from colorsys import rgb_to_hsv
import json
import struct
from functools import lru_cache

import numpy as np

from .quality import QualityFilter, video_keys
import sqlite3
from weakref import finalize
from contextlib import closing
from collections import Counter
from tempfile import TemporaryDirectory
from pathlib import Path


@dataclass(frozen=True)
class FileScope:
    predicate: str
    parameters: tuple

    @classmethod
    def folders(cls, roots, minimum=0, maximum=-1):
        clauses = []
        parameters = []
        for root, recursive in roots.items():
            prefix = str(root).rstrip(sep) + sep
            end = prefix[:-1] + chr(ord(sep) + 1)
            bounds = ["path COLLATE NOCASE >= ?", "path COLLATE NOCASE < ?"]
            parameters.extend((prefix, end))
            if minimum or maximum >= 0 or not recursive:
                # Separators beyond the root count subdirectory levels.
                depth = "length(substr(path,?))-length(replace(substr(path,?),?,''))"
                offset = len(prefix) + 1
                if minimum:
                    bounds.append(depth + " >= ?")
                    parameters.extend((offset, offset, sep, minimum))
                if not recursive or maximum >= 0:
                    bounds.append(depth + " <= ?")
                    parameters.extend((offset, offset, sep, maximum if recursive else 0))
            clauses.append("(" + " AND ".join(bounds) + ")")
        return cls(" OR ".join(clauses) or "0", tuple(parameters))

    def select(self, projection, *, ordered=False):
        statement = f"SELECT {projection} FROM files WHERE {self.predicate}"
        if ordered:
            statement += " ORDER BY path COLLATE NOCASE,path"
        return statement

    def paths(self, db, limit, offset):
        sql = self.select("path", ordered=True) + " LIMIT ? OFFSET ?"
        return [row[0] for row in db.execute(sql, (*self.parameters, limit, offset))]

    def count(self, db):
        return db.execute(self.select("count(*)"), self.parameters).fetchone()[0]

    def file_ids(self, db, size):
        cursor = db.execute(self.select("rowid", ordered=True), self.parameters)
        while rows := cursor.fetchmany(size):
            yield tuple(row[0] for row in rows)


def browse_functions(db):
    @lru_cache(maxsize=4)
    def roots(encoded):
        return set(map(Path,json.loads(encoded)))

    @lru_cache(maxsize=4096)
    def depth(folder, encoded):
        parent = Path(folder)
        return next((i for i, ancestor in enumerate((parent,*parent.parents)) if ancestor in roots(encoded)), -1)

    db.create_function("browse_depth",2,lambda path, encoded: depth(dirname(path),encoded),deterministic=True)
    db.create_function("browse_directory", 1, dirname, deterministic=True)
    db.create_function("browse_name", 1, lambda path: basename(path).casefold(), deterministic=True)
    db.create_function("browse_fold", 1, str.casefold, deterministic=True)
    db.create_function("browse_hue", 1, lambda palette: rgb_to_hsv(*json.loads(palette)[0])[0],
                       deterministic=True)
    db.create_function("browse_brightness", 1, lambda features: struct.unpack_from("=f", features, len(features)-24)[0],
                       deterministic=True)

    @lru_cache(maxsize=64)
    def criteria(encoded):
        included, excluded, minimum, maximum, outside = json.loads(encoded)
        return QualityFilter(tuple(frozenset(keys) for keys in included), frozenset(excluded),
                             minimum, maximum, outside)

    def quality(encoded, width, height, codec, fps, bitrate):
        item = dict(width=width, height=height, codec=codec, fps=fps, bitrate=bitrate)
        item["quality"] = video_keys(item) if codec is not None else ()
        return criteria(encoded).matches(item)

    db.create_function("browse_quality", 6, quality, deterministic=True)


@dataclass(frozen=True)
class BrowseQuery:
    source: str
    predicate: str
    parameters: tuple
    order: str
    rank: str = "0"
    sort_name: bool = False
    search_paths: bool = False

    @classmethod
    def from_filters(cls, roots, query, face_groups=None, no_identity=0):
        scope = FileScope.folders(roots)
        terms = ["(" + scope.predicate + ")"]
        parameters = list(scope.parameters)
        if query.min_depth or query.max_depth >= 0:
            encoded = json.dumps([str(root) for root in query.source_roots])
            terms.append("browse_depth(files.path,?) BETWEEN ? AND ?")
            parameters.extend((encoded,query.min_depth,query.max_depth if query.max_depth >= 0 else 2147483647))
        source = "files"
        by_media = query.kind != "All media" or query.orientation != "All" or query.order in ("Hue", "Brightness")
        quality = query.quality != QualityFilter()
        duration = query.min_duration is not None or query.max_duration is not None
        if by_media or duration or quality or query.reference is not None:
            source += " JOIN media ON files.media=media.id"
        if query.kind != "All media":
            terms.append("kind=?")
            parameters.append(query.kind)
        if duration:
            terms.append("kind='Video'")
            if query.min_duration is not None:
                terms.append("duration>=?")
                parameters.append(query.min_duration)
            if query.max_duration is not None:
                terms.append("duration<=?")
                parameters.append(query.max_duration)
        if query.orientation != "All":
            terms.append("width<height" if query.orientation == "Portrait" else "width>=height")
        if quality:
            source += " LEFT JOIN video_encoding e ON e.media=files.media"
            terms.append("browse_quality(?,width,height,codec,fps,bitrate)")
            criteria = query.quality
            parameters.append(json.dumps(([sorted(v) for v in criteria.included],sorted(criteria.excluded),
                                          criteria.minimum,criteria.maximum,criteria.outside)))
        for folders, operation in ((query.included_subdirs, ""), (query.excluded_subdirs, "NOT ")):
            if folders:
                directory = FileScope.folders(dict.fromkeys(folders, True))
                terms.append(operation + "(" + directory.predicate + ")")
                parameters.extend(directory.parameters)
        for selected, exclude in ((query.included_audio, False), (query.excluded_audio, True),
                                  (query.included_overlays, False), (query.excluded_overlays, True)):
            if selected or selected is not None and not exclude:
                terms.append("files.media " + ("NOT IN" if exclude else "IN") + " (SELECT value FROM json_each(?))")
                parameters.append(json.dumps(sorted(selected)))
        if query.included_colors or query.excluded_colors:
            for selected, negate in ((query.included_colors, ""), (query.excluded_colors, "NOT ")):
                if selected:
                    terms.append(negate + """EXISTS (SELECT 1 FROM media AS color_media, json_each(color_media.palette) c
                        WHERE color_media.id=files.media AND printf('#%02X%02X%02X',json_extract(c.value,'$[0]'),
                        json_extract(c.value,'$[1]'),json_extract(c.value,'$[2]')) IN (SELECT value FROM json_each(?)))""")
                    parameters.append(json.dumps(sorted(selected)))
        for selected, enabled, sql, params in (
            (query.included_labels, True, "objects.label IN (SELECT value FROM json_each(?))", ()),
            (query.excluded_labels, False, "objects.label IN (SELECT value FROM json_each(?))", ()),
        ):
            if selected:
                match = "SELECT 1 FROM objects WHERE objects.media=files.media AND " + sql
                parameters.append(json.dumps(sorted(selected)))
                if query.label_model:
                    match += " AND model=? AND score>?"
                    parameters.extend((query.label_model,query.label_confidence))
                match += """ AND (EXISTS (SELECT 1 FROM media m WHERE m.id=files.media AND m.kind='Image' AND objects.seconds=0)
                       OR EXISTS (SELECT 1 FROM video_samples v WHERE v.media=objects.media AND v.seconds=objects.seconds))"""
                terms.append(("" if enabled else "NOT ") + "EXISTS (" + match + ")")
        def sample_filter(table, condition, values, exclude):
            active = """(EXISTS (SELECT 1 FROM media m WHERE m.id=files.media AND m.kind='Image' AND sample.seconds=0)
                        OR EXISTS (SELECT 1 FROM video_samples v WHERE v.media=files.media AND v.seconds=sample.seconds))"""
            terms.append(("NOT " if exclude else "") +
                         f"EXISTS (SELECT 1 FROM {table} AS sample WHERE sample.media=files.media AND " +
                         active + " AND " + condition + ")")
            parameters.extend(values)

        for labels, exclude in ((query.included_segments, False), (query.excluded_segments, True)):
            if labels:
                sample_filter("objects","model=? AND label IN (SELECT value FROM json_each(?))",
                              (query.segment_model,json.dumps(sorted(labels))),exclude)
        for labels, exclude in ((query.included_censorships, False), (query.excluded_censorships, True)):
            if labels:
                sample_filter("censorship_runs","""model=? AND EXISTS (SELECT 1 FROM json_each(scores) e
                            WHERE e.key IN (SELECT value FROM json_each(?)) AND e.value>=?)""",
                              (query.censorship_model,json.dumps(sorted(labels)),query.censorship_confidence),exclude)
        if face_groups is not None:
            detected = set(face_groups.media_faces)
            if query.has_faces is not None:
                terms.append("files.media " + ("IN" if query.has_faces else "NOT IN") +
                             " (SELECT value FROM json_each(?))")
                parameters.append(json.dumps(sorted(detected)))

            def membership(people):
                selected = set().union(*(face_groups.people[person] for person in people if person != -1))
                if -1 in people:
                    return "files.media NOT IN (SELECT value FROM json_each(?))", detected - selected
                return "files.media IN (SELECT value FROM json_each(?))", selected

            def people_for(anchors):
                return {-1 if anchor == -1 else face_groups.faces[anchor]["person"] for anchor in anchors}

            included = people_for(query.included_faces)
            excluded = people_for(query.excluded_faces)
            if query.isolated:
                excluded.update((face_groups.people.keys() | {-1}) - included)
            if query.reverse_match:
                included, excluded = excluded, included
            if included and (not query.reverse_match or included != {-1} or no_identity):
                test, ids = membership(included)
                terms.append(test)
                parameters.append(json.dumps(sorted(ids)))
            if excluded:
                test, ids = membership(excluded)
                terms.append("NOT (" + test + ")")
                parameters.append(json.dumps(sorted(ids)))
        search_paths = bool(query.text.strip())
        if search_paths:
            terms.append("files.rowid IN (SELECT id FROM query_paths)")
        ranks = {"Default": "0", "Name": "0", "Visual clusters": "0", "Visual cluster (display)": "0",
                 "Newest": "-modified", "Largest": "-size", "Hue": "browse_hue(palette)",
                 "Brightness": "browse_brightness(features)"}
        rank = ranks[query.order]
        name = query.order in ("Name", "Newest", "Largest", "Hue", "Brightness")
        order = "path COLLATE NOCASE,path"
        if name:
            order = "browse_name(path)," + order
        if rank != "0":
            order = rank + "," + order
        return cls(source, " AND ".join(terms), tuple(parameters), order, rank, name, search_paths)

    def filter_media(self, media, *, exclude=False):
        test = "NOT IN" if exclude else "IN"
        return replace(self,predicate=self.predicate + f" AND files.media {test} (SELECT value FROM json_each(?))",
                       parameters=(*self.parameters,json.dumps(sorted(media))))

    def select(self, columns, ordered=False):
        sql = f"SELECT {columns} FROM {self.source} WHERE {self.predicate}"
        return sql + f" ORDER BY {self.order}" if ordered else sql

    def page(self, db, page, limit):
        return [row[0] for row in db.execute(self.select("path", True) + " LIMIT ? OFFSET ?",
                                            (*self.parameters, limit, (page - 1) * limit))]

    def count(self, db):
        return db.execute(self.select("count(*)"), self.parameters).fetchone()[0]

    def batches(self, db, size):
        cursor = db.execute(self.select("path", True), self.parameters)
        while rows := cursor.fetchmany(size):
            yield tuple(row[0] for row in rows)

@dataclass(frozen=True)
class CatalogMatches:
    database: object
    query: BrowseQuery
    total: int

    def __len__(self):
        return self.total

    def __iter__(self):
        for batch in self.targets():
            yield from ({'path': path} for path in batch)

    def target_count(self, kind):
        if kind is None:
            return self.total
        with closing(sqlite3.connect(self.database.as_uri()+"?mode=ro",uri=True)) as db:
            browse_functions(db)
            return db.execute(self.query.select("count(*)") +
                              " AND (SELECT kind FROM media WHERE id=files.media)=?",
                              (*self.query.parameters,kind)).fetchone()[0]

    def targets(self, kind=None, size=512):
        with closing(sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True)) as db:
            browse_functions(db)
            statement = self.query.select("path", True)
            params = self.query.parameters
            if kind is not None:
                statement = f"SELECT path FROM ({statement}) JOIN files USING(path) JOIN media ON media.id=files.media WHERE kind=?"
                params += (kind,)
            cursor = db.execute(statement, params)
            while rows := cursor.fetchmany(size):
                yield tuple(row[0] for row in rows)

class ResultSnapshot:
    """A result order pinned to paths for page navigation and queued bulk operations."""
    def __init__(self):
        self.directory = TemporaryDirectory(prefix="FootageFinder-page-")
        self.cleanup = finalize(self,self.directory.cleanup)
        self.database = Path(self.directory.name) / "results.sqlite3"
        self.total = 0

    def build(self, catalog, scope, plan, stopped, first_page, limit):
        self.directories = Counter()
        ordered = plan.rank != "0" or plan.sort_name
        pending_page = []
        name = "browse_name(files.path)" if plan.sort_name else "''"
        projection = "files.path,(SELECT kind FROM media WHERE id=files.media)"
        if ordered:
            projection += "," + plan.rank + "," + name
        batch_plan = replace(plan,source="(SELECT value FROM json_each(?)) AS selected_files CROSS JOIN " +
                             plan.source.replace("files","files ON files.rowid=selected_files.value",1))
        sql = batch_plan.select(projection) + " ORDER BY files.path COLLATE NOCASE,files.path"
        with closing(sqlite3.connect(self.database)) as result, result:
            result.execute("CREATE TABLE result(ordinal INTEGER PRIMARY KEY,path TEXT,kind TEXT)")
            if ordered:
                result.execute("CREATE TABLE candidates(path TEXT,kind TEXT,rank,name TEXT)")
                result.execute("CREATE INDEX candidate_order ON candidates(rank,name,path COLLATE NOCASE,path)")
            insert = "INSERT INTO candidates VALUES(?,?,?,?)" if ordered else "INSERT INTO result(path,kind) VALUES(?,?)"
            if plan.search_paths:
                cursor = catalog.execute("SELECT id FROM query_paths ORDER BY path COLLATE NOCASE,path")
                batches = (tuple(i for i, in rows) for rows in iter(lambda: cursor.fetchmany(2048),[]))
            else:
                batches = scope.file_ids(catalog,2048)
            for ids in batches:
                if stopped():
                    return
                rows = catalog.execute(sql, (json.dumps(ids),*plan.parameters)).fetchall()
                result.executemany(insert,rows)
                self.directories.update(dirname(row[0]) for row in rows)
                if not ordered and self.total < limit:
                    pending_page.extend(row[0] for row in rows[:limit-self.total])
                    if len(pending_page) == limit:
                        first_page(pending_page)
                self.total += len(rows)
            if ordered:
                rows = result.execute("SELECT path,kind FROM candidates ORDER BY rank,name,path COLLATE NOCASE,path")
                while batch := rows.fetchmany(limit):
                    if stopped():
                        return
                    if not pending_page:
                        pending_page = [path for path, kind in batch]
                        if len(pending_page) == limit:
                            first_page(pending_page)
                    result.executemany("INSERT INTO result(path,kind) VALUES(?,?)",batch)
                result.execute("DROP TABLE candidates")
            if len(pending_page) < limit and not stopped():
                first_page(pending_page)

    def __len__(self):
        return self.total

    def page(self, number, size):
        with closing(sqlite3.connect(self.database)) as db:
            return [path for path, in db.execute("SELECT path FROM result WHERE ordinal>? ORDER BY ordinal LIMIT ?",
                                                 ((number-1)*size,size))]

    def __iter__(self):
        for batch in self.targets():
            yield from ({'path': path} for path in batch)

    def target_count(self, kind):
        if kind is None:
            return self.total
        with closing(sqlite3.connect(self.database)) as db:
            return db.execute("SELECT count(*) FROM result WHERE kind=?",(kind,)).fetchone()[0]

    def targets(self, kind=None, size=512):
        with closing(sqlite3.connect(self.database)) as db:
            cursor = db.execute("SELECT path FROM result WHERE kind=? ORDER BY ordinal", (kind,)) if kind else db.execute(
                "SELECT path FROM result ORDER BY ordinal")
            while rows := cursor.fetchmany(size):
                yield tuple(path for path, in rows)

class TargetBatches:
    """Hold one batch ahead so queued detectors can pause or append other requests."""
    def __init__(self, matches, kind=None):
        self.count = matches.target_count(kind)
        self.iterator = matches.targets(kind)
        self.pending = next(self.iterator, ())

    def take(self):
        batch = self.pending
        self.pending = next(self.iterator, ())
        return batch

    def __len__(self):
        return self.count




@dataclass(frozen=True)
class SavedSelection:
    """Persistent ordered paths for a selection tab, independent of the active query."""
    database: Path
    total: int

    def __len__(self):
        return self.total

    def stored_count(self):
        with closing(sqlite3.connect(self.database)) as db:
            return db.execute("SELECT count(*) FROM selection").fetchone()[0]

    def capture(self, matches):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("CREATE TABLE selection(position INTEGER PRIMARY KEY,path TEXT UNIQUE)")
            for paths in matches.targets():
                db.executemany("INSERT INTO selection(path) VALUES(?)", ((path,) for path in paths))

    def page(self, number, limit):
        with closing(sqlite3.connect(self.database)) as db:
            return [path for path, in db.execute(
                "SELECT path FROM selection ORDER BY position LIMIT ? OFFSET ?", (limit,(number-1)*limit))]

    def targets(self, kind=None, size=512):
        with closing(sqlite3.connect(self.database)) as db:
            sql = "SELECT path FROM selection ORDER BY position"
            if kind is not None:
                db.execute("ATTACH DATABASE ? AS catalog", (str(self.database.parent / "library.sqlite3"),))
                sql = ("SELECT selection.path FROM selection JOIN catalog.files USING(path) "
                       "JOIN catalog.media ON files.media=media.id WHERE kind=? ORDER BY position")
            rows = db.execute(sql, () if kind is None else (kind,))
            while batch := rows.fetchmany(size):
                yield tuple(path for path, in batch)

    def target_count(self, kind):
        return self.total if kind is None else sum(len(batch) for batch in self.targets(kind))

    def __iter__(self):
        for batch in self.targets():
            yield from ({"path": path} for path in batch)

    def transfer(self, source, matches):
        with closing(sqlite3.connect(self.database)) as db, db:
            if source is not None:
                db.execute("ATTACH DATABASE ? AS origin", (str(source.database),))
            if source is not None and matches is source:
                db.execute("INSERT OR IGNORE INTO selection(path) SELECT path FROM origin.selection ORDER BY position")
                db.execute("DELETE FROM origin.selection")
            else:
                batches = matches.targets() if hasattr(matches, "targets") else matches
                for batch in batches:
                    db.executemany("INSERT OR IGNORE INTO selection(path) VALUES(?)", ((p,) for p in batch))
                    if source is not None:
                        db.executemany("DELETE FROM origin.selection WHERE path=?", ((p,) for p in batch))
            target = replace(self, total=db.execute("SELECT count(*) FROM selection").fetchone()[0])
            if source is not None:
                source = replace(source, total=db.execute("SELECT count(*) FROM origin.selection").fetchone()[0])
            return target, source

    def modify(self, create, added, removed, clear):
        with closing(sqlite3.connect(self.database)) as db, db:
            if create:
                db.execute("CREATE TABLE selection(position INTEGER PRIMARY KEY,path TEXT UNIQUE)")
            if clear:
                db.execute("DELETE FROM selection")
            db.executemany("DELETE FROM selection WHERE path=?",((path,) for path in removed))
            db.executemany("INSERT OR IGNORE INTO selection(path) VALUES(?)",((path,) for path in added))
            return replace(self,total=db.execute("SELECT count(*) FROM selection").fetchone()[0])

    def edit(self, removed=(), moved=None):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executemany("DELETE FROM selection WHERE path=?", ((path,) for path in removed))
            if moved:
                db.executemany("UPDATE selection SET path=? WHERE path=?", ((dst,src) for src,dst in moved.items()))
            return replace(self,total=db.execute("SELECT count(*) FROM selection").fetchone()[0])
