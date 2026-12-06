from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from bsm.mapdata import MapData
from bsm.render import METERS_PER_PIXEL, last_located_marker, scale_length, viewport_image


class RenderTests(unittest.TestCase):
    def test_last_located_marker_yellow_core_and_size(self):
        img = last_located_marker(48)
        self.assertEqual(img.size, (48, 48))
        self.assertEqual(img.mode, "RGBA")
        r, g, b, a = img.getpixel((24, 24))
        self.assertEqual(a, 255)
        self.assertGreater(r, 230)
        self.assertGreater(g, 190)
        self.assertLess(b, 60)
        self.assertEqual(img.getpixel((0, 0))[3], 0)
        self.assertEqual(last_located_marker(72).size, (72, 72))

    def test_native_zoom_threshold(self):
        native = Mock(side_effect=lambda x1, y1, x2, y2: np.zeros((y2-y1, x2-x1, 3), np.uint8))
        data = SimpleNamespace(display={2: np.zeros((96, 96, 3), np.uint8)}, original_crop=native)
        viewport_image(data, (128, 128), .749, 32, 32)
        native.assert_not_called()
        image, x, y = viewport_image(data, (128, 128), 2, 32, 32)
        native.assert_called_once_with(120, 120, 136, 136)
        self.assertEqual((image.size, x, y), ((32, 32), 0, 0))

    def test_crop_joins_tiles_and_uses_d2_for_missing_tile(self):
        data = MapData.__new__(MapData)
        data.tile_pack = Path("tiles.zip")
        data.display = {2: np.full((128, 256, 3), 20, np.uint8)}
        native = np.full((256, 256, 3), 70, np.uint8)
        with patch.object(Path, "is_file", return_value=True), \
             patch("bsm.mapdata.read_packed_tile", side_effect=(native, None)) as tile:
            crop = data.original_crop(254, 14, 259, 19)
        self.assertEqual(tile.call_args_list[0].args[1:], (-16, -16))
        self.assertEqual(tile.call_args_list[1].args[1:], (-15, -16))
        self.assertEqual(crop.shape, (5, 5, 3))
        self.assertTrue(np.all(crop[:, :2] == 70))
        self.assertTrue(np.all(crop[:, 2:] == 20))

    def test_round_meter_scale(self):
        self.assertEqual(scale_length(.5/METERS_PER_PIXEL["fls"]), 50)
        self.assertEqual(scale_length(2/METERS_PER_PIXEL["fls"]), 10)

    def test_composite_sweep_bgr_roi_lut_matches_reference(self):
        import cv2
        from bsm.render import composite_sweep_bgr

        mask = np.zeros((2048, 2048), dtype=np.uint8)
        cv2.circle(mask, (1040, 1020), 60, 255, -1)
        base = np.full((240, 320, 3), (75, 125, 95), dtype=np.uint8)
        out = composite_sweep_bgr(base.copy(), mask, 3200, 3400, 4800, 4600, "dark")
        # 扫图圆心位于视口中心附近，应被绿色半透明覆盖且边界外像素保持原值
        self.assertFalse(np.array_equal(out[120, 190], base[120, 190]))
        np.testing.assert_array_equal(out[0, 0], base[0, 0])

        # 扫图掩膜完全在视口外时应零改动快速返回
        untouched = composite_sweep_bgr(base.copy(), mask, 0, 0, 1200, 900, "light", highlight_mask=True)
        np.testing.assert_array_equal(untouched, base)
