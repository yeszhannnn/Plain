"""Work that waits holds no place in the pool: waits, requests, results of other work, time limits, cancelling."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Event, Thread
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TRANSPORT_BIN", ROOT / "compiler-rs/target/release/plain"))
REFERENCE = [sys.executable, str(ROOT / "engc.py")]
COMPILERS = [REFERENCE] + ([[str(RUST)]] if RUST.is_file() else [])

WAITS = """to find the delayed of a number
  wait 400 milliseconds.
  give back the number times 2.
that's all.
to find the nested of a number
  set child to the delayed of the number, in the background.
  set other to the delayed of (the number plus 1), in the background.
  give back (the result of child) plus (the result of other).
that's all.
set seed to 0.
set jobs to an empty list.
repeat 50 times
  add 1 to seed.
  set task to the nested of seed, in the background.
  add task to jobs.
that's all.
set quick to seed + 1, in the background.
say the result of quick.
set total to 0.
for every task in jobs, add (the result of task) to total.
say total.
"""

LIMITS = """to find the delayed of a number
  wait 60 seconds.
  give back the number.
that's all.
to find the nested of a number
  set child to the delayed of the number, in the background.
  give back the result of child.
that's all.
set seed to 10.
set limit to 0.05.
set slow to the nested of seed, in the background.
try the following.
  wait for slow, waiting at most limit seconds.
if something goes wrong
  say the error kind and then ":" and then the error.
that's all.
cancel pending slow.
try to say the result of slow, and if that fails, say the error kind.
set quick to seed + 1, in the background.
wait for quick, waiting at most 9000 milliseconds.
say the result of quick.
"""

REQUESTS = """to find the page at an address
  fetch the address into body.
  give back body.
that's all.
set slow to the page at "{url}/slow", in the background.
set fast to the page at "{url}/fast", in the background.
set broken to the page at "{url}/broken", in the background.
say the result of fast.
try to say the result of broken, and if that fails, say the error kind.
cancel pending slow.
try to say the result of slow, and if that fails, say the error kind.
"""


@unittest.skipUnless(shutil.which("clang"), "needs clang")
class BackgroundWaits(unittest.TestCase):
    def native(self, compiler, source, seconds):
        env = dict(os.environ, PLAIN_WORKERS="1", PLAIN_NO_UPDATE_CHECK="1", NO_PROXY="*", no_proxy="*")
        env.pop("PLAIN_QUEUE_LIMIT", None)
        with tempfile.TemporaryDirectory() as folder:
            path, exe = Path(folder) / "waits.eng", Path(folder) / "waits"
            path.write_text(source, encoding="utf-8")
            subprocess.run([*compiler, "build", path, "-o", exe], env=env, check=True, capture_output=True, timeout=90)
            result = subprocess.run([exe], env=env, capture_output=True, text=True, timeout=seconds)
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            return result.stdout

    def test_many_waits_share_one_place(self):
        # 100 waits of 0.4 seconds: 40 seconds one after another.
        for compiler in COMPILERS:
            with self.subTest(compiler=compiler):
                self.assertEqual(self.native(compiler, WAITS, 15), "51\n5200\n")

    def test_time_limit_and_cancelled_wait(self):
        for compiler in COMPILERS:
            with self.subTest(compiler=compiler):
                self.assertEqual(self.native(compiler, LIMITS, 15),
                                 "timeout: The background work took longer than 0.05 seconds.\ncancelled\n11\n")

    def test_requests_do_not_hold_the_place(self):
        for compiler in COMPILERS:
            with self.subTest(compiler=compiler):
                finished = Event()

                class Handler(BaseHTTPRequestHandler):
                    def do_GET(self):
                        if self.path == "/slow":
                            finished.wait(30)
                        self.send_response(503 if self.path == "/broken" else 200)
                        self.send_header("Content-Length", "4")
                        self.end_headers()
                        try:
                            self.wfile.write(b"body")
                        except OSError:
                            pass   # the cancelled request went away

                    def log_message(self, *args):
                        pass

                with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                    Thread(target=server.serve_forever, daemon=True).start()
                    try:
                        url = f"http://127.0.0.1:{server.server_port}"
                        self.assertEqual(self.native(compiler, REQUESTS.format(url=url), 15), "body\nnetwork\ncancelled\n")
                    finally:
                        finished.set()
                        server.shutdown()

    def test_reference_interpreter_is_never_late(self):
        source = "set job to 1 + 1, in the background.\nwait for job, waiting at most 1 second.\nsay the result of job.\n"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "eager.eng"
            path.write_text(source, encoding="utf-8")
            result = subprocess.run([*REFERENCE, "run", path], capture_output=True, text=True, timeout=30)
            self.assertEqual((result.returncode, result.stdout), (0, "2\n"), result.stderr)
            for compiler in COMPILERS:
                explained = subprocess.run([*compiler, "explain", path], capture_output=True, text=True, timeout=30)
                self.assertIn("wait for job, waiting at most 1 seconds.", explained.stdout)
                path.write_text(source.replace("1 second", "soon"), encoding="utf-8")
                refused = subprocess.run([*compiler, "check", path], capture_output=True, text=True, timeout=30)
                self.assertIn("Write it like: wait for the job, waiting at most 5 seconds.", refused.stderr)
                path.write_text(source, encoding="utf-8")

    def test_both_compilers_agree(self):
        if len(COMPILERS) < 2:
            self.skipTest("needs the Rust compiler")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "same.eng"
            for source in (WAITS, LIMITS, REQUESTS):
                path.write_text(source, encoding="utf-8")
                both = [subprocess.run([*c, "ir", path], check=True, capture_output=True, timeout=30).stdout
                        for c in COMPILERS]
                self.assertEqual(*both)

    def test_pool(self):
        sys.path.insert(0, str(ROOT))
        from plainc import llvm
        objects = [obj for obj in llvm.runtime_objects(False) if Path(obj).name != "core.o"]
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "pool"
            subprocess.run(["clang", "-O2", *llvm.LTO, Path(__file__).with_name("background_waits.c"), *objects,
                            "-lgc", "-lm", "-o", exe], check=True, timeout=60)
            for workers in ("1", "2", "8"):
                with self.subTest(workers=workers):
                    env = dict(os.environ, PLAIN_WORKERS=workers, PLAIN_QUEUE_LIMIT="0")
                    result = subprocess.run([exe], env=env, check=True, capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.stdout, "waits gave their places away\n")


if __name__ == "__main__":
    unittest.main()
