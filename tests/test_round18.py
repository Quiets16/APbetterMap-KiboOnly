from concurrent.futures import Future
import json
import os
from pathlib import Path
from queue import Queue
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import get_ident
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import app
from bsm import capture, hotkey, lan, locator, mapdata, poi, render, store
from bsm.ui import MapWindow
from r18_fixtures import POINT, image_bytes, poi_bytes


class Round18Tests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def put(self, relative, data):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_01_malformed_sweep_fields_and_catches(self):
        path = self.put("user.json", json.dumps({
            "overlay": {"hotkey": "bad", "auto_switch_hotkey": "Ctrl+M", "auto_sprint_hotkey": "Ctrl+Alt+S"},
            "sweep": {
                "enabled": "yes",
                "switch_interval": 999,
                "switch_keys": ["9", "2", "1", "2"],
                "day": "invalid-day",
                "catches": [
                    {"id": "bad"},
                    {"id": "c1", "time": "12:00", "region": "xysg", "x": 10, "y": 20,
                     "name": "星彩", "prefix": "星彩", "shiny": True, "source": "auto",
                     "image": "../escape.jpg"},
                ],
            },
        }).encode("utf-8"))
        profile = store.UserStore(path)
        self.assertEqual(profile.data["overlay"]["hotkey"], hotkey.DEFAULT_OVERLAY_KEY)
        self.assertEqual(profile.data["overlay"]["auto_switch_hotkey"], "")
        self.assertEqual(profile.data["overlay"]["auto_sprint_hotkey"], "Ctrl+Alt+S")
        sweep_cfg = profile.data["sweep"]
        self.assertFalse(sweep_cfg["enabled"])
        self.assertEqual(sweep_cfg["switch_interval"], 15.0)
        self.assertEqual(sweep_cfg["switch_keys"], ["2", "1"])
        self.assertEqual(sweep_cfg["day"], "")
        self.assertEqual(len(sweep_cfg["catches"]), 1)
        self.assertEqual(sweep_cfg["catches"][0]["image"], "")

    def test_02_restores_corrupt_or_missing_primary(self):
        path = self.put("user.json", b"{")
        backup = self.put("user.json.bak", b'{"theme":"light"}')
        for _ in range(2):
            self.assertEqual(store.UserStore(path).data["theme"], "light")
            self.assertEqual(json.loads(path.read_bytes())["theme"], "light")
            self.assertEqual(backup.read_bytes(), b'{"theme":"light"}')
            path.unlink()

    def test_03_corrupt_or_wrong_size_cache_rebuilds(self):
        self.put("tiles/xysg/-16_-16.png", image_bytes())
        with patch.object(mapdata, "SIZE", 512):
            cache = self.root / "cache"
            mapdata.build_maps(self.root, regions=["xysg"])
            image, mask = mapdata.cache_paths(cache, "xysg", 2)
            for target, content in ((image, b"broken"), (mask, image_bytes((1, 1)))):
                target.write_bytes(content)
                self.assertEqual(mapdata.MapData("xysg", cache).display[2].shape, (256, 256, 3))
                self.assertTrue((cache / "xysg.json").is_file())

    def test_04_worker_retries_after_error(self):
        worker = app.LiveWorker(5, None)

        def load_maps():
            if not worker.map_error:
                worker.map_error = "bad cache"
                worker.map_retry.set()
                return {}
            return {"xysg": object()}

        with (patch.object(worker, "load_maps", side_effect=load_maps) as load,
              patch.object(app, "Matcher"), patch.object(app, "Capture"),
              patch.object(worker, "track") as track):
            worker.run()
        self.assertEqual(load.call_count, 2)
        track.assert_called_once()

    def test_06_malformed_pois_do_not_stop_worker(self):
        self.put("maps/poi/" + poi.FILES["xysg"], poi_bytes([POINT, None]))
        self.put("maps/poi/" + poi.FILES["fls"], poi_bytes([POINT]))
        worker = app.LiveWorker(5, None)
        with (patch.object(app, "ROOT", self.root), patch.object(poi, "ROOT", self.root),
              patch.object(poi, "decode", side_effect=[{"points": None}, {"points": [None, POINT]}]),
              patch.object(app, "build_maps", side_effect=lambda regions: regions),
              patch.object(app, "MapData"), patch.object(app, "Matcher"), patch.object(app, "Capture"),
              patch.object(worker, "track") as track):
            worker.run()
        points = [payload for kind, payload in worker.drain() if kind == "pois"][-1]
        self.assertEqual(list(points), ["fls"])
        self.assertEqual([p.id for p in points["fls"].points], [POINT["id"]])
        track.assert_called_once()

    def test_08_tile_miss_not_cached(self):
        path = self.root / "tile.png"
        self.assertIsNone(mapdata.read_tile(path))
        path.write_bytes(b"wrong")
        self.assertIsNone(mapdata.read_tile(path))
        path.write_bytes(image_bytes())
        self.assertEqual(mapdata.read_tile(path).shape, (256, 256, 3))

    def test_09_native_tile_is_regenerated(self):
        path = self.put("native/village.webp", image_bytes(kind="WEBP"))
        mtime = path.stat().st_mtime_ns
        with patch.dict(mapdata.NATIVE, {"xll": (path.name, 256, 4096)}):
            for data in (b"broken", image_bytes((128, 128))):
                tile = self.put("tiles/xll/0_0.png", data)
                os.utime(tile, ns=(mtime, mtime))
                self.put("cache/xll.json", b"stamp")
                mapdata.ensure_native_tiles(self.root)
                self.assertEqual(mapdata.read_tile(tile).shape, (256, 256, 3))
                self.assertFalse((self.root / "cache/xll.json").exists())

    def test_10_truncated_pin_uses_fallback(self):
        with patch.object(render, "ICONS", self.root):
            self.addCleanup(render.pin.cache_clear)
            render.pin.cache_clear()
            expected = render.pin("可捕捉奇波").tobytes()
            render.pin.cache_clear()
            self.put("kibo.png", b"truncated")
            self.assertEqual(render.pin("可捕捉奇波").tobytes(), expected)

    def test_11_visible_empty_tiles_stay_cached(self):
        html = (Path(__file__).resolve().parents[1] / "bsm/web/index.html").read_text(encoding="utf-8")
        layer = html[html.index("function tileLayer("):html.index("function drawSweep(")]
        harness = """
const assert = require("node:assert/strict");
const SIZE = 8192, width = 3840, height = 2160, zoom = 0.5;
const MAX_RETRY_MS = 30000, TILE_LIMIT = 128, IMAGE_CONCURRENCY = 6, IMAGE_RETRY_MS = 2000;
const state = {region:"xysg", tiles:"fixture"}, tiles = new Map(), icons = new Map(), visibleTiles = new Set();
let neededTiles, tileLoads = 0, needsDraw, imageRetryTimer, requests = 0;
function screen(x, y) { return [x * zoom - 128, y * zoom - 968]; }
const ctx = {clearRect() {}};
async function request(url, consume) { requests++; return consume({status:204, ok:true}); }
async function paint() {
  neededTiles = [];
  visibleTiles.clear();
  tileLayer(3);
  tileLayer(1);
  trimTiles();
  await Promise.all(neededTiles.slice(0, 6).map(loadTile));
}
(async () => {
  for (let i = 0; i < 100; i++) await paint();
  assert(tiles.size > 128);
  const before = requests;
  for (let i = 0; i < 50; i++) await paint();
  assert.equal(requests, before);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js unavailable")
        subprocess.run([node, "-"], input=layer + harness, encoding="utf-8",
                       cwd=self.root, creationflags=0x08000000, check=True)

    def test_12_refresh_bumps_revision_and_clears_tile_cache(self):
        data = Mock()
        with patch.object(lan, "encode_tile", side_effect=[None, b"jpeg"]):
            server = lan.LanServer(lambda: {"xysg": data})
            self.assertIsNone(server.tile(data, 0, 0, 0))
            maps = {"xysg": data}
            window = Mock(lan=server, region="xysg", fix=None, draw_deferred=False,
                          current_tab="sweep")
            window.worker.drain.return_value = [("maps", maps)]
            old = server.tile_revision
            MapWindow.poll(window)
            self.assertEqual(window.maps, maps)
            self.assertNotEqual(server.tile_revision, old)
            self.assertEqual(server.tile(data, 0, 0, 0), b"jpeg")

    def test_13_prefers_usable_foreground_game(self):
        def enumerate_mock(callback, data):
            for hwnd in range(1, 6):
                callback(hwnd, data)

        def rect(hwnd, pointer):
            pointer._obj.right, pointer._obj.bottom = {
                1: (3840, 2160), 2: (1920, 1080), 3: (1280, 720),
                4: (3840, 2160), 5: (3840, 0)}[hwnd]
            return True

        def image(_, __, buf, ___):
            buf.value = "C:/AzurPromilia.exe"
            return True

        with patch.multiple(capture, enum_windows=enumerate_mock, visible=lambda hwnd: hwnd != 4,
                            iconic=lambda hwnd: hwnd == 1, window_pid=Mock(), client_rect=rect,
                            open_process=Mock(return_value=1), process_image=image, close_handle=Mock()):
            for foreground, selected in ((1, 2), (3, 3), (4, 2), (5, 2)):
                with patch.object(capture, "foreground", return_value=foreground):
                    self.assertEqual(capture.find_game(), selected)

    def test_14_slow_global_vote_needs_latest_frame_match(self):
        vote = locator.Fix("xysg", 100, 200, 1.74, .9, .2)
        hit = locator.Fix("xysg", 101, 202, 1.74, .75)
        newest = object()
        for delay, local, accepted in ((2, hit, True), (2, None, False),
                                       (5.1, hit, True), (10.1, hit, False)):
            with self.subTest(delay=delay, local=local):
                worker = app.LiveWorker(5, None)
                worker.stop = Mock()
                worker.stop.is_set.side_effect = [False, False, True]
                capture_mock = Mock(window_snapshot=(1, None, None), client_key=None,
                                    circle=None, circle_source="default", is_foreground=True, last_good=0)
                capture_mock.grab.side_effect = [(object(), None), (newest, None)]
                future = Future()
                future.set_result((vote, delay * 1000))
                executor = Mock()
                executor.submit.return_value = future
                matcher = Mock(levels={"xysg": object()})
                matcher.local.return_value = local
                with (patch.object(locator, "minimap_visible", return_value=True),
                      patch.object(app, "estimate_heading", return_value=None),
                      patch.object(app, "perf_counter", side_effect=[0, 0, 0, delay, delay, delay])):
                    worker.track(capture_mock, matcher, executor)
                frames = [value for kind, value in worker.drain() if kind == "frame"]
                fix = frames[-1][1]
                if accepted:
                    self.assertEqual(fix, hit)
                else:
                    self.assertIsNone(fix)
                if delay <= 10:
                    self.assertIs(matcher.local.call_args.args[0], newest)
                else:
                    matcher.local.assert_not_called()

    def test_17_conflict_keeps_binding_and_acknowledges_success(self):
        calls = []
        queues = {}

        def bind(_, name, *args):
            return {
                "PeekMessageW": lambda *a: None,
                "RegisterHotKey": lambda _, __, flags, vk: calls.append((flags, vk)) or vk != ord("K"),
                "UnregisterHotKey": lambda *a: calls.append("unregister"),
                "GetMessageW": lambda *a: queues[capture.thread_id()].get(timeout=3),
                "PostThreadMessageW": lambda thread, *a: queues[thread].put(0),
            }[name]

        def thread_id():
            ident = get_ident()
            queues.setdefault(ident, Queue())
            return ident

        key = hotkey.GlobalHotkey()
        button, notice = Mock(), Mock()
        window = SimpleNamespace(hotkey_control=lambda _: ([button], notice, key),
                                 overlay=SimpleNamespace(settings={
                                     "hotkey": "Ctrl+M",
                                     "auto_switch_hotkey": "Ctrl+Alt+S",
                                     "auto_sprint_hotkey": "",
                                 }),
                                 overlay_changed=Mock())
        with patch.multiple(capture, bind=bind, thread_id=thread_id):
            try:
                self.assertTrue(key.start("M"))
                original = key.binding
                MapWindow.apply_hotkey_combo(window, "hotkey", "Ctrl+Alt+S")
                self.assertIs(key.binding, original)
                notice.set.assert_called_with("快捷键被占用")
                MapWindow.apply_hotkey_combo(window, "hotkey", "Ctrl+K")
                self.assertIs(key.binding, original)
                self.assertTrue(original.is_alive())
                button.update_label.assert_not_called()
                notice.set.assert_called_with("快捷键被占用")
                window.overlay_changed.assert_not_called()
                self.assertEqual(window.overlay.settings["hotkey"], "Ctrl+M")
                MapWindow.apply_hotkey_combo(window, "hotkey", "Alt+Shift+F12")
                self.assertEqual(calls, [(0x4003, ord("M")), (0x4002, ord("K")), (0x4005, 0x7B), "unregister"])
                self.assertEqual(window.overlay.settings["hotkey"], "Alt+Shift+F12")
                window.overlay_changed.assert_called_once()
            finally:
                key.stop()
