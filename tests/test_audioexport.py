import os
import unittest

import numpy as np

import audioexport
import wavio
from tests.util import TempDirCase

F32 = np.float32
try:
    from pedalboard.io import AudioFile
except ImportError:  # pragma: no cover
    AudioFile = None
needs_pedalboard = unittest.skipIf(AudioFile is None, "pedalboard not installed")


def read(path):
    with AudioFile(path) as f:
        return f.read(f.frames), f.samplerate, f.num_channels


class NamesTest(unittest.TestCase):
    def test_extension(self):
        self.assertEqual(audioexport.extension("a/Mix.FLAC"), ".flac")
        self.assertEqual(audioexport.extension("a/Mix.ogg"), ".wav")
        self.assertIsNone(audioexport.extension("a/Mix", None))

    def test_with_extension(self):
        self.assertEqual(audioexport.with_extension("Mix", ".mp3"), "Mix.mp3")
        self.assertEqual(audioexport.with_extension("Mix.wav", ".mp3"), "Mix.wav")   # typed: it wins
        self.assertEqual(audioexport.with_extension("Mix.v2", ".flac"), "Mix.v2.flac")

    def test_filetypes(self):
        self.assertEqual(audioexport.filetypes(".mp3")[0], ("MP3 320 kbps", "*.mp3"))
        self.assertEqual([e for _n, e in audioexport.filetypes(".flac", audioexport.STEM_FORMATS)],
                         ["*.flac", "*.wav"])

    def test_mp3_rate(self):
        self.assertEqual([audioexport.mp3_rate(r) for r in (44100, 48000, 88200, 96000, 192000, 22050)],
                         [44100, 48000, 44100, 48000, 48000, 22050])


class WriteTest(TempDirCase):
    def signal(self, n, sr=48000):
        t = np.arange(n) / sr
        return np.stack([0.5 * np.sin(2 * np.pi * 440 * t), 0.25 * np.sin(2 * np.pi * 220 * t)], 1).astype(F32)

    def test_wav_is_24_bit(self):
        x = self.signal(1000)
        audioexport.write(self.path("m.wav"), x, 48000)
        y, sr = wavio.read_wav(self.path("m.wav"))
        self.assertEqual(sr, 48000)
        np.testing.assert_allclose(y, x, atol=2 / 2 ** 23)

    @needs_pedalboard
    def test_flac_is_lossless_24_bit_and_clipped(self):
        x = self.signal(3 * audioexport.CHUNK + 77)          # more than one chunk
        x[10] = [1.7, -2.0]
        audioexport.write(self.path("m.flac"), x, 96000)
        y, sr, ch = read(self.path("m.flac"))
        self.assertEqual((sr, ch, y.shape[1]), (96000, 2, len(x)))
        np.testing.assert_allclose(y.T, np.clip(x, -1, 1), atol=2 / 2 ** 23)
        self.assertEqual(os.listdir(self.dir), ["m.flac"])    # no temporary file left

    @needs_pedalboard
    def test_mp3_mono_and_stereo(self):
        for x, ch in ((self.signal(48000), 2), (self.signal(48000)[:, 0], 1)):
            audioexport.write(self.path("m.mp3"), x, 48000)
            y, sr, got_ch = read(self.path("m.mp3"))
            self.assertEqual((sr, got_ch), (48000, ch))
            self.assertGreaterEqual(y.shape[1], 48000)       # plus the encoder delay
            rms = float(np.sqrt(np.mean(y[0] ** 2)))
            self.assertAlmostEqual(rms, 0.5 / np.sqrt(2), delta=0.03)

    @needs_pedalboard
    def test_mp3_of_a_96k_session_is_48k(self):
        audioexport.write(self.path("m.mp3"), self.signal(96000, 96000), 96000)
        y, sr, _ch = read(self.path("m.mp3"))
        self.assertEqual(sr, 48000)
        self.assertAlmostEqual(y.shape[1] / sr, 1.0, delta=0.06)   # still one second

    def test_unknown_format_is_refused(self):
        with self.assertRaises(ValueError):
            audioexport.write(self.path("m.ogg"), self.signal(100), 48000)


if __name__ == "__main__":
    unittest.main()
