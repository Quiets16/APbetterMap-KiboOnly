import math
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from bsm.heading import estimate_heading
from bsm.locator import CENTER, Fix, Matcher, Tracker
from bsm.mapdata import NATIVE, ROOT, SIZE, MapData, read_image
from bsm.poi import (FILES, IGNORED_TELEPORT_NAMES, SWEEP_CATEGORIES,
                     TELEPORT_CATEGORIES, POIIndex, Point, decode, direction,
                     keep_point)
from bsm.store import UserStore

SAMPLES = ROOT / "samples"
HAS_POI = all((ROOT / "maps" / "poi" / f).is_file() for f in FILES.values())
HAS_FLS_CACHE = (ROOT / "maps" / "cache" / "fls_z7_d2.png").is_file()


class PointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = POIIndex.load("fls") if (ROOT / "maps" / "poi" / FILES["fls"]).is_file() else None

    @unittest.skipUnless(HAS_POI, "缺少地图点位数据 maps/poi")
    def test_decode_coordinates(self):
        for region, filename in FILES.items():
            with self.subTest(region=region):
                index = POIIndex.load(region)
                source = decode(ROOT / "maps" / "poi" / filename)
                row = next(
                    p for p in source["points"]
                    if keep_point(p.get("displayName") or p.get("categoryLabel"), p.get("categoryLabel"))
                )
                point = next(p for p in index.points if p.id == row["id"])
                _, height, offset = NATIVE.get(region, (None, SIZE, 0))
                self.assertEqual((point.x, point.y),
                                 (row["map"]["lng"] + offset, height - row["map"]["lat"] + offset))
                self.assertTrue(set(index.categories) <= SWEEP_CATEGORIES)
                self.assertNotIn("宝箱", index.categories)
                self.assertIn("传送设施", index.categories)
                self.assertFalse(any(
                    p.category in TELEPORT_CATEGORIES and p.name in IGNORED_TELEPORT_NAMES
                    for p in index.points
                ))
                self.assertTrue(any(p.category in TELEPORT_CATEGORIES for p in index.points))
                self.assertGreaterEqual(len(index.points), 2 if region in NATIVE else 600)

    def test_direction_and_visible_thins_preserving_selection(self):
        self.assertEqual(direction(0, 0), "当前位置")
        self.assertEqual(direction(10, -10), "东北")
        index = self.index or POIIndex([
            Point(f"p{i}", f"奇波{i}", "可捕捉奇波", 1000 + (i % 20) * 30, 3600 + (i // 20) * 30)
            for i in range(450)
        ])
        center = (1100, 3700)
        visible = index.visible(center, .5, 900, 650)
        self.assertTrue(visible)
        self.assertLessEqual(len(visible), 400)
        point = visible[0]
        self.assertIn(point, index.visible(center, .1, 900, 650, selected=point))


class StoreTests(unittest.TestCase):
    def test_atomic_roundtrip(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            path = Path(directory) / "data" / "user.json"
            store = UserStore(path)
            store.data["collapsed"] = True
            store.data["theme"] = "light"
            store.save()
            store.data["sweep"]["enabled"] = True
            store.save()
            self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["user.json", "user.json.bak"])
            reloaded = UserStore(path)
            self.assertEqual(reloaded.data, store.data)


class MinimapTests(unittest.TestCase):
    @unittest.skipUnless(HAS_FLS_CACHE and (SAMPLES / "live1" / "0510.png").is_file(), "缺少本地缓存或截图样本")
    def test_tracker_recovers_through_minimap_rim_haze(self):
        tracker = Tracker(Matcher({"fls": MapData("fls")}))
        tracker.offer_global(Fix("fls", 814, 4672, 1.70, .8, .2), 0)
        frame = read_image(SAMPLES / "live1" / "0510.png")
        fix, state, _ = tracker.step(frame, .4)
        self.assertEqual(state, "已定位")
        self.assertLess(math.dist((fix.x, fix.y), (822, 4682)), 4)

    @unittest.skipUnless((SAMPLES / "mini_0080.png").is_file(), "缺少本地截图样本")
    def test_heading_rotated_sample(self):
        frame = read_image(SAMPLES / "mini_0080.png")
        x, y = CENTER
        patch = frame[y-14:y+15, x-14:x+15]
        base = estimate_heading(frame)
        self.assertAlmostEqual(base, 90, delta=15)
        for rotation in (90, 180, 270):
            transformed = np.zeros_like(frame)
            matrix = cv2.getRotationMatrix2D((14, 14), rotation, 1)
            transformed[y-14:y+15, x-14:x+15] = cv2.warpAffine(patch, matrix, (29, 29))
            heading = estimate_heading(transformed)
            self.assertIsNotNone(heading)
            self.assertAlmostEqual((heading-base+rotation+180) % 360-180, 0, delta=5)
        self.assertIsNone(estimate_heading(np.zeros_like(frame)))
