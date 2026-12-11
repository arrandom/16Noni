import tkinter as tk
import unittest

import layout
from layout import PanelLayout, clamp_width, clean_settings, drop_target, reorder
from tests.test_widgets import TkCase


class SettingsTest(unittest.TestCase):
    def test_defaults_and_bad_values(self):
        self.assertEqual(clean_settings(None), layout.DEFAULTS)
        s = clean_settings(dict(mode="weird", side="up", order=["reels", "reels", "tape"], width=600,
                                show_reels="no"))
        self.assertEqual(s, layout.DEFAULTS)

    def test_good_values_kept(self):
        raw = dict(mode="column", side="right", order=["tape", "reels", "transport"], show_reels=False)
        self.assertEqual(clean_settings(raw), raw)
        self.assertNotIn("width", clean_settings(dict(raw, width=600)))   # no longer adjustable

    def test_defaults_are_not_shared(self):
        s = clean_settings(None)
        s["order"].reverse()
        self.assertEqual(layout.DEFAULTS["order"], list(layout.PANELS))


class OrderTest(unittest.TestCase):
    def test_reorder(self):
        o = ["reels", "transport", "tape"]
        self.assertEqual(reorder(o, "tape", "reels"), ["tape", "reels", "transport"])
        self.assertEqual(reorder(o, "reels", None), ["transport", "tape", "reels"])
        self.assertEqual(reorder(o, "transport", "transport"), ["reels", "tape", "transport"])
        self.assertEqual(o, ["reels", "transport", "tape"])          # not changed in place

    def test_drop_target(self):
        centres = dict(reels=100, transport=300, tape=500)
        vis = ["reels", "transport", "tape"]
        self.assertEqual(drop_target(vis, "tape", centres, 50), "reels")
        self.assertEqual(drop_target(vis, "tape", centres, 200), "transport")
        self.assertIsNone(drop_target(vis, "reels", centres, 600))
        self.assertEqual(drop_target(vis, "reels", centres, 350), "tape")   # past transport

    def test_clamp(self):
        self.assertEqual(clamp_width(500, 400, 900), 500)
        self.assertEqual(clamp_width(100, 400, 900), 400)
        self.assertEqual(clamp_width(2000, 400, 900), 900)
        self.assertEqual(clamp_width(500, 400, 300), 400)   # no room at all: the panels still fit


class PanelLayoutTest(TkCase):
    def setUp(self):
        self.win = tk.Toplevel(self.root)
        self.win.geometry("1200x700")
        self.body = tk.Frame(self.win)
        self.body.pack(fill="both", expand=True)
        self.panels = {n: tk.Frame(self.body, width=w, height=100) for n, w in
                       (("reels", 300), ("transport", 250), ("tape", 200))}
        for p in self.panels.values():
            p.pack_propagate(False)
            tk.Frame(p, width=20, height=20).pack()        # an empty spot to drag from
        self.mixer = tk.Frame(self.body, height=300)
        self.changes = []
        self.lay = PanelLayout(self.body, self.panels, self.mixer, None, self.changes.append, lambda: 500)
        self.win.update()

    def tearDown(self):
        self.win.destroy()

    def test_classic_row_in_order(self):
        xs = [self.panels[n].winfo_rootx() for n in ("reels", "transport", "tape")]
        self.assertEqual(xs, sorted(xs))
        self.assertLess(self.panels["reels"].winfo_rooty(), self.mixer.winfo_rooty())

    def test_column_on_each_side(self):
        self.lay.set_mode("column", "right")
        self.win.update()
        self.assertGreater(self.panels["tape"].winfo_rootx(), self.mixer.winfo_rootx())
        ys = [self.panels[n].winfo_rooty() for n in ("reels", "transport", "tape")]
        self.assertEqual(ys, sorted(ys))
        self.lay.set_mode("column", "left")
        self.win.update()
        self.assertLess(self.panels["tape"].winfo_rootx(), self.mixer.winfo_rootx())
        self.assertEqual(self.changes[-1]["side"], "left")

    def test_column_width(self):
        self.lay.set_mode("column", "left")
        self.win.update()
        self.assertEqual(self.lay.min_width(), 300)                  # the widest panel
        self.assertLessEqual(self.lay.max_width(), 1200 - 500)       # the mixer keeps its room
        want = layout.clamp_width(layout.COLUMN_WIDTH * layout.theme.UI, 300, self.lay.max_width())
        self.assertEqual(self.lay.col.winfo_width(), want)
        self.lay.set_reels(False)
        self.assertEqual(self.lay.min_width(), 250)                  # narrower without the reels

    def test_hidden_reels(self):
        self.lay.set_reels(False)
        self.win.update()
        self.assertEqual(self.panels["reels"].winfo_manager(), "")
        self.assertFalse(self.changes[-1]["show_reels"])
        self.assertEqual(self.lay.visible(), ["transport", "tape"])

    def test_drag_a_panel(self):
        src, dst = self.panels["tape"], self.panels["reels"]
        handle = src.winfo_children()[0]
        x, y = handle.winfo_rootx() + 2, handle.winfo_rooty() + 2
        handle.event_generate("<ButtonPress-1>", rootx=x, rooty=y)
        handle.event_generate("<B1-Motion>", rootx=dst.winfo_rootx() + 5, rooty=y, state=0x100)
        handle.event_generate("<ButtonRelease-1>", rootx=dst.winfo_rootx() + 5, rooty=y)
        self.win.update()
        self.assertEqual(self.lay.settings["order"], ["tape", "reels", "transport"])
        self.assertEqual(self.changes[-1]["order"], ["tape", "reels", "transport"])

    def test_a_click_is_not_a_drag(self):
        handle = self.panels["tape"].winfo_children()[0]
        handle.event_generate("<ButtonPress-1>", rootx=10, rooty=10)
        handle.event_generate("<ButtonRelease-1>", rootx=12, rooty=11)
        self.assertEqual(self.lay.settings["order"], list(layout.PANELS))
        self.assertEqual(self.changes, [])

    def test_the_mixer_is_never_unpacked(self):
        """Unpacking it would remap hundreds of windows: a slow, visible redraw."""
        unmapped = []
        self.mixer.bind("<Unmap>", lambda e: unmapped.append(e.widget))
        self.lay.set_mode("column", "left")
        self.lay.set_mode("column", "right")
        self.lay.set_mode("classic")
        self.lay.set_reels(False)
        self.win.update()
        self.assertEqual(unmapped, [])
        self.assertEqual(self.mixer.winfo_manager(), "pack")

    def test_moving_a_panel_leaves_the_mixer_alone(self):
        self.lay.set_mode("column", "left")
        self.win.update()
        before = (self.mixer.winfo_rootx(), self.mixer.winfo_width(), self.mixer.winfo_height())
        configured = []
        self.mixer.bind("<Configure>", lambda e: configured.append(e))
        handle = self.panels["reels"].winfo_children()[0]
        tape = self.panels["tape"]
        x, y = handle.winfo_rootx() + 2, handle.winfo_rooty() + 2
        end = tape.winfo_rooty() + tape.winfo_height() - 2
        handle.event_generate("<ButtonPress-1>", rootx=x, rooty=y)
        handle.event_generate("<B1-Motion>", rootx=x, rooty=end, state=0x100)
        handle.event_generate("<ButtonRelease-1>", rootx=x, rooty=end)
        self.win.update()
        self.assertEqual(self.lay.settings["order"], ["transport", "tape", "reels"])
        self.assertEqual(configured, [])
        self.assertEqual((self.mixer.winfo_rootx(), self.mixer.winfo_width(), self.mixer.winfo_height()), before)


if __name__ == "__main__":
    unittest.main()
