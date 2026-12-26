import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("native_examples", ROOT / "tools/native_examples.py")
native = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", [str(ROOT / "tools"), *sys.path]):
    spec.loader.exec_module(native)


class NativeExamplesTest(unittest.TestCase):
    def test_real_console_inventory(self):
        from test_engc import EX, example_pairs
        expected = {Path(program).relative_to(EX).with_suffix("").as_posix(): golden
                    for program, golden in example_pairs()}
        self.assertEqual(native.example_goldens(native.EX), expected)

    def test_worker_mode_and_module_path(self):
        with patch.dict(os.environ, {"PYTHONPATH": "other", "PLAIN_PYTHON_MODE": "reuse"}):
            with patch.object(sys, "platform", "darwin"):
                env = native.example_environment("python_worker/scalar", "worker")
                self.assertEqual(env["PYTHONPATH"], "worker" + os.pathsep + "other")
                self.assertEqual(env["PLAIN_PYTHON"], sys.executable)
                self.assertNotIn("PLAIN_PYTHON_MODE", env)
                self.assertIsNone(native.skip_reason("python_worker/errors"))
                self.assertIn("Linux", native.skip_reason("python_worker/restart"))
            with patch.object(sys, "platform", "linux"):
                self.assertIsNone(native.skip_reason("python_worker/restart"))
                self.assertEqual(native.example_environment("python_worker/restart", "worker")["PLAIN_PYTHON_MODE"], "reuse")
            with patch("importlib.util.find_spec", return_value=None):
                self.assertIn("openpyxl", native.skip_reason("xlsx/book"))
            excel = native.example_environment("xlsx/book", "work")
            self.assertEqual(excel["PYTHONPATH"], str(ROOT / "stdlib") + os.pathsep + "other")
            self.assertNotIn("PLAIN_PYTHON_MODE", excel)

    def test_shared_fixture_and_nonzero_exit_and_timeout(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(native, "EX", folder):
            worker = Path(folder, "python_worker")
            worker.mkdir()
            for stem in ("scalar", "batch"):
                (worker / f"{stem}.eng").write_text("say 1.\n")
            (worker / "results.expected").write_text("1\n")
            (worker / "results.input").write_text("input\n")
            build = subprocess.CompletedProcess([], 0, "", "")
            with patch.object(native.subprocess, "run", side_effect=[
                build, subprocess.CompletedProcess([], 1, "1\n", ""),
                build, subprocess.TimeoutExpired("example", 120),
            ]) as run:
                self.assertEqual(native.main(), 1)
                self.assertEqual([Path(run.call_args_list[i].args[0][2]).name for i in (0, 2)],
                                 ["scalar.eng", "batch.eng"])
                for i in (1, 3):
                    self.assertEqual(run.call_args_list[i].kwargs["input"], "input\n")
                    self.assertEqual(run.call_args_list[i].kwargs["env"]["PLAIN_PYTHON"], sys.executable)


if __name__ == "__main__":
    unittest.main()
