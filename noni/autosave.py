"""Autosave and recovery after a crash.

While a session has unsaved changes, a copy of it is kept in a recovery folder (next to
the config file): the session document plus one WAV per recorded track. Only tracks whose
audio changed since the last autosave are written again, in a background thread; the
document is written last, so the folder always describes complete files. Saving the
session, starting or opening another one, or quitting normally removes the copy; after a
crash it is still there, and 16Nøni offers to recover it at the next start."""
import json
import os
import shutil
import struct
import threading
import time

import numpy as np

import session

DOC = "recovery.16n"


def default_folder(config_path):
    """~/.16noni.json -> ~/.16noni_recovery"""
    return os.path.splitext(config_path)[0] + "_recovery"


def _replace(path, write):
    """Writes path through a temporary file, so a crash never leaves half a file."""
    tmp = path + ".part"
    write(tmp)
    os.replace(tmp, path)


CHUNK = 1 << 16   # frames read and written at a time (~1.5 s)


def write_tape(path, tape, n, stereo, sr):
    """Writes the first n frames of a tape track as a 32-bit float WAV (the format sessions
    use), a chunk at a time: a long take is never copied whole, which would hold up the
    audio thread long enough to cause a dropout."""
    ch = 2 if stereo else 1
    size = n * ch * 4
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36 + size) + b"WAVE")
        f.write(b"fmt " + struct.pack("<IHHIIHH", 16, 3, ch, int(sr), int(sr) * ch * 4, ch * 4, 32))
        f.write(b"data" + struct.pack("<I", size))
        for s in range(0, n, CHUNK):
            m = min(CHUNK, n - s)
            x = tape.read(s, m)
            if ch == 2:
                x = (x if x.ndim == 2 else np.stack([x, x])).T
            elif x.ndim == 2:
                x = x[0]
            f.write(np.clip(x, -1.0, 1.0).astype("<f4").tobytes())
            time.sleep(0)  # let the audio thread in between chunks


class Autosaver:
    def __init__(self, folder):
        self.folder = folder
        self.doc_path = os.path.join(folder, DOC)
        self.last = 0.0          # time.monotonic() of the last autosave started
        self.error = None        # the last failure, if any (shown once by the app)
        self._written = {}       # track index -> tape version in the recovery folder
        self._thread = None

    # ------------------------------------------------------------ saving
    def busy(self):
        return self._thread is not None and self._thread.is_alive()

    def wait(self):
        if self._thread is not None:
            self._thread.join()

    def audio_changed(self, engine):
        """True when a track's audio differs from what the recovery folder holds."""
        for tr in engine.tracks:
            want = tr.tape.version if tr.tape.length > 0 else None
            orig = tr.frozen["tape"].version if tr.frozen is not None else None
            if self._written.get(tr.idx) != want or self._written.get(f"{tr.idx}o") != orig:
                return True
        return False

    def save(self, engine, origin=None):
        """Takes the settings on the calling thread and writes them, and the changed tracks'
        audio (read off the tape as it goes), in the background. origin: the session file it
        came from, if any. Not while recording: a track that changes during the write gets a
        new version, so it is simply written again next time."""
        if self.busy():
            return False
        doc = session.settings_doc(engine)
        doc.update(sr=engine.sr, loop=engine.loop, punch=engine.punch, loc_a=engine.loc_a, loc_b=engine.loc_b,
                   origin=origin, saved_at=time.time())
        audio, versions = {}, {}
        for tr, td in zip(engine.tracks, doc["tracks"]):
            if tr.tape.length > 0:
                name = f"{tr.idx + 1:02d}.wav"
                td["file"] = "Tracks/" + name
                versions[tr.idx] = tr.tape.version
                if self._written.get(tr.idx) != tr.tape.version:
                    audio[name] = (tr.tape, tr.tape.length, tr.tape.stereo)
            else:
                td["file"] = None
                versions[tr.idx] = None
            td["frozen"], versions[f"{tr.idx}o"] = None, None
            if tr.frozen is not None:       # a frozen track: its audio from before, too
                orig = tr.frozen["tape"]
                name = f"{tr.idx + 1:02d} original.wav"
                td["frozen"] = session.frozen_doc(tr, "Tracks/" + name)
                versions[f"{tr.idx}o"] = orig.version
                if self._written.get(f"{tr.idx}o") != orig.version:
                    audio[name] = (orig, orig.length, orig.stereo)
        self.last = time.monotonic()
        self._thread = threading.Thread(target=self._write, args=(doc, audio, versions, engine.sr),
                                        name="autosave", daemon=True)
        self._thread.start()
        return True

    def _write(self, doc, audio, versions, sr):
        try:
            tracks = os.path.join(self.folder, "Tracks")
            os.makedirs(tracks, exist_ok=True)
            for name, (tape, n, stereo) in audio.items():
                _replace(os.path.join(tracks, name),
                         lambda p, tape=tape, n=n, stereo=stereo: write_tape(p, tape, n, stereo, sr))
            keep = {td["file"][len("Tracks/"):] for td in doc["tracks"] if td["file"]}
            keep |= {td["frozen"]["file"][len("Tracks/"):] for td in doc["tracks"] if td["frozen"]}
            for fn in os.listdir(tracks):
                if fn not in keep:
                    try:
                        os.remove(os.path.join(tracks, fn))
                    except OSError:
                        pass

            def write_doc(p):
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(doc, f, indent=1)
            _replace(self.doc_path, write_doc)
            self._written = versions
            self.error = None
        except Exception as e:  # a full disk must not stop the recording
            self.error = str(e)
            self._written = {}

    # ------------------------------------------------------------ recovery
    def found(self):
        """The document of a session left by a crash, or None."""
        try:
            doc = session.read_doc(self.doc_path)
        except (OSError, ValueError):
            return None
        return doc

    def clear(self):
        """The session was saved or deliberately left: no copy to keep."""
        self.wait()
        self._written = {}
        if os.path.isdir(self.folder):
            shutil.rmtree(self.folder, ignore_errors=True)

    def discard(self):
        """Recovery declined: the copy is kept once more, aside, until the next decline."""
        self.wait()
        self._written = {}
        if os.path.isdir(self.folder):
            aside = self.folder + "_declined"
            shutil.rmtree(aside, ignore_errors=True)
            try:
                os.replace(self.folder, aside)
            except OSError:
                shutil.rmtree(self.folder, ignore_errors=True)
