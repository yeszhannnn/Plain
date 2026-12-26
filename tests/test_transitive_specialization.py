"""A function reached through another file gets exactly the variants its callers need, after every edit."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ('use "lib.eng" only score as points.\nuse export relay.\n'
          'to find relay of a value, give back points of the value.\n')


@unittest.skipUnless(sys.platform == "linux" and shutil.which("clang"), "needs Linux and clang")
class TransitiveSpecialization(unittest.TestCase):
    def exercise(self, tool):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bridge.eng").write_text(BRIDGE)
            main = root / "main.eng"
            leaf = root / "lib.eng"

            def observe():
                env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")

                def run(*args):
                    result = subprocess.run(args, cwd=root, env=env, text=True,
                                            capture_output=True, timeout=60)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    return result

                ir = run(*tool, "ir", main).stdout
                # Variant IDs depend on traversal order. Keep multiplicity, not IDs.
                signatures = sorted(re.findall(
                    r"^define internal (\w+) @plain\.(relay|score)_of_\d+_v\d+\((\w+) ",
                    ir, re.MULTILINE))
                exe = root / "program"
                exe.unlink(missing_ok=True)
                run(*tool, "build", main, "--profile", "debug", "-o", exe)
                return signatures, run(exe).stdout

            number = ("41", "i64", "41")
            text = ('"hello"', "ptr", "hello")
            # Change caller order, then only the leaf result, then undo both.
            # The untouched bridge must acquire and drop exactly the required variants.
            previous = {}
            for calls, fixed in (
                ((number,), False),
                ((number, text), False),
                ((text, number), False),
                ((text, number), True),
                ((text, number), False),
                ((number, text), False),
                ((number,), False),
            ):
                with self.subTest(calls=calls, fixed=fixed):
                    result = '"fixed"' if fixed else "the value"
                    sources = {
                        leaf: 'use export score.\nto find score of a value, give back ' + result + '.\n',
                        main: 'use "bridge.eng" only relay as sendit.\n' +
                              ''.join(f'say sendit of {arg}.\n' for arg, _, _ in calls),
                    }
                    for file, source in sources.items():
                        if previous.get(file) != source:
                            file.write_text(source)
                    previous = sources
                    expected = sorted(("ptr" if fixed else typ, name, typ)
                                      for _, typ, _ in calls for name in ("relay", "score"))
                    output = ''.join(("fixed" if fixed else value) + '\n' for _, _, value in calls)
                    self.assertEqual(observe(), (expected, output))

    def test_reference(self):
        self.exercise([sys.executable, "-B", str(ROOT / "engc.py")])

    def test_native(self):
        plain = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))
        if not plain.is_file() or os.environ.get("PLAIN_HOME"):
            self.skipTest("Rust compiler with system clang required")
        self.exercise([str(plain.resolve())])
