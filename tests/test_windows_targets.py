"""Target selection and cache isolation for Windows console builds."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from plainc import llvm
from tools import release_version


class WindowsTargets(unittest.TestCase):
    def test_cross_and_native_targets(self):
        with tempfile.TemporaryDirectory() as temp:
            gc = Path(temp)
            (gc / "lib").mkdir()
            (gc / "lib" / "libgc.a").touch()
            with patch.dict("os.environ", {"PLAIN_WINDOWS_GC": str(gc)}):
                for system in ("win32", "linux", "darwin"):
                    for machine in ("AMD64", "ARM64", "aarch64", "x86_64"):
                        with self.subTest(system=system, machine=machine), \
                             patch("plainc.llvm.sys.platform", system), \
                             patch("platform.machine", return_value=machine):
                            flags, actual_gc = llvm.windows_flags()
                            arch = "aarch64" if system == "win32" and machine.lower() in ("arm64", "aarch64") else "x86_64"
                            self.assertEqual(flags[0], f"--target={arch}-w64-mingw32")
                            self.assertEqual(actual_gc, str(gc))

    def test_tagged_native_target(self):
        with patch("platform.system", return_value="Windows"):
            for machine, target in (("AMD64", "x86_64-windows"), ("ARM64", "aarch64-windows"),
                                    ("aarch64", "aarch64-windows")):
                with self.subTest(machine=machine), patch("platform.machine", return_value=machine):
                    self.assertEqual(release_version.native_target(), target)
                    self.assertIn(target, release_version.TARGETS)
