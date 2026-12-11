"""Where the three panels (tape reels, transport, tape character) sit around the mixer.

Classic: the panels in a row above the mixer. Column: the panels stacked beside the mixer,
on the left or the right. In both, a panel is moved by dragging it from an empty spot, and
the reels can be hidden (no animation to draw).

Re-laying out is kept cheap: the mixer (hundreds of native windows) is never unpacked, only
moved, and moving a panel repacks just the panels."""
import tkinter as tk

import theme
from theme import C
from widgets import Reels

PANELS = ("reels", "transport", "tape")
DEFAULTS = dict(mode="classic", side="left", order=list(PANELS), show_reels=True)
COLUMN_WIDTH = 470   # x UI scale; never narrower than the widest panel


def clean_settings(raw):
    """Layout settings from the config file, with anything odd replaced by the default."""
    raw = raw if isinstance(raw, dict) else {}
    s = dict(DEFAULTS, order=list(DEFAULTS["order"]))
    if raw.get("mode") in ("classic", "column"):
        s["mode"] = raw["mode"]
    if raw.get("side") in ("left", "right"):
        s["side"] = raw["side"]
    order = raw.get("order")
    if isinstance(order, list) and sorted(order) == sorted(PANELS):
        s["order"] = list(order)
    if isinstance(raw.get("show_reels"), bool):
        s["show_reels"] = raw["show_reels"]
    return s


def reorder(order, name, before):
    """order with name moved just before `before` (None: to the end)."""
    out = [n for n in order if n != name]
    out.insert(out.index(before) if before in out else len(out), name)
    return out


def drop_target(visible, name, centres, pos):
    """Where a dragged panel lands: the visible panel it goes before (None: last).
    centres: {panel: centre along the layout axis}; pos: the pointer on that axis."""
    others = [n for n in visible if n != name]
    for n in others:
        if pos < centres[n]:
            return n
    return None


def clamp_width(width, least, most):
    """Column width between its narrowest (the widest panel) and the room the mixer leaves."""
    return int(max(least, min(width, most))) if most >= least else int(least)


class PanelLayout:
    """Packs the panels and the mixer into `body` and handles dragging. The panels and
    the mixer must be children of body. on_change(settings) runs after every user change;
    mixer_min() is the narrowest the mixer may get, in pixels."""
    GAP = 10

    def __init__(self, body, panels, mixer, settings, on_change, mixer_min):
        self.body, self.panels, self.mixer = body, panels, mixer
        self.s = clean_settings(settings)
        self.on_change, self.mixer_min = on_change, mixer_min
        self.row = tk.Frame(body, bg=C["bg"])
        self.col = tk.Frame(body, bg=C["bg"])
        self.col.pack_propagate(False)
        self.marker = tk.Frame(body, bg=C["amber"])
        self._drag = None
        self._row_pad = 0
        self._mode = None          # the arrangement currently packed (mode, side)
        for name, panel in panels.items():
            for w in self._handles(panel):
                w.bind("<ButtonPress-1>", lambda e, n=name: self._press(n, e), add="+")
                w.bind("<B1-Motion>", self._motion, add="+")
                w.bind("<ButtonRelease-1>", self._release, add="+")
        body.bind("<Configure>", lambda e: self._fit_column(), add="+")
        self.apply()

    # ------------------------------------------------------------ settings
    @property
    def settings(self):
        return dict(self.s, order=list(self.s["order"]))

    @property
    def show_reels(self):
        return self.s["show_reels"]

    def visible(self):
        return [n for n in self.s["order"] if n != "reels" or self.s["show_reels"]]

    def set_mode(self, mode, side=None):
        self.s["mode"] = mode
        if side:
            self.s["side"] = side
        self.apply()
        self._changed()

    def set_reels(self, show):
        self.s["show_reels"] = bool(show)
        self._pack_panels()
        self._changed()

    def _changed(self):
        self.on_change(self.settings)

    # ------------------------------------------------------------ packing
    def apply(self):
        """Puts the row or the column, and the mixer, where the settings say."""
        g = self.GAP
        mode = (self.s["mode"], self.s["side"])
        if mode != self._mode:
            self._mode = mode
            for w in (self.row, self.col, *self.panels.values()):
                w.pack_forget()
            first = self.mixer.winfo_manager() != "pack"
            if self.s["mode"] == "classic":
                opts = dict(side="top", fill="both", expand=True, padx=g, pady=(0, 6))
                self.row.pack(side="top", fill="x", padx=g + self._row_pad, pady=(g, 6))
            else:
                side = self.s["side"]
                far = (g, 0) if side == "left" else (0, g)
                opts = dict(side=side, fill="both", expand=True, padx=(far[1], far[0]), pady=(g, 6))
                self.col.pack(side=side, fill="y", padx=(far[0], g) if side == "left" else (g, far[1]),
                              pady=(g, 6))
            if first:
                self.mixer.pack(**opts)
            else:
                self.mixer.pack_configure(**opts)  # moved, never unmapped: no full redraw
            # the row / column must come first in the packing order, before the mixer
            (self.row if self.s["mode"] == "classic" else self.col).pack_configure(before=self.mixer)
        self._pack_panels()

    def _pack_panels(self):
        """(Re)packs just the panels, in order, in the row or the column."""
        g = self.GAP
        for p in self.panels.values():
            p.pack_forget()
        vis = self.visible()
        if self.s["mode"] == "classic":
            for i, n in enumerate(vis):
                wide = n == "transport"
                self.panels[n].pack(in_=self.row, side="left", fill="both" if wide else "y", expand=wide,
                                    padx=(0 if i == 0 else g, 0))
        else:
            for i, n in enumerate(vis):
                self.panels[n].pack(in_=self.col, side="top", fill="both", expand=True,
                                    pady=(0 if i == 0 else g, 0))
            self.col.configure(width=self.column_width())
        for n in vis:
            self.panels[n].lift()  # above the row / column frame they are packed in
        self.body.after_idle(self._fit_column)

    def align_row(self, pad):
        """Classic layout: the panel row as wide as the (centred) mixer, as long as it fits."""
        if self.s["mode"] != "classic":
            return
        room = self.body.winfo_width() - 2 * self.GAP - self.row.winfo_reqwidth()
        pad = max(0, min(int(pad), room // 2))
        if pad != self._row_pad:
            self._row_pad = pad
            self.row.pack_configure(padx=self.GAP + pad)

    # ------------------------------------------------------------ column width
    def min_width(self):
        return max(self.panels[n].winfo_reqwidth() for n in self.visible())

    def max_width(self):
        return self.body.winfo_width() - 3 * self.GAP - self.mixer_min()

    def column_width(self):
        return clamp_width(COLUMN_WIDTH * theme.UI, self.min_width(), self.max_width())

    def _fit_column(self):
        """Keeps the column inside its limits when the window or the panels change size."""
        if self.s["mode"] != "column" or self.body.winfo_width() <= 1:
            return
        want = self.column_width()
        if int(self.col.cget("width")) != want:
            self.col.configure(width=want)

    # ------------------------------------------------------------ dragging a panel
    @staticmethod
    def _handles(panel):
        """The empty spots of a panel: its frames, plain labels and the reels' canvas;
        never buttons, knobs or fields."""
        out, todo = [], [panel]
        while todo:
            w = todo.pop()
            todo.extend(w.winfo_children())
            if type(w) in (tk.Frame, tk.Label) or isinstance(w, Reels):
                out.append(w)
        return out

    def _axis(self, w):
        """(start, size) of a widget along the layout's axis, in screen pixels."""
        if self.s["mode"] == "classic":
            return w.winfo_rootx(), w.winfo_width()
        return w.winfo_rooty(), w.winfo_height()

    def _press(self, name, e):
        self._drag = dict(name=name, x=e.x_root, y=e.y_root, moving=False, before=None)

    def _motion(self, e):
        d = self._drag
        if d is None:
            return
        if not d["moving"]:
            if abs(e.x_root - d["x"]) + abs(e.y_root - d["y"]) < 8 * theme.UI:
                return
            d["moving"] = True
            self.body.configure(cursor="fleur")
        vis = self.visible()
        centres = {}
        for n in vis:
            a, size = self._axis(self.panels[n])
            centres[n] = a + size / 2
        pos = e.x_root if self.s["mode"] == "classic" else e.y_root
        d["before"] = drop_target(vis, d["name"], centres, pos)
        self._show_marker(d["before"], vis)

    def _show_marker(self, before, vis):
        """A thin accent line where the panel would go."""
        bx, by = self.body.winfo_rootx(), self.body.winfo_rooty()
        t = max(3, int(3 * theme.UI))
        if before is not None:
            w = self.panels[before]
            edge = self._axis(w)[0] - self.GAP // 2
        else:
            w = self.panels[vis[-1]]
            a, size = self._axis(w)
            edge = a + size + self.GAP // 2
        if self.s["mode"] == "classic":
            self.marker.place(x=edge - bx - t // 2, y=w.winfo_rooty() - by, width=t, height=w.winfo_height())
        else:
            self.marker.place(x=w.winfo_rootx() - bx, y=edge - by - t // 2, width=w.winfo_width(), height=t)
        self.marker.lift()

    def _release(self, _e):
        d, self._drag = self._drag, None
        if d is None or not d["moving"]:
            return
        self.marker.place_forget()
        self.body.configure(cursor="")
        new = reorder(self.s["order"], d["name"], d["before"])
        if new != self.s["order"]:
            self.s["order"] = new
            self._pack_panels()   # the mixer stays as it is
            self._changed()
