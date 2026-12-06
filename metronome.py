"""Metronome sounds: short samples synthesised once per sample rate (accent + normal beat)."""
import numpy as np

F32 = np.float32
SOUNDS = ["Beep", "Click", "Woodblock", "Cowbell", "Hi-hat", "Rimshot"]
_cache = {}


def _env(n, sr, decay, attack=0.0005):
    t = np.arange(n) / sr
    a = np.minimum(1.0, t / attack) if attack > 0 else 1.0
    return a * np.exp(-t / decay)


def _hp(x, k=0.95):
    """One-pole high-pass, enough to take the body out of a noise burst."""
    y = np.empty_like(x)
    prev_x = prev_y = 0.0
    for i, v in enumerate(x):
        prev_y = k * (prev_y + v - prev_x)
        prev_x = v
        y[i] = prev_y
    return y


def _make(name, sr, accent):
    rng = np.random.default_rng(16 if accent else 61)
    if name == "Beep":
        n = int(0.04 * sr)
        f = 1760.0 if accent else 1046.0
        x = np.sin(2 * np.pi * f * np.arange(n) / sr) * _env(n, sr, 0.006, 0)
    elif name == "Click":
        n = int(0.012 * sr)
        x = _hp(rng.standard_normal(n), 0.8 if accent else 0.9) * _env(n, sr, 0.0018 if accent else 0.0013)
        x *= 1.4
    elif name == "Woodblock":
        n = int(0.08 * sr)
        f = 1250.0 if accent else 880.0
        t = np.arange(n) / sr
        sweep = f * (1 + 0.08 * np.exp(-t / 0.004))  # a tiny pitch drop at the strike
        ph = 2 * np.pi * np.cumsum(sweep) / sr
        x = (np.sin(ph) + 0.35 * np.sin(2.73 * ph)) * _env(n, sr, 0.016)
        x += 0.25 * _hp(rng.standard_normal(n)) * _env(n, sr, 0.002)
    elif name == "Cowbell":
        n = int(0.25 * sr)
        t = np.arange(n) / sr
        f1, f2 = (587.0, 845.0) if accent else (540.0, 800.0)
        sq = np.sign(np.sin(2 * np.pi * f1 * t)) + np.sign(np.sin(2 * np.pi * f2 * t))
        sq = _hp(sq * 0.5, 0.97)
        x = sq * (0.75 * _env(n, sr, 0.012) + 0.25 * _env(n, sr, 0.09))
    elif name == "Hi-hat":
        n = int(0.09 * sr)
        x = _hp(_hp(rng.standard_normal(n), 0.7), 0.7) * _env(n, sr, 0.028 if accent else 0.016)
    else:  # Rimshot
        n = int(0.06 * sr)
        t = np.arange(n) / sr
        x = (np.sin(2 * np.pi * (1700 if accent else 1450) * t) * _env(n, sr, 0.007)
             + 0.6 * _hp(rng.standard_normal(n), 0.85) * _env(n, sr, 0.004)
             + 0.4 * np.sin(2 * np.pi * 420 * t) * _env(n, sr, 0.012))
    x = x / (np.abs(x).max() + 1e-9) * (1.0 if accent else 0.72)
    return x.astype(F32)


def sounds(name, sr):
    """-> (accent, normal) float32 sample buffers at full scale."""
    if name not in SOUNDS:
        name = "Beep"
    key = (name, int(sr))
    if key not in _cache:
        _cache[key] = (_make(name, sr, True), _make(name, sr, False))
    return _cache[key]
