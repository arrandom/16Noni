"""16Nøni audio engine: 16-track tape, transport, mixer, inserts and tape character."""
import collections
import math
import os
import threading
import time

import numpy as np

import fx as fxmod
import metronome
import session
import tape as tapemod
import wavio
from latency import LoopbackMeasure
from tapestore import TapeTrack

# sounddevice ships an ASIO-enabled PortAudio build: this switch turns it on.
os.environ.setdefault("SD_ENABLE_ASIO", "1")

try:
    import sounddevice as sd
except Exception:  # pragma: no cover - permette di avviare la UI anche senza audio
    sd = None

NUM_TRACKS = 16
MAX_TAPE_SECONDS = 60 * 60      # un'ora di nastro
F32 = np.float32


def db_to_gain(db):
    return 0.0 if db <= -60.0 else 10.0 ** (db / 20.0)


PRE_SLOTS = 2
SILENT_IN = 1e-5        # ≈ -100 dBFS: nothing is coming into a chain
SILENT_OUT = 3e-5       # ≈ -90 dBFS: its tail has died away
QUIET_HOLD = 0.5        # seconds of silence before a chain is put to sleep


class Track:
    def __init__(self, idx):
        self.idx = idx
        self.name = f"Track {idx + 1}"
        self.tape = TapeTrack()
        self.fader_db = 0.0
        self.pan = 0.0
        self.mute = False
        self.solo = False
        self.armed = False
        self.inputs = (0,)            # input channels summed into this track (In 1 by default; (0, 1) = In 1+2)
        self.source = "audio"         # "audio" or "midi" (MIDI played through an instrument, printed as audio)
        self.inst = [None]            # instrument slot (a one-slot list, like the insert chains)
        self.var = tapemod.TrackVariation(idx)  # hidden per-track tape differences
        self.fx = [None] * fxmod.MAX_SLOTS
        self.pre = [None] * PRE_SLOTS    # pre-record inserts: printed on the tape (amp sims...)
        self.fx_quiet = 0.0              # seconds the insert chain has been silent (auto-bypass)
        self.frozen = None               # frozen (see Engine.freeze_track): the original tape, pan, bypass states
        self.peak = 0.0

    @property
    def gain(self):
        return db_to_gain(self.fader_db)


class BusState:
    """Tape state of the mix and of each track (modulation, filters, random generators):
    one for live playback and a fresh one, seeded, for every mixdown."""

    def __init__(self, seed=None):
        self.rng = np.random.default_rng(seed)
        self.wf = tapemod.WowFlutter(self.rng)       # shared transport wow & flutter
        self.tp = tapemod.BuiltinTape(self.rng)      # built-in saturation/hiss/age/damage
        self._twf = {}
        self._ttp = {}

    def track_wf(self, tr):
        w = self._twf.get(tr.idx)
        if w is None:
            w = self._twf[tr.idx] = tapemod.WowFlutter(np.random.default_rng(tr.var.seed), tr.var.rates)
        return w

    def track_tp(self, tr):
        p = self._ttp.get(tr.idx)
        if p is None:
            p = self._ttp[tr.idx] = tapemod.BuiltinTape(np.random.default_rng(tr.var.seed + 7))
        return p


class Engine:
    TAPE_DEFAULTS = dict(sat=0.25, wow=0.15, flutter=0.15, hiss=0.08, age=0.10,
                         damage=0.0, speed=1.0, master_db=0.0)

    def __init__(self):
        self.tracks = [Track(i) for i in range(NUM_TRACKS)]
        self.sr = 48000
        self.nin = 0
        self.nout = 2
        self.stream = None
        self.state = "stop"            # stop | play | rew | ff
        self.recording = False
        self.pos = 0.0                 # posizione del nastro in campioni
        for k, v in self.TAPE_DEFAULTS.items():
            setattr(self, k, v)
        self.master_peak = [0.0, 0.0]
        self.metro = False
        self.bpm = 120.0
        self.metro_db = -10.0
        self.metro_sound = "Beep"
        self.desktop = None           # DesktopCapture while a track records the desktop audio
        self.preview = None           # a one-shot sound to play (metronome preview)
        self.mono = False             # MONO button on the master
        self._desk = None
        self.loop = False
        self.punch = False             # auto punch: record only between the locators A and B
        self.preroll_bars = 0          # bars the tape rolls before a take starts (0, 1, 2)
        self.count_in = True           # click during the pre-roll, even with the click off
        self.take = None               # (in, out) samples of the take under way; out None: open
        self.loc_a = 0.0               # secondi
        self.loc_b = 0.0
        self.monitor = "auto"          # auto | input | tape
        self.lat_auto = 0
        self.lat_extra_ms = 0.0
        self.wind_rate = 24.0
        self.bus = BusState()
        self.undo = []
        self.xruns = 0
        self.last_error = None
        self.dirty = False
        self.lock = threading.RLock()
        self.master_fx = [None] * fxmod.MAX_SLOTS
        self.rendering = False
        # tape engine: "builtin" (once on the mix) or "builtin_tracks" (on every track)
        self.tape_engine = "builtin"
        self.tape_bypass = False      # tape character off (the knobs keep their values; varispeed stays)
        self.eco = False              # Eco: while recording, tape simulation off and plug-ins in low latency
        self.pre_enabled = False      # pre-record insert slots in use (Options menu)
        self.auto_bypass = True       # skip insert chains that have no audio going through them
        self._live_in = {}
        self._master_quiet = 0.0
        self.midi_q = collections.deque(maxlen=4096)
        self._midi_live = {}
        self.lat_out = 0
        self.load = 0.0               # audio engine load: processing time / block time
        self.load_peak = 0.0          # highest load since the UI last read it
        # winding: speed follows an S-curve up to wind_max, and brakes smoothly
        self.wind_max = 20.0
        self.wind_rise = 3.2          # seconds to reach full winding speed
        self.wind_t = 0.0
        self.wind_v = 0.0             # current signed speed (x play speed)
        self.wind_v0 = 0.0
        self.lat_measured = None
        self.stream_key = None
        self.stream_name = ""
        self._meas = None

    # ------------------------------------------------------------------ stream
    def open_stream(self, in_dev, out_dev, sr, block, exclusive=False):
        self.close_stream()
        if sd is None:
            raise RuntimeError("The sounddevice module is not installed")
        out_info = sd.query_devices(out_dev, "output")
        nout = max(1, min(2, out_info["max_output_channels"]))
        api = sd.query_hostapis(out_info["hostapi"])["name"]
        extra = None
        if exclusive and "WASAPI" in api:
            extra = sd.WasapiSettings(exclusive=True)
            api += " (exclusive)"
        if in_dev is not None:
            in_info = sd.query_devices(in_dev, "input")
            nin = max(1, min(32, in_info["max_input_channels"]))
            stream = sd.Stream(device=(in_dev, out_dev), samplerate=sr, blocksize=block,
                               channels=(nin, nout), dtype="float32", latency="low",
                               extra_settings=(extra, extra) if extra else None,
                               callback=self._cb_duplex)
            name = f"{in_info['name']} → {out_info['name']}"
        else:
            nin = 0
            stream = sd.OutputStream(device=out_dev, samplerate=sr, blocksize=block,
                                     channels=nout, dtype="float32", latency="low",
                                     extra_settings=extra, callback=self._cb_out)
            name = f"(no input) → {out_info['name']}"
        self.nin, self.nout, self.sr = nin, nout, int(sr)
        metronome.sounds(self.metro_sound, self.sr)  # ready before the audio callback needs it
        stream.start()
        self.stream = stream
        lat = stream.latency
        if isinstance(lat, (tuple, list)):
            total = lat[0] + lat[1]
        else:
            total = lat
        self.lat_auto = int(round(total * self.sr))
        self.lat_out = int(round((lat[1] if isinstance(lat, (tuple, list)) else lat) * self.sr))
        self.lat_measured = None
        self.stream_key = f"{in_dev}|{out_dev}|{int(sr)}|{block}|{int(bool(extra))}"
        self.stream_name = f"{api}: {name}  |  {self.sr} Hz  |  buffer {block or 'auto'}  |  {nin} inputs"

    def close_stream(self):
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
    
    def _cb_duplex(self, indata, outdata, frames, time_info, status):
        self._cb(indata, outdata, frames, status)

    def _cb_out(self, outdata, frames, time_info, status):
        self._cb(None, outdata, frames, status)

    def _cb(self, indata, outdata, frames, status):
        if status:
            self.xruns += 1
        t0 = time.perf_counter()
        try:
            out = self.process(indata, frames)
            if outdata.shape[1] == 1:
                outdata[:, 0] = (out[:, 0] + out[:, 1]) * 0.5
            else:
                outdata.fill(0)
                outdata[:, :2] = out
        except Exception as e:  # mai far cadere lo stream
            self.last_error = repr(e)
            outdata.fill(0)
        ld = (time.perf_counter() - t0) * self.sr / max(1, frames)
        self.load += (ld - self.load) * 0.1
        if ld > self.load_peak:
            self.load_peak = ld

    # --------------------------------------------------------------- trasporto
    @property
    def latency_comp(self):
        """Samples between a sample leaving the callback and the player's answer coming
        back in: device round trip (measured if available) + master insert latency."""
        rt = self.lat_measured if self.lat_measured is not None else self.lat_auto
        return int(rt + self.lat_extra_ms * self.sr / 1000.0 + self.master_latency())

    @property
    def stream_info(self):
        if self.stream is None:
            return "Audio off"
        rt = self.lat_measured if self.lat_measured is not None else self.lat_auto
        how = "measured" if self.lat_measured is not None else "reported by driver"
        m = self.master_latency()
        pdc = f"  |  master plug-in delay {m / self.sr * 1000:.1f} ms" if m else ""
        return f"{self.stream_name}  |  round trip {rt / self.sr * 1000:.1f} ms ({how}){pdc}"

    @stream_info.setter
    def stream_info(self, _v):
        pass

    @staticmethod
    def chain_latency(slots):
        return sum(s.latency for s in slots if s is not None)

    # ----------------------------------------------------------- tape engine
    @property
    def eco_active(self):
        return self.eco and self.recording

    @property
    def tape_on(self):
        return not self.tape_bypass and not self.eco_active

    @property
    def per_track_tape(self):
        return self.tape_engine == "builtin_tracks"

    def master_latency(self):
        return self.chain_latency(self.master_fx)

    # ----------------------------------------------------- latency measurement
    def start_measure(self, in_ch):
        """Plays three short bursts and records them back through a loopback cable."""
        self.stop()
        self._meas = LoopbackMeasure(self.sr, in_ch, self.nin)

    def measure_result(self):
        """None while running; otherwise (samples, quality) or raises if nothing came back."""
        m = self._meas
        if m is None or not m.done:
            return None
        self._meas = None
        return m.result()

    def any_armed(self):
        return any(t.armed for t in self.tracks)

    def play(self):
        self.state = "play"

    def stop(self, brake=False):
        """brake=True (the transport buttons): a winding tape slows down smoothly."""
        self.recording = False
        self.take = None
        if brake and self.state in ("rew", "ff"):
            self.state = "brake"
        else:
            self.state = "stop"
            self.wind_v = 0.0

    def toggle_play(self):
        if self.state == "play":
            self.stop()
        else:
            self.recording = False
            self.take = None
            self.play()

    def preroll_samples(self):
        """The pre-roll: whole 4/4 bars at the session tempo."""
        return int(round(self.preroll_bars * 4 * 60.0 / max(20.0, self.bpm) * self.sr))

    def punch_range(self):
        """(in, out) in samples for auto punch, or None when A is not before B."""
        if not self.punch or self.loc_b <= self.loc_a:
            return None
        return int(round(self.loc_a * self.sr)), int(round(self.loc_b * self.sr))

    def record(self):
        """Stopped: starts a take, after the pre-roll if there is one; with auto punch the
        take runs from A to B (the tape starts the pre-roll before A). Playing: punch-in /
        punch-out by hand, or with auto punch before A, punches in when the tape gets there.
        During a take (also while it waits for its start): ends it."""
        if not self.any_armed():
            return False
        if self.nin == 0 and not any(t.armed and t.source in ("midi", "desktop") for t in self.tracks):
            return False
        rng = self.punch_range()
        if self.take is not None:
            self.take = None
            self.recording = False
        elif self.state == "play":
            if self.recording:
                self.recording = False
            elif rng is not None and self.pos < rng[0]:
                self.take = rng
            else:
                self.undo = []
                self.recording = True
        else:
            pre = self.preroll_samples()
            if rng is not None:
                self.take = rng
                self.pos = float(rng[0] - pre)
            elif pre > 0:
                at = int(round(self.pos))
                self.take = (at, None)
                self.pos = float(at - pre)    # may be before the start of the tape: silence
            else:
                self.undo = []
                self.recording = True
            self.state = "play"
        return True

    def _take_step(self):
        """Once per block while a take is under way: recording (and so input monitoring)
        on from its start, off once the input that belongs before its end has come in."""
        a, b = self.take
        if b is not None and self.pos >= b + self._take_tail():
            self.recording = False
            if self.loop:                     # loop + auto punch: another pass, pre-roll included
                self.pos = float(a - self.preroll_samples())
            else:
                self.take = None
            return
        rec = self.pos >= a
        if rec and not self.recording:
            self.undo = []                    # Undo last take undoes this pass only
        self.recording = rec

    def _take_tail(self):
        return max((self._rec_offset(t) for t in self.tracks if t.armed), default=0)

    def wind(self, direction):
        self.recording = False
        self.take = None
        cur = self.speed if self.state == "play" else (self.wind_v if self.state == "brake" else 0.0)
        self.state = "rew" if direction < 0 else "ff"
        self.wind_t = 0.0
        self.wind_v0 = cur

    def _wind_block(self, n):
        """Winding motion: slow start, acceleration, then it settles at full speed
        (smootherstep). Braking decays quickly but not instantly."""
        dt = n / self.sr
        if self.state == "brake":
            self.wind_v *= math.exp(-dt / 0.16)
            if abs(self.wind_v) < 0.3:
                self.wind_v = 0.0
                self.state = "stop"
        else:
            self.wind_t += dt
            x = min(1.0, self.wind_t / self.wind_rise)
            s = x * x * x * (x * (6 * x - 15) + 10)
            target = self.wind_max * (1 if self.state == "ff" else -1)
            # from the current speed (e.g. 1x when winding out of play) up to full speed
            start = self.wind_v0 if (self.wind_v0 > 0) == (target > 0) else 0.0
            self.wind_v = start + (target - start) * s
        v0 = getattr(self, "_wind_prev", self.wind_v)
        self._wind_prev = self.wind_v
        self.pos += n * (v0 + self.wind_v) * 0.5
        if self.pos <= 0:
            self.pos = 0.0
            self.state, self.wind_v = "stop", 0.0
        if self.pos >= MAX_TAPE_SECONDS * self.sr:
            self.pos = MAX_TAPE_SECONDS * self.sr
            self.state, self.wind_v = "stop", 0.0

    def locate(self, seconds):
        self.pos = max(0.0, seconds * self.sr)
        if self.take is not None:
            self.take = None
            self.recording = False

    def undo_last_take(self):
        if not self.undo or self.recording:
            return False
        with self.lock:
            for k, start, old in reversed(self.undo):
                self.tracks[k].tape.write(start, old)
            self.undo = []
        self.dirty = True
        return True

    # ------------------------------------------------------------------ freeze
    BOUNCE_BLOCK = 4096
    BOUNCE_TAIL_MAX = 30.0    # seconds of effect tail kept after the audio, at most
    BOUNCE_QUIET = 1e-5       # -100 dB: below this for half a second, the tail is over

    def frozen_track(self, what):
        """The frozen track whose inserts these are (an insert chain, or one insert), or None."""
        for tr in self.tracks:
            if tr.frozen is not None and (what is tr.fx or any(what is s for s in tr.fx if s is not None)):
                return tr
        return None

    def freeze_track(self, k, progress=None, cancel=None):
        """Freezes a track to free the CPU its inserts use: it plays its audio as printed
        through its active inserts (pan included; fader and tape character not, as those
        still apply on playback), the pan goes to the centre and the inserts are bypassed.
        The original audio is kept: unfreeze_track brings everything back. While frozen the
        inserts cannot be changed and the track cannot record, so a track never sounds like
        more than its own audio through at most MAX_SLOTS inserts. Rendered offline, effect
        tails included. Returns False if there was nothing to print or it was cancelled."""
        tr = self.tracks[k]
        if tr.frozen is not None or tr.tape.length == 0 or not self.fx_active(tr.fx):
            return False
        self.stop()
        self.rendering = True
        self.reset_fx()
        try:
            y = self._render_track(tr, progress, cancel)
        finally:
            self.reset_fx()
            self.rendering = False
        if y is None:
            return False
        printed = TapeTrack()
        printed.write(0, y)
        with self.lock:
            tr.frozen = dict(tape=tr.tape, pan=tr.pan, bypass=[None if s is None else s.bypass for s in tr.fx])
            tr.tape = printed
            tr.pan = 0.0
            tr.armed = False
            for s in tr.fx:
                if s is not None:
                    s.bypass = True
            self.undo = []          # earlier takes are inside the printed audio now
        self.dirty = True
        return True

    def unfreeze_track(self, k):
        """Gives a frozen track back its original audio, pan and inserts."""
        tr = self.tracks[k]
        f = tr.frozen
        if f is None:
            return False
        self.stop()
        with self.lock:
            tr.tape, tr.pan, tr.frozen = f["tape"], f["pan"], None
            for s, bypass in zip(tr.fx, f["bypass"]):
                if s is not None and bypass is not None:
                    s.bypass = bypass
                    s.error = None
            self.undo = []
        self.dirty = True
        return True

    def _render_track(self, tr, progress=None, cancel=None):
        """The track through its inserts, as playback feeds them (panned), the inserts'
        delay taken out, the tail kept until it dies away. (n,) for a mono result, else (2, n)."""
        n, sr, block = tr.tape.length, self.sr, self.BOUNCE_BLOCK
        lat = self.chain_latency(tr.fx)
        a = (tr.pan + 1.0) * math.pi / 4
        stereo = tr.tape.stereo
        gl = F32(1.0 if tr.pan <= 0 else 1.0 - tr.pan)
        gr = F32(1.0 if tr.pan >= 0 else 1.0 + tr.pan)
        need = n + lat
        limit = need + int(self.BOUNCE_TAIL_MAX * sr)
        quiet_for = int(0.5 * sr)
        outs, pos, quiet = [], 0, 0
        while True:
            if cancel is not None and cancel():
                return None
            sig = tr.tape.read(pos, block)        # zeros past the end: the tail rings out
            if stereo:
                x = np.stack([sig[0] * gl, sig[1] * gr])
            else:
                x = np.stack([sig * F32(math.cos(a)), sig * F32(math.sin(a))])
            y = self._run_fx(tr.fx, x)
            if y.shape[0] == 1:
                y = np.vstack([y, y])
            outs.append(y[:2])
            pos += block
            if pos >= need:
                quiet = quiet + block if float(np.abs(y).max()) < self.BOUNCE_QUIET else 0
                if quiet >= quiet_for or pos >= limit:
                    break
            if progress is not None:
                progress(min(1.0, pos / need))
        out = np.concatenate(outs, axis=1)[:, lat:]
        loud = np.flatnonzero(np.abs(out).max(axis=0) >= self.BOUNCE_QUIET)
        out = np.ascontiguousarray(out[:, :max(n, loud[-1] + 1 if loud.size else 0)], dtype=F32)
        if np.array_equal(out[0], out[1]):
            # the same on both sides: a mono track, which playback (centre pan) sends to
            # each side at cos(pi/4); give that back so the level stays the same
            return out[0] * F32(math.sqrt(2.0))
        return out

    def content_seconds(self):
        n = max((t.tape.length for t in self.tracks), default=0)
        return n / self.sr

    # ------------------------------------------------------------------ audio
    def process(self, inp, n):
        if self.rendering:  # plug-ins are busy with the offline mixdown
            return np.zeros((n, 2), F32)
        if self._meas is not None and not self._meas.done:
            return self._meas.block(inp, n)
        with self.lock:
            st = self.state
            if st in ("rew", "ff", "brake"):
                self._wind_block(n)
                for t in self.tracks:
                    t.peak = 0.0
                return np.zeros((n, 2), F32)

            if st == "play" and self.take is not None:
                self._take_step()
            d = self.desktop
            self._desk = d.read(n) if d is not None else None
            L, R = self._mix_block(self.pos, n, self.bus, inp, live=True)
            np.clip(L, -1.0, 1.0, out=L)
            np.clip(R, -1.0, 1.0, out=R)
            # master meters show the mix only: the click goes straight to the output
            self.master_peak[0] = max(self.master_peak[0], float(np.abs(L).max()))
            self.master_peak[1] = max(self.master_peak[1], float(np.abs(R).max()))
            pv = self.preview
            if pv is not None:
                k = min(n, len(pv))
                L[:k] += pv[:k]
                R[:k] += pv[:k]
                self.preview = pv[k:] if len(pv) > k else None

            if self.state == "play":
                if self.recording:
                    self._record(inp, n)
                tk = self.take
                if self.metro or (self.count_in and tk is not None and self.pos < tk[0]):
                    # the click skips the master, so delay it by the master's latency
                    click = self._click(self.pos - self.master_latency() * self.speed, n)
                    L += click
                    R += click
                self.pos += n * self.speed
                if (self.loop and not self.recording and self.take is None and self.loc_b > self.loc_a
                        and self.pos >= self.loc_b * self.sr):
                    self.pos = self.loc_a * self.sr
                if self.pos >= MAX_TAPE_SECONDS * self.sr:
                    self.stop()

            np.clip(L, -1.0, 1.0, out=L)
            np.clip(R, -1.0, 1.0, out=R)
            return np.stack([L, R], 1)

    def _rec_offset(self, tr):
        """How far before the playhead (samples) the input arriving now belongs on the tape:
        the round trip for an audio input, the output side only for MIDI."""
        pre_lat = self.chain_latency(tr.pre) if self.pre_enabled else 0
        # MIDI arrives with no input latency: the synth's sound only needs the output side
        out = int(self.lat_out + self.lat_extra_ms * self.sr / 1000.0 + self.master_latency())
        if tr.source == "midi":
            return out + (tr.inst[0].latency if tr.inst[0] is not None else 0) + pre_lat
        if tr.source == "desktop":
            # what Windows plays now matches what you hear from the tape now; the capture
            # cushion is a constant (a varying offset would tear the take into pieces)
            return out + pre_lat + (self.desktop.delay if self.desktop is not None else 0)
        return self.latency_comp + pre_lat

    def _record(self, inp, n):
        speed = self.speed
        p0 = int(round(self.pos))
        m = int(round(self.pos + n * speed)) - p0
        if m <= 0:
            return
        tk = self.take
        for k, tr in enumerate(self.tracks):
            if not tr.armed:
                continue
            x = self._live_in.get(k)
            if x is None:
                continue
            start = p0 - self._rec_offset(tr)
            # only inside the take (auto punch: A to B, to the sample) and on the tape
            lo = max(start, 0, tk[0] if tk is not None else 0)
            hi = min(start + m, tk[1]) if tk is not None and tk[1] is not None else start + m
            if hi <= lo:
                continue
            if m != n:  # varispeed: the tape runs at another speed
                at = np.arange(m) * (n / m)
                if x.ndim == 2:
                    x = np.stack([np.interp(at, np.arange(n), c) for c in x]).astype(F32)
                else:
                    x = np.interp(at, np.arange(n), x).astype(F32)
            x = x[..., lo - start:hi - start]
            self.undo.append((k, lo, tr.tape.read(lo, hi - lo)))
            tr.tape.write(lo, x)
        self.dirty = True

    def input_signal(self, inp, chans):
        """Mono signal of one input or the sum of several (e.g. In 1+2)."""
        cols = sorted({c for c in chans if c < self.nin}) or [chans[0] % self.nin]
        if len(cols) == 1:
            return np.ascontiguousarray(inp[:, cols[0]], dtype=F32)
        return inp[:, cols].sum(axis=1).astype(F32)

    @staticmethod
    def fx_active(slots):
        return any(s is not None and s.active for s in slots)

    def _run_fx(self, slots, x):
        """Runs an insert chain on a (channels, n) block; a failing plug-in gets bypassed."""
        n = x.shape[1]
        for s in slots:
            if s is None or not s.active:
                continue
            try:
                y = s.plugin.process(np.ascontiguousarray(x, dtype=F32), self.sr, reset=False)
                y = np.asarray(y, dtype=F32)
                if y.ndim == 1:
                    y = y[None, :]
                if y.shape[1] != n:
                    z = np.zeros((y.shape[0], n), F32)
                    k = min(n, y.shape[1])
                    z[:, n - k:] = y[:, :k]
                    y = z
                x = y
            except Exception as e:
                s.bypass = True
                s.error = str(e)
                self.last_error = f"{s.name}: {e}"
        return x

    def all_fx(self):
        for tr in self.tracks:
            for s in tr.fx:
                if s is not None:
                    yield s
        for s in self.master_fx:
            if s is not None:
                yield s
        for tr in self.tracks:
            if tr.inst[0] is not None:
                yield tr.inst[0]
            for s in tr.pre:
                if s is not None:
                    yield s

    def reset_fx(self):
        for s in self.all_fx():
            try:
                s.plugin.reset()
            except Exception:
                pass

    def _click(self, pos, n):
        sr = self.sr
        acc, nor = metronome.sounds(self.metro_sound, sr)
        tpos = pos + np.arange(n) * self.speed
        beat = 60.0 / max(20.0, self.bpm) * sr
        ph = np.mod(tpos, beat).astype(np.int64)
        accent = (np.floor(tpos / beat).astype(np.int64) % 4) == 0
        out = np.zeros(n, F32)
        m = accent & (ph < len(acc))
        out[m] = acc[ph[m]]
        m = ~accent & (ph < len(nor))
        out[m] = nor[ph[m]]
        return out * F32(db_to_gain(self.metro_db))

    def _play_track(self, tr, bus, n, base, idx, per_track):
        """Reads one track off the tape. Per-track tape modes give every track its own
        wow/flutter curve and slightly different saturation/age/damage/hiss."""
        sr, v = self.sr, tr.var
        if per_track:
            offs = bus.track_wf(tr).offsets(n, sr, self.wow * v.wow, self.flutter * v.flutter, self.damage * v.damage)
            idx = np.maximum(base + offs, min(base[0], 0))  # before the tape: silence
        lat = self.chain_latency(tr.fx)
        # plug-in delay compensation: the tape is read ahead by the chain's latency
        sig = tr.tape.read_interp(idx + lat * self.speed if lat else idx)
        if not per_track:
            return sig
        x = sig if sig.ndim == 2 else sig[None, :]
        tp = bus.track_tp(tr)
        x = tp.saturate(x, sr, min(1.0, self.sat * v.sat), v.bias)
        x = tp.age_loss(x, sr, min(1.2, self.age * v.age))
        x = tp.damage(x, sr, min(1.0, self.damage * v.damage))
        # every track carries its own hiss (16 tracks add up, as on a real multitrack)
        x = tp.add_hiss(x, sr, self.hiss * v.hiss, self.age, scale=0.35)
        return x if sig.ndim == 2 else x[0]

    @staticmethod
    def _mark_idle(slots, idle):
        for s in slots:
            if s is not None and s.idle != idle:
                s.idle = idle

    def _live_inputs(self, inp, n):
        """What each armed track receives this block: its input (or instrument), through the
        pre-record inserts when they are in use. Used for both monitoring and recording."""
        live = {}
        for tr in self.tracks:
            # pre-record inserts run only on armed tracks (ECO or not): elsewhere they sleep
            self._mark_idle(tr.pre, not (tr.armed and self.pre_enabled))
            if not tr.armed:
                continue
            if tr.source == "midi":
                x = self._midi_live.get(tr.idx)
            elif tr.source == "desktop":
                d = self._desk
                if d is None:
                    x = None
                else:
                    x = np.ascontiguousarray(d.T, dtype=F32)  # stereo (2, n)
            elif inp is not None and self.nin > 0:
                x = self.input_signal(inp, tr.inputs)
            else:
                x = None
            if x is None:
                continue
            if self.pre_enabled and self.fx_active(tr.pre):
                if x.ndim == 2:  # stereo source stays stereo
                    y = self._run_fx(tr.pre, x)
                    x = np.ascontiguousarray(y if y.shape[0] == 2 else np.vstack([y, y]), dtype=F32)
                else:
                    y = self._run_fx(tr.pre, np.stack([x, x]))
                    x = np.ascontiguousarray(y.mean(axis=0) if y.shape[0] > 1 else y[0], dtype=F32)
            live[tr.idx] = x
        self._live_in = live

    def _run_instruments(self, n):
        """Feeds incoming MIDI to the instruments of armed MIDI tracks; their (mono) output is
        what those tracks monitor and record."""
        msgs = []
        q = self.midi_q
        while q:
            try:
                msgs.append((q.popleft(), 0.0))
            except IndexError:
                break
        live = {}
        for tr in self.tracks:
            slot = tr.inst[0]
            if tr.source != "midi" or not tr.armed or slot is None or not slot.active:
                continue
            try:
                y = slot.plugin.process(msgs, n / self.sr, self.sr, num_channels=2, buffer_size=n, reset=False)
                y = np.asarray(y, dtype=F32)
                if y.ndim == 1:
                    y = y[None, :]
                mono = y.mean(axis=0) if y.shape[0] > 1 else y[0]
                if len(mono) != n:
                    z = np.zeros(n, F32)
                    z[:min(n, len(mono))] = mono[:n]
                    mono = z
                live[tr.idx] = np.ascontiguousarray(mono, dtype=F32)
            except Exception as e:
                slot.error = str(e)
                slot.bypass = True
                self.last_error = f"{slot.name}: {e}"
        self._midi_live = live

    def _tape_bus(self, L, R, n, bus, playing):
        """Tape character on the mix (built-in model), plus hiss."""
        x = np.stack([L, R])
        if not self.tape_on or self.per_track_tape:
            # Eco recording: no tape at all. Per-track mode: the tape was applied on each track.
            return L, R
        x = bus.tp.saturate(x, self.sr, self.sat)
        if playing:
            x = bus.tp.add_hiss(x, self.sr, self.hiss, self.age)
        x = bus.tp.age_loss(x, self.sr, self.age)
        if playing:
            x = bus.tp.damage(x, self.sr, self.damage)
        if x.shape[0] == 1:
            x = np.vstack([x, x])
        return np.ascontiguousarray(x[0], dtype=F32), np.ascontiguousarray(x[1], dtype=F32)

    def _mix_block(self, pos, n, bus, inp, live):
        sr = self.sr
        playing = (self.state == "play") if live else True
        L = np.zeros(n, F32)
        R = np.zeros(n, F32)
        tape_on = self.tape_on
        per_track = self.per_track_tape and tape_on
        base = idx = None
        if playing:
            base = pos + np.arange(n) * self.speed
            if tape_on and not per_track:
                idx = base + bus.wf.offsets(n, sr, self.wow, self.flutter, self.damage)
                np.maximum(idx, min(base[0], 0), out=idx)
            else:
                idx = base
        if live:
            self._run_instruments(n)
            self._live_inputs(inp, n)

        any_solo = any(t.solo for t in self.tracks)
        auto = self.auto_bypass
        for tr in self.tracks:
            sig = None
            if live and tr.armed and tr.source == "desktop":
                if self.recording and playing:
                    continue  # you hear the desktop directly; keep the old tape quiet
            elif live and tr.armed and (tr.source == "midi" or (inp is not None and self.nin > 0)):
                mon = self.monitor
                if tr.source == "midi" and mon == "direct":
                    mon = "auto"  # the interface can't monitor a synth: always hear the instrument
                if mon == "direct" and self.recording:
                    continue  # the interface monitors the input itself; keep the old tape quiet
                if mon == "input" or (mon == "auto" and (not playing or self.recording)):
                    sig = self._live_in.get(tr.idx)
            if sig is None and playing and tr.tape.length > 0:
                sig = self._play_track(tr, bus, n, base, idx, per_track)
            active = self.fx_active(tr.fx)
            sleep = False
            if active:
                if self.eco and tr.mute:
                    sleep = True  # ECO: a muted track's plug-ins don't run
                elif auto:
                    silent = sig is None or float(np.abs(sig).max()) < SILENT_IN
                    if not silent:
                        tr.fx_quiet = 0.0
                    elif tr.fx_quiet >= QUIET_HOLD:
                        sleep = True  # nothing comes in and the tail has died away
                self._mark_idle(tr.fx, sleep)
                if sleep:
                    active = False
            if sig is None:
                if not active:
                    continue
                sig = np.zeros(n, F32)  # keep feeding the inserts so reverb/delay tails ring out
            a = (tr.pan + 1.0) * math.pi / 4
            if sig.ndim == 2:  # stereo track: pan works as balance
                gl = F32(1.0 if tr.pan <= 0 else 1.0 - tr.pan)
                gr = F32(1.0 if tr.pan >= 0 else 1.0 + tr.pan)
                st_in = np.stack([sig[0] * gl, sig[1] * gr])
            else:
                st_in = None
            if active:
                y = self._run_fx(tr.fx, st_in if st_in is not None else
                                 np.stack([sig * F32(math.cos(a)), sig * F32(math.sin(a))]))
                if y.shape[0] == 1:
                    y = np.vstack([y, y])
                yl, yr = y[0], y[1]
                if auto:
                    if float(np.abs(y).max()) < SILENT_OUT:
                        tr.fx_quiet += n / sr
                    else:
                        tr.fx_quiet = 0.0
            else:
                yl = yr = None
            if live:
                pk = float(np.abs(sig).max()) if yl is None else float(max(np.abs(yl).max(), np.abs(yr).max()))
                if pk > tr.peak:
                    tr.peak = pk
            if tr.mute or (any_solo and not tr.solo):
                continue
            g = tr.gain
            if g <= 0:
                continue
            if yl is None and st_in is not None:
                L += st_in[0] * F32(g)
                R += st_in[1] * F32(g)
            elif yl is None:
                L += sig * F32(g * math.cos(a))
                R += sig * F32(g * math.sin(a))
            else:
                L += yl * F32(g)
                R += yr * F32(g)

        L, R = self._tape_bus(L, R, n, bus, playing)

        if self.fx_active(self.master_fx):
            sleep = False
            if auto:
                if max(float(np.abs(L).max()), float(np.abs(R).max())) >= SILENT_IN:
                    self._master_quiet = 0.0
                elif self._master_quiet >= QUIET_HOLD:
                    sleep = True
            self._mark_idle(self.master_fx, sleep)
            if not sleep:
                y = self._run_fx(self.master_fx, np.stack([L, R]))
                if auto:
                    if float(np.abs(y).max()) < SILENT_OUT:
                        self._master_quiet += n / sr
                    else:
                        self._master_quiet = 0.0
                if y.shape[0] == 1:
                    L, R = y[0].copy(), y[0].copy()
                else:
                    L, R = y[0].copy(), y[1].copy()

        mg = F32(db_to_gain(self.master_db))
        L *= mg
        R *= mg
        if self.mono:
            m = (L + R) * F32(0.5)
            L, R = m, m.copy()
        return L, R

    # ----------------------------------------------------------- export/render
    def render_mix(self, start_s, end_s, progress=None, cancel=None):
        """Offline mixdown (no click, no inputs). Returns an (n, 2) array."""
        self.stop()
        self.rendering = True
        self.reset_fx()
        try:
            return self._render(start_s, end_s, progress, cancel)
        finally:
            self.reset_fx()
            self.rendering = False

    def _render(self, start_s, end_s, progress, cancel):
        bus = BusState(seed=1234)
        sr = self.sr
        skip = self.master_latency()  # master insert / tape delay is cut from the start
        pos = start_s * sr
        end = end_s * sr + skip * self.speed
        block = 4096
        parts = []
        total = max(1.0, end - pos)
        first = pos
        while pos < end:
            if cancel is not None and cancel():
                return None
            L, R = self._mix_block(pos, block, bus, None, live=False)
            parts.append(np.stack([L, R], 1))
            pos += block * self.speed
            if progress is not None:
                progress(min(1.0, (pos - first) / total))
        if not parts:
            return np.zeros((0, 2), F32)
        out = np.concatenate(parts)
        n_out = int((end_s - start_s) * sr / self.speed)
        return np.clip(out[skip:skip + n_out], -1.0, 1.0)

    # ---------------------------------------------------------------- sessioni
    def reset(self):
        self.stop()
        with self.lock:
            self.tracks = [Track(i) for i in range(NUM_TRACKS)]
            self.master_fx = [None] * fxmod.MAX_SLOTS
            for k, v in self.TAPE_DEFAULTS.items():
                setattr(self, k, v)
            self.pos = 0.0
            self.loop = False
            self.punch = False
            self.take = None
            self.loc_a = self.loc_b = 0.0
            self.mono = False
            self.tape_bypass = False
            self.metro = False
            self.bpm = 120.0
            self.undo = []
        self.dirty = False

    # session files live in session.py: these keep the engine's own interface
    def save_session(self, path):
        session.save_session(self, path)

    def load_session(self, path, vst_loader=None, inst_loader=None):
        return session.load_session(self, path, vst_loader, inst_loader)

    def save_preset(self, path):
        session.save_preset(self, path)

    def load_preset(self, path, vst_loader=None, inst_loader=None):
        return session.load_preset(self, path, vst_loader, inst_loader)

    def settings_doc(self):
        return session.settings_doc(self)

    @staticmethod
    def new_tracks():
        return [Track(i) for i in range(NUM_TRACKS)]

    def install(self, tracks, master_fx, values, keep_audio=False, locators=None):
        """Swaps in a whole new set of tracks, master inserts and settings at once (a session
        or a preset being loaded). keep_audio: the tracks keep the tape they had."""
        self.stop()
        with self.lock:
            if keep_audio:      # a preset: frozen tracks get their original audio back
                for new, old in zip(tracks, self.tracks):
                    new.tape = old.tape if old.frozen is None else old.frozen["tape"]
                    new.var = old.var
            self.tracks = tracks
            self.master_fx = master_fx
            for k, v in values.get("tape", {}).items():
                setattr(self, k, v)
            for k in ("eco", "tape_bypass", "tape_engine", "bpm", "metro", "mono", "metro_db", "metro_sound", "monitor"):
                if k in values:
                    setattr(self, k, values[k])
            if locators is not None:
                self.loop, self.loc_a, self.loc_b = locators["loop"], locators["loc_a"], locators["loc_b"]
                self.punch = bool(locators.get("punch", False))
            if not keep_audio:
                self.pos = 0.0
                self.undo = []
        metronome.sounds(self.metro_sound, self.sr)
        self.dirty = keep_audio

    def import_wav(self, k, path, at_seconds):
        x, fsr = wavio.read_wav(path)
        data = session.wav_to_tape(x, fsr, self.sr)
        with self.lock:
            self.tracks[k].tape.write(int(at_seconds * self.sr), data)
        self.dirty = True

    def clear_track(self, k):
        """Erases a track's audio (a frozen track: both versions, and it is no longer frozen)."""
        self.unfreeze_track(k)
        with self.lock:
            self.tracks[k].tape.clear()
        self.dirty = True
