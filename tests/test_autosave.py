import os
import time
import unittest
from unittest import mock

import numpy as np

import autosave
import wavio
from engine import Engine
from tapestore import TapeTrack
from tests.util import SR, TempDirCase

F32 = np.float32


def engine_with_audio():
    e = Engine()
    e.sr = SR
    e.tracks[0].name = "Kick"
    e.tracks[0].tape.write(0, np.linspace(-0.5, 0.5, 4000, dtype=F32))
    e.tracks[2].tape.write(100, np.stack([np.full(3000, 0.25, F32), np.full(3000, -0.25, F32)]))
    e.sat, e.bpm, e.tape_bypass = 0.7, 88.0, True
    e.loc_a, e.loc_b = 1.0, 2.0
    e.dirty = True
    return e


class VersionTest(unittest.TestCase):
    def test_every_change_gets_a_new_number_never_reused(self):
        t = TapeTrack()
        seen = {t.version}
        for change in (lambda: t.write(0, np.ones(10, F32)), t.make_stereo, t.clear):
            change()
            self.assertNotIn(t.version, seen)
            seen.add(t.version)
        self.assertNotIn(TapeTrack().version, seen)   # a new track (new session) never matches


class AutosaveTest(TempDirCase):
    def setUp(self):
        super().setUp()
        self.a = autosave.Autosaver(self.path("rec"))

    def save(self, e, origin=None):
        self.assertTrue(self.a.save(e, origin))
        self.a.wait()
        self.assertIsNone(self.a.error)

    def test_default_folder_is_next_to_the_config(self):
        self.assertEqual(autosave.default_folder(os.path.join("C:", "u", ".16noni.json")),
                         os.path.join("C:", "u", ".16noni_recovery"))

    def test_recovered_session_matches(self):
        e = engine_with_audio()
        self.save(e, origin="D:/Songs/Demo/Demo.16n")
        doc = self.a.found()
        self.assertEqual(doc["origin"], "D:/Songs/Demo/Demo.16n")
        self.assertLessEqual(abs(doc["saved_at"] - time.time()), 60)
        f = Engine()
        f.sr = SR
        self.assertEqual(f.load_session(self.a.doc_path), [])
        for a, b in zip(e.tracks, f.tracks):
            self.assertEqual(a.name, b.name)
            np.testing.assert_array_equal(a.tape.to_array(), b.tape.to_array())
        for k in ("sat", "bpm", "tape_bypass", "loc_a", "loc_b"):
            self.assertEqual(getattr(f, k), getattr(e, k), k)

    def test_frozen_track_is_recovered_with_its_original(self):
        e = engine_with_audio()
        tr = e.tracks[0]
        original = tr.tape
        printed = TapeTrack()
        printed.write(0, np.full(5000, 0.1, F32))
        tr.frozen = dict(tape=original, pan=0.3, bypass=[None] * 4)
        tr.tape = printed
        self.save(e)
        self.assertFalse(self.a.audio_changed(e))
        self.assertIn("01 original.wav", os.listdir(os.path.join(self.a.folder, "Tracks")))
        f = Engine()
        f.sr = SR
        self.assertEqual(f.load_session(self.a.doc_path), [])
        np.testing.assert_array_equal(f.tracks[0].tape.to_array(), printed.to_array())
        np.testing.assert_array_equal(f.tracks[0].frozen["tape"].to_array(), original.to_array())
        self.assertEqual(f.tracks[0].frozen["pan"], 0.3)
        tr.tape, tr.frozen = original, None          # unfrozen: changed, and the file goes
        self.assertTrue(self.a.audio_changed(e))
        self.save(e)
        self.assertNotIn("01 original.wav", os.listdir(os.path.join(self.a.folder, "Tracks")))

    def test_only_changed_tracks_are_written_again(self):
        e = engine_with_audio()
        self.save(e)
        self.assertFalse(self.a.audio_changed(e))
        e.tracks[2].tape.write(0, np.zeros((2, 10), F32))
        self.assertTrue(self.a.audio_changed(e))
        with mock.patch.object(autosave, "write_tape", wraps=autosave.write_tape) as w:
            self.save(e)
        self.assertEqual([os.path.basename(c.args[0]) for c in w.call_args_list], ["03.wav.part"])
        self.assertEqual(sorted(os.listdir(self.path("rec", "Tracks"))), ["01.wav", "03.wav"])

    def test_a_cleared_track_loses_its_file(self):
        e = engine_with_audio()
        self.save(e)
        e.tracks[0].tape.clear()
        self.assertTrue(self.a.audio_changed(e))
        self.save(e)
        self.assertEqual(os.listdir(self.path("rec", "Tracks")), ["03.wav"])
        self.assertIsNone(self.a.found()["tracks"][0]["file"])

    def test_a_new_session_is_written_whole(self):
        e = engine_with_audio()
        self.save(e)
        e.reset()
        e.tracks[0].tape.write(0, np.ones(50, F32))
        self.assertTrue(self.a.audio_changed(e))

    def test_clear_and_discard(self):
        e = engine_with_audio()
        self.save(e)
        self.a.discard()
        self.assertIsNone(self.a.found())
        self.assertTrue(os.path.isfile(self.path("rec_declined", autosave.DOC)))  # kept aside once
        self.save(e)
        self.assertTrue(self.a.audio_changed(e) is False and self.a.found() is not None)
        self.a.clear()
        self.assertFalse(os.path.exists(self.path("rec")))
        self.assertTrue(self.a.audio_changed(e))   # written whole next time

    def test_a_failed_write_is_reported_and_retried_whole(self):
        e = engine_with_audio()
        with mock.patch.object(autosave, "write_tape", side_effect=OSError("disk full")):
            self.assertTrue(self.a.save(e))
            self.a.wait()
        self.assertEqual(self.a.error, "disk full")
        self.assertIsNone(self.a.found())          # no document for files that are not there
        self.assertTrue(self.a.audio_changed(e))
        self.save(e)
        self.assertIsNotNone(self.a.found())

    def test_written_in_chunks_like_a_session_file(self):
        e = Engine()
        e.sr = SR
        x = np.linspace(-1.5, 1.5, 3 * autosave.CHUNK + 123, dtype=F32)   # beyond full scale: clipped
        e.tracks[5].tape.write(0, x)
        e.tracks[6].tape.write(0, np.stack([x[:5000], -x[:5000]]))
        self.save(e)
        y, sr = wavio.read_wav(self.path("rec", "Tracks", "06.wav"))
        self.assertEqual(sr, SR)
        np.testing.assert_array_equal(y[:, 0], np.clip(x, -1, 1))
        y, _ = wavio.read_wav(self.path("rec", "Tracks", "07.wav"))
        np.testing.assert_array_equal(y, np.clip(np.stack([x[:5000], -x[:5000]], 1), -1, 1))

    def test_no_half_files(self):
        e = engine_with_audio()
        self.save(e)
        names = os.listdir(self.path("rec")) + os.listdir(self.path("rec", "Tracks"))
        self.assertFalse([n for n in names if n.endswith(".part")])

    def test_unreadable_document_is_not_offered(self):
        os.makedirs(self.path("rec"))
        with open(self.path("rec", autosave.DOC), "w") as f:
            f.write("{broken")
        self.assertIsNone(self.a.found())


if __name__ == "__main__":
    unittest.main()
