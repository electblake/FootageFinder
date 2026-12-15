import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

import av
import numpy as np
from PIL import Image

from footagefinder.catalog import DATA, Catalog, samples
from footagefinder.models import OBJECT_MODEL
from footagefinder.search import Library, Query


def write_clip(path):
    with av.open(str(path), "w") as output:
        stream = output.add_stream("mpeg4", rate=2)
        stream.cctx.width, stream.cctx.height = 160, 120
        stream.cctx.pix_fmt = "yuv420p"
        for i in range(14):
            image = Image.new("RGB", (160, 120), "red" if i < 10 else "blue")
            for packet in stream.encode(av.VideoFrame.from_image(image)):
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)


class LibraryTest(unittest.TestCase):
    def test_face_distance_and_names(self):
        with TemporaryDirectory() as folder:
            catalog = Catalog(Path(folder))
            db = catalog.db
            for i, vector in enumerate(((1, 0), (0.8, 0.6), (0, 1)), 1):
                db.execute(
                    "INSERT INTO media(id,palette,features) VALUES(?, '[]', ?)",
                    (i, bytes(876)),
                )
                db.execute("INSERT INTO files(path,media) VALUES(?,?)", (str(i), i))
                db.execute("INSERT INTO scope VALUES(?)", (str(i),))
                db.execute(
                    "INSERT INTO faces(media,score,embedding) VALUES(?,?,?)",
                    (i, i / 4, np.float32(vector).tobytes()),
                )
            catalog.name_group([1], "Alex")
            catalog.name_group([2], "Sam")
            library = Library(db, 10)
            self.assertEqual(len(library.identities), 3)
            changes = db.total_changes
            library.regroup(30)
            self.assertEqual(len(library.identities), 2)
            self.assertEqual(library.identities[0]["title"], "Alex / Sam")
            self.assertEqual(len(library.search(Query(included_faces=(1,)))), 2)
            self.assertEqual(len(library.search(Query(text="Alex"))), 2)
            self.assertEqual(
                [i["media"] for i in library.search(Query(excluded_faces=(2,)))], [3]
            )
            self.assertEqual(library.search(Query(excluded_faces=(2, 3))), [])
            self.assertEqual(
                len(library.search(Query(included_faces=(1,), excluded_faces=(3,)))), 2
            )
            library.regroup(10)
            self.assertEqual(len(library.search(Query(excluded_faces=(2,)))), 2)
            self.assertEqual(
                [i["media"] for i in library.search(Query(included_faces=(1, 3)))],
                [1, 3],
            )
            self.assertEqual(library.faces[2]["title"], "Sam")
            self.assertEqual(len(library.search(Query(text="Alex"))), 1)
            self.assertEqual(db.total_changes, changes)
            db.close()

    def test_scope_reuse_and_video(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            data = root / "data"
            data.mkdir()
            shutil.copyfile(DATA / OBJECT_MODEL, data / OBJECT_MODEL)
            parent = root / "project"
            child = parent / "photos"
            child.mkdir(parents=True)
            still = child / "one.png"
            Image.new("RGB", (180, 100), "red").save(still)
            copy = parent / "copy.png"
            shutil.copyfile(still, copy)
            video = parent / "video.mp4"
            write_clip(video)
            frames = list(samples(video))
            self.assertEqual([s for s, _ in frames], [0.0, 5.0])
            self.assertGreater(frames[1][1].getpixel((0, 0))[2], 230)
            c = Catalog(data)
            progress = []

            def scan(*roots):
                return c.scan(roots, lambda *args: progress.append(args), Event())

            self.assertEqual(scan(child), 1)
            self.assertEqual(len(c.models.labels), 601)
            self.assertIn("Human face", c.models.labels.values())
            self.assertEqual(scan(child, parent), 1)
            self.assertEqual(progress[-1], (3, 3, 1))
            library = Library(c.db)
            self.assertEqual(len(library.items), 3)
            (movie,) = library.search(Query(kind="Video"))
            c.db.executemany(
                "INSERT INTO objects VALUES(?,?,?,?,?)",
                [
                    (movie["media"], 0, "Dress", 0.6, "[]"),
                    (movie["media"], 5, "Dress", 0.9, "[]"),
                    (movie["media"], 5, "Jeans", 0.7, "[]"),
                ],
            )
            labeled = Library(c.db)
            self.assertEqual(labeled.label_index[0]["Dress"]["count"], 1)
            self.assertEqual(labeled.label_index[1]["Dress"]["count"], 1)
            self.assertEqual(labeled.search(Query(included_labels={"Jeans"})), [])
            self.assertEqual(
                len(labeled.search(Query(included_labels={"Dress", "Jeans"}))), 1
            )
            self.assertEqual(
                labeled.search(
                    Query(
                        included_labels={"Dress"},
                        excluded_labels={"Jeans"},
                        all_frames=True,
                    )
                ),
                [],
            )
            c.relabel(movie["media"], movie["path"], movie["kind"])
            labeled.load_labels(c.db)
            labeled.set_label_source(False)
            self.assertNotIn("Dress", labeled.label_index[0])
            self.assertEqual(
                len(labeled.search(Query(included_labels={"Jeans"}, all_frames=True))),
                1,
            )
            self.assertEqual(labeled.label_index[1]["Dress"]["score"], 0.9)
            self.assertAlmostEqual(movie["duration"], 7.0)
            self.assertEqual(len(library.features[movie["media"]]), 219)
            self.assertEqual(len(library.search(Query(text="one"))), 1)
            ordered = library.search(
                Query(order="Visual clusters", minimum=2, eps=0.01)
            )
            self.assertEqual(
                [i["caption"] for i in ordered], ["Group 1", "Group 1", "Ungrouped"]
            )
            c.db.execute("UPDATE media SET starred=1 WHERE kind='Image'")
            c.db.commit()
            c.db.close()
            c = Catalog(data)
            self.assertEqual(scan(parent), 0)
            self.assertNotIn("models", vars(c))
            self.assertEqual(
                c.db.execute(
                    "SELECT count(*) FROM object_runs WHERE model=?", (OBJECT_MODEL,)
                ).fetchone()[0],
                2,
            )
            self.assertEqual(len(Library(c.db).search(Query(starred=True))), 2)
            self.assertEqual(scan(child), 0)
            self.assertEqual(len(Library(c.db).items), 1)
            Image.new("RGB", (70, 100), "green").save(still)
            self.assertEqual(scan(parent), 1)
            self.assertEqual(len(Library(c.db).search(Query(starred=True))), 1)
            self.assertEqual(c.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            c.db.close()
