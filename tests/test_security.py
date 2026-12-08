"""Files from someone else (sessions, presets) must not run code or reach outside their folder."""
import json
import os
import unittest
from unittest import mock

import numpy as np

import plugintrust
import session
import wavio
from engine import Engine
from plugintrust import PluginTrust, guarded, is_network
from tests.util import SR, TempDirCase

F32 = np.float32


class PluginTrustTest(TempDirCase):
    def setUp(self):
        super().setUp()
        self.vst = self.path("VST3")
        os.makedirs(os.path.join(self.vst, "Vendor"))
        self.trust = PluginTrust([self.vst])

    def test_network_paths(self):
        for p in (r"\\evil\share\x.vst3", "//evil/share/x.vst3", r"\\?\UNC\evil\s\x.vst3", r"\\.\pipe\x"):
            self.assertTrue(is_network(p), p)
        self.assertFalse(is_network(r"C:\VST3\x.vst3"))

    def test_inside_the_plugin_folders(self):
        self.assertTrue(self.trust.trusted(os.path.join(self.vst, "Vendor", "Comp.vst3")))
        self.assertTrue(self.trust.trusted(os.path.join(self.vst, "Comp.vst3", "Contents", "x.vst3")))

    def test_outside(self):
        for p in (self.path("Downloads", "evil.vst3"), os.path.join(self.vst + "2", "x.vst3"),
                  os.path.join(self.vst, "..", "evil.vst3"), r"\\evil\share\x.vst3", "", None, 3, "a\0b"):
            self.assertFalse(self.trust.trusted(p), p)

    def test_network_paths_are_never_resolved(self):
        """Resolving \\\\server\\… makes Windows connect and offer the user's sign-in."""
        with mock.patch.object(plugintrust.os.path, "realpath", side_effect=AssertionError("touched")):
            self.assertFalse(PluginTrust([]).trusted(r"\\evil\share\x.vst3"))

    def test_a_network_share_cannot_be_a_root(self):
        self.assertFalse(PluginTrust([r"\\evil\share"]).trusted(r"\\evil\share\x.vst3"))

    def test_approval(self):
        p = self.path("Downloads", "mine.vst3")
        self.assertEqual(self.trust.untrusted([p, p]), [p])
        self.trust.approve([p])
        self.assertTrue(self.trust.trusted(p))
        again = PluginTrust([self.vst], self.trust.to_config())   # remembered in the config
        self.assertTrue(again.trusted(p))
        self.trust.approve([r"\\nas\plugins\x.vst3"])
        self.assertTrue(self.trust.trusted(r"\\nas\plugins\x.vst3"))

    def test_guarded_loader(self):
        calls = []
        load = guarded(lambda p, s: calls.append(p) or "slot", self.trust)
        ok = os.path.join(self.vst, "Vendor", "Comp.vst3")
        self.assertEqual(load(ok, None), "slot")
        with self.assertRaises(PermissionError):
            load(self.path("evil.vst3"), None)
        self.assertEqual(calls, [ok])                        # the refused one never reached the loader


class HostileSessionTest(TempDirCase):
    def load(self, doc, **kw):
        p = self.path("s.16n")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        e = Engine()
        e.sr = SR
        return e, e.load_session(p, **kw)

    def test_plugin_paths_are_listed(self):
        doc = dict(tracks=[dict(fx=[dict(kind="vst3", path="a.vst3"), dict(kind="builtin", name="EQ"), None],
                                pre=[dict(kind="vst3", path="b.vst3")],
                                instrument=dict(kind="instrument", path="c.vst3")),
                           "junk", dict(fx="junk")],
                   master_fx=[dict(kind="vst3", path=r"\\evil\d.vst3")])
        self.assertEqual(set(session.plugin_paths(doc)), {"a.vst3", "b.vst3", "c.vst3", r"\\evil\d.vst3"})

    def test_refused_plugins_become_warnings(self):
        trust = PluginTrust([self.path("VST3")])
        loaded = []
        load = guarded(lambda p, s: loaded.append(p), trust)
        doc = dict(tracks=[dict(name="Vox", fx=[dict(kind="vst3", name="X", path=self.path("evil.vst3"))])])
        e, warnings = self.load(doc, vst_loader=load, inst_loader=load)
        self.assertEqual(loaded, [])
        self.assertIn("outside the plug-in folders", warnings[0])
        self.assertIsNone(e.tracks[0].fx[0])

    def test_audio_must_stay_in_the_session_folder(self):
        outside = self.path("secret.wav")
        wavio.write_wav(outside, np.ones(10, F32) * 0.5, SR, bits=32)
        os.makedirs(self.path("Tracks"))
        wavio.write_wav(self.path("Tracks", "01 ok.wav"), np.ones(10, F32) * 0.25, SR, bits=32)
        sub = self.path("sub")
        os.makedirs(sub)
        bad = ["../secret.wav", outside, r"\\evil\share\x.wav", "//evil/share/x.wav", "C:secret.wav",
               "Tracks/../../secret.wav", ""]
        doc = dict(tracks=[dict(name=f"T{i}", file=f) for i, f in enumerate(bad)] +
                   [dict(name="ok", file="Tracks/01 ok.wav")])
        p = os.path.join(sub, "s.16n")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        os.replace(self.path("Tracks"), os.path.join(sub, "Tracks"))
        e = Engine()
        e.sr = SR
        warnings = e.load_session(p)
        for i in range(len(bad) - 1):                      # "" means no file at all
            self.assertEqual(e.tracks[i].tape.length, 0, bad[i])
        self.assertEqual(len([w for w in warnings if "not inside the session folder" in w]), len(bad) - 1)
        self.assertEqual(e.tracks[len(bad)].tape.length, 10)

    def test_unc_audio_path_is_never_opened(self):
        with mock.patch.object(session.wavio, "read_wav", side_effect=AssertionError("opened")):
            _e, warnings = self.load(dict(tracks=[dict(name="T", file=r"\\evil\share\x.wav")]))
        self.assertIn("not inside the session folder", warnings[0])

    def test_values_are_kept_in_range(self):
        doc = dict(tracks=[dict(name="x" * 500, fader_db=1e9, pan="left", source="rm -rf",
                                inputs=[-5, 10 ** 9, 3]),
                           dict(fader_db=float("nan"), pan=-7, inputs="0")],
                   tape=dict(sat=float("inf"), wow=-1, speed=99, damage="x", bogus=1),
                   bpm=0, metro_db=1000, monitor="evil", metro_sound=["x"], loc_a=-5, loc_b=1e12)
        e, _w = self.load(doc)
        t0, t1 = e.tracks[0], e.tracks[1]
        self.assertEqual(len(t0.name), 64)
        self.assertEqual((t0.fader_db, t0.pan, t0.source, t0.inputs), (6.0, 0.0, "audio", (0, 63)))
        self.assertEqual((t1.fader_db, t1.pan, t1.inputs), (0.0, -1.0, (0,)))
        self.assertEqual((e.sat, e.wow, e.speed, e.damage), (Engine.TAPE_DEFAULTS["sat"], 0.0, 1.5,
                                                             Engine.TAPE_DEFAULTS["damage"]))
        self.assertEqual((e.bpm, e.metro_db, e.monitor), (30.0, 6.0, "auto"))
        self.assertIsInstance(e.metro_sound, str)
        self.assertEqual((e.loc_a, e.loc_b), (0.0, 3600.0))
        out = e.process(np.zeros((512, 2), F32), 512)     # and the engine still runs
        self.assertTrue(np.isfinite(out).all())

    def test_not_a_session(self):
        p = self.path("x.16n")
        with open(p, "w", encoding="utf-8") as f:
            json.dump([1, 2, 3], f)
        with self.assertRaises(ValueError):
            Engine().load_session(p)


if __name__ == "__main__":
    unittest.main()
