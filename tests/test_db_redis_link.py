"""Verify optional Redis linkage on real runtime objects, not linker mocks."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("cc") and shutil.which("nm"), "requires cc and nm")
class WorkspaceRedisLink(unittest.TestCase):
    def test_optional_adapter_symbol(self):
        def symbols(path):
            output = subprocess.check_output(["nm", "-g", path], text=True)
            return [words[-2] for line in output.splitlines()
                    if len(words := line.split()) >= 2
                    and words[-1].lstrip("_") == "pl_redis_workspace"]

        with tempfile.TemporaryDirectory() as tmp:
            for name, source, defs in [
                ("off", "db.c", []),
                ("on", "db.c", ["-DPLAIN_WORKSPACE_REDIS_RUNTIME"]),
                ("adapter", "redis.c", []),
            ]:
                subprocess.run(["cc", *defs, "-c", ROOT / "runtime" / source,
                                "-o", Path(tmp) / (name + ".o")], check=True)
            self.assertEqual(symbols(Path(tmp) / "off.o"), [])
            self.assertEqual(symbols(Path(tmp) / "on.o"), ["U"])
            self.assertEqual(symbols(Path(tmp) / "adapter.o"), ["T"])
