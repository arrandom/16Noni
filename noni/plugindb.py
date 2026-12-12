"""VST3 plug-in database for the browser: finds plug-ins, reads their vendor and category
without loading them (VST3 moduleinfo.json, the category string the plug-in reports, the
DLL's version resource, the folder it sits in, its name) and keeps the user's organisation
(favourites, own folders, renamed categories, hidden plug-ins)."""
import json
import os
import re
import subprocess
import sys
import tempfile
import time

_FX_SUB = {"analyzer": "Analyzer", "delay": "Delay", "distortion": "Distortion", "dynamics": "Dynamics",
           "eq": "EQ", "filter": "Filter", "generator": "Generator", "mastering": "Mastering",
           "modulation": "Modulation", "pitch shift": "Pitch Shift", "restoration": "Restoration",
           "reverb": "Reverb", "spatial": "Spatial", "surround": "Spatial", "tools": "Tools",
           "network": "Tools", "up-downmix": "Spatial", "ambisonics": "Spatial"}
_INST_SUB = {"synth": "Synth", "sampler": "Sampler", "drum": "Drums", "piano": "Piano", "external": "External"}

# name keywords -> category, for plug-ins that only say "Fx"
_KEYWORDS = [
    ("Reverb", ("reverb", "verb", "room", "hall", "plate", "space", "spaces", "ir ", "convol", "fenrir", "supermassive")),
    ("Delay", ("delay", "echo", "deelay", "spiral")),
    ("Dynamics", ("comp", "limit", "gate", "expander", "leveler", "rider", "de-ess", "deess", "sibalance",
                  "transient", "la-2a", "fet", "kotelnikov", "loudmax", "clip", "inflator", "maxim", "renegate")),
    ("EQ", ("eq", "equal", "filter", "nova", "prism", "slp", "formant")),
    ("Distortion", ("dist", "satur", "drive", "fuzz", "crush", "bit", "amp", "tape", "warm", "tube", "valve",
                    "nam", "proteus", "byod", "shaper", "ruina", "burier", "analog", "codec", "8bit")),
    ("Modulation", ("chorus", "flang", "phaser", "trem", "vibrat", "mod", "ring", "rotary", "random")),
    ("Pitch Shift", ("pitch", "tune", "voxbox", "harmon")),
    ("Restoration", ("denois", "de-noise", "noise", "declick", "de-click", "de-clip", "declip", "de-hum",
                     "hum", "repair", "rnnoise", "breath", "plosive", "reverb remover", "dereverb", "de-reverb",
                     "mouth", "cleanup", "isol8")),
    ("Spatial", ("pan", "stereo", "imager", "width", "spatial", "3d", "binaural", "dearvr", "center")),
    ("Analyzer", ("analy", "scope", "meter", "observer", "spectr")),
    ("Mastering", ("master", "ozone", "loud")),
]
_INST_WORDS = ("synth", "piano", "drum", "sampler", "player", "orchestra", "bass", "organ", "dexed", "vital",
               "surge xt", "workstation", "string", "keys", "8bit", "momentum")

FX_CATEGORIES = ["Analyzer", "Delay", "Distortion", "Dynamics", "EQ", "Filter", "Generator", "Mastering",
                 "Modulation", "Pitch Shift", "Restoration", "Reverb", "Spatial", "Tools", "Other"]
INST_CATEGORIES = ["Synth", "Sampler", "Drums", "Piano", "External", "Instrument"]


def plugin_name(path):
    return os.path.splitext(os.path.basename(path))[0]


def _arches():
    if sys.platform == "win32":
        return ("x86_64-win", "arm64x-win", "arm64-win")
    if sys.platform == "darwin":
        return ("MacOS",)
    return ("x86_64-linux", "aarch64-linux")


def usable(path):
    """False for plug-ins this 64-bit program can't load (32-bit DLLs, other systems' bundles)."""
    b = binary_of(path)
    if b is None:
        return False
    if sys.platform != "win32":
        return True
    try:
        with open(b, "rb") as f:
            h = f.read(4096)
        off = int.from_bytes(h[0x3C:0x40], "little")
        machine = int.from_bytes(h[off + 4:off + 6], "little")
        return h[:2] == b"MZ" and machine in (0x8664, 0xAA64)
    except Exception:
        return False


def binary_of(path):
    """The DLL of a plug-in: the file itself, or the one inside a .vst3 bundle folder."""
    if os.path.isfile(path):
        return path
    for arch in _arches():
        d = os.path.join(path, "Contents", arch)
        if os.path.isdir(d):
            for f in os.listdir(d):
                p = os.path.join(d, f)
                if os.path.isfile(p):
                    return p
    return None


def _version_company(path):
    if sys.platform != "win32" or not path:
        return None
    try:
        import ctypes
        import ctypes.wintypes as wt
        v = ctypes.windll.version
        size = v.GetFileVersionInfoSizeW(path, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not v.GetFileVersionInfoW(path, 0, size, buf):
            return None
        ptr, ln = ctypes.c_void_p(), wt.UINT()
        langs = []
        if v.VerQueryValueW(buf, r"\VarFileInfo\Translation", ctypes.byref(ptr), ctypes.byref(ln)) and ln.value >= 4:
            arr = (wt.WORD * (ln.value // 2)).from_address(ptr.value)
            langs = [f"{arr[i]:04x}{arr[i + 1]:04x}" for i in range(0, len(arr) - 1, 2)]
        for lang in langs + ["040904b0", "040904e4", "000004b0"]:
            for key in ("CompanyName",):
                if v.VerQueryValueW(buf, rf"\StringFileInfo\{lang}\{key}", ctypes.byref(ptr), ctypes.byref(ln)) and ln.value > 1:
                    s = ctypes.wstring_at(ptr.value, ln.value - 1).strip()
                    if s:
                        return s
    except Exception:
        return None
    return None


def _module_info(path):
    p = os.path.join(path, "Contents", "moduleinfo.json") if os.path.isdir(path) else None
    if not p or not os.path.isfile(p):
        return None
    try:
        txt = open(p, encoding="utf-8").read()
        txt = re.sub(r",\s*([}\]])", r"\1", txt)  # moduleinfo is JSON5-ish (trailing commas)
        return json.loads(txt)
    except Exception:
        return None


def _category_from(subcats, name):
    """-> (kind, category) where kind is 'fx' or 'instrument'."""
    n = name.lower()
    toks = [tok.strip() for s in subcats for tok in s.split("|") if tok.strip()]
    low = [x.lower() for x in toks]
    if "instrument" in low:
        for tok in low:
            if tok in _INST_SUB:
                return "instrument", _INST_SUB[tok]
        if "piano" in n or "keys" in n:
            return "instrument", "Piano"
        if "drum" in n:
            return "instrument", "Drums"
        if "sampl" in n or "player" in n:
            return "instrument", "Sampler"
        return "instrument", "Synth"
    if not subcats and any(w in n for w in _INST_WORDS):
        return "instrument", "Synth"  # unknown: a guess from the name
    for tok, orig in zip(low, toks):
        if tok in _FX_SUB:
            return "fx", _FX_SUB[tok]
    for cat, words in _KEYWORDS:
        if any(w in n for w in words):
            return "fx", cat
    extra = [o for tok, o in zip(low, toks) if tok not in ("fx", "tools", "instrument")]
    if extra:  # a category the plug-in names itself ("Guitar", "Channel Strip"...)
        return "fx", extra[0][:1].upper() + extra[0][1:]
    return "fx", "Other"


def describe(path, roots=(), factory=None):
    """Vendor, category and kind of one plug-in. factory: what the VST3 factory reported
    (from the scan process); without it, moduleinfo.json, the DLL's version info, the
    folder and the name are used."""
    name = plugin_name(path)
    vendor, subcats = None, []
    info = _module_info(path)
    if info:
        vendor = (info.get("Factory Info") or {}).get("Vendor")
        for c in info.get("Classes", []):
            if c.get("Category") == "Audio Module Class":
                subcats += c.get("Sub Categories", [])
                vendor = vendor or c.get("Vendor")
    if factory:
        for c in factory.get("classes", []):
            if c.get("category") == "Audio Module Class":
                if c.get("sub") and not subcats:
                    subcats = [c["sub"]]
                vendor = vendor or c.get("vendor") or None
                if c.get("name") and len(factory["classes"]) <= 4:
                    name = c["name"]
                break
        vendor = vendor or factory.get("vendor") or None
    binary = binary_of(path)
    vendor = vendor or _version_company(binary)
    if not vendor:  # VST3\<Vendor>\Plug-in.vst3
        parent = os.path.dirname(path)
        if os.path.normcase(parent) not in {os.path.normcase(r) for r in roots}:
            vendor = os.path.basename(parent).split(" - ")[0].split(" v.")[0].strip()
    kind, cat = _category_from(subcats, name)
    return dict(name=name, vendor=vendor or "Unknown vendor", kind=kind, category=cat, subcats=subcats,
                scanned=bool(factory or info))


def scan_command():
    """How to start the scan process: this program itself with --scan-vst3."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--scan-vst3"]
    main = os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")
    return [sys.executable, main, "--scan-vst3"]


def run_scan(binaries, timeout_each=8.0, progress=None, cancel=None, workers=4):
    """Scans in a few parallel child processes (a slow plug-in only holds up its own share)."""
    import concurrent.futures as cf
    import threading
    binaries = list(binaries)
    lock = threading.Lock()
    count = [0]

    def prog(_i, _n):
        with lock:
            count[0] += 1
            if progress:
                progress(count[0], len(binaries))

    chunks = [binaries[i::workers] for i in range(workers) if binaries[i::workers]]
    out = {}
    with cf.ThreadPoolExecutor(len(chunks) or 1) as ex:
        for r in ex.map(lambda c: _run_chunk(c, timeout_each, prog, cancel), chunks):
            out.update(r)
    return out


def _run_chunk(binaries, timeout_each, progress, cancel):
    """Reads the factory of each DLL in a child process; a plug-in that crashes or hangs only
    loses its own entry. Returns {binary: factory dict or None}."""
    results = {}
    todo = list(binaries)
    flags = 0x08004000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY
    while todo:
        fd, out = tempfile.mkstemp(suffix=".jsonl", prefix="16noni_scan_")
        os.close(fd)
        lst = out + ".list"
        with open(lst, "w", encoding="utf-8") as f:
            json.dump(todo, f)
        proc = subprocess.Popen(scan_command() + [out, lst], creationflags=flags,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        current, t_cur, pos, started = None, time.monotonic(), 0, False
        while True:
            done = proc.poll() is not None
            try:
                with open(out, encoding="utf-8") as f:
                    f.seek(pos)
                    chunk = f.read()
            except OSError:
                chunk = ""
            lines = chunk.split("\n")
            pos += len(chunk) - len(lines[-1])
            for line in lines[:-1]:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("end"):
                    done = True
                elif "start" in d:
                    current, t_cur, started = d["start"], time.monotonic(), True
                else:
                    results[d["bin"]] = d.get("ok")
                    current = None
                    if progress:
                        progress(len(results), len(binaries))
            if done:
                if proc.poll() is None:
                    proc.kill()  # finished its list: don't wait for plug-in teardown
                break
            if cancel is not None and cancel():
                proc.kill()
                break
            if not started and time.monotonic() - t_cur > 30:
                proc.kill()  # the scan process doesn't start at all
                break
            if current is not None and time.monotonic() - t_cur > timeout_each:
                proc.kill()  # this plug-in hangs while loading
                proc.wait()
                break
            time.sleep(0.05)
        if not started:  # couldn't run the scanner: describe the rest without it
            for bn in todo:
                results.setdefault(bn, None)
            break
        if current is not None and current not in results:
            results[current] = None  # crashed or hung: describe it without the factory
            if progress:
                progress(len(results), len(binaries))
        for p in (out, lst):
            try:
                os.remove(p)
            except OSError:
                pass
        if cancel is not None and cancel():
            break
        todo = [b for b in todo if b not in results]
    return results


def find_plugins(roots):
    found = []
    for d in roots:
        for root, dirs, files in os.walk(d):
            for name in list(dirs):
                if name.lower().endswith(".vst3"):
                    found.append(os.path.join(root, name))
                    dirs.remove(name)  # a .vst3 bundle: don't look inside
            for name in files:
                if name.lower().endswith(".vst3"):
                    found.append(os.path.join(root, name))
    return sorted((p for p in found if usable(p)), key=lambda p: plugin_name(p).lower())


def _stamp(path):
    try:
        st = os.stat(binary_of(path) or path)
        return f"{st.st_size}:{int(st.st_mtime)}"
    except OSError:
        return ""


class PluginDB:
    """Scan cache + the user's organisation, stored in one JSON file."""

    def __init__(self, file, roots):
        self.file, self.roots = file, list(roots)
        self.data = dict(cache={}, favorites=[], hidden=[], folders={}, overrides={}, sort="category")
        try:
            with open(file, encoding="utf-8") as f:
                self.data.update(json.load(f))
        except Exception:
            pass
        self.paths = []

    def save(self):
        try:
            with open(self.file, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=1)
        except Exception:
            pass

    def scan(self, progress=None, cancel=None):
        """Finds plug-ins and describes the new or changed ones (cached by size and date)."""
        self.paths = find_plugins(self.roots)
        cache = self.data["cache"]
        stale = [p for p in self.paths if (cache.get(p) or {}).get("stamp") != _stamp(p)]
        bins = {}
        for p in stale:
            b = binary_of(p)
            if b:
                bins[b] = p
        fac = run_scan(list(bins), progress=progress, cancel=cancel) if bins else {}
        for p in stale:
            b = binary_of(p)
            if b in fac or not b:
                c = describe(p, self.roots, fac.get(b))
                c["stamp"] = _stamp(p)
                cache[p] = c
        live = set(self.paths)
        for p in [p for p in cache if p not in live]:
            del cache[p]
        self.save()
        return self.paths

    def add_path(self, path):
        if path not in self.paths:
            self.paths.append(path)
        if path not in self.data["cache"]:
            c = describe(path, self.roots)
            c["stamp"] = _stamp(path)
            self.data["cache"][path] = c
            self.save()

    # what the browser shows
    def info(self, path):
        c = dict(self.data["cache"].get(path) or describe(path, self.roots))
        c.update(self.data["overrides"].get(path, {}))
        return c

    def user_folder(self, path):
        for name, items in self.data["folders"].items():
            if path in items:
                return name
        return None

    def set_override(self, path, **kw):
        o = self.data["overrides"].setdefault(path, {})
        o.update(kw)
        self.save()

    def toggle(self, key, path):
        lst = self.data[key]
        if path in lst:
            lst.remove(path)
        else:
            lst.append(path)
        self.save()

    def move_to_folder(self, path, folder):
        for items in self.data["folders"].values():
            if path in items:
                items.remove(path)
        if folder:
            self.data["folders"].setdefault(folder, []).append(path)
        self.save()
