"""Incremental Unicode substring indexes for the saved catalog."""
from contextlib import closing
import json
import sqlite3


TABLES = (("files","path"), ("objects","label"))


def install(db):
    db.execute("PRAGMA recursive_triggers=ON")
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS search_progress(source TEXT PRIMARY KEY, high INTEGER, ready INTEGER)")
        for table,column in TABLES:
            db.execute(f"""CREATE VIRTUAL TABLE IF NOT EXISTS trigram_{table} USING fts5(
                text, tokenize='trigram case_sensitive 1', content='', contentless_delete=1)""")
            db.execute(f"CREATE TABLE IF NOT EXISTS dirty_{table}(id INTEGER PRIMARY KEY)")
            db.execute("INSERT OR IGNORE INTO search_progress VALUES(?,0,0)",(table,))
            for action, refs in (("INSERT",("new",)), ("DELETE",("old",)), ("UPDATE",("old","new"))):
                body = " ".join(f"INSERT OR IGNORE INTO dirty_{table} SELECT {ref}.rowid FROM search_progress "
                                f"WHERE source='{table}' AND (ready OR high >= {ref}.rowid);" for ref in refs)
                changed = f"WHEN old.rowid != new.rowid OR old.{column} IS NOT new.{column}" if action == "UPDATE" else ""
                db.execute(f"CREATE TRIGGER IF NOT EXISTS search_{table}_{action} AFTER {action} ON {table} "
                           f"{changed} BEGIN {body} END")


def update(db, stopped, work=None):
    db.create_function("search_casefold",1,str.casefold,deterministic=True)
    for table,column in TABLES:
        start = None
        while not stopped():
            with db:
                db.execute("BEGIN IMMEDIATE")
                high,ready = db.execute("SELECT high,ready FROM search_progress WHERE source=?",(table,)).fetchone()
                if not ready:
                    if work is not None and start is None:
                        start = high
                        last, = db.execute(f"SELECT max(rowid) FROM {table}").fetchone()
                        if last is not None:
                            work.begin_phase(f"Indexing {table} for search",last-start)
                    end, = db.execute(f"SELECT max(id) FROM (SELECT rowid AS id FROM {table} "
                                      "WHERE rowid>? ORDER BY rowid LIMIT 32768)",(high,)).fetchone()
                    if end is None:
                        db.execute("UPDATE search_progress SET ready=1 WHERE source=?",(table,))
                    else:
                        db.execute(f"INSERT INTO trigram_{table}(rowid,text) SELECT rowid,search_casefold({column}) "
                                   f"FROM {table} WHERE rowid>? AND rowid<=? AND {column} IS NOT NULL",(high,end))
                        db.execute("UPDATE search_progress SET high=? WHERE source=?",(end,table))
                        if work is not None:
                            work.done = end-start
                    continue
                end, = db.execute(f"SELECT max(id) FROM (SELECT id FROM dirty_{table} ORDER BY id LIMIT 8192)").fetchone()
                if end is None:
                    break
                db.execute(f"DELETE FROM trigram_{table} WHERE rowid IN (SELECT id FROM dirty_{table} WHERE id<=?)",(end,))
                db.execute(f"INSERT INTO trigram_{table}(rowid,text) SELECT r.rowid,search_casefold(r.{column}) "
                           f"FROM dirty_{table} d JOIN {table} r ON r.rowid=d.id WHERE d.id<=? AND r.{column} IS NOT NULL",(end,))
                db.execute(f"DELETE FROM dirty_{table} WHERE id<=?",(end,))


def synchronize(database, stopped, work):
    with closing(sqlite3.connect(database,timeout=30)) as db:
        update(db,stopped,work)


def index_face_titles(db,groups):
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.title_search USING fts5(text,tokenize='trigram case_sensitive 1')")
    db.execute("CREATE TEMP TABLE IF NOT EXISTS title_media(person INTEGER,media INTEGER,PRIMARY KEY(person,media)) WITHOUT ROWID")
    db.execute("DELETE FROM title_media")
    db.execute("DELETE FROM title_search")
    if groups is not None:
        for identity in groups.identities:
            person = identity["person"]
            db.execute("INSERT INTO title_search(rowid,text) VALUES(?,?)",(person,identity["title"].casefold()))
            db.executemany("INSERT INTO title_media VALUES(?,?)",((person,m) for m in groups.people[person]))


def term_query(term, query, segment_models):
    if len(term) >= 3:
        phrase = '"' + term.replace('"','""') + '"'
        paths = "SELECT rowid AS id FROM trigram_files WHERE trigram_files MATCH ?"
        labels = "trigram_objects JOIN objects AS o ON o.rowid=trigram_objects.rowid"
        label_test = "trigram_objects MATCH ?"
        person_test = "title_search MATCH ?"
        args = [phrase,phrase]
    else:
        paths = "SELECT rowid AS id FROM files WHERE instr(browse_fold(path),?)"
        labels = "objects AS o"
        label_test = "instr(browse_fold(o.label),?)"
        person_test = "instr(text,?)"
        phrase = term
        args = [term,term]
    active = ("((m.kind='Image' AND o.seconds=0) OR EXISTS "
              "(SELECT 1 FROM video_samples v WHERE v.media=o.media AND v.seconds=o.seconds))")
    hits = (f"SELECT DISTINCT o.media FROM {labels} JOIN media m ON m.id=o.media WHERE {label_test} AND " + active)
    if segment_models:
        hits += " AND o.model NOT IN (SELECT value FROM json_each(?))"
        args.append(json.dumps(list(segment_models)))
    if query.label_model:
        hits += " AND o.model=? AND o.score>?"
        args.extend((query.label_model,query.label_confidence))
    hits += (" UNION SELECT title_media.media FROM title_search JOIN title_media ON person=title_search.rowid WHERE "
             + person_test)
    args.append(phrase)
    return paths + f" UNION SELECT f.rowid AS id FROM ({hits}) h CROSS JOIN files f ON f.media=h.media", args


def candidates(expression, query, segment_models):
    if expression.op == "term":
        return term_query(expression.value,query,segment_models)
    if expression.op == "incomplete":
        return "SELECT rowid AS id FROM files WHERE 0", []
    left, left_args = candidates(expression.left,query,segment_models)
    right, right_args = candidates(expression.right,query,segment_models)
    operator = {"AND":"INTERSECT","OR":"UNION","NOT":"EXCEPT"}[expression.op]
    return f"SELECT id FROM ({left}) {operator} SELECT id FROM ({right})", left_args + right_args


def prepare_candidates(db, expression, query, segment_models=()):
    db.execute("CREATE TEMP TABLE IF NOT EXISTS query_paths(id INTEGER PRIMARY KEY,path TEXT)")
    db.execute("CREATE INDEX IF NOT EXISTS temp.query_path_order ON query_paths(path COLLATE NOCASE,path)")
    db.execute("DELETE FROM query_paths")
    sql,args = candidates(expression,query,segment_models)
    db.execute("INSERT INTO query_paths SELECT h.id,f.path FROM (" + sql +
               ") h CROSS JOIN files f ON f.rowid=h.id",args)
