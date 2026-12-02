import unittest

import cv2
import numpy as np

from bsm.qr import encode


class QRTests(unittest.TestCase):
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
