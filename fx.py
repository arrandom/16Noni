"""Insert effects for 16NÃ¸ni: built-in effects and VST3 plug-ins (via pedalboard)."""
import base64
import os

try:
    import pedalboard as pb
except Exception:  # pragma: no cover
    pb = None

MAX_SLOTS = 4


class Param:
    def __init__(self, label, attr, lo, hi, default, unit="", log=False, idx=None):
        self.label, self.attr, self.lo, self.hi = label, attr, lo, hi
        self.default, self.unit, self.log, self.idx = default, unit, log, idx

    def fmt(self, v):
        if self.unit == "Hz":
            return f"{v / 1000:.1f}k" if v >= 1000 else f"{v:.0f}"
        if self.unit == "dB":
            return f"{v:+.1f}"
        if self.unit == "ms":
            return f"{v:.0f}ms" if v >= 10 else f"{v:.1f}ms"
        if self.unit == "s":
            return f"{v * 1000:.0f}ms"
        if self.unit == "%":
            return f"{v * 100:.0f}%"
        if self.unit == ":1":
            return f"{v:.1f}:1"
        if self.unit == "bit":
            return f"{v:.0f} bit"
        return f"{v:.2f}"


def _builtins():
    P = Param
    return {
        "EQ": (lambda: pb.Pedalboard([pb.HighpassFilter(20), pb.LowShelfFilter(120, 0, 0.7),
                                      pb.PeakFilter(1000, 0, 0.9), pb.HighShelfFilter(8000, 0, 0.7)]),
               [P("LOW CUT", "cutoff_frequency_hz", 20, 500, 20, "Hz", True, 0),
                P("LOW", "gain_db", -15, 15, 0, "dB", idx=1),
                P("LOW FREQ", "cutoff_frequency_hz", 40, 400, 120, "Hz", True, 1),
                P("MID", "gain_db", -15, 15, 0, "dB", idx=2),
                P("MID FREQ", "cutoff_frequency_hz", 200, 8000, 1000, "Hz", True, 2),
                P("MID Q", "q", 0.3, 6, 0.9, "", True, 2),
                P("HIGH", "gain_db", -15, 15, 0, "dB", idx=3),
                P("HIGH FREQ", "cutoff_frequency_hz", 2000, 16000, 8000, "Hz", True, 3)]),
        "Compressor": (lambda: pb.Pedalboard([pb.Compressor(-18, 4, 5, 100), pb.Gain(0)]),
                       [P("THRESHOLD", "threshold_db", -60, 0, -18, "dB", idx=0),
                        P("RATIO", "ratio", 1, 20, 4, ":1", True, 0),
                        P("ATTACK", "attack_ms", 0.1, 100, 5, "ms", True, 0),
                        P("RELEASE", "release_ms", 10, 1000, 100, "ms", True, 0),
                        P("MAKEUP", "gain_db", 0, 24, 0, "dB", idx=1)]),
        "Limiter": (lambda: pb.Limiter(-1, 100),
                    [P("THRESHOLD", "threshold_db", -24, 0, -1, "dB"),
                     P("RELEASE", "release_ms", 10, 1000, 100, "ms", True)]),
        "Noise Gate": (lambda: pb.NoiseGate(-50, 10, 1, 100),
                       [P("THRESHOLD", "threshold_db", -80, 0, -50, "dB"),
                        P("RATIO", "ratio", 1, 20, 10, ":1", True),
                        P("ATTACK", "attack_ms", 0.1, 50, 1, "ms", True),
                        P("RELEASE", "release_ms", 10, 1000, 100, "ms", True)]),
        "Reverb": (lambda: pb.Reverb(0.5, 0.5, 0.25, 0.8, 1.0),
                   [P("SIZE", "room_size", 0, 1, 0.5, "%"),
                    P("DAMPING", "damping", 0, 1, 0.5, "%"),
                    P("WET", "wet_level", 0, 1, 0.25, "%"),
                    P("DRY", "dry_level", 0, 1, 0.8, "%"),
                    P("WIDTH", "width", 0, 1, 1.0, "%")]),
        "Delay": (lambda: pb.Delay(0.35, 0.35, 0.3),
                  [P("TIME", "delay_seconds", 0.01, 2.0, 0.35, "s", True),
                   P("FEEDBACK", "feedback", 0, 0.95, 0.35, "%"),
                   P("MIX", "mix", 0, 1, 0.3, "%")]),
        "Chorus": (lambda: pb.Chorus(1.0, 0.25, 7.0, 0.0, 0.5),
                   [P("RATE", "rate_hz", 0.05, 10, 1.0, "", True),
                    P("DEPTH", "depth", 0, 1, 0.25, "%"),
                    P("DELAY", "centre_delay_ms", 1, 30, 7, "ms"),
                    P("FEEDBACK", "feedback", 0, 0.9, 0, "%"),
                    P("MIX", "mix", 0, 1, 0.5, "%")]),
        "Phaser": (lambda: pb.Phaser(1.0, 0.5, 1300, 0.0, 0.5),
                   [P("RATE", "rate_hz", 0.05, 10, 1.0, "", True),
                    P("DEPTH", "depth", 0, 1, 0.5, "%"),
                    P("CENTER", "centre_frequency_hz", 100, 5000, 1300, "Hz", True),
                    P("FEEDBACK", "feedback", -0.9, 0.9, 0, ""),
                    P("MIX", "mix", 0, 1, 0.5, "%")]),
        "Distortion": (lambda: pb.Pedalboard([pb.Distortion(20), pb.Gain(-12)]),
                       [P("DRIVE", "drive_db", 0, 50, 20, "dB", idx=0),
                        P("OUTPUT", "gain_db", -36, 6, -12, "dB", idx=1)]),
        "Bitcrush": (lambda: pb.Bitcrush(8),
                     [P("BITS", "bit_depth", 1, 16, 8, "bit")]),
        "High-pass": (lambda: pb.HighpassFilter(80),
                      [P("FREQ", "cutoff_frequency_hz", 20, 2000, 80, "Hz", True)]),
        "Low-pass": (lambda: pb.LowpassFilter(12000),
                     [P("FREQ", "cutoff_frequency_hz", 200, 20000, 12000, "Hz", True)]),
        "Gain": (lambda: pb.Gain(0),
                 [P("GAIN", "gain_db", -24, 24, 0, "dB")]),
    }


BUILTINS = _builtins() if pb is not None else {}


class FxSlot:
    def __init__(self, kind, name, plugin, path=None, params=None):
        self.kind = kind            # "builtin" | "vst3"
        self.name = name
        self.plugin = plugin
        self.path = path
        self.params = params or []
        self.values = {}
        self.bypass = False
        self.eco_bypass = False     # temporarily bypassed by Eco recording (user setting untouched)
        self._eco_saved = None
        self.idle = False           # asleep: no audio goes through it (auto-bypass)
        self.error = None

    @property
    def active(self):
        return not self.bypass and not self.eco_bypass

    @property
    def latency(self):
        """Delay the plug-in adds, in samples (0 when bypassed or not reported)."""
        if not self.active:
            return 0
        try:
            return max(0, int(getattr(self.plugin, "reported_latency_samples", 0) or 0))
        except Exception:
            return 0

    @property
    def short(self):
        return self.name if len(self.name) <= 11 else self.name[:10] + "â€¦"

    def set_value(self, i, v):
        p = self.params[i]
        target = self.plugin[p.idx] if p.idx is not None else self.plugin
        setattr(target, p.attr, v)
        self.values[p.label] = v

    def to_dict(self):
        d = dict(kind=self.kind, name=self.name, bypass=self.bypass)
        if self.kind == "builtin":
            d["values"] = dict(self.values)
        else:
            d["path"] = self.path
            try:
                d["state"] = base64.b64encode(bytes(self.plugin.raw_state)).decode("ascii")
            except Exception:
                d["state"] = None
        return d


def make_builtin(name, values=None):
    if pb is None:
        raise RuntimeError("pedalboard is not installed")
    make, params = BUILTINS[name]
    slot = FxSlot("builtin", name, make(), params=params)
    values = values or {}
    for i, p in enumerate(params):
        slot.set_value(i, float(values.get(p.label, p.default)))
    return slot


def _bundle_binaries(path):
    """The plug-in binaries inside a .vst3 bundle folder (Contents/<arch>/Name.vst3)."""
    out = []
    contents = os.path.join(path, "Contents")
    if os.path.isdir(contents):
        for arch in ("x86_64-win", "arm64x-win", "arm64-win", "x86_64-linux"):
            d = os.path.join(contents, arch)
            if os.path.isdir(d):
                out += [os.path.join(d, f) for f in os.listdir(d) if f.lower().endswith(".vst3")]
    return out


def _open_vst3(path):
    try:
        return pb.load_plugin(path)
    except ImportError as first:
        # Some bundles can't be "scanned" as a folder but load fine from the binary inside.
        for inner in _bundle_binaries(path) if os.path.isdir(path) else []:
            try:
                return pb.load_plugin(inner)
            except Exception:
                pass
        raise first
    except ValueError as e:
        if "1-channel" in str(e):
            raise RuntimeError(
                "This plug-in only accepts stereo input, and the plug-in host library used by 16NÃ¸ni "
                "(pedalboard) opens every plug-in in mono first, which it refuses.") from e
        raise


def load_vst3(path, state=None):
    """Must run on the process main thread (VST3 hosting requirement)."""
    if pb is None:
        raise RuntimeError("pedalboard is not installed")
    plugin = _open_vst3(path)
    if getattr(plugin, "is_instrument", False):
        raise RuntimeError(f"{plugin.name} is an instrument, not an effect")
    if state:
        try:
            plugin.raw_state = base64.b64decode(state)
        except Exception:
            pass
    name = getattr(plugin, "name", "") or os.path.splitext(os.path.basename(path))[0]
    return FxSlot("vst3", name, plugin, path=path)


def load_instrument(path, state=None):
    """A VST3 instrument for a MIDI track. Must run on the process main thread."""
    if pb is None:
        raise RuntimeError("pedalboard is not installed")
    plugin = _open_vst3(path)
    if not getattr(plugin, "is_instrument", False):
        raise RuntimeError(f"{plugin.name} is an effect, not an instrument")
    if state:
        try:
            plugin.raw_state = base64.b64decode(state)
        except Exception:
            pass
    name = getattr(plugin, "name", "") or os.path.splitext(os.path.basename(path))[0]
    return FxSlot("instrument", name, plugin, path=path)


# ------------------------------------------------------------------ Eco (low latency)
_LOWLAT_WORDS = ("low_latency", "lowlatency", "zero_latency", "zerolatency", "live_mode", "livemode",
                 "realtime_mode", "low_lat")
_LOWLAT_CHOICES = ("zero latency", "low latency", "no latency", "minimum phase", "min phase", "min. phase",
                   "natural phase", "live", "realtime", "real-time", "eco")


def eco_enter(slot):
    """Switches a VST3 to its low-latency settings when it has any (low/zero-latency or live
    mode switches, look-ahead, oversampling, linear phaseâ€¦). Returns the number of
    parameters changed; eco_exit() restores them exactly."""
    if slot is None or slot.kind not in ("vst3", "instrument") or slot._eco_saved is not None:
        return 0
    saved = {}
    p = slot.plugin
    try:
        params = p.parameters
    except Exception:
        params = {}
    for name, prm in params.items():
        n = name.lower()
        try:
            old = prm.raw_value
            if any(w in n for w in _LOWLAT_WORDS) and prm.is_boolean:
                setattr(p, name, True)
            elif ("lookahead" in n or "look_ahead" in n) and not prm.is_boolean:
                prm.raw_value = 0.0
            elif ("lookahead" in n or "look_ahead" in n or "linear_phase" in n) and prm.is_boolean:
                setattr(p, name, False)
            elif "oversampl" in n and not prm.is_boolean:
                prm.raw_value = 0.0
            elif prm.is_discrete and not prm.is_boolean and any(w in n for w in ("latency", "phase", "mode", "quality", "processing")):
                choice = next((v for v in prm.valid_values if isinstance(v, str)
                               and any(c in v.lower() for c in _LOWLAT_CHOICES)), None)
                if choice is None:
                    continue
                setattr(p, name, choice)
            else:
                continue
            if prm.raw_value != old:
                saved[name] = old
        except Exception:
            continue
    slot._eco_saved = saved
    return len(saved)


def eco_exit(slot):
    if slot is None:
        return
    slot.eco_bypass = False
    saved, slot._eco_saved = slot._eco_saved, None
    for name, raw in (saved or {}).items():
        try:
            slot.plugin.parameters[name].raw_value = raw
        except Exception:
            pass


def slot_from_dict(d, vst_loader):
    if not d:
        return None
    if d.get("kind") == "builtin":
        slot = make_builtin(d["name"], d.get("values"))
    else:
        slot = vst_loader(d["path"], d.get("state"))
    slot.bypass = bool(d.get("bypass", False))
    return slot


def default_vst3_dirs():
    dirs = [r"C:\Program Files\Common Files\VST3", os.path.expanduser(r"~\AppData\Local\Programs\Common\VST3"),
            "/Library/Audio/Plug-Ins/VST3", os.path.expanduser("~/Library/Audio/Plug-Ins/VST3"),
            os.path.expanduser("~/.vst3"), "/usr/lib/vst3", "/usr/local/lib/vst3"]
    return [d for d in dirs if os.path.isdir(d)]
