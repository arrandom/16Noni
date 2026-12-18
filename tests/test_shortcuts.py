import unittest
from types import SimpleNamespace
from unittest import mock

import shortcuts
from shortcuts import SHORTCUTS, Keymap, key_from_event, key_label

CTRL, SHIFT = 0x4, 0x1


def ev(keysym, keycode=0, state=0):
    return SimpleNamespace(keysym=keysym, keycode=keycode, state=state)


class KeyLabelTest(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(key_label("space"), "Space")
        self.assertEqual(key_label("r"), "R")
        self.assertEqual(key_label("Control-s"), "Ctrl+S")
        self.assertEqual(key_label("Control-Shift-z"), "Ctrl+Shift+Z")
        self.assertEqual(key_label("KP_0"), "Num 0")
        self.assertEqual(key_label("KP_Multiply"), "Num *")
        self.assertEqual(key_label("Left"), "←")
        self.assertEqual(key_label("F5"), "F5")


class KeyFromEventTest(unittest.TestCase):
    def test_plain_and_modified(self):
        self.assertEqual(key_from_event(ev("r")), "r")
        self.assertEqual(key_from_event(ev("R", state=SHIFT)), "Shift-r")
        self.assertEqual(key_from_event(ev("s", state=CTRL)), "Control-s")
        self.assertEqual(key_from_event(ev("space")), "space")

    def test_modifier_alone(self):
        for sym in ("Shift_L", "Control_R", "Alt_L", ""):
            self.assertIsNone(key_from_event(ev(sym)))

    def test_windows_numpad_by_keycode(self):
        with mock.patch.object(shortcuts.sys, "platform", "win32"):
            self.assertEqual(key_from_event(ev("0", keycode=96)), "KP_0")
            self.assertEqual(key_from_event(ev("asterisk", keycode=106)), "KP_Multiply")
            self.assertEqual(key_from_event(ev("0", keycode=48)), "0")      # the top row 0

    def test_numpad_without_num_lock(self):
        self.assertEqual(key_from_event(ev("KP_Insert")), "KP_0")
        self.assertEqual(key_from_event(ev("KP_Delete")), "KP_Decimal")


class KeymapTest(unittest.TestCase):
    def test_defaults(self):
        km = Keymap()
        self.assertEqual(km.get("rtz"), ["0", "KP_0"])
        self.assertEqual(km.action_for("space"), ("play", "space"))
        self.assertEqual(km.hint("save"), "Ctrl+S")
        self.assertEqual(km.hint("set_a"), "")
        self.assertEqual(set(km.keys), {a for a, _l, _d in SHORTCUTS})

    def test_defaults_are_not_shared(self):
        a, b = Keymap(), Keymap()
        a.assign("play", 0, "p")
        self.assertEqual(b.get("play"), ["space"])
        self.assertEqual(dict((x, k) for x, _l, k in SHORTCUTS)["play"], ["space"])

    def test_saved_choices_and_bad_entries(self):
        km = Keymap({"play": ["p"], "rtz": ["a", "b", "c"], "nope": ["x"], "tap": "t", "loop": [1, "k"]})
        self.assertEqual(km.get("play"), ["p"])
        self.assertEqual(km.get("rtz"), ["a", "b"])          # at most two keys
        self.assertNotIn("nope", km.keys)
        self.assertEqual(km.get("tap"), ["t"])                # not a list: default kept
        self.assertEqual(km.get("loop"), ["k"])
        self.assertEqual(km.action_for("p")[0], "play")
        self.assertIsNone(km.action_for("space")[0])

    def test_a_saved_key_wins_over_a_newer_default(self):
        km = Keymap({"play": ["p"]})                          # P chosen before punch had it
        self.assertEqual(km.action_for("p")[0], "play")
        self.assertEqual(km.get("punch"), [])
        self.assertEqual(Keymap().get("punch"), ["p"])        # nobody else uses it: default

    def test_shift_falls_back_to_the_plain_key(self):
        km = Keymap()
        self.assertEqual(km.action_for("Shift-r"), ("record", "r"))
        self.assertEqual(km.action_for("Shift-q"), (None, "q"))
        km.assign("undo", 0, "Shift-r")
        self.assertEqual(km.action_for("Shift-r"), ("undo", "Shift-r"))   # its own binding wins

    def test_assign_moves_a_key_from_another_action(self):
        km = Keymap()
        self.assertEqual(km.assign("rtz", 0, "t"), "tap")
        self.assertEqual(km.get("rtz"), ["t", "KP_0"])
        self.assertEqual(km.get("tap"), [])
        self.assertEqual(km.action_for("t")[0], "rtz")
        self.assertIsNone(km.action_for("0")[0])

    def test_assign_second_column_and_duplicates(self):
        km = Keymap()
        self.assertIsNone(km.assign("tap", 1, "y"))
        self.assertEqual(km.get("tap"), ["t", "y"])
        km.assign("tap", 1, "t")                     # same key twice: kept once
        self.assertEqual(km.get("tap"), ["t"])
        km.assign("tap", 5, "u")                     # past the end: appended
        self.assertEqual(km.get("tap"), ["t", "u"])

    def test_clear(self):
        km = Keymap()
        self.assertTrue(km.clear("record", 0))
        self.assertEqual(km.get("record"), ["KP_Multiply"])
        self.assertIsNone(km.action_for("r")[0])
        self.assertFalse(km.clear("set_a", 0))

    def test_reset_and_config_roundtrip(self):
        km = Keymap()
        km.assign("play", 0, "p")
        km.clear("save", 0)
        again = Keymap(km.to_config())
        self.assertEqual(again.keys, km.keys)
        km.reset()
        self.assertEqual(km.keys, Keymap().keys)
        self.assertEqual(km.action_for("space")[0], "play")

    def test_labels(self):
        self.assertEqual(Keymap.LABELS["rtz"], "Return to zero")

    def test_undo_has_no_default_key_but_can_get_one(self):
        km = Keymap()
        self.assertEqual(km.get("undo"), [])
        self.assertIsNone(km.action_for("Control-z")[0])
        km.assign("undo", 0, "Control-z")
        self.assertEqual(Keymap(km.to_config()).action_for("Control-z")[0], "undo")


if __name__ == "__main__":
    unittest.main()
