from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from footagefinder.catalog import Catalog
from footagefinder.catalog_facets import CatalogFacets
from footagefinder.file_scope import FileScope


class CatalogFacetTest(TestCase):
    def test_alias_counts_and_active_frame_previews_across_pages(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with closing(Catalog(root).db) as db, db:
                db.execute("INSERT INTO media(id,kind,width,height,palette) VALUES(1,'Video',30,40,'[[12,13,14]]')")
                db.executemany("INSERT INTO files VALUES(?,0,0,1)",
                               ((str(root / f"{i}.avi"),) for i in range(8201)))
                db.execute("INSERT INTO video_frames VALUES(1,5,X'01',X'02')")
                db.execute("INSERT INTO video_samples VALUES(1,0,5)")
                for seconds, score in ((5, 0.75), (99, 0.99)):
                    db.execute("""INSERT INTO censorship_runs(media,model,seconds,scores)
                                  VALUES(1,'model',?,json_object('pixel',?))""", (seconds, score))
                    db.execute("""INSERT INTO censorship_previews(media,model,seconds,label,thumb)
                                  VALUES(1,'model',?,'pixel',?)""", (seconds, bytes([seconds])))
                    db.execute("INSERT INTO overlay_runs(media,seconds,template,score) VALUES(1,?,'logo',?)",
                               (seconds, score))
                    db.execute("INSERT INTO objects VALUES(1,?,'person',?,'[]','labels')", (seconds, score))
                db.execute("""INSERT INTO audio_runs VALUES(1,'["voice"]','{"voice":0.8}')""")
                for _ in range(2):
                    facets = CatalogFacets.read(db, FileScope.folders({root: True}), ())
                    self.assertEqual(facets.censorships["model"]["pixel"],
                                     dict(score_counts={0.75: 8201}, thumb=bytes([5]), preview_score=.75))
                    self.assertEqual(facets.labels["labels"]["person"]["score_counts"], {.75: 8201})
                    self.assertEqual(facets.file_counts, {1: 8201})
                    self.assertEqual(facets.audio, [(1, {"voice": .8})])
                    self.assertEqual(facets.overlays, [(1, {"logo": (.75, 5)})])
                    self.assertEqual(facets.palettes, {("#0C0D0E",): 8201})
    def test_sample_facets_follow_filtered_scope_before_paging(self):
        from dataclasses import replace
        from footagefinder.file_scope import BrowseQuery, browse_functions
        from footagefinder.sample_facets import SampleFacets
        from footagefinder.search import Query
        from footagefinder.skin_tones import MATCH_OPTIONS, match_color

        with TemporaryDirectory() as directory:
            root = Path(directory)
            with closing(Catalog(root).db) as db, db:
                browse_functions(db)
                for media in (1, 2, 3):
                    db.execute("INSERT INTO media(id,kind,width,height,palette) VALUES(?,'Image',16,16,'[]')", (media,))
                db.executemany("INSERT INTO files VALUES(?,1,0,?)",
                               ((str(root / f"{i}.jpg"), 1 + i % 3) for i in range(8301)))
                db.execute("INSERT INTO skin_frames VALUES(1,0,'[[204,160,140]]')")
                for media, shade in ((1, "A"), (2, "B")):
                    db.execute("INSERT INTO hair_frames VALUES(?,0)", (media,))
                    db.execute("""INSERT INTO hair_samples VALUES(?,0,0,'[]','[0,0,1,1]',.8,
                                  '[25,30,40]',NULL,15,X'01',?)""", (media, shade))
                q = Query()
                def read(query):
                    plan = BrowseQuery.from_filters({root: True},query)
                    return SampleFacets.read(db,plan,query,None,lambda: False)
                base = read(q)
                self.assertEqual(base.plan.count(db), 8301)
                self.assertEqual({key: row["count"] for key, row in base.hair.items()}, {"A": 2767, "B": 2767})
                tone = MATCH_OPTIONS[match_color((204,160,140))][0]
                self.assertEqual(base.skin[tone],2767)
                skin = read(replace(q,included_skin_tones=frozenset([tone])))
                self.assertEqual(skin.plan.count(db),2767)
                self.assertEqual(set(skin.hair), {"A"})
                self.assertEqual(read(replace(q,excluded_hair=frozenset(["A"]))).plan.count(db),5534)
                self.assertEqual(read(replace(q,included_hair=frozenset(["absent"]))).plan.count(db),0)
    def test_global_orders_match_catalog_and_equal_keys_cross_pages(self):
        from dataclasses import replace
        from threading import Event
        import numpy as np
        from footagefinder.browse_groups import BrowseGroups
        from footagefinder.depth import MODEL, PROFILE_VERSION
        from footagefinder.file_scope import BrowseQuery, ResultSnapshot, browse_functions
        from footagefinder.group_cache import GroupCache
        from footagefinder.jobs import WorkItem
        from footagefinder.search import DISPLAY_CLUSTERS, Library, Query

        with TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = Catalog(root)
            cache = GroupCache(":memory:")
            self.addCleanup(cache.db.close)
            with closing(catalog.db) as db, db:
                paths = []
                for media in range(1, 9):
                    path = root / f"{media % 3}" / "same.jpg"
                    path = path.with_name(f"{media // 3}-same.jpg")
                    paths.append(str(path))
                    vec = np.ones(219,"f")
                    vec[media] = media
                    db.execute("""INSERT INTO media(id,kind,width,height,thumb,palette,features)
                                  VALUES(?,'Image',40,60,?,'[[10,20,30]]',?)""",
                               (media,bytes([media]),vec.tobytes()))
                    db.execute("INSERT INTO files VALUES(?,1234,1,?)",(str(path),media))
                    db.execute("INSERT INTO depth_profiles VALUES(?,?,?,?)",
                               (media,MODEL,PROFILE_VERSION,np.full(18,media,"f").tobytes()))
                catalog.set_scope(sorted(paths))
                baseline = Library(db)
                browse_functions(db)
                groups = BrowseGroups(db,{root:True},cache)
                scope = FileScope.folders({root:True})
                for mode in ("Default","Name","Newest","Largest","Hue","Brightness",
                             "Visual clusters",DISPLAY_CLUSTERS):
                    q = Query(order=mode,show_depth=True,work=WorkItem(mode,Event()))
                    expected = [i["path"] for i in baseline.search(replace(q,work=None))]
                    plan = BrowseQuery.from_filters({root:True},q)
                    plan = groups.sort(q,groups.prepare(q,plan))
                    result = ResultSnapshot()
                    pages = []
                    result.build(db,scope,plan,lambda:False,pages.append,3)
                    actual = sum((result.page(page,3) for page in (1,2,3)),[])
                    self.assertEqual(actual,expected,mode)
                    self.assertEqual(pages,[actual[:3]])
                    self.assertEqual(groups.depth_groups,baseline.depth_groups)
