"""16Nøni audio engine: 16-track tape, transport, mixer, inserts and tape character."""
import json
import collections
import math
import os
import threading

import numpy as np

import fx as fxmod
import metronome
import tape as tapemod
import wavio

# sounddevice ships an ASIO-enabled PortAudio build: this switch turns it on.
os.environ.setdefault("SD_ENABLE_ASIO", "1")

try:
    import sounddevice as sd
except Exception:  # pragma: no cover - permette di avviare la UI anche senza audio
    sd = None

NUM_TRACKS = 16
CHUNK = 1 << 19                 # il nastro è diviso in blocchi da ~11 s (a 48 kHz)
MAX_TAPE_SECONDS = 60 * 60      # un'ora di nastro
FIR_TAPS = 63
F32 = np.float32


def db_to_gain(db):
    return 0.0 if db <= -60.0 else 10.0 ** (db / 20.0)


class _Lane:
    """One channel of a tape track: audio in chunks allocated only when used."""

    def __init__(self):
        self.chunks = {}
        self.length = 0

    def clear(self):
        self.chunks = {}
        self.length = 0

    def read(self, start, n):
        out = np.zeros(n, F32)
        if n <= 0 or not self.chunks:
            return out
        s, e = start, start + n
        s0, e0 = max(s, 0), min(e, self.length)
        p = s0
        while p < e0:
            ci, off = divmod(p, CHUNK)
            take = min(CHUNK - off, e0 - p)
            c = self.chunks.get(ci)
            if c is not None:
                out[p - s:p - s + take] = c[off:off + take]
            p += take
        return out

    def write(self, start, data):
        data = np.asarray(data, F32)
        if start < 0:
            data = data[-start:]
            start = 0
        n = len(data)
        p, i = start, 0
        while i < n:
            ci, off = divmod(p, CHUNK)
            take = min(CHUNK - off, n - i)
            c = self.chunks.get(ci)
            if c is None:
                c = np.zeros(CHUNK, F32)
                self.chunks[ci] = c
            c[off:off + take] = data[i:i + take]
            p += take
            i += take
        if n:
            self.length = max(self.length, start + n)

    def read_interp(self, idx):
        """Legge a posizioni frazionarie (per varispeed, wow e flutter)."""
        i0 = np.floor(idx).astype(np.int64)
        base = int(i0[0]) if len(i0) else 0
        base = min(base, int(i0.min()))
        m = int(i0.max()) - base + 2
        win = self.read(base, m)
        j = i0 - base
        f = (idx - i0).astype(F32)
        return win[j] * (1.0 - f) + win[j + 1] * f

    def to_array(self):
        return self.read(0, self.length)

    def copy(self):
        c = _Lane()
        c.chunks = {k: v.copy() for k, v in self.chunks.items()}
        c.length = self.length
        return c


class TapeTrack:
    """A track on the tape: mono, or stereo once something stereo is recorded or imported on
    it (the desktop audio, a stereo WAV). Mono data is (n,), stereo data is (2, n)."""

    def __init__(self):
        self.l = _Lane()
        self.r = None

    @property
    def stereo(self):
        return self.r is not None

    @property
    def length(self):
        return max(self.l.length, self.r.length if self.r is not None else 0)

    def clear(self):
        self.l.clear()
        self.r = None

    def make_stereo(self):
        if self.r is None:
            self.r = self.l.copy()  # what was there stays centred

    def read(self, start, n):
        if self.r is None:
            return self.l.read(start, n)
        return np.stack([self.l.read(start, n), self.r.read(start, n)])

    def write(self, start, data):
        data = np.asarray(data, F32)
        if data.ndim == 2:
            if self.r is None and not np.array_equal(data[0], data[1]):
                self.make_stereo()
            if self.r is None:
                self.l.write(start, data[0])
            else:
                self.l.write(start, data[0])
                self.r.write(start, data[1])
        else:
            self.l.write(start, data)
            if self.r is not None:
                self.r.write(start, data)

    def read_interp(self, idx):
        if self.r is None:
            return self.l.read_interp(idx)
        return np.stack([self.l.read_interp(idx), self.r.read_interp(idx)])

    def to_array(self):
        """(n,) or (n, 2), as WAV files want it."""
        n = self.length
        if self.r is None:
            return self.l.read(0, n)
        return np.stack([self.l.read(0, n), self.r.read(0, n)], 1)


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
        self.peak = 0.0

    @property
    def gain(self):
        return db_to_gain(self.fader_db)


class BusState:
    """Stato del bus master (filtri, modulazioni) – separato per il live e per l'export."""

    def __init__(self, seed=None):
        self.mod_t = 0.0
        self.fir_state = [np.zeros(FIR_TAPS - 1, F32), np.zeros(FIR_TAPS - 1, F32)]
        self.drop_gain = 1.0
        self.drop_left = 0
        self.drop_depth = 0.0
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


def lowpass_taps(fc, sr):
    fc = min(fc, 0.49 * sr)
    m = np.arange(FIR_TAPS) - (FIR_TAPS - 1) / 2
    h = np.sinc(2 * fc / sr * m) * np.blackman(FIR_TAPS)
    h /= h.sum()
    return h.astype(F32)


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
        self.loc_a = 0.0               # secondi
        self.loc_b = 0.0
        self.monitor = "auto"          # auto | input | tape
        self.lat_auto = 0
        self.lat_extra_ms = 0.0
        self.wind_rate = 24.0
        self.bus = BusState()
        self._taps = {}
        self.undo = []
        self.xruns = 0
        self.last_error = None
        self.dirty = False
        self.lock = threading.RLock()
        self.master_fx = [None] * fxmod.MAX_SLOTS
        self.rendering = False
        # tape engine: "builtin", "chow_mix" (CHOW once on the mix) or "chow_tracks" (one per track)
        self.chow_path = tapemod.find_chow(fxmod.default_vst3_dirs())
        self.tape_engine = "chow_mix" if self.chow_path else "builtin"
        self.chow_mix = None
        self.chow_track = [None] * NUM_TRACKS
        self.eco = False              # Eco: while recording, tape simulation off and plug-ins in low latency
        self.pre_enabled = False      # pre-record insert slots in use (Options menu)
        self.auto_bypass = True       # skip insert chains that have no audio going through them
        self._live_in = {}
        self._master_quiet = 0.0
        self.midi_q = collections.deque(maxlen=4096)
        self._midi_live = {}
        self.lat_out = 0
        self._chow_cache = {}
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
        self._taps = {}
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

    # ----------------------------------------------------------- CHOW tape engine
    @staticmethod
    def _plugin_latency(p):
        if p is None:
            return 0
        try:
            return max(0, int(p.reported_latency_samples or 0))
        except Exception:
            return 0

    @property
    def eco_active(self):
        return self.eco and self.recording

    @property
    def tape_on(self):
        return not self.eco_active

    @property
    def per_track_tape(self):
        return self.tape_engine in ("builtin_tracks", "chow_tracks")

    def master_latency(self):
        lat = self.chain_latency(self.master_fx)
        if self.tape_engine == "chow_mix" and self.tape_on:
            lat += self._plugin_latency(self.chow_mix)
        return lat

    def chow_instances(self):
        out = [self.chow_mix] + list(self.chow_track)
        return [p for p in out if p is not None]

    def apply_tape_params(self):
        """Pushes the tape knobs to every CHOW instance (called from the UI thread)."""
        if self.chow_mix is not None:
            s = tapemod.chow_settings(self.sat, self.age, self.damage)
            tapemod.apply_chow(self.chow_mix, s, self._chow_cache.setdefault(id(self.chow_mix), {}))
        for tr, p in zip(self.tracks, self.chow_track):
            if p is not None:  # each track slightly different, like the channels of a real machine
                v = tr.var
                s = tapemod.chow_settings(min(1.0, self.sat * v.sat), min(1.0, self.age * v.age),
                                          min(1.0, self.damage * v.damage))
                tapemod.apply_chow(p, s, self._chow_cache.setdefault(id(p), {}))

    def _chow(self, p, x):
        try:
            return np.asarray(p.process(np.ascontiguousarray(x, dtype=F32), self.sr, reset=False), dtype=F32)
        except Exception as e:
            self.last_error = f"CHOW Tape: {e}"
            self.tape_engine = "builtin"
            return x

    # ----------------------------------------------------- latency measurement
    def start_measure(self, in_ch):
        """Plays three short bursts and records them back through a loopback cable."""
        sr = self.sr
        nb = int(0.003 * sr)
        tt = np.arange(nb) / sr
        tmpl = (np.hanning(nb) * np.sin(2 * np.pi * 2000 * tt)).astype(F32)
        starts = [int(sr * s) for s in (0.25, 0.85, 1.45)]
        sig = np.zeros(int(sr * 2.2), F32)
        for s in starts:
            sig[s:s + nb] = 0.5 * tmpl
        self.stop()
        self._meas = dict(out=sig, cap=np.zeros(len(sig), F32), pos=0, ch=in_ch, tmpl=tmpl,
                          starts=starts, done=False)

    def measure_result(self):
        """None while running; otherwise (samples, quality) or raises if nothing came back."""
        m = self._meas
        if m is None or not m["done"]:
            return None
        self._meas = None
        cap, tmpl, sr = m["cap"], m["tmpl"], self.sr
        corr = np.abs(np.convolve(cap, tmpl[::-1], "valid"))
        noise = float(np.median(corr)) + 1e-9
        lags, peaks = [], []
        for s in m["starts"]:
            w = corr[s:s + int(0.5 * sr)]
            k = int(np.argmax(w))
            lags.append(k)
            peaks.append(float(w[k]))
        if min(peaks) < noise * 20 or max(lags) - min(lags) > 0.002 * sr:
            raise RuntimeError("No clear signal came back. Check the cable from output 1 to the "
                               "chosen input and the input gain, then try again.")
        return int(np.median(lags)), min(peaks) / noise

    def _measure_block(self, inp, n):
        m = self._meas
        p = m["pos"]
        k = max(0, min(n, len(m["out"]) - p))
        out = np.zeros((n, 2), F32)
        out[:k, 0] = m["out"][p:p + k]
        out[:k, 1] = m["out"][p:p + k]
        if inp is not None and k:
            m["cap"][p:p + k] = inp[:k, m["ch"] % max(1, self.nin)]
        m["pos"] = p + n
        if m["pos"] >= len(m["out"]):
            m["done"] = True
        return out

    def any_armed(self):
        return any(t.armed for t in self.tracks)

    def play(self):
        self.state = "play"

    def stop(self, brake=False):
        """brake=True (the transport buttons): a winding tape slows down smoothly."""
        self.recording = False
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
            self.play()

    def record(self):
        """Senza trasporto: parte in registrazione. In play: punch-in / punch-out."""
        if not self.any_armed():
            return False
        if self.nin == 0 and not any(t.armed and t.source in ("midi", "desktop") for t in self.tracks):
            return False
        if self.state == "play":
            if self.recording:
                self.recording = False
            else:
                self.undo = []
                self.recording = True
        else:
            self.undo = []
            self.recording = True
            self.state = "play"
        return True

    def wind(self, direction):
        self.recording = False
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

    def undo_last_take(self):
        if not self.undo or self.recording:
            return False
        with self.lock:
            for k, start, old in reversed(self.undo):
                self.tracks[k].tape.write(start, old)
            self.undo = []
        self.dirty = True
        return True

    def content_seconds(self):
        n = max((t.tape.length for t in self.tracks), default=0)
        return n / self.sr

    # ------------------------------------------------------------------ audio
    def process(self, inp, n):
        if self.rendering:  # plug-ins are busy with the offline mixdown
            return np.zeros((n, 2), F32)
        if self._meas is not None and not self._meas["done"]:
            return self._measure_block(inp, n)
        with self.lock:
            st = self.state
            if st in ("rew", "ff", "brake"):
                self._wind_block(n)
                for t in self.tracks:
                    t.peak = 0.0
                return np.zeros((n, 2), F32)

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
                if self.metro:
                    # the click skips the master, so delay it by the master's latency
                    click = self._click(self.pos - self.master_latency() * self.speed, n)
                    L += click
                    R += click
                self.pos += n * self.speed
                if (self.loop and not self.recording and self.loc_b > self.loc_a
                        and self.pos >= self.loc_b * self.sr):
                    self.pos = self.loc_a * self.sr
                if self.pos >= MAX_TAPE_SECONDS * self.sr:
                    self.stop()

            np.clip(L, -1.0, 1.0, out=L)
            np.clip(R, -1.0, 1.0, out=R)
            return np.stack([L, R], 1)

    def _record(self, inp, n):
        speed = self.speed
        p0 = int(round(self.pos))
        m = int(round(self.pos + n * speed)) - p0
        if m <= 0:
            return
        start_audio = p0 - self.latency_comp
        # MIDI arrives with no input latency: the synth's sound only needs the output side
        start_midi = p0 - int(self.lat_out + self.lat_extra_ms * self.sr / 1000.0 + self.master_latency())
        for k, tr in enumerate(self.tracks):
            if not tr.armed:
                continue
            x = self._live_in.get(k)
            if x is None:
                continue
            pre_lat = self.chain_latency(tr.pre) if self.pre_enabled else 0
            if tr.source == "midi":
                start = start_midi - (tr.inst[0].latency if tr.inst[0] is not None else 0) - pre_lat
            elif tr.source == "desktop":
                # what Windows plays now matches what you hear from the tape now; the capture
                # cushion is a constant (a varying offset would tear the take into pieces)
                cushion = self.desktop.delay if self.desktop is not None else 0
                start = start_midi - pre_lat - cushion
            else:
                start = start_audio - pre_lat
            if start + m <= 0:
                continue
            if m != n:  # varispeed: the tape runs at another speed
                at = np.arange(m) * (n / m)
                if x.ndim == 2:
                    x = np.stack([np.interp(at, np.arange(n), c) for c in x]).astype(F32)
                else:
                    x = np.interp(at, np.arange(n), x).astype(F32)
            self.undo.append((k, start, tr.tape.read(start, m)))
            tr.tape.write(start, x)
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
        for p in self.chow_instances():
            try:
                p.reset()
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

    def _fir(self, x, bus, ch, h):
        buf = np.concatenate([bus.fir_state[ch], x])
        bus.fir_state[ch] = buf[-(FIR_TAPS - 1):]
        if h is None:
            return x
        return np.convolve(buf, h, "valid").astype(F32)

    def _play_track(self, tr, bus, n, base, idx, per_track):
        """Reads one track off the tape. Per-track tape modes give every track its own
        wow/flutter curve and slightly different saturation/age/damage/hiss."""
        sr, v = self.sr, tr.var
        chow = self.chow_track[tr.idx] if (per_track and self.tape_engine == "chow_tracks") else None
        if per_track:
            offs = bus.track_wf(tr).offsets(n, sr, self.wow * v.wow, self.flutter * v.flutter, self.damage * v.damage)
            idx = np.maximum(base + offs, 0)
        lat = self.chain_latency(tr.fx) + self._plugin_latency(chow)
        # plug-in delay compensation: the tape is read ahead by the chain's latency
        sig = tr.tape.read_interp(idx + lat * self.speed if lat else idx)
        if not per_track:
            return sig
        x = sig if sig.ndim == 2 else sig[None, :]
        tp = bus.track_tp(tr)
        if chow is not None:
            x = self._chow(chow, x)
        elif self.tape_engine == "builtin_tracks":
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
        """Tape character on the mix: CHOW (if chosen) or the built-in model, plus hiss."""
        x = np.stack([L, R])
        eng = self.tape_engine
        if not self.tape_on or self.per_track_tape:
            # Eco recording: no tape at all. Per-track modes: the tape was applied on each track.
            return L, R
        if eng == "chow_mix" and self.chow_mix is not None:
            x = self._chow(self.chow_mix, x)
        elif eng == "builtin" or (eng == "chow_mix" and self.chow_mix is None):
            x = bus.tp.saturate(x, self.sr, self.sat)
        if playing:
            x = bus.tp.add_hiss(x, self.sr, self.hiss, self.age)
        if eng == "builtin" or (eng == "chow_mix" and self.chow_mix is None):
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
                np.maximum(idx, 0, out=idx)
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
            self.loc_a = self.loc_b = 0.0
            self.mono = False
            self.metro = False
            self.bpm = 120.0
            self.undo = []
        self.dirty = False

    def save_session(self, path):
        """Writes <folder>/<name>.16n and the audio of every track in <folder>/Tracks
        (the folder layout is chosen by the UI, like Studio One: one folder per session)."""
        folder = os.path.join(os.path.dirname(os.path.abspath(path)), "Tracks")
        os.makedirs(folder, exist_ok=True)
        tracks = []
        written = set()
        for tr in self.tracks:
            fname = None
            safe = "".join(ch for ch in tr.name if ch not in '\\/:*?"<>|').strip() or f"Track {tr.idx + 1}"
            target = os.path.join(folder, f"{tr.idx + 1:02d} {safe}.wav")
            if tr.tape.length > 0:
                fname = "Tracks/" + os.path.basename(target)
                wavio.write_wav(target, tr.tape.to_array(), self.sr, bits=32)
                written.add(os.path.basename(target).lower())
            tracks.append(dict(name=tr.name, fader_db=tr.fader_db, pan=tr.pan, mute=tr.mute,
                               solo=tr.solo, inputs=list(tr.inputs), file=fname, source=tr.source,
                               instrument=tr.inst[0].to_dict() if tr.inst[0] else None,
                               fx=[s.to_dict() if s else None for s in tr.fx],
                               pre=[s.to_dict() if s else None for s in tr.pre]))
        # files of this session's tracks that are now stale (track renamed or erased)
        for fn in os.listdir(folder):
            low = fn.lower()
            if (low.endswith(".wav") and low not in written and len(low) > 3 and low[:2].isdigit()
                    and low[2] == " " and 1 <= int(low[:2]) <= NUM_TRACKS):
                try:
                    os.remove(os.path.join(folder, fn))
                except OSError:
                    pass
        doc = dict(app="16Noni", version=4, sr=self.sr, tracks=tracks, eco=self.eco,
                   master_fx=[s.to_dict() if s else None for s in self.master_fx],
                   master_db=self.master_db, tape_engine=self.tape_engine,
                   tape={k: getattr(self, k) for k in self.TAPE_DEFAULTS},
                   mono=self.mono, bpm=self.bpm, metro=self.metro, metro_db=self.metro_db, metro_sound=self.metro_sound,
                   loop=self.loop,
                   loc_a=self.loc_a, loc_b=self.loc_b, monitor=self.monitor)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=2, ensure_ascii=False)
        self.dirty = False

    def load_session(self, path, vst_loader=None, inst_loader=None):
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        root = os.path.dirname(path)
        new_tracks = [Track(i) for i in range(NUM_TRACKS)]
        warnings = []
        for tr, td in zip(new_tracks, doc.get("tracks", [])):
            tr.name = td.get("name", tr.name)
            tr.fader_db = float(td.get("fader_db", 0.0))
            tr.pan = float(td.get("pan", 0.0))
            tr.mute = bool(td.get("mute", False))
            tr.solo = bool(td.get("solo", False))
            tr.source = td.get("source", "audio")
            if td.get("instrument"):
                try:
                    ld = inst_loader or fxmod.load_instrument
                    tr.inst[0] = ld(td["instrument"]["path"], td["instrument"].get("state"))
                    tr.inst[0].bypass = bool(td["instrument"].get("bypass", False))
                except Exception as e:
                    warnings.append(f"{tr.name}, instrument: {e}")
            if "inputs" in td:
                tr.inputs = tuple(int(c) for c in td["inputs"]) or (0,)
            else:
                tr.inputs = (int(td.get("input_ch", tr.idx)),)
            for j, sd_ in enumerate((td.get("fx") or [])[:fxmod.MAX_SLOTS]):
                try:
                    tr.fx[j] = fxmod.slot_from_dict(sd_, vst_loader or fxmod.load_vst3)
                except Exception as e:
                    warnings.append(f"{tr.name}, insert {j + 1}: {e}")
            for j, sd_ in enumerate((td.get("pre") or [])[:PRE_SLOTS]):
                try:
                    tr.pre[j] = fxmod.slot_from_dict(sd_, vst_loader or fxmod.load_vst3)
                except Exception as e:
                    warnings.append(f"{tr.name}, pre-record insert {j + 1}: {e}")
            if td.get("file"):
                fp = os.path.join(root, td["file"])
                try:
                    x, fsr = wavio.read_wav(fp)
                    tr.tape.write(0, self._wav_to_tape(x, fsr))
                except Exception as e:
                    warnings.append(f"{tr.name}: {e}")
        master_fx = [None] * fxmod.MAX_SLOTS
        for j, sd_ in enumerate((doc.get("master_fx") or [])[:fxmod.MAX_SLOTS]):
            try:
                master_fx[j] = fxmod.slot_from_dict(sd_, vst_loader or fxmod.load_vst3)
            except Exception as e:
                warnings.append(f"Master, insert {j + 1}: {e}")
        self.stop()
        with self.lock:
            self.tracks = new_tracks
            self.master_fx = master_fx
            for k, v in doc.get("tape", {}).items():
                if k in self.TAPE_DEFAULTS:
                    setattr(self, k, float(v))
            self.eco = bool(doc.get("eco", False))
            eng = doc.get("tape_engine", self.tape_engine)
            if eng in ("builtin", "builtin_tracks", "chow_mix", "chow_tracks") and (eng.startswith("builtin") or self.chow_path):
                self.tape_engine = eng
            self.bpm = float(doc.get("bpm", 120))
            self.metro = bool(doc.get("metro", False))
            self.mono = bool(doc.get("mono", False))
            self.metro_db = float(doc.get("metro_db", self.metro_db))
            self.metro_sound = doc.get("metro_sound", self.metro_sound)
            self.loop = bool(doc.get("loop", False))
            self.loc_a = float(doc.get("loc_a", 0))
            self.loc_b = float(doc.get("loc_b", 0))
            self.monitor = doc.get("monitor", "auto")
            self.pos = 0.0
            self.undo = []
        self.dirty = False
        return warnings

    def _wav_to_tape(self, x, fsr):
        """WAV data (n, ch) -> (n,) mono or (2, n) stereo at the session rate."""
        if x.shape[1] >= 2 and not np.array_equal(x[:, 0], x[:, 1]):
            return np.stack([wavio.resample(x[:, 0], fsr, self.sr), wavio.resample(x[:, 1], fsr, self.sr)])
        return wavio.resample(x[:, 0] if x.shape[1] >= 2 else x.mean(axis=1), fsr, self.sr)

    def import_wav(self, k, path, at_seconds):
        x, fsr = wavio.read_wav(path)
        data = self._wav_to_tape(x, fsr)
        with self.lock:
            self.tracks[k].tape.write(int(at_seconds * self.sr), data)
        self.dirty = True

    def clear_track(self, k):
        with self.lock:
            self.tracks[k].tape.clear()
        self.dirty = True
