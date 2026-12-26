"""Real native local session snapshot failures do not replace a good image."""
import http.client
import json
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import tempfile
import unittest

if sys.platform.startswith("linux"):
    import resource

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))
SOURCE = ('set visits to 0.\nremember everything in "state.json".\n'
          'when someone opens "/visit"\n'
          '  add 1 to visits.\n  reply visits.\nthat\'s all.\n')


@unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux prlimit")
class MemorySaveFailure(unittest.TestCase):
    def test_preserve_last_image_and_retry(self):
        self.exercise([sys.executable, "-B", str(ROOT / "engc.py")])

    @unittest.skipUnless(RUST.is_file(), "requires the native Rust compiler")
    def test_rust_preserve_last_image_and_retry(self):
        self.exercise([str(RUST.resolve())])

    def exercise(self, driver):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            source, exe = folder / "site.eng", folder / "site"
            source.write_text(SOURCE)
            built = subprocess.run([*driver, "build", str(source), "-o", str(exe)],
                                   capture_output=True, timeout=120)
            self.assertEqual(built.returncode, 0, built.stderr)
            proc = subprocess.Popen(
                [str(exe)], cwd=folder,
                env=dict(os.environ, PORT="0", PLAIN_WEB_THREADS="2"),
                stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                preexec_fn=lambda: signal.signal(signal.SIGXFSZ, signal.SIG_IGN))
            try:
                self.assertTrue(select.select([proc.stderr], [], [], 8)[0])
                startup = proc.stderr.readline()
                match = re.search(rb"localhost:(\d+)", startup)
                self.assertIsNotNone(match, startup)
                port = int(match[1])

                def visit(expected):
                    conn = http.client.HTTPConnection("localhost", port, timeout=5)
                    try:
                        conn.request("GET", "/visit")
                        response = conn.getresponse()
                        self.assertEqual((response.status, response.read()),
                                         (200, str(expected).encode()))
                    finally:
                        conn.close()

                path = folder / "state.json"
                visit(1)
                previous = path.read_bytes()
                self.assertEqual(json.loads(previous)["globals"]["visits"], 1)
                old_limit = resource.prlimit(proc.pid, resource.RLIMIT_FSIZE)
                resource.prlimit(proc.pid, resource.RLIMIT_FSIZE, (8, old_limit[1]))
                visit(2)
                self.assertEqual(path.read_bytes(), previous)
                self.assertEqual(list(folder.glob("state.json.tmp*")), [])

                resource.prlimit(proc.pid, resource.RLIMIT_FSIZE, old_limit)
                visit(3)
                self.assertEqual(json.loads(path.read_bytes())["globals"]["visits"], 3)
                # Refuse to replace an existing directory; all paths are temporary.
                preserved = folder / "preserved.json"
                path.rename(preserved)
                path.mkdir()
                marker = path / "marker"
                marker.write_text("directory remains")
                visit(4)
                self.assertEqual(marker.read_text(), "directory remains")
                self.assertEqual(json.loads(preserved.read_bytes())["globals"]["visits"], 3)
                self.assertEqual(list(folder.glob("state.json.tmp*")), [])
                marker.unlink()
                path.rmdir()
                visit(5)
                self.assertEqual(json.loads(path.read_bytes())["globals"]["visits"], 5)
                proc.terminate()
                _, stderr = proc.communicate(timeout=8)
                self.assertEqual(proc.returncode, 0, stderr)
                self.assertGreaterEqual(stderr.count(b"I can't save the memory"), 2)
                self.assertEqual(list(folder.glob("state.json.tmp*")), [])
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                proc.stderr.close()
