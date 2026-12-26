"""Real console preview controls; deliberately never configure a database connection."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))
INVALID = 'run the query "select ?" on "mysql://discarded-user:placeholder-value@invalid" with 3 and remember the rows as rows.\nsay rows.\n'
SQLITE = 'run the query "select ? as amount, null as absent" on ":memory:" with 7 and remember the rows as rows.\nsay rows.\n'
NO_CONFIG = 'run the query "select ?" on "mysql:///preview_database" with 3 and remember the rows as rows.\nsay rows.\n'


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("clang") and RUST.is_file(),
                     "needs the Linux native toolchain and Rust compiler")
class MySQLPreviewCLI(unittest.TestCase):
    def test_preconnect_and_sqlite_parity(self):
        include = os.environ.get("PLAIN_MYSQL_TEST_INCLUDE")
        library = os.environ.get("PLAIN_MYSQL_TEST_LIB")
        if not include or not library:
            self.skipTest("set PLAIN_MYSQL_TEST_INCLUDE and PLAIN_MYSQL_TEST_LIB for real preview controls")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, source in (("invalid", INVALID), ("mixed", INVALID.replace("mysql://", "MYsQl://")), ("sqlite", SQLITE), ("unconfigured", NO_CONFIG)):
                (folder / (name + ".eng")).write_text(source, encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if not k.startswith("PLAIN_MYSQL_")}
            env.update(PLAIN_NO_UPDATE_CHECK="1", PLAIN_MYSQL_INCLUDE=include,
                       LD_LIBRARY_PATH=library, TMPDIR=tmp)
            compilers = (("Python", [sys.executable, str(ROOT / "engc.py")]), ("Rust", [str(RUST)]))
            for mode in ("0", "1"):
                env["PLAIN_MYSQL_PREVIEW"] = mode
                for case in ("invalid", "mixed", "sqlite", "unconfigured"):
                    if case == "unconfigured" and mode == "0":
                        continue
                    reference = subprocess.run([sys.executable, str(ROOT / "engc.py"), "run", case+".eng"],
                                               cwd=folder, env=env, capture_output=True, timeout=60)
                    for name, compiler in compilers:
                        with self.subTest(compiler=name, mode=mode, case=case):
                            binary = folder / (name + "-" + mode + "-" + case)
                            build = subprocess.run([*compiler, "build", case+".eng", "-o", str(binary)],
                                                   cwd=folder, env=env, capture_output=True, timeout=120)
                            self.assertEqual(build.returncode, 0, build.stderr)
                            result = subprocess.run([binary], cwd=folder, env=env,
                                                    capture_output=True, timeout=10)
                            self.assertEqual((result.returncode, result.stdout, result.stderr),
                                             (reference.returncode, reference.stdout, reference.stderr))
                            if case == "sqlite":
                                self.assertEqual((result.returncode, result.stdout), (0, b'[{"amount": 7, "absent": null}]\n'))
                            else:
                                self.assertEqual(result.returncode, 1)
                                self.assertNotIn(b"discarded-user", result.stderr)
                                self.assertNotIn(b"placeholder-value", result.stderr)
                                if case == "unconfigured":
                                    self.assertIn(b"Configure one MySQL host", result.stderr)
                                elif mode == "1":
                                    self.assertIn(b"Use mysql:///database", result.stderr)
                                else:
                                    self.assertIn(b"PLAIN_MYSQL_PREVIEW=1", result.stderr)
