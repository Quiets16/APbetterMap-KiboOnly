from http.cookiejar import CookieJar
from io import BytesIO
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

import numpy as np
from PIL import Image

from bsm import lan, qr
from bsm.lan import ACCEPT_FAILURE_LIMIT, AcceptError, LanServer, is_local_ipv4, windows_lan_addresses
from bsm.poi import Point


class LocalAddressTests(unittest.TestCase):
    def test_local_ipv4_ranges(self):
        for address in ("10.1.2.3", "172.16.0.1", "172.31.255.254", "192.168.1.1",
                        "127.0.0.1", "169.254.1.1"):
            with self.subTest(address=address):
                self.assertTrue(is_local_ipv4(address))
        for address in ("172.15.0.1", "172.32.0.1", "192.0.2.1", "100.64.0.1",
                        "0.0.0.0", "8.8.8.8", "::1", "::ffff:127.0.0.1", "broken"):
            with self.subTest(address=address):
                self.assertFalse(is_local_ipv4(address))

    def test_windows_lan_addresses_ranking_qr_cache_and_accept_error(self):
        from types import SimpleNamespace
        fake_stdout = "\n".join([
            "3 192.168.56.1",
            "0 169.254.10.2",
            "2 10.0.0.5",
            "0 192.168.1.25",
            "1 192.168.2.10",
            "0 127.0.0.1",
            "0 8.8.8.8",
        ])
        with patch("bsm.lan.subprocess.run", return_value=SimpleNamespace(stdout=fake_stdout)):
            self.assertEqual(
                windows_lan_addresses(),
                ["192.168.1.25", "192.168.2.10", "10.0.0.5", "192.168.56.1", "169.254.10.2"],
            )

        # QR cached_matrix returns identical immutable tuple matrix on repeated calls.
        m1 = qr.cached_matrix("http://192.168.1.25:8765/?k=abcdefghijkl")
        m2 = qr.cached_matrix("http://192.168.1.25:8765/?k=abcdefghijkl")
        self.assertIs(m1, m2)
        self.assertIsInstance(m1, tuple)

        # Repeated AcceptError triggers clean exit with server.failed = True.
        server = LanServer()
        from threading import Event
        from unittest.mock import Mock
        http = Mock()
        http.stopped = Event()
        http.handle_request.side_effect = AcceptError("socket broken")
        server.http = http
        with patch.object(http.stopped, "wait", return_value=False):
            server.serve()
        self.assertTrue(server.failed)
        self.assertEqual(http.handle_request.call_count, ACCEPT_FAILURE_LIMIT)
        http.server_close.assert_called_once()


class LanTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)

        tile_bgr = np.full((256, 256, 3), (50, 100, 200), dtype=np.uint8)

        class FakeMap:
            display = {2: np.full((256, 256, 3), 120, dtype=np.uint8)}
            levels = {2: (display[2], np.ones((256, 256), dtype=np.uint8), 0, 0)}

            def read_raw_tile(self, tx, ty):
                return tile_bgr if (tx, ty) == (-16, -16) else None

        maps = {"xysg": FakeMap()}
        self.server = LanServer(lambda: maps, root / "lan.json")
        self.server.publish_state(dict(region="xysg", fix=True, x=25, y=50, trail=[(20, 49)]))
        self.points = [Point("one", "奇波一", "可捕捉奇波", 25, 50),
                       Point("two", "首领一", "地区首领", 26, 50),
                       Point("three", "奇波蛋一", "奇波蛋", 27, 50)]
        self.publish()
        self.server.start(port=0, host="127.0.0.1")
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"
        self.opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))

    def publish(self, points=None):
        self.server.publish_pois("xysg", self.points if points is None else points)

    def request(self, path, *, data=None, headers=None):
        request = Request(self.base + path, data=data, headers=headers or {})
        return self.opener.open(request, timeout=3)

    def login(self):
        with self.request("/?k=" + self.server.token) as response:
            self.assertIn("HttpOnly; SameSite=Strict", response.headers["Set-Cookie"])
            html = response.read().decode("utf-8")
            self.assertIn("EventSource", html)
            self.assertIn('id="sweepBtn"', html)
            self.assertNotIn('id="done"', html)
            self.assertNotIn("/api/done", html)

    def assert_status(self, code, path, **options):
        with self.assertRaises(HTTPError) as caught:
            self.request(path, **options)
        self.assertEqual(caught.exception.code, code)
        caught.exception.close()

    def test_token_cookie_state_and_nonlocal_client(self):
        self.assert_status(403, "/")
        self.assert_status(403, "/api/state?k=%E9%94%99")
        with patch("bsm.lan.is_local_ipv4", return_value=False):
            self.assert_status(403, "/?k=" + self.server.token)
        self.login()
        with self.request("/api/state") as response:
            self.assertEqual(json.load(response), dict(region="xysg", fix=True, x=25, y=50,
                                                       trail=[[20, 49]]))
        self.assertEqual(json.loads(self.server.token_path.read_text()), {"token": self.server.token})

    def test_pois_and_icons(self):
        self.login()
        with self.request("/api/pois?region=xysg") as response:
            first = json.load(response)
        self.assertEqual([p["id"] for p in first["points"]], ["two", "one", "three"])
        self.assertTrue(all("done" not in p for p in first["points"]))
        icon_key = first["categories"]["可捕捉奇波"]["icon"]
        with self.request(f"/icons/{icon_key}.png") as response:
            self.assertTrue(response.read().startswith(b"\x89PNG"))
        self.assert_status(404, "/icons/done.png")
        self.publish([])
        with self.request("/api/pois?region=xysg") as response:
            second = json.load(response)
        self.assertGreater(second["version"], first["version"])
        self.assertEqual(second["points"], [])

    def test_tiles_and_traversal(self):
        self.login()
        for level in (0, 1):
            with self.request(f"/tiles/xysg/{level}/0_0.jpg") as response:
                self.assertEqual(response.headers.get_content_type(), "image/jpeg")
                self.assertIn("max-age=86400", response.headers["Cache-Control"])
                with Image.open(BytesIO(response.read())) as image:
                    self.assertEqual((image.format, image.size), ("JPEG", (256, 256)))
        with self.request("/tiles/xysg/0/1_0.jpg") as response:
            self.assertEqual(response.status, 204)
        self.assert_status(404, "/tiles/xysg/1/16_0.jpg")
        self.assert_status(404, "/tiles/xysg/0/../../data/lan.json")
        self.assert_status(404, "/icons/%2e%2e%2fdata%2flan.json")

    def test_done_endpoint_removed_and_sweep_post_limits(self):
        self.login()
        headers = {"Content-Type": "application/json"}
        self.assert_status(404, "/api/done", data=b'{"region":"xysg","id":"one","done":true}', headers=headers)
        data = b'{"region":"xysg","action":"toggle"}'
        with self.request("/api/sweep", data=data, headers=headers) as response:
            self.assertEqual(response.status, 202)
        self.assertEqual(self.server.next_sweep_action(), ("xysg", "toggle"))
        self.assert_status(413, "/api/sweep", data=b" " * 4097, headers=headers)
        self.assert_status(400, "/api/sweep", data=b'{"region":"xysg","action":"bad"}', headers=headers)
        self.assert_status(415, "/api/sweep", data=data)

    def test_sse_sends_state_and_poi_revision(self):
        self.login()
        with self.request("/events") as response:
            self.assertEqual(response.headers.get_content_type(), "text/event-stream")
            self.assertEqual(response.readline(), b"event: state\n")
            self.assertEqual(json.loads(response.readline()[6:])["region"], "xysg")
            self.assertEqual(response.readline(), b"\n")
            self.assertEqual(response.readline(), b"event: pois\n")
            version = int(response.readline()[6:])
            self.assertEqual(response.readline(), b"\n")
            self.publish([])
            self.assertEqual(response.readline(), b"event: pois\n")
            self.assertGreater(int(response.readline()[6:]), version)

    def test_port_fallback(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            port = busy.getsockname()[1]
            if port == 65535:
                self.skipTest("ephemeral port at upper limit")
            other = LanServer(token_path=self.server.token_path)
            other.start(port, host="127.0.0.1")
            self.addCleanup(other.stop)
            self.assertLessEqual(port + 1, other.port)
            self.assertLessEqual(other.port, port + 10)
            self.assertEqual(self.server.token, other.token)


if __name__ == "__main__":
    unittest.main()
