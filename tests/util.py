"""Shared helpers for the tests."""
import os
import shutil
import tempfile
import unittest

import numpy as np

from engine import Engine

SR = 48000
N = 512


def quiet_engine(nin=2):
    """An engine with every tape effect off: what goes in comes out (pan law aside)."""
    e = Engine()
    e.sr = SR
    e.nin = nin
    for k in ("sat", "wow", "flutter", "hiss", "age", "damage"):
        setattr(e, k, 0.0)
    e.metro = False
    return e


def run(e, blocks, inp=None, n=N):
    """Processes some blocks; returns the output (blocks * n, 2)."""
    return np.concatenate([e.process(inp, n) for _ in range(blocks)])


def sine(freq, n, sr=SR, amp=0.5):
    return (amp * np.sin(2 * np.pi * freq * np.arange(n) / sr)).astype(np.float32)


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="16noni-test-")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def path(self, *parts):
        return os.path.join(self.dir, *parts)
