"""Dependency-free WAV reading/writing (PCM 8/16/24/32-bit and float 32/64)."""
import struct

import numpy as np


def write_wav(path, data, sr, bits=24):
    """Writes a float array (n,) or (n, channels) to a WAV file."""
    x = np.asarray(data, dtype=np.float32)
    if x.ndim == 1:
        x = x[:, None]
    ch = x.shape[1]
    x = np.clip(x, -1.0, 1.0)
    # PCM: the same scale read_wav divides by (2^(bits-1)), so a file reads back at the level
    # it was written; only +1.0 itself has to stop one step short
    if bits == 16:
        pcm = np.clip(np.round(x * 32768.0), -32768, 32767).astype("<i2").tobytes()
        tag = 1
    elif bits == 24:
        i = np.clip(np.round(x * 8388608.0), -8388608, 8388607).astype("<i4")
        pcm = i.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
        tag = 1
    elif bits == 32:
        pcm = x.astype("<f4").tobytes()
        tag = 3
    else:
        raise ValueError("unsupported bit depth")
    align = ch * bits // 8
    with open(path, "wb") as f:
        f.write(b"RIFF")
        f.write(struct.pack("<I", 36 + len(pcm)))
        f.write(b"WAVE")
        f.write(b"fmt ")
        f.write(struct.pack("<IHHIIHH", 16, tag, ch, int(sr), int(sr) * align, align, bits))
        f.write(b"data")
        f.write(struct.pack("<I", len(pcm)))
        f.write(pcm)


def read_wav(path):
    """Returns (float32 array (n, channels), sample rate)."""
    with open(path, "rb") as f:
        buf = f.read()
    if buf[:4] != b"RIFF" or buf[8:12] != b"WAVE":
        raise ValueError("Not a valid WAV file")
    p = 12
    fmt = None
    data = None
    while p + 8 <= len(buf):
        cid = buf[p:p + 4]
        size = struct.unpack("<I", buf[p + 4:p + 8])[0]
        body = buf[p + 8:p + 8 + size]
        if cid == b"fmt ":
            tag, ch, sr, _, _, bits = struct.unpack("<HHIIHH", body[:16])
            if tag == 0xFFFE and len(body) >= 26:
                tag = struct.unpack("<H", body[24:26])[0]
            fmt = (tag, ch, sr, bits)
        elif cid == b"data":
            data = body
        p += 8 + size + (size & 1)
    if fmt is None or data is None:
        raise ValueError("Incomplete WAV file")
    tag, ch, sr, bits = fmt
    if tag not in (1, 3):
        raise ValueError(f"WAV format {tag} is not supported (use PCM or float)")
    if ch < 1 or bits not in (8, 16, 24, 32, 64):
        raise ValueError(f"{bits}-bit WAV files are not supported")
    bps = bits // 8
    usable = len(data) - len(data) % (bps * ch)
    data = data[:usable]
    if tag == 1:
        if bits == 8:
            x = (np.frombuffer(data, np.uint8).astype(np.float32) - 128.0) / 128.0
        elif bits == 16:
            x = np.frombuffer(data, "<i2").astype(np.float32) / 32768.0
        elif bits == 24:
            a = np.frombuffer(data, np.uint8).reshape(-1, 3).astype(np.int32)
            i = a[:, 0] | (a[:, 1] << 8) | (a[:, 2] << 16)
            i = (i << 8) >> 8
            x = i.astype(np.float32) / 8388608.0
        elif bits == 32:
            x = np.frombuffer(data, "<i4").astype(np.float32) / 2147483648.0
        else:
            raise ValueError(f"{bits}-bit PCM is not supported")
    elif tag == 3:
        if bits == 32:
            x = np.frombuffer(data, "<f4").astype(np.float32)
        elif bits == 64:
            x = np.frombuffer(data, "<f8").astype(np.float32)
        else:
            raise ValueError("Unsupported float format")
    return x.reshape(-1, ch), sr


def resample(x, sr_from, sr_to):
    """Simple linear resampling (mono)."""
    if sr_from == sr_to or len(x) == 0:
        return x.astype(np.float32)
    n_out = int(round(len(x) * sr_to / sr_from))
    t = np.arange(n_out) * (sr_from / sr_to)
    return np.interp(t, np.arange(len(x)), x).astype(np.float32)
