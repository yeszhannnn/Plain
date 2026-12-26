import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("windows_examples", ROOT / "tools/windows_examples.py")
windows = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", [str(ROOT / "tools"), *sys.path]):
    spec.loader.exec_module(windows)


class WindowsExamplesTest(unittest.TestCase):
    def test_repository_golden_inventory(self):
        cases = windows.example_goldens()
        self.assertNotIn("python_worker/results", cases)
        self.assertEqual(cases["python_worker/scalar"], cases["python_worker/batch"])
        self.assertNotIn("workspaces/cache", cases)
        self.assertNotIn("workspaces/dispatch", cases)
        self.assertNotIn("type-errors/two", cases)
        self.assertIn("type-errors/fixed", cases)
        self.assertIn("hello_plain", cases)

    def test_unknown_orphan_is_not_silently_skipped(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(windows, "EX", folder):
            Path(folder, "orphan.expected").write_text("example\n")
            with self.assertRaisesRegex(ValueError, "missing source orphan.eng"):
                windows.example_goldens()

    def test_shared_golden_builds_both_programs_and_checks_exit(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(windows, "EX", folder):
            worker = Path(folder, "python_worker")
            worker.mkdir()
            for stem in ("scalar", "batch"):
                (worker / f"{stem}.eng").write_text("say 1.\n")
            (worker / "results.expected").write_text("1\n")
            (worker / "results.input").write_text("input\n")
            out = Path(folder, "out")
            with patch.object(windows.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as build:
                self.assertEqual(windows.build(str(out)), 0)
                self.assertEqual([call.args[0][call.args[0].index("build") + 1] for call in build.call_args_list],
                                 ["scalar.eng", "batch.eng"])
            self.assertEqual(json.loads((out / "built.json").read_text()), ["python_worker/scalar", "python_worker/batch"])
            with patch.object(windows.subprocess, "run", side_effect=[
                subprocess.CompletedProcess([], 0, b"1\n", b""),
                subprocess.CompletedProcess([], 1, b"1\n", b""),
            ]) as run:
                self.assertEqual(windows.run(str(out)), 1)
                self.assertEqual([call.kwargs["input"] for call in run.call_args_list], [b"input\n", b"input\n"])


if __name__ == "__main__":
    unittest.main()
