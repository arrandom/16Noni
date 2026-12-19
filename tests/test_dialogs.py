import tkinter as tk
import unittest

import dialogs
import fx
from shortcuts import Keymap
from tests.test_widgets import TkCase


class HelpTextTest(unittest.TestCase):
    def test_lists_the_users_own_keys(self):
        km = Keymap()
        km.assign("play", 0, "p")
        km.clear("tap", 0)
        text = dialogs.help_text(km)
        self.assertIn("P  Play / stop", text)
        self.assertIn("Num 0  Return to zero", text)
        self.assertNotIn("Tap tempo", text)          # no key: not listed
        self.assertIn("RECORDING", text)
        self.assertIn(dialogs.VERSION, text.splitlines()[0])



class HelpWindowTest(TkCase):
    def test_window_shows_every_section_and_key_once(self):
        app = FakeApp(self.root)
        app.keymap = Keymap()
        win = dialogs.help_window(app)
        txt = [w for w in win.winfo_children() if isinstance(w, tk.Text)][0]
        content = txt.get("1.0", "end")
        for head, _note, rows in dialogs.help_sections(app.keymap):
            self.assertIn(head.upper(), content)
            for left, right in rows:
                self.assertIn(right, content)
        again = dialogs.help_window(app)             # opened again: one window, rebuilt
        self.assertFalse(win.winfo_exists())
        again.destroy()

class FakeApp:
    """What fx_window needs from the App."""

    def __init__(self, root):
        self.root = root
        self.fx_windows = {}
        self.changes = []

    def set_fx_param(self, s, i, v):
        s.set_value(i, v)
        self.changes.append((s.params[i].label, v))

    def toggle_bypass(self, s):
        s.bypass = not s.bypass


@unittest.skipIf(not fx.BUILTINS, "pedalboard not installed")
class FxWindowTest(TkCase):
    def knobs(self, win):
        return [w for w in win.winfo_children()[1].winfo_children()]

    def test_one_knob_per_parameter_and_one_window_per_effect(self):
        app = FakeApp(self.root)
        s = fx.make_builtin("Compressor")
        dialogs.fx_window(app, "Bass", s)
        win = app.fx_windows[id(s)]
        self.assertEqual(win.title(), "Bass – Compressor")
        self.assertEqual(len(self.knobs(win)), len(s.params))
        dialogs.fx_window(app, "Bass", s)            # again: the same window comes forward
        self.assertEqual(len(app.fx_windows), 1)
        win.destroy()

    def test_log_knob_maps_to_the_real_range(self):
        app = FakeApp(self.root)
        s = fx.make_builtin("High-pass")             # FREQ 20..2000 Hz, logarithmic
        dialogs.fx_window(app, "Gtr", s)
        knob = self.knobs(app.fx_windows[id(s)])[0]
        knob.set(0.5, True)                           # halfway on a log scale: 200 Hz
        label, v = app.changes[-1]
        self.assertEqual(label, "FREQ")
        self.assertAlmostEqual(v, 200.0, places=3)
        self.assertAlmostEqual(s.plugin.cutoff_frequency_hz, 200.0, places=1)
        knob.set(1.0, True)
        self.assertAlmostEqual(app.changes[-1][1], 2000.0, places=3)
        app.fx_windows[id(s)].destroy()


if __name__ == "__main__":
    unittest.main()
