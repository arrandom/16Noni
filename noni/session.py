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
from tapestore import TapeTrack

VERSION = 4
_BAD_CHARS = '\\/:*?"<>|'


def track_file_name(idx, name):
    """'01 Guitar.wav': the track number keeps the files in order and unique."""
    safe = "".join(ch for ch in name if ch not in _BAD_CHARS).strip() or f"Track {idx + 1}"
    return f"{idx + 1:02d} {safe}.wav"


def original_file_name(idx, name):
    """'01 Guitar - original.wav': the audio a frozen track had before it was frozen."""
    return track_file_name(idx, name)[:-4] + " - original.wav"


def frozen_doc(tr, file):
    """What a session keeps about a frozen track (None if it is not), its original audio in file."""
    if tr.frozen is None:
        return None
    return dict(file=file, pan=tr.frozen["pan"], bypass=list(tr.frozen["bypass"]))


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
                master_db=engine.master_db, tape_engine=engine.tape_engine, tape_bypass=engine.tape_bypass,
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
    files, frozen, written = [], [], set()
    for tr in engine.tracks:
        fname = None
        if tr.tape.length > 0:
            base = track_file_name(tr.idx, tr.name)
            wavio.write_wav(os.path.join(folder, base), tr.tape.to_array(), engine.sr, bits=32)
            fname = "Tracks/" + base
            written.add(base.lower())
        files.append(fname)
        orig = None
        if tr.frozen is not None:
            base = original_file_name(tr.idx, tr.name)
            wavio.write_wav(os.path.join(folder, base), tr.frozen["tape"].to_array(), engine.sr, bits=32)
            orig = frozen_doc(tr, "Tracks/" + base)
            written.add(base.lower())
        frozen.append(orig)
    _remove_stale(folder, written, len(engine.tracks))
    doc = settings_doc(engine)
    for td, fname, fz in zip(doc["tracks"], files, frozen):
        td["file"] = fname
        td["frozen"] = fz
    doc.update(sr=engine.sr, loop=engine.loop, punch=engine.punch, loc_a=engine.loc_a, loc_b=engine.loc_b)
    _write_json(path, doc)
    engine.dirty = False


def save_preset(engine, path):
    doc = settings_doc(engine)
    doc["preset"] = True
    _write_json(path, doc)


def read_doc(path):
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    if not isinstance(doc, dict):
        raise ValueError("Not a 16Nøni session file")
    return doc


def plugin_paths(doc):
    """Every plug-in file (VST3 effect or instrument) a session or preset document names."""
    out = []

    def add(d):
        if isinstance(d, dict) and d.get("kind") != "builtin" and isinstance(d.get("path"), str):
            out.append(d["path"])
    tracks = doc.get("tracks")
    for td in tracks if isinstance(tracks, list) else []:
        if not isinstance(td, dict):
            continue
        add(td.get("instrument"))
        for key in ("fx", "pre"):
            for d in td.get(key) or []:
                add(d)
    for d in doc.get("master_fx") or []:
        add(d)
    return out


def load_session(engine, path, vst_loader=None, inst_loader=None):
    """Replaces the session (settings and audio). Returns a list of warnings."""
    return apply_doc(engine, read_doc(path), os.path.dirname(path), vst_loader, inst_loader,
                     keep_audio=False)


def load_preset(engine, path, vst_loader=None, inst_loader=None):
    """Applies a preset (or the settings of a session file): the recorded audio and the
    locators stay as they are. Returns a list of warnings."""
    return apply_doc(engine, read_doc(path), None, vst_loader, inst_loader, keep_audio=True)


def audio_path(root, rel):
    """The full path of a track file named in a session, which must lie inside the session
    folder: a file from someone else can't make 16Nøni read elsewhere, or reach out to a
    network share (Windows would offer it your sign-in)."""
    if not isinstance(rel, str) or not rel or "\0" in rel or ":" in rel or rel.replace("/", "\\").startswith("\\"):
        raise ValueError("the audio file is not inside the session folder")
    base = os.path.realpath(root)
    full = os.path.realpath(os.path.join(base, rel))
    if os.path.commonpath([os.path.normcase(base), os.path.normcase(full)]) != os.path.normcase(base):
        raise ValueError("the audio file is not inside the session folder")
    return full


def _num(v, lo, hi, default):
    """A number from a file, kept in its range (NaN, infinity and text give the default)."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x or x in (float("inf"), float("-inf")):
        return default
    return min(hi, max(lo, x))


# knob ranges of the values a session file holds
TAPE_RANGES = dict(sat=(0, 1), wow=(0, 1), flutter=(0, 1), hiss=(0, 1), age=(0, 1), damage=(0, 1),
                   speed=(0.5, 1.5), master_db=(-60, 6))
MAX_INPUT = 63


def wav_to_tape(x, fsr, sr):
    """WAV data (n, ch) -> (n,) mono or (2, n) stereo at the session rate."""
    if x.shape[1] >= 2 and not np.array_equal(x[:, 0], x[:, 1]):
        return np.stack([wavio.resample(x[:, 0], fsr, sr), wavio.resample(x[:, 1], fsr, sr)])
    return wavio.resample(x[:, 0] if x.shape[1] >= 2 else x.mean(axis=1), fsr, sr)


def _load_slots(slots, docs, loader, warnings, what):
    for j, d in enumerate((docs if isinstance(docs, list) else [])[:len(slots)]):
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
    docs = doc.get("tracks")
    for tr, td in zip(tracks, docs if isinstance(docs, list) else []):
        if not isinstance(td, dict):
            continue
        name = td.get("name")
        tr.name = name[:64] if isinstance(name, str) and name.strip() else tr.name
        tr.fader_db = _num(td.get("fader_db"), -60, 6, 0.0)
        tr.pan = _num(td.get("pan"), -1, 1, 0.0)
        tr.mute = bool(td.get("mute", False))
        tr.solo = bool(td.get("solo", False))
        src = td.get("source", "audio")
        tr.source = src if src in ("audio", "midi", "desktop") else "audio"
        inst = td.get("instrument")
        if inst:
            try:
                tr.inst[0] = inst_loader(inst["path"], inst.get("state"))
                tr.inst[0].bypass = bool(inst.get("bypass", False))
            except Exception as e:
                warnings.append(f"{tr.name}, instrument: {e}")
        raw = td["inputs"] if "inputs" in td else [td.get("input_ch", tr.idx)]  # version 1: one number
        ins = tuple(int(_num(c, 0, MAX_INPUT, 0)) for c in (raw if isinstance(raw, list) else [])[:2])
        tr.inputs = ins or (0,)
        _load_slots(tr.fx, td.get("fx"), vst_loader, warnings, f"{tr.name}, insert")
        _load_slots(tr.pre, td.get("pre"), vst_loader, warnings, f"{tr.name}, pre-record insert")
        if td.get("file") and not keep_audio:
            try:
                x, fsr = wavio.read_wav(audio_path(root, td["file"]))
                tr.tape.write(0, wav_to_tape(x, fsr, engine.sr))
            except Exception as e:
                warnings.append(f"{tr.name}: {e}")
        fz = td.get("frozen")
        if isinstance(fz, dict) and fz.get("file") and not keep_audio and tr.tape.length:
            try:
                x, fsr = wavio.read_wav(audio_path(root, fz["file"]))
                orig = TapeTrack()
                orig.write(0, wav_to_tape(x, fsr, engine.sr))
                byp = fz.get("bypass")
                byp = (list(byp) if isinstance(byp, list) else []) + [None] * fxmod.MAX_SLOTS
                tr.frozen = dict(tape=orig, pan=_num(fz.get("pan"), -1, 1, 0.0),
                                 bypass=[None if b is None else bool(b) for b in byp[:fxmod.MAX_SLOTS]])
            except Exception as e:
                warnings.append(f"{tr.name}, audio before freezing: {e} (the track stays as printed)")
    master_fx = [None] * fxmod.MAX_SLOTS
    _load_slots(master_fx, doc.get("master_fx"), vst_loader, warnings, "Master, insert")

    eng = doc.get("tape_engine", engine.tape_engine)
    tape = doc.get("tape")
    sound, monitor = doc.get("metro_sound"), doc.get("monitor")
    values = dict(
        tape={k: _num(v, *TAPE_RANGES[k], engine.TAPE_DEFAULTS[k])
              for k, v in (tape.items() if isinstance(tape, dict) else []) if k in TAPE_RANGES},
        eco=bool(doc.get("eco", False)),
        tape_bypass=bool(doc.get("tape_bypass", False)),
        # sessions from versions with the CHOW engines keep their mix / per-track choice
        tape_engine="builtin_tracks" if eng in ("builtin_tracks", "chow_tracks") else "builtin",
        bpm=_num(doc.get("bpm"), 30, 300, 120.0), metro=bool(doc.get("metro", False)),
        mono=bool(doc.get("mono", False)), metro_db=_num(doc.get("metro_db"), -40, 6, engine.metro_db),
        metro_sound=sound if isinstance(sound, str) else engine.metro_sound,
        monitor=monitor if monitor in ("auto", "input", "tape", "direct") else "auto")
    end = 60 * 60
    locators = None if keep_audio else dict(loop=bool(doc.get("loop", False)), punch=bool(doc.get("punch", False)),
                                            loc_a=_num(doc.get("loc_a"), 0, end, 0.0),
                                            loc_b=_num(doc.get("loc_b"), 0, end, 0.0))
    engine.install(tracks, master_fx, values, keep_audio=keep_audio, locators=locators)
    return warnings
