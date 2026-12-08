import unittest

import numpy as np

from tapestore import CHUNK, Lane, TapeTrack


class LaneTest(unittest.TestCase):
    def test_empty_reads_silence(self):
        lane = Lane()
        out = lane.read(100, 64)
        self.assertEqual(out.dtype, np.float32)
        self.assertEqual(out.shape, (64,))
        self.assertFalse(out.any())
        self.assertEqual(lane.length, 0)

    def test_roundtrip_across_chunk_boundary(self):
        lane = Lane()
        data = np.arange(1, 301, dtype=np.float32)
        lane.write(CHUNK - 100, data)
        np.testing.assert_array_equal(lane.read(CHUNK - 100, 300), data)
        self.assertEqual(lane.length, CHUNK + 200)
        self.assertEqual(sorted(lane.chunks), [0, 1])

    def test_only_used_chunks_are_allocated(self):
        lane = Lane()
        lane.write(5 * CHUNK + 10, np.ones(10, np.float32))
        self.assertEqual(list(lane.chunks), [5])
        self.assertFalse(lane.read(0, 100).any())

    def test_negative_start_drops_what_falls_before_zero(self):
        lane = Lane()
        lane.write(-3, np.array([1, 2, 3, 4, 5], np.float32))
        np.testing.assert_array_equal(lane.read(0, 3), [4, 5, 0])
        self.assertEqual(lane.length, 2)

    def test_read_before_zero_and_past_the_end_is_silence(self):
        lane = Lane()
        lane.write(0, np.array([1, 2, 3], np.float32))
        np.testing.assert_array_equal(lane.read(-2, 7), [0, 0, 1, 2, 3, 0, 0])

    def test_overwrite_keeps_the_rest(self):
        lane = Lane()
        lane.write(0, np.ones(10, np.float32))
        lane.write(3, np.zeros(2, np.float32))
        np.testing.assert_array_equal(lane.to_array(), [1, 1, 1, 0, 0, 1, 1, 1, 1, 1])

    def test_read_interp_is_linear(self):
        lane = Lane()
        lane.write(0, np.arange(10, dtype=np.float32))
        out = lane.read_interp(np.array([0.0, 1.5, 2.25, 8.75]))
        np.testing.assert_allclose(out, [0.0, 1.5, 2.25, 8.75], atol=1e-6)

    def test_read_interp_any_order(self):
        lane = Lane()
        lane.write(0, np.arange(10, dtype=np.float32))
        out = lane.read_interp(np.array([6.5, 2.0, 4.5]))  # rewinding wow can go backwards
        np.testing.assert_allclose(out, [6.5, 2.0, 4.5], atol=1e-6)

    def test_copy_is_independent(self):
        lane = Lane()
        lane.write(0, np.ones(4, np.float32))
        c = lane.copy()
        lane.write(0, np.zeros(4, np.float32))
        np.testing.assert_array_equal(c.to_array(), [1, 1, 1, 1])

    def test_clear(self):
        lane = Lane()
        lane.write(0, np.ones(4, np.float32))
        lane.clear()
        self.assertEqual(lane.length, 0)
        self.assertEqual(lane.chunks, {})


class TapeTrackTest(unittest.TestCase):
    def test_mono(self):
        t = TapeTrack()
        t.write(0, np.array([0.1, 0.2], np.float32))
        self.assertFalse(t.stereo)
        self.assertEqual(t.read(0, 2).shape, (2,))
        self.assertEqual(t.to_array().shape, (2,))

    def test_identical_channels_stay_mono(self):
        t = TapeTrack()
        x = np.array([0.1, 0.2, 0.3], np.float32)
        t.write(0, np.stack([x, x]))
        self.assertFalse(t.stereo)
        np.testing.assert_array_equal(t.read(0, 3), x)

    def test_stereo_write_keeps_old_mono_content_centred(self):
        t = TapeTrack()
        t.write(0, np.full(4, 0.5, np.float32))
        t.write(2, np.array([[1, 1], [-1, -1]], np.float32))
        self.assertTrue(t.stereo)
        np.testing.assert_array_equal(t.read(0, 4), [[0.5, 0.5, 1, 1], [0.5, 0.5, -1, -1]])
        self.assertEqual(t.to_array().shape, (4, 2))

    def test_mono_write_on_stereo_track_goes_to_both_sides(self):
        t = TapeTrack()
        t.write(0, np.array([[1, 1], [-1, -1]], np.float32))
        t.write(0, np.array([0.25], np.float32))
        np.testing.assert_array_equal(t.read(0, 2), [[0.25, 1], [0.25, -1]])

    def test_read_interp_shapes(self):
        t = TapeTrack()
        t.write(0, np.arange(8, dtype=np.float32))
        self.assertEqual(t.read_interp(np.array([0.5, 1.5])).shape, (2,))
        t.write(0, np.stack([np.zeros(8, np.float32), np.ones(8, np.float32)]))
        self.assertEqual(t.read_interp(np.array([0.5, 1.5])).shape, (2, 2))

    def test_clear_makes_it_mono_again(self):
        t = TapeTrack()
        t.write(0, np.array([[1, 1], [-1, -1]], np.float32))
        t.clear()
        self.assertFalse(t.stereo)
        self.assertEqual(t.length, 0)


if __name__ == "__main__":
    unittest.main()
