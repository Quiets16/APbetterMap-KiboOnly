import ast
from pathlib import Path
import subprocess
import sys
import unittest

import cv2
import numpy as np

from bsm.qr import encode

ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = ROOT / "APbetterMap-KiboOnly.spec"


def _parse_spec_excludes(spec_path: Path) -> list[str]:
    tree = ast.parse(spec_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Analysis":
            for kw in node.keywords:
                if kw.arg == "excludes":
                    return list(ast.literal_eval(kw.value))
    raise AssertionError(f"未在 {spec_path} 中找到 Analysis(..., excludes=...)")


class QRTests(unittest.TestCase):
    def test_qr_matrix_structure_and_finder_patterns(self):
        for text in ("http://192.168.1.23:8765/?k=Abc123Xyz789", "http://10.0.0.5:8766/?k=Zz9_-Zz9_-Zz"):
            matrix = encode(text)
            n = len(matrix)
            self.assertGreaterEqual(n, 21)
            self.assertEqual((n - 21) % 4, 0)
            self.assertTrue(all(len(row) == n for row in matrix))
            # 三个角落 7x7 定位图案（外框黑、内圈白、中心 3x3 黑）
            for top, left in ((0, 0), (0, n - 7), (n - 7, 0)):
                for dr in range(7):
                    for dc in range(7):
                        expected = (
                            dr in (0, 6) or dc in (0, 6)
                            or (2 <= dr <= 4 and 2 <= dc <= 4)
                        )
                        self.assertEqual(bool(matrix[top + dr][left + dc]), expected)

    @unittest.skipUnless(hasattr(cv2, "QRCodeDetector"), "最小化 OpenCV 未编译 objdetect 模块")
    def test_round_trip_with_opencv_decoder(self):
        detector = cv2.QRCodeDetector()
        for text in ("http://192.168.1.23:8765/?k=Abc123Xyz789", "http://10.0.0.5:8766/?k=Zz9_-Zz9_-Zz"):
            matrix = encode(text)
            n = len(matrix)
            image = np.full(((n + 8) * 6, (n + 8) * 6), 255, np.uint8)
            for r in range(n):
                for c in range(n):
                    if matrix[r][c]:
                        image[(r + 4) * 6:(r + 5) * 6, (c + 4) * 6:(c + 5) * 6] = 0
            self.assertEqual(detector.detectAndDecode(image)[0], text)


class BundleSpecRegressionTests(unittest.TestCase):
    def test_spec_excludes_preserve_runtime_numpy_and_pillow_codecs(self):
        """在独立子进程中按 APbetterMap-KiboOnly.spec 的 excludes 拦截导入，校验核心定位与 PNG/ICO 读写不缺模块。"""
        excludes = _parse_spec_excludes(SPEC_PATH)
        for required in ("numpy.ma", "decimal", "_decimal"):
            self.assertNotIn(required, excludes)
        spec_text = SPEC_PATH.read_text(encoding="utf-8")
        self.assertNotIn("_decimal.pyd", spec_text)

        script = r"""
import io, json, sys
from pathlib import Path

root = Path(sys.argv[1])
excludes = set(json.loads(sys.argv[2]))

class SpecBlocker:
    def find_spec(self, fullname, path, target=None):
        for ex in excludes:
            if fullname == ex or fullname.startswith(ex + "."):
                raise ModuleNotFoundError(f"No module named {fullname!r} (excluded by spec)")
        return None

sys.meta_path.insert(0, SpecBlocker())
sys.path.insert(0, str(root))

import numpy as np
from PIL import Image, PngImagePlugin, IcoImagePlugin, JpegImagePlugin
from bsm.heading import estimate_heading
from bsm.calibrate import calibrate_minimap
from bsm.mount import inspect_mount_state
from bsm.star_bond import inspect_star_bond_button
from bsm.minimap_kibo import SpecialKiboDetector, detect_minimap_special_kibo

# 1. NumPy 运行时路径（np.unique / np.percentile 内部依赖 numpy.ma）
arr = np.array([3, 1, 2, 1, 5, 4], dtype=np.float32)
assert np.unique(arr).tolist() == [1.0, 2.0, 3.0, 4.0, 5.0]
assert len(np.percentile(arr, (15, 85, 95))) == 3

# 2. 核心视觉链路烟雾调用（航向/校准/星结/骑乘/小地图特殊奇波）
dummy_minimap = np.zeros((256, 256, 3), dtype=np.uint8)
estimate_heading(dummy_minimap)
assert SpecialKiboDetector()._ensure_templates(), "special_kibo.png 模板加载失败"
detect_minimap_special_kibo(dummy_minimap)
dummy_screen = np.zeros((720, 1280, 3), dtype=np.uint8)
calibrate_minimap(dummy_screen)
inspect_star_bond_button(dummy_screen)
inspect_mount_state(dummy_screen)

# 3. Pillow PNG / ICO / JPEG 插件读写（PngImagePlugin -> fractions -> decimal）
for rel, expected_fmt in (
    ("assets/special_kibo.png", "PNG"),
    ("assets/app.ico", "ICO"),
    ("assets/refresh_guide.jpg", "JPEG"),
):
    with Image.open(root / rel) as im:
        im.load()
        assert im.format == expected_fmt, (rel, im.format)

buf = io.BytesIO()
Image.new("RGBA", (16, 16), (10, 20, 30, 255)).save(buf, format="PNG")
assert buf.getvalue().startswith(b"\x89PNG\r\n\x1a\n")
"""
        proc = subprocess.run(
            [sys.executable, "-c", script, str(ROOT), __import__("json").dumps(excludes)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"spec excludes 模拟校验失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
