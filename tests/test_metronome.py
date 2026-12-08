import unittest

import numpy as np

import metronome


class MetronomeTest(unittest.TestCase):
    def test_every_sound(self):
        for name in metronome.SOUNDS:
            with self.subTest(name=name):
                acc, nor = metronome.sounds(name, 48000)
                self.assertEqual(acc.dtype, np.float32)
                self.assertAlmostEqual(float(np.abs(acc).max()), 1.0, places=4)
                self.assertAlmostEqual(float(np.abs(nor).max()), 0.72, places=4)
                self.assertTrue(np.isfinite(acc).all() and np.isfinite(nor).all())
                self.assertFalse(np.array_equal(acc[:len(nor)], nor[:len(acc)]))

    def test_cached(self):
        a = metronome.sounds("Click", 44100)
        self.assertIs(metronome.sounds("Click", 44100), a)

    def test_unknown_name_is_a_beep(self):
        b = metronome.sounds("Beep", 48000)
        self.assertIs(metronome.sounds("Nonexistent", 48000), b)

    def test_length_follows_the_rate(self):
        self.assertEqual(len(metronome.sounds("Beep", 96000)[0]), 2 * len(metronome.sounds("Beep", 48000)[0]))


if __name__ == "__main__":
    unittest.main()
