"""Session files (.16n) and session presets (.16np).

This module knows the file format; the engine only plays and records. Reading builds the
new tracks and inserts first and hands them to Engine.install(), which swaps them in at once.

Layout of a saved session: <folder>/<Name>.16n plus <folder>/Tracks/NN Track name.wav
(32-bit float, mono or stereo). A preset is the same document without any audio."""
import json
import os

import numpy as np

import fx as fxmod
import wavio

VERSION = 4
_BAD_CHARS = '\\/:*?"<>|'


def track_file_name(idx, name):
    """'01 Guitar.wav': the track number keeps the files in order and unique."""
    safe = "".join(ch for ch in name if ch not in _BAD_CHARS).strip() or f"Track {idx + 1}"
    return f"{idx + 1:02d} {safe}.wav"


def _slots_doc(slots):
    return [s.to_dict() if s else None for s in slots]


def settings_doc(engine):
    """Everything about the session except its audio: track names, inputs, mixer, inserts,
    tape character, metronome. A session preset is exactly this."""
    tracks = [dict(name=tr.name, fader_db=tr.fader_db, pan=tr.pan, mute=tr.mute,
                   solo=tr.solo, inputs=list(tr.inputs), source=tr.source,
                   instrument=tr.inst[0].to_dict() if tr.inst[0] else None,
                   fx=_slots_doc(tr.fx), pre=_slots_doc(tr.pre)) for tr in engine.tracks]
    return dict(app="16Noni", version=VERSION, tracks=tracks, eco=engine.eco,
                master_fx=_slots_doc(engine.master_fx),
                master_db=engine.master_db, tape_engine=engine.tape_engine,
                tape={k: getattr(engine, k) for k in engine.TAPE_DEFAULTS},
                mono=engine.mono, bpm=engine.bpm, metro=engine.metro, metro_db=engine.metro_db,
                metro_sound=engine.metro_sound, monitor=engine.monitor)


def _write_json(path, doc):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2, ensure_ascii=False)


def _remove_stale(folder, written, num_tracks):
    """Removes this session's old track files (a track renamed or erased since)."""
    for fn in os.listdir(folder):
        low = fn.lower()
        if (low.endswith(".wav") and low not in written and len(low) > 3 and low[:2].isdigit()
                and low[2] == " " and 1 <= int(low[:2]) <= num_tracks):
            try:
                os.remove(os.path.join(folder, fn))
            except OSError:
                pass


def save_session(engine, path):
    """Writes path (.16n) and the audio of every recorded track in <its folder>/Tracks."""
    folder = os.path.join(os.path.dirname(os.path.abspath(path)), "Tracks")
    os.makedirs(folder, exist_ok=True)
    files, written = [], set()
    for tr in engine.tracks:
        fname = None
        if tr.tape.length > 0:
            base = track_file_name(tr.idx, tr.name)
            wavio.write_wav(os.path.join(folder, base), tr.tape.to_array(), engine.sr, bits=32)
            fname = "Tracks/" + base
            written.add(base.lower())
        files.append(fname)
    _remove_stale(folder, written, len(engine.tracks))
    doc = settings_doc(engine)
    for td, fname in zip(doc["tracks"], files):
        td["file"] = fname
    doc.update(sr=engine.sr, loop=engine.loop, loc_a=engine.loc_a, loc_b=engine.loc_b)
    _write_json(path, doc)
    engine.dirty = False


def save_preset(engine, path):
    doc = settings_doc(engine)
    doc["preset"] = True
    _write_json(path, doc)


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_session(engine, path, vst_loader=None, inst_loader=None):
    """Replaces the session (settings and audio). Returns a list of warnings."""
    return apply_doc(engine, _read_json(path), os.path.dirname(path), vst_loader, inst_loader,
                     keep_audio=False)


def load_preset(engine, path, vst_loader=None, inst_loader=None):
    """Applies a preset (or the settings of a session file): the recorded audio and the
    locators stay as they are. Returns a list of warnings."""
    return apply_doc(engine, _read_json(path), None, vst_loader, inst_loader, keep_audio=True)


def wav_to_tape(x, fsr, sr):
    """WAV data (n, ch) -> (n,) mono or (2, n) stereo at the session rate."""
    if x.shape[1] >= 2 and not np.array_equal(x[:, 0], x[:, 1]):
        return np.stack([wavio.resample(x[:, 0], fsr, sr), wavio.resample(x[:, 1], fsr, sr)])
    return wavio.resample(x[:, 0] if x.shape[1] >= 2 else x.mean(axis=1), fsr, sr)


def _load_slots(slots, docs, loader, warnings, what):
    for j, d in enumerate((docs or [])[:len(slots)]):
        try:
            slots[j] = fxmod.slot_from_dict(d, loader)
        except Exception as e:
            warnings.append(f"{what} {j + 1}: {e}")


def apply_doc(engine, doc, root, vst_loader=None, inst_loader=None, keep_audio=False):
    """Builds tracks and inserts from a session document, then installs them in the engine.
    root: the session folder (to find the audio), or None with keep_audio=True."""
    vst_loader = vst_loader or fxmod.load_vst3
    inst_loader = inst_loader or fxmod.load_instrument
    tracks = engine.new_tracks()
    warnings = []
    for tr, td in zip(tracks, doc.get("tracks", [])):
        tr.name = td.get("name", tr.name)
        tr.fader_db = float(td.get("fader_db", 0.0))
        tr.pan = float(td.get("pan", 0.0))
        tr.mute = bool(td.get("mute", False))
        tr.solo = bool(td.get("solo", False))
        tr.source = td.get("source", "audio")
        inst = td.get("instrument")
        if inst:
            try:
                tr.inst[0] = inst_loader(inst["path"], inst.get("state"))
                tr.inst[0].bypass = bool(inst.get("bypass", False))
            except Exception as e:
                warnings.append(f"{tr.name}, instrument: {e}")
        if "inputs" in td:
            tr.inputs = tuple(int(c) for c in td["inputs"]) or (0,)
        else:  # version 1 sessions
            tr.inputs = (int(td.get("input_ch", tr.idx)),)
        _load_slots(tr.fx, td.get("fx"), vst_loader, warnings, f"{tr.name}, insert")
        _load_slots(tr.pre, td.get("pre"), vst_loader, warnings, f"{tr.name}, pre-record insert")
        if td.get("file") and not keep_audio:
            try:
                x, fsr = wavio.read_wav(os.path.join(root, td["file"]))
                tr.tape.write(0, wav_to_tape(x, fsr, engine.sr))
            except Exception as e:
                warnings.append(f"{tr.name}: {e}")
    master_fx = [None] * fxmod.MAX_SLOTS
    _load_slots(master_fx, doc.get("master_fx"), vst_loader, warnings, "Master, insert")

    eng = doc.get("tape_engine", engine.tape_engine)
    values = dict(
        tape={k: float(v) for k, v in doc.get("tape", {}).items() if k in engine.TAPE_DEFAULTS},
        eco=bool(doc.get("eco", False)),
        # sessions from versions with the CHOW engines keep their mix / per-track choice
        tape_engine="builtin_tracks" if eng in ("builtin_tracks", "chow_tracks") else "builtin",
        bpm=float(doc.get("bpm", 120)), metro=bool(doc.get("metro", False)),
        mono=bool(doc.get("mono", False)), metro_db=float(doc.get("metro_db", engine.metro_db)),
        metro_sound=doc.get("metro_sound", engine.metro_sound), monitor=doc.get("monitor", "auto"))
    locators = None if keep_audio else dict(loop=bool(doc.get("loop", False)),
                                            loc_a=float(doc.get("loc_a", 0)),
                                            loc_b=float(doc.get("loc_b", 0)))
    engine.install(tracks, master_fx, values, keep_audio=keep_audio, locators=locators)
    return warnings
