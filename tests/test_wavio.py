import struct
import unittest

import numpy as np

import wavio
from tests.util import TempDirCase


def wav_bytes(tag, ch, sr, bits, data, extra_chunks=b"", extensible=False):
    """A WAV file built by hand, to test formats 16Nøni never writes itself."""
    align = ch * bits // 8
    if extensible:
        fmt = struct.pack("<HHIIHH", 0xFFFE, ch, sr, sr * align, align, bits)
        fmt += struct.pack("<HHI", 22, bits, 0) + struct.pack("<H", tag) + b"\x00" * 14
    else:
        fmt = struct.pack("<HHIIHH", tag, ch, sr, sr * align, align, bits)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + extra_chunks
    body += b"data" + struct.pack("<I", len(data)) + data
    return b"RIFF" + struct.pack("<I", len(body)) + body


class WavTest(TempDirCase):
    def roundtrip(self, x, bits, tol):
        p = self.path("t.wav")
        wavio.write_wav(p, x, 44100, bits=bits)
        y, sr = wavio.read_wav(p)
        self.assertEqual(sr, 44100)
        self.assertEqual(y.dtype, np.float32)
        np.testing.assert_allclose(y.reshape(x.shape), x, atol=tol)

    def test_roundtrip_all_depths(self):
        rng = np.random.default_rng(0)
        mono = rng.uniform(-0.9, 0.9, 1001).astype(np.float32)   # odd length: odd data chunk
        stereo = rng.uniform(-0.9, 0.9, (500, 2)).astype(np.float32)
        for bits, tol in ((16, 0.5 / 32768 + 1e-7), (24, 0.5 / 8388608 + 1e-7), (32, 0)):
            with self.subTest(bits=bits):
                self.roundtrip(mono, bits, tol)
                self.roundtrip(stereo, bits, tol)

    def test_mono_comes_back_as_one_column(self):
        p = self.path("m.wav")
        wavio.write_wav(p, np.zeros(10), 48000)
        y, _ = wavio.read_wav(p)
        self.assertEqual(y.shape, (10, 1))

    def test_clipping(self):
        p = self.path("c.wav")
        wavio.write_wav(p, np.array([2.0, -3.0, 0.5]), 48000, bits=24)
        y, _ = wavio.read_wav(p)
        np.testing.assert_allclose(y[:, 0], [1.0, -1.0, 0.5], atol=1e-6)

    def test_full_scale_pcm(self):
        p = self.path("f.wav")
        wavio.write_wav(p, np.array([1.0, -1.0, 0.0]), 48000, bits=16)
        with open(p, "rb") as f:
            raw = f.read()[44:]
        np.testing.assert_array_equal(np.frombuffer(raw, "<i2"), [32767, -32768, 0])

    def test_bad_bit_depth(self):
        with self.assertRaises(ValueError):
            wavio.write_wav(self.path("x.wav"), np.zeros(4), 48000, bits=12)

    def test_not_a_wav(self):
        p = self.path("x.wav")
        with open(p, "wb") as f:
            f.write(b"hello, not a wave file at all")
        with self.assertRaises(ValueError):
            wavio.read_wav(p)

    def read_bytes(self, raw):
        p = self.path("h.wav")
        with open(p, "wb") as f:
            f.write(raw)
        return wavio.read_wav(p)

    def test_8bit_pcm(self):
        y, sr = self.read_bytes(wav_bytes(1, 1, 8000, 8, bytes([0, 128, 255])))
        self.assertEqual(sr, 8000)
        np.testing.assert_allclose(y[:, 0], [-1.0, 0.0, 127 / 128])

    def test_64bit_float(self):
        y, _ = self.read_bytes(wav_bytes(3, 1, 48000, 64, np.array([0.25, -0.5], "<f8").tobytes()))
        np.testing.assert_allclose(y[:, 0], [0.25, -0.5])

    def test_extensible_format(self):
        data = np.array([0.5, -0.25, 0.125, 1.0], "<f4").tobytes()
        y, _ = self.read_bytes(wav_bytes(3, 2, 48000, 32, data, extensible=True))
        np.testing.assert_allclose(y, [[0.5, -0.25], [0.125, 1.0]])

    def test_skips_unknown_chunks_with_odd_size(self):
        extra = b"LIST" + struct.pack("<I", 3) + b"abc" + b"\x00"   # odd size + pad byte
        y, _ = self.read_bytes(wav_bytes(1, 1, 48000, 16, np.array([16384], "<i2").tobytes(), extra))
        np.testing.assert_allclose(y[:, 0], [0.5])

    def test_unsupported_format(self):
        with self.assertRaises(ValueError):
            self.read_bytes(wav_bytes(2, 1, 48000, 4, b"\x00\x00"))   # ADPCM
        with self.assertRaises(ValueError):
            self.read_bytes(wav_bytes(1, 1, 48000, 4, b"\x00\x00"))   # 4-bit PCM
        with self.assertRaises(ValueError):
            self.read_bytes(wav_bytes(3, 1, 48000, 16, b"\x00\x00"))  # 16-bit float


class ResampleTest(unittest.TestCase):
    def test_same_rate_is_a_float32_copy(self):
        x = np.array([1, 2, 3], np.float64)
        y = wavio.resample(x, 48000, 48000)
        self.assertEqual(y.dtype, np.float32)
        np.testing.assert_array_equal(y, x)

    def test_length_follows_the_rate(self):
        x = np.zeros(44100, np.float32)
        self.assertEqual(len(wavio.resample(x, 44100, 48000)), 48000)
        self.assertEqual(len(wavio.resample(x, 44100, 22050)), 22050)

    def test_a_ramp_stays_a_ramp(self):
        x = np.arange(100, dtype=np.float32)
        y = wavio.resample(x, 100, 200)
        np.testing.assert_allclose(y[:199], np.arange(199) / 2, atol=1e-5)

    def test_empty(self):
        self.assertEqual(len(wavio.resample(np.zeros(0), 44100, 48000)), 0)


if __name__ == "__main__":
    unittest.main()
