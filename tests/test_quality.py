import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import av
from test_library import write_clip

from footagefinder.catalog import Catalog
from footagefinder.quality import (
    BITRATES,
    QualityFilter,
    preset,
    resolution,
    video_keys,
)
from footagefinder.search import Library


class QualityTest(unittest.TestCase):
    def test_encoding_estimates(self):
        for height, fps, mbps, codec, expected in (
            (2160, 30, 60, "h264", "High"),
            (1080, 30, 12, "h264", "High"),
            (1080, 30, 5, "h264", "Standard"),
            (1080, 30, 1, "h264", "Low"),
            (1080, 30, 0.3, "h264", "Very Low"),
            (720, 30, 6, "h264", "High"),
            (2160, 60, 3, "h264", "Very Low"),
            (1080, 30, 5, "hevc", "High"),
            (1080, 30, 4.5, "av1", "High"),
            (1080, 60, 5, "hevc", "Standard"),
        ):
            with self.subTest(height=height, fps=fps, mbps=mbps, codec=codec):
                self.assertEqual(
                    preset(height * 16 // 9, height, fps, mbps * 1e6, codec),
                    expected + " Quality",
                )

    def test_frame_sizes(self):
        for width, height, expected in (
            (7680, 4320, "8K UHD"),
            (4096, 1716, "4K UHD"),
            (2560, 1440, "QHD · 1440p"),
            (1080, 1920, "Full HD · 1080p"),
            (1080, 1080, "Full HD · 1080p"),
            (1280, 720, "HD · 720p"),
            (640, 480, "SD · 480p / 576p"),
            (640, 360, "Below SD"),
        ):
            self.assertEqual(resolution(width, height), expected)

    def test_bitrate_edges(self):
        item = {"width": 1920, "height": 1080, "codec": "h264", "fps": 30}
        for band, rate in BITRATES.items():
            item["bitrate"] = rate
            self.assertEqual(video_keys(item)[2], band)
        item["quality"] = video_keys(item)
        for rate, matches in ((999, False), (1000, True), (2000, True), (2001, False)):
            item["bitrate"] = rate
            self.assertEqual(
                QualityFilter(minimum=1000, maximum=2000).matches(item), matches
            )

    def test_existing_catalog_measures_once_without_resampling(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        clip = root / "clip.mp4"
        write_clip(clip)
        catalog = Catalog(in_memory=True)
        self.addCleanup(catalog.db.close)
        catalog.processors = set()
        catalog.scan([root], lambda *_: None, Event())
        catalog.db.execute("DELETE FROM video_encoding")
        with patch.object(catalog, "analyze_video") as sample:
            catalog.scan([root], lambda *_: None, Event())
            sample.assert_not_called()
        with patch.object(catalog, "index") as index:
            catalog.scan([root], lambda *_: None, Event())
            index.assert_not_called()
        (movie,) = Library(catalog.db).items
        self.assertEqual((movie["codec"], movie["fps"]), ("mpeg4", 2))
        with av.open(str(clip)) as container:
            size = sum(packet.size for packet in container.demux(video=0))
        self.assertAlmostEqual(movie["bitrate"], size * 8 / 7)
