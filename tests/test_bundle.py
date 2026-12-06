import unittest

import cv2
import numpy as np

from bsm.qr import encode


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


if __name__ == "__main__":
    unittest.main()
