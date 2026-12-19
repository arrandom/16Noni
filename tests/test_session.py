import json
import os
import unittest

import numpy as np

import fx
import session
from engine import Engine
from tests.util import SR, TempDirCase

F32 = np.float32
needs_pedalboard = unittest.skipIf(not fx.BUILTINS, "pedalboard not installed")


def engine_with_content():
    e = Engine()
    e.sr = SR
    rng = np.random.default_rng(0)
    e.tracks[0].name = "Kick"
    e.tracks[0].tape.write(0, rng.uniform(-0.5, 0.5, 3000).astype(F32))
    e.tracks[2].name = "Keys: L/R"                  # characters Windows won't take in a file name
    e.tracks[2].tape.write(100, rng.uniform(-0.5, 0.5, (2, 2000)).astype(F32))
    e.tracks[1].fader_db, e.tracks[1].pan, e.tracks[1].mute = -4.5, 0.25, True
    e.tracks[3].solo, e.tracks[3].inputs, e.tracks[3].source = True, (0, 1), "audio"
    e.sat, e.wow, e.hiss, e.bpm, e.metro, e.mono = 0.6, 0.3, 0.2, 97.0, True, True
    e.metro_sound, e.metro_db, e.monitor, e.tape_engine = "Cowbell", -14.0, "tape", "builtin_tracks"
    e.tape_bypass = True
    e.punch = True
    e.loop, e.loc_a, e.loc_b = True, 1.25, 3.5
    return e


class TrackFileNameTest(unittest.TestCase):
    def test_names(self):
        self.assertEqual(session.track_file_name(0, "Guitar"), "01 Guitar.wav")
        self.assertEqual(session.track_file_name(11, 'a/b\\c:d*e?f"g<h>i|j'), "12 abcdefghij.wav")
        self.assertEqual(session.track_file_name(4, " ?? "), "05 Track 5.wav")


class SaveLoadTest(TempDirCase):
    def test_roundtrip(self):
        e = engine_with_content()
        p = self.path("Song.16n")
        e.save_session(p)
        self.assertFalse(e.dirty)
        self.assertEqual(sorted(os.listdir(self.path("Tracks"))), ["01 Kick.wav", "03 Keys LR.wav"])

        f = Engine()
        f.sr = SR
        f.pos, f.undo = 5000.0, [("x",)]
        self.assertEqual(f.load_session(p), [])
        for a, b in zip(e.tracks, f.tracks):
            self.assertEqual((a.name, a.fader_db, a.pan, a.mute, a.solo, a.inputs, a.source),
                             (b.name, b.fader_db, b.pan, b.mute, b.solo, b.inputs, b.source))
            self.assertEqual(a.tape.stereo, b.tape.stereo)
            np.testing.assert_array_equal(a.tape.to_array(), b.tape.to_array())
        for k in ("sat", "wow", "hiss", "bpm", "metro", "mono", "metro_sound", "metro_db", "monitor",
                  "tape_engine", "tape_bypass", "loop", "punch", "loc_a", "loc_b"):
            self.assertEqual(getattr(f, k), getattr(e, k), k)
        self.assertEqual((f.pos, f.undo, f.dirty), (0.0, [], False))

    @needs_pedalboard
    def test_inserts_roundtrip(self):
        e = Engine()
        e.tracks[0].fx[1] = fx.make_builtin("Compressor", {"THRESHOLD": -30.0, "RATIO": 8.0})
        e.tracks[0].fx[1].bypass = True
        e.tracks[5].pre[0] = fx.make_builtin("EQ", {"MID": 4.5})
        e.master_fx[3] = fx.make_builtin("Limiter")
        p = self.path("s.16n")
        e.save_session(p)
        f = Engine()
        self.assertEqual(f.load_session(p), [])
        c = f.tracks[0].fx[1]
        self.assertEqual((c.name, c.bypass, c.values["THRESHOLD"], c.values["RATIO"]),
                         ("Compressor", True, -30.0, 8.0))
        self.assertEqual(f.tracks[5].pre[0].values["MID"], 4.5)
        self.assertEqual(f.master_fx[3].name, "Limiter")
        self.assertIsNone(f.tracks[0].fx[0])

    def test_files_left_over_from_a_renamed_or_cleared_track_are_removed(self):
        e = engine_with_content()
        p = self.path("s.16n")
        e.save_session(p)
        for name in ("notes.wav", "17 not ours.wav", "readme.txt"):
            open(self.path("Tracks", name), "w").close()
        e.tracks[0].name = "Bass drum"
        e.clear_track(2)
        e.save_session(p)
        self.assertEqual(sorted(os.listdir(self.path("Tracks"))),
                         ["01 Bass drum.wav", "17 not ours.wav", "notes.wav", "readme.txt"])

    def test_document(self):
        e = engine_with_content()
        p = self.path("s.16n")
        e.save_session(p)
        with open(p, encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual((doc["app"], doc["version"], doc["sr"]), ("16Noni", session.VERSION, SR))
        self.assertEqual(doc["tracks"][0]["file"], "Tracks/01 Kick.wav")
        self.assertIsNone(doc["tracks"][1]["file"])
        self.assertEqual(len(doc["tracks"]), 16)

    def test_a_plugin_that_fails_to_load_is_a_warning(self):
        doc = dict(tracks=[dict(name="Vox", fx=[dict(kind="vst3", name="X", path="missing.vst3"), None])],
                   master_fx=[dict(kind="vst3", name="Y", path="gone.vst3")])
        p = self.path("s.16n")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(doc, f)

        def loader(path, state):
            raise FileNotFoundError(path)
        e = Engine()
        warnings = e.load_session(p, vst_loader=loader)
        self.assertEqual(len(warnings), 2)
        self.assertIn("Vox, insert 1", warnings[0])
        self.assertIn("Master, insert 1", warnings[1])
        self.assertEqual(e.tracks[0].name, "Vox")
        self.assertIsNone(e.tracks[0].fx[0])

    def test_missing_audio_file_is_a_warning(self):
        doc = dict(tracks=[dict(name="Gtr", file="Tracks/01 Gtr.wav")])
        p = self.path("s.16n")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        warnings = Engine().load_session(p)
        self.assertEqual(len(warnings), 1)
        self.assertTrue(warnings[0].startswith("Gtr:"))

    def test_older_documents(self):
        doc = dict(tracks=[dict(name="Old", input_ch=3)], tape_engine="chow_tracks",
                   tape=dict(sat=0.5, bogus=1.0))
        e = Engine()
        session.apply_doc(e, doc, self.dir)
        self.assertEqual(e.tracks[0].inputs, (3,))             # version 1: one input number
        self.assertEqual(e.tape_engine, "builtin_tracks")      # CHOW per track -> built-in per track
        self.assertEqual(e.sat, 0.5)
        self.assertFalse(hasattr(e, "bogus"))
        session.apply_doc(e, dict(tape_engine="chow"), self.dir)
        self.assertEqual(e.tape_engine, "builtin")
        self.assertFalse(e.tape_bypass)                        # before the bypass existed: off
        session.apply_doc(e, dict(tape_bypass=True), self.dir)
        self.assertTrue(e.tape_bypass)
        e.reset()
        self.assertFalse(e.tape_bypass)                        # a new session starts with the tape on


class FrozenTrackTest(TempDirCase):
    @needs_pedalboard
    def test_frozen_track_round_trip_then_unfreeze(self):
        e = engine_with_content()
        e.tracks[0].fx[0] = fx.make_builtin("Reverb")
        e.tracks[0].fx[1] = fx.make_builtin("Chorus")
        e.tracks[0].fx[1].bypass = True
        e.tracks[0].pan = -0.5
        original = e.tracks[0].tape.to_array().copy()
        self.assertTrue(e.freeze_track(0))
        printed = e.tracks[0].tape.to_array().copy()
        p = self.path("Song.16n")
        e.save_session(p)
        self.assertEqual(sorted(os.listdir(self.path("Tracks"))),
                         ["01 Kick - original.wav", "01 Kick.wav", "03 Keys LR.wav"])

        f = Engine()
        f.sr = SR
        self.assertEqual(f.load_session(p), [])
        tr = f.tracks[0]
        self.assertIsNotNone(tr.frozen)
        self.assertEqual((tr.pan, tr.frozen["pan"]), (0.0, -0.5))
        np.testing.assert_array_equal(tr.tape.to_array(), printed)
        np.testing.assert_array_equal(tr.frozen["tape"].to_array(), original)
        self.assertEqual([s.bypass for s in tr.fx[:2]], [True, True])
        self.assertIsNone(f.tracks[2].frozen)

        self.assertTrue(f.unfreeze_track(0))
        self.assertEqual([s.bypass for s in tr.fx[:2]], [False, True])
        np.testing.assert_array_equal(tr.tape.to_array(), original)
        f.save_session(p)                     # the original's file goes once it is unfrozen
        self.assertEqual(sorted(os.listdir(self.path("Tracks"))), ["01 Kick.wav", "03 Keys LR.wav"])

    @needs_pedalboard
    def test_missing_original_keeps_the_printed_track(self):
        e = engine_with_content()
        e.tracks[0].fx[0] = fx.make_builtin("Reverb")
        e.freeze_track(0)
        p = self.path("Song.16n")
        e.save_session(p)
        os.remove(self.path("Tracks", "01 Kick - original.wav"))
        f = Engine()
        f.sr = SR
        warns = f.load_session(p)
        self.assertEqual(len(warns), 1)
        self.assertIsNone(f.tracks[0].frozen)
        self.assertGreater(f.tracks[0].tape.length, 0)

    def test_presets_do_not_carry_frozen_state(self):
        e = engine_with_content()
        e.tracks[0].frozen = dict(tape=e.tracks[0].tape, pan=0.0, bypass=[None] * fx.MAX_SLOTS)
        e.save_preset(self.path("p.16np"))
        with open(self.path("p.16np"), encoding="utf-8") as f:
            self.assertNotIn("frozen", json.load(f)["tracks"][0])


class PresetTest(TempDirCase):
    def test_preset_has_no_audio_and_no_locators(self):
        e = engine_with_content()
        p = self.path("p.16np")
        e.save_preset(p)
        with open(p, encoding="utf-8") as f:
            doc = json.load(f)
        self.assertTrue(doc["preset"])
        self.assertNotIn("file", doc["tracks"][0])
        for k in ("sr", "loop", "loc_a", "loc_b"):
            self.assertNotIn(k, doc)
        self.assertEqual(os.listdir(self.dir), ["p.16np"])

    def test_loading_a_preset_keeps_the_audio(self):
        src = engine_with_content()
        p = self.path("p.16np")
        src.save_preset(p)
        e = Engine()
        e.sr = SR
        audio = np.linspace(-0.5, 0.5, 1000).astype(F32)
        e.tracks[0].tape.write(0, audio)
        e.loop, e.loc_a, e.loc_b, e.pos = False, 0.5, 0.75, 777.0
        e.load_preset(p)
        np.testing.assert_array_equal(e.tracks[0].tape.to_array(), audio)
        self.assertEqual(e.tracks[0].name, "Kick")
        self.assertEqual((e.sat, e.bpm, e.metro_sound), (0.6, 97.0, "Cowbell"))
        self.assertEqual((e.loop, e.loc_a, e.loc_b, e.pos), (False, 0.5, 0.75, 777.0))
        self.assertTrue(e.dirty)


class WavToTapeTest(unittest.TestCase):
    def test_shapes(self):
        x = np.linspace(-1, 1, 100).astype(F32)
        self.assertEqual(session.wav_to_tape(x[:, None], SR, SR).shape, (100,))
        self.assertEqual(session.wav_to_tape(np.stack([x, x], 1), SR, SR).shape, (100,))  # dual mono
        self.assertEqual(session.wav_to_tape(np.stack([x, -x], 1), SR, SR).shape, (2, 100))
        self.assertEqual(session.wav_to_tape(np.stack([x, -x, x], 1), SR, SR).shape, (2, 100))

    def test_resampled(self):
        x = np.zeros((44100, 1), F32)
        self.assertEqual(len(session.wav_to_tape(x, 44100, 48000)), 48000)


class ImportTest(TempDirCase):
    def test_import_wav_at_a_position(self):
        import wavio
        p = self.path("in.wav")
        wavio.write_wav(p, np.full(100, 0.25, F32), SR, bits=32)
        e = Engine()
        e.sr = SR
        e.import_wav(4, p, 0.5)
        np.testing.assert_array_equal(e.tracks[4].tape.read(SR // 2, 100), np.full(100, 0.25, F32))
        self.assertEqual(e.tracks[4].tape.length, SR // 2 + 100)
        self.assertTrue(e.dirty)


if __name__ == "__main__":
    unittest.main()
