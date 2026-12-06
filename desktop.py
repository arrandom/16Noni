"""Desktop audio capture (what Windows is playing) through WASAPI loopback, via the
soundcard package. A background thread fills a ring buffer; the audio callback reads one
block at a time, with a small cushion against scheduling jitter and a gentle, continuous
rate correction for the drift between the two sound devices' clocks (no gaps, no jumps)."""
import sys
import threading
import time

import numpy as np

import importlib.util
import warnings

F32 = np.float32
_sc = None


def _soundcard():
    """Imported only when desktop audio is actually used, and never on the main thread at
    start-up: soundcard sets up COM when it is imported, and done before PortAudio starts it
    hides every ASIO driver."""
    global _sc
    if _sc is None:
        import soundcard
        # WASAPI flags a "discontinuity" whenever Windows has been silent: harmless here
        warnings.filterwarnings("ignore", message="data discontinuity in recording")
        _sc = soundcard
    return _sc


def available():
    return sys.platform == "win32" and importlib.util.find_spec("soundcard") is not None


def list_sources():
    """Playback devices that can be captured: [(id, name)]."""
    if not available():
        return []
    try:
        sc = _soundcard()
        return [(m.id, m.name) for m in sc.all_microphones(include_loopback=True) if m.isloopback]
    except Exception:
        return []


def default_name():
    try:
        return _soundcard().default_speaker().name
    except Exception:
        return ""


class DesktopCapture:
    """Captures a playback device (None = the Windows default output) at the given rate."""

    TARGET = 0.045      # seconds of cushion kept between capture and playback
    WASAPI_BUF = 0.25   # seconds Windows buffers for us if Python is briefly busy
    MAX_ADJ = 0.004     # rate correction limit (±0.4%: inaudible)

    def __init__(self, sr, device_id=None):
        self.sr = int(sr)
        self.device_id = device_id
        self.name = ""
        self.error = None
        self.lost = 0               # times Windows reported dropped data
        self.underruns = 0          # times playback ran dry and had to refill
        size = int(self.sr * 2)
        self._ring = np.zeros((size, 2), F32)
        self._size = size
        self._w = 0                 # frames written (absolute)
        self._r = 0.0               # read position (absolute, fractional)
        self._lock = threading.Lock()
        self._filling = True
        self._ratio = 1.0
        self.buffered = 0
        self.delay = int(self.TARGET * self.sr)  # fixed capture delay, for placing the take
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="desktop-audio", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------ capture thread
    def _run(self):
        try:
            import ctypes
            ctypes.windll.ole32.CoInitializeEx(None, 0)  # COM for this thread (WASAPI)
        except Exception:
            pass
        try:
            sc = _soundcard()
            if self.device_id is None:
                mic = sc.get_microphone(sc.default_speaker().id, include_loopback=True)
            else:
                mic = sc.get_microphone(self.device_id, include_loopback=True)
            self.name = mic.name
            # the blocksize sets the WASAPI buffer length: a generous one never overflows
            with mic.recorder(samplerate=self.sr, channels=2, blocksize=int(self.sr * self.WASAPI_BUF)) as rec:
                while not self._stop.is_set():
                    with warnings.catch_warnings(record=True) as w:
                        warnings.simplefilter("always")
                        d = rec.record(numframes=None)
                    if any("discontinuity" in str(x.message) for x in w) and self._w > self.sr:
                        self.lost += 1
                    if d is None or len(d) == 0:
                        time.sleep(0.003)
                        continue
                    d = np.asarray(d, dtype=F32)
                    if d.ndim == 1:
                        d = np.stack([d, d], 1)
                    elif d.shape[1] == 1:
                        d = np.repeat(d, 2, axis=1)
                    elif d.shape[1] > 2:
                        d = d[:, :2]
                    self._push(d)
                    time.sleep(0.004)
        except Exception as e:
            self.error = str(e)

    def _push(self, d):
        n = len(d)
        with self._lock:
            i = self._w % self._size
            k = min(n, self._size - i)
            self._ring[i:i + k] = d[:k]
            if k < n:
                self._ring[:n - k] = d[k:]
            self._w += n
            if self._w - self._r > self._size - 4096:  # nobody reads: keep only the latest audio
                self._r = float(self._w - int(self.TARGET * self.sr))

    # ------------------------------------------------------------ audio callback side
    def read(self, n):
        """n frames (n, 2). Starts (and restarts after Windows has been silent for a while)
        with a short cushion, then follows the capture clock smoothly."""
        target = self.TARGET * self.sr
        with self._lock:
            level = self._w - self._r
            if self._filling:
                if level < target + n:
                    self.buffered = int(level)
                    return np.zeros((n, 2), F32)
                self._filling = False
                self._r = self._w - target - n  # start exactly at the cushion
                level = self._w - self._r
            # slow servo: more audio waiting than the cushion -> read a hair faster
            err = (level - n - target) / target
            want = 1.0 + max(-self.MAX_ADJ, min(self.MAX_ADJ, err * 0.002))
            self._ratio += (want - self._ratio) * 0.05
            pos = self._r + np.arange(n) * self._ratio
            need = int(pos[-1]) + 2
            if need > self._w:  # ran dry (Windows stopped delivering): fade out and refill
                self.underruns += 1
                self._filling = True
                self.buffered = int(level)
                return np.zeros((n, 2), F32)
            i0 = np.floor(pos).astype(np.int64)
            fr = (pos - i0).astype(F32)[:, None]
            a = self._ring[i0 % self._size]
            b = self._ring[(i0 + 1) % self._size]
            out = a + (b - a) * fr
            self._r += n * self._ratio
            self.buffered = int(self._w - self._r)
        return out.astype(F32)

    def close(self):
        self._stop.set()
