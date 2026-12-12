"""MIDI input for 16Nøni. Windows: the system MIDI API (winmm) through ctypes, no extra
packages. Other systems: mido + python-rtmidi when installed."""
import sys

_REALTIME = {0xF8, 0xFA, 0xFB, 0xFC, 0xFE, 0xFF}  # clock, start/stop, active sensing…


def _length(status):
    hi = status & 0xF0
    if hi in (0xC0, 0xD0):
        return 2
    if hi < 0x80 or hi == 0xF0:
        return 0
    return 3


if sys.platform == "win32":
    import ctypes
    import ctypes.wintypes as wt

    _w = ctypes.windll.winmm
    _PROC = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.UINT, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t)
    _w.midiInOpen.argtypes = [ctypes.POINTER(wt.HANDLE), wt.UINT, ctypes.c_size_t, ctypes.c_size_t, wt.DWORD]
    _w.midiInOpen.restype = wt.UINT
    for _f in ("midiInStart", "midiInStop", "midiInReset", "midiInClose"):
        getattr(_w, _f).argtypes = [wt.HANDLE]
        getattr(_w, _f).restype = wt.UINT
    _MIM_DATA = 0x3C3
    _CALLBACK_FUNCTION = 0x30000

    class _CAPS(ctypes.Structure):
        _fields_ = [("wMid", wt.WORD), ("wPid", wt.WORD), ("vDriverVersion", wt.UINT),
                    ("szPname", wt.WCHAR * 32), ("dwSupport", wt.DWORD)]

    def list_inputs():
        out = []
        for i in range(_w.midiInGetNumDevs()):
            c = _CAPS()
            if _w.midiInGetDevCapsW(i, ctypes.byref(c), ctypes.sizeof(c)) == 0:
                out.append(c.szPname)
        return out

    class MidiIn:
        """Opens the chosen inputs (None = all) and calls sink(bytes) for every message."""

        def __init__(self, sink, devices=None):
            self.sink = sink
            self.handles = []
            self.names = []
            self.errors = []
            self._cb = _PROC(self._on_msg)   # keep a reference: winmm calls it from its thread
            names = list_inputs()
            for i, name in enumerate(names):
                if devices is not None and i not in devices:
                    continue
                h = wt.HANDLE()
                r = _w.midiInOpen(ctypes.byref(h), i, ctypes.cast(self._cb, ctypes.c_void_p).value, 0,
                                  _CALLBACK_FUNCTION)
                if r != 0:
                    self.errors.append(f"{name} (busy or unavailable, code {r})")
                    continue
                _w.midiInStart(h)
                self.handles.append(h)
                self.names.append(name)

        def _on_msg(self, h, msg, inst, p1, p2):
            if msg != _MIM_DATA:
                return
            status = p1 & 0xFF
            if status in _REALTIME:
                return
            n = _length(status)
            if n:
                self.sink(bytes([status, (p1 >> 8) & 0x7F, (p1 >> 16) & 0x7F][:n]))

        def close(self):
            for h in self.handles:
                try:
                    _w.midiInStop(h)
                    _w.midiInReset(h)
                    _w.midiInClose(h)
                except Exception:
                    pass
            self.handles = []
else:
    def list_inputs():
        try:
            import mido
            return mido.get_input_names()
        except Exception:
            return []

    class MidiIn:
        def __init__(self, sink, devices=None):
            self.sink, self.ports, self.names, self.errors = sink, [], [], []
            try:
                import mido
            except Exception:
                self.errors.append("install mido and python-rtmidi for MIDI input")
                return
            for i, name in enumerate(mido.get_input_names()):
                if devices is not None and i not in devices:
                    continue
                try:
                    self.ports.append(mido.open_input(name, callback=lambda m: self.sink(bytes(m.bytes()))))
                    self.names.append(name)
                except Exception as e:
                    self.errors.append(f"{name}: {e}")

        def close(self):
            for p in self.ports:
                p.close()
            self.ports = []
