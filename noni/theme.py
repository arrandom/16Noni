"""Colours, fonts and the screen scale shared by every window and widget."""
import sys

C = dict(bg="#121213", panel="#1b1b1d", panel2="#28282b", line="#333336", text="#ebe9e6",
         dim="#8e8c89", amber="#f2a63b", red="#e5483a", green="#7fca5e", yellow="#e8c547",
         black="#0d0d0e", blue="#5eaad6", tape="#4a3322", slot="#3a3226", cap="#3d3d41")
ACCENTS = [("Amber", "#f2a63b"), ("Red", "#e8553f"), ("Lime", "#a6d84a"), ("Green", "#4fc27a"),
           ("Teal", "#3cc6b8"), ("Blue", "#4f9fe8"), ("Violet", "#a07cf0"), ("Pink", "#ec6fae"),
           ("Gold", "#e3c44a"), ("Silver", "#c9cdd2")]

FONT = "Segoe UI" if sys.platform == "win32" else "Helvetica"
MONO = "Consolas" if sys.platform == "win32" else "Courier"
SYM = "Segoe UI Symbol" if sys.platform == "win32" else FONT
UI = 1.0  # scale factor for high-DPI screens: set once at start-up, read as theme.UI


def mix(c1, c2, k):
    """'#rrggbb' colour k of the way from c2 to c1 (k=1: c1, k=0: c2)."""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{int(round(x * k + y * (1 - k))):02x}" for x, y in zip(a, b))


def set_accent_colors(col):
    C["amber"] = col
    C["slot"] = mix(col, C["panel"], 0.12)   # filled insert slot: a dark tint of the accent


UI_SIZES = (90, 100, 115, 130, 150, 175)   # View → Interface size, in % of the normal size


def apply_ui_size(root, percent):
    """Scales the whole interface by percent (set before any widget is made): fonts are in
    points, so they follow Tk's scaling, and pixel sizes are multiplied by UI. Returns UI."""
    import tkinter.font as tkfont
    base = screen_scale(root)
    k = percent / 100.0
    if k != 1.0:
        root.tk.call("tk", "scaling", float(root.tk.call("tk", "scaling")) * k)
        for name in tkfont.names(root):        # Tk's own fonts given in pixels (negative sizes)
            f = tkfont.nametofont(name, root)
            size = int(f.cget("size"))
            if size < 0:
                f.configure(size=min(-1, round(size * k)))
    return base * k


def screen_scale(root):
    """The UI scale for this screen (1.0 at 96 dpi), from Tk's own scaling."""
    try:
        return max(1.0, float(root.tk.call("tk", "scaling")) / (96 / 72))
    except Exception:
        return 1.0
