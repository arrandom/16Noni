"""Tape character for 16Nøni.

- WowFlutter: one transport modulation shared by every track (like a real tape path).
- BuiltinTape: saturation with pre/de-emphasis, hiss, age (gap/spacing loss + head bump)
  and damage (oxide level wander, soft dropouts) on the mix bus.
- CHOW Tape Model support: when the VST3 is installed it can replace the built-in
  saturation/age/damage, either once on the mix or once per track.
"""
import math
import os

import numpy as np

try:
    import pedalboard as pb
except Exception:  # pragma: no cover
    pb = None

F32 = np.float32
CHOW_NAME = "CHOWTapeModel"


# ------------------------------------------------------------------ wow & flutter
class WowFlutter:
    """Returns read-position offsets (in tape samples). Wow: slow, drifting, uneven
    capstan/reel speed. Flutter: capstan rotation and its harmonics."""

    def __init__(self, rng, rate_mul=None):
        self.rng = rng
        self.ph = rng.uniform(0, 2 * math.pi, 6)
        self.amp = np.zeros(6)
        self.drift = 0.0
        self.var = 1.0
        # per-machine (or per-track) speed of each wow/flutter component
        self.rate_mul = np.ones(6) if rate_mul is None else np.asarray(rate_mul, float)

    def offsets(self, n, sr, wow, flutter, damage):
        rng = self.rng
        dt = n / sr
        sq = math.sqrt(dt)
        # slow random processes (Ornstein-Uhlenbeck): wow rate drift and depth variance
        self.drift += -self.drift * dt / 3.0 + rng.normal() * sq * 0.45
        self.var += (1.0 - self.var) * dt / 1.2 + rng.normal() * sq * (0.25 + 0.6 * damage)
        self.var = min(1.8, max(0.25, self.var))
        wdep = 0.012 * wow ** 1.5 + 0.004 * damage       # peak pitch deviation (fraction)
        fdep = 0.006 * flutter ** 1.2 + 0.002 * damage
        freqs = np.array([0.55 * (1 + 0.3 * math.tanh(self.drift)), 0.13, 1.9, 9.0, 18.0, 27.0]) * self.rate_mul
        devs = np.array([wdep * self.var, wdep * 0.45, wdep * 0.12, fdep, fdep * 0.45, fdep * 0.25])
        amps = devs * sr / (2 * math.pi * freqs)
        t = np.arange(n) / sr
        out = np.zeros(n)
        for i in range(len(freqs)):
            if amps[i] == 0 and self.amp[i] == 0:
                self.ph[i] = (self.ph[i] + 2 * math.pi * freqs[i] * dt) % (2 * math.pi)
                continue
            a = np.linspace(self.amp[i], amps[i], n, endpoint=False)
            out += a * np.sin(self.ph[i] + 2 * math.pi * freqs[i] * t)
            self.ph[i] = (self.ph[i] + 2 * math.pi * freqs[i] * dt) % (2 * math.pi)
        self.amp = amps
        return out


def hiss_level(hiss, age):
    """Knob 0..1 -> RMS level. 2% ≈ -90 dBFS, 10% ≈ -78, 25% ≈ -65, 50% ≈ -50, 100% ≈ -30 dBFS."""
    if hiss <= 0.001:
        return 0.0
    db = -100.0 + 70.0 * math.sqrt(hiss) + 4.0 * age
    return 10 ** (db / 20)


# ------------------------------------------------------------------ built-in tape
class BuiltinTape:
    """Works on (channels, n) blocks: 2 channels on the mix, 1 channel per track."""

    def __init__(self, rng):
        self.rng = rng
        self.ok = pb is not None
        if self.ok:
            self.pre = pb.HighShelfFilter(3000, 0.0, 0.7)
            self.post = pb.HighShelfFilter(3000, 0.0, 0.7)
            self.age_hp = pb.HighpassFilter(20)
            self.bump = pb.PeakFilter(70, 0.0, 0.9)
            self.lp1 = pb.LowpassFilter(20000)
            self.lp2 = pb.LowpassFilter(20000)
            self.shelf = pb.HighShelfFilter(5000, 0.0, 0.7)
            self.age_chain = pb.Pedalboard([self.age_hp, self.bump, self.lp1, self.lp2, self.shelf])
            self.hiss_chain = pb.Pedalboard([pb.HighpassFilter(250), pb.LowpassFilter(12000)])
            self.drop_lp = pb.LowpassFilter(1800)
        self._set = {}
        self.am = 0.0
        self.am_db = 0.0
        self.drop_t = 0
        self.drop_len = 0
        self.drop_depth = 0.0

    def _param(self, key, obj, attr, value):
        if self._set.get(key) != value:
            self._set[key] = value
            setattr(obj, attr, value)

    @staticmethod
    def _run(p, x, sr):
        return np.asarray(p.process(np.ascontiguousarray(x, dtype=F32), sr, reset=False), dtype=F32)

    def saturate(self, x, sr, sat, bias=0.0):
        """Frequency-dependent saturation, as tape's record pre-emphasis does.
        bias: small per-track asymmetry (alignment differences between tracks)."""
        if sat <= 0.001 or not self.ok:
            return x
        emph = round(7.0 * sat, 2)
        self._param("pre", self.pre, "gain_db", emph)
        self._param("post", self.post, "gain_db", -emph)
        x = self._run(self.pre, x, sr)
        d = 10 ** (sat * 18.0 / 20.0)           # up to +18 dB into the curve
        b = (0.06 + bias) * sat                  # bias asymmetry -> even harmonics
        tb = math.tanh(d * b)
        makeup = d ** 0.3
        y = ((np.tanh(d * (x + b)) - tb) / d * makeup).astype(F32)
        return self._run(self.post, y, sr)

    def add_hiss(self, x, sr, hiss, age, scale=1.0):
        lvl = hiss_level(hiss, age) * scale
        if lvl <= 0:
            return x
        noise = self.rng.standard_normal(x.shape).astype(F32)
        if self.ok:
            noise = self._run(self.hiss_chain, noise, sr) * F32(1.6)
        return x + noise * F32(lvl)

    def age_loss(self, x, sr, age):
        """Gap/spacing loss (HF roll-off), head bump, low cut and a duller top shelf."""
        if age <= 0.001 or not self.ok:
            return x
        fc = round(20000 * (2400 / 20000) ** min(1.2, age), -1)
        self._param("hp", self.age_hp, "cutoff_frequency_hz", round(20 + 45 * age, 1))
        self._param("bump", self.bump, "gain_db", round(4.0 * age, 2))
        self._param("lp1", self.lp1, "cutoff_frequency_hz", fc)
        self._param("lp2", self.lp2, "cutoff_frequency_hz", min(20000.0, fc * 1.6))
        self._param("shelf", self.shelf, "gain_db", round(-5.0 * age, 2))
        return self._run(self.age_chain, x, sr)

    def damage(self, x, sr, dmg):
        """Worn tape: slow level wander from uneven oxide and short soft dropouts that lose
        treble first. No clicks or crackle (that's vinyl, not tape)."""
        if dmg <= 0.001:
            self.am_db = 0.0
            return x
        rng = self.rng
        n = x.shape[1]
        dt = n / sr
        self.am += -self.am * dt / 0.35 + rng.normal() * math.sqrt(dt) * 1.1
        am_db = -abs(self.am) * 2.5 * dmg
        env = np.zeros(n)
        if self.drop_len <= 0 and rng.random() < dmg * 0.45 * dt:
            self.drop_len = int(sr * rng.uniform(0.04, 0.22))
            self.drop_t = 0
            self.drop_depth = rng.uniform(4.0, 14.0) * dmg ** 0.7
        if self.drop_len > 0:
            tt = (self.drop_t + np.arange(n)) / self.drop_len
            env = np.sin(np.pi * np.clip(tt, 0.0, 1.0)) ** 2
            self.drop_t += n
            if self.drop_t >= self.drop_len:
                self.drop_len = 0
        gain_db = np.linspace(self.am_db, am_db, n, endpoint=False) - self.drop_depth * env
        self.am_db = am_db
        g = (10 ** (gain_db / 20)).astype(F32)
        if self.ok:
            lp = self._run(self.drop_lp, x, sr)
            k = (env * 0.85).astype(F32)
            x = x * (1 - k) + lp * k
        return (x * g).astype(F32)


class TrackVariation:
    """Hidden, fixed per-track differences (like the channels of a real multitrack: no two
    record/playback cards are aligned exactly alike). Each one is 2–10% away from the knob's
    value, up or down; multipliers keep 0 at 0."""

    def __init__(self, idx, seed=1607):
        r = np.random.default_rng(seed * 100 + idx)

        def dev(size=None):
            return 1.0 + r.choice([-1.0, 1.0], size) * r.uniform(0.02, 0.10, size)

        self.sat = dev()
        self.age = dev()
        self.damage = dev()
        self.hiss = dev()
        self.wow = dev()
        self.flutter = dev()
        self.bias = 0.06 * (dev() - 1.0)   # asymmetry: the same 2–10% of the base bias
        self.rates = dev(6)                # speeds of the wow/flutter components
        self.seed = seed * 100 + idx


# ------------------------------------------------------------------ CHOW Tape Model
def find_chow(dirs):
    """Path of the CHOW Tape Model VST3 binary, or None."""
    for d in dirs:
        p = os.path.join(d, CHOW_NAME + ".vst3")
        if os.path.isdir(p):
            inner = os.path.join(p, "Contents", "x86_64-win", CHOW_NAME + ".vst3")
            if os.path.isfile(inner):
                return inner
            return p
        if os.path.isfile(p):
            return p
    return None


def load_chow(path):
    """Must run on the process main thread (VST3 hosting)."""
    return pb.load_plugin(path)


def chow_settings(sat, age, damage):
    """16Nøni's knobs mapped onto CHOW's controls. Wow/flutter stay off in CHOW: they are
    applied once to the whole tape path so all tracks move together."""
    return dict(
        tape_mode="RK2", oversampling_factor=1.0, oversampling_factor_render=1.0,
        oversampling_render_like_real_time=True, wow_flutter_on_off=False,
        compression_on_off=False, input_filters_on_off=False, tone_on_off=False, dry_wet=100.0,
        tape_on_off=True,
        # CHOW's own "drive" also changes the level a lot (-54 dB at 0), so it stays at its
        # unity point and the knob drives the tape with input gain instead, with an output
        # trim measured so that a -18 dBFS signal keeps its level (louder parts compress).
        tape_drive=0.6,
        tape_saturation=round(0.3 + 0.6 * sat, 2),
        input_gain=round(18.0 * sat, 1),
        output_gain=round(-float(np.interp(sat, [0, 0.25, 0.5, 0.75, 1.0], [-2.7, 3.2, 4.8, 6.6, 9.0])), 1),
        tape_bias=0.5,
        loss_on_off=age > 0.005,
        tape_speed=round(15.0 * (0.25 ** age), 2),            # 15 ips -> 3.75 ips
        tape_spacing=round(0.1 + 3.9 * age ** 1.5, 2),
        playhead_gap=round(1.0 + 9.0 * age ** 1.5, 2),
        degrade_on_off=damage > 0.005,
        degrade_depth=round(0.5 * damage, 2),
        degrade_amount=round(0.6 * damage, 2),
        degrade_variance=0.4,
        degrade_envelope=0.3,
        chew_on_off=damage > 0.05,
        chew_depth=round(0.45 * damage, 2),
        chew_freq=0.3,
        chew_variance=0.6,
    )


def apply_chow(plugin, settings, cache):
    """Sets only what changed (cache: dict kept per plug-in instance)."""
    for k, v in settings.items():
        if cache.get(k) == v:
            continue
        try:
            setattr(plugin, k, v)
            cache[k] = v
        except Exception:
            cache[k] = v  # a value the plug-in rejects: don't retry every time
