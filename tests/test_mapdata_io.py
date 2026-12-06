from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zipfile import ZIP_STORED, ZipFile

import cv2
import numpy as np

import app
from bsm import locator, mapdata, poi
from bsm.imageio import imwrite_any


class MapImageIOTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.root = Path(directory) / "蓝原 地图" / "maps"
        (self.root / "tiles").mkdir(parents=True)

    def _write_pack(self, region, tiles):
        pack = self.root / "tiles" / f"{region}.zip"
        with ZipFile(pack, "w", compression=ZIP_STORED) as zf:
            for name, img in tiles.items():
                if isinstance(img, bytes):
                    zf.writestr(name, img)
                else:
                    ok, enc = cv2.imencode(".png" if name.endswith(".png") else ".webp", img)
                    self.assertTrue(ok)
                    zf.writestr(name, enc.tobytes())
        return pack

    def test_unicode_map_roundtrip(self):
        expected = np.full((256, 256, 3), (23, 71, 113), np.uint8)
        self._write_pack("xysg", {"0_0.png": expected})
        self._write_pack("fls", {"0_0.png": expected})
        self.addCleanup(mapdata.clear_tiles)
        for _ in range(2):
            self.assertEqual(mapdata.build_maps(self.root), ["xysg", "fls"])
            for region in ("xysg", "fls"):
                data = mapdata.MapData(region, self.root / "cache")
                patch_arr = data.display[2][2048:2176, 2048:2176]
                np.testing.assert_allclose(patch_arr[8:-8, 8:-8], expected[::2, ::2][8:-8, 8:-8], atol=2)
                self.assertLess(np.abs(patch_arr.astype(int) - expected[::2, ::2].astype(int)).mean(), 2.0)
                np.testing.assert_array_equal(data.original_crop(4096, 4096, 4352, 4352), expected)

    def test_worker_explains_decode_and_cache_failures(self):
        for blocked_cache in (False, True):
            with self.subTest(blocked_cache=blocked_cache):
                if blocked_cache:
                    self._write_pack("xysg", {"0_0.png": np.zeros((256, 256, 3), np.uint8)})
                    cache_dir = self.root / "cache"
                    if cache_dir.is_dir():
                        shutil.rmtree(cache_dir)
                    cache_dir.touch()
                else:
                    self._write_pack("xysg", {"0_0.png": b"corrupt image"})
                worker = app.LiveWorker(5, "xysg")
                def stop_waiting(_):
                    worker.stop.set()
                    return True
                worker.stop.wait = stop_waiting
                with (patch.object(app, "ROOT", self.root.parent),
                      patch.object(app, "build_maps",
                                   side_effect=lambda **kw: mapdata.build_maps(self.root, **kw)),
                      self.assertLogs(level="ERROR")):
                    worker.run()
                events = list(worker.drain())
                self.assertIn(("loading", worker.map_error), events)
                self.assertIn(("status", worker.map_error), events)
                self.assertIn("请完整解压到可写的普通文件夹", worker.map_error)
                self.assertIn("无法创建地图缓存目录" if blocked_cache else "瓦片均无法解码",
                              worker.map_error)

    def test_webp_zip_pack_and_d2_lru_eviction(self):
        rng = np.random.default_rng(42)
        tex1 = rng.integers(30, 220, (256, 256, 3), dtype=np.uint8)
        tex2 = rng.integers(30, 220, (256, 256, 3), dtype=np.uint8)
        for region, tex in (("xysg", tex1), ("fls", tex2)):
            pack = self.root / "tiles" / f"{region}.zip"
            ok, webp_bytes = cv2.imencode(".webp", tex, [int(cv2.IMWRITE_WEBP_QUALITY), 95])
            self.assertTrue(ok)
            with ZipFile(pack, "w", compression=ZIP_STORED) as zf:
                zf.writestr("0_0.webp", webp_bytes.tobytes())
        self.addCleanup(mapdata.clear_tiles)

        self.assertEqual(mapdata.build_maps(self.root, regions=("xysg", "fls")), ["xysg", "fls"])
        d_xysg = mapdata.MapData("xysg", self.root / "cache", preload_d2=True)
        d_fls = mapdata.MapData("fls", self.root / "cache", preload_d2=False)
        self.assertTrue(d_xysg.has_d2)
        self.assertFalse(d_fls.has_d2)

        # original_crop / read_raw_tile 从 WebP 打包瓦片读取
        crop = d_xysg.original_crop(4096, 4096, 4352, 4352)
        self.assertEqual(crop.shape, (256, 256, 3))
        self.assertIsNotNone(d_xysg.read_raw_tile(0, 0))

        # 加载第二个区域 d2 后，第一个区域 d2 被 LRU=1 淘汰，但再次访问会自动重载
        _ = d_fls.display[2][4096 // 2:4096 // 2 + 64, 4096 // 2:4096 // 2 + 64]
        self.assertTrue(d_fls.has_d2)
        self.assertFalse(d_xysg.has_d2)
        _ = d_xysg.display[2][4096 // 2:4096 // 2 + 64, 4096 // 2:4096 // 2 + 64]
        self.assertTrue(d_xysg.has_d2)
        self.assertFalse(d_fls.has_d2)

        # Matcher 跨区搜索可在不预先驻留全部 d2 的前提下正常工作
        matcher = locator.Matcher({"xysg": d_xysg, "fls": d_fls})
        self.assertIsInstance(matcher.levels["fls"][2][0], np.ndarray)

    def test_d2_gray_only_and_d4_lru_avoid_loading_d2_bgr(self):
        from bsm import render

        rng = np.random.default_rng(123)
        for region in ("xysg", "fls"):
            tex = rng.integers(30, 220, (256, 256, 3), dtype=np.uint8)
            self._write_pack(region, {"0_0.webp": tex})
        self.addCleanup(mapdata.clear_tiles)
        self.assertEqual(mapdata.build_maps(self.root, regions=("xysg", "fls")), ["xysg", "fls"])

        d_xysg = mapdata.MapData("xysg", self.root / "cache", preload_d2=True)
        d_fls = mapdata.MapData("fls", self.root / "cache", preload_d2=False)
        # preload_d2 只常驻单通道灰度与 d8 派生覆盖，不加载 48 MB d2 彩色画布
        self.assertTrue(d_xysg.has_d2)
        self.assertNotIn(2, d_xysg._levels)
        self.assertIsInstance(d_xysg._d2_gray[1], mapdata._ScaledCoverage)

        # 中倍率渲染使用 d4（LRU=1），同样不触发 d2 彩色画布加载
        img1 = render.viewport_image(d_xysg, (4224, 4224), 0.35, 160, 120)
        self.assertIsNotNone(img1)
        self.assertTrue(d_xysg.has_d4)
        self.assertNotIn(2, d_xysg._levels)

        img2 = render.viewport_image(d_fls, (4224, 4224), 0.35, 160, 120)
        self.assertIsNotNone(img2)
        self.assertTrue(d_fls.has_d4)
        self.assertFalse(d_xysg.has_d4)
        self.assertNotIn(2, d_fls._levels)

    def test_webp_zip_pack_survives_mtime_change_and_concurrent_clear_tiles(self):
        import os
        import threading

        rng = np.random.default_rng(7)
        for region in ("xysg", "fls"):
            pack = self.root / "tiles" / f"{region}.zip"
            with ZipFile(pack, "w", compression=ZIP_STORED) as zf:
                for idx in range(4):
                    tex = rng.integers(20, 230, (256, 256, 3), dtype=np.uint8)
                    ok, webp_bytes = cv2.imencode(".webp", tex, [int(cv2.IMWRITE_WEBP_QUALITY), 90])
                    self.assertTrue(ok)
                    zf.writestr(f"0_{idx}.webp", webp_bytes.tobytes())
        self.addCleanup(mapdata.clear_tiles)

        # 并发 clear_tiles() 不得关闭 build_maps / read_packed_tile 使用中的 ZipFile
        stop = threading.Event()
        clear_errors = []

        def hammer_clear():
            while not stop.is_set():
                try:
                    mapdata.clear_tiles()
                except Exception as exc:  # noqa: BLE001
                    clear_errors.append(exc)

        thread = threading.Thread(target=hammer_clear, daemon=True)
        thread.start()
        try:
            built = mapdata.build_maps(self.root, regions=("xysg", "fls"))
            self.assertEqual(built, ["xysg", "fls"])
            data_xysg = mapdata.MapData("xysg", self.root / "cache", preload_d2=False)
            for idx in range(4):
                self.assertIsNotNone(data_xysg.read_raw_tile(0, idx))
        finally:
            stop.set()
            thread.join(timeout=3)
        self.assertEqual(clear_errors, [])

        # 模拟解压发布包导致 .zip 文件时间戳变化：缓存签名仍命中且不触发重建
        stamp = self.root / "cache" / "xysg.json"
        cache_img, _ = mapdata.cache_paths(self.root / "cache", "xysg", 2)
        before_mtime = cache_img.stat().st_mtime_ns
        pack_xysg = self.root / "tiles" / "xysg.zip"
        os.utime(pack_xysg, ns=(before_mtime + 5_000_000_000, before_mtime + 5_000_000_000))
        with patch.object(mapdata, "_list_pack_entries", side_effect=AssertionError("不应重建缓存")):
            self.assertEqual(mapdata.build_maps(self.root, regions=("xysg",)), ["xysg"])
        self.assertEqual(cache_img.stat().st_mtime_ns, before_mtime)
        self.assertTrue(stamp.is_file())

    def test_corrupt_zip_pack_raises_oserror(self):
        (self.root / "tiles" / "xysg.zip").write_bytes(b"not-a-zip")
        with self.assertRaises(OSError):
            mapdata.build_maps(self.root, regions=("xysg",))

    def test_slim_poi_load_and_fallback(self):
        poi_dir = self.root / "poi"
        poi_dir.mkdir(parents=True, exist_ok=True)
        pts = [
            poi.Point("101", "绒绒", "可捕捉奇波", 1234.5, 2345.5),
            poi.Point("102", "首领怪", "地区首领", 3000.0, 4000.0),
            poi.Point("103", "传送点", "传送设施", 3100.0, 4100.0),
            poi.Point("104", "狼嚎平原·星脉节点", "传送设施", 3200.0, 4200.0),
        ]
        (poi_dir / "xysg.json").write_text(poi.dump_slim_points(pts), encoding="utf-8")
        with patch.object(poi, "ROOT", self.root.parent):
            self.assertTrue(poi.has_poi_file("xysg"))
            idx = poi.POIIndex.load("xysg")
        self.assertEqual([(p.id, p.name, p.category, p.x, p.y) for p in idx.points],
                         [("101", "绒绒", "可捕捉奇波", 1234.5, 2345.5),
                          ("102", "首领怪", "地区首领", 3000.0, 4000.0),
                          ("104", "狼嚎平原·星脉节点", "传送设施", 3200.0, 4200.0)])

    def test_catch_precheck_skips_full_grab_on_dark_panel(self):
        worker = app.LiveWorker(15, "xysg")
        worker.sweep_active.set()
        worker.stop = Mock()
        worker.stop.is_set.side_effect = [False, True]

        capture = Mock()
        roi_frame = np.full((64, 64, 3), 120, dtype=np.uint8)
        capture.grab.return_value = (roi_frame, None)
        capture.grab_catch_panel.return_value = np.full((60, 120, 3), 25, dtype=np.uint8)
        capture.grab_mount_roi.return_value = (None, None)
        capture.window_snapshot = (101, (0, 0, 1280, 720), (20, 10, 160, 160))

        tracker = Mock()
        tracker.visible = False
        tracker.region = "xysg"
        tracker.step.return_value = (None, "小地图不可见", None)

        with (patch.object(app, "Tracker", return_value=tracker),
              patch.object(app, "perf_counter", side_effect=[1.0, 1.01, 1.02])):
            worker.track(capture, Mock(), Mock())

        capture.grab_catch_panel.assert_called_once()
        capture.grab_client.assert_not_called()
