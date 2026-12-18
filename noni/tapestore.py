"""The tape itself: each track's audio, in chunks allocated only where something was
recorded (an hour of empty tape costs nothing). Mono tracks hold (n,) data, stereo ones (2, n)."""
import itertools

import numpy as np

F32 = np.float32
CHUNK = 1 << 19                 # the tape is cut into chunks of ~11 s (at 48 kHz)


class Lane:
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
        """Reads at fractional positions (varispeed, wow and flutter): linear interpolation."""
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
        c = Lane()
        c.chunks = {k: v.copy() for k, v in self.chunks.items()}
        c.length = self.length
        return c


_versions = itertools.count(1)


class TapeTrack:
    """A track on the tape: mono, or stereo once something stereo is recorded or imported on
    it (the desktop audio, a stereo WAV). Mono data is (n,), stereo data is (2, n).
    version: a number that changes whenever the audio does, and that no other track (not even
    one made later) ever has: autosave writes a track again only when it differs."""

    def __init__(self):
        self.l = Lane()
        self.r = None
        self.version = next(_versions)

    @property
    def stereo(self):
        return self.r is not None

    @property
    def length(self):
        return max(self.l.length, self.r.length if self.r is not None else 0)

    def clear(self):
        self.l.clear()
        self.r = None
        self.version = next(_versions)

    def make_stereo(self):
        if self.r is None:
            self.r = self.l.copy()  # what was there stays centred
            self.version = next(_versions)

    def read(self, start, n):
        if self.r is None:
            return self.l.read(start, n)
        return np.stack([self.l.read(start, n), self.r.read(start, n)])

    def write(self, start, data):
        self.version = next(_versions)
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
