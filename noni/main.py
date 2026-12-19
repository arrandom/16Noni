"""16Nøni – a 16-track tape-style multitrack recorder."""
import sys

if len(sys.argv) > 3 and sys.argv[1] == "--scan-vst3":  # plug-in scan child process (see plugindb)
    import json as _json
    import vst3info
    with open(sys.argv[3], encoding="utf-8") as _f:
        vst3info.scan_worker(sys.argv[2], _json.load(_f))

import contextlib
import json
import math
import os
import sys
import threading
import time
import tkinter as tk
import traceback
from tkinter import colorchooser, filedialog, messagebox, simpledialog, ttk

import numpy as np

import audioexport
import autosave
import desktop
import fx
import metronome
import midi
import plugindb
import plugintrust
import session
import winutil
import theme
import dialogs
from engine import NUM_TRACKS, PRE_SLOTS, Engine, sd
from labels import APP, DESKTOP_OPTS, db_text, fmt_time, input_options
import layout as layoutmod
from layout import PanelLayout
from mainthread import MainThread
from plugin_browser import PluginBrowser
from shortcuts import Keymap, key_from_event
from theme import ACCENTS, C, FONT, MONO, SYM, set_accent_colors
from widgets import Btn, Fader, FlatMenu, Knob, Meter, Reels, make_fader

SESSION_EXT = ".16n"
CONFIG_PATH = os.environ.get("NONI_CONFIG") or os.path.join(os.path.expanduser("~"), ".16noni.json")
# assets/ sits next to the code folder in the project, next to the exe once built
ASSETS = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets")
PRESET_EXT = ".16np"
PRESET_DIR = os.environ.get("NONI_PRESETS") or os.path.join(os.path.expanduser("~"), "Documents", "16Noni Presets")

ENTRY_TYPES = (tk.Entry, tk.Spinbox)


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
        if not self._dragging and abs(e.y_root - self._start[1]) + abs(e.x_root - self._start[0]) > 6 * theme.UI:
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
        frozen = s is not None and s.bypass and self.app.engine.frozen_track(s) is not None
        key = None if s is None else (id(s), s.bypass, s.error, s.idle or s.eco_bypass, frozen)
        if key == self._shown:
            return
        self._shown = key
        if s is None:
            self.configure(text=self.empty, bg=C["black"], fg=C["dim"])
        elif frozen:  # printed on the frozen track: locked until it is unfrozen
            self.configure(text="❄ " + s.short, bg=C["black"], fg=C["blue"])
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


# ============================================================== channel strip
class Strip(tk.Frame):
    def __init__(self, master, app, idx):
        super().__init__(master, bg=C["panel"], highlightthickness=0)
        self.app, self.idx = app, idx
        tr = self.tr

        self.num = tk.Label(self, text=str(idx + 1), bg=C["panel"], fg=C["amber"], font=(FONT, 10, "bold"))
        self._frozen_shown = False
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
        menu = FlatMenu(self, tearoff=0)
        menu.add_command(label="Rename", command=lambda: (self.name.focus_set(), self.name.select_range(0, "end")))
        frozen = self.tr.frozen is not None
        menu.add_command(label="Import WAV at playhead…", command=lambda: app.import_wav(idx),
                         state="disabled" if frozen else "normal")
        menu.add_command(label="Export track (WAV, FLAC or MP3)…", command=lambda: app.export_track(idx))
        if frozen:
            menu.add_command(label="Unfreeze (original audio and inserts back)", command=lambda: app.unfreeze_track(idx))
        else:
            menu.add_command(label="Freeze: print the inserts (frees CPU)…", command=lambda: app.freeze_track(idx),
                             state="normal" if app.engine.fx_active(self.tr.fx) and self.tr.tape.length else "disabled")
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
        if tr.frozen is not None:
            self.app.flash_status(f"Track {self.idx + 1} is frozen: unfreeze it to record on it (right-click its number).")
            return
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
        fz = tr.frozen is not None
        if fz != self._frozen_shown:
            self._frozen_shown = fz
            self.num.configure(text=f"❄{self.idx + 1}" if fz else str(self.idx + 1), fg=C["blue"] if fz else C["amber"])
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
class App:
    PREROLL_CHOICES = {"Off": 0, "1 bar": 1, "2 bars": 2}

    def __init__(self, root, mt):
        self.root = root
        self.mt = mt
        self.engine = Engine()
        self.session_path = None
        self.autosave = autosave.Autosaver(autosave.default_folder(CONFIG_PATH))
        self._autosave_next = 0.0
        self._autosave_warned = None
        self.cfg = self._load_cfg()
        self.engine.pre_enabled = bool(self.cfg.get("pre_slots", False))
        self.engine.auto_bypass = bool(self.cfg.get("auto_bypass", True))
        pre = self.cfg.get("preroll_bars", 0)
        self.engine.preroll_bars = pre if pre in self.PREROLL_CHOICES.values() else 0
        self.engine.count_in = bool(self.cfg.get("count_in", True))
        self._apply_metro_defaults()
        set_accent_colors(self.cfg.get("accent", C["amber"]))
        self.plugdb = plugindb.PluginDB(os.path.splitext(CONFIG_PATH)[0] + "_plugins.json", fx.default_vst3_dirs())
        self.trust = plugintrust.PluginTrust(fx.default_vst3_dirs(), self.cfg.get("trusted_plugins") or [])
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
        size = self.cfg.get("ui_size", 100)
        self.ui_size = size if size in theme.UI_SIZES else 100
        theme.UI = theme.apply_ui_size(root, self.ui_size)
        root.title(APP)
        root.configure(bg=C["bg"])
        self._style()
        self._menu()
        self._build()
        self._keys()
        root.protocol("WM_DELETE_WINDOW", self.quit)
        self._start_audio()
        self.start_midi()
        root.after(4000, self.start_plugin_scan)
        self._update_minsize()
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        mw, mh = root.minsize()
        # The window size belongs to the user: give it an explicit geometry and stop it
        # from following the content's requested size (which would make the faders and
        # the window chase each other when the window is not maximised).
        w, h = max(mw, int(sw * 0.85)), max(mh, int(sh * 0.85))
        root.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
        root.pack_propagate(False)
        self._tick()
        root.after(700, self._startup_session)  # once the window is up

    # ---------------------------------------------------------------- config
    def _load_cfg(self):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def save_cfg(self):
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, indent=2)
        except Exception:
            pass

    def open_stream(self, in_dev, out_dev, sr, block, exclusive=False):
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
                self.open_stream(in_dev, out_dev, sr, block, excl)
                err = None
                break
            except Exception as ex:
                err = ex
        if err is not None or e.stream is None:
            messagebox.showwarning(APP, f"Could not open the audio device:\n{err}\n\nOpen Audio → Audio settings.")
        self.inputs_changed()

    def start_midi(self):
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

    def inputs_changed(self):
        for s in self.strips:
            s.set_inputs(self.engine.nin)

    # ------------------------------------------------------------------- UI
    def _style(self):
        st = ttk.Style(self.root)
        st.theme_use("clam")
        st.configure("N.TCombobox", fieldbackground=C["black"], background=C["black"], foreground=C["text"],
                     arrowcolor=C["dim"], bordercolor=C["black"], lightcolor=C["black"], darkcolor=C["black"],
                     relief="flat", borderwidth=0, arrowsize=int(11 * theme.UI), padding=(4, 1))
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
                     rowheight=int(21 * theme.UI), borderwidth=0, font=(FONT, 9))
        st.map("N.Treeview", background=[("selected", C["amber"])], foreground=[("selected", C["black"])])
        st.configure("N.Treeview.Heading", background=C["panel2"], foreground=C["dim"], relief="flat",
                     font=(FONT, 8, "bold"))
        st.map("N.Treeview.Heading", background=[("active", C["panel2"])])

    def _hint(self, action):
        return self.keymap.hint(action)

    def _menu(self):
        m = FlatMenu(self.root)
        f = FlatMenu(m, tearoff=0)
        f.add_command(label="New session", command=self.new_session, accelerator=self._hint("new"))
        f.add_command(label="Open session…", command=self.open_session, accelerator=self._hint("open"))
        f.add_command(label="Save", command=self.save_session, accelerator=self._hint("save"))
        f.add_command(label="Save as…", command=lambda: self.save_session(True))
        f.add_separator()
        pm = FlatMenu(f, tearoff=0)
        pm.configure(postcommand=lambda: self._fill_presets(pm))
        f.add_cascade(label="Session presets", menu=pm)
        f.add_separator()
        f.add_command(label="Export mixdown (WAV, FLAC or MP3)…", command=self.export_mix,
                      accelerator=self._hint("export"))
        stems = FlatMenu(f, tearoff=0)
        for ext in audioexport.STEM_FORMATS:
            stems.add_command(label=audioexport.FORMATS[ext] + "…", command=lambda x=ext: self.export_stems(x))
        f.add_cascade(label="Export all tracks (stems)", menu=stems)
        f.add_separator()
        f.add_command(label="Quit", command=self.quit)
        m.add_cascade(label="File", menu=f)
        v = FlatMenu(m, tearoff=0)
        choice, reels = self._layout_choice()
        self.layout_var = tk.StringVar(value=choice)
        for value, label in (("classic", "Panels above the mixer"), ("left", "Panels on the left of the mixer"),
                             ("right", "Panels on the right of the mixer")):
            v.add_radiobutton(label=label, value=value, variable=self.layout_var,
                              command=lambda: self.set_layout(self.layout_var.get()))
        v.add_separator()
        self.reels_var = tk.BooleanVar(value=reels)
        v.add_checkbutton(label="Tape animation (reels)", variable=self.reels_var,
                          command=lambda: self.set_reels(self.reels_var.get()))
        self.perf_var = tk.BooleanVar(value=self.cfg.get("perf_meter", True))
        v.add_checkbutton(label="Performance meter (status bar)", variable=self.perf_var,
                          command=self.toggle_perf_meter)
        v.add_separator()
        acc = FlatMenu(v, tearoff=0)
        self.accent_var = tk.StringVar(value=C["amber"])
        for name, col in ACCENTS:
            acc.add_radiobutton(label=name, value=col, variable=self.accent_var,
                                command=lambda: self.set_accent(self.accent_var.get()))
        acc.add_separator()
        acc.add_command(label="Custom…", command=self.custom_accent)
        v.add_cascade(label="Accent colour", menu=acc)
        sz = FlatMenu(v, tearoff=0)
        self.size_var = tk.IntVar(value=self.ui_size)
        for pc in theme.UI_SIZES:
            sz.add_radiobutton(label=f"{pc}%" + (" (normal)" if pc == 100 else ""), value=pc,
                               variable=self.size_var, command=lambda: self.set_ui_size(self.size_var.get()))
        v.add_cascade(label="Interface size (text and controls)", menu=sz)
        v.add_separator()
        v.add_command(label="Tip: drag a panel by an empty spot to move it", state="disabled")
        m.add_cascade(label="View", menu=v)
        a = FlatMenu(m, tearoff=0)
        a.add_command(label="Audio settings…", command=self.audio_dialog)
        a.add_command(label="Measure latency (loopback)…", command=self.measure_dialog)
        a.add_command(label="Rescan VST3 plug-ins", command=self.start_plugin_scan)
        m.add_cascade(label="Audio", menu=a)
        o = FlatMenu(m, tearoff=0)
        self.pre_var = tk.BooleanVar(value=self.engine.pre_enabled)
        o.add_checkbutton(label="Pre-record inserts (2 per track, printed on the tape)", variable=self.pre_var,
                          command=lambda: self.set_pre(self.pre_var.get()))
        self.auto_var = tk.BooleanVar(value=self.engine.auto_bypass)
        o.add_checkbutton(label="Bypass plug-ins with no audio going through them", variable=self.auto_var,
                          command=self.toggle_auto_bypass)
        self.count_in_var = tk.BooleanVar(value=self.engine.count_in)
        o.add_checkbutton(label="Click during the pre-roll (count-in), even with the click off",
                          variable=self.count_in_var, command=self.toggle_count_in)
        self.ask_freeze_var = tk.BooleanVar(value=bool(self.cfg.get("ask_freeze", True)))
        o.add_checkbutton(label="Explain freezing before freezing a track", variable=self.ask_freeze_var,
                          command=self.toggle_ask_freeze)
        o.add_separator()
        o.add_command(label="Keyboard shortcuts…", command=self.shortcuts_dialog)
        m.add_cascade(label="Options", menu=o)
        h = FlatMenu(m, tearoff=0)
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
        # everything between the menu bar and the status bar; PanelLayout places the three
        # panels (each an outer frame with its content centred in it) and the mixer
        body = self.body = tk.Frame(self.root, bg=C["bg"])
        body.pack(fill="both", expand=True)

        # --- reels
        rp = tk.Frame(body, bg=C["panel"])
        rf = tk.Frame(rp, bg=C["panel"])
        rf.pack(expand=True)
        self.reels = Reels(rf)
        self.reels.pack(padx=6, pady=6)

        # --- tape character (packed before the transport so it never gets squeezed out)
        kp = tk.Frame(body, bg=C["panel"])
        kf = tk.Frame(kp, bg=C["panel"])
        kf.pack(expand=True)
        hdr = tk.Frame(kf, bg=C["panel"])
        hdr.pack(fill="x", padx=8, pady=(8, 2))
        tk.Label(hdr, text="TAPE CHARACTER", bg=C["panel"], fg=C["dim"], font=(FONT, 8, "bold")).pack(side="left")
        self.eng_map = {"Mix": "builtin", "Every track": "builtin_tracks"}
        self.eng_var = tk.StringVar()
        eng_cb = ttk.Combobox(hdr, textvariable=self.eng_var, width=12, state="readonly", style="N.TCombobox",
                              font=(FONT, 8), values=list(self.eng_map))
        eng_cb.pack(side="right")
        eng_cb.bind("<<ComboboxSelected>>", self._engine_changed)
        # BYPASS: in the panel's top-right corner when the panel is wider than its content,
        # otherwise at the end of the header row, after APPLIED ON
        self.tape_btn = Btn(kp, "BYPASS", self.toggle_tape_bypass, font=(FONT, 7, "bold"), padx=4)
        self._tape_btn_spot = None
        self._tape_hdr = (kp, kf, hdr, eng_cb)
        kp.bind("<Configure>", lambda e: self.root.after_idle(self._place_tape_btn), add="+")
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
        tp = tk.Frame(body, bg=C["panel"])
        tf = tk.Frame(tp, bg=C["panel"])
        tf.pack(fill="x", expand=True)
        head = tk.Frame(tf, bg=C["panel"])
        head.pack(fill="x", padx=12, pady=(10, 0))
        tk.Label(head, text="16", bg=C["panel"], fg=C["amber"], font=(FONT, 16, "bold")).pack(side="left")
        tk.Label(head, text="Nøni", bg=C["panel"], fg=C["text"], font=(FONT, 16, "bold")).pack(side="left")
        tk.Label(head, text="  tape multitrack", bg=C["panel"], fg=C["dim"], font=(FONT, 9)).pack(side="left", pady=(5, 0))
        self.state_lbl = tk.Label(head, text="STOP", bg=C["panel2"], fg=C["dim"], font=(FONT, 9, "bold"), padx=10, width=8)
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
        self.punch_btn = Btn(loc, "PUNCH A–B", self.toggle_punch, font=small, on_color=C["red"])
        self.punch_btn.pack(side="left", padx=2)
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
        tk.Label(loc2, text="PRE-ROLL", bg=C["panel"], fg=C["dim"], font=small).pack(side="left", padx=(12, 2))
        inv = {v: k for k, v in self.PREROLL_CHOICES.items()}
        self.preroll_var = tk.StringVar(value=inv[e.preroll_bars])
        pcb = ttk.Combobox(loc2, textvariable=self.preroll_var, values=list(self.PREROLL_CHOICES), width=6,
                           state="readonly", style="N.TCombobox", font=(FONT, 8))
        pcb.pack(side="left", padx=2)
        pcb.bind("<<ComboboxSelected>>", self._preroll_changed)

        # --- mixer
        mix = tk.Frame(body, bg=C["bg"])
        self.mix_frame = mix
        self.fader_len = 150
        mix.bind("<Configure>", self._on_mix_resize)
        # the strips sit in `inner`, placed at an explicit size set by _fit_mixer: width,
        # fader length and thickness change together, in one layout pass
        inner = tk.Frame(mix, bg=C["bg"])
        self.mix_inner = inner
        self._mix_fit = None       # (width, height) the strips were last laid out for
        self._mix_exact = False    # ...and whether to the pixel or in steps (while resizing)
        self._settle_job = None
        self._last_resize = 0.0
        self.strips = []
        for i in range(NUM_TRACKS):
            s = Strip(inner, self, i)
            s.grid(row=0, column=i, sticky="nsew", padx=1)
            inner.grid_columnconfigure(i, weight=1, uniform="strip")  # all strips share the width
            s.show_pre(e.pre_enabled)
            self.strips.append(s)
        inner.grid_rowconfigure(0, weight=1)
        ms = tk.Frame(inner, bg=C["panel"])
        inner.grid_columnconfigure(NUM_TRACKS, minsize=int(7 * theme.UI))  # gap before the master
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
        sb.pack(fill="x", side="bottom", before=body)
        self.perf = tk.Frame(sb, bg=C["black"])
        tk.Label(self.perf, text="CPU", bg=C["black"], fg=C["dim"], font=(FONT, 7, "bold")).pack(side="left", padx=(10, 4))
        self.perf_w, self.perf_h = int(110 * theme.UI), int(8 * theme.UI)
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
        self.layout = PanelLayout(body, dict(reels=rp, transport=tp, tape=kp), mix, self.cfg.get("layout"),
                                  self._layout_changed, self._mixer_min)

    # ---------------------------------------------------- panel layout
    def _mixer_min(self):
        """The mixer at its narrowest: every strip at the width its controls need."""
        strip = max(int(62 * theme.UI), self.strips[0].winfo_reqwidth())
        return (NUM_TRACKS + 1) * (strip + 2) + int(7 * theme.UI)

    def _layout_choice(self):
        s = self.layout.settings if hasattr(self, "layout") else layoutmod.clean_settings(self.cfg.get("layout"))
        return ("classic" if s["mode"] == "classic" else s["side"]), s["show_reels"]

    def set_layout(self, choice):
        """choice: "classic", or "left" / "right" for the panels in a column on that side.
        Done in one step: the faders are sized for the mixer's new height before the window
        is laid out again, and nothing is painted until everything is in place."""
        with winutil.no_redraw(int(self.root.wm_frame(), 16)):
            if choice == "classic":
                self.layout.set_mode("classic")
            else:
                self.layout.set_mode("column", choice)
            # the mixer frame gets its new size (cheap: the strips are placed, not packed)...
            self.root.update_idletasks()
            # ...then the strips are laid out once, for that size
            self._fit_mixer(force=True, paint=False)

    def set_reels(self, show):
        self.layout.set_reels(show)

    def _layout_changed(self, settings):
        self.cfg["layout"] = settings
        self.save_cfg()
        choice, reels = self._layout_choice()
        if hasattr(self, "layout_var"):
            self.layout_var.set(choice)
            self.reels_var.set(reels)
        self.root.after_idle(self._update_minsize)

    def _update_minsize(self):
        """The smallest window that still shows every control, for the current layout."""
        r, lay, g = self.root, self.layout, PanelLayout.GAP
        r.update_idletasks()
        strip_h = self.strips[0].winfo_reqheight() - self.fader_len + int(110 * theme.UI)
        vis = [lay.panels[n] for n in lay.visible()]
        if lay.settings["mode"] == "classic":
            w = max(lay.row.winfo_reqwidth(), self._mixer_min()) + 2 * g
            h = max(p.winfo_reqheight() for p in vis) + strip_h + g + 12
        else:
            w = lay.min_width() + self._mixer_min() + 3 * g
            h = max(sum(p.winfo_reqheight() for p in vis) + g * (len(vis) - 1), strip_h) + g + 6
        h += self.menu_bar.winfo_reqheight() + self.status.winfo_reqheight()
        r.minsize(min(w, r.winfo_screenwidth() - 40), min(h, r.winfo_screenheight() - 80))

    # ---------------------------------------------------- smooth resizing
    STRIP_MAX = 120  # widest a channel strip gets (x UI scale), so huge screens don't stretch it
    BIG_STEP = 200   # px: a size change at least this big (full screen <-> window) is shown in one go
    SETTLE = 150     # ms after the last size change: the exact fit
    STEP_W = 4       # while resizing, strip width moves in steps of this (x UI scale)...
    STEP_FADER = 24  # ...and fader length in steps of this (x UI scale)

    def _on_mix_resize(self, ev):
        """The mixer frame changed size. Laying the strips out is what costs (hundreds of
        native windows), so while the size keeps changing they follow it in small steps:
        in between, the mixer only moves to stay centred, which is cheap. Once the size has
        settled, everything fits exactly."""
        # the frame's size now, not the event's: events left over from an earlier size
        # (a layout switch goes through a few) must not start another layout pass
        mix = self.mix_frame
        if (mix.winfo_width(), mix.winfo_height()) == self._mix_fit and self._mix_exact:
            return
        self._last_resize = time.perf_counter()
        if self._fit_job is None:
            self._fit_job = self.root.after_idle(self._fit_mixer)
        if self._settle_job is not None:
            self.root.after_cancel(self._settle_job)
        self._settle_job = self.root.after(self.SETTLE, self._settle_mixer)

    def _settle_mixer(self):
        # quiet means SETTLE ms with no size change *and* no work on one: a slow step must
        # not pass for a pause, or the strips would be laid out twice per step
        left = self.SETTLE - 1000 * (time.perf_counter() - self._last_resize)
        if left > 5:
            self._settle_job = self.root.after(int(left), self._settle_mixer)
            return
        self._settle_job = None
        self._fit_mixer(exact=True)

    def _fit_mixer(self, force=False, paint=None, exact=None):
        """Lays the strips out for the mixer frame's current size: strip width, fader length
        and thickness together, so the strips are laid out once. exact: fill the size to the
        pixel (default: the first time and after a jump in size); otherwise widths and lengths move in steps.
        paint: pause painting and show the result in one go (default: only for a big jump
        in size, where that is cheaper than painting piece by piece)."""
        self._fit_job = None
        mix = self.mix_frame
        w, h = mix.winfo_width(), mix.winfo_height()
        if w <= 1 or h <= 1:
            return
        old = self._mix_fit
        jump = old is not None and max(abs(w - old[0]), abs(h - old[1])) >= self.BIG_STEP
        if exact is None:
            exact = old is None or force or jump  # a jump (full screen <-> window) is done once
        if not force and (w, h) == old and (self._mix_exact or not exact):
            return
        if paint is None:
            paint = jump
        with winutil.no_redraw(int(self.root.wm_frame(), 16)) if paint else contextlib.nullcontext():
            self._mix_fit, self._mix_exact = (w, h), exact
            # the strips share the width, up to STRIP_MAX each: past that, the mixer stays centred
            n, gap = NUM_TRACKS + 1, int(7 * theme.UI)
            room = min(w, n * (int(self.STRIP_MAX * theme.UI) + 2) + gap)
            strip_w = (room - gap) // n - 2
            new = self._fader_len_for(h)
            if not exact:
                strip_w -= strip_w % max(1, int(self.STEP_W * theme.UI))
                room = n * (strip_w + 2) + gap
                q = max(1, int(self.STEP_FADER * theme.UI))
                new = max(int(110 * theme.UI), new - new % q)
            pad = (w - room) // 2
            if hasattr(self, "layout"):
                self.layout.align_row(pad)
            self._fit_widths(strip_w)
            if force or new != self.fader_len:
                self._resize_faders(new)
            self.mix_inner.place(x=pad, y=0, width=room, height=h)
            self._align_master()
        self._last_resize = time.perf_counter()

    def _align_master(self):
        """Puts the master fader at the same height as the track faders."""
        try:
            self.root.update_idletasks()
            d = self.strips[0].fader.winfo_rooty() - self.m_fader.winfo_rooty()
            if d:
                self.m_spacer.configure(height=max(1, int(self.m_spacer.cget("height")) + d))
        except tk.TclError:
            pass

    def _fader_len_for(self, height):
        """Fader length that fills a mixer of this height."""
        fixed = self.strips[0].winfo_reqheight() - self.fader_len
        return int(max(110 * theme.UI, height - fixed - 8))

    def _resize_faders(self, new):
        self.fader_len = new
        for s in self.strips:
            s.fader.configure(length=new)
            s.meter.resize(new)
        self.m_fader.configure(length=new)
        for m in self.m_meters:
            m.resize(new)

    def _fit_widths(self, strip_w):
        """Wider strips get a slightly thicker fader and meter."""
        k = max(0.0, min(1.0, (strip_w / theme.UI - 62) / (self.STRIP_MAX - 62)))  # 0 = narrowest, 1 = widest
        fw, mw = int((16 + 8 * k) * theme.UI), int((8 + 4 * k) * theme.UI)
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
    def keymap(self):
        """The shortcuts: defaults with the user's own choices (saved in the config)."""
        km = getattr(self, "_keymap", None)
        if km is None:
            km = self._keymap = Keymap(self.cfg.get("shortcuts"))
        return km

    def _actions(self):
        return {"play": self.toggle_play, "record": self.record, "rtz": self.rtz,
                "rew": lambda: self.wind(-1), "ff": lambda: self.wind(1), "loop": self.toggle_loop,
                "punch": self.toggle_punch,
                "metro": self.toggle_metro, "tap": self.tap_tempo,
                "set_a": lambda: self.set_loc("a"), "set_b": lambda: self.set_loc("b"),
                "goto_a": lambda: self.goto_loc("a"), "goto_b": lambda: self.goto_loc("b"),
                "eco": self.toggle_eco, "mono": self.toggle_mono, "tape_bypass": self.toggle_tape_bypass, "undo": self.undo,
                "new": self.new_session, "open": self.open_session, "save": self.save_session,
                "export": self.export_mix}

    def _keys(self):
        """One handler for every key press: the key is named exactly as the shortcuts dialog
        records it, then looked up."""
        if not getattr(self, "_keys_bound", False):
            self.root.bind("<KeyPress>", self._on_key)
            self.root.bind_all("<Button-1>", self._unfocus, add="+")
            self._keys_bound = True

    def _on_key(self, ev):
        k = key_from_event(ev)
        if k is None:
            return None
        action, k = self.keymap.action_for(k)
        if action is None:
            return None
        # plain keys don't fire while typing in a text field; Ctrl/Alt ones always do
        if not ("Control-" in k or "Alt-" in k) and isinstance(ev.widget, (str, tk.Entry, tk.Spinbox)):
            return None
        fn = self._actions().get(action)
        if fn is not None:
            fn()
        return "break"

    def shortcuts_changed(self):
        self.cfg["shortcuts"] = self.keymap.to_config()
        self.save_cfg()
        self._menu()  # menu accelerators

    def shortcuts_dialog(self):
        dialogs.shortcuts_dialog(self)

    # ---------------------------------------------------- performance meter
    def toggle_perf_meter(self):
        on = self.perf_var.get()
        self.cfg["perf_meter"] = on
        self.save_cfg()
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
        if e.punch and e.take is None and not e.recording and e.punch_range() is None:
            self.flash_status("Auto punch needs A before B: recording without it.")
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

    def toggle_punch(self):
        e = self.engine
        e.punch = not e.punch
        e.dirty = True
        if not e.punch:
            self.flash_status("Auto punch off.")
        elif e.loc_b > e.loc_a:
            self.flash_status("Auto punch: ● records only from A to B, after the pre-roll. "
                              "With LOOP A–B on, it records a new pass each time round (Undo takes back the last).")
        else:
            self.flash_status("Auto punch on: set A before B (SET A, SET B) to choose what gets recorded.")

    def _preroll_changed(self, _e=None):
        self.engine.preroll_bars = self.PREROLL_CHOICES[self.preroll_var.get()]
        self.cfg["preroll_bars"] = self.engine.preroll_bars
        self.save_cfg()
        self.root.focus_set()

    def toggle_ask_freeze(self):
        self.cfg["ask_freeze"] = bool(self.ask_freeze_var.get())
        self.save_cfg()

    def toggle_count_in(self):
        self.engine.count_in = bool(self.count_in_var.get())
        self.cfg["count_in"] = self.engine.count_in
        self.save_cfg()

    def toggle_metro(self):
        self.engine.metro = not self.engine.metro

    def _place_tape_btn(self):
        kp, kf, hdr, eng_cb = self._tape_hdr
        b, gap = self._tape_btn_spot, int(6 * theme.UI)
        bw = self.tape_btn.winfo_reqwidth() + gap
        content = kf.winfo_reqwidth() - (bw if b == "header" else 0)
        # the content is centred: the room on its right is half of what the panel has spare
        spot = "corner" if (kp.winfo_width() - content) / 2 >= bw + gap else "header"
        if spot == b:
            return
        self._tape_btn_spot = spot
        self.tape_btn.pack_forget()
        self.tape_btn.place_forget()
        if spot == "corner":
            self.tape_btn.place(in_=kp, relx=1.0, x=-gap, y=gap, anchor="ne")
        else:
            self.tape_btn.pack(in_=hdr, side="right", before=eng_cb, padx=(gap, 0))
        self.tape_btn.lift()

    def toggle_tape_bypass(self):
        e = self.engine
        e.tape_bypass = not e.tape_bypass
        e.dirty = True
        self.flash_status("Tape character bypassed: clean sound, also in the mixdown export (varispeed stays)."
                          if e.tape_bypass else "Tape character on.")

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
        self.save_cfg()
        e.dirty = True
        self.root.focus_set()
        if not e.metro or e.state != "play":  # let you hear it
            self._preview_click()

    def _metro_vol(self, v):
        self.engine.metro_db = v
        self.cfg["metro_db"] = v
        self.engine.dirty = True
        self.save_cfg()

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
        m = FlatMenu(self.root, tearoff=0)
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
        ftr = self.engine.frozen_track(slots)
        if ftr is not None:
            m.add_command(label=f"Track {ftr.idx + 1} is frozen: its inserts are printed", state="disabled")
            m.add_command(label="Unfreeze track (original audio and inserts back)",
                          command=lambda: self.unfreeze_track(ftr.idx))
            m.add_separator()
            if s is not None:
                m.add_command(label="Copy", command=lambda: self.copy_fx(btn))
            self.chain_menu_items(m, slots, btn.chain, btn.owner.replace(" pre-record", ""))
            m.tk_popup(ev.x_root, ev.y_root)
            return
        add = FlatMenu(m, tearoff=0)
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
        locked = self.engine.frozen_track(slots) is not None
        m.add_command(label=label, state="normal" if clip is not None and not locked else "disabled",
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

        if self._frozen_refusal(slots):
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
        m = FlatMenu(self.root, tearoff=0)
        self.chain_menu_items(m, self.engine.master_fx, "fx", "Master")
        m.tk_popup(e.x_root, e.y_root)

    def _refresh_slots(self):
        for btns in [s.fx_buttons + s.pre_buttons for s in self.strips] + [self.master_fx_buttons]:
            for bt in btns:
                bt._shown = ("stale",)
                bt.refresh()

    def _frozen_refusal(self, what):
        """True (and says why) when what (an insert chain or an insert) is on a frozen track."""
        tr = self.engine.frozen_track(what)
        if tr is None:
            return False
        self.flash_status(f"Track {tr.idx + 1} is frozen: unfreeze it to change its inserts (right-click its number).")
        return True

    def _place_fx(self, btn, slot):
        slots = btn.get_slots()
        if self._frozen_refusal(slots):
            return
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
        if self._frozen_refusal(s):
            return
        s.bypass = not s.bypass
        s.error = None
        self.engine.dirty = True

    def move_fx(self, slots, i, d):
        if self._frozen_refusal(slots):
            return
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
        if self._frozen_refusal(b) or (a is not b and b[j] is not None and self._frozen_refusal(a)) \
                or (a is b and self._frozen_refusal(a)):
            return
        if a is not b and b[j] is None:
            self.copy_fx(src, quiet=True)
            self.paste_fx(tgt)
            return
        with self.engine.lock:
            a[i], b[j] = b[j], a[i]
        self.engine.dirty = True
        self._refresh_slots()

    def remove_fx(self, slots, i):
        if self._frozen_refusal(slots):
            return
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
        self.save_cfg()
        for s in self.strips:
            s.show_pre(e.pre_enabled)
        self.root.update_idletasks()
        self._fit_mixer(force=True, paint=True)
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
        self.save_cfg()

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
        self.save_cfg()

    def load_vst3_into(self, btn, path):
        if self._loading is not None:
            self.flash_status("Another plug-in is still loading…")
            return
        if not self.trust.trusted(path):  # picked by the user: trusted from now on
            self.trust.approve([path])
            self.cfg["trusted_plugins"] = self.trust.to_config()
            self.save_cfg()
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
        if s is None or self._frozen_refusal(s):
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
        dialogs.fx_window(self, btn.owner, s)

    def set_fx_param(self, s, i, v):
        s.set_value(i, v)
        self.engine.dirty = True

    # ------------------------------------------------------------ tracks/files
    def import_wav(self, k):
        if self.engine.tracks[k].frozen is not None:
            self.flash_status(f"Track {k + 1} is frozen: unfreeze it first.")
            return
        p = filedialog.askopenfilename(title="Import WAV", filetypes=[("WAV files", "*.wav"), ("All", "*.*")])
        if not p:
            return
        try:
            self.engine.import_wav(k, p, self.engine.pos / self.engine.sr)
            self.flash_status(f"Imported {os.path.basename(p)} on track {k + 1}.")
        except Exception as ex:
            messagebox.showerror(APP, f"Import failed:\n{ex}")

    def _ask_export_path(self, title, name):
        """Save dialog for an export: WAV, FLAC or MP3, the last format used first."""
        last = self.cfg.get("export_format", ".wav")
        last = last if last in audioexport.FORMATS else ".wav"
        chosen = tk.StringVar(self.root)
        p = filedialog.asksaveasfilename(title=title, defaultextension=last, initialfile=name + last,
                                         filetypes=audioexport.filetypes(last), typevariable=chosen)
        if not p:
            return None
        by_name = {label: ext for ext, label in audioexport.FORMATS.items()}
        p = audioexport.with_extension(p, by_name.get(chosen.get(), last))
        self.cfg["export_format"] = audioexport.extension(p)
        self.save_cfg()
        return p

    def export_track(self, k):
        tr = self.engine.tracks[k]
        if tr.tape.length == 0:
            messagebox.showinfo(APP, "The track is empty.")
            return
        p = self._ask_export_path("Export track", f"{k + 1:02d} {tr.name}")
        if p:
            try:
                audioexport.write(p, tr.tape.to_array(), self.engine.sr)
            except Exception as ex:
                messagebox.showerror(APP, f"Export failed:\n{ex}")
                return
            self.flash_status(f"Track exported: {p}")

    def freeze_track(self, k):
        """Freezes a track: its inserts printed, the original kept (see Engine.freeze_track)."""
        e = self.engine
        tr = e.tracks[k]
        if tr.frozen is not None:
            return
        if tr.tape.length == 0:
            messagebox.showinfo(APP, "The track is empty.")
            return
        if not e.fx_active(tr.fx):
            messagebox.showinfo(APP, f"Track {k + 1} has no active inserts to print.")
            return
        if self.cfg.get("ask_freeze", True):
            names = ", ".join(s.name for s in tr.fx if s is not None and s.active)
            ok, dont_ask = dialogs.confirm_dialog(
                self, f"Freeze track {k + 1}?\n\nIts inserts ({names}) are printed onto it, effect tails "
                      "included, and switched off, so they use no CPU. The pan is printed too; the fader and "
                      "the tape character still apply.\n\nWhile it is frozen its inserts cannot be changed and "
                      "it cannot record. Unfreeze (right-click its number) brings back the original audio and "
                      "inserts at any time, also after saving.", "Freeze")
            if not ok:
                return
            if dont_ask:
                self.ask_freeze_var.set(False)
                self.toggle_ask_freeze()
        for s in tr.fx:                       # its effect windows: nothing to edit while frozen
            self._close_fx_window(s)

        def done(ok, err):
            self.strips[k].pan.set(tr.pan)
            self._refresh_slots()
            if err:
                messagebox.showerror(APP, f"Freeze failed:\n{err}")
            elif ok:
                self.flash_status(f"Track {k + 1} frozen: its inserts are printed and switched off.")

        dialogs.progress_window(self, "Freezing…", f"Printing the inserts of {tr.name}…",
                                lambda progress, cancel: e.freeze_track(k, progress, cancel), done)

    def unfreeze_track(self, k):
        if self.engine.recording:
            self.flash_status("Stop recording first.")
            return
        if self.engine.unfreeze_track(k):
            self.strips[k].pan.set(self.engine.tracks[k].pan)
            self._refresh_slots()
            self.flash_status(f"Track {k + 1} unfrozen: original audio and inserts are back.")

    def clear_track(self, k):
        extra = "\n(It is frozen: its audio from before freezing goes too.)" if self.engine.tracks[k].frozen else ""
        if messagebox.askyesno(APP, f"Erase all audio on track {k + 1}?\nThis cannot be undone.{extra}"):
            self.engine.clear_track(k)

    def export_stems(self, ext=".wav"):
        """One file per recorded track, raw audio (WAV or FLAC: MP3 would shift them)."""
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
                try:
                    audioexport.write(os.path.join(d, f"{tr.idx + 1:02d} {safe}{ext}"), tr.tape.to_array(), e.sr)
                except Exception as ex:
                    messagebox.showerror(APP, f"Export failed ({tr.name}):\n{ex}")
                    return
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
        p = self._ask_export_path("Export mixdown", "mixdown")
        if not p:
            return
        dialogs.export_mix_window(self, start, end, p)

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

    AUTOSAVE_AUDIO = 5      # s between autosaves when a track's audio changed (after a take...)
    AUTOSAVE_SETTINGS = 60  # s between autosaves when only settings changed

    def _autosave_service(self):
        """Keeps a recovery copy of a session with unsaved changes (see autosave.py)."""
        e, a = self.engine, self.autosave
        now = time.monotonic()
        if now < self._autosave_next:
            return
        self._autosave_next = now + 1.0
        if a.error and a.error != self._autosave_warned:
            self._autosave_warned = a.error
            self.flash_status(f"Autosave failed: {a.error}")
        if not e.dirty or e.recording or e.rendering or a.busy():
            return
        since = now - a.last
        if (a.audio_changed(e) and since >= self.AUTOSAVE_AUDIO) or since >= self.AUTOSAVE_SETTINGS:
            a.save(e, self.session_path)

    def _startup_session(self):
        """After a crash, offers the autosaved copy; after a restart, reopens its session."""
        p = _start_session_arg()
        if p is not None and self.autosave.found() is None:
            self.open_session_file(p)
        else:
            self._offer_recovery()

    def _offer_recovery(self):
        """After a crash: the autosaved copy of the session that was open, if any."""
        a = self.autosave
        doc = a.found()
        if doc is None:
            return
        origin = doc.get("origin") if isinstance(doc.get("origin"), str) else None
        what = f"the session \"{os.path.splitext(os.path.basename(origin))[0]}\"" if origin else "an unsaved session"
        when = doc.get("saved_at")
        when = time.strftime(" (autosaved %d/%m at %H:%M)", time.localtime(when)) if isinstance(when, (int, float)) else ""
        if not messagebox.askyesno(APP, f"16Nøni was closed without saving {what}{when}.\n\n"
                                        "Recover it?\n\nNo: the copy is put aside in "
                                        f"{a.folder}_declined (until the next time you decline)."):
            a.discard()
            return
        try:
            loader, iloader = self._plugin_loaders(a.doc_path)
            warns = self.engine.load_session(a.doc_path, loader, iloader)
        except Exception as ex:
            messagebox.showerror(APP, f"Could not recover the session:\n{ex}\n\nThe copy is still in {a.folder}.")
            return
        self.session_path = origin if origin and os.path.isdir(os.path.dirname(origin)) else None
        self.refresh_controls()
        if not self.engine.pre_enabled and any(s for tr in self.engine.tracks for s in tr.pre):
            self.set_pre(True)
        self.engine.dirty = True  # recovered, not saved (after refresh_controls, which clears it)
        self.flash_status("Session recovered. Save it to keep it" +
                          (f" (Save writes it to {self.session_path})." if self.session_path else "."))
        if warns:
            messagebox.showwarning(APP, "Some items could not be loaded:\n" + "\n".join(warns))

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
        self.autosave.clear()
        self._apply_metro_defaults()
        self.session_path = None
        self.refresh_controls()

    def open_session(self):
        if not self._confirm_discard():
            return
        p = filedialog.askopenfilename(title="Open session",
                                       filetypes=[("16Nøni session", f"*{SESSION_EXT}"), ("All", "*.*")])
        if p:
            self.open_session_file(p)

    def open_session_file(self, p):
        self._close_all_editors()
        self.root.configure(cursor="watch")
        self.root.update_idletasks()
        try:
            loader, iloader = self._plugin_loaders(p)
            warns = self.engine.load_session(p, loader, iloader)
        except Exception as ex:
            messagebox.showerror(APP, f"Could not open the session:\n{ex}")
            return
        finally:
            self.root.configure(cursor="")
        self.autosave.clear()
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

    def _plugin_loaders(self, path):
        """Plug-in loaders for a session or preset file. A plug-in is a program: one outside
        the VST3 folders (a file from someone else could name any DLL) loads only after a yes."""
        try:
            unknown = self.trust.untrusted(session.plugin_paths(session.read_doc(path)))
        except Exception:
            unknown = []  # an unreadable file fails properly when it is loaded
        if unknown:
            shown = "\n".join("  " + p for p in unknown[:8]) + ("\n  …" if len(unknown) > 8 else "")
            if messagebox.askyesno(APP, "This file loads plug-ins from outside the VST3 folders:\n\n" + shown +
                                   "\n\nA plug-in is a program that runs on your computer: load these only "
                                   "if you trust where the file comes from.\n\nLoad them?",
                                   icon="warning", default="no"):
                self.trust.approve(unknown)
                self.cfg["trusted_plugins"] = self.trust.to_config()
                self.save_cfg()

        def on_main(fn):
            return lambda p, s=None: self.mt.call(lambda: fn(p, s))
        return (plugintrust.guarded(on_main(fx.load_vst3), self.trust),
                plugintrust.guarded(on_main(fx.load_instrument), self.trust))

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
        was_frozen = any(tr.frozen is not None for tr in self.engine.tracks)
        self._close_all_editors()
        self.root.configure(cursor="watch")
        self.root.update_idletasks()
        try:
            loader, iloader = self._plugin_loaders(p)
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
        self.flash_status(f"Preset “{name}” applied." + (" Frozen tracks have their original audio back." if was_frozen else ""))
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
        self.autosave.clear()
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
        dialogs.audio_dialog(self)

    def measure_dialog(self):
        dialogs.measure_dialog(self)

    def help(self):
        dialogs.help_window(self)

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
            b = math.floor(pos_s / (60.0 / e.bpm))  # the pre-roll can start before the tape: bar 0, -1
            put(self.bar_lbl, text=f"Bar {b // 4 + 1}.{b % 4 + 1}")
            put(self.speed_lbl, text=f"Speed {e.speed * 100:.1f}%")
            blink = (time.monotonic() % 0.8) < 0.45
            playing = e.state == "play"
            if self.layout.show_reels:  # hidden: nothing to draw (saves CPU)
                self.reels.draw(pos_s, max(15 * 60, e.content_seconds() * 1.25), e.recording, playing)
            for s in self.strips:
                s.tick(blink)
            for b_ in self.master_fx_buttons:
                b_.refresh()
            for i, mm in enumerate(self.m_meters):
                pk, e.master_peak[i] = e.master_peak[i], 0.0
                mm.set(pk)
            self.b_play.set_on(playing)
            waiting = e.take is not None and not e.recording   # pre-roll, or auto punch before A
            self.b_rec.set_on((e.recording and blink) or waiting)
            self.b_rew.set_on(e.state == "rew")
            self.b_ff.set_on(e.state == "ff")
            self.loop_btn.set_on(e.loop)
            self.punch_btn.set_on(e.punch)
            self.click_btn.set_on(e.metro)
            self.mono_btn.set_on(e.mono)
            self.tape_btn.set_on(e.tape_bypass)
            self.b_eco.set_on(e.eco)
            self._eco_service()
            self._desktop_service()
            put(self.a_btn, text=f"A {fmt_time(e.loc_a)}")
            put(self.b_btn, text=f"B {fmt_time(e.loc_b)}")
            if e.recording:
                put(self.state_lbl, text="● ECO" if e.eco else "● REC", bg=C["red"], fg=C["black"])
            elif waiting and playing:
                put(self.state_lbl, text="◌ PUNCH" if e.take[1] is not None else "◌ PRE",
                    bg=C["amber"], fg=C["black"])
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
            self._autosave_service()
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

    def set_ui_size(self, pc):
        """Remembers the interface size; it takes a restart (every widget is sized at start-up)."""
        if pc == self.ui_size:
            return
        self.cfg["ui_size"] = pc
        self.save_cfg()
        ok, _ = dialogs.confirm_dialog(
            self, f"Interface size {pc}%: 16Nøni has to restart to apply it.\n\n"
                  "Restart now? The open session is reopened (you are asked to save it first "
                  "if it has unsaved changes).", "Restart now", dont_ask_label=None, cancel_label="Later")
        if ok:
            self.restart()
        else:
            self.flash_status(f"Interface size {pc}%: it applies the next time you open 16Nøni.")

    def restart(self):
        """Closes 16Nøni (asking to save, as when quitting) and opens it again on the same session."""
        if self.quit():
            RESTART["on"], RESTART["session"] = True, self.session_path

    def quit(self):
        """Closes the app; False if the user chose to stay (unsaved changes, Cancel)."""
        if not self._confirm_discard():
            return False
        self.autosave.clear()  # saved, or left unsaved on purpose: nothing to recover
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
        return True


RESTART = {"on": False, "session": None}   # set by App.restart, acted on when the app has closed


def _relaunch(session):
    """Starts 16Nøni again (the exe, or Python on this script), on session if there is one."""
    import subprocess
    cmd = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.abspath(__file__)]
    if session and os.path.isfile(session):
        cmd += ["--open", session]
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(cmd, close_fds=True, creationflags=flags)


def _start_session_arg():
    """The session given as --open <path> on the command line (a restart), if any."""
    a = sys.argv
    if "--open" in a and a.index("--open") + 1 < len(a):
        p = a[a.index("--open") + 1]
        if p.lower().endswith(SESSION_EXT) and os.path.isfile(p):
            return p
    return None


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
            app = App(root, mt)
            # resizing the window: no full repaint of every child window at each step
            winutil.fast_resize(int(root.wm_frame(), 16), app.body.winfo_id())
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
    if RESTART["on"]:
        try:
            _relaunch(RESTART["session"])
        except Exception:
            _crash_log(traceback.format_exc())
    os._exit(0)


if __name__ == "__main__":
    main()
