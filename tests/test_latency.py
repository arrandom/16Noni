import unittest

import numpy as np

from latency import LoopbackMeasure
from tests.util import N, SR, quiet_engine

F32 = np.float32


def loopback(step, delay, in_ch=0, nin=2, gain=0.3, noise=1e-4, seed=0, max_blocks=1000):
    """Feeds a measurement through a simulated cable: what was played comes back on input
    in_ch `delay` samples later. step(inp) -> the block that was played."""
    rng = np.random.default_rng(seed)
    played = np.zeros(0, F32)
    for b in range(max_blocks):
        t = b * N + np.arange(N) - delay
        back = np.where(t >= 0, played[np.clip(t, 0, max(0, len(played) - 1))] if len(played) else 0, 0)
        inp = (rng.standard_normal((N, nin)) * noise).astype(F32)
        inp[:, in_ch] += gain * back.astype(F32)
        out = step(inp)
        if out is None:
            return
        played = np.concatenate([played, out[:, 0]])


class LoopbackMeasureTest(unittest.TestCase):
    def measure(self, delay, **kw):
        m = LoopbackMeasure(SR, kw.get("in_ch", 0), kw.get("nin", 2))

        def step(inp):
            if m.done:
                return None
            return m.block(inp, N)
        loopback(step, delay, **kw)
        return m

    def test_finds_the_round_trip(self):
        for delay in (600, 1237, 4800):
            with self.subTest(delay=delay):
                lag, quality = self.measure(delay).result()
                self.assertEqual(lag, delay)
                self.assertGreater(quality, 20)

    def test_other_input(self):
        lag, _ = self.measure(900, in_ch=1).result()
        self.assertEqual(lag, 900)

    def test_nothing_came_back(self):
        m = self.measure(900, gain=0.0)
        with self.assertRaises(RuntimeError):
            m.result()

    def test_input_number_wraps(self):
        self.assertEqual(LoopbackMeasure(SR, 5, 2).in_ch, 1)
        self.assertEqual(LoopbackMeasure(SR, 3, 0).in_ch, 0)

    def test_plays_on_both_outputs(self):
        m = LoopbackMeasure(SR, 0, 2)
        out = np.concatenate([m.block(None, N) for _ in range(int(0.3 * SR / N))])
        self.assertTrue(out[:, 0].any())
        np.testing.assert_array_equal(out[:, 0], out[:, 1])


class EngineMeasureTest(unittest.TestCase):
    def test_through_the_engine(self):
        e = quiet_engine()
        e.tracks[0].tape.write(0, np.ones(SR, F32))   # the tape stays silent while measuring
        e.play()
        e.start_measure(1)
        self.assertEqual(e.state, "stop")
        self.assertIsNone(e.measure_result())
        result = []

        def step(inp):
            r = e.measure_result()
            if r is not None:
                result.append(r)
                return None
            return e.process(inp, N)
        loopback(step, 1500, in_ch=1)
        self.assertEqual(result[0][0], 1500)
        self.assertIsNone(e.measure_result())         # read once


if __name__ == "__main__":
    unittest.main()
