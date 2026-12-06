"""Desktop audio capture (what Windows is playing) through WASAPI loopback, via the
soundcard package. A background thread fills a small buffer; the audio callback reads
one block at a time."""
import threading
import time

import numpy as np

try:
    import warnings

    import soundcard as sc
    # WASAPI flags a "discontinuity" whenever Windows has been silent: harmless here
    warnings.filterwarnings("ignore", message="data discontinuity in recording")
except Exception:  # not installed / not Windows
    sc = None

F32 = np.float32


def available():
    return sc is not None


def list_sources():
    """Playback devices that can be captured: [(id, name)]."""
    if sc is None:
        return []
    try:
        return [(m.id, m.name) for m in sc.all_microphones(include_loopback=True) if m.isloopback]
    except Exception:
        return []


def default_name():
    try:
        return sc.default_speaker().name
    except Exception:
        return ""


class DesktopCapture:
    """Captures a playback device (None = the Windows default output) at the given rate."""

    TARGET = 0.012  # seconds kept in the buffer: enough to ride over scheduling jitter

    def __init__(self, sr, device_id=None):
        self.sr = int(sr)
        self.device_id = device_id
        self.name = ""
        self.error = None
        self._buf = np.zeros((0, 2), F32)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.buffered = 0          # frames waiting when the last block was read (for alignment)
        self._thread = threading.Thread(target=self._run, name="desktop-audio", daemon=True)
        self._thread.start()

    def _run(self):
        try:
            import ctypes
            ctypes.windll.ole32.CoInitializeEx(None, 0)  # COM for this thread (WASAPI)
        except Exception:
            pass
        try:
            if self.device_id is None:
                spk = sc.default_speaker()
                mic = sc.get_microphone(spk.id, include_loopback=True)
            else:
                mic = sc.get_microphone(self.device_id, include_loopback=True)
            self.name = mic.name
            with mic.recorder(samplerate=self.sr, channels=2, blocksize=128) as rec:
                while not self._stop.is_set():
                    d = rec.record(numframes=None)
                    if d is None or len(d) == 0:
                        time.sleep(0.002)
                        continue
                    d = np.asarray(d, dtype=F32)
                    if d.ndim == 1:
                        d = np.stack([d, d], 1)
                    elif d.shape[1] == 1:
                        d = np.repeat(d, 2, axis=1)
                    elif d.shape[1] > 2:
                        d = d[:, :2]
                    with self._lock:
                        self._buf = np.concatenate([self._buf, d])
                        limit = int(self.sr * 0.25)
                        if len(self._buf) > limit:  # nobody is reading: don't grow forever
                            self._buf = self._buf[-limit:]
        except Exception as e:
            self.error = str(e)

    def read(self, n):
        """n frames (n, 2). Pads with silence when Windows plays nothing, and drops old audio
        when the two clocks drift apart, so the delay stays around TARGET."""
        with self._lock:
            buf = self._buf
            keep = n + int(self.TARGET * self.sr)
            if len(buf) > keep + n:
                buf = buf[len(buf) - keep:]
            self.buffered = len(buf)
            out = buf[:n]
            self._buf = buf[n:]
        if len(out) < n:
            out = np.concatenate([np.zeros((n - len(out), 2), F32), out])
        return out

    def close(self):
        self._stop.set()
