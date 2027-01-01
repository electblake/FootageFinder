from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from footagefinder.catalog import Catalog
from footagefinder.file_scope import BrowseQuery, browse_functions
from footagefinder.search import Library, Query
from footagefinder.search_expression import parse
from footagefinder.search_help import EXAMPLES
from footagefinder.search_index import index_face_titles, prepare_candidates, update


class SearchTest(unittest.TestCase):
    def test_tutorial_matches_both_catalog_paths(self):
        with TemporaryDirectory() as folder:
            catalog = Catalog(Path(folder))
            db = catalog.db
            root = Path("D:/Sample")
            names = sorted({name for q,yes,no in EXAMPLES for name in (*yes,*no)})
            names += ["brown.tiff","Straße_44%.jpg","a-b_'x'.png"]
            mapping = {}
            for media,name in enumerate(names,1):
                path = str(root / (f"{media}.jpg" if name.startswith("Person ") else name))
                mapping[path] = name
                db.execute("INSERT INTO media(id,kind,width,height,thumb,palette,features) VALUES(?,'Image',8,6,?,'[]',?)",
                           (media,b"",np.ones(219,"f").tobytes()))
                db.execute("INSERT INTO files VALUES(?,10,1,?)",(path,media))
                if name.startswith("Person "):
                    db.execute("INSERT OR IGNORE INTO people VALUES(1,'Alex',NULL)")
                    db.execute("INSERT INTO faces(media,seconds,person,score,embedding) VALUES(?,0,1,1,?)",
                               (media,np.ones(3,"f").tobytes()))
                    db.executemany("INSERT INTO objects VALUES(?,0,?,.9,NULL,'model')",
                                   ((media,name.split()[-1]),(media,name.split()[-1])))
            catalog.set_scope(mapping)
            library = Library(db)
            browse_functions(db)
            update(db,lambda:False)
            index_face_titles(db,library)
            def verify(query,yes=(),no=()):
                q = Query(text=query,label_model="model")
                expr = parse(query)
                prepare_candidates(db,expr,q)
                plan = BrowseQuery.from_filters({root:True},q,library)
                indexed = [mapping[path] for path, in db.execute(plan.select("path"),plan.parameters)]
                native = [mapping[item["path"]] for item in library.search(q)]
                self.assertCountEqual(native,indexed,query)
                self.assertTrue(set(yes) <= set(indexed),query)
                self.assertTrue(set(no).isdisjoint(indexed),query)
            for query,yes,no in EXAMPLES:
                verify(query,yes,no)
            verify("brunette brown",["brunette-brown.jpg"],["brown.jpg"])
            verify("STRASSE",["Straße_44%.jpg"])
            verify("44%",["Straße_44%.jpg"])
            verify("ß",["Straße_44%.jpg"])
            verify("a-b_'x'",["a-b_'x'.png"])
            verify("brown NOT blonde studio",["brown-blonde.jpg"])
            q = Query(text="alex AND beach",label_model="other")
            prepare_candidates(db,parse(q.text),q)
            self.assertEqual(db.execute("SELECT count(*) FROM query_paths").fetchone()[0],0)
            q = Query(text="alex AND beach",label_model="model",label_confidence=.95)
            prepare_candidates(db,parse(q.text),q)
            self.assertEqual(db.execute("SELECT count(*) FROM query_paths").fetchone()[0],0)
            with db:
                db.execute("UPDATE objects SET label='sunset' WHERE label='beach'")
            update(db,lambda:False)
            q = Query(text="alex AND sunset",label_model="model")
            prepare_candidates(db,parse(q.text),q)
            self.assertEqual(db.execute("SELECT count(*) FROM query_paths").fetchone()[0],1)
            q = Query(text="brunette OR brown",kind="Video")
            prepare_candidates(db,parse(q.text),q)
            self.assertEqual(BrowseQuery.from_filters({root:True},q).count(db),0)
            self.assertEqual(BrowseQuery.from_filters({root/"outside":True},q).count(db),0)
            old = next(path for path,name in mapping.items() if name=="brown.tiff")
            new = str(root / "green.tiff")
            with db:
                db.execute("UPDATE files SET path=? WHERE path=?",(new,old))
            update(db,lambda:False)
            q = Query(text="green")
            prepare_candidates(db,parse(q.text),q)
            self.assertEqual(db.execute("SELECT path FROM query_paths").fetchall()[0][0],new)
            with db:
                db.execute("DELETE FROM files WHERE path=?",(new,))
            update(db,lambda:False)
            prepare_candidates(db,parse(q.text),q)
            self.assertEqual(db.execute("SELECT count(*) FROM query_paths").fetchone()[0],0)
            db.close()
