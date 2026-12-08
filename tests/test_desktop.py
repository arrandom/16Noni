import unittest

import numpy as np

from desktop import DesktopCapture

SR = 48000
N = 512


class FakeCapture(DesktopCapture):
    """The real ring buffer and clock servo, without Windows: the test pushes the audio."""

    def _run(self):
        pass


def frames(start, n):
    """Stereo frames whose values are their own frame numbers (L) and the negative (R)."""
    k = np.arange(start, start + n, dtype=np.float32)
    return np.stack([k, -k], 1)


class DesktopCaptureTest(unittest.TestCase):
    def setUp(self):
        self.c = FakeCapture(SR)
        self.cushion = int(DesktopCapture.TARGET * SR)

    def tearDown(self):
        self.c.close()

    def test_silence_until_the_cushion_is_full(self):
        self.c._push(frames(0, 100))
        out = self.c.read(N)
        self.assertEqual(out.shape, (N, 2))
        self.assertFalse(out.any())
        self.assertTrue(self.c._filling)

    def test_starts_one_cushion_behind_and_follows(self):
        self.c._push(frames(0, self.cushion + N))
        out = self.c.read(N)
        self.assertFalse(self.c._filling)
        np.testing.assert_allclose(out[:, 0], np.arange(N), atol=1e-3)
        np.testing.assert_allclose(out[:, 1], -out[:, 0])
        total = self.cushion + N
        for _ in range(20):                       # capture and playback at the same rate
            self.c._push(frames(total, N))
            total += N
            out = self.c.read(N)
        lag = total - out[-1, 0]
        self.assertAlmostEqual(lag, self.cushion, delta=20)
        self.assertTrue(np.all(np.diff(out[:, 0]) > 0.99))   # smooth: no jumps

    def test_runs_dry_then_refills(self):
        self.c._push(frames(0, self.cushion + N))
        self.c.read(N)
        for _ in range(int(self.cushion / N) + 2):
            self.c.read(N)
        self.assertEqual(self.c.underruns, 1)
        self.assertTrue(self.c._filling)
        self.assertFalse(self.c.read(N).any())

    def test_nobody_reading_keeps_the_latest_audio(self):
        size = self.c._size
        total = 0
        while total < 3 * size:
            self.c._push(frames(total, 4096))
            total += 4096
        self.assertLessEqual(self.c._w - self.c._r, size)
        self.c._filling = False
        out = self.c.read(N)
        self.assertGreater(out[0, 0], total - size)       # recent audio, not stale

    def test_wraps_around_the_ring(self):
        size = self.c._size
        start = size - 100                               # the next push crosses the end
        self.c._w = start
        self.c._r = float(start)
        self.c._push(frames(start, 300))
        np.testing.assert_array_equal(self.c._ring[size - 100:, 0], np.arange(start, size))
        np.testing.assert_array_equal(self.c._ring[:200, 0], np.arange(size, size + 200))


if __name__ == "__main__":
    unittest.main()
