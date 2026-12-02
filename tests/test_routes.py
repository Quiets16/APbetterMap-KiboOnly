"""内置扫图路线数据校验、存档清理、地图叠加渲染与局域网同步测试。"""
from http.cookiejar import CookieJar
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

import numpy as np

from bsm.lan import LanServer
from bsm.mapdata import ROOT, SIZE
from bsm.poi import POIIndex, Point
from bsm.render import composite_routes_bgr, pin, viewport_image
from bsm.routes import (
    BUILTIN_PRESETS,
    PRESETS_BY_ID,
    ROUTE_VIDEO_URL,
    active_segments,
    clean_route_state,
    presets_for_region,
    route_defaults,
    route_length_meters,
    serialize_active_routes,
)
from bsm.store import UserStore, sanitize

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


class BuiltinRouteDataTests(unittest.TestCase):
    def test_builtin_presets_integrity_and_bounds(self):
        self.assertEqual(len(BUILTIN_PRESETS), 5)
        self.assertEqual(len(presets_for_region("xysg")), 3)
        self.assertEqual(len(presets_for_region("fls")), 2)
        self.assertEqual(len(presets_for_region("xll")), 0)

        total_segments = sum(len(p.segments) for p in BUILTIN_PRESETS)
        self.assertEqual(total_segments, 40)

        for preset in BUILTIN_PRESETS:
            self.assertGreater(len(preset.segments), 0)
            for seg in preset.segments:
                self.assertRegex(seg.color, HEX_COLOR_RE)
                self.assertGreaterEqual(len(seg.points), 2)
                for x, y in seg.points:
                    self.assertGreaterEqual(x, 0.0)
                    self.assertLessEqual(x, float(SIZE))
                    self.assertGreaterEqual(y, 0.0)
                    self.assertLessEqual(y, float(SIZE))

        butterfly = PRESETS_BY_ID["xysg_butterfly"]
        self.assertEqual(len(butterfly.segments), 1)
        meters = route_length_meters(butterfly.segments[0], "xysg")
        self.assertGreaterEqual(meters, 1250.0)
        self.assertLessEqual(meters, 1450.0)


class RoutePersistenceTests(unittest.TestCase):
    def test_clean_route_state_and_store_round_trip(self):
        self.assertEqual(sanitize({})["routes"], route_defaults())

        cleaned = clean_route_state({
            "visible": False,
            "show_optional": "bad",
            "selected": {
                "xysg": "xysg_butterfly",
                "fls": "xysg_sweep",  # 跨区预设应丢弃
                "nowhere": "fls_simple",
                "xll": "",
            },
            "hidden": ["xysg_simple_1", "xysg_simple_1", "bad_seg", 123],
        })
        self.assertEqual(cleaned, {
            "visible": False,
            "show_optional": True,
            "selected": {"xysg": "xysg_butterfly", "xll": ""},
            "hidden": ["xysg_simple_1"],
        })

        with TemporaryDirectory() as directory:
            path = Path(directory) / "user.json"
            store = UserStore(path)
            store.data["routes"] = cleaned
            store.save()
            self.assertEqual(UserStore(path).data["routes"], cleaned)

    def test_active_segments_respects_visibility_optional_and_hidden(self):
        state = {
            "visible": True,
            "show_optional": True,
            "selected": {"xysg": "xysg_simple"},
            "hidden": ["xysg_simple_1"],
        }
        segs = active_segments("xysg", state)
        ids = {s.id for s in segs}
        self.assertNotIn("xysg_simple_1", ids)
        self.assertIn("xysg_simple_boss_1", ids)
        self.assertEqual(len(segs), 15)

        state_no_opt = {**state, "show_optional": False}
        segs_no_opt = active_segments("xysg", state_no_opt)
        self.assertEqual(len(segs_no_opt), 13)
        self.assertTrue(all(not s.optional for s in segs_no_opt))

        state_hidden = {**state, "visible": False}
        self.assertEqual(active_segments("xysg", state_hidden), ())


class RouteRenderAndLanTests(unittest.TestCase):
    def test_viewport_and_composite_routes_render(self):
        preset = PRESETS_BY_ID["xysg_butterfly"]
        seg = preset.segments[0]
        base = np.full((256, 256, 3), 50, dtype=np.uint8)
        out = composite_routes_bgr(base.copy(), (seg,), 0.0, 0.0, float(SIZE), float(SIZE),
                                   theme_name="dark", highlight_id=seg.id)
        self.assertTrue(np.any(out != base))

        data = SimpleNamespace(display={8: np.full((1024, 1024, 3), 45, dtype=np.uint8)})
        for theme in ("dark", "light"):
            img_plain, _, _ = viewport_image(data, (4096, 4096), 0.1, 200, 200, theme_name=theme)
            img_route, _, _ = viewport_image(
                data, (4096, 4096), 0.1, 200, 200, theme_name=theme,
                routes=(seg,), highlight_route_id=seg.id,
            )
            self.assertFalse(np.array_equal(np.asarray(img_plain), np.asarray(img_route)))

    def test_lan_sweep_includes_routes_and_web_client_draws_them(self):
        html = (ROOT / "bsm" / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("function drawRoutes()", html)
        self.assertIn("drawRoutes();", html)
        self.assertIn("BV1Db1rzeEpw", ROUTE_VIDEO_URL)

        with TemporaryDirectory() as directory:
            server = LanServer(lambda: {}, Path(directory) / "lan.json")
            route_payload = serialize_active_routes("xysg", {
                "visible": True,
                "show_optional": True,
                "selected": {"xysg": "xysg_butterfly"},
                "hidden": [],
            })
            server.publish_sweep("xysg", {"enabled": False, "routes": route_payload})
            server.start(port=0, host="127.0.0.1")
            self.addCleanup(server.stop)
            opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
            base = f"http://127.0.0.1:{server.port}"
            with opener.open(Request(base + "/?k=" + server.token), timeout=3):
                pass
            with opener.open(Request(base + "/api/sweep?region=xysg"), timeout=3) as resp:
                data = json.load(resp)
            self.assertEqual(data["routes"]["preset_id"], "xysg_butterfly")
            self.assertEqual(len(data["routes"]["segments"]), 1)
            self.assertEqual(data["routes"]["segments"][0]["badge"], "1")

    def test_teleporter_pin_and_visibility_under_sweep_mask(self):
        img = pin("传送设施")
        self.assertEqual((img.size, img.mode), ((21, 21), "RGBA"))
        arr = np.asarray(img)
        # 中心白色星标 + 蓝色外圈
        self.assertTrue(np.any((arr[:, :, 0] > 230) & (arr[:, :, 1] > 230) & (arr[:, :, 2] > 230)))
        self.assertTrue(np.any((arr[:, :, 2] > 140) & (arr[:, :, 0] < 60)))

        idx = POIIndex([
            Point("k_in", "已扫奇波", "可捕捉奇波", 1000.0, 1000.0),
            Point("tp_in", "传送点", "传送设施", 1000.0, 1020.0),
        ])
        mask = np.full((SIZE // 4, SIZE // 4), 255, dtype=np.uint8)
        vis_close = idx.visible((1000.0, 1000.0), 0.5, 800, 800, sweep_mask=mask)
        vis_far = idx.visible((1000.0, 1000.0), 0.1, 800, 800, sweep_mask=mask)
        self.assertEqual([p.id for p in vis_close], ["tp_in"])
        self.assertEqual([p.id for p in vis_far], ["tp_in"])


if __name__ == "__main__":
    unittest.main()
