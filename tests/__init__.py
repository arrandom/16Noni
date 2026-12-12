"""Unit tests. Run from the project folder: python -m unittest discover -s tests -t .
(or scripts/run_tests.bat). The app's modules live in noni/ and import each other by name,
so that folder goes on the import path here, before any test module is loaded."""
import os
import sys

NONI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "noni")
if NONI not in sys.path:
    sys.path.insert(0, NONI)
