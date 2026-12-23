import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

from footagefinder import models
from footagefinder.catalog import DATA
from footagefinder.hair import SHADES, sample_hair
from footagefinder.skin_tones import SKIN_MODEL


class HairTests(unittest.TestCase):
    def test_full_range_and_overlapping_parts(self):
        frame = np.zeros((32, 64, 3), np.uint8)
        frame[:, 32:] = 255
        frame[4:16, 4:30] = 127
        info = (np.ones(1, np.float32), 10, (0, 160))
        parts = [("Hair", .9, (0, 0, 32, 32), info), ("Hair", .8, (32, 0, 32, 32), info),
                 ("Hand", .9, (4, 4, 26, 12), info), ("Person", .99, (0, 0, 64, 32), info)]
        dark, white = sample_hair(frame, parts, np.ones((1, 16, 16), np.float32), 10, (0, 160))
        self.assertEqual((dark.rgb, white.rgb), ((0, 0, 0), (255, 255, 255)))
        codes = cv2.imdecode(np.frombuffer(dark.mask, np.uint8), cv2.IMREAD_GRAYSCALE)
        self.assertTrue((codes[4:16, 4:30] == 1).all())
        self.assertEqual(dark.count, (codes == 2).sum())
        self.assertTrue((codes[0] == 1).all())

    def test_real_model_shares_frame_and_measures_source_pixels(self):
        detector = models.Models(DATA)
        detector.share_parsing = True
        with Image.open(Path(__file__).with_name("skin-tone-portraits.jpg")) as sheet:
            rgb = np.array(sheet.crop((0, 0, 115, 176)))
        with patch.object(models, "infer", wraps=models.infer) as infer:
            samples = detector.hair_segments(rgb, SKIN_MODEL)
            detector.measure_face_segments(rgb, models.Sampling())
            infer.assert_called_once()
        self.assertTrue(samples)
        for s in samples:
            x, y, w, h = s.box
            codes = cv2.imdecode(np.frombuffer(s.mask, np.uint8), cv2.IMREAD_GRAYSCALE)
            pixels = rgb[y:y+h, x:x+w][codes == 2]
            self.assertEqual(s.count, len(pixels))
            self.assertEqual(s.rgb, tuple(np.rint(np.median(pixels, axis=0))))

    def test_installed_palette_matches_chart_asset(self):
        root = Path(__file__).resolve().parents[1]
        name = "Neal-Wolf-Hair-Shades.csv"
        self.assertEqual((root / "assets/charts" / name).read_bytes(),
                         Path(models.__file__).with_name(name).read_bytes())
        self.assertIn("4.3", SHADES)
        self.assertNotIn("000", SHADES)
