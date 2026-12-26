"""The offline TZif generator must reject altered data even with python -O."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/generate_offline_zone_tables.py"


class OfflineZoneTables(unittest.TestCase):
    def test_pin_checked_without_assertions(self):
        with tempfile.TemporaryDirectory() as directory:
            d = Path(directory)
            (d / "Europe").mkdir()
            (d / "tzdata.zi").write_text("# version 2026c\n", encoding="utf-8")
            (d / "Europe/Lisbon").write_bytes(b"altered fixture")
            output = d / "output.rs"
            output.write_text("keep me\n", encoding="utf-8")
            result = subprocess.run([sys.executable, "-O", str(TOOL), "--tzdata-root", str(d),
                                     "--zones", "Europe/Lisbon", "--output", str(output)],
                                    capture_output=True, text=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("pinned TZif SHA-256 mismatch", result.stderr)
            self.assertEqual(output.read_text(), "keep me\n")


if __name__ == "__main__":
    unittest.main()
