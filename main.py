"""16Nøni – a 16-track tape-style multitrack recorder."""
import sys

if len(sys.argv) > 3 and sys.argv[1] == "--scan-vst3":  # plug-in scan child process (see plugindb)
    import json as _json
    import vst3info
    with open(sys.argv[3], encoding="utf-8") as _f:
        vst3info.scan_worker(sys.argv[2], _json.load(_f))

import concurrent.futures as cf
import json
import math
import os
import queue
import sys
import threading
import time
import tkinter as tk
import traceback
from tkinter import colorchooser, filedialog, messagebox, simpledialog, ttk

import numpy as np

import desktop
import fx
import metronome
import midi
import plugindb
import wavio
import winutil
from engine import NUM_TRACKS, PRE_SLOTS, Engine, sd

APP = "16Nøni"
SESSION_EXT = ".16n"
CONFIG_PATH = os.environ.get("NONI_CONFIG") or os.path.join(os.path.expanduser("~"), ".16noni.json")
ASSETS = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "assets")
PRESET_EXT = ".16np"
PRESET_DIR = os.environ.get("NONI_PRESETS") or os.path.join(os.path.expanduser("~"), "Documents", "16Noni Presets")

# Keyboard shortcuts: (action, label, default keys). A key is a Tk keysym, optionally with
# "Control-", "Alt-" or "Shift-" in front ("space", "0", "KP_0", "Control-s").
SHORTCUTS = [
    ("play", "Play / stop", ["space"]),
    ("record", "Record", ["r", "KP_Multiply"]),
    ("rtz", "Return to zero", ["0", "KP_0"]),
    ("rew", "Rewind", ["Left"]),
    ("ff", "Fast forward", ["Right"]),
    ("loop", "Loop A–B on / off", ["l"]),
    ("metro", "Click on / off", ["c"]),
    ("tap", "Tap tempo", ["t"]),
    ("set_a", "Set locator A", []),
    ("set_b", "Set locator B", []),
    ("goto_a", "Go to A", []),
    ("goto_b", "Go to B", []),
    ("eco", "ECO on / off", []),
    ("mono", "MONO on / off", []),
    ("undo", "Undo last take", ["Control-z"]),
    ("new", "New session", ["Control-n"]),
    ("open", "Open session", ["Control-o"]),
    ("save", "Save session", ["Control-s"]),
    ("export", "Export mixdown", ["Control-e"]),
]
KEY_NAMES = {"space": "Space", "Left": "←", "Right": "→", "Up": "↑", "Down": "↓", "Return": "Enter",
             "KP_Enter": "Num Enter", "KP_Multiply": "Num *", "KP_Add": "Num +", "KP_Subtract": "Num −",
             "KP_Divide": "Num /", "KP_Decimal": "Num .", "Prior": "Page Up", "Next": "Page Down",
             "BackSpace": "Backspace", "Escape": "Esc"}
# Windows reports numpad keys with the keysym of the character ("0", "asterisk"…): they are
# told apart by their virtual-key code
WIN_NUMPAD = {**{96 + i: f"KP_{i}" for i in range(10)}, 106: "KP_Multiply", 107: "KP_Add",
              109: "KP_Subtract", 110: "KP_Decimal", 111: "KP_Divide"}
KP_ALIASES = {"KP_Insert": "KP_0", "KP_End": "KP_1", "KP_Down": "KP_2", "KP_Next": "KP_3", "KP_Left": "KP_4",
              "KP_Begin": "KP_5", "KP_Right": "KP_6", "KP_Home": "KP_7", "KP_Up": "KP_8", "KP_Prior": "KP_9",
              "KP_Delete": "KP_Decimal"}  # numpad keys with Num Lock off (other systems)
MODIFIER_KEYS = {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Caps_Lock", "Num_Lock",
                 "Win_L", "Win_R", "Meta_L", "Meta_R", "App", "ISO_Level3_Shift"}


def key_label(k):
    parts = k.split("-")
    mods, sym = parts[:-1], parts[-1]
    if sym.startswith("KP_") and sym[3:].isdigit():
        name = "Num " + sym[3:]
    else:
        name = KEY_NAMES.get(sym, sym.upper() if len(sym) == 1 else sym)
    return "+".join([{"Control": "Ctrl"}.get(m, m) for m in mods] + [name])


def key_from_event(ev):
    """The shortcut string for a key press (None for a modifier key alone)."""
    sym = ev.keysym
    if sym in MODIFIER_KEYS or not sym:
        return None
    if sys.platform == "win32" and ev.keycode in WIN_NUMPAD:
        sym = WIN_NUMPAD[ev.keycode]
    sym = KP_ALIASES.get(sym, sym)
    alt = 0x20000 if sys.platform == "win32" else 0x8
    mods = [m for m, bit in (("Control", 0x4), ("Alt", alt), ("Shift", 0x1)) if ev.state & bit]
    if len(sym) == 1 and sym.isalpha():
        sym = sym.lower()
    return "-".join(mods + [sym])

C = dict(bg="#121213", panel="#1b1b1d", panel2="#28282b", line="#333336", text="#ebe9e6",
         dim="#8e8c89", amber="#f2a63b", red="#e5483a", green="#7fca5e", yellow="#e8c547",
         black="#0d0d0e", blue="#5eaad6", tape="#4a3322", slot="#3a3226", cap="#3d3d41")
ACCENTS = [("Amber", "#f2a63b"), ("Red", "#e8553f"), ("Lime", "#a6d84a"), ("Green", "#4fc27a"),
           ("Teal", "#3cc6b8"), ("Blue", "#4f9fe8"), ("Violet", "#a07cf0"), ("Pink", "#ec6fae"),
           ("Gold", "#e3c44a"), ("Silver", "#c9cdd2")]


def _mix(c1, c2, k):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{int(round(x * k + y * (1 - k))):02x}" for x, y in zip(a, b))


def set_accent_colors(col):
    C["amber"] = col
    C["slot"] = _mix(col, C["panel"], 0.12)   # filled insert slot: a dark tint of the accent


FONT = "Segoe UI" if sys.platform == "win32" else "Helvetica"
MONO = "Consolas" if sys.platform == "win32" else "Courier"
SYM = "Segoe UI Symbol" if sys.platform == "win32" else FONT
UI = 1.0  # scale factor for high-DPI screens (set at start-up)
ENTRY_TYPES = (tk.Entry, tk.Spinbox)


def fmt_time(sec):
    sign = "-" if sec < 0 else ""
    sec = abs(sec)
    m = int(sec // 60)
    return f"{sign}{m:02d}:{sec - m * 60:05.2f}"


def db_text(db):
    return "-∞" if db <= -60 else f"{db:+.1f}"


DESKTOP_OPTS = [("Desktop", (0, 1))]  # recorded in stereo


def input_options(nin):
    """Inputs a track can record from: each single input plus adjacent pairs (In 1+2, In 3+4…)."""
    opts = [(f"In {i + 1}", (i,)) for i in range(nin)]
    opts += [(f"In {i + 1}+{i + 2}", (i, i + 1)) for i in range(0, nin - 1, 2)]
    return opts


# ====================================================== main-thread executor
class MainThread:
    """VST3 hosting must happen on the process main thread, so the UI runs on a
    second thread and sends plug-in work (loading, editor windows) and audio
    device work here."""

    def __init__(self):
        self.q = queue.Queue()
        self.editor_ev = None
        self.editor_slot = None
        self.ident = threading.main_thread().ident
        self.native_id = threading.main_thread().native_id

    def submit(self, fn):
        fut = cf.Future()
        if threading.get_ident() == self.ident:  # already on the main thread (no UI thread)
            try:
                fut.set_result(fn())
            except Exception as e:
                fut.set_exception(e)
        else:
            self.q.put((fn, fut))
        return fut

    def close_editor(self):
        if self.editor_ev is not None:
            self.editor_ev.set()
            self.editor_ev = None
            self.editor_slot = None

    def call(self, fn):
        """Run fn on the main thread and wait (closes an open plug-in window first)."""
        self.close_editor()
        return self.submit(fn).result()

    def run(self):
        while True:
            job = self.q.get()
            if job is None:
                return
            fn, fut = job
            try:
                fut.set_result(fn())
            except Exception as e:
                fut.set_exception(e)


# ============================================================== widgets
class Btn(tk.Label):
    """Flat button: a slightly lighter fill under the mouse, the accent (or its own colour)
    when on. (tk.Button ignores colours on Windows.)"""

    def __init__(self, master, text, command=None, on_color=None, font=None, width=None,
                 padx=8, pady=3, bg=None):
        self.off_bg = bg or C["panel2"]
        self.on_color = on_color or C["amber"]
        super().__init__(master, text=text, bg=self.off_bg, fg=C["text"], font=font or (FONT, 9, "bold"),
                         padx=padx, pady=pady + 1, cursor="hand2", relief="flat", bd=0, width=width)
        self.command = command
        self.on = False
        self.hover = False
        self.pressed = False
        self.bind("<Button-1>", self._click)
        self.bind("<ButtonRelease-1>", lambda e: self._state(pressed=False))
        self.bind("<Enter>", lambda e: self._state(hover=True))
        self.bind("<Leave>", lambda e: self._state(hover=False, pressed=False))

    def _state(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        self.paint()

    def paint(self):
        base = self.on_color if self.on else self.off_bg
        lift = 0.22 if self.pressed else (0.10 if self.hover else 0.0)
        bg = _mix("#ffffff", base, lift) if lift else base
        self.configure(bg=bg, fg=C["black"] if self.on else C["text"])

    def _click(self, _e):
        self._state(pressed=True)
        if self.command:
            self.command()

    def set_on(self, on):
        if on == self.on:
            return
        self.on = on
        self.paint()


class Knob(tk.Canvas):
    def __init__(self, master, label, vmin, vmax, value, default=None, fmt=None, command=None,
                 size=46, bipolar=False, bg=None):
        self.size = size = int(size * UI)
        self.w = w = int(max(size + 18 * UI, (70 if label and len(label) > 4 else 0) * UI))
        super().__init__(master, width=w, height=size + int((30 if label else 16) * UI), bg=bg or C["panel"],
                         highlightthickness=0, cursor="sb_v_double_arrow")
        self.label, self.vmin, self.vmax = label, vmin, vmax
        self.value = value
        self.default = value if default is None else default
        self.fmt = fmt or (lambda v: f"{v:.2f}")
        self.command = command
        self.bipolar = bipolar
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<Double-Button-1>", lambda e: self.set(self.default, True))
        self.bind("<MouseWheel>", self._wheel)
        self.bind("<Button-4>", lambda e: self._step(1))
        self.bind("<Button-5>", lambda e: self._step(-1))
        self._draw()

    def _frac(self):
        return (self.value - self.vmin) / (self.vmax - self.vmin)

    def _press(self, e):
        self._y0, self._v0 = e.y, self.value

    def _drag(self, e):
        fine = 0.2 if (e.state & 0x0001) else 1.0  # Shift = fine adjust
        dv = (self._y0 - e.y) / (160.0 * UI) * (self.vmax - self.vmin) * fine
        self.set(self._v0 + dv, True)

    def _wheel(self, e):
        self._step(1 if e.delta > 0 else -1)

    def _step(self, d):
        self.set(self.value + d * (self.vmax - self.vmin) / 50.0, True)

    def set(self, v, notify=False):
        v = min(self.vmax, max(self.vmin, v))
        if self.bipolar and abs(v - self.default) < (self.vmax - self.vmin) * 0.01:
            v = self.default
        self.value = v
        self._draw()
        if notify and self.command:
            self.command(v)

    def _draw(self):
        self.delete("all")
        s = self.size
        cx, cy, r = self.w / 2, s / 2 + 3 * UI, s / 2 - 3 * UI
        lw = max(2, int(2.5 * UI))
        self.create_arc(cx - r, cy - r, cx + r, cy + r, start=-45, extent=270, style="arc",
                        outline=C["line"], width=lw)
        f = self._frac()
        if self.bipolar:
            self.create_arc(cx - r, cy - r, cx + r, cy + r, start=90, extent=-(f - 0.5) * 270,
                            style="arc", outline=C["amber"], width=lw)
        else:
            self.create_arc(cx - r, cy - r, cx + r, cy + r, start=225, extent=-f * 270,
                            style="arc", outline=C["amber"], width=lw)
        rb = r - 6 * UI
        self.create_oval(cx - rb, cy - rb, cx + rb, cy + rb, fill=C["cap"], outline="")
        ang = math.radians(225 - f * 270)
        self.create_line(cx + math.cos(ang) * rb * 0.25, cy - math.sin(ang) * rb * 0.25,
                         cx + math.cos(ang) * rb * 0.9, cy - math.sin(ang) * rb * 0.9,
                         fill=C["text"], width=2, capstyle="round")
        y = s + 2 * UI
        if self.label:
            self.create_text(cx, y + 6 * UI, text=self.label, fill=C["dim"], font=(FONT, 7, "bold"))
            y += 12 * UI
        self.create_text(cx, y + 6 * UI, text=self.fmt(self.value), fill=C["text"], font=(FONT, 7))


class Meter(tk.Canvas):
    def __init__(self, master, height=150, width=8, bg=C["black"]):
        width = int(width * UI)
        super().__init__(master, width=width, height=height, bg=bg, highlightthickness=0)
        self.h, self.w = height, width
        self.val = 0.0
        self.hold = 0.0
        self.hold_t = 0.0
        self._last = None
        self._ticks()
        self.rg = self.create_rectangle(0, height, width, height, fill=C["green"], width=0)
        self.ry = self.create_rectangle(0, 0, 0, 0, fill=C["yellow"], width=0)
        self.rr = self.create_rectangle(0, 0, 0, 0, fill=C["red"], width=0)
        self.pk = self.create_line(0, -5, width, -5, fill=C["text"])

    def _ticks(self):
        self.delete("tick")
        for db in (-6, -12, -24, -36, -48):
            y = self._y(db)
            self.create_line(0, y, self.w, y, fill=_mix(C["line"], C["black"], 0.6), tags="tick")
        self.tag_lower("tick")

    def resize(self, h, w=None):
        w = self.w if w is None else int(w)
        if h != self.h or w != self.w:
            self.h, self.w = h, w
            self.configure(height=h, width=w)
            self._ticks()
            self._last = None  # redraw at the new size

    def _y(self, db):
        frac = min(1.0, max(0.0, (db + 60.0) / 60.0))
        return self.h * (1.0 - frac)

    def set(self, pk):
        self.val = max(pk, self.val * 0.80)
        db = 20 * math.log10(self.val) if self.val > 1e-6 else -120
        yl, y12, y3 = self._y(db), self._y(-12), self._y(-3)
        w = self.w
        now = time.monotonic()
        if pk >= self.hold or now - self.hold_t > 1.5:
            self.hold, self.hold_t = pk, now
        hdb = 20 * math.log10(self.hold) if self.hold > 1e-6 else -120
        hy = self._y(hdb)
        state = (int(yl), int(hy), self.hold >= 0.999, self.h)
        if state == self._last:  # nothing visible changed: skip the redraw
            return
        self._last = state
        self.coords(self.rg, 0, max(yl, y12), w, self.h)
        self.coords(self.ry, *((0, max(yl, y3), w, y12) if yl < y12 else (0, 0, 0, 0)))
        self.coords(self.rr, *((0, yl, w, y3) if yl < y3 else (0, 0, 0, 0)))
        self.coords(self.pk, 0, hy, w, hy)
        self.itemconfigure(self.pk, fill=C["red"] if self.hold >= 0.999 else C["text"])


class Fader(tk.Canvas):
    """Flat vertical fader, +6 to -60 dB in 0.5 dB steps: a thin slot and a cap that turns
    to the accent colour under the mouse. Drag (Shift = fine), click the slot to jump,
    mouse wheel, double-click = 0 dB. command(value) runs whenever the value changes."""
    HI, LO = 6.0, -60.0

    def __init__(self, master, command, length=150):
        self.th = int(16 * UI)
        self.cap_h = int(30 * UI)
        self.length = int(length)
        self.command = command
        self.value = 0.0
        self.hover = self.dragging = False
        super().__init__(master, width=self.th, height=self.length, bg=master.cget("bg"),
                         highlightthickness=0, cursor="hand2")
        self.bind("<Enter>", lambda e: self._look(hover=True))
        self.bind("<Leave>", lambda e: self._look(hover=False))
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", lambda e: self._look(dragging=False))
        self.bind("<Double-Button-1>", lambda e: (self.set(0.0), "break")[1])
        self.bind("<MouseWheel>", lambda e: self.set(self.value + (0.5 if e.delta > 0 else -0.5)))
        self._draw()

    # Tk-like options: length (travel) and width (thickness)
    def configure(self, cnf=None, **kw):
        redraw = False
        if "length" in kw:
            self.length = int(kw.pop("length"))
            kw["height"] = self.length
            redraw = True
        if "width" in kw:
            self.th = int(kw["width"])
            redraw = True
        r = super().configure(cnf, **kw) if (cnf or kw) else None
        if redraw:
            self._draw()
        return r

    config = configure

    def _travel(self):
        return max(1, self.length - self.cap_h)

    def _cap_y(self):
        return (self.HI - self.value) / (self.HI - self.LO) * self._travel()

    def _look(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        self._draw()

    def _press(self, e):
        y = self._cap_y()
        if not (y <= e.y <= y + self.cap_h):  # on the slot: the cap jumps there
            self.set(self.HI - (e.y - self.cap_h / 2) / self._travel() * (self.HI - self.LO))
        self._y0, self._v0 = e.y, self.value
        self._look(dragging=True)

    def _drag(self, e):
        fine = 0.25 if (e.state & 0x0001) else 1.0
        self.set(self._v0 + (self._y0 - e.y) / self._travel() * (self.HI - self.LO) * fine)

    def set(self, v):
        v = min(self.HI, max(self.LO, round(float(v) * 2) / 2))
        if v == self.value and getattr(self, "_drawn", False):
            return
        self.value = v
        self._draw()
        if self.command:
            self.command(v)

    def get(self):
        return self.value

    def _draw(self):
        self._drawn = True
        self.delete("all")
        w, L, ch = self.th, self.length, self.cap_h
        sw = max(3, int(4 * UI))
        self.create_rectangle(w / 2 - sw / 2, ch / 2, w / 2 + sw / 2, L - ch / 2, fill=C["black"], width=0)
        y0 = (self.HI - 0.0) / (self.HI - self.LO) * self._travel() + ch / 2  # 0 dB mark
        self.create_line(w * 0.15, y0, w * 0.85, y0, fill=C["line"])
        y = self._cap_y()
        hot = self.hover or self.dragging
        self.create_rectangle(0, y, w, y + ch, fill=C["amber"] if hot else C["cap"], width=0)
        self.create_line(w * 0.2, y + ch / 2, w * 0.8, y + ch / 2,
                         fill=C["black"] if hot else C["text"], width=max(1, int(2 * UI)))


def make_fader(master, command, length=150):
    return Fader(master, command, length)


class FxSlotButton(tk.Label):
    """One insert slot. Left click: add / open editor. Right click: menu."""
    chain = "fx"  # "fx" (track or master inserts), "pre" (pre-record inserts) or "inst"

    def __init__(self, master, app, slots_getter, index, owner_name, empty="—"):
        super().__init__(master, text=empty, bg=C["black"], fg=C["dim"], font=(FONT, 7),
                         anchor="w", padx=4, pady=1, cursor="hand2", relief="flat", bd=0)
        self.app, self.get_slots, self.i, self.owner = app, slots_getter, index, owner_name
        self.empty = empty
        self._shown = None
        self._start = None
        self._dragging = False
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Button-3>", lambda e: app.fx_menu(self, e))

    @property
    def slot(self):
        return self.get_slots()[self.i]

    def _press(self, e):
        self._start = (e.x_root, e.y_root)
        self._dragging = False

    def _motion(self, e):
        if self.slot is None or self._start is None:
            return
        if not self._dragging and abs(e.y_root - self._start[1]) + abs(e.x_root - self._start[0]) > 6 * UI:
            self._dragging = True
            self.configure(cursor="fleur")
        if self._dragging:
            self.app.drag_hover(self, e.x_root, e.y_root)

    def _release(self, e):
        if self._dragging:
            self._dragging = False
            self.configure(cursor="hand2")
            self.app.drag_drop(self, e.x_root, e.y_root)
        elif self._start is not None:
            if self.slot is None:
                self.app.fx_menu(self, e)
            else:
                self.app.open_fx_editor(self)
        self._start = None

    def highlight(self, on):
        if on:
            self.configure(bg=C["amber"], fg=C["black"])
            self._shown = "hl"
        else:
            self._shown = ("stale",)  # never equal to a real state: repaint whatever the slot holds
            self.refresh()

    def refresh(self):
        if self._shown == "hl":  # drop-target highlight while dragging
            return
        s = self.slot
        key = None if s is None else (id(s), s.bypass, s.error, s.idle or s.eco_bypass)
        if key == self._shown:
            return
        self._shown = key
        if s is None:
            self.configure(text=self.empty, bg=C["black"], fg=C["dim"])
        elif s.error:
            self.configure(text="⚠ " + s.short, bg=C["black"], fg=C["red"])
        elif s.bypass:
            self.configure(text=s.short, bg=C["black"], fg=C["dim"])
        elif s.idle or s.eco_bypass:  # asleep (no audio / muted in ECO) or bypassed by ECO
            self.configure(text="◦ " + s.short, bg=C["slot"], fg=C["dim"])
        else:
            self.configure(text=s.short, bg=C["slot"], fg=C["amber"])


class InstSlotButton(FxSlotButton):
    """The instrument of a MIDI track (one slot, no drag and drop)."""
    instrument = True
    chain = "inst"

    def _motion(self, e):
        return

    def _press(self, e):
        if self.strip.tr.source == "midi":
            super()._press(e)

    def _release(self, e):
        if self.strip.tr.source == "midi":
            super()._release(e)

    def refresh(self):
        s = self.slot
        midi_track = self.strip.tr.source == "midi"
        key = ("audio",) if not midi_track else (None if s is None else (id(s), s.bypass, s.error))
        if key == self._shown:
            return
        self._shown = key
        if not midi_track:  # an empty row, so every strip keeps the same layout
            self.configure(text=" ", bg=C["panel"], fg=C["dim"], cursor="")
            return
        self.configure(cursor="hand2")
        if s is None:
            self.configure(text="♪ instrument…", bg=C["black"], fg=C["amber"])
        elif s.error:
            self.configure(text="⚠ " + s.short, bg=C["black"], fg=C["red"])
        else:
            self.configure(text="♪ " + s.short, bg=C["slot"] if not s.bypass else C["black"],
                           fg=C["blue"] if not s.bypass else C["dim"])


# ============================================================== reels
class Reels(tk.Canvas):
    W, H = 420, 178

    def __init__(self, master):
        super().__init__(master, width=int(self.W * UI), height=int(self.H * UI), bg=C["panel"],
                         highlightthickness=0)
        self.a_left = 0.0
        self.a_right = 0.7
        self.last_pos = 0.0

    def draw(self, pos_s, reel_s, recording, playing):
        key = (round(pos_s, 3), recording, playing)
        if key == getattr(self, "_key", None):  # tape not moving: nothing to redraw
            return
        self._key = key
        d = pos_s - self.last_pos
        self.last_pos = pos_s
        frac = min(1.0, max(0.0, pos_s / max(reel_s, 1.0)))
        r_hub, r_full = 24.0, 70.0
        rl = math.sqrt(r_hub ** 2 + (r_full ** 2 - r_hub ** 2) * (1 - frac))
        rr = math.sqrt(r_hub ** 2 + (r_full ** 2 - r_hub ** 2) * frac)
        k = 2 * math.pi * 40
        cap = 0.55
        self.a_left -= max(-cap, min(cap, d * k / rl))
        self.a_right -= max(-cap, min(cap, d * k / rr))

        self.delete("all")
        cy = 80
        lc, rc = 98, self.W - 98
        R = 76
        hx, hy = self.W / 2, 156
        self.create_line(lc - rl * 0.2, cy + rl, 150, 158, hx - 56, hy + 4, hx + 56, hy + 4,
                         self.W - 150, 158, rc + rr * 0.2, cy + rr, fill=C["tape"], width=3)
        for gx in (150, self.W - 150):
            self.create_oval(gx - 7, 151, gx + 7, 165, fill="#8b9095", outline="#5d6166")
        for i, (lab, col) in enumerate((("ERASE", "#6f747a"), ("REC", C["red"] if recording else "#6f747a"),
                                          ("PLAY", C["green"] if playing else "#6f747a"))):
            x = hx - 52 + i * 34
            self.create_rectangle(x, hy - 10, x + 20, hy + 4, fill="#2b2f33", outline=col, width=2)
            self.create_text(x + 10, hy + 13, text=lab, fill=C["dim"], font=(FONT, 6, "bold"))
        for cx, rp, ang in ((lc, rl, self.a_left), (rc, rr, self.a_right)):
            self.create_oval(cx - R, cy - R, cx + R, cy + R, fill="#1b1917", outline="#7e848a", width=3)
            self.create_oval(cx - rp, cy - rp, cx + rp, cy + rp, fill=C["tape"], outline="#2c1e14")
            for j in range(3):
                a = ang + j * 2 * math.pi / 3
                for off in (-0.33, 0.33):
                    self.create_line(cx, cy, cx + math.cos(a + off) * (R - 6), cy + math.sin(a + off) * (R - 6),
                                     fill="#a9afb5", width=2)
                self.create_arc(cx - R + 6, cy - R + 6, cx + R - 6, cy + R - 6,
                                start=-math.degrees(a) - 19, extent=38, style="arc", outline="#a9afb5", width=2)
            self.create_oval(cx - 20, cy - 20, cx + 20, cy + 20, fill="#c8ccd0", outline="#80868c", width=2)
            for j in range(3):
                a = ang + j * 2 * math.pi / 3 + math.pi / 3
                self.create_line(cx + math.cos(a) * 6, cy + math.sin(a) * 6,
                                 cx + math.cos(a) * 17, cy + math.sin(a) * 17, fill="#6b7177", width=3)
            self.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, fill="#3a3f44", outline="")
        if UI != 1.0:
            self.scale("all", 0, 0, UI, UI)


# ============================================================== channel strip
class Strip(tk.Frame):
    def __init__(self, master, app, idx):
        super().__init__(master, bg=C["panel"], highlightthickness=0)
        self.app, self.idx = app, idx
        tr = self.tr

        self.num = tk.Label(self, text=str(idx + 1), bg=C["panel"], fg=C["amber"], font=(FONT, 10, "bold"))
        self.num.pack(fill="x")
        self.name_var = tk.StringVar(value=tr.name)
        self.name = tk.Entry(self, textvariable=self.name_var, width=8, justify="center", bg=C["black"],
                             fg=C["text"], insertbackground=C["text"], relief="flat", font=(FONT, 8))
        self.name.pack(fill="x", padx=3, pady=(3, 2))
        self.name.bind("<Return>", lambda e: self.app.root.focus_set())
        self.name_var.trace_add("write", self._rename)

        self.in_var = tk.StringVar()
        self.in_opts = []
        self.inp = ttk.Combobox(self, textvariable=self.in_var, width=6, state="readonly",
                                style="N.TCombobox", font=(FONT, 8))
        self.inp.pack(fill="x", padx=3, pady=2)
        self.inp.bind("<<ComboboxSelected>>", self._input_changed)
        self.inst_btn = InstSlotButton(self, app, lambda: self.tr.inst, 0, f"Track {idx + 1}")
        self.inst_btn.strip = self
        self.inst_btn.bind("<Button-3>", lambda e: self.tr.source == "midi" and app.fx_menu(self.inst_btn, e))
        self.inst_btn.pack(fill="x", padx=3, pady=(0, 2))

        # pre-record inserts (Options menu): between the input and the tape, printed on the take
        self.pre_frame = tk.Frame(self, bg=C["panel"])
        self.pre_buttons = []
        for j in range(PRE_SLOTS):
            b = FxSlotButton(self.pre_frame, app, lambda: self.tr.pre, j, f"Track {idx + 1} pre-record",
                             empty="PRE —")
            b.chain = "pre"
            b.pack(fill="x", pady=(0, 1))
            self.pre_buttons.append(b)

        self.arm = Btn(self, "● REC", self._arm, on_color=C["red"], font=(FONT, 8, "bold"), padx=4)
        self.arm.pack(fill="x", padx=3, pady=2)
        row = tk.Frame(self, bg=C["panel"])
        row.pack(fill="x", padx=3, pady=2)
        self.mute = Btn(row, "M", self._mute, on_color=C["blue"], font=(FONT, 8, "bold"), padx=4)
        self.mute.pack(side="left", expand=True, fill="x", padx=(0, 1))
        self.solo = Btn(row, "S", self._solo, on_color=C["yellow"], font=(FONT, 8, "bold"), padx=4)
        self.solo.pack(side="left", expand=True, fill="x", padx=(1, 0))

        ins = tk.Frame(self, bg=C["panel"])
        ins.pack(fill="x", padx=3, pady=(3, 1))
        self.fx_buttons = []
        for j in range(fx.MAX_SLOTS):
            b = FxSlotButton(ins, app, lambda: self.tr.fx, j, f"Track {idx + 1}")
            b.pack(fill="x", pady=(0, 1))
            self.fx_buttons.append(b)

        self.pan = Knob(self, "PAN", -1, 1, tr.pan, 0.0, size=34, bipolar=True,
                        fmt=lambda v: "C" if abs(v) < 0.01 else (f"L{abs(v) * 100:.0f}" if v < 0 else f"R{v * 100:.0f}"),
                        command=self._pan)
        self.pan.pack(pady=2)

        fm = tk.Frame(self, bg=C["panel"])
        fm.pack(pady=2)
        self.fader = make_fader(fm, self._fader)
        self.fader.set(tr.fader_db)
        self.fader.pack(side="left")
        self.meter = Meter(fm, height=150)
        self.meter.pack(side="left", padx=(3, 0))
        self.db = tk.Label(self, text=db_text(tr.fader_db), bg=C["panel"], fg=C["dim"], font=(MONO, 8))
        self.db.pack(pady=(0, 3))

        for w in (self.num, self, self.db):
            w.bind("<Button-3>", self._menu)

    def _menu(self, e):
        app, idx = self.app, self.idx
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Rename", command=lambda: (self.name.focus_set(), self.name.select_range(0, "end")))
        menu.add_command(label="Import WAV at playhead…", command=lambda: app.import_wav(idx))
        menu.add_command(label="Export track as WAV…", command=lambda: app.export_track(idx))
        menu.add_separator()
        app.chain_menu_items(menu, self.tr.fx, "fx", f"Track {idx + 1}")
        if app.engine.pre_enabled:
            app.chain_menu_items(menu, self.tr.pre, "pre", f"Track {idx + 1}")
        menu.add_separator()
        menu.add_command(label="Erase track…", command=lambda: app.clear_track(idx))
        menu.tk_popup(e.x_root, e.y_root)

    @property
    def tr(self):
        return self.app.engine.tracks[self.idx]

    def _rename(self, *_):
        self.tr.name = self.name_var.get()
        self.app.engine.dirty = True

    def _input_changed(self, _e=None):
        tr = self.tr
        sel = self.in_var.get()
        if sel == "MIDI":
            tr.source = "midi"
        elif sel in dict(DESKTOP_OPTS):
            tr.source = "desktop"
            tr.inputs = dict(DESKTOP_OPTS)[sel]
        else:
            tr.source = "audio"
            for label, chans in self.in_opts:
                if label == self.in_var.get():
                    tr.inputs = chans
        self.app.engine.dirty = True
        self._show_inst()
        self.app.root.focus_set()
        if tr.source == "midi" and tr.inst[0] is None:
            self.app.choose_vst3(self.inst_btn)

    def _show_inst(self):
        self.inst_btn.refresh()

    def show_pre(self, on):
        if on and not self.pre_frame.winfo_manager():
            self.pre_frame.pack(fill="x", padx=3, pady=(1, 1), before=self.arm)
        elif not on and self.pre_frame.winfo_manager():
            self.pre_frame.pack_forget()

    def _arm(self):
        tr = self.tr
        if tr.source == "midi":
            if tr.inst[0] is None and not tr.armed:
                self.app.flash_status("Load an instrument on this MIDI track first (the ♪ slot).")
                self.app.choose_vst3(self.inst_btn)
                return
        elif tr.source == "desktop":
            if not desktop.available():
                messagebox.showwarning(APP, "Desktop audio capture is not available (the soundcard package is missing).")
                return
        elif self.app.engine.nin == 0:
            messagebox.showwarning(APP, "No audio input is active.\nPick an input device in Audio → Audio settings,\n"
                                        "or set the track's input to MIDI to record an instrument.")
            return
        self.tr.armed = not self.tr.armed
        if not self.app.engine.any_armed():
            self.app.engine.recording = False

    def _mute(self):
        self.tr.mute = not self.tr.mute

    def _solo(self):
        self.tr.solo = not self.tr.solo

    def _pan(self, v):
        self.tr.pan = v

    def _fader(self, v):
        self.tr.fader_db = v
        self.db.configure(text=db_text(v))

    def set_inputs(self, nin):
        self.in_opts = input_options(nin)
        self.inp["values"] = [lab for lab, _ in self.in_opts] + ["MIDI"] + [lab for lab, _ in DESKTOP_OPTS]
        self._show_inst()
        if self.tr.source == "midi":
            self.in_var.set("MIDI")
            return
        if self.tr.source == "desktop":
            self.in_var.set("Desktop")
            return
        if not self.in_opts:
            self.in_var.set("—")
            return
        cur = tuple(self.tr.inputs)
        for lab, chans in self.in_opts:
            if chans == cur:
                self.in_var.set(lab)
                return
        lab, chans = self.in_opts[cur[0] % nin]
        self.tr.inputs = chans
        self.in_var.set(lab)

    def refresh(self):
        tr = self.tr
        self.name_var.set(tr.name)
        self.pan.set(tr.pan)
        self.fader.set(tr.fader_db)
        self.set_inputs(self.app.engine.nin)

    def tick(self, blink):
        tr = self.tr
        self.arm.set_on(tr.armed and (blink or not self.app.engine.recording))
        self.mute.set_on(tr.mute)
        self.solo.set_on(tr.solo)
        for b in self.fx_buttons:
            b.refresh()
        self.inst_btn.refresh()
        if self.app.engine.pre_enabled:
            for b in self.pre_buttons:
                b.refresh()
        pk, tr.peak = tr.peak, 0.0
        self.meter.set(pk)


# ============================================================== plug-in browser
class PluginBrowser:
    """VST3 browser: a full list, or expandable folders by vendor, category, install folder
    or the user's own folders, with favourites, search, hiding, and editable categories."""
    MODES = [("Flat", "flat"), ("Vendor", "vendor"), ("Category", "category"), ("Folder", "folder"),
             ("User", "user")]

    def __init__(self, app, btn):
        self.app, self.btn, self.db = app, btn, app.plugdb
        self.inst = getattr(btn, "instrument", False)
        if not self.db.paths:
            self.db.paths = plugindb.find_plugins(self.db.roots)
        self.iid_path = {}
        self._drag = None
        self._scan_seen = app.scan_state
        win = self.win = tk.Toplevel(app.root, bg=C["panel"])
        win.title(f"{btn.owner} – VST3 instrument (MIDI)" if self.inst
                  else f"{btn.owner} – insert {btn.i + 1}: plug-in")
        win.transient(app.root)
        win.geometry(f"{int(520 * UI)}x{int(640 * UI)}")
        win.minsize(int(380 * UI), int(360 * UI))
        win.protocol("WM_DELETE_WINDOW", self.close)

        top = tk.Frame(win, bg=C["panel"])
        top.pack(fill="x", padx=10, pady=(10, 4))
        tk.Label(top, text="Search", bg=C["panel"], fg=C["text"]).pack(side="left")
        self.q = tk.StringVar()
        ent = tk.Entry(top, textvariable=self.q, bg=C["black"], fg=C["text"], insertbackground=C["text"],
                       relief="flat")
        ent.pack(side="left", fill="x", expand=True, padx=6)
        self.q.trace_add("write", lambda *_: self.refill())

        modes = tk.Frame(win, bg=C["panel"])
        modes.pack(fill="x", padx=10, pady=(0, 6))
        tk.Label(modes, text="Sort by", bg=C["panel"], fg=C["dim"], font=(FONT, 8, "bold")).pack(side="left")
        self.mode_btns = {}
        for label, key in self.MODES:
            b = Btn(modes, label, lambda k=key: self.set_mode(k), font=(FONT, 8, "bold"), padx=6, pady=1)
            b.pack(side="left", padx=2)
            self.mode_btns[key] = b

        mid = tk.Frame(win, bg=C["panel"])
        mid.pack(fill="both", expand=True, padx=10)
        self.tree = ttk.Treeview(mid, columns=("info",), style="N.Treeview", selectmode="browse")
        self.tree.column("#0", width=int(300 * UI), stretch=True)
        self.tree.column("info", width=int(160 * UI), stretch=False)
        self.tree.tag_configure("folder", foreground=C["amber"], font=(FONT, 9, "bold"))
        self.tree.tag_configure("hidden", foreground=C["dim"])
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.bind("<Double-Button-1>", self._double)
        self.tree.bind("<Return>", lambda e: self.load())
        self.tree.bind("<Button-3>", self._context)
        self.tree.bind("<ButtonPress-1>", self._press, add="+")
        self.tree.bind("<B1-Motion>", self._motion, add="+")
        self.tree.bind("<ButtonRelease-1>", self._release, add="+")
        self.tree.bind("<<TreeviewOpen>>", lambda e: self.win.after_idle(self._remember_open))
        self.tree.bind("<<TreeviewClose>>", lambda e: self.win.after_idle(self._remember_open))

        sf = tk.Frame(win, bg=C["panel"])
        sf.pack(fill="x", padx=10, pady=(6, 0))
        bf = tk.Frame(win, bg=C["panel"])
        bf.pack(fill="x", padx=10, pady=8)
        self.show_hidden = tk.BooleanVar(value=False)
        tk.Checkbutton(sf, text="Show hidden", variable=self.show_hidden, command=self.refill, bg=C["panel"],
                       fg=C["text"], selectcolor=C["black"], activebackground=C["panel"],
                       activeforeground=C["text"]).pack(side="left")
        self.info = tk.Label(sf, text="", bg=C["panel"], fg=C["dim"], font=(FONT, 8))
        self.info.pack(side="left", padx=8)
        tk.Label(sf, text="Right-click a plug-in to organise it", bg=C["panel"], fg=C["dim"],
                 font=(FONT, 8)).pack(side="right")
        Btn(bf, "Cancel", self.close).pack(side="right", padx=3)
        Btn(bf, "Load", self.load).pack(side="right", padx=3)
        Btn(bf, "Browse…", self.browse).pack(side="right", padx=3)
        Btn(bf, "Rescan", self.rescan).pack(side="right", padx=3)
        self.refill()
        ent.focus_set()
        self._poll()

    # ---------------------------------------------------------------- data
    @property
    def mode(self):
        return self.db.data.get("sort", "category")

    def set_mode(self, key):
        self._remember_open()
        self.db.data["sort"] = key
        self.refill()

    def _wanted(self):
        want = "instrument" if self.inst else "fx"
        hidden = set(self.db.data["hidden"])
        needle = self.q.get().strip().lower()
        out = []
        for p in self.db.paths:
            i = self.db.info(p)
            if i["kind"] != want or (p in hidden and not self.show_hidden.get()):
                continue
            if needle and needle not in i["name"].lower() and needle not in i["vendor"].lower() \
                    and needle not in i["category"].lower():
                continue
            out.append((p, i))
        return out

    def _folder(self, parent, key, label):
        iid = "F:" + key
        is_open = key in self.db.data.setdefault("open", {}).get(self.mode, []) or bool(self.q.get().strip())
        self.tree.insert(parent, "end", iid=iid, text="  " + label, open=is_open, tags=("folder",))
        return iid

    def _add(self, parent, p, i, info):
        iid = f"P{len(self.iid_path)}"
        self.iid_path[iid] = p
        tags = ("hidden",) if p in self.db.data["hidden"] else ()
        star = "★ " if p in self.db.data["favorites"] else ""
        self.tree.insert(parent, "end", iid=iid, text=star + i["name"], values=(info,), tags=tags)

    def refill(self):
        tree = self.tree
        sel = self.selected()
        tree.delete(*tree.get_children())
        self.iid_path.clear()
        mode = self.mode
        for k, b in self.mode_btns.items():
            b.set_on(k == mode)
        items = self._wanted()
        key_name = lambda pi: pi[1]["name"].lower()
        heading = {"flat": "Vendor", "vendor": "Category", "category": "Vendor", "folder": "Vendor",
                   "user": "Category"}[mode]
        tree.heading("#0", text="Plug-in")
        tree.heading("info", text=heading)
        info_of = (lambda i: i["category"]) if heading == "Category" else (lambda i: i["vendor"])
        favs = [pi for pi in items if pi[0] in self.db.data["favorites"]]
        if favs:
            f = self._folder("", "★", "★ Favorites")
            for p, i in sorted(favs, key=key_name):
                self._add(f, p, i, info_of(i))
        if mode == "flat":
            for p, i in sorted(items, key=key_name):
                self._add("", p, i, info_of(i))
        elif mode in ("vendor", "category"):
            groups = {}
            for p, i in items:
                groups.setdefault(i[mode], []).append((p, i))
            order = plugindb.INST_CATEGORIES if self.inst else plugindb.FX_CATEGORIES
            def gkey(g):
                if mode == "category":
                    return (g == "Other", order.index(g) if g in order else len(order), g.lower())
                return (g == "Unknown vendor", g.lower())
            for g in sorted(groups, key=gkey):
                f = self._folder("", f"{mode}:{g}", g)
                for p, i in sorted(groups[g], key=key_name):
                    self._add(f, p, i, info_of(i))
        elif mode == "folder":
            groups, loose = {}, []
            for p, i in items:
                rel = self._rel_dir(p)
                (groups.setdefault(rel, []) if rel else loose).append((p, i))
            for g in sorted(groups, key=str.lower):
                f = self._folder("", f"folder:{g}", g)
                for p, i in sorted(groups[g], key=key_name):
                    self._add(f, p, i, info_of(i))
            for p, i in sorted(loose, key=key_name):
                self._add("", p, i, info_of(i))
        else:  # user folders, then whatever isn't sorted yet
            folders = self.db.data["folders"]
            inside = set()
            for g in sorted(folders, key=str.lower):
                f = self._folder("", f"user:{g}", g)
                for p, i in sorted(((p, i) for p, i in items if p in folders[g]), key=key_name):
                    self._add(f, p, i, info_of(i))
                    inside.add(p)
            for p, i in sorted(((p, i) for p, i in items if p not in inside), key=key_name):
                self._add("", p, i, info_of(i))
        if sel is not None:
            for iid, p in self.iid_path.items():
                if p == sel:
                    tree.selection_set(iid)
                    tree.see(iid)
                    break
        self._update_info(len(items))

    def _rel_dir(self, p):
        d = os.path.dirname(p)
        for r in self.db.roots:
            try:
                rel = os.path.relpath(d, r)
            except ValueError:
                continue
            if not rel.startswith(".."):
                return "" if rel == "." else rel
        return d

    def _update_info(self, n=None):
        if n is not None:
            self._count = n
        st = self.app.scan_state
        txt = f"{self._count} plug-ins"
        if st is not None:
            txt += f"  ·  reading plug-in info {st[0]}/{st[1]}…" if st[1] else "  ·  reading plug-in info…"
        self.info.configure(text=txt)

    def _poll(self):
        if not self.win.winfo_exists():
            return
        st = self.app.scan_state
        if self._scan_seen is not None and st is None:
            self.refill()  # the scan has just finished: categories and vendors are final
        self._scan_seen = st
        self._update_info()
        self.win.after(400, self._poll)

    def _remember_open(self):
        try:
            opened = [iid[2:] for iid in self.tree.get_children("") if iid.startswith("F:")
                      and self.tree.item(iid, "open")]
        except tk.TclError:
            return
        if not self.q.get().strip():
            self.db.data.setdefault("open", {})[self.mode] = opened

    def selected(self):
        sel = self.tree.selection()
        return self.iid_path.get(sel[0]) if sel else None

    # ------------------------------------------------------------- actions
    def close(self):
        self._remember_open()
        self.db.save()
        self.win.destroy()

    def load(self, path=None):
        p = path or self.selected()
        if not p:
            return
        self.close()
        self.app.load_vst3_into(self.btn, p)

    def _double(self, e):
        iid = self.tree.identify_row(e.y)
        if iid in self.iid_path:
            self.load(self.iid_path[iid])
            return "break"

    def browse(self):
        p = filedialog.askopenfilename(parent=self.win, title="VST3 instrument" if self.inst else "VST3 plug-in",
                                       filetypes=[("VST3", "*.vst3"), ("All", "*.*")])
        if p:
            self.db.add_path(os.path.normpath(p))
            self.load(os.path.normpath(p))

    def rescan(self):
        self.db.paths = plugindb.find_plugins(self.db.roots)
        self.app.start_plugin_scan()
        self._scan_seen = self.app.scan_state
        self.refill()

    # --------------------------------------------------------- organising
    def _ask(self, title, prompt, initial=""):
        return simpledialog.askstring(title, prompt, initialvalue=initial, parent=self.win)

    def _context(self, e):
        iid = self.tree.identify_row(e.y)
        m = tk.Menu(self.win, tearoff=0)
        if iid in self.iid_path:
            self.tree.selection_set(iid)
            p = self.iid_path[iid]
            i = self.db.info(p)
            m.add_command(label=f"Load {i['name']}", command=lambda: self.load(p))
            m.add_separator()
            fav = p in self.db.data["favorites"]
            m.add_command(label="Remove from Favorites" if fav else "Add to Favorites",
                          command=lambda: (self.db.toggle("favorites", p), self.refill()))
            cats = tk.Menu(m, tearoff=0)
            known = plugindb.INST_CATEGORIES if self.inst else plugindb.FX_CATEGORIES
            extra = sorted({self.db.info(x)["category"] for x in self.db.paths} - set(known))
            for c in known + extra:
                cats.add_radiobutton(label=c, value=c, variable=tk.StringVar(value=i["category"]),
                                     command=lambda c=c: self._set(p, category=c))
            cats.add_separator()
            cats.add_command(label="New category…", command=lambda: self._new_category(p))
            cats.add_command(label="Automatic", command=lambda: self._reset(p, "category"))
            m.add_cascade(label="Category", menu=cats)
            m.add_command(label="Vendor…", command=lambda: self._edit_vendor(p, i["vendor"]))
            kind = tk.Menu(m, tearoff=0)
            kind.add_command(label="Effect", command=lambda: self._set(p, kind="fx"))
            kind.add_command(label="Instrument", command=lambda: self._set(p, kind="instrument"))
            m.add_cascade(label="Type", menu=kind)
            fm = tk.Menu(m, tearoff=0)
            for g in sorted(self.db.data["folders"], key=str.lower):
                fm.add_command(label=g, command=lambda g=g: self._move(p, g))
            if self.db.data["folders"]:
                fm.add_separator()
            fm.add_command(label="New folder…", command=lambda: self._move(p, self._new_folder()))
            if self.db.user_folder(p):
                fm.add_command(label="Take out of its folder", command=lambda: self._move(p, None))
            m.add_cascade(label="Move to folder (User)", menu=fm)
            hid = p in self.db.data["hidden"]
            m.add_command(label="Show" if hid else "Hide", command=lambda: (self.db.toggle("hidden", p), self.refill()))
        elif iid.startswith("F:user:"):
            g = iid[len("F:user:"):]
            m.add_command(label="New folder…", command=lambda: (self._new_folder(), self.refill()))
            m.add_command(label="Rename folder…", command=lambda: self._rename_folder(g))
            m.add_command(label="Delete folder", command=lambda: self._delete_folder(g))
        else:
            m.add_command(label="New folder (User view)…", command=lambda: (self._new_folder(), self.set_mode("user")))
        m.tk_popup(e.x_root, e.y_root)

    def _set(self, p, **kw):
        self.db.set_override(p, **kw)
        self.refill()

    def _reset(self, p, key):
        self.db.data["overrides"].get(p, {}).pop(key, None)
        self.db.save()
        self.refill()

    def _new_category(self, p):
        c = self._ask("Category", "New category name:")
        if c and c.strip():
            self._set(p, category=c.strip())

    def _edit_vendor(self, p, cur):
        v = self._ask("Vendor", "Vendor name:", cur)
        if v and v.strip():
            self._set(p, vendor=v.strip())

    def _new_folder(self):
        g = self._ask("New folder", "Folder name:")
        if g and g.strip():
            g = g.strip()
            self.db.data["folders"].setdefault(g, [])
            opened = self.db.data.setdefault("open", {}).setdefault("user", [])
            if "user:" + g not in opened:
                opened.append("user:" + g)
            self.db.save()
            return g
        return None

    def _move(self, p, g):
        if g is None and not self.db.user_folder(p):
            return
        self.db.move_to_folder(p, g)
        self.refill()

    def _rename_folder(self, g):
        n = self._ask("Rename folder", "New name:", g)
        if n and n.strip() and n.strip() != g:
            f = self.db.data["folders"]
            f[n.strip()] = f.pop(g, []) + f.get(n.strip(), [])
            self.db.save()
            self.refill()

    def _delete_folder(self, g):
        self.db.data["folders"].pop(g, None)  # its plug-ins go back to the unsorted list
        self.db.save()
        self.refill()

    # ------------------------------------------------- drag to a user folder
    def _press(self, e):
        iid = self.tree.identify_row(e.y)
        self._drag = iid if iid in self.iid_path and self.mode == "user" else None
        self._dragging = False

    def _motion(self, e):
        if self._drag and not self._dragging:
            self._dragging = True
            self.tree.configure(cursor="fleur")

    def _release(self, e):
        if not self._drag or not getattr(self, "_dragging", False):
            self._drag = None
            return
        self.tree.configure(cursor="")
        p = self.iid_path[self._drag]
        self._drag = None
        self._dragging = False
        tgt = self.tree.identify_row(e.y)
        if not tgt:
            folder = None
        elif tgt.startswith("F:"):
            folder = tgt
        else:
            folder = self.tree.parent(tgt) or None
        if folder == "F:★":
            if p not in self.db.data["favorites"]:
                self.db.toggle("favorites", p)
            self.refill()
        elif folder and folder.startswith("F:user:"):
            self._move(p, folder[len("F:user:"):])
        elif folder is None:
            self._move(p, None)


# ============================================================== application
class App:
    def __init__(self, root, mt):
        self.root = root
        self.mt = mt
        self.engine = Engine()
        self.session_path = None
        self.cfg = self._load_cfg()
        self.engine.pre_enabled = bool(self.cfg.get("pre_slots", False))
        self.engine.auto_bypass = bool(self.cfg.get("auto_bypass", True))
        self._apply_metro_defaults()
        set_accent_colors(self.cfg.get("accent", C["amber"]))
        self.plugdb = plugindb.PluginDB(os.path.splitext(CONFIG_PATH)[0] + "_plugins.json", fx.default_vst3_dirs())
        self.scan_state = None
        self._scan_thread = None
        self.fx_windows = {}
        self.clip_slot = None                       # a copied insert (its settings, as saved in a session)
        self.clip_chain = {"fx": None, "pre": None}  # a copied chain of inserts / pre-record inserts
        self._loading = None
        self._fit_job = None
        self._last_status = 0
        self._ui_cache = {}
        self._started = time.monotonic()
        self.midi_in = None
        self._taps = []
        self._eco_plugins = False
        self._eco_check = None
        global UI
        try:
            UI = max(1.0, float(root.tk.call("tk", "scaling")) / (96 / 72))
        except Exception:
            UI = 1.0
        root.title(APP)
        root.configure(bg=C["bg"])
        self._style()
        self._menu()
        self._build()
        self._keys()
        root.protocol("WM_DELETE_WINDOW", self.quit)
        self._start_audio()
        self._start_midi()
        root.after(4000, self.start_plugin_scan)
        root.update_idletasks()
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        mw = min(root.winfo_reqwidth(), sw - 40)
        mh = min(root.winfo_reqheight(), sh - 80)
        root.minsize(mw, mh)
        # The window size belongs to the user: give it an explicit geometry and stop it
        # from following the content's requested size (which would make the faders and
        # the window chase each other when the window is not maximised).
        w, h = max(mw, int(sw * 0.85)), max(mh, int(sh * 0.85))
        root.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
        root.pack_propagate(False)
        self._tick()

    # ---------------------------------------------------------------- config
    def _load_cfg(self):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_cfg(self):
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, indent=2)
        except Exception:
            pass

    def _open_stream(self, in_dev, out_dev, sr, block, exclusive=False):
        e = self.engine
        self.mt.call(lambda: e.open_stream(in_dev, out_dev, sr, block, exclusive))
        e.lat_measured = self.cfg.get("measured", {}).get(e.stream_key)  # loopback result for this setup

    def _start_audio(self):
        e = self.engine
        e.lat_extra_ms = float(self.cfg.get("lat_extra_ms", 0.0))
        tries = []
        if "out_dev" in self.cfg:
            tries.append((self.cfg.get("in_dev"), self.cfg["out_dev"], self.cfg.get("sr", 48000), self.cfg.get("block", 512),
                          self.cfg.get("exclusive", False)))
        if sd is not None:
            try:
                di, do = sd.default.device
                sr = int(sd.query_devices(do, "output")["default_samplerate"])
                tries.append((di if di is not None and di >= 0 else None, do, sr, 512, False))
                tries.append((None, do, sr, 512, False))
            except Exception:
                pass
        err = None
        for in_dev, out_dev, sr, block, excl in tries:
            try:
                self._open_stream(in_dev, out_dev, sr, block, excl)
                err = None
                break
            except Exception as ex:
                err = ex
        if err is not None or e.stream is None:
            messagebox.showwarning(APP, f"Could not open the audio device:\n{err}\n\nOpen Audio → Audio settings.")
        self._inputs_changed()

    def _start_midi(self):
        """Opens the MIDI keyboard(s) chosen in Audio settings (default: all of them)."""
        if self.midi_in is not None:
            self.midi_in.close()
            self.midi_in = None
        sel = self.cfg.get("midi_in", "all")
        if sel == "none":
            return
        names = midi.list_inputs()
        devices = None if sel == "all" else [i for i, n in enumerate(names) if n == sel]
        try:
            self.midi_in = midi.MidiIn(self.engine.midi_q.append, devices)
            if self.midi_in.errors:
                self.engine.last_error = "MIDI: " + "; ".join(self.midi_in.errors)
        except Exception as ex:
            self.engine.last_error = f"MIDI input: {ex}"

    def _inputs_changed(self):
        for s in self.strips:
            s.set_inputs(self.engine.nin)

    # ------------------------------------------------------------------- UI
    def _style(self):
        st = ttk.Style(self.root)
        st.theme_use("clam")
        st.configure("N.TCombobox", fieldbackground=C["black"], background=C["black"], foreground=C["text"],
                     arrowcolor=C["dim"], bordercolor=C["black"], lightcolor=C["black"], darkcolor=C["black"],
                     relief="flat", borderwidth=0, arrowsize=int(11 * UI), padding=(4, 1))
        st.map("N.TCombobox", fieldbackground=[("readonly", C["black"])], foreground=[("readonly", C["text"])],
               selectbackground=[("readonly", C["black"])], selectforeground=[("readonly", C["text"])],
               background=[("active", C["panel2"])], arrowcolor=[("active", C["text"])],
               bordercolor=[("focus", C["black"])], lightcolor=[("focus", C["black"])])
        for k, v in (("background", C["panel2"]), ("foreground", C["text"]), ("activeBackground", C["cap"]),
                     ("activeForeground", C["text"]), ("disabledForeground", C["dim"]), ("selectColor", C["amber"]),
                     ("relief", "flat"), ("activeBorderWidth", 0), ("borderWidth", 0)):
            self.root.option_add(f"*Menu.{k}", v)
        self.root.option_add("*TCombobox*Listbox.background", C["panel2"])
        self.root.option_add("*TCombobox*Listbox.foreground", C["text"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", C["amber"])
        self.root.option_add("*TCombobox*Listbox.selectForeground", C["black"])
        st.configure("N.Horizontal.TProgressbar", background=C["amber"], troughcolor=C["black"])
        st.configure("N.Treeview", background=C["black"], fieldbackground=C["black"], foreground=C["text"],
                     rowheight=int(21 * UI), borderwidth=0, font=(FONT, 9))
        st.map("N.Treeview", background=[("selected", C["amber"])], foreground=[("selected", C["black"])])
        st.configure("N.Treeview.Heading", background=C["panel2"], foreground=C["dim"], relief="flat",
                     font=(FONT, 8, "bold"))
        st.map("N.Treeview.Heading", background=[("active", C["panel2"])])

    def _hint(self, action):
        keys = self.shortcuts.get(action) or []
        return key_label(keys[0]) if keys else ""

    def _menu(self):
        m = tk.Menu(self.root)
        f = tk.Menu(m, tearoff=0)
        f.add_command(label="New session", command=self.new_session, accelerator=self._hint("new"))
        f.add_command(label="Open session…", command=self.open_session, accelerator=self._hint("open"))
        f.add_command(label="Save", command=self.save_session, accelerator=self._hint("save"))
        f.add_command(label="Save as…", command=lambda: self.save_session(True))
        f.add_separator()
        pm = tk.Menu(f, tearoff=0)
        pm.configure(postcommand=lambda: self._fill_presets(pm))
        f.add_cascade(label="Session presets", menu=pm)
        f.add_separator()
        f.add_command(label="Export mixdown (stereo WAV)…", command=self.export_mix, accelerator=self._hint("export"))
        f.add_command(label="Export all tracks (stems)…", command=self.export_stems)
        f.add_separator()
        f.add_command(label="Quit", command=self.quit)
        m.add_cascade(label="File", menu=f)
        ed = tk.Menu(m, tearoff=0)
        ed.add_command(label="Undo last take", command=self.undo, accelerator=self._hint("undo"))
        m.add_cascade(label="Edit", menu=ed)
        a = tk.Menu(m, tearoff=0)
        a.add_command(label="Audio settings…", command=self.audio_dialog)
        a.add_command(label="Measure latency (loopback)…", command=self.measure_dialog)
        a.add_command(label="Rescan VST3 plug-ins", command=self.start_plugin_scan)
        m.add_cascade(label="Audio", menu=a)
        o = tk.Menu(m, tearoff=0)
        self.pre_var = tk.BooleanVar(value=self.engine.pre_enabled)
        o.add_checkbutton(label="Pre-record inserts (2 per track, printed on the tape)", variable=self.pre_var,
                          command=lambda: self.set_pre(self.pre_var.get()))
        self.auto_var = tk.BooleanVar(value=self.engine.auto_bypass)
        o.add_checkbutton(label="Bypass plug-ins with no audio going through them", variable=self.auto_var,
                          command=self.toggle_auto_bypass)
        o.add_separator()
        acc = tk.Menu(o, tearoff=0)
        self.accent_var = tk.StringVar(value=C["amber"])
        for name, col in ACCENTS:
            acc.add_radiobutton(label=name, value=col, variable=self.accent_var,
                                command=lambda: self.set_accent(self.accent_var.get()))
        acc.add_separator()
        acc.add_command(label="Custom…", command=self.custom_accent)
        o.add_cascade(label="Accent colour", menu=acc)
        self.perf_var = tk.BooleanVar(value=self.cfg.get("perf_meter", True))
        o.add_checkbutton(label="Performance meter (status bar)", variable=self.perf_var,
                          command=self.toggle_perf_meter)
        o.add_command(label="Keyboard shortcuts…", command=self.shortcuts_dialog)
        m.add_cascade(label="Options", menu=o)
        h = tk.Menu(m, tearoff=0)
        h.add_command(label="Controls and shortcuts", command=self.help)
        m.add_cascade(label="Help", menu=h)
        self._menubar(m)

    def _menubar(self, m):
        """The Windows menu bar can't be dark: the menus go in a flat bar drawn by the app."""
        bar = getattr(self, "menu_bar", None)
        if bar is None:
            bar = self.menu_bar = tk.Frame(self.root, bg=C["bg"])
            first = self.root.pack_slaves()
            bar.pack(side="top", fill="x", before=first[0]) if first else bar.pack(side="top", fill="x")
        for ch in bar.winfo_children():
            ch.destroy()
        self._menus = m
        for i in range(m.index("end") + 1):
            if m.type(i) != "cascade":
                continue
            label = m.entrycget(i, "label")
            sub = self.root.nametowidget(m.entrycget(i, "menu"))
            b = Btn(bar, label, None, font=(FONT, 9), padx=10, pady=2, bg=C["bg"])
            b.command = lambda b=b, sub=sub: sub.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())
            b.pack(side="left")

    def _build(self):
        e = self.engine
        top = tk.Frame(self.root, bg=C["bg"])
        top.pack(fill="x", padx=10, pady=(10, 6))

        # --- reels
        rf = tk.Frame(top, bg=C["panel"])
        rf.pack(side="left", fill="y")
        self.reels = Reels(rf)
        self.reels.pack(padx=6, pady=6)

        # --- tape character (packed before the transport so it never gets squeezed out)
        kf = tk.Frame(top, bg=C["panel"])
        kf.pack(side="right", fill="y")
        hdr = tk.Frame(kf, bg=C["panel"])
        hdr.pack(fill="x", padx=8, pady=(8, 2))
        tk.Label(hdr, text="TAPE CHARACTER", bg=C["panel"], fg=C["dim"], font=(FONT, 8, "bold")).pack(side="left")
        self.eng_map = {"Mix": "builtin", "Every track": "builtin_tracks"}
        self.eng_var = tk.StringVar()
        eng_cb = ttk.Combobox(hdr, textvariable=self.eng_var, width=12, state="readonly", style="N.TCombobox",
                              font=(FONT, 8), values=list(self.eng_map))
        eng_cb.pack(side="right")
        eng_cb.bind("<<ComboboxSelected>>", self._engine_changed)
        tk.Label(hdr, text="APPLIED ON", bg=C["panel"], fg=C["dim"], font=(FONT, 7, "bold")).pack(side="right", padx=4)
        grid = tk.Frame(kf, bg=C["panel"])
        grid.pack(padx=8)
        pct = lambda v: f"{v * 100:.0f}%"
        self.knobs = {}
        specs = [("sat", "SATURATION", 0, 1, pct, False), ("wow", "WOW", 0, 1, pct, False),
                 ("flutter", "FLUTTER", 0, 1, pct, False), ("hiss", "HISS", 0, 1, pct, False),
                 ("age", "AGE", 0, 1, pct, False), ("damage", "DAMAGE", 0, 1, pct, False),
                 ("speed", "VARISPEED", 0.5, 1.5, lambda v: f"{(v - 1) * 100:+.1f}%", True)]
        for i, (key, lab, lo, hi, fm, bip) in enumerate(specs):
            k = Knob(grid, lab, lo, hi, getattr(e, key), Engine.TAPE_DEFAULTS[key], fmt=fm, bipolar=bip,
                     command=lambda v, key=key: self._set_param(key, v))
            k.grid(row=i // 4, column=i % 4, padx=2, pady=2)
            self.knobs[key] = k
        mf = tk.Frame(grid, bg=C["panel"])
        mf.grid(row=1, column=3, padx=2)
        tk.Label(mf, text="MONITOR", bg=C["panel"], fg=C["dim"], font=(FONT, 7, "bold")).pack()
        self.mon_var = tk.StringVar(value="Auto")
        self.mon_map = {"Auto": "auto", "Input": "input", "Tape": "tape", "Direct": "direct"}
        mc = ttk.Combobox(mf, textvariable=self.mon_var, values=list(self.mon_map), width=7,
                          state="readonly", style="N.TCombobox", font=(FONT, 8))
        mc.pack(pady=2)
        mc.bind("<<ComboboxSelected>>", self._monitor_changed)
        Btn(mf, "UNDO TAKE", self.undo, font=(FONT, 7, "bold"), padx=4).pack(pady=(6, 0), fill="x")

        # --- transport
        tf = tk.Frame(top, bg=C["panel"])
        tf.pack(side="left", fill="both", expand=True, padx=10)
        head = tk.Frame(tf, bg=C["panel"])
        head.pack(fill="x", padx=12, pady=(10, 0))
        tk.Label(head, text="16", bg=C["panel"], fg=C["amber"], font=(FONT, 16, "bold")).pack(side="left")
        tk.Label(head, text="Nøni", bg=C["panel"], fg=C["text"], font=(FONT, 16, "bold")).pack(side="left")
        tk.Label(head, text="  tape multitrack", bg=C["panel"], fg=C["dim"], font=(FONT, 9)).pack(side="left", pady=(5, 0))
        self.state_lbl = tk.Label(head, text="STOP", bg=C["panel2"], fg=C["dim"], font=(FONT, 9, "bold"), padx=10, width=7)
        self.state_lbl.pack(side="right")

        cnt = tk.Frame(tf, bg=C["black"])
        cnt.pack(fill="x", padx=12, pady=8)
        self.counter = tk.Label(cnt, text="00:00.00", bg=C["black"], fg=C["amber"], font=(MONO, 34, "bold"))
        self.counter.pack(side="left", padx=12)
        info = tk.Frame(cnt, bg=C["black"])
        info.pack(side="right", padx=12)
        self.bar_lbl = tk.Label(info, text="Bar 1.1", bg=C["black"], fg=C["text"], font=(MONO, 11))
        self.bar_lbl.pack(anchor="e")
        self.speed_lbl = tk.Label(info, text="Speed 100%", bg=C["black"], fg=C["dim"], font=(MONO, 9))
        self.speed_lbl.pack(anchor="e")

        trn = tk.Frame(tf, bg=C["panel"])
        trn.pack(pady=(0, 6))
        big = (SYM, 16, "bold")
        self.b_rtz = Btn(trn, "⏮", self.rtz, font=big, padx=12)
        self.b_rew = Btn(trn, "◀◀", lambda: self.wind(-1), font=big, padx=12)
        self.b_ff = Btn(trn, "▶▶", lambda: self.wind(1), font=big, padx=12)
        self.b_stop = Btn(trn, "■", self.stop, font=big, padx=14)
        self.b_play = Btn(trn, "▶", self.play, font=big, padx=14, on_color=C["green"])
        self.b_rec = Btn(trn, "●", self.record, font=big, padx=14, on_color=C["red"])
        self.b_rec.configure(fg=C["red"])
        self.b_eco = Btn(trn, "ECO", self.toggle_eco, font=(FONT, 10, "bold"), padx=8, on_color=C["green"])
        for b in (self.b_rtz, self.b_rew, self.b_ff, self.b_stop, self.b_play, self.b_rec):
            b.pack(side="left", padx=3)
        self.b_eco.pack(side="left", padx=(10, 3), fill="y")

        loc = tk.Frame(tf, bg=C["panel"])
        loc.pack(pady=(2, 4))
        loc2 = tk.Frame(tf, bg=C["panel"])
        loc2.pack(pady=(0, 10))
        small = (FONT, 8, "bold")
        Btn(loc, "SET A", lambda: self.set_loc("a"), font=small).pack(side="left", padx=2)
        self.a_btn = Btn(loc, "A 00:00.00", lambda: self.goto_loc("a"), font=(MONO, 8))
        self.a_btn.pack(side="left", padx=2)
        Btn(loc, "SET B", lambda: self.set_loc("b"), font=small).pack(side="left", padx=(10, 2))
        self.b_btn = Btn(loc, "B 00:00.00", lambda: self.goto_loc("b"), font=(MONO, 8))
        self.b_btn.pack(side="left", padx=2)
        self.loop_btn = Btn(loc, "LOOP A–B", self.toggle_loop, font=small)
        self.loop_btn.pack(side="left", padx=(10, 2))
        self.click_btn = Btn(loc2, "CLICK", self.toggle_metro, font=small)
        self.click_btn.pack(side="left", padx=2)
        self.metro_var = tk.StringVar(value=e.metro_sound)
        mcb = ttk.Combobox(loc2, textvariable=self.metro_var, values=metronome.SOUNDS, width=9, state="readonly",
                           style="N.TCombobox", font=(FONT, 8))
        mcb.pack(side="left", padx=2)
        mcb.bind("<<ComboboxSelected>>", self._metro_sound)
        self.metro_knob = Knob(loc2, None, -40, 6, e.metro_db, -10.0, size=24,
                               fmt=lambda v: f"{v:+.0f} dB", command=self._metro_vol)
        self.metro_knob.pack(side="left", padx=(2, 6))
        self.bpm_var = tk.StringVar(value=f"{e.bpm:g}")
        sp = tk.Spinbox(loc2, from_=30, to=300, increment=1, textvariable=self.bpm_var, width=4,
                        bg=C["black"], fg=C["text"], buttonbackground=C["panel2"], relief="flat",
                        insertbackground=C["text"], font=(MONO, 9), command=self._bpm)
        sp.pack(side="left", padx=2)
        sp.bind("<Return>", lambda ev: (self._bpm(), self.root.focus_set()))
        sp.bind("<FocusOut>", lambda ev: self._bpm())
        tk.Label(loc2, text="BPM", bg=C["panel"], fg=C["dim"], font=small).pack(side="left")
        Btn(loc2, "TAP", self.tap_tempo, font=small).pack(side="left", padx=(6, 2))

        # --- mixer
        mix = tk.Frame(self.root, bg=C["bg"])
        mix.pack(fill="both", expand=True, padx=10, pady=(0, 6))
        self.mix_frame = mix
        self.fader_len = 150
        mix.bind("<Configure>", self._on_mix_resize)
        inner = tk.Frame(mix, bg=C["bg"])
        inner.pack(fill="both", expand=True)
        self.mix_inner = inner
        self.strips = []
        for i in range(NUM_TRACKS):
            s = Strip(inner, self, i)
            s.grid(row=0, column=i, sticky="nsew", padx=1)
            inner.grid_columnconfigure(i, weight=1, uniform="strip")  # all strips share the width
            s.show_pre(e.pre_enabled)
            self.strips.append(s)
        inner.grid_rowconfigure(0, weight=1)
        ms = tk.Frame(inner, bg=C["panel"])
        inner.grid_columnconfigure(NUM_TRACKS, minsize=int(7 * UI))  # gap before the master
        ms.grid(row=0, column=NUM_TRACKS + 1, sticky="nsew", padx=1)
        inner.grid_columnconfigure(NUM_TRACKS + 1, weight=1, uniform="strip")  # as wide as a track
        self.master_strip = ms
        m_title = tk.Label(ms, text="MASTER", bg=C["panel"], fg=C["amber"], font=(FONT, 10, "bold"))
        m_title.pack(fill="x")
        m_title.bind("<Button-3>", self._master_menu)
        tk.Label(ms, text="INSERTS", bg=C["panel"], fg=C["dim"], font=(FONT, 7, "bold")).pack(pady=(6, 1))
        mins = tk.Frame(ms, bg=C["panel"])
        mins.pack(fill="x", padx=4)
        self.master_fx_buttons = []
        for j in range(fx.MAX_SLOTS):
            b = FxSlotButton(mins, self, lambda: self.engine.master_fx, j, "Master")
            b.pack(fill="x", pady=(0, 1))
            self.master_fx_buttons.append(b)
        self.mono_btn = Btn(ms, "MONO", self.toggle_mono, font=(FONT, 8, "bold"), padx=4)
        self.mono_btn.pack(fill="x", padx=4, pady=(8, 0))
        # spacer sized at run time so the master fader starts at the same height as the tracks'
        self.m_spacer = tk.Frame(ms, bg=C["panel"], height=1)
        self.m_spacer.pack(fill="x")
        mfm = tk.Frame(ms, bg=C["panel"])
        mfm.pack(pady=2)
        self.m_fader = make_fader(mfm, self._master, length=150)
        self.m_fader.set(e.master_db)
        self.m_fader.pack(side="left")
        self.m_meters = [Meter(mfm, height=150, width=9), Meter(mfm, height=150, width=9)]
        for mm in self.m_meters:
            mm.pack(side="left", padx=(3, 0))
        self.m_db = tk.Label(ms, text=db_text(e.master_db), bg=C["panel"], fg=C["dim"], font=(MONO, 8))
        self.m_db.pack(pady=(0, 3))
        self.root.after(300, self._align_master)

        sb = tk.Frame(self.root, bg=C["black"])
        sb.pack(fill="x", side="bottom", before=mix)
        self.perf = tk.Frame(sb, bg=C["black"])
        tk.Label(self.perf, text="CPU", bg=C["black"], fg=C["dim"], font=(FONT, 7, "bold")).pack(side="left", padx=(10, 4))
        self.perf_w, self.perf_h = int(110 * UI), int(8 * UI)
        self.perf_cv = tk.Canvas(self.perf, width=self.perf_w, height=self.perf_h, bg=C["panel2"],
                                 highlightthickness=0)
        self.perf_cv.pack(side="left")
        self.perf_bar = self.perf_cv.create_rectangle(0, 0, 0, self.perf_h + 2, fill=C["green"], width=0)
        self.perf_pk = self.perf_cv.create_line(-5, 0, -5, self.perf_h + 2, fill=C["text"])
        self.perf_lbl = tk.Label(self.perf, text="", bg=C["black"], fg=C["dim"], font=(MONO, 8), width=5, anchor="e")
        self.perf_lbl.pack(side="left", padx=(2, 8))
        tip = "Audio engine load: the share of each audio buffer's time spent computing it. Near 100% → dropouts."
        for w in self.perf.winfo_children() + [self.perf]:
            w.bind("<Enter>", lambda ev: self.flash_status(tip))
        self._perf_hold = (0.0, 0.0)
        self.status = tk.Label(sb, text="", bg=C["black"], fg=C["dim"], anchor="w", font=(FONT, 8), padx=8)
        if self.perf_var.get():
            self.perf.pack(side="right")
        self.status.pack(side="left", fill="x", expand=True)

    # ---------------------------------------------------- smooth resizing
    STRIP_MAX = 120  # widest a channel strip gets (x UI scale), so huge screens don't stretch it

    def _on_mix_resize(self, ev):
        # The strips share the window's width, up to STRIP_MAX each: past that, the mixer
        # stays centred. This is cheap, so it follows the window at once.
        most = (NUM_TRACKS + 1) * (int(self.STRIP_MAX * UI) + 2) + int(7 * UI)
        pad = max(0, (ev.width - most) // 2)
        if pad != getattr(self, "_mix_pad", 0):
            self._mix_pad = pad
            self.mix_inner.pack_configure(padx=pad)
        # Resize faders only once the window has stopped changing size, so the
        # layout is recomputed once instead of on every intermediate size.
        if self._fit_job is not None:
            self.root.after_cancel(self._fit_job)
        self._fit_job = self.root.after(150, lambda h=ev.height: self._fit_faders(h))

    def _align_master(self):
        """Puts the master fader at the same height as the track faders."""
        try:
            self.root.update_idletasks()
            d = self.strips[0].fader.winfo_rooty() - self.m_fader.winfo_rooty()
            if d:
                self.m_spacer.configure(height=max(1, int(self.m_spacer.cget("height")) + d))
        except tk.TclError:
            pass

    def _fit_faders(self, height, force=False):
        self._fit_job = None
        self._fit_widths()
        fixed = self.strips[0].winfo_reqheight() - self.fader_len
        new = int(max(110 * UI, min(520 * UI, height - fixed - 8)))
        if abs(new - self.fader_len) < 6 and not force:
            self._align_master()
            return
        self.fader_len = new
        for s in self.strips:
            s.fader.configure(length=new)
            s.meter.resize(new)
        self.m_fader.configure(length=new)
        for m in self.m_meters:
            m.resize(new)
        self.root.after_idle(self._align_master)

    def _fit_widths(self):
        """Wider strips get a slightly thicker fader and meter."""
        try:
            self.root.update_idletasks()
            w = self.strips[0].winfo_width()
        except tk.TclError:
            return
        k = max(0.0, min(1.0, (w / UI - 62) / (self.STRIP_MAX - 62)))  # 0 = narrowest, 1 = widest
        fw, mw = int((16 + 8 * k) * UI), int((8 + 4 * k) * UI)
        if (fw, mw) == getattr(self, "_fit_w", None):
            return
        self._fit_w = (fw, mw)
        for s in self.strips:
            s.fader.configure(width=fw)
            s.meter.resize(s.meter.h, mw)
        self.m_fader.configure(width=fw)
        for m in self.m_meters:
            m.resize(m.h, mw)

    @property
    def shortcuts(self):
        """{action: [keys]}: the defaults, with the user's own choices (saved in the config)."""
        sc = getattr(self, "_shortcuts", None)
        if sc is None:
            sc = {a: list(keys) for a, _l, keys in SHORTCUTS}
            for a, keys in (self.cfg.get("shortcuts") or {}).items():
                if a in sc and isinstance(keys, list):
                    sc[a] = [k for k in keys if isinstance(k, str)][:2]
            self._shortcuts = sc
        return sc

    def _actions(self):
        return {"play": self.toggle_play, "record": self.record, "rtz": self.rtz,
                "rew": lambda: self.wind(-1), "ff": lambda: self.wind(1), "loop": self.toggle_loop,
                "metro": self.toggle_metro, "tap": self.tap_tempo,
                "set_a": lambda: self.set_loc("a"), "set_b": lambda: self.set_loc("b"),
                "goto_a": lambda: self.goto_loc("a"), "goto_b": lambda: self.goto_loc("b"),
                "eco": self.toggle_eco, "mono": self.toggle_mono, "undo": self.undo,
                "new": self.new_session, "open": self.open_session, "save": self.save_session,
                "export": self.export_mix}

    def _keys(self):
        """One handler for every key press: the key is named exactly as the shortcuts dialog
        records it, then looked up."""
        self._keymap = {k: a for a, keys in self.shortcuts.items() for k in keys}
        if not getattr(self, "_keys_bound", False):
            self.root.bind("<KeyPress>", self._on_key)
            self.root.bind_all("<Button-1>", self._unfocus, add="+")
            self._keys_bound = True

    def _on_key(self, ev):
        k = key_from_event(ev)
        if k is None:
            return None
        action = self._keymap.get(k)
        if action is None and k.startswith("Shift-"):  # R with Shift (or Caps Lock) is still R
            k = k[len("Shift-"):]
            action = self._keymap.get(k)
        if action is None:
            return None
        # plain keys don't fire while typing in a text field; Ctrl/Alt ones always do
        if not ("Control-" in k or "Alt-" in k) and isinstance(ev.widget, (str, tk.Entry, tk.Spinbox)):
            return None
        fn = self._actions().get(action)
        if fn is not None:
            fn()
        return "break"

    def _shortcuts_changed(self):
        self.cfg["shortcuts"] = {a: list(k) for a, k in self.shortcuts.items()}
        self._save_cfg()
        self._keys()
        self._menu()  # menu accelerators

    def shortcuts_dialog(self):
        if getattr(self, "_sc_win", None) is not None and self._sc_win.winfo_exists():
            self._sc_win.lift()
            return
        win = self._sc_win = tk.Toplevel(self.root, bg=C["panel"])
        win.title("Keyboard shortcuts")
        win.transient(self.root)
        win.resizable(False, False)
        tk.Label(win, text="Click a key, then press the new one (with Ctrl, Alt or Shift if you like).\n"
                           "Esc cancels, right-click clears. Saved for next time.",
                 bg=C["panel"], fg=C["dim"], font=(FONT, 8), justify="left").grid(
            row=0, column=0, columnspan=3, sticky="w", padx=10, pady=(10, 6))
        btns = {}
        capturing = [None]
        note = tk.Label(win, text="", bg=C["panel"], fg=C["amber"], font=(FONT, 8))

        def paint():
            for (a, c), b in btns.items():
                keys = self.shortcuts.get(a, [])
                b.configure(text=key_label(keys[c]) if c < len(keys) else "—")

        def start(a, c):
            paint()
            capturing[0] = (a, c)
            btns[(a, c)].configure(text="press a key…")
            note.configure(text="")
            win.focus_force()

        def clear(a, c):
            keys = self.shortcuts.get(a, [])
            if c < len(keys):
                keys.pop(c)
                self._shortcuts_changed()
            capturing[0] = None
            paint()

        def on_key(ev):
            if capturing[0] is None:
                return None
            k = key_from_event(ev)
            if k is None:
                return "break"  # a modifier alone: wait for the key itself
            a, c = capturing[0]
            capturing[0] = None
            if k == "Escape":
                paint()
                return "break"
            labels = {x: lab for x, lab, _d in SHORTCUTS}
            for other, ks in self.shortcuts.items():
                if k in ks and other != a:
                    ks.remove(k)
                    note.configure(text=f"{key_label(k)} was on “{labels[other]}”: moved here.")
            keys = list(self.shortcuts.get(a, []))
            if c < len(keys):
                keys[c] = k  # replaces the key in that column
            else:
                keys.append(k)
            self.shortcuts[a] = list(dict.fromkeys(keys))[:2]
            self._shortcuts_changed()
            paint()
            return "break"

        for r_, (a, label, _d) in enumerate(SHORTCUTS, 1):
            tk.Label(win, text=label, bg=C["panel"], fg=C["text"], font=(FONT, 9), anchor="w").grid(
                row=r_, column=0, sticky="w", padx=(10, 12), pady=1)
            for c in range(2):
                b = Btn(win, "", lambda a=a, c=c: start(a, c), font=(FONT, 8), width=14)
                b.grid(row=r_, column=c + 1, padx=2, pady=1)
                b.bind("<Button-3>", lambda e, a=a, c=c: clear(a, c))
                btns[(a, c)] = b
        n = len(SHORTCUTS) + 1
        note.grid(row=n, column=0, columnspan=3, sticky="w", padx=10, pady=(6, 0))
        bf = tk.Frame(win, bg=C["panel"])
        bf.grid(row=n + 1, column=0, columnspan=3, pady=10)

        def reset():
            self._shortcuts = {a: list(keys) for a, _l, keys in SHORTCUTS}
            self._shortcuts_changed()
            note.configure(text="Default shortcuts restored.")
            paint()

        Btn(bf, "Reset to defaults", reset).pack(side="left", padx=4)
        Btn(bf, "Close", win.destroy).pack(side="left", padx=4)
        win.bind("<KeyPress>", on_key)
        paint()
        win.focus_force()

    # ---------------------------------------------------- performance meter
    def toggle_perf_meter(self):
        on = self.perf_var.get()
        self.cfg["perf_meter"] = on
        self._save_cfg()
        if on and not self.perf.winfo_manager():
            self.perf.pack(side="right", before=self.status)
        elif not on and self.perf.winfo_manager():
            self.perf.pack_forget()

    def _draw_perf(self):
        if not self.perf.winfo_manager():
            return
        e = self.engine
        live = e.stream is not None
        load = e.load if live else 0.0
        pk, e.load_peak = e.load_peak, 0.0
        hold, t = self._perf_hold
        now = time.monotonic()
        if pk >= hold or now - t > 1.5:  # the peak mark stays up for a moment
            hold, t = pk, now
            self._perf_hold = (hold, t)
        w, h = self.perf_w, self.perf_h
        col = C["green"] if load < 0.6 else (C["yellow"] if load < 0.85 else C["red"])
        x = int(min(1.0, load) * w)
        hx = int(min(1.0, hold) * w)
        key = (x, hx, col)
        if key != getattr(self, "_perf_key", None):
            self._perf_key = key
            self.perf_cv.coords(self.perf_bar, 0, 0, x, h + 2)
            self.perf_cv.itemconfigure(self.perf_bar, fill=col)
            self.perf_cv.coords(self.perf_pk, hx, 0, hx, h + 2)
            self.perf_cv.itemconfigure(self.perf_pk, fill=C["red"] if hold >= 0.85 else C["text"])
        self._put(self.perf_lbl, text=f"{load * 100:.0f}%" if live else "—")

    def _unfocus(self, ev):
        """Clicking outside a text field gives the keyboard back to the transport shortcuts."""
        w = ev.widget
        if isinstance(w, (str, tk.Entry, tk.Spinbox, ttk.Combobox, tk.Listbox)):
            return  # str = combobox drop-down list: leave it alone
        try:
            if isinstance(self.root.focus_get(), ENTRY_TYPES) and w.winfo_toplevel() is self.root:
                self.root.focus_set()
        except Exception:
            pass

    # --------------------------------------------------------- actions
    def _set_param(self, key, v):
        setattr(self.engine, key, v)
        self.engine.dirty = True

    def _engine_changed(self, _e=None):
        e = self.engine
        e.tape_engine = self.eng_map[self.eng_var.get()]
        e.dirty = True
        self.root.focus_set()

    def _monitor_changed(self, _e=None):
        self.engine.monitor = self.mon_map[self.mon_var.get()]
        self.root.focus_set()

    def _master(self, v):
        self.engine.master_db = v
        self.m_db.configure(text=db_text(v))

    def _bpm(self):
        try:
            self.engine.bpm = min(300.0, max(30.0, float(self.bpm_var.get().replace(",", "."))))
        except ValueError:
            self.bpm_var.set(f"{self.engine.bpm:g}")

    def play(self):
        self.engine.recording = False
        self.engine.play()

    def stop(self):
        self.engine.stop(brake=True)  # a winding tape slows down smoothly

    def toggle_play(self):
        self.engine.toggle_play()

    def record(self):
        e = self.engine
        if not e.any_armed():
            self.flash_status("Arm at least one track (the channel's ● REC button) before recording.")
            return
        if not e.record():
            messagebox.showwarning(APP, "No audio input is active (Audio → Audio settings).")

    def toggle_eco(self):
        e = self.engine
        e.eco = not e.eco
        e.dirty = True
        self.flash_status("ECO on: while recording the tape simulation is off, and armed tracks and the master "
                          "run their plug-ins in low-latency mode." if e.eco else "ECO off.")

    def _eco_service(self):
        """ECO with armed tracks: plug-ins on the monitored path switch to their low-latency
        settings (before the take, so the latency doesn't change during it); any that still
        add delay are bypassed while recording. Everything is restored afterwards."""
        e = self.engine
        want = e.eco and e.any_armed()
        if not want:
            if self._eco_plugins:
                self._eco_plugins = False
                self._eco_check = None
                with e.lock:
                    for s in e.all_fx():
                        if s._eco_saved is not None or s.eco_bypass:
                            fx.eco_exit(s)
            return
        cur = list(self._eco_slots())
        ids = {id(s) for s in cur}
        with e.lock:  # a track that was disarmed gets its plug-ins back as they were
            for s in e.all_fx():
                if id(s) not in ids and (s._eco_saved is not None or s.eco_bypass):
                    fx.eco_exit(s)
        new = [s for s in cur if s._eco_saved is None and s.kind in ("vst3", "instrument")]
        if new or not self._eco_plugins:
            self._eco_plugins = True
            n = sum(fx.eco_enter(s) for s in new)
            self._eco_check = time.monotonic() + 0.4  # plug-ins report their new latency after a block or two
            if n:
                self.flash_status(f"ECO: {n} plug-in setting(s) switched to low latency.")
        if self._eco_check is not None and time.monotonic() > self._eco_check:
            self._eco_check = None
            # pre-record inserts and instruments are part of the take: never bypassed
            slow = [s for s in self._eco_slots(pre=False) if s.kind != "instrument" and not s.eco_bypass
                    and s.latency > 0]
            with e.lock:
                for s in slow:
                    s.eco_bypass = True
            if slow:
                self.flash_status("ECO: bypassed while armed (they add latency): " + ", ".join(s.name for s in slow))

    def _desktop_service(self):
        """Captures the desktop audio only while a track that records it is armed."""
        e = self.engine
        need = any(t.armed and t.source == "desktop" for t in e.tracks)
        d = e.desktop
        if d is not None and (not need or d.sr != e.sr):
            e.desktop = None
            d.close()
            d = None
        if need and d is None and desktop.available():
            e.desktop = desktop.DesktopCapture(e.sr, self.cfg.get("desktop_src"))
            self.root.after(700, self._desktop_check)

    def _desktop_check(self):
        d = self.engine.desktop
        if d is None:
            return
        if d.error:
            self.engine.last_error = f"desktop audio: {d.error}"
            messagebox.showwarning(APP, f"Could not capture the desktop audio:\n{d.error}")
        else:
            self.flash_status(f"Recording source: desktop audio from {d.name}. Tip: play 16Nøni through "
                              "another device (or ASIO), or its own sound ends up in the recording too.")

    def _eco_slots(self, pre=True):
        e = self.engine
        for tr in e.tracks:
            if tr.armed:
                yield from (s for s in tr.fx if s is not None)
                if pre:
                    if tr.inst[0] is not None:
                        yield tr.inst[0]
                    if e.pre_enabled:
                        yield from (s for s in tr.pre if s is not None)
        yield from (s for s in e.master_fx if s is not None)

    def rtz(self):
        e = self.engine
        if e.state in ("rew", "ff", "brake"):
            e.stop()
        e.locate(0)

    def wind(self, d):
        e = self.engine
        if e.state == ("rew" if d < 0 else "ff"):
            e.stop(brake=True)
        else:
            e.wind(d)

    def set_loc(self, which):
        setattr(self.engine, "loc_" + which, self.engine.pos / self.engine.sr)
        self.engine.dirty = True

    def goto_loc(self, which):
        e = self.engine
        if e.state in ("rew", "ff", "brake"):
            e.stop()
        e.locate(getattr(e, "loc_" + which))

    def toggle_loop(self):
        self.engine.loop = not self.engine.loop

    def toggle_metro(self):
        self.engine.metro = not self.engine.metro

    def toggle_mono(self):
        e = self.engine
        e.mono = not e.mono
        e.dirty = True
        self.flash_status("MONO: the master is summed to mono (also in the mixdown export)." if e.mono
                          else "MONO off: stereo master.")

    def _apply_metro_defaults(self):
        e = self.engine
        e.metro_sound = self.cfg.get("metro_sound", e.metro_sound)
        e.metro_db = float(self.cfg.get("metro_db", e.metro_db))

    def _metro_sound(self, _e=None):
        e = self.engine
        e.metro_sound = self.metro_var.get()
        self.cfg["metro_sound"] = e.metro_sound
        self._save_cfg()
        e.dirty = True
        self.root.focus_set()
        if not e.metro or e.state != "play":  # let you hear it
            self._preview_click()

    def _metro_vol(self, v):
        self.engine.metro_db = v
        self.cfg["metro_db"] = v
        self.engine.dirty = True
        self._save_cfg()

    def _preview_click(self):
        """Plays one accented beat of the chosen sound through the output."""
        e = self.engine
        acc, _ = metronome.sounds(e.metro_sound, e.sr)
        e.preview = (acc * np.float32(10 ** (e.metro_db / 20))).copy()

    TAPS_NEEDED = 4

    def tap_tempo(self):
        """Tap in time: from the 4th tap on, the tempo (whole BPM) follows the last taps."""
        now = time.monotonic()
        if self._taps and now - self._taps[-1] > 2.0:
            self._taps = []
        self._taps = (self._taps + [now])[-8:]
        if len(self._taps) < self.TAPS_NEEDED:
            self.flash_status(f"TAP {len(self._taps)}/{self.TAPS_NEEDED}: keep tapping in time "
                              "(T on the keyboard works too)…")
            return
        gaps = np.diff(self._taps)
        bpm = int(round(min(300.0, max(30.0, 60.0 / float(np.median(gaps))))))
        self.engine.bpm = float(bpm)
        self.bpm_var.set(str(bpm))
        self.engine.dirty = True
        self.flash_status(f"Tempo {bpm} BPM ({len(self._taps)} taps)")

    def undo(self):
        if self.engine.recording:
            self.flash_status("Stop recording before undoing.")
        elif self.engine.undo_last_take():
            self.flash_status("Last take undone.")
        else:
            self.flash_status("Nothing to undo.")

    def flash_status(self, text):
        self._put(self.status, text=text, fg=C["amber"])
        self._last_status = time.monotonic() + 3

    # ------------------------------------------------------------- inserts
    def fx_menu(self, btn, ev):
        slots = btn.get_slots()
        i = btn.i
        s = slots[i]
        m = tk.Menu(self.root, tearoff=0)
        if getattr(btn, "instrument", False):
            if s is None:
                self.choose_vst3(btn)
                return
            m.add_command(label=f"Edit {s.name}…", command=lambda: self.open_fx_editor(btn))
            m.add_checkbutton(label="Bypass", onvalue=True, offvalue=False,
                              variable=tk.BooleanVar(value=s.bypass), command=lambda: self.toggle_bypass(s))
            m.add_command(label="Replace instrument…", command=lambda: self.choose_vst3(btn))
            m.add_separator()
            m.add_command(label="Copy", command=lambda: self.copy_fx(btn))
            self._paste_item(m, btn)
            m.add_separator()
            m.add_command(label="Remove", command=lambda: self.remove_fx(slots, i))
            m.tk_popup(ev.x_root, ev.y_root)
            return
        add = tk.Menu(m, tearoff=0)
        for name in fx.BUILTINS:
            add.add_command(label=name, command=lambda n=name: self.set_builtin(btn, n))
        if fx.BUILTINS:
            add.add_separator()
        add.add_command(label="VST3 plug-in…", command=lambda: self.choose_vst3(btn))
        if s is None:
            m.add_cascade(label="Add effect", menu=add)
            self._paste_item(m, btn)
        else:
            m.add_command(label=f"Edit {s.name}…", command=lambda: self.open_fx_editor(btn))
            m.add_checkbutton(label="Bypass", onvalue=True, offvalue=False,
                              variable=tk.BooleanVar(value=s.bypass), command=lambda: self.toggle_bypass(s))
            m.add_cascade(label="Replace with", menu=add)
            if i > 0:
                m.add_command(label="Move up", command=lambda: self.move_fx(slots, i, -1))
            if i < len(slots) - 1:
                m.add_command(label="Move down", command=lambda: self.move_fx(slots, i, 1))
            m.add_separator()
            m.add_command(label="Copy", command=lambda: self.copy_fx(btn))
            self._paste_item(m, btn)
            m.add_separator()
            m.add_command(label="Remove", command=lambda: self.remove_fx(slots, i))
        m.add_separator()
        self.chain_menu_items(m, slots, btn.chain, btn.owner.replace(" pre-record", ""))
        m.tk_popup(ev.x_root, ev.y_root)

    # ---------------------------------------------------- copy / paste of inserts
    def _paste_item(self, m, btn):
        c = self.clip_slot
        ok = c is not None and (c["kind"] == "instrument") == (btn.chain == "inst")
        m.add_command(label=f"Paste {c['name']}" if ok else "Paste", state="normal" if ok else "disabled",
                      command=lambda: self.paste_fx(btn))

    def chain_menu_items(self, m, slots, kind, owner):
        """Copy / paste of a whole chain: the inserts, or (kind "pre") the pre-record inserts."""
        what = "pre-record inserts" if kind == "pre" else "inserts"
        has = any(s is not None for s in slots)
        m.add_command(label=f"Copy {what} of {owner}", state="normal" if has else "disabled",
                      command=lambda: self.copy_chain(slots, kind, owner))
        clip = self.clip_chain[kind]
        if clip is not None:
            names = ", ".join(d["name"] for d in clip["slots"] if d)
            label = f"Paste {what} ({names})"
            if len(label) > 60:
                label = label[:58] + "…)"
        else:
            label = f"Paste {what}"
        m.add_command(label=label, state="normal" if clip is not None else "disabled",
                      command=lambda: self.paste_chain(slots, kind, owner))

    def copy_fx(self, btn, quiet=False):
        s = btn.slot
        if s is None:
            return
        self.clip_slot = s.to_dict()
        if not quiet:
            self.flash_status(f"{s.name} copied: right-click another slot → Paste.")

    def copy_chain(self, slots, kind, owner):
        what = "pre-record inserts" if kind == "pre" else "inserts"
        self.clip_chain[kind] = dict(owner=owner, slots=[None if s is None else s.to_dict() for s in slots])
        self.flash_status(f"{what.capitalize()} of {owner} copied: right-click another track → Paste {what}.")

    def _make_slots(self, dicts, done):
        """New inserts from copied settings (VST3s load on the main thread), then done(slots)."""
        if self._loading is not None:
            self.flash_status("Another plug-in is still loading…")
            return
        if any(d and d["kind"] != "builtin" for d in dicts):
            self.flash_status("Loading " + ", ".join(d["name"] for d in dicts if d) + "…")
            self._last_status = time.monotonic() + 60
        self.mt.close_editor()

        def make():
            out, errs = [], []
            for d in dicts:
                try:
                    loader = fx.load_instrument if d and d["kind"] == "instrument" else fx.load_vst3
                    out.append(fx.slot_from_dict(d, loader))
                except Exception as ex:
                    out.append(None)
                    errs.append(f"{d['name']}: {ex}")
            return out, errs

        fut = self.mt.submit(make)
        self._loading = fut

        def poll():
            if not fut.done():
                self.root.after(60, poll)
                return
            self._loading = None
            self._last_status = 0
            try:
                out, errs = fut.result()
            except Exception as ex:
                out, errs = [], [str(ex)]
            if errs:
                messagebox.showerror(APP, "Could not paste:\n" + "\n".join(errs))
            done(out)

        poll()

    def paste_fx(self, btn):
        c = self.clip_slot
        if c is None or (c["kind"] == "instrument") != (btn.chain == "inst"):
            return

        def done(out):
            if out and out[0] is not None:
                self._place_fx(btn, out[0])
                btn._shown = ("stale",)
                btn.refresh()
                self.flash_status(f"{out[0].name} pasted on {btn.owner}.")

        self._make_slots([c], done)

    def paste_chain(self, slots, kind, owner):
        clip = self.clip_chain[kind]
        if clip is None:
            return

        def done(out):
            out = (list(out) + [None] * len(slots))[:len(slots)]
            for s in slots:
                self._close_fx_window(s)
            with self.engine.lock:
                slots[:] = out
            self.engine.dirty = True
            self._refresh_slots()
            what = "Pre-record inserts" if kind == "pre" else "Inserts"
            self.flash_status(f"{what} of {clip['owner']} pasted on {owner}.")

        self._make_slots(clip["slots"], done)

    def _master_menu(self, e):
        m = tk.Menu(self.root, tearoff=0)
        self.chain_menu_items(m, self.engine.master_fx, "fx", "Master")
        m.tk_popup(e.x_root, e.y_root)

    def _refresh_slots(self):
        for btns in [s.fx_buttons + s.pre_buttons for s in self.strips] + [self.master_fx_buttons]:
            for bt in btns:
                bt._shown = ("stale",)
                bt.refresh()

    def _place_fx(self, btn, slot):
        slots = btn.get_slots()
        old = slots[btn.i]
        self._close_fx_window(old)
        with self.engine.lock:
            slots[btn.i] = slot
        self.engine.dirty = True
        btn.refresh()

    def set_builtin(self, btn, name):
        try:
            slot = fx.make_builtin(name)
        except Exception as ex:
            messagebox.showerror(APP, f"Could not create {name}:\n{ex}")
            return
        self._place_fx(btn, slot)
        self.open_fx_editor(btn)

    def toggle_bypass(self, s):
        s.bypass = not s.bypass
        s.error = None
        self.engine.dirty = True

    def move_fx(self, slots, i, d):
        with self.engine.lock:
            slots[i], slots[i + d] = slots[i + d], slots[i]
        self.engine.dirty = True

    def _drop_target(self, x, y):
        w = self.root.winfo_containing(x, y)
        return w if type(w) is FxSlotButton else None

    def _slot_buttons(self):
        for s in self.strips:
            yield from s.fx_buttons
            yield from s.pre_buttons
        yield from self.master_fx_buttons

    def drag_hover(self, src, x, y):
        """Highlights the one slot the insert would land on (and nothing else)."""
        tgt = self._drop_target(x, y)
        if tgt is src:
            tgt = None
        for bt in self._slot_buttons():
            if bt._shown == "hl" and bt is not tgt:
                bt.highlight(False)
        if tgt is not None and tgt._shown != "hl":
            tgt.highlight(True)
        self._hover = tgt

    def drag_drop(self, src, x, y):
        """Same chain: the insert moves there (swapping places with the one there, if any).
        Empty slot of another chain: a copy goes there. Full slot of another chain: swap."""
        self._hover = None
        for bt in self._slot_buttons():
            if bt._shown == "hl":
                bt.highlight(False)
        tgt = self._drop_target(x, y)
        if tgt is None or tgt is src or src.slot is None:
            return
        a, b = src.get_slots(), tgt.get_slots()
        i, j = src.i, tgt.i
        if a is not b and b[j] is None:
            self.copy_fx(src, quiet=True)
            self.paste_fx(tgt)
            return
        with self.engine.lock:
            a[i], b[j] = b[j], a[i]
        self.engine.dirty = True
        self._refresh_slots()

    def remove_fx(self, slots, i):
        self._close_fx_window(slots[i])
        with self.engine.lock:
            slots[i] = None
        self.engine.dirty = True

    def _close_fx_window(self, slot):
        if slot is None:
            return
        win = self.fx_windows.pop(id(slot), None)
        if win is not None:
            win.destroy()
        if self.mt.editor_slot is slot:
            self.mt.close_editor()

    def choose_vst3(self, btn):
        PluginBrowser(self, btn)

    def start_plugin_scan(self):
        """Reads vendor and category of new or changed VST3 plug-ins in the background
        (cached, so only the first scan takes a while)."""
        if self._scan_thread is not None and self._scan_thread.is_alive():
            return

        def work():
            try:
                self.plugdb.scan(progress=lambda i, n: setattr(self, "scan_state", (i, n)))
            except Exception as ex:
                self.engine.last_error = f"plug-in scan: {ex}"
            finally:
                self.scan_state = None

        self.scan_state = (0, 0)
        self._scan_thread = threading.Thread(target=work, name="plugin-scan", daemon=True)
        self._scan_thread.start()

    # ------------------------------------------------------------- options
    def set_pre(self, on):
        e = self.engine
        e.pre_enabled = bool(on)
        self.pre_var.set(e.pre_enabled)
        self.cfg["pre_slots"] = e.pre_enabled
        self._save_cfg()
        for s in self.strips:
            s.show_pre(e.pre_enabled)
        self.root.update_idletasks()
        self._fit_faders(self.mix_frame.winfo_height(), force=True)
        if on:
            self.flash_status("Pre-record inserts on: two slots under each input, recorded with the take "
                              "(e.g. an amp sim for a DI guitar).")

    def toggle_auto_bypass(self):
        e = self.engine
        e.auto_bypass = bool(self.auto_var.get())
        if not e.auto_bypass:
            for s in e.all_fx():
                s.idle = False
        self.cfg["auto_bypass"] = e.auto_bypass
        self._save_cfg()

    def custom_accent(self):
        col = colorchooser.askcolor(color=C["amber"], parent=self.root, title="Accent colour")[1]
        if col:
            self.set_accent(col)

    def set_accent(self, col):
        """Changes the accent colour everywhere, live."""
        col = col.lower()
        old_acc, old_slot = C["amber"].lower(), C["slot"].lower()
        set_accent_colors(col)
        swap = {old_acc: C["amber"], old_slot: C["slot"]}
        opts = ("bg", "fg", "activebackground", "activeforeground", "highlightbackground", "highlightcolor",
                "selectbackground", "insertbackground", "troughcolor", "selectcolor")

        def walk(w):
            for o in opts:
                try:
                    v = str(w.cget(o)).lower()
                except (tk.TclError, ValueError):
                    continue
                if v in swap:
                    try:
                        w.configure(**{o: swap[v]})
                    except tk.TclError:
                        pass
            if isinstance(w, Btn):
                if w.on_color.lower() == old_acc:
                    w.on_color = C["amber"]
                w.paint()
            if isinstance(w, (Knob, Fader)):
                w._draw()
            if isinstance(w, FxSlotButton):
                w._shown = ("recolour",)
            for ch in w.winfo_children():
                walk(ch)

        walk(self.root)
        self._style()
        self.root.option_add("*TCombobox*Listbox.selectBackground", C["amber"])
        self._ui_cache.clear()
        self.accent_var.set(C["amber"])
        self.cfg["accent"] = C["amber"]
        self._save_cfg()

    def load_vst3_into(self, btn, path):
        if self._loading is not None:
            self.flash_status("Another plug-in is still loading…")
            return
        name = os.path.splitext(os.path.basename(path))[0]
        self.flash_status(f"Loading {name}…")
        self._last_status = time.monotonic() + 60
        self.mt.close_editor()
        loader = fx.load_instrument if getattr(btn, "instrument", False) else fx.load_vst3
        fut = self.mt.submit(lambda: loader(path))
        self._loading = fut

        def poll():
            if not fut.done():
                self.root.after(100, poll)
                return
            self._loading = None
            self._last_status = 0
            try:
                slot = fut.result()
            except Exception as ex:
                messagebox.showerror(APP, f"Could not load {name}:\n{ex}")
                return
            self._place_fx(btn, slot)
            self.flash_status(f"{slot.name} loaded on {btn.owner}.")
            self.open_fx_editor(btn)

        poll()

    def open_fx_editor(self, btn):
        s = btn.slot
        if s is None:
            return
        if s.kind in ("vst3", "instrument"):
            self.mt.close_editor()
            ev = threading.Event()
            self.mt.editor_ev, self.mt.editor_slot = ev, s
            before = set(winutil.thread_windows(self.mt.native_id))
            fut = self.mt.submit(lambda: s.plugin.show_editor(ev))
            fut.add_done_callback(lambda f: setattr(s, "error", str(f.exception())) if f.exception() else None)
            title = f"{btn.owner} – {s.name}"
            deadline = time.monotonic() + 8

            def place():
                # The plug-in window is created by the main thread: find it, then put it
                # centred over 16Nøni, owned by it (so it stays on top) and fully on screen.
                if ev.is_set() or fut.done() or time.monotonic() > deadline:
                    return
                new = [h for h in winutil.thread_windows(self.mt.native_id) if h not in before]
                if not new:
                    self.root.after(40, place)
                    return
                try:
                    winutil.place_over(new[0], int(self.root.wm_frame(), 16), title)
                    self.vst_hwnd, self.vst_topmost = new[0], True
                except Exception as ex:
                    self.engine.last_error = f"plug-in window: {ex}"

            self.root.after(40, place)
            return
        win = self.fx_windows.get(id(s))
        if win is not None and win.winfo_exists():
            win.lift()
            return
        win = tk.Toplevel(self.root, bg=C["panel"])
        win.title(f"{btn.owner} – {s.name}")
        win.transient(self.root)
        win.resizable(False, False)
        self.fx_windows[id(s)] = win
        win.protocol("WM_DELETE_WINDOW", lambda: (self.fx_windows.pop(id(s), None), win.destroy()))
        tk.Label(win, text=s.name.upper(), bg=C["panel"], fg=C["amber"], font=(FONT, 11, "bold")).pack(pady=(10, 4))
        grid = tk.Frame(win, bg=C["panel"])
        grid.pack(padx=12)
        for i, p in enumerate(s.params):
            v = s.values.get(p.label, p.default)
            if p.log:
                ratio = p.hi / p.lo
                to_u = lambda x, p=p, r=ratio: math.log(x / p.lo) / math.log(r)
                from_u = lambda u, p=p, r=ratio: p.lo * r ** u
                k = Knob(grid, p.label, 0, 1, to_u(v), to_u(p.default), fmt=lambda u, p=p, f=from_u: p.fmt(f(u)),
                         command=lambda u, i=i, f=from_u: self._fx_param(s, i, f(u)))
            else:
                k = Knob(grid, p.label, p.lo, p.hi, v, p.default, fmt=p.fmt, bipolar=p.lo < 0 < p.hi,
                         command=lambda x, i=i: self._fx_param(s, i, x))
            k.grid(row=i // 4, column=i % 4, padx=4, pady=4)
        bf = tk.Frame(win, bg=C["panel"])
        bf.pack(pady=10)
        byp = Btn(bf, "BYPASS", lambda: (self.toggle_bypass(s), byp.set_on(s.bypass)), on_color=C["amber"])
        byp.set_on(s.bypass)
        byp.pack(side="left", padx=4)
        Btn(bf, "Close", lambda: (self.fx_windows.pop(id(s), None), win.destroy())).pack(side="left", padx=4)

    def _fx_param(self, s, i, v):
        s.set_value(i, v)
        self.engine.dirty = True

    # ------------------------------------------------------------ tracks/files
    def import_wav(self, k):
        p = filedialog.askopenfilename(title="Import WAV", filetypes=[("WAV files", "*.wav"), ("All", "*.*")])
        if not p:
            return
        try:
            self.engine.import_wav(k, p, self.engine.pos / self.engine.sr)
            self.flash_status(f"Imported {os.path.basename(p)} on track {k + 1}.")
        except Exception as ex:
            messagebox.showerror(APP, f"Import failed:\n{ex}")

    def export_track(self, k):
        tr = self.engine.tracks[k]
        if tr.tape.length == 0:
            messagebox.showinfo(APP, "The track is empty.")
            return
        p = filedialog.asksaveasfilename(title="Export track", defaultextension=".wav",
                                         initialfile=f"{k + 1:02d} {tr.name}.wav", filetypes=[("WAV", "*.wav")])
        if p:
            wavio.write_wav(p, tr.tape.to_array(), self.engine.sr, 24)
            self.flash_status(f"Track exported: {p}")

    def clear_track(self, k):
        if messagebox.askyesno(APP, f"Erase all audio on track {k + 1}?\nThis cannot be undone."):
            self.engine.clear_track(k)

    def export_stems(self):
        e = self.engine
        if e.content_seconds() == 0:
            messagebox.showinfo(APP, "The tape is empty.")
            return
        d = filedialog.askdirectory(title="Folder for the stems")
        if not d:
            return
        n = 0
        for tr in e.tracks:
            if tr.tape.length:
                safe = "".join(ch for ch in tr.name if ch not in '\\/:*?"<>|')
                wavio.write_wav(os.path.join(d, f"{tr.idx + 1:02d} {safe}.wav"), tr.tape.to_array(), e.sr, 24)
                n += 1
        self.flash_status(f"{n} tracks exported to {d}")

    def export_mix(self):
        e = self.engine
        length = e.content_seconds()
        if length == 0:
            messagebox.showinfo(APP, "The tape is empty: nothing to export.")
            return
        start, end = 0.0, length + 2.0
        if e.loop and e.loc_b > e.loc_a:
            if messagebox.askyesno(APP, f"Export only the A–B section ({fmt_time(e.loc_a)} → {fmt_time(e.loc_b)})?\n"
                                        "Choose No to export the whole tape."):
                start, end = e.loc_a, e.loc_b
        p = filedialog.asksaveasfilename(title="Export mixdown", defaultextension=".wav",
                                         initialfile="mixdown.wav", filetypes=[("WAV 24-bit", "*.wav")])
        if not p:
            return
        self.mt.close_editor()
        win = tk.Toplevel(self.root, bg=C["panel"])
        win.title("Exporting…")
        win.transient(self.root)
        win.resizable(False, False)
        tk.Label(win, text="Bouncing the mix (with tape character and inserts)…", bg=C["panel"], fg=C["text"]).pack(padx=20, pady=(16, 6))
        bar = ttk.Progressbar(win, length=int(320 * UI), maximum=1.0, style="N.Horizontal.TProgressbar")
        bar.pack(padx=20, pady=(0, 16))
        st = {"p": 0.0, "done": False, "err": None, "cancel": False}
        win.protocol("WM_DELETE_WINDOW", lambda: st.update(cancel=True))

        def work():
            try:
                out = e.render_mix(start, end, progress=lambda f: st.update(p=f), cancel=lambda: st["cancel"])
                if out is not None:
                    wavio.write_wav(p, out, e.sr, 24)
            except Exception as ex:
                st["err"] = ex
            st["done"] = True

        threading.Thread(target=work, daemon=True).start()

        def poll():
            bar["value"] = st["p"]
            if st["done"]:
                win.destroy()
                if st["err"]:
                    messagebox.showerror(APP, f"Export failed:\n{st['err']}")
                elif not st["cancel"]:
                    self.flash_status(f"Mixdown exported: {p}")
            else:
                self.root.after(80, poll)

        poll()

    # -------------------------------------------------------------- sessions
    def _confirm_discard(self):
        if not self.engine.dirty:
            return True
        r = messagebox.askyesnocancel(APP, "There are unsaved changes. Save the session?")
        if r is None:
            return False
        if r:
            return self.save_session()
        return True

    def _close_all_editors(self):
        self.mt.close_editor()
        for w in list(self.fx_windows.values()):
            w.destroy()
        self.fx_windows.clear()

    def new_session(self):
        if not self._confirm_discard():
            return
        self._close_all_editors()
        self.engine.reset()
        self._apply_metro_defaults()
        self.session_path = None
        self.refresh_controls()

    def open_session(self):
        if not self._confirm_discard():
            return
        p = filedialog.askopenfilename(title="Open session",
                                       filetypes=[("16Nøni session", f"*{SESSION_EXT}"), ("All", "*.*")])
        if not p:
            return
        self._close_all_editors()
        self.root.configure(cursor="watch")
        self.root.update_idletasks()
        try:
            loader = lambda path, state: self.mt.call(lambda: fx.load_vst3(path, state))
            iloader = lambda path, state: self.mt.call(lambda: fx.load_instrument(path, state))
            warns = self.engine.load_session(p, loader, iloader)
        except Exception as ex:
            messagebox.showerror(APP, f"Could not open the session:\n{ex}")
            return
        finally:
            self.root.configure(cursor="")
        self.session_path = p
        self.refresh_controls()
        if not self.engine.pre_enabled and any(s for tr in self.engine.tracks for s in tr.pre):
            self.set_pre(True)
            self.flash_status("This session uses pre-record inserts: Options → Pre-record inserts is now on.")
        if warns:
            messagebox.showwarning(APP, "Some items could not be loaded:\n" + "\n".join(warns))

    # ---------------------------------------------------- session presets
    def _fill_presets(self, pm):
        pm.delete(0, "end")
        pm.add_command(label="Save current settings as preset…", command=self.save_preset)
        pm.add_separator()
        try:
            names = sorted((fn for fn in os.listdir(PRESET_DIR) if fn.lower().endswith(PRESET_EXT)), key=str.lower)
        except OSError:
            names = []
        for fn in names:
            pm.add_command(label=fn[:-len(PRESET_EXT)], command=lambda p=os.path.join(PRESET_DIR, fn): self.load_preset(p))
        if not names:
            pm.add_command(label="(no presets yet)", state="disabled")
        pm.add_separator()
        pm.add_command(label="Load settings from a file…", command=lambda: self.load_preset(None))
        pm.add_command(label="Open the presets folder", command=self._open_preset_dir)

    def _open_preset_dir(self):
        os.makedirs(PRESET_DIR, exist_ok=True)
        try:
            os.startfile(PRESET_DIR)
        except Exception as ex:
            messagebox.showinfo(APP, f"Presets are in:\n{PRESET_DIR}\n\n{ex}")

    def save_preset(self):
        name = simpledialog.askstring(APP, "Preset name\n(track names, inputs, mixer, inserts, tape and metronome "
                                           "settings; no audio):", parent=self.root)
        name = "".join(ch for ch in (name or "") if ch not in '\\/:*?"<>|').strip()
        if not name:
            return
        os.makedirs(PRESET_DIR, exist_ok=True)
        p = os.path.join(PRESET_DIR, name + PRESET_EXT)
        if os.path.exists(p) and not messagebox.askyesno(APP, f"A preset called “{name}” exists. Replace it?"):
            return
        try:
            self.engine.save_preset(p)
        except Exception as ex:
            messagebox.showerror(APP, f"Could not save the preset:\n{ex}")
            return
        self.flash_status(f"Preset “{name}” saved (File → Session presets).")

    def load_preset(self, p=None):
        if p is None:
            p = filedialog.askopenfilename(title="Load settings from a preset or a session",
                                           initialdir=PRESET_DIR if os.path.isdir(PRESET_DIR) else None,
                                           filetypes=[("16Nøni preset or session", f"*{PRESET_EXT} *{SESSION_EXT}"),
                                                      ("All", "*.*")])
            if not p:
                return
        name = os.path.splitext(os.path.basename(p))[0]
        if not messagebox.askyesno(APP, f"Apply “{name}”?\n\nTrack names, inputs, mixer, inserts, tape and "
                                        "metronome settings are replaced. The recorded audio stays."):
            return
        self._close_all_editors()
        self.root.configure(cursor="watch")
        self.root.update_idletasks()
        try:
            loader = lambda path, state: self.mt.call(lambda: fx.load_vst3(path, state))
            iloader = lambda path, state: self.mt.call(lambda: fx.load_instrument(path, state))
            warns = self.engine.load_preset(p, loader, iloader)
        except Exception as ex:
            messagebox.showerror(APP, f"Could not load the preset:\n{ex}")
            return
        finally:
            self.root.configure(cursor="")
        self.refresh_controls()
        self.engine.dirty = True
        if not self.engine.pre_enabled and any(s for tr in self.engine.tracks for s in tr.pre):
            self.set_pre(True)
        self.flash_status(f"Preset “{name}” applied.")
        if warns:
            messagebox.showwarning(APP, "Some items could not be loaded:\n" + "\n".join(warns))

    @staticmethod
    def _session_target(p):
        """One folder per session: <where>/<Name>/<Name>.16n, with the audio in <Name>/Tracks."""
        p = os.path.abspath(p)
        name = os.path.splitext(os.path.basename(p))[0]
        parent = os.path.dirname(p)
        if os.path.basename(parent).lower() == name.lower():
            return p  # already inside its own folder
        return os.path.join(parent, name, name + SESSION_EXT)

    def save_session(self, save_as=False):
        p = self.session_path
        if save_as or not p:
            p = filedialog.asksaveasfilename(title="Save session (a folder with this name is created)",
                                             defaultextension=SESSION_EXT,
                                             filetypes=[("16Nøni session", f"*{SESSION_EXT}")])
            if not p:
                return False
            target = self._session_target(p)
            if target != os.path.abspath(p) and os.path.exists(target):
                if not messagebox.askyesno(APP, f"{target} already exists.\nReplace it?"):
                    return False
        else:
            target = self._session_target(p)  # sessions saved by older versions move to the new layout
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            self.engine.save_session(target)
        except Exception as ex:
            messagebox.showerror(APP, f"Saving failed:\n{ex}")
            return False
        moved = self.session_path is not None and os.path.abspath(self.session_path) != target
        self.session_path = target
        self.flash_status(("Session saved in its own folder: " if moved else "Session saved: ")
                          + f"{target}  (audio in Tracks)")
        return True

    def refresh_controls(self):
        e = self.engine
        for s in self.strips:
            s.refresh()
        for k, kn in self.knobs.items():
            kn.set(getattr(e, k))
        self.m_fader.set(e.master_db)
        self.bpm_var.set(f"{e.bpm:g}")
        self.metro_var.set(e.metro_sound)
        self.metro_knob.set(e.metro_db)
        inv = {v: k for k, v in self.mon_map.items()}
        self.mon_var.set(inv.get(e.monitor, "Auto"))
        self._eco_plugins = False  # a new set of plug-ins: re-apply ECO if needed
        e.dirty = False

    # ----------------------------------------------------------- dialogs
    def audio_dialog(self):
        if sd is None:
            messagebox.showerror(APP, "The sounddevice module is not available.")
            return
        e = self.engine
        win = tk.Toplevel(self.root, bg=C["panel"])
        win.title("Audio settings")
        win.transient(self.root)
        win.grab_set()
        apis = sd.query_hostapis()
        devs = sd.query_devices()
        api_names = [a["name"] for a in apis]
        pad = dict(padx=10, pady=5, sticky="w")

        def lab(r, t):
            tk.Label(win, text=t, bg=C["panel"], fg=C["text"]).grid(row=r, column=0, **pad)

        lab(0, "Driver type")
        api_var = tk.StringVar()
        api_cb = ttk.Combobox(win, textvariable=api_var, values=api_names, state="readonly", width=44)
        api_cb.grid(row=0, column=1, **pad)
        lab(1, "Input")
        in_var = tk.StringVar()
        in_cb = ttk.Combobox(win, textvariable=in_var, state="readonly", width=44)
        in_cb.grid(row=1, column=1, **pad)
        lab(2, "Output")
        out_var = tk.StringVar()
        out_cb = ttk.Combobox(win, textvariable=out_var, state="readonly", width=44)
        out_cb.grid(row=2, column=1, **pad)
        lab(3, "Sample rate")
        sr_var = tk.StringVar(value=str(e.sr))
        ttk.Combobox(win, textvariable=sr_var, values=["44100", "48000", "88200", "96000"], width=10).grid(row=3, column=1, **pad)
        lab(4, "Buffer size")
        blk = self.cfg.get("block", 512)
        bl_var = tk.StringVar(value="Auto" if not blk else str(blk))
        ttk.Combobox(win, textvariable=bl_var, values=["Auto", "64", "128", "256", "512", "1024", "2048"],
                     width=10).grid(row=4, column=1, **pad)
        lab(5, "Extra latency compensation (ms)")
        lat_var = tk.StringVar(value=f"{e.lat_extra_ms:g}")
        tk.Entry(win, textvariable=lat_var, width=10).grid(row=5, column=1, **pad)
        excl_var = tk.BooleanVar(value=bool(self.cfg.get("exclusive", False)))
        excl_cb = tk.Checkbutton(win, text="WASAPI exclusive mode (lower latency, other apps go silent)",
                                 variable=excl_var, bg=C["panel"], fg=C["text"], selectcolor=C["black"],
                                 activebackground=C["panel"], activeforeground=C["text"])
        excl_cb.grid(row=6, column=0, columnspan=2, padx=10, pady=2, sticky="w")
        lab(7, "MIDI input (keyboard)")
        midi_names = midi.list_inputs()
        midi_opts = ["All MIDI inputs", "(none)"] + midi_names
        cur_midi = self.cfg.get("midi_in", "all")
        midi_var = tk.StringVar(value={"all": "All MIDI inputs", "none": "(none)"}.get(cur_midi, cur_midi))
        ttk.Combobox(win, textvariable=midi_var, values=midi_opts, state="readonly", width=44).grid(row=7, column=1, **pad)
        lab(8, "Desktop audio from")
        desk_srcs = desktop.list_sources()
        default_lbl = f"Windows default output ({desktop.default_name()})" if desktop.available() else "(not available)"
        desk_map = {default_lbl: None}
        desk_map.update({name: did for did, name in desk_srcs})
        cur_desk = self.cfg.get("desktop_src")
        desk_var = tk.StringVar(value=next((k for k, v in desk_map.items() if v == cur_desk), default_lbl))
        ttk.Combobox(win, textvariable=desk_var, values=list(desk_map), state="readonly", width=44).grid(
            row=8, column=1, **pad)
        note = tk.Label(win, bg=C["panel"], fg=C["dim"], justify="left")
        note.grid(row=9, column=0, columnspan=2, padx=10, pady=8, sticky="w")
        in_map, out_map = {}, {}

        def fill(_e=None):
            ai = api_names.index(api_var.get())
            in_map.clear()
            out_map.clear()
            in_map["(none)"] = None
            for i, d in enumerate(devs):
                if d["hostapi"] != ai:
                    continue
                if d["max_input_channels"] > 0:
                    in_map[f"{i}: {d['name']} ({d['max_input_channels']} in)"] = i
                if d["max_output_channels"] > 0:
                    out_map[f"{i}: {d['name']}"] = i
            in_cb["values"] = list(in_map)
            out_cb["values"] = list(out_map)
            api = apis[ai]
            di, do = api.get("default_input_device", -1), api.get("default_output_device", -1)
            in_var.set(next((k for k, v in in_map.items() if v == di), "(none)"))
            out_var.set(next((k for k, v in out_map.items() if v == do), next(iter(out_map), "")))
            excl_cb.configure(state="normal" if "WASAPI" in api_names[ai] else "disabled")
            if "ASIO" in api_names[ai]:
                note.configure(text="ASIO: pick the same interface for input and output.\n"
                                    "Use buffer size 'Auto' and set the smallest buffer that doesn't crackle\n"
                                    "in the driver's own control panel (64–128 samples is typical).\n"
                                    "16Nøni plays on the interface's outputs 1–2.")
            else:
                note.configure(text="Lowest latency: ASIO, then WASAPI exclusive, then WDM-KS. Avoid MME.\n"
                                    "Input and output must use the same driver type.\n"
                                    "Use Audio → Measure latency for sample-accurate overdubs.")

        api_cb.bind("<<ComboboxSelected>>", fill)
        cur_out = self.cfg.get("out_dev", sd.default.device[1])
        try:
            api_var.set(api_names[devs[cur_out]["hostapi"]])
        except Exception:
            api_var.set(api_names[0])
        fill()
        for k, v in in_map.items():
            if v == self.cfg.get("in_dev", -99):
                in_var.set(k)
        for k, v in out_map.items():
            if v == cur_out:
                out_var.set(k)

        def apply():
            try:
                sr = int(sr_var.get())
                block = 0 if bl_var.get().lower() == "auto" else int(bl_var.get())
                e.lat_extra_ms = float(lat_var.get().replace(",", "."))
            except ValueError:
                messagebox.showerror(APP, "Invalid values.", parent=win)
                return
            in_dev = in_map.get(in_var.get())
            out_dev = out_map.get(out_var.get())
            if out_dev is None:
                messagebox.showerror(APP, "Pick an output device.", parent=win)
                return
            e.stop()
            old_sr = e.sr
            excl = bool(excl_var.get())
            try:
                self._open_stream(in_dev, out_dev, sr, block, excl)
            except Exception as ex:
                messagebox.showerror(APP, f"The device does not accept these settings:\n{ex}", parent=win)
                return
            mv = midi_var.get()
            new_midi = {"All MIDI inputs": "all", "(none)": "none"}.get(mv, mv)
            self.cfg.update(in_dev=in_dev, out_dev=out_dev, sr=sr, block=block, lat_extra_ms=e.lat_extra_ms,
                            exclusive=excl, midi_in=new_midi, desktop_src=desk_map.get(desk_var.get()))
            if e.desktop is not None:  # reopen on the newly chosen device
                d, e.desktop = e.desktop, None
                d.close()
            self._save_cfg()
            self._start_midi()
            self._inputs_changed()
            win.destroy()
            if old_sr != sr and e.content_seconds() > 0:
                messagebox.showinfo(APP, "The sample rate changed: audio already on tape will now play\n"
                                         "faster or slower (like varispeed).")

        bf = tk.Frame(win, bg=C["panel"])
        bf.grid(row=10, column=0, columnspan=2, pady=10)
        Btn(bf, "Apply", apply).pack(side="left", padx=5)
        Btn(bf, "Cancel", win.destroy).pack(side="left", padx=5)

    def measure_dialog(self):
        e = self.engine
        if e.stream is None or e.nin == 0:
            messagebox.showwarning(APP, "Measuring needs an active input and output (Audio → Audio settings).")
            return
        win = tk.Toplevel(self.root, bg=C["panel"])
        win.title("Measure latency")
        win.transient(self.root)
        win.grab_set()
        tk.Label(win, justify="left", bg=C["panel"], fg=C["text"], text=(
            "This measures the exact time your interface takes to play a sound and record it back,\n"
            "so overdubs land sample-accurately on the tape.\n\n"
            "1. Connect output 1 of the interface to an input with a cable\n"
            "   (or hold a mic close to a speaker at moderate volume).\n"
            "2. Turn the interface's direct monitoring down.\n"
            "3. Pick that input and press Start: you will hear three short beeps.")).pack(padx=14, pady=(12, 6), anchor="w")
        row = tk.Frame(win, bg=C["panel"])
        row.pack(padx=14, anchor="w")
        tk.Label(row, text="Input", bg=C["panel"], fg=C["text"]).pack(side="left")
        ch_var = tk.StringVar(value="In 1")
        ttk.Combobox(row, textvariable=ch_var, values=[f"In {i + 1}" for i in range(e.nin)], state="readonly",
                     width=6, style="N.TCombobox").pack(side="left", padx=6)
        rt = e.lat_measured if e.lat_measured is not None else e.lat_auto
        res = tk.Label(win, bg=C["panel"], fg=C["amber"], justify="left",
                       text=f"Current round trip: {rt / e.sr * 1000:.2f} ms "
                            f"({'measured' if e.lat_measured is not None else 'reported by the driver'})")
        res.pack(padx=14, pady=10, anchor="w")
        bf = tk.Frame(win, bg=C["panel"])
        bf.pack(pady=(0, 12))

        def start():
            ch = int(ch_var.get().split()[1]) - 1
            e.start_measure(ch)
            res.configure(text="Measuring…", fg=C["text"])
            win.after(100, poll)

        def poll():
            try:
                r = e.measure_result()
            except Exception as ex:
                res.configure(text=str(ex), fg=C["red"])
                return
            if r is None:
                win.after(100, poll)
                return
            samples, q = r
            e.lat_measured = samples
            self.cfg.setdefault("measured", {})[e.stream_key] = samples
            self._save_cfg()
            res.configure(fg=C["green"], text=(
                f"Round trip: {samples} samples = {samples / e.sr * 1000:.2f} ms "
                f"(driver reported {e.lat_auto / e.sr * 1000:.2f} ms)\n"
                "Saved for this device setup and used for every recording from now on."))

        def reset():
            e.lat_measured = None
            self.cfg.get("measured", {}).pop(e.stream_key, None)
            self._save_cfg()
            res.configure(fg=C["amber"], text=f"Using the driver's figure: {e.lat_auto / e.sr * 1000:.2f} ms")

        Btn(bf, "Start", start).pack(side="left", padx=4)
        Btn(bf, "Use driver value", reset).pack(side="left", padx=4)
        Btn(bf, "Close", win.destroy).pack(side="left", padx=4)

    def help(self):
        keys = "".join(f"  {' / '.join(key_label(k) for k in self.shortcuts[a])}  {lab}\n"
                       for a, lab, _d in SHORTCUTS if self.shortcuts.get(a))
        messagebox.showinfo(APP, (
            "SHORTCUTS (Options → Keyboard shortcuts to change them)\n" + keys + "\n"
            "  Record while playing: punch in / punch out. Rewind / fast forward: press again to stop.\n\n"
            "RECORDING\n"
            "  1. Pick the channel's input (In 1, In 2, In 1+2…)\n"
            "  2. Press the channel's ● REC to arm it\n"
            "  3. Press ● in the transport: it records over the tape (destructive)\n\n"
            "INSERTS\n"
            "  Four slots per track and on the master. Click an empty slot to add an\n"
            "  effect, click a full one to edit it. Drag a slot to move it (onto an\n"
            "  empty slot of another track: a copy). Right-click for bypass, copy,\n"
            "  paste, remove.\n"
            "  Plug-in latency is compensated automatically.\n\n"
            "MONITOR\n"
            "  Auto: input while stopped or recording, tape while playing\n"
            "  Direct: zero-latency monitoring through your interface's direct\n"
            "  monitor knob; 16Nøni never plays the input back\n\n"
            "KNOBS\n"
            "  Drag up/down (Shift = fine), mouse wheel, double-click = default\n"
            "  Double-click a fader = 0 dB\n\n"
            "Right-click a channel number to import, export or erase the track."))

    # ------------------------------------------------------------- UI loop
    def _put(self, widget, **kw):
        """configure() only when something actually changed (every redraw costs on 4K screens)."""
        key = id(widget)
        if self._ui_cache.get(key) != kw:
            self._ui_cache[key] = kw
            widget.configure(**kw)

    def _tick(self):
        e = self.engine
        started = time.perf_counter()
        try:
            put = self._put
            pos_s = e.pos / e.sr
            put(self.counter, text=fmt_time(pos_s))
            b = int(pos_s / (60.0 / e.bpm))
            put(self.bar_lbl, text=f"Bar {b // 4 + 1}.{b % 4 + 1}")
            put(self.speed_lbl, text=f"Speed {e.speed * 100:.1f}%")
            blink = (time.monotonic() % 0.8) < 0.45
            playing = e.state == "play"
            self.reels.draw(pos_s, max(15 * 60, e.content_seconds() * 1.25), e.recording, playing)
            for s in self.strips:
                s.tick(blink)
            for b_ in self.master_fx_buttons:
                b_.refresh()
            for i, mm in enumerate(self.m_meters):
                pk, e.master_peak[i] = e.master_peak[i], 0.0
                mm.set(pk)
            self.b_play.set_on(playing)
            self.b_rec.set_on(e.recording and blink)
            self.b_rew.set_on(e.state == "rew")
            self.b_ff.set_on(e.state == "ff")
            self.loop_btn.set_on(e.loop)
            self.click_btn.set_on(e.metro)
            self.mono_btn.set_on(e.mono)
            self.b_eco.set_on(e.eco)
            self._eco_service()
            self._desktop_service()
            put(self.a_btn, text=f"A {fmt_time(e.loc_a)}")
            put(self.b_btn, text=f"B {fmt_time(e.loc_b)}")
            if e.recording:
                put(self.state_lbl, text="● ECO" if e.eco else "● REC", bg=C["red"], fg=C["black"])
            elif playing:
                put(self.state_lbl, text="▶ PLAY", bg=C["green"], fg=C["black"])
            elif e.state in ("rew", "ff"):
                put(self.state_lbl, text="◀◀ REW" if e.state == "rew" else "▶▶ FF", bg=C["amber"], fg=C["black"])
            else:
                put(self.state_lbl, text="■ STOP", bg=C["panel2"], fg=C["dim"])
            self._dropout_note()
            self._keep_plugin_on_top()
            self._frame = getattr(self, "_frame", 0) + 1
            if self._frame % 3 == 0:
                self._draw_perf()
            inv = {v: k for k, v in self.eng_map.items()}
            if self.eng_var.get() != inv.get(e.tape_engine):
                self.eng_var.set(inv.get(e.tape_engine, "Mix"))
            if time.monotonic() > self._last_status:
                txt = e.stream_info
                if e.last_error:
                    txt += f"  |  ERROR: {e.last_error}"
                put(self.status, text=txt, fg=C["dim"])
            title = APP + (f" – {os.path.basename(self.session_path)}" if self.session_path else "")
            title += " *" if e.dirty else ""
            if title != self._ui_cache.get("title"):
                self._ui_cache["title"] = title
                self.root.title(title)
        except Exception as ex:  # never let the UI loop die
            self.status.configure(text=f"UI error: {ex!r}")
        # aim for ~30 fps, but never schedule back-to-back if a frame ran long
        spent = (time.perf_counter() - started) * 1000
        self.root.after(max(10, int(33 - spent)), self._tick)

    def _dropout_note(self):
        """A dropout shows up for a few seconds in the status line, then goes away
        (at most every 10 s while they keep happening)."""
        e = self.engine
        seen = getattr(self, "_xruns_seen", 0)
        if e.xruns < seen:  # stream reopened: counter restarted
            seen = 0
        if time.monotonic() - getattr(self, "_started", 0) < 5:  # the audio settling in at start-up
            self._xruns_seen = e.xruns
            return
        if e.xruns > seen and time.monotonic() - getattr(self, "_xrun_note_t", -99) > 10:
            self._xrun_note_t = time.monotonic()
            self._xruns_seen = e.xruns
            self._put(self.status, text=f"Audio dropout (the buffer ran out; {e.xruns} since the audio started). "
                                        "If it happens often: a larger buffer in Audio settings, or ECO.",
                      fg=C["dim"])
            self._last_status = time.monotonic() + 4
        elif e.xruns != seen:  # more within the 10 s: counted, not shown again
            self._xruns_seen = e.xruns

    def _keep_plugin_on_top(self):
        """The open plug-in window floats above 16Nøni while 16Nøni is the active app,
        and stops floating when you switch to another program."""
        h = getattr(self, "vst_hwnd", None)
        if h is None:
            return
        if not winutil.is_window(h):
            self.vst_hwnd = None
            return
        ours = winutil.foreground_is_ours()
        if ours != self.vst_topmost:
            winutil.set_topmost(h, ours)
            self.vst_topmost = ours

    def quit(self):
        if not self._confirm_discard():
            return
        self._close_all_editors()
        if self.midi_in is not None:
            self.midi_in.close()
        if self.engine.desktop is not None:
            self.engine.desktop.close()
        self.plugdb.save()
        try:
            self.mt.call(self.engine.close_stream)
        except Exception:
            pass
        self.root.destroy()


def _crash_log(text):
    try:
        with open(os.path.join(os.path.expanduser("~"), ".16noni_crash.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except Exception:
        pass


def dark_titlebar(win):
    """Windows 10/11: dark title bar in the app's own background colour."""
    if sys.platform != "win32" or getattr(win, "_dark_tb", False):
        return
    try:
        import ctypes
        win._dark_tb = True
        win.update_idletasks()
        hwnd = int(win.wm_frame(), 16)
        dwm = ctypes.windll.dwmapi
        on = ctypes.c_int(1)
        if dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), 4) != 0:  # DWMWA_USE_IMMERSIVE_DARK_MODE
            dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(on), 4)       # (older Windows 10 builds)
        bg = C["bg"]
        cap = ctypes.c_int(int(bg[5:7] + bg[3:5] + bg[1:3], 16))           # COLORREF 0x00bbggrr
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(cap), 4)          # caption colour (Windows 11)
    except Exception:
        pass


def win_icons(win):
    """Windows: hands the window its big and small icons at the exact sizes for its screen
    (Tk only sets the class icons, and the taskbar then blows the small one up: blurry)."""
    ico = os.path.join(ASSETS, "16noni.ico")
    if sys.platform != "win32" or getattr(win, "_icons_set", False) or not os.path.exists(ico):
        return
    try:
        import ctypes
        from ctypes import wintypes
        win._icons_set = True
        win.update_idletasks()
        u = ctypes.windll.user32
        u.LoadImageW.restype = wintypes.HANDLE
        u.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        hwnd = int(win.wm_frame(), 16)
        dpi = u.GetDpiForWindow(hwnd) or 96
        for which, metric in ((1, 11), (0, 49)):  # ICON_BIG / SM_CXICON, ICON_SMALL / SM_CXSMICON
            size = u.GetSystemMetricsForDpi(metric, dpi)
            h = u.LoadImageW(None, ico, 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
            if h:
                u.SendMessageW(hwnd, 0x80, which, h)  # WM_SETICON
    except Exception:
        pass


def set_icon(root):
    ico, png = os.path.join(ASSETS, "16noni.ico"), os.path.join(ASSETS, "icon.png")
    try:
        if sys.platform == "win32" and os.path.exists(ico):
            root.iconbitmap(default=ico)  # every window, dialogs included
        elif os.path.exists(png):
            root.iconphoto(True, tk.PhotoImage(file=png))
    except tk.TclError:
        pass


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
            # its own taskbar entry and icon (not Python's) when run from the source
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("16Noni.TapeRecorder")
        except Exception:
            pass
    winutil.boost_process()
    mt = MainThread()

    def ui():
        try:
            root = tk.Tk()
            set_icon(root)
            root.bind_class("Toplevel", "<Map>", lambda e: (dark_titlebar(e.widget), win_icons(e.widget)), add="+")
            App(root, mt)
            dark_titlebar(root)
            win_icons(root)
            try:
                root.state("zoomed")  # start maximised
            except tk.TclError:
                root.geometry("1500x900")
            if os.environ.get("NONI_SMOKE"):
                root.after(int(os.environ["NONI_SMOKE"]), root.destroy)
            root.mainloop()
        except Exception:
            _crash_log(traceback.format_exc())
        finally:
            mt.q.put(None)

    threading.Thread(target=ui, name="ui", daemon=True).start()
    mt.run()  # the main thread hosts plug-in windows until the UI closes
    os._exit(0)


if __name__ == "__main__":
    main()
