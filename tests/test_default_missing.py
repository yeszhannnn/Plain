"""defaulting to where there may be no answer: an item past the end, the largest of an empty list, an unknown price."""
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))
SOURCE = ROOT / "tests/fixtures/default_missing.eng"
PYTHON = [sys.executable, str(ROOT / "engc.py")]


class DefaultMissing(unittest.TestCase):
    def test_every_form(self):
        expected = SOURCE.with_suffix(".out").read_text(encoding="utf-8")
        run = lambda *command: subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=True).stdout
        self.assertEqual(run(*PYTHON, "run", str(SOURCE)), expected)
        if RUST.is_file():
            self.assertEqual(run(str(RUST), "ir", str(SOURCE)), run(*PYTHON, "ir", str(SOURCE)))
            self.assertEqual(run(str(RUST), "run", str(SOURCE)), expected)


if __name__ == "__main__":
    unittest.main()
