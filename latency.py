"""Round-trip latency measurement through a loopback cable (output 1 -> an input)."""
import numpy as np

F32 = np.float32


class LoopbackMeasure:
    """Plays three short 2 kHz bursts on both outputs and records one input meanwhile.
    The engine calls block() from the audio callback until done, then result()."""

    def __init__(self, sr, in_ch, nin):
        self.sr = int(sr)
        self.in_ch = in_ch % max(1, nin)
        nb = int(0.003 * sr)
        tt = np.arange(nb) / sr
        self.tmpl = (np.hanning(nb) * np.sin(2 * np.pi * 2000 * tt)).astype(F32)
        self.starts = [int(sr * s) for s in (0.25, 0.85, 1.45)]
        self.out = np.zeros(int(sr * 2.2), F32)
        for s in self.starts:
            self.out[s:s + nb] = 0.5 * self.tmpl
        self.cap = np.zeros(len(self.out), F32)
        self.pos = 0
        self.done = False

    def block(self, inp, n):
        """The next n frames to play (n, 2); stores what came back on the input."""
        p = self.pos
        k = max(0, min(n, len(self.out) - p))
        out = np.zeros((n, 2), F32)
        out[:k, 0] = self.out[p:p + k]
        out[:k, 1] = self.out[p:p + k]
        if inp is not None and k:
            self.cap[p:p + k] = inp[:k, self.in_ch]
        self.pos = p + n
        if self.pos >= len(self.out):
            self.done = True
        return out

    def result(self):
        """(round trip in samples, quality = weakest burst over the noise floor). Raises if
        the bursts didn't come back clearly and consistently."""
        corr = np.abs(np.convolve(self.cap, self.tmpl[::-1], "valid"))
        noise = float(np.median(corr)) + 1e-9
        lags, peaks = [], []
        for s in self.starts:
            w = corr[s:s + int(0.5 * self.sr)]
            k = int(np.argmax(w))
            lags.append(k)
            peaks.append(float(w[k]))
        if min(peaks) < noise * 20 or max(lags) - min(lags) > 0.002 * self.sr:
            raise RuntimeError("No clear signal came back. Check the cable from output 1 to the "
                               "chosen input and the input gain, then try again.")
        return int(np.median(lags)), min(peaks) / noise
