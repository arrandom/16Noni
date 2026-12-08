import math
import unittest

import numpy as np

import tape
from tape import BuiltinTape, TrackVariation, WowFlutter, hiss_level
from tests.util import N, SR, sine


def reference_offsets(wf, n, sr, wow, flutter, damage):
    """The straightforward version (every component, every sample) the fast one must match."""
    rng = wf.rng
    dt = n / sr
    sq = math.sqrt(dt)
    wf.drift += -wf.drift * dt / 3.0 + rng.normal() * sq * 0.45
    wf.var += (1.0 - wf.var) * dt / 1.2 + rng.normal() * sq * (0.25 + 0.6 * damage)
    wf.var = min(1.8, max(0.25, wf.var))
    wdep = 0.012 * wow ** 1.5 + 0.004 * damage
    fdep = 0.006 * flutter ** 1.2 + 0.002 * damage
    freqs = np.array([0.55 * (1 + 0.3 * math.tanh(wf.drift)), 0.13, 1.9, 9.0, 18.0, 27.0]) * wf.rate_mul
    devs = np.array([wdep * wf.var, wdep * 0.45, wdep * 0.12, fdep, fdep * 0.45, fdep * 0.25])
    amps = devs * sr / (2 * math.pi * freqs)
    t = np.arange(n) / sr
    out = np.zeros(n)
    for i in range(6):
        a = np.linspace(wf.amp[i], amps[i], n, endpoint=False)
        out += a * np.sin(wf.ph[i] + 2 * math.pi * freqs[i] * t)
        wf.ph[i] = (wf.ph[i] + 2 * math.pi * freqs[i] * dt) % (2 * math.pi)
    wf.amp = amps
    return out


class WowFlutterTest(unittest.TestCase):
    def pair(self, seed=3, rates=None):
        return (WowFlutter(np.random.default_rng(seed), rates),
                WowFlutter(np.random.default_rng(seed), rates))

    def test_matches_the_per_sample_reference(self):
        fast, ref = self.pair(rates=TrackVariation(2).rates)
        settings = [(0.15, 0.15, 0.0)] * 20 + [(0.8, 0.6, 0.5)] * 20 + [(0.0, 0.0, 0.0)] * 5
        for wow, fl, dmg in settings:
            a = fast.offsets(N, SR, wow, fl, dmg)
            b = reference_offsets(ref, N, SR, wow, fl, dmg)
            self.assertLess(np.abs(a - b).max(), 1e-3)   # in samples: far below audibility
        np.testing.assert_allclose(fast.ph, ref.ph)

    def test_zero_depth_is_exactly_zero(self):
        wf = WowFlutter(np.random.default_rng(1))
        out = wf.offsets(N, SR, 0.0, 0.0, 0.0)
        self.assertEqual(out.shape, (N,))
        self.assertFalse(out.any())

    def test_glides_to_zero_then_stops(self):
        wf = WowFlutter(np.random.default_rng(1))
        for _ in range(5):
            wf.offsets(N, SR, 0.5, 0.5, 0.0)
        glide = wf.offsets(N, SR, 0.0, 0.0, 0.0)
        self.assertTrue(glide.any())                      # no jump: the depth fades out
        self.assertFalse(wf.offsets(N, SR, 0.0, 0.0, 0.0).any())

    def test_continuous_across_blocks(self):
        wf = WowFlutter(np.random.default_rng(5))
        blocks = [wf.offsets(N, SR, 0.6, 0.6, 0.2) for _ in range(40)]
        x = np.concatenate(blocks)
        steps = np.abs(np.diff(x))
        seams = steps[N - 1::N]
        self.assertLess(seams.max(), steps.max() * 1.5)   # no step at the block edges

    def test_more_wow_means_more_deviation(self):
        lo = WowFlutter(np.random.default_rng(7))
        hi = WowFlutter(np.random.default_rng(7))
        a = np.concatenate([lo.offsets(N, SR, 0.1, 0.0, 0.0) for _ in range(200)])
        b = np.concatenate([hi.offsets(N, SR, 0.9, 0.0, 0.0) for _ in range(200)])
        self.assertGreater(np.abs(b).max(), 5 * np.abs(a).max())

    def test_block_size_changes_reuse_the_right_grid(self):
        wf = WowFlutter(np.random.default_rng(2))
        for n in (512, 100, 1, 4096, 513):
            self.assertEqual(wf.offsets(n, SR, 0.3, 0.3, 0.0).shape, (n,))


class HissLevelTest(unittest.TestCase):
    def db(self, hiss, age=0.0):
        return 20 * math.log10(hiss_level(hiss, age))

    def test_documented_levels(self):
        self.assertEqual(hiss_level(0.0, 0.5), 0.0)
        self.assertAlmostEqual(self.db(0.02), -90, delta=0.5)
        self.assertAlmostEqual(self.db(0.25), -65, delta=0.5)
        self.assertAlmostEqual(self.db(1.0), -30, delta=0.5)

    def test_age_adds_hiss(self):
        self.assertAlmostEqual(self.db(0.5, 1.0) - self.db(0.5, 0.0), 4.0)


@unittest.skipIf(tape.pb is None, "pedalboard not installed")
class BuiltinTapeTest(unittest.TestCase):
    def tp(self, seed=0):
        return BuiltinTape(np.random.default_rng(seed))

    def test_off_settings_pass_through(self):
        t = self.tp()
        x = sine(1000, N)[None, :]
        self.assertIs(t.saturate(x, SR, 0.0), x)
        self.assertIs(t.add_hiss(x, SR, 0.0, 0.0), x)
        self.assertIs(t.age_loss(x, SR, 0.0), x)
        self.assertIs(t.damage(x, SR, 0.0), x)

    def test_saturation_shape_type_and_harmonics(self):
        t = self.tp()
        x = np.tile(sine(1000, SR // 10, amp=0.9), (2, 1))
        y = t.saturate(x, SR, 1.0)
        self.assertEqual(y.shape, x.shape)
        self.assertEqual(y.dtype, np.float32)
        self.assertTrue(np.isfinite(y).all())
        spec = np.abs(np.fft.rfft(y[0, 2400:]))
        f = np.fft.rfftfreq(len(y[0, 2400:]), 1 / SR)
        h1 = spec[np.argmin(abs(f - 1000))]
        h3 = spec[np.argmin(abs(f - 3000))]
        self.assertGreater(h3 / h1, 0.01)            # driven hard: clear odd harmonics

    def test_new_settings_take_effect(self):
        fresh, reused = self.tp(), self.tp()
        x = sine(440, N)[None, :]
        reused.saturate(np.zeros_like(x), SR, 0.2)   # leaves the filters at rest
        np.testing.assert_allclose(reused.saturate(x, SR, 0.8), fresh.saturate(x, SR, 0.8), atol=1e-6)

    def test_age_dulls_the_top(self):
        t = self.tp()
        noise = np.random.default_rng(1).standard_normal((1, SR)).astype(np.float32) * 0.1
        y = t.age_loss(noise, SR, 1.0)
        f = np.fft.rfftfreq(SR, 1 / SR)
        top = f > 8000
        e_in = (np.abs(np.fft.rfft(noise[0])) ** 2)[top].sum()
        e_out = (np.abs(np.fft.rfft(y[0])) ** 2)[top].sum()
        self.assertLess(e_out, e_in * 0.1)

    def test_hiss_level_is_in_the_right_range(self):
        t = self.tp()
        x = np.zeros((1, SR), np.float32)
        y = t.add_hiss(x, SR, 0.5, 0.0)
        rms_db = 20 * math.log10(float(np.sqrt(np.mean(y ** 2))))
        self.assertAlmostEqual(rms_db, 20 * math.log10(hiss_level(0.5, 0.0)), delta=6.0)

    def test_damage_only_lowers_the_level(self):
        t = self.tp(seed=4)
        x = np.full((1, N), 0.5, np.float32)
        outs = [t.damage(x, SR, 1.0) for _ in range(2000)]   # ~21 s of worn tape
        y = np.concatenate([o[0] for o in outs])
        self.assertTrue(np.isfinite(y).all())
        self.assertLessEqual(y.max(), 0.5 + 1e-6)
        self.assertLess(y.min(), 0.5 * 10 ** (-3 / 20))       # some dropouts happened

    def test_damage_off_resets_the_wander(self):
        t = self.tp()
        x = np.full((1, N), 0.5, np.float32)
        for _ in range(50):
            t.damage(x, SR, 1.0)
        t.damage(x, SR, 0.0)
        self.assertEqual(t.am_db, 0.0)

    def test_same_seed_same_result(self):
        x = np.random.default_rng(3).standard_normal((2, N)).astype(np.float32) * 0.2

        def chain(t):
            y = t.saturate(x, SR, 0.4)
            y = t.add_hiss(y, SR, 0.3, 0.2)
            y = t.age_loss(y, SR, 0.3)
            return t.damage(y, SR, 0.3)
        np.testing.assert_array_equal(chain(self.tp(9)), chain(self.tp(9)))


class TrackVariationTest(unittest.TestCase):
    def test_each_track_is_2_to_10_percent_off(self):
        for idx in range(16):
            v = TrackVariation(idx)
            for name in ("sat", "age", "damage", "hiss", "wow", "flutter"):
                d = abs(getattr(v, name) - 1.0)
                self.assertTrue(0.02 <= d <= 0.10, (idx, name, d))
            self.assertTrue(np.all((np.abs(v.rates - 1) >= 0.02) & (np.abs(v.rates - 1) <= 0.10)))
            self.assertLessEqual(abs(v.bias), 0.06 * 0.10 + 1e-12)

    def test_fixed_per_track_and_different_between_tracks(self):
        self.assertEqual(TrackVariation(3).sat, TrackVariation(3).sat)
        self.assertNotEqual(TrackVariation(3).sat, TrackVariation(4).sat)
        self.assertEqual(len({TrackVariation(i).seed for i in range(16)}), 16)


if __name__ == "__main__":
    unittest.main()
