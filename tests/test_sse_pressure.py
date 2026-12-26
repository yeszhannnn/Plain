"""Real production SSE broadcaster under native kernel backpressure."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"),
                     "requires the Linux native toolchain and GC library")
class SsePressure(unittest.TestCase):
    def test_slow_and_closed_watchers(self):
        with tempfile.TemporaryDirectory() as temp:
            binary = Path(temp) / "pressure"
            result = subprocess.run(["cc", "-O1", "-ffunction-sections", "-fdata-sections",
                                     "-Wl,--gc-sections", str(ROOT / "tests/sse_pressure_native.c"),
                                     "-lgc", "-ldl", "-pthread", "-o", str(binary)],
                                    capture_output=True, text=True, timeout=40)
            self.assertEqual(result.returncode, 0, result.stderr)
            run = subprocess.run([binary], capture_output=True, text=True, timeout=10)
            self.assertEqual((run.returncode, run.stdout, run.stderr),
                             (0, "slow SSE watcher skipped, fast watcher receives, closed watcher removed\n", ""))
