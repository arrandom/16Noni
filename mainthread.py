"""Runs work on the process main thread (VST3 hosting and audio device calls need it)."""
import concurrent.futures as cf
import queue
import threading


class MainThread:
    """VST3 hosting must happen on the process main thread, so the UI runs on a
    second thread and sends plug-in work (loading, editor windows) and audio
    device work here."""

    def __init__(self):
        self.q = queue.Queue()
        self.editor_ev = None
        self.editor_slot = None
        self.ident = threading.main_thread().ident
        self.native_id = threading.main_thread().native_id

    def submit(self, fn):
        fut = cf.Future()
        if threading.get_ident() == self.ident:  # already on the main thread (no UI thread)
            try:
                fut.set_result(fn())
            except Exception as e:
                fut.set_exception(e)
        else:
            self.q.put((fn, fut))
        return fut

    def close_editor(self):
        if self.editor_ev is not None:
            self.editor_ev.set()
            self.editor_ev = None
            self.editor_slot = None

    def call(self, fn):
        """Run fn on the main thread and wait (closes an open plug-in window first)."""
        self.close_editor()
        return self.submit(fn).result()

    def run(self):
        while True:
            job = self.q.get()
            if job is None:
                return
            fn, fut = job
            try:
                fut.set_result(fn())
            except Exception as e:
                fut.set_exception(e)
