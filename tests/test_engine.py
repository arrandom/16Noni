import math
import unittest
from types import SimpleNamespace

import numpy as np

import fx
from engine import QUIET_HOLD, Engine
from tests.util import N, SR, quiet_engine, run, sine

F32 = np.float32
needs_pedalboard = unittest.skipIf(not fx.BUILTINS, "pedalboard not installed")


class FakeDelay:
    """A plug-in that delays its input by `latency` samples and says so."""

    def __init__(self, latency):
        self.reported_latency_samples = latency
        self.buf = None

    def process(self, x, sr, reset=False):
        if self.buf is None:
            self.buf = np.zeros((x.shape[0], self.reported_latency_samples), F32)
        y = np.concatenate([self.buf, x], axis=1)
        self.buf = y[:, -self.reported_latency_samples:]
        return y[:, :x.shape[1]]

    def reset(self):
        self.buf = None


class Broken:
    reported_latency_samples = 0

    def process(self, x, sr, reset=False):
        raise RuntimeError("crashed")

    def reset(self):
        pass



class FakeEcho:
    """One echo `delay` samples later at half level: the sound goes on after the input ends."""
    reported_latency_samples = 0

    def __init__(self, delay, side=None):
        self.delay, self.side, self.buf = delay, side, None

    def process(self, x, sr, reset=False):
        if self.buf is None:
            self.buf = np.zeros((x.shape[0], self.delay), F32)
        y = np.concatenate([self.buf, x], axis=1)
        self.buf = y[:, -self.delay:]
        out = x + 0.5 * y[:, :x.shape[1]]
        if self.side is not None:           # echo on one side only: a stereo result
            out[1 - self.side] = x[1 - self.side]
        return out

    def reset(self):
        self.buf = None

def fake_slot(plugin, name="Fake"):
    return fx.FxSlot("vst3", name, plugin, path="fake.vst3")


class TransportTest(unittest.TestCase):
    def test_play_stop(self):
        e = quiet_engine()
        e.toggle_play()
        self.assertEqual(e.state, "play")
        run(e, 3)
        self.assertEqual(e.pos, 3 * N)
        e.toggle_play()
        self.assertEqual(e.state, "stop")
        run(e, 3)
        self.assertEqual(e.pos, 3 * N)

    def test_locate_never_goes_below_zero(self):
        e = quiet_engine()
        e.locate(-5)
        self.assertEqual(e.pos, 0.0)
        e.locate(2.5)
        self.assertEqual(e.pos, 2.5 * SR)

    def test_fast_forward_and_brake(self):
        e = quiet_engine()
        e.wind(1)
        self.assertEqual(e.state, "ff")
        out = run(e, 400)                           # 4.3 s: past the 3.2 s run-up
        self.assertFalse(out.any())                 # winding is silent
        self.assertGreater(e.pos, 400 * N * 5)      # much faster than play
        self.assertAlmostEqual(e.wind_v, e.wind_max)
        e.stop(brake=True)
        self.assertEqual(e.state, "brake")
        before = e.pos
        for _ in range(500):
            e.process(None, N)
            if e.state == "stop":
                break
        self.assertEqual(e.state, "stop")
        self.assertGreater(e.pos, before)           # it coasted a little
        self.assertEqual(e.wind_v, 0.0)

    def test_rewind_stops_at_zero(self):
        e = quiet_engine()
        e.locate(0.2)
        e.wind(-1)
        run(e, 300)
        self.assertEqual(e.pos, 0.0)
        self.assertEqual(e.state, "stop")

    def test_loop_wraps_to_a(self):
        e = quiet_engine()
        e.loop, e.loc_a, e.loc_b = True, 0.5, 1.0
        e.locate(0.9)
        e.play()
        run(e, 12)
        self.assertTrue(0.5 * SR <= e.pos < 1.0 * SR)

    def test_loop_does_not_wrap_while_recording(self):
        e = quiet_engine()
        e.tracks[0].armed = True
        e.loop, e.loc_a, e.loc_b = True, 0.5, 1.0
        e.locate(0.9)
        self.assertTrue(e.record())
        run(e, 12, np.zeros((N, 2), F32))
        self.assertGreater(e.pos, 1.0 * SR)


class RecordTest(unittest.TestCase):
    def test_nothing_armed(self):
        e = quiet_engine()
        self.assertFalse(e.record())
        self.assertFalse(e.recording)

    def test_no_inputs(self):
        e = quiet_engine(nin=0)
        e.tracks[0].armed = True
        self.assertFalse(e.record())

    def test_record_starts_the_tape(self):
        e = quiet_engine()
        e.tracks[0].armed = True
        self.assertTrue(e.record())
        self.assertEqual((e.state, e.recording), ("play", True))

    def test_punch_in_and_out(self):
        e = quiet_engine()
        e.tracks[0].armed = True
        e.play()
        e.record()
        self.assertTrue(e.recording)
        e.record()
        self.assertFalse(e.recording)
        self.assertEqual(e.state, "play")

    def record_ramp(self, e, blocks, chan=0):
        ramp = (np.arange(blocks * N) / (blocks * N)).astype(F32)
        e.record()
        for b in range(blocks):
            inp = np.zeros((N, 2), F32)
            inp[:, chan] = ramp[b * N:(b + 1) * N]
            e.process(inp, N)
        e.stop()
        return ramp

    def test_take_lands_where_it_was_played(self):
        """The round trip is taken back: what was heard at tape position p is recorded at p."""
        e = quiet_engine()
        e.lat_measured = 100
        e.tracks[0].armed = True
        ramp = self.record_ramp(e, 4)
        got = e.tracks[0].tape.read(0, 4 * N - 100)
        np.testing.assert_array_equal(got, ramp[100:])

    def test_latency_includes_extra_and_master_inserts(self):
        e = quiet_engine()
        e.lat_auto, e.lat_extra_ms = 30, 1.0
        e.master_fx[0] = fake_slot(FakeDelay(64))
        self.assertEqual(e.latency_comp, 30 + 48 + 64)
        e.lat_measured = 10
        self.assertEqual(e.latency_comp, 10 + 48 + 64)

    def test_input_choice(self):
        e = quiet_engine()
        e.tracks[3].armed = True
        e.tracks[3].inputs = (1,)
        ramp = self.record_ramp(e, 2, chan=1)
        np.testing.assert_array_equal(e.tracks[3].tape.read(0, 2 * N), ramp)
        self.assertEqual(e.tracks[0].tape.length, 0)

    def test_input_signal_sums_pairs_and_wraps_missing_inputs(self):
        e = quiet_engine(nin=4)
        inp = np.tile(np.array([1, 2, 4, 8], F32), (N, 1))
        self.assertEqual(e.input_signal(inp, (0, 1))[0], 3)
        self.assertEqual(e.input_signal(inp, (2,))[0], 4)
        self.assertEqual(e.input_signal(inp, (5,))[0], 2)   # In 6 on a 4-input card -> In 2

    def test_undo_restores_what_was_there(self):
        e = quiet_engine()
        tape = e.tracks[0].tape
        tape.write(0, np.full(4 * N, 0.5, F32))
        e.tracks[0].armed = True
        self.record_ramp(e, 3)
        self.assertFalse(np.allclose(tape.read(0, 3 * N), 0.5))
        self.assertTrue(e.undo_last_take())
        np.testing.assert_array_equal(tape.read(0, 4 * N), np.full(4 * N, 0.5, F32))
        self.assertFalse(e.undo_last_take())               # only once

    def test_no_undo_while_recording(self):
        e = quiet_engine()
        e.tracks[0].armed = True
        e.record()
        e.process(np.zeros((N, 2), F32), N)
        self.assertFalse(e.undo_last_take())

    @needs_pedalboard
    def test_pre_record_inserts_are_printed(self):
        e = quiet_engine()
        e.pre_enabled = True
        tr = e.tracks[0]
        tr.armed = True
        tr.pre[0] = fx.make_builtin("Gain", {"GAIN": 6.0})
        ramp = self.record_ramp(e, 2)
        got = tr.tape.read(0, 2 * N)
        np.testing.assert_allclose(got, ramp * 10 ** (6 / 20), rtol=1e-4, atol=1e-6)

    def test_pre_record_latency_is_compensated(self):
        e = quiet_engine()
        e.pre_enabled = True
        tr = e.tracks[0]
        tr.armed = True
        tr.pre[0] = fake_slot(FakeDelay(50))
        ramp = self.record_ramp(e, 3)
        np.testing.assert_allclose(tr.tape.read(0, 3 * N - 50), ramp[:3 * N - 50], atol=1e-7)



def stamp_feed(e, blocks, value=None, chan=0):
    """Processes blocks whose input is the playhead position (/1e6) at each sample, or a
    constant: what lands on the tape shows where and when it was recorded."""
    out = []
    for _ in range(blocks):
        inp = np.zeros((N, 2), F32)
        inp[:, chan] = (e.pos + np.arange(N)) / 1e6 if value is None else value
        out.append(e.process(inp, N))
    return np.concatenate(out)


class PrerollPunchTest(unittest.TestCase):
    def engine(self, bars=0, lat=0):
        e = quiet_engine()
        e.bpm = 300.0                      # one bar = 0.8 s
        e.preroll_bars = bars
        e.lat_measured = lat
        e.tracks[0].armed = True
        return e

    def test_preroll_starts_before_and_records_from_the_playhead(self):
        e = self.engine(bars=1)
        e.locate(1.0)
        e.record()
        bar = int(0.8 * SR)
        self.assertEqual((e.state, e.recording, e.pos), ("play", False, float(SR - bar)))
        stamp_feed(e, bar // N)            # the pre-roll: nothing recorded
        self.assertFalse(e.recording)
        self.assertEqual(e.tracks[0].tape.length, 0)
        stamp_feed(e, 4)
        self.assertTrue(e.recording)
        tape = e.tracks[0].tape
        start = SR                          # the take starts exactly where the playhead was
        self.assertEqual(tape.read(start - 10, 10).tolist(), [0.0] * 10)
        got = tape.read(start, 2 * N)
        np.testing.assert_allclose(got, (start + np.arange(2 * N)) / 1e6, atol=1e-7)
        e.record()                          # R ends the take; the tape keeps playing
        self.assertEqual((e.recording, e.take, e.state), (False, None, "play"))

    def test_preroll_from_the_start_runs_before_the_tape_in_silence(self):
        e = self.engine(bars=1)
        e.tracks[1].tape.write(0, np.full(10 * N, 0.5, F32))  # audio right at the start
        e.count_in = False
        e.record()
        self.assertLess(e.pos, 0)
        out = stamp_feed(e, 20)
        self.assertFalse(out.any())         # before the tape: silence, not its first sample
        self.assertEqual(e.tracks[0].tape.length, 0)

    def test_count_in_click_only_during_the_preroll(self):
        for count_in in (True, False):
            e = self.engine(bars=1)
            e.count_in = count_in
            e.record()
            pre = stamp_feed(e, int(0.8 * SR) // N)
            self.assertEqual(np.abs(pre).max() > 0.05, count_in)
            rec = stamp_feed(e, 200, value=0.0)  # recording (input silent), click off: no click
            self.assertTrue(e.recording)
            self.assertLess(np.abs(rec).max(), 0.05)

    def test_auto_punch_records_exactly_from_a_to_b(self):
        e = self.engine(lat=100)
        lat = e.latency_comp
        tape = e.tracks[0].tape
        tape.write(0, np.full(12000, 0.5, F32))
        a, b = 3001, 7003
        e.loc_a, e.loc_b, e.punch = a / SR, b / SR, True
        e.record()
        self.assertEqual(e.take, (a, b))
        stamp_feed(e, (b - a + lat) // N + 2)
        self.assertIsNone(e.take)                       # done after B (and the latency)
        self.assertEqual((e.recording, e.state), (False, "play"))
        np.testing.assert_array_equal(tape.read(0, a), np.full(a, 0.5, F32))
        np.testing.assert_allclose(tape.read(a, b - a), (np.arange(a, b) + lat) / 1e6, atol=1e-7)
        np.testing.assert_array_equal(tape.read(b, 12000 - b), np.full(12000 - b, 0.5, F32))
        self.assertTrue(e.undo_last_take())
        np.testing.assert_array_equal(tape.read(0, 12000), np.full(12000, 0.5, F32))

    def test_auto_punch_with_loop_records_a_new_pass_each_time(self):
        e = self.engine(bars=1)
        tape = e.tracks[0].tape
        tape.write(0, np.full(SR * 2, 0.5, F32))
        e.loc_a, e.loc_b, e.punch, e.loop = 1.0, 1.1, True, True
        e.record()
        bar = int(0.8 * SR)
        pass_blocks = (bar + int(0.1 * SR)) // N + 2
        stamp_feed(e, pass_blocks, value=0.1)
        self.assertIsNotNone(e.take)                    # still armed: next pass
        self.assertLess(e.pos, SR)                      # back in the pre-roll before A
        stamp_feed(e, pass_blocks, value=0.2)
        np.testing.assert_allclose(tape.read(SR, int(0.1 * SR)), 0.2)
        self.assertTrue(e.undo_last_take())             # undo: back to the previous pass
        np.testing.assert_allclose(tape.read(SR, int(0.1 * SR)), 0.1)
        np.testing.assert_allclose(tape.read(SR - 100, 100), 0.5)

    def test_auto_punch_while_playing_waits_for_a(self):
        e = self.engine()
        e.loc_a, e.loc_b, e.punch = 4 * N / SR, 8 * N / SR, True
        e.play()
        e.record()
        self.assertEqual((e.take, e.recording), ((4 * N, 8 * N), False))
        stamp_feed(e, 3)
        self.assertFalse(e.recording)
        stamp_feed(e, 6)
        self.assertEqual(e.tracks[0].tape.length, 8 * N)
        self.assertFalse(e.tracks[0].tape.read(0, 4 * N).any())

    def test_r_while_waiting_cancels_and_records_nothing(self):
        e = self.engine(bars=1)
        e.record()
        stamp_feed(e, 5)
        e.record()
        self.assertEqual((e.take, e.recording, e.state), (None, False, "play"))
        stamp_feed(e, 100)
        self.assertEqual(e.tracks[0].tape.length, 0)

    def test_punch_without_a_before_b_records_normally(self):
        e = self.engine()
        e.loc_a, e.loc_b, e.punch = 2.0, 1.0, True
        e.record()
        self.assertEqual((e.take, e.recording), (None, True))

    def test_stop_locate_and_wind_end_a_waiting_take(self):
        for end in (lambda e: e.stop(), lambda e: e.locate(3.0), lambda e: e.wind(1)):
            e = self.engine(bars=2)
            e.record()
            end(e)
            self.assertIsNone(e.take)
            self.assertFalse(e.recording)

    def test_preroll_length_follows_the_tempo(self):
        e = self.engine(bars=2)
        e.bpm = 120.0
        self.assertEqual(e.preroll_samples(), 4 * SR)   # 2 bars of 4 beats at 120 BPM: 4 s



class FreezeTest(unittest.TestCase):
    def engine(self, pan=0.0, stereo=False, chain=None):
        e = quiet_engine()
        tr = e.tracks[2]
        x = sine(330, 6 * N)
        # after some silence: live PDC skips the first samples of a delaying chain when the
        # tape starts (they are read ahead); the comparison is about the freeze, not that
        tr.tape.write(200, np.stack([x, 0.5 * x]) if stereo else x)
        tr.pan = pan
        tr.fx[0] = fake_slot(FakeEcho(3 * N + 17))
        tr.fx[1] = fake_slot(FakeDelay(100))
        for i, s in enumerate(chain or []):
            tr.fx[i] = s
        return e, tr

    def heard(self, e, blocks=16):
        e.locate(0)
        e.play()
        out = run(e, blocks)
        e.stop()
        e.reset_fx()
        return out

    def check_sounds_the_same(self, **kw):
        e, tr = self.engine(**kw)
        before = self.heard(e)
        self.assertTrue(e.freeze_track(2))
        self.assertIsNotNone(tr.frozen)
        self.assertEqual(tr.pan, 0.0)
        self.assertTrue(all(s.bypass for s in tr.fx if s is not None))
        self.assertEqual(e.chain_latency(tr.fx), 0)
        np.testing.assert_allclose(self.heard(e), before, atol=2e-6)
        return e, tr

    def test_mono_centre_stays_mono_and_sounds_the_same(self):
        e, tr = self.check_sounds_the_same()
        self.assertFalse(tr.tape.stereo)
        self.assertGreater(tr.tape.length, 200 + 6 * N + 3 * N)         # the echo tail is printed

    def test_panned_mono_becomes_stereo_and_sounds_the_same(self):
        e, tr = self.check_sounds_the_same(pan=-0.6)
        self.assertTrue(tr.tape.stereo)

    def test_stereo_track_sounds_the_same(self):
        self.check_sounds_the_same(stereo=True, pan=0.3)

    def test_stereo_effect_makes_a_stereo_track(self):
        e, tr = self.check_sounds_the_same(chain=[fake_slot(FakeEcho(500, side=0))])
        self.assertTrue(tr.tape.stereo)

    def test_tail_stops_once_it_has_died_away(self):
        e, tr = self.engine()
        e.freeze_track(2)
        self.assertLess(tr.tape.length, 200 + 6 * N + 2 * (3 * N + 17) + 100 + e.sr)

    def test_unfreeze_brings_back_audio_pan_and_inserts_as_they_were(self):
        e, tr = self.engine(pan=0.4)
        tr.fx[2] = fake_slot(FakeDelay(5))
        tr.fx[2].bypass = True                 # was already off: stays off
        original = tr.tape
        before = self.heard(e)
        e.freeze_track(2)
        self.assertTrue(e.unfreeze_track(2))
        self.assertIs(tr.tape, original)
        self.assertIsNone(tr.frozen)
        self.assertEqual(tr.pan, 0.4)
        self.assertEqual([s.bypass for s in tr.fx[:3]], [False, False, True])
        np.testing.assert_allclose(self.heard(e), before, atol=1e-6)
        self.assertFalse(e.unfreeze_track(2))

    def test_frozen_track_cannot_be_frozen_again_or_record(self):
        e, tr = self.engine()
        tr.armed = True
        e.freeze_track(2)
        self.assertFalse(tr.armed)
        printed = tr.tape.to_array().copy()
        for s in tr.fx:                      # even with its inserts on again, no second print
            if s is not None:
                s.bypass = False
        self.assertFalse(e.freeze_track(2))
        np.testing.assert_array_equal(tr.tape.to_array(), printed)

    def test_frozen_track_lookup(self):
        e, tr = self.engine()
        self.assertIsNone(e.frozen_track(tr.fx))
        e.freeze_track(2)
        self.assertIs(e.frozen_track(tr.fx), tr)
        self.assertIs(e.frozen_track(tr.fx[1]), tr)
        self.assertIsNone(e.frozen_track(e.tracks[0].fx))
        self.assertIsNone(e.frozen_track(None))

    def test_freeze_clears_the_take_undo(self):
        e, tr = self.engine()
        e.undo = [(2, 0, np.zeros(10, F32))]
        e.freeze_track(2)
        self.assertFalse(e.undo_last_take())

    def test_erase_unfreezes(self):
        e, tr = self.engine()
        e.freeze_track(2)
        e.clear_track(2)
        self.assertIsNone(tr.frozen)
        self.assertEqual(tr.tape.length, 0)
        self.assertFalse(any(s.bypass for s in tr.fx if s is not None))

    def test_a_preset_gives_the_original_audio_back(self):
        e, tr = self.engine()
        original = tr.tape
        e.freeze_track(2)
        e.install(e.new_tracks(), [None] * fx.MAX_SLOTS, {}, keep_audio=True)
        self.assertIs(e.tracks[2].tape, original)
        self.assertIsNone(e.tracks[2].frozen)

    def test_nothing_to_print(self):
        e, tr = self.engine()
        for s in tr.fx:
            if s is not None:
                s.bypass = True
        self.assertFalse(e.freeze_track(2))
        self.assertFalse(e.freeze_track(5))                              # empty track

    def test_cancel_changes_nothing(self):
        e, tr = self.engine()
        audio = tr.tape
        self.assertFalse(e.freeze_track(2, cancel=lambda: True))
        self.assertIs(tr.tape, audio)
        self.assertIsNone(tr.frozen)
        self.assertFalse(any(s.bypass for s in tr.fx if s is not None))
        self.assertFalse(e.rendering)


class MixerTest(unittest.TestCase):
    def setUp(self):
        self.e = quiet_engine()
        self.e.tracks[0].tape.write(0, np.full(20 * N, 0.5, F32))
        self.e.play()

    def out(self):
        return self.e.process(None, N)

    def test_centre_pan_law(self):
        o = self.out()
        np.testing.assert_allclose(o[:, 0], 0.5 * math.cos(math.pi / 4), rtol=1e-5)
        np.testing.assert_allclose(o[:, 1], 0.5 * math.sin(math.pi / 4), rtol=1e-5)

    def test_hard_left(self):
        self.e.tracks[0].pan = -1.0
        o = self.out()
        np.testing.assert_allclose(o[:, 0], 0.5, rtol=1e-5)
        np.testing.assert_allclose(o[:, 1], 0.0, atol=1e-7)

    def test_fader_and_master(self):
        self.e.tracks[0].pan = -1.0
        self.e.tracks[0].fader_db = -6.0
        self.e.master_db = -6.0
        o = self.out()
        np.testing.assert_allclose(o[:, 0], 0.5 * 10 ** (-12 / 20), rtol=1e-5)

    def test_fader_bottom_is_silence(self):
        self.e.tracks[0].fader_db = -60.0
        self.assertFalse(self.out().any())

    def test_mute(self):
        self.e.tracks[0].mute = True
        self.assertFalse(self.out().any())

    def test_solo_silences_the_others(self):
        self.e.tracks[1].solo = True
        self.assertFalse(self.out().any())
        self.e.tracks[0].solo = True
        self.assertTrue(self.out().any())

    def test_mono(self):
        self.e.tracks[0].pan = -1.0
        self.e.mono = True
        o = self.out()
        np.testing.assert_allclose(o[:, 0], 0.25, rtol=1e-5)
        np.testing.assert_array_equal(o[:, 0], o[:, 1])

    def test_stereo_track_pan_is_balance(self):
        t = self.e.tracks[1]
        t.tape.write(0, np.stack([np.full(20 * N, 0.4, F32), np.full(20 * N, -0.4, F32)]))
        self.e.tracks[0].mute = True
        t.pan = 0.5
        o = self.out()
        np.testing.assert_allclose(o[:, 0], 0.2, rtol=1e-5)
        np.testing.assert_allclose(o[:, 1], -0.4, rtol=1e-5)

    def test_output_is_clipped(self):
        for t in self.e.tracks[1:6]:
            t.tape.write(0, np.full(20 * N, 0.9, F32))
        o = self.out()
        self.assertLessEqual(np.abs(o).max(), 1.0)

    def test_meters(self):
        self.out()
        self.assertAlmostEqual(self.e.tracks[0].peak, 0.5, places=5)
        self.assertAlmostEqual(self.e.master_peak[0], 0.5 * math.cos(math.pi / 4), places=5)

    def test_per_track_mode_with_tape_off_is_transparent(self):
        a = self.out()
        e = quiet_engine()
        e.tape_engine = "builtin_tracks"
        e.tracks[0].tape.write(0, np.full(20 * N, 0.5, F32))
        e.play()
        np.testing.assert_allclose(e.process(None, N), a, atol=1e-7)

    def test_tape_bypass_is_transparent_in_both_modes(self):
        a = self.out()
        for mode in ("builtin", "builtin_tracks"):
            e = Engine()                     # every tape knob at its default (not zero)
            e.sr, e.metro = SR, False
            e.tape_engine = mode
            e.tracks[0].tape.write(0, np.full(20 * N, 0.5, F32))
            e.tape_bypass = True
            e.play()
            np.testing.assert_allclose(e.process(None, N), a, atol=1e-7, err_msg=mode)

    def test_tape_bypass_keeps_varispeed(self):
        e = quiet_engine()
        e.tape_bypass, e.speed = True, 1.5
        e.tracks[0].tape.write(0, np.full(20 * N, 0.5, F32))
        e.play()
        run(e, 2)
        self.assertAlmostEqual(e.pos, 2 * N * 1.5)

    def test_without_bypass_the_tape_colours_the_sound(self):
        a = self.out()
        e = Engine()
        e.sr, e.metro = SR, False
        e.tracks[0].tape.write(0, np.full(20 * N, 0.5, F32))
        e.play()
        self.assertGreater(np.abs(e.process(None, N) - a).max(), 1e-3)


class ClickTest(unittest.TestCase):
    def test_click_on_the_beat_and_outside_the_master(self):
        e = quiet_engine()
        e.metro, e.bpm = True, 120.0
        e.play()
        out = run(e, 50)[:, 0]                       # 0.53 s: beats at 0 and 0.5 s
        beat = SR // 2
        self.assertGreater(np.abs(out[:200]).max(), 0.1)
        self.assertGreater(np.abs(out[beat:beat + 200]).max(), 0.1)
        self.assertFalse(out[3000:beat - 10].any())
        self.assertEqual(e.master_peak, [0.0, 0.0])  # master meters show the mix only
        self.assertGreater(np.abs(out[:2000]).max(), np.abs(out[beat:beat + 2000]).max())  # accent

    def test_click_level(self):
        e = quiet_engine()
        e.metro, e.metro_db = True, -20.0
        e.play()
        self.assertAlmostEqual(float(np.abs(run(e, 4)).max()), 0.1, delta=0.01)


@needs_pedalboard
class InsertTest(unittest.TestCase):
    def test_idle_chain_goes_to_sleep_and_wakes_up(self):
        e = quiet_engine()
        tr = e.tracks[0]
        tr.fx[0] = fx.make_builtin("Gain")
        e.play()
        run(e, int(QUIET_HOLD * SR / N) + 5)
        self.assertTrue(tr.fx[0].idle)
        tr.tape.write(0, sine(220, 60 * SR // 10))
        e.process(None, N)
        self.assertFalse(tr.fx[0].idle)

    def test_auto_bypass_off(self):
        e = quiet_engine()
        e.auto_bypass = False
        e.tracks[0].fx[0] = fx.make_builtin("Gain")
        e.play()
        run(e, int(QUIET_HOLD * SR / N) + 5)
        self.assertFalse(e.tracks[0].fx[0].idle)

    def test_eco_sleeps_muted_tracks(self):
        e = quiet_engine()
        tr = e.tracks[0]
        tr.tape.write(0, sine(220, SR))
        tr.fx[0] = fx.make_builtin("Gain")
        e.eco, tr.mute = True, True
        e.play()
        e.process(None, N)
        self.assertTrue(tr.fx[0].idle)
        tr.mute = False
        e.process(None, N)
        self.assertFalse(tr.fx[0].idle)

    def test_pre_inserts_run_only_on_armed_tracks(self):
        e = quiet_engine()
        e.pre_enabled = True
        tr = e.tracks[0]
        tr.pre[0] = fx.make_builtin("Gain")
        inp = np.zeros((N, 2), F32)
        e.process(inp, N)
        self.assertTrue(tr.pre[0].idle)
        tr.armed = True
        e.process(inp, N)
        self.assertFalse(tr.pre[0].idle)
        e.pre_enabled = False
        e.process(inp, N)
        self.assertTrue(tr.pre[0].idle)

    def test_insert_processes_the_track(self):
        e = quiet_engine()
        tr = e.tracks[0]
        tr.tape.write(0, np.full(4 * N, 0.25, F32))
        tr.pan = -1.0
        tr.fx[0] = fx.make_builtin("Gain", {"GAIN": -6.0})
        e.play()
        np.testing.assert_allclose(e.process(None, N)[:, 0], 0.25 * 10 ** (-6 / 20), rtol=1e-4)


class DelayCompensationTest(unittest.TestCase):
    def test_track_inserts_are_read_ahead(self):
        e = quiet_engine()
        tr = e.tracks[0]
        x = np.zeros(10 * N, F32)
        x[1000] = 1.0
        tr.tape.write(0, x)
        tr.pan = -1.0
        tr.fx[0] = fake_slot(FakeDelay(64))
        e.auto_bypass = False
        e.play()
        out = run(e, 6)[:, 0]
        self.assertEqual(int(np.argmax(out)), 1000)  # in time with the other tracks

    def test_a_crashing_plugin_is_bypassed(self):
        e = quiet_engine()
        tr = e.tracks[0]
        tr.tape.write(0, np.full(4 * N, 0.5, F32))
        tr.pan = -1.0
        tr.fx[0] = fake_slot(Broken(), "Broken")
        e.play()
        o = e.process(None, N)
        self.assertTrue(tr.fx[0].bypass)
        self.assertIn("crashed", tr.fx[0].error)
        self.assertIn("Broken", e.last_error)
        self.assertEqual(o.shape, (N, 2))
        np.testing.assert_allclose(e.process(None, N)[:, 0], 0.5, rtol=1e-5)


class RenderTest(unittest.TestCase):
    def engine(self):
        e = Engine()                       # the full tape sound, as exported
        e.sr = SR
        e.tracks[0].tape.write(0, sine(440, 2 * SR))
        e.tracks[5].tape.write(SR // 2, sine(110, SR))
        return e

    def test_length_and_determinism(self):
        e = self.engine()
        a = e.render_mix(0.0, 1.5)
        self.assertEqual(a.shape, (int(1.5 * SR), 2))
        self.assertFalse(e.rendering)
        self.assertEqual(e.state, "stop")
        self.assertLessEqual(np.abs(a).max(), 1.0)
        b = self.engine().render_mix(0.0, 1.5)
        np.testing.assert_array_equal(a, b)          # the same mixdown every time

    def test_section(self):
        a = self.engine().render_mix(0.25, 0.75)
        self.assertEqual(len(a), SR // 2)

    def test_cancel(self):
        self.assertIsNone(self.engine().render_mix(0.0, 1.0, cancel=lambda: True))

    def test_progress_reaches_the_end(self):
        seen = []
        self.engine().render_mix(0.0, 0.5, progress=seen.append)
        self.assertAlmostEqual(seen[-1], 1.0)
        self.assertEqual(seen, sorted(seen))

    def test_master_insert_delay_is_cut(self):
        e = quiet_engine()
        x = np.zeros(SR, F32)
        x[2000] = 1.0
        e.tracks[0].tape.write(0, x)
        e.tracks[0].pan = -1.0
        e.master_fx[0] = fake_slot(FakeDelay(300))
        e.auto_bypass = False
        out = e.render_mix(0.0, 0.5)
        self.assertEqual(int(np.argmax(out[:, 0])), 2000)


class SessionStateTest(unittest.TestCase):
    def test_reset(self):
        e = quiet_engine()
        e.tracks[0].tape.write(0, np.ones(10, F32))
        e.bpm, e.loop, e.pos = 90.0, True, 1000.0
        e.reset()
        self.assertEqual(e.tracks[0].tape.length, 0)
        self.assertEqual((e.bpm, e.loop, e.pos, e.dirty), (120.0, False, 0.0, False))
        self.assertEqual(e.sat, Engine.TAPE_DEFAULTS["sat"])

    def test_content_seconds(self):
        e = quiet_engine()
        e.tracks[4].tape.write(SR, np.ones(SR // 2, F32))
        self.assertAlmostEqual(e.content_seconds(), 1.5)

    def test_clear_track(self):
        e = quiet_engine()
        e.tracks[2].tape.write(0, np.ones(10, F32))
        e.clear_track(2)
        self.assertEqual(e.tracks[2].tape.length, 0)
        self.assertTrue(e.dirty)

    def test_all_fx(self):
        e = quiet_engine()
        a, b, c = (fake_slot(FakeDelay(1), n) for n in "abc")
        e.tracks[1].fx[2], e.master_fx[0], e.tracks[3].pre[1] = a, b, c
        self.assertEqual({s.name for s in e.all_fx()}, {"a", "b", "c"})


if __name__ == "__main__":
    unittest.main()
