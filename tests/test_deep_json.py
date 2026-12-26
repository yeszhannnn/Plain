"""JSON from outside may be nested as deep as it is long: a program refuses it instead of running out of stack."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TRANSPORT_BIN", ROOT / "compiler-rs/target/release/plain"))
SOURCE = """a box has a name (text) and an inside (a list of box).
try the following.
  set found to (the contents of the file "deep.json") as a box.
  say "read" and then the name of found.
if something goes wrong
  say the error kind and then ":" and then the error.
that's all.
"""


class DeepJson(unittest.TestCase):
    def test_nesting(self):
        ways = {"interpreter": None}
        if shutil.which("clang"):
            ways["reference"] = [sys.executable, str(ROOT / "engc.py")]
            if RUST.is_file():
                ways["rust"] = [str(RUST)]
        cases = [('{"name": "[[{\\"", "inside": []}', "read [[{\""),
                 ('{"name": "x", "other": ' + "[" * 499 + "]" * 499 + "}", "read x"),
                 ('{"name": "x", "other": ' + "[" * 500 + "]" * 500 + "}", "json: The JSON is nested more than 500 deep."),
                 ("[" * 300000, "json: The JSON is nested more than 500 deep."),
                 ('{"a":' * 300000, "json: The JSON is nested more than 500 deep."),
                 ("[1", "json: The text is not valid JSON.")]
        for way, compiler in ways.items():
            with self.subTest(way=way), tempfile.TemporaryDirectory() as folder:
                program = Path(folder) / "deep.eng"
                program.write_text(SOURCE, encoding="utf-8")
                command = [sys.executable, str(ROOT / "engc.py"), "run", str(program)]
                if compiler:
                    command = [str(Path(folder) / "deep")]
                    subprocess.run([*compiler, "build", str(program), "-o", command[0]], check=True, capture_output=True, timeout=120)
                for text, said in cases:
                    (Path(folder) / "deep.json").write_text(text, encoding="utf-8")
                    result = subprocess.run(command, cwd=folder, capture_output=True, text=True, timeout=30)
                    self.assertEqual((result.returncode, result.stdout.strip()), (0, said), result.stderr[-300:])


if __name__ == "__main__":
    unittest.main()
