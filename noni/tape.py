"""Tape character for 16Nøni.

- WowFlutter: one transport modulation shared by every track (like a real tape path).
- BuiltinTape: saturation with pre/de-emphasis, hiss, age (gap/spacing loss + head bump)
  and damage (oxide level wander, soft dropouts) on the mix bus.
"""
import math

import numpy as np

try:
    import pedalboard as pb
except Exception:  # pragma: no cover
    pb = None

F32 = np.float32
WF_STEP = 8       # wow/flutter (< 30 Hz) is computed every 8 samples, then interpolated
_GRIDS = {}


def _grid(n, sr):
    """Cached per block size: ramp = k/n (for gain/depth ramps over a block) and t = k/sr."""
    g = _GRIDS.get((n, sr))
    if g is None:
        k = np.arange(n)
        g = _GRIDS[(n, sr)] = (k / n, k / sr)
    return g


def _coarse_grid(n, sr):
    """Cached: control points every WF_STEP samples (both ends included) for a block of n,
    as (sample index, ramp k/n, time k/sr)."""
    key = ("coarse", n, sr)
    g = _GRIDS.get(key)
    if g is None:
        k = np.unique(np.append(np.arange(0, n, WF_STEP), n)).astype(float)
        g = _GRIDS[key] = (k, k / n, k / sr, np.arange(n, dtype=float))
    return g


# ------------------------------------------------------------------ wow & flutter
# components: wow (drifting), slow wow, reel wobble, capstan flutter and two harmonics
_WF_FREQS = np.array([0.55, 0.13, 1.9, 9.0, 18.0, 27.0])
_WF_DEVS = np.array([1.0, 0.45, 0.12, 1.0, 0.45, 0.25])   # share of the wow / flutter depth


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
        self._freqs = _WF_FREQS.copy()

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
        freqs = self._freqs * self.rate_mul
        freqs[0] *= 1 + 0.3 * math.tanh(self.drift)       # the wow rate drifts
        devs = _WF_DEVS * (wdep, wdep, wdep, fdep, fdep, fdep)
        devs[0] *= self.var
        w = (2 * math.pi) * freqs
        amps = devs * sr / w
        if wdep == 0 and fdep == 0 and not self.amp.any():
            out = np.zeros(n)
        else:
            # every component is under 30 Hz: all of them at once, at control points every
            # WF_STEP samples, then interpolated to the block
            k, ramp, t, full = _coarse_grid(n, sr)
            depth = self.amp[:, None] + (amps - self.amp)[:, None] * ramp   # depth glides over the block
            ctl = (depth * np.sin(self.ph[:, None] + w[:, None] * t)).sum(axis=0)
            out = np.interp(full, k, ctl)
        self.ph = (self.ph + w * dt) % (2 * math.pi)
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
        self._sat_key = self._age_key = None   # settings last applied (skip work when unchanged)
        self._sat_curve = None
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
        key = (float(sat), float(bias))
        if key != self._sat_key:  # knobs moved: new emphasis and curve
            self._sat_key = key
            sat, bias = key
            emph = round(7.0 * sat, 2)
            self._param("pre", self.pre, "gain_db", emph)
            self._param("post", self.post, "gain_db", -emph)
            d = 10 ** (sat * 18.0 / 20.0)           # up to +18 dB into the curve
            b = (0.06 + bias) * sat                  # bias asymmetry -> even harmonics
            self._sat_curve = (d, b, math.tanh(d * b), d ** 0.3)
        d, b, tb, makeup = self._sat_curve
        x = self._run(self.pre, x, sr)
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
        if age != self._age_key:  # knob moved: new filter settings
            self._age_key = age = float(age)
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
        if self.drop_len <= 0 and rng.random() < dmg * 0.45 * dt:
            self.drop_len = int(sr * rng.uniform(0.04, 0.22))
            self.drop_t = 0
            self.drop_depth = rng.uniform(4.0, 14.0) * dmg ** 0.7
            if self.ok:
                self.drop_lp.reset()  # the filter only runs during dropouts
        ramp, _t = _grid(n, sr)
        db0, self.am_db = self.am_db, am_db
        if self.drop_len <= 0:
            # just the slow level wander (a fraction of a dB per block): a linear glide
            g0, g1 = 10 ** (db0 / 20), 10 ** (am_db / 20)
            return (x * (g0 + (g1 - g0) * ramp).astype(F32)).astype(F32)
        # a dropout: duller and quieter, with a smooth envelope
        tt = (self.drop_t + np.arange(n)) / self.drop_len
        env = np.sin(np.pi * np.clip(tt, 0.0, 1.0)) ** 2
        self.drop_t += n
        if self.drop_t >= self.drop_len:
            self.drop_len = 0
        gain_db = db0 + (am_db - db0) * ramp - self.drop_depth * env
        if self.ok:
            lp = self._run(self.drop_lp, x, sr)
            k = (env * 0.85).astype(F32)
            x = x * (1 - k) + lp * k
        g = (10 ** (gain_db / 20)).astype(F32)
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
