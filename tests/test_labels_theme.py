import threading
import unittest

import theme
from labels import db_text, fmt_time, input_options
from mainthread import MainThread


class LabelsTest(unittest.TestCase):
    def test_fmt_time(self):
        self.assertEqual(fmt_time(0), "00:00.00")
        self.assertEqual(fmt_time(61.5), "01:01.50")
        self.assertEqual(fmt_time(3599.99), "59:59.99")
        self.assertEqual(fmt_time(-1.25), "-00:01.25")

    def test_db_text(self):
        self.assertEqual(db_text(-60), "-∞")
        self.assertEqual(db_text(-80), "-∞")
        self.assertEqual(db_text(0), "+0.0")
        self.assertEqual(db_text(-3.25), "-3.2")

    def test_input_options(self):
        self.assertEqual(input_options(0), [])
        self.assertEqual([lab for lab, _ in input_options(4)],
                         ["In 1", "In 2", "In 3", "In 4", "In 1+2", "In 3+4"])
        opts = dict(input_options(3))
        self.assertEqual(opts["In 3"], (2,))
        self.assertEqual(opts["In 1+2"], (0, 1))
        self.assertNotIn("In 3+4", opts)


class ThemeTest(unittest.TestCase):
    def test_mix(self):
        self.assertEqual(theme.mix("#ffffff", "#000000", 1.0), "#ffffff")
        self.assertEqual(theme.mix("#ffffff", "#000000", 0.0), "#000000")
        self.assertEqual(theme.mix("#ff0000", "#0000ff", 0.5), "#800080")

    def test_accent(self):
        saved = dict(theme.C)
        try:
            theme.set_accent_colors("#4f9fe8")
            self.assertEqual(theme.C["amber"], "#4f9fe8")
            self.assertEqual(theme.C["slot"], theme.mix("#4f9fe8", theme.C["panel"], 0.12))
        finally:
            theme.C.clear()
            theme.C.update(saved)

    def test_accents_are_colours(self):
        for name, col in theme.ACCENTS:
            self.assertRegex(col, r"^#[0-9a-f]{6}$", name)


class MainThreadTest(unittest.TestCase):
    def test_runs_at_once_on_the_main_thread(self):
        mt = MainThread()
        mt.ident = threading.get_ident()
        self.assertEqual(mt.submit(lambda: 42).result(timeout=1), 42)

    def test_other_threads_queue_work_for_the_main_thread(self):
        mt = MainThread()
        mt.ident = -1                                   # this thread plays the main thread
        ran_on = []
        results = []

        def ui():
            results.append(mt.call(lambda: ran_on.append(threading.get_ident()) or "done"))
            fut = mt.submit(lambda: 1 / 0)
            try:
                fut.result(timeout=5)
            except ZeroDivisionError:
                results.append("raised")
            mt.q.put(None)                              # stop run()
        t = threading.Thread(target=ui)
        t.start()
        mt.run()
        t.join(5)
        self.assertEqual(results, ["done", "raised"])
        self.assertEqual(ran_on, [threading.get_ident()])

    def test_call_closes_an_open_editor_first(self):
        mt = MainThread()
        mt.ident = threading.get_ident()
        ev = threading.Event()
        mt.editor_ev, mt.editor_slot = ev, object()
        mt.call(lambda: None)
        self.assertTrue(ev.is_set())
        self.assertIsNone(mt.editor_slot)


if __name__ == "__main__":
    unittest.main()
