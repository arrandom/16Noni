import tkinter as tk
import unittest
from types import SimpleNamespace

import theme
from widgets import Btn, Fader, Knob, Meter, Reels


class TkCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as e:  # no display
            raise unittest.SkipTest(f"Tk not available: {e}")
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()


class FaderTest(TkCase):
    def setUp(self):
        self.seen = []
        self.f = Fader(self.root, self.seen.append, length=200)

    def tearDown(self):
        self.f.destroy()

    def test_set_rounds_clamps_and_notifies_once(self):
        self.f.set(-3.26)
        self.assertEqual(self.f.get(), -3.5)
        self.f.set(-3.4)                      # same half-dB step: nothing new
        self.f.set(20)
        self.f.set(-100)
        self.assertEqual(self.seen, [-3.5, 6.0, -60.0])

    def test_cap_position(self):
        self.f.set(Fader.HI)
        self.assertEqual(self.f._cap_y(), 0)
        self.f.set(Fader.LO)
        self.assertEqual(self.f._cap_y(), self.f._travel())

    def test_click_on_the_slot_jumps_and_drag_moves(self):
        f = self.f
        y_mid = f._travel() / 2 + f.cap_h / 2
        f._press(SimpleNamespace(y=y_mid, state=0))
        self.assertAlmostEqual(f.get(), (Fader.HI + Fader.LO) / 2, delta=0.5)
        self.assertTrue(f.dragging)
        start = f.get()
        f._drag(SimpleNamespace(y=y_mid - f._travel() / 10, state=0))
        self.assertAlmostEqual(f.get(), start + 6.6, delta=0.5)
        f._drag(SimpleNamespace(y=y_mid - f._travel() / 10, state=0x0001))   # Shift: fine
        self.assertAlmostEqual(f.get(), start + 1.65, delta=0.5)

    def test_resize(self):
        self.f.configure(length=300, width=20)
        self.assertEqual((self.f.length, self.f.th), (300, 20))
        self.assertEqual(int(self.f.cget("height")), 300)


class KnobTest(TkCase):
    def test_clamp_and_notify(self):
        seen = []
        k = Knob(self.root, "SAT", 0.0, 1.0, 0.5, command=seen.append)
        k.set(2.0)
        self.assertEqual(k.value, 1.0)
        self.assertEqual(seen, [])                  # set() from code doesn't notify
        k.set(-1.0, True)
        self.assertEqual(seen, [0.0])
        k.destroy()

    def test_bipolar_snaps_to_centre(self):
        k = Knob(self.root, "PAN", -1.0, 1.0, 0.0, bipolar=True)
        k.set(0.015)
        self.assertEqual(k.value, 0.0)
        k.set(0.05)
        self.assertEqual(k.value, 0.05)
        k.destroy()


class MeterTest(TkCase):
    def test_peak_hold_turns_red_only_at_full_scale(self):
        m = Meter(self.root, height=150)
        m.set(0.5)
        self.assertFalse(m._pk_red)
        self.assertEqual(m.itemcget(m.pk, "fill"), theme.C["text"])
        m.set(1.0)
        self.assertTrue(m._pk_red)
        self.assertEqual(m.itemcget(m.pk, "fill"), theme.C["red"])
        m.destroy()

    def test_falls_back_smoothly(self):
        m = Meter(self.root, height=150)
        m.set(1.0)
        m.set(0.0)
        self.assertAlmostEqual(m.val, 0.8)
        m.destroy()


class ReelsTest(TkCase):
    def test_items_are_made_once(self):
        r = Reels(self.root)
        n = len(r.find_all())
        for k in range(50):
            r.draw(k * 0.1, 600, k % 2 == 0, True)
        self.assertEqual(len(r.find_all()), n)      # moved, never re-created
        r.destroy()

    def test_heads_light_up(self):
        r = Reels(self.root)
        r.draw(1.0, 600, True, True)
        erase, rec, play = (r.itemcget(b, "outline") for b in r.head_boxes)
        self.assertEqual((rec, play), (theme.C["red"], theme.C["green"]))
        r.draw(1.0, 600, False, False)
        self.assertEqual(r.itemcget(r.head_boxes[1], "outline"), erase)
        r.destroy()

    def test_tape_moves_from_left_to_right(self):
        r = Reels(self.root)

        def pack_width(i):
            x0, _y0, x1, _y1 = r.coords(r.reel_items[i]["pack"])
            return x1 - x0
        r.draw(0.0, 600, False, True)
        start = pack_width(0), pack_width(1)
        r.draw(600.0, 600, False, True)
        end = pack_width(0), pack_width(1)
        self.assertGreater(start[0], end[0])        # the left reel empties
        self.assertLess(start[1], end[1])           # the right one fills
        r.destroy()

    def test_still_tape_is_not_redrawn(self):
        r = Reels(self.root)
        r.draw(5.0, 600, False, True)
        a = r.a_left
        r.draw(5.0, 600, False, True)
        self.assertEqual(r.a_left, a)
        r.destroy()


class BtnTest(TkCase):
    def test_click_and_on_state(self):
        hits = []
        b = Btn(self.root, "PLAY", lambda: hits.append(1))
        b._click(None)
        self.assertEqual(hits, [1])
        self.assertNotEqual(b.cget("bg"), b.off_bg)   # pressed: lighter
        b._state(pressed=False)                       # mouse released
        b.set_on(True)
        self.assertEqual(b.cget("bg"), b.on_color)
        b.set_on(False)
        self.assertEqual(b.cget("bg"), b.off_bg)
        b.destroy()


if __name__ == "__main__":
    unittest.main()
