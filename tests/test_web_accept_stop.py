"""Exercise production shutdown wakeup and accept priority with real sockets."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"),
                     "requires a Linux socket toolchain")
class WebAcceptStop(unittest.TestCase):
    def test_stop_wakes_accept_and_beats_pending_connection(self):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "accept-stop"
            built = subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                                    "-pthread", str(ROOT / "tests/windows/web_accept_stop.c"),
                                    "-o", str(binary)], capture_output=True, text=True, timeout=20)
            self.assertEqual(built.returncode, 0, built.stderr)
            for args in ([], ["pending"]):
                with self.subTest(args=args):
                    result = subprocess.run([binary, *args], capture_output=True, text=True, timeout=5)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, "accept stop and established connection drain ok\n")


if __name__ == "__main__":
    unittest.main()
