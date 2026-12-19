"""Dialog windows: keyboard shortcuts, audio settings, latency measurement, built-in effect
knobs, mixdown progress and the help text. Each takes the App it belongs to."""
import math
import threading
import tkinter as tk
from tkinter import messagebox, ttk

import audioexport
import desktop
import midi
import theme
from engine import sd
from labels import APP, VERSION
from shortcuts import SHORTCUTS, Keymap, key_from_event, key_label
from theme import C, FONT
from widgets import Btn, Knob


def shortcuts_dialog(app):
    if getattr(app, "_sc_win", None) is not None and app._sc_win.winfo_exists():
        app._sc_win.lift()
        return
    win = app._sc_win = tk.Toplevel(app.root, bg=C["panel"])
    win.title("Keyboard shortcuts")
    win.transient(app.root)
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
            keys = app.keymap.get(a)
            b.configure(text=key_label(keys[c]) if c < len(keys) else "—")

    def start(a, c):
        paint()
        capturing[0] = (a, c)
        btns[(a, c)].configure(text="press a key…")
        note.configure(text="")
        win.focus_force()

    def clear(a, c):
        if app.keymap.clear(a, c):
            app.shortcuts_changed()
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
        taken = app.keymap.assign(a, c, k)
        if taken:
            note.configure(text=f"{key_label(k)} was on “{Keymap.LABELS[taken]}”: moved here.")
        app.shortcuts_changed()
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
        app.keymap.reset()
        app.shortcuts_changed()
        note.configure(text="Default shortcuts restored.")
        paint()

    Btn(bf, "Reset to defaults", reset).pack(side="left", padx=4)
    Btn(bf, "Close", win.destroy).pack(side="left", padx=4)
    win.bind("<KeyPress>", on_key)
    paint()
    win.focus_force()


def fx_window(app, owner, s):
    """The knobs of a built-in effect (one window per effect)."""
    win = app.fx_windows.get(id(s))
    if win is not None and win.winfo_exists():
        win.lift()
        return
    win = tk.Toplevel(app.root, bg=C["panel"])
    win.title(f"{owner} – {s.name}")
    win.transient(app.root)
    win.resizable(False, False)
    app.fx_windows[id(s)] = win
    win.protocol("WM_DELETE_WINDOW", lambda: (app.fx_windows.pop(id(s), None), win.destroy()))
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
                     command=lambda u, i=i, f=from_u: app.set_fx_param(s, i, f(u)))
        else:
            k = Knob(grid, p.label, p.lo, p.hi, v, p.default, fmt=p.fmt, bipolar=p.lo < 0 < p.hi,
                     command=lambda x, i=i: app.set_fx_param(s, i, x))
        k.grid(row=i // 4, column=i % 4, padx=4, pady=4)
    bf = tk.Frame(win, bg=C["panel"])
    bf.pack(pady=10)
    byp = Btn(bf, "BYPASS", lambda: (app.toggle_bypass(s), byp.set_on(s.bypass)), on_color=C["amber"])
    byp.set_on(s.bypass)
    byp.pack(side="left", padx=4)
    Btn(bf, "Close", lambda: (app.fx_windows.pop(id(s), None), win.destroy())).pack(side="left", padx=4)


def confirm_dialog(app, text, ok_label, dont_ask_label="Don't show this again"):
    """A question with OK / Cancel and a "don't show this again" box. Returns
    (ok, dont_ask); dont_ask is only True when the box was ticked and OK pressed."""
    win = tk.Toplevel(app.root, bg=C["panel"])
    win.title(APP)
    win.transient(app.root)
    win.resizable(False, False)
    res = {"ok": False}
    tk.Label(win, text=text, bg=C["panel"], fg=C["text"], justify="left", font=(FONT, 9),
             wraplength=int(420 * theme.UI)).pack(padx=18, pady=(16, 10), anchor="w")
    dont = tk.BooleanVar(value=False)
    tk.Checkbutton(win, text=dont_ask_label, variable=dont, bg=C["panel"], fg=C["text"], selectcolor=C["black"],
                   activebackground=C["panel"], activeforeground=C["text"], font=(FONT, 9)).pack(padx=14, anchor="w")
    bf = tk.Frame(win, bg=C["panel"])
    bf.pack(padx=18, pady=(12, 14), anchor="e")

    def close(ok):
        res["ok"] = ok
        win.destroy()
    Btn(bf, ok_label, lambda: close(True)).pack(side="left", padx=(0, 6))
    Btn(bf, "Cancel", lambda: close(False)).pack(side="left")
    win.bind("<Return>", lambda e: close(True))
    win.bind("<Escape>", lambda e: close(False))
    win.protocol("WM_DELETE_WINDOW", lambda: close(False))
    win.update_idletasks()
    x = app.root.winfo_rootx() + (app.root.winfo_width() - win.winfo_width()) // 2
    y = app.root.winfo_rooty() + (app.root.winfo_height() - win.winfo_height()) // 3
    win.geometry(f"+{max(0, x)}+{max(0, y)}")
    win.grab_set()
    win.focus_set()
    app.root.wait_window(win)
    return res["ok"], res["ok"] and bool(dont.get())


def progress_window(app, title, text, job, done):
    """Runs job(progress, cancel) on a worker thread behind a progress bar (closing the
    window cancels it), then done(result, error) back on the UI thread."""
    app.mt.close_editor()
    win = tk.Toplevel(app.root, bg=C["panel"])
    win.title(title)
    win.transient(app.root)
    win.resizable(False, False)
    tk.Label(win, text=text, bg=C["panel"], fg=C["text"]).pack(padx=20, pady=(16, 6))
    bar = ttk.Progressbar(win, length=int(320 * theme.UI), maximum=1.0, style="N.Horizontal.TProgressbar")
    bar.pack(padx=20, pady=(0, 16))
    st = {"p": 0.0, "done": False, "err": None, "cancel": False, "result": None}
    win.protocol("WM_DELETE_WINDOW", lambda: st.update(cancel=True))

    def work():
        try:
            st["result"] = job(lambda f: st.update(p=f), lambda: st["cancel"])
        except Exception as ex:
            st["err"] = ex
        st["done"] = True

    threading.Thread(target=work, daemon=True).start()

    def poll():
        bar["value"] = st["p"]
        if st["done"]:
            win.destroy()
            done(None if st["cancel"] else st["result"], st["err"])
        else:
            app.root.after(80, poll)

    poll()


def export_mix_window(app, start, end, p):
    """Renders the mixdown behind a progress bar, then writes it to p."""
    e = app.engine

    def job(progress, cancel):
        out = e.render_mix(start, end, progress=progress, cancel=cancel)
        if out is not None:
            audioexport.write(p, out, e.sr)   # WAV, FLAC or MP3, by its extension
        return out is not None

    def done(ok, err):
        if err:
            messagebox.showerror(APP, f"Export failed:\n{err}")
        elif ok:
            app.flash_status(f"Mixdown exported: {p}")

    progress_window(app, "Exporting…", "Bouncing the mix (with tape character and inserts)…", job, done)


def audio_dialog(app):
    if sd is None:
        messagebox.showerror(APP, "The sounddevice module is not available.")
        return
    e = app.engine
    win = tk.Toplevel(app.root, bg=C["panel"])
    win.title("Audio settings")
    win.transient(app.root)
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
    blk = app.cfg.get("block", 512)
    bl_var = tk.StringVar(value="Auto" if not blk else str(blk))
    ttk.Combobox(win, textvariable=bl_var, values=["Auto", "64", "128", "256", "512", "1024", "2048"],
                 width=10).grid(row=4, column=1, **pad)
    lab(5, "Extra latency compensation (ms)")
    lat_var = tk.StringVar(value=f"{e.lat_extra_ms:g}")
    tk.Entry(win, textvariable=lat_var, width=10).grid(row=5, column=1, **pad)
    excl_var = tk.BooleanVar(value=bool(app.cfg.get("exclusive", False)))
    excl_cb = tk.Checkbutton(win, text="WASAPI exclusive mode (lower latency, other apps go silent)",
                             variable=excl_var, bg=C["panel"], fg=C["text"], selectcolor=C["black"],
                             activebackground=C["panel"], activeforeground=C["text"])
    excl_cb.grid(row=6, column=0, columnspan=2, padx=10, pady=2, sticky="w")
    lab(7, "MIDI input (keyboard)")
    midi_names = midi.list_inputs()
    midi_opts = ["All MIDI inputs", "(none)"] + midi_names
    cur_midi = app.cfg.get("midi_in", "all")
    midi_var = tk.StringVar(value={"all": "All MIDI inputs", "none": "(none)"}.get(cur_midi, cur_midi))
    ttk.Combobox(win, textvariable=midi_var, values=midi_opts, state="readonly", width=44).grid(row=7, column=1, **pad)
    lab(8, "Desktop audio from")
    desk_srcs = desktop.list_sources()
    default_lbl = f"Windows default output ({desktop.default_name()})" if desktop.available() else "(not available)"
    desk_map = {default_lbl: None}
    desk_map.update({name: did for did, name in desk_srcs})
    cur_desk = app.cfg.get("desktop_src")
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
    cur_out = app.cfg.get("out_dev", sd.default.device[1])
    try:
        api_var.set(api_names[devs[cur_out]["hostapi"]])
    except Exception:
        api_var.set(api_names[0])
    fill()
    for k, v in in_map.items():
        if v == app.cfg.get("in_dev", -99):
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
            app.open_stream(in_dev, out_dev, sr, block, excl)
        except Exception as ex:
            messagebox.showerror(APP, f"The device does not accept these settings:\n{ex}", parent=win)
            return
        mv = midi_var.get()
        new_midi = {"All MIDI inputs": "all", "(none)": "none"}.get(mv, mv)
        app.cfg.update(in_dev=in_dev, out_dev=out_dev, sr=sr, block=block, lat_extra_ms=e.lat_extra_ms,
                        exclusive=excl, midi_in=new_midi, desktop_src=desk_map.get(desk_var.get()))
        if e.desktop is not None:  # reopen on the newly chosen device
            d, e.desktop = e.desktop, None
            d.close()
        app.save_cfg()
        app.start_midi()
        app.inputs_changed()
        win.destroy()
        if old_sr != sr and e.content_seconds() > 0:
            messagebox.showinfo(APP, "The sample rate changed: audio already on tape will now play\n"
                                     "faster or slower (like varispeed).")

    bf = tk.Frame(win, bg=C["panel"])
    bf.grid(row=10, column=0, columnspan=2, pady=10)
    Btn(bf, "Apply", apply).pack(side="left", padx=5)
    Btn(bf, "Cancel", win.destroy).pack(side="left", padx=5)


def measure_dialog(app):
    e = app.engine
    if e.stream is None or e.nin == 0:
        messagebox.showwarning(APP, "Measuring needs an active input and output (Audio → Audio settings).")
        return
    win = tk.Toplevel(app.root, bg=C["panel"])
    win.title("Measure latency")
    win.transient(app.root)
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
        app.cfg.setdefault("measured", {})[e.stream_key] = samples
        app.save_cfg()
        res.configure(fg=C["green"], text=(
            f"Round trip: {samples} samples = {samples / e.sr * 1000:.2f} ms "
            f"(driver reported {e.lat_auto / e.sr * 1000:.2f} ms)\n"
            "Saved for this device setup and used for every recording from now on."))

    def reset():
        e.lat_measured = None
        app.cfg.get("measured", {}).pop(e.stream_key, None)
        app.save_cfg()
        res.configure(fg=C["amber"], text=f"Using the driver's figure: {e.lat_auto / e.sr * 1000:.2f} ms")

    Btn(bf, "Start", start).pack(side="left", padx=4)
    Btn(bf, "Use driver value", reset).pack(side="left", padx=4)
    Btn(bf, "Close", win.destroy).pack(side="left", padx=4)


def help_text(keymap):
    """The Help → Controls and shortcuts text, with the user's own keys."""
    keys = "".join(f"  {' / '.join(key_label(k) for k in keymap.get(a))}  {lab}\n"
                   for a, lab, _d in SHORTCUTS if keymap.get(a))
    return (
        f"{APP} {VERSION}, free software under the GNU GPL v3.\n\n"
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
        "Right-click a channel number to import, export or erase the track.")
