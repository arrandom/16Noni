"""Reusable flat widgets: button, knob, level meter, fader and the tape reels.
Colours and fonts come from theme (theme.UI is the screen scale, set at start-up)."""
import math
import time
import tkinter as tk

import theme
from theme import C, FONT, mix


class FlatMenu(tk.Menu):
    """A menu whose unavailable entries are only dimmer than the others. Windows draws the
    text of a disabled menu entry embossed, like a raised button, unlike every other entry:
    here such an entry stays enabled but dim, does nothing and does not light up under the
    mouse."""

    def add(self, itemType, cnf={}, **kw):
        opts = dict(cnf or {}, **kw)
        if itemType == "command" and opts.get("state") == "disabled":
            opts.update(state="normal", command=lambda: None, foreground=C["dim"],
                        activeforeground=C["dim"], activebackground=self.cget("background"))
        super().add(itemType, opts)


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
        bg = mix("#ffffff", base, lift) if lift else base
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
        self.size = size = int(size * theme.UI)
        self.w = w = int(max(size + 18 * theme.UI, (70 if label and len(label) > 4 else 0) * theme.UI))
        super().__init__(master, width=w, height=size + int((30 if label else 16) * theme.UI), bg=bg or C["panel"],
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
        dv = (self._y0 - e.y) / (160.0 * theme.UI) * (self.vmax - self.vmin) * fine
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
        cx, cy, r = self.w / 2, s / 2 + 3 * theme.UI, s / 2 - 3 * theme.UI
        lw = max(2, int(2.5 * theme.UI))
        self.create_arc(cx - r, cy - r, cx + r, cy + r, start=-45, extent=270, style="arc",
                        outline=C["line"], width=lw)
        f = self._frac()
        if self.bipolar:
            self.create_arc(cx - r, cy - r, cx + r, cy + r, start=90, extent=-(f - 0.5) * 270,
                            style="arc", outline=C["amber"], width=lw)
        else:
            self.create_arc(cx - r, cy - r, cx + r, cy + r, start=225, extent=-f * 270,
                            style="arc", outline=C["amber"], width=lw)
        rb = r - 6 * theme.UI
        self.create_oval(cx - rb, cy - rb, cx + rb, cy + rb, fill=C["cap"], outline="")
        ang = math.radians(225 - f * 270)
        self.create_line(cx + math.cos(ang) * rb * 0.25, cy - math.sin(ang) * rb * 0.25,
                         cx + math.cos(ang) * rb * 0.9, cy - math.sin(ang) * rb * 0.9,
                         fill=C["text"], width=2, capstyle="round")
        y = s + 2 * theme.UI
        if self.label:
            self.create_text(cx, y + 6 * theme.UI, text=self.label, fill=C["dim"], font=(FONT, 7, "bold"))
            y += 12 * theme.UI
        self.create_text(cx, y + 6 * theme.UI, text=self.fmt(self.value), fill=C["text"], font=(FONT, 7))


class Meter(tk.Canvas):
    def __init__(self, master, height=150, width=8, bg=C["black"]):
        width = int(width * theme.UI)
        super().__init__(master, width=width, height=height, bg=bg, highlightthickness=0)
        self.h, self.w = height, width
        self.val = 0.0
        self.hold = 0.0
        self.hold_t = 0.0
        self._last = None
        self._pk_red = False
        self._ticks()
        self.rg = self.create_rectangle(0, height, width, height, fill=C["green"], width=0)
        self.ry = self.create_rectangle(0, 0, 0, 0, fill=C["yellow"], width=0)
        self.rr = self.create_rectangle(0, 0, 0, 0, fill=C["red"], width=0)
        self.pk = self.create_line(0, -5, width, -5, fill=C["text"])

    def _ticks(self):
        self.delete("tick")
        for db in (-6, -12, -24, -36, -48):
            y = self._y(db)
            self.create_line(0, y, self.w, y, fill=mix(C["line"], C["black"], 0.6), tags="tick")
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
        red = self.hold >= 0.999
        if red != self._pk_red:
            self._pk_red = red
            self.itemconfigure(self.pk, fill=C["red"] if red else C["text"])


class Fader(tk.Canvas):
    """Flat vertical fader, +6 to -60 dB in 0.5 dB steps: a thin slot and a cap that turns
    to the accent colour under the mouse. Drag (Shift = fine), click the slot to jump,
    mouse wheel, double-click = 0 dB. command(value) runs whenever the value changes."""
    HI, LO = 6.0, -60.0

    def __init__(self, master, command, length=150):
        self.th = int(16 * theme.UI)
        self.cap_h = int(30 * theme.UI)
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
        sw = max(3, int(4 * theme.UI))
        self.create_rectangle(w / 2 - sw / 2, ch / 2, w / 2 + sw / 2, L - ch / 2, fill=C["black"], width=0)
        y0 = (self.HI - 0.0) / (self.HI - self.LO) * self._travel() + ch / 2  # 0 dB mark
        self.create_line(w * 0.15, y0, w * 0.85, y0, fill=C["line"])
        y = self._cap_y()
        hot = self.hover or self.dragging
        self.create_rectangle(0, y, w, y + ch, fill=C["amber"] if hot else C["cap"], width=0)
        self.create_line(w * 0.2, y + ch / 2, w * 0.8, y + ch / 2,
                         fill=C["black"] if hot else C["text"], width=max(1, int(2 * theme.UI)))


def make_fader(master, command, length=150):
    return Fader(master, command, length)


class Reels(tk.Canvas):
    """The two tape reels, the tape path and the heads. Everything is created once; each
    frame only moves what turns (spokes, tape packs, tape path) and recolours the heads."""
    W, H = 420, 178
    CY, R, HUB = 80, 76, 20
    R_HUB, R_FULL = 24.0, 70.0

    def __init__(self, master):
        self.k = theme.UI
        super().__init__(master, width=int(self.W * self.k), height=int(self.H * self.k), bg=C["panel"],
                         highlightthickness=0)
        self.a_left = 0.0
        self.a_right = 0.7
        self.last_pos = 0.0
        self._key = None
        self._heads = None
        self._make()

    def _xy(self, *pts):
        return [p * self.k for p in pts]

    def _make(self):
        cy, R = self.CY, self.R
        lc, rc = 98, self.W - 98
        hx, hy = self.W / 2, 156
        self.centres = (lc, rc)
        self.path = self.create_line(0, 0, 0, 0, fill=C["tape"], width=3)
        for gx in (150, self.W - 150):
            self.create_oval(*self._xy(gx - 7, 151, gx + 7, 165), fill="#8b9095", outline="#5d6166")
        self.head_boxes = []
        for i, lab in enumerate(("ERASE", "REC", "PLAY")):
            x = hx - 52 + i * 34
            self.head_boxes.append(self.create_rectangle(*self._xy(x, hy - 10, x + 20, hy + 4), fill="#2b2f33",
                                                         outline="#6f747a", width=2))
            self.create_text(*self._xy(x + 10, hy + 13), text=lab, fill=C["dim"], font=(FONT, 6, "bold"))
        self.reel_items = []
        for cx in (lc, rc):
            it = dict(spokes=[], arcs=[], hub_lines=[])
            self.create_oval(*self._xy(cx - R, cy - R, cx + R, cy + R), fill="#1b1917", outline="#7e848a",
                             width=3)
            it["pack"] = self.create_oval(0, 0, 0, 0, fill=C["tape"], outline="#2c1e14")
            for _j in range(3):
                for _off in (0, 1):
                    it["spokes"].append(self.create_line(0, 0, 0, 0, fill="#a9afb5", width=2))
                it["arcs"].append(self.create_arc(*self._xy(cx - R + 6, cy - R + 6, cx + R - 6, cy + R - 6),
                                                  start=0, extent=38, style="arc", outline="#a9afb5",
                                                  width=2))
            h = self.HUB
            self.create_oval(*self._xy(cx - h, cy - h, cx + h, cy + h), fill="#c8ccd0", outline="#80868c",
                             width=2)
            for _j in range(3):
                it["hub_lines"].append(self.create_line(0, 0, 0, 0, fill="#6b7177", width=3))
            self.create_oval(*self._xy(cx - 5, cy - 5, cx + 5, cy + 5), fill="#3a3f44", outline="")
            self.reel_items.append(it)

    def draw(self, pos_s, reel_s, recording, playing):
        key = (round(pos_s, 3), recording, playing)
        if key == self._key:  # tape not moving: nothing to redraw
            return
        self._key = key
        d = pos_s - self.last_pos
        self.last_pos = pos_s
        frac = min(1.0, max(0.0, pos_s / max(reel_s, 1.0)))
        rh, rf = self.R_HUB, self.R_FULL
        rl = math.sqrt(rh ** 2 + (rf ** 2 - rh ** 2) * (1 - frac))
        rr = math.sqrt(rh ** 2 + (rf ** 2 - rh ** 2) * frac)
        spin, cap = 2 * math.pi * 40, 0.55
        self.a_left -= max(-cap, min(cap, d * spin / rl))
        self.a_right -= max(-cap, min(cap, d * spin / rr))

        cy, R = self.CY, self.R
        lc, rc = self.centres
        hx, hy = self.W / 2, 156
        self.coords(self.path, *self._xy(lc - rl * 0.2, cy + rl, 150, 158, hx - 56, hy + 4, hx + 56, hy + 4,
                                         self.W - 150, 158, rc + rr * 0.2, cy + rr))
        heads = (recording, playing)
        if heads != self._heads:
            self._heads = heads
            off = "#6f747a"
            for box, col in zip(self.head_boxes, (off, C["red"] if recording else off, C["green"] if playing else off)):
                self.itemconfigure(box, outline=col)
        for it, cx, rp, ang in zip(self.reel_items, (lc, rc), (rl, rr), (self.a_left, self.a_right)):
            self.coords(it["pack"], *self._xy(cx - rp, cy - rp, cx + rp, cy + rp))
            for j in range(3):
                a = ang + j * 2 * math.pi / 3
                for s, off in enumerate((-0.33, 0.33)):
                    self.coords(it["spokes"][2 * j + s], *self._xy(cx, cy, cx + math.cos(a + off) * (R - 6),
                                                                   cy + math.sin(a + off) * (R - 6)))
                self.itemconfigure(it["arcs"][j], start=-math.degrees(a) - 19)
                b = a + math.pi / 3
                self.coords(it["hub_lines"][j], *self._xy(cx + math.cos(b) * 6, cy + math.sin(b) * 6,
                                                          cx + math.cos(b) * 17, cy + math.sin(b) * 17))
