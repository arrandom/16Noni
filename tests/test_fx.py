import unittest
from types import SimpleNamespace

import numpy as np

import fx
from fx import FxSlot, Param

needs_pedalboard = unittest.skipIf(not fx.BUILTINS, "pedalboard not installed")


class ParamFmtTest(unittest.TestCase):
    def test_units(self):
        cases = [("Hz", 80, "80"), ("Hz", 12000, "12.0k"), ("dB", 3, "+3.0"), ("dB", -0.5, "-0.5"),
                 ("ms", 5, "5.0ms"), ("ms", 120, "120ms"), ("s", 0.35, "350ms"), ("%", 0.25, "25%"),
                 (":1", 4, "4.0:1"), ("bit", 8, "8 bit"), ("", 1.234, "1.23")]
        for unit, v, text in cases:
            with self.subTest(unit=unit, v=v):
                self.assertEqual(Param("X", "x", 0, 1, 0, unit).fmt(v), text)


class FxSlotTest(unittest.TestCase):
    def test_latency(self):
        s = FxSlot("vst3", "Lookahead", SimpleNamespace(reported_latency_samples=128))
        self.assertEqual(s.latency, 128)
        s.bypass = True
        self.assertEqual(s.latency, 0)
        s.bypass, s.eco_bypass = False, True
        self.assertFalse(s.active)
        self.assertEqual(s.latency, 0)

    def test_latency_not_reported(self):
        self.assertEqual(FxSlot("vst3", "A", SimpleNamespace()).latency, 0)
        self.assertEqual(FxSlot("vst3", "B", SimpleNamespace(reported_latency_samples=None)).latency, 0)

        class Weird:
            @property
            def reported_latency_samples(self):
                raise RuntimeError("no")
        self.assertEqual(FxSlot("vst3", "C", Weird()).latency, 0)

    def test_short_name(self):
        self.assertEqual(FxSlot("vst3", "Short", None).short, "Short")
        self.assertEqual(FxSlot("vst3", "A very long plug-in name", None).short, "A very lon…")

    def test_vst_state_that_cannot_be_read(self):
        d = FxSlot("vst3", "X", SimpleNamespace(), path="x.vst3").to_dict()
        self.assertEqual((d["kind"], d["path"], d["state"]), ("vst3", "x.vst3", None))

    def test_slot_from_dict(self):
        self.assertIsNone(fx.slot_from_dict(None, None))
        seen = []

        def loader(path, state):
            seen.append((path, state))
            return FxSlot("vst3", "V", SimpleNamespace(), path=path)
        s = fx.slot_from_dict(dict(kind="vst3", path="p.vst3", state="abc", bypass=True), loader)
        self.assertEqual(seen, [("p.vst3", "abc")])
        self.assertTrue(s.bypass)


@needs_pedalboard
class BuiltinTest(unittest.TestCase):
    def test_every_builtin_works(self):
        x = (0.3 * np.sin(np.linspace(0, 200, 2 * 1024))).astype(np.float32).reshape(2, 1024)
        for name in fx.BUILTINS:
            with self.subTest(name=name):
                s = fx.make_builtin(name)
                self.assertEqual(set(s.values), {p.label for p in s.params})
                for p in s.params:
                    self.assertEqual(s.values[p.label], p.default)
                    self.assertTrue(p.lo <= p.default <= p.hi)
                y = np.asarray(s.plugin.process(x, 48000, reset=False))
                self.assertEqual(y.shape, x.shape)
                self.assertTrue(np.isfinite(y).all())

    def test_values_reach_the_plugin_and_survive_a_roundtrip(self):
        s = fx.make_builtin("EQ", {"MID": 6.0, "MID FREQ": 2500.0})
        self.assertEqual(s.plugin[2].gain_db, 6.0)
        self.assertAlmostEqual(s.plugin[2].cutoff_frequency_hz, 2500.0)
        s.bypass = True
        again = fx.slot_from_dict(s.to_dict(), None)
        self.assertEqual(again.values, s.values)
        self.assertTrue(again.bypass)
        self.assertIsNot(again.plugin, s.plugin)

    def test_set_value(self):
        s = fx.make_builtin("Gain")
        s.set_value(0, -3.0)
        self.assertEqual(s.plugin.gain_db, -3.0)
        self.assertEqual(s.values["GAIN"], -3.0)


if __name__ == "__main__":
    unittest.main()
