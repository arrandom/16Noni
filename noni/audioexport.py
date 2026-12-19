"""Writing exported audio as WAV (24-bit), FLAC (24-bit, lossless) or MP3 (320 kbps).

The format follows the file's extension. FLAC and MP3 are written by pedalboard (already
needed for the effects), so nothing else has to be installed. MP3 only exists at 32, 44.1
and 48 kHz: a session at a higher rate is resampled for it. MP3 also adds a little silence
at the start (encoder delay), so stems, which must stay aligned, are WAV or FLAC only."""
import os

import numpy as np

import wavio

FORMATS = {".wav": "WAV 24-bit", ".flac": "FLAC 24-bit", ".mp3": "MP3 320 kbps"}
STEM_FORMATS = (".wav", ".flac")
MP3_RATES = (32000, 44100, 48000)
CHUNK = 1 << 16


def extension(path, fallback=".wav"):
    """The export format of path: its extension if it is one we write, else fallback."""
    ext = os.path.splitext(path)[1].lower()
    return ext if ext in FORMATS else fallback


def with_extension(path, ext):
    """path with ext added when it has none of ours (a name typed without one)."""
    return path if os.path.splitext(path)[1].lower() in FORMATS else path + ext


def filetypes(first=".wav", only=None):
    """For a save dialog: every format (or only these), the preferred one first."""
    exts = [e for e in (only or FORMATS)]
    exts.sort(key=lambda e: e != first)
    return [(FORMATS[e], "*" + e) for e in exts]


def mp3_rate(sr):
    """The rate an MP3 of a session at sr is written at."""
    if sr in MP3_RATES or sr < MP3_RATES[0]:
        return sr
    return 44100 if sr % 44100 == 0 else 48000


def write(path, data, sr):
    """Writes data ((n,) or (n, channels), floats) to path in the format of its extension."""
    ext = extension(path, None)
    if ext is None:
        raise ValueError(f"Unknown audio format: {path}")
    if ext == ".wav":
        wavio.write_wav(path, data, sr, 24)
        return
    from pedalboard.io import AudioFile, StreamResampler
    x = np.asarray(data, np.float32)
    x = (x[None, :] if x.ndim == 1 else x.T)            # pedalboard wants (channels, n)
    ch = x.shape[0]
    rate, kw = sr, {"bit_depth": 24}
    if ext == ".mp3":
        rate, kw = mp3_rate(sr), {"quality": 320}
    rs = StreamResampler(sr, rate, ch) if rate != sr else None
    tmp = os.path.splitext(path)[0] + ".part" + ext   # pedalboard picks the format by extension
    try:
        with AudioFile(tmp, "w", rate, ch, **kw) as f:
            for s in range(0, x.shape[1], CHUNK):
                y = np.ascontiguousarray(np.clip(x[:, s:s + CHUNK], -1.0, 1.0))
                f.write(rs.process(y) if rs is not None else y)
            if rs is not None:
                f.write(rs.process(None))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
