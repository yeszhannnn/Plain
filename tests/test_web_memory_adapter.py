"""Web visitor memory does not require the Telegram client runtime."""
import http.client
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("nm"),
                     "requires a Linux native symbol reader")
class WebMemoryAdapter(unittest.TestCase):
    def check_release_site(self, binary):
        # Optimization may inline or internalize runtime symbols. Exercise the
        # actual optimized program rather than treating symbol retention as ABI.
        env = dict(os.environ, PORT="0", PLAIN_WEB_EXIT_AFTER="1")
        with subprocess.Popen([str(binary)], cwd=binary.parent, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                self.assertTrue(select.select([proc.stderr], [], [], 8)[0],
                                "site did not announce its listening port")
                ready = proc.stderr.readline().decode()
                match = re.search(r"http://localhost:(\d+)", ready)
                self.assertIsNotNone(match, ready)
                conn = http.client.HTTPConnection("127.0.0.1", int(match[1]), timeout=5)
                try:
                    conn.request("GET", "/")
                    response = conn.getresponse()
                    self.assertEqual((response.status, response.read()), (200, b"site"))
                finally:
                    conn.close()
                _, error = proc.communicate(timeout=8)
                self.assertEqual(proc.returncode, 0, error)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    def exercise(self, driver):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            site, bot, mixed = (folder / name for name in ("site.eng", "bot.eng", "mixed.eng"))
            site.write_text('when someone opens "/", reply "site".\n')
            bot.write_text('when someone sends anything, reply the message.\n')
            mixed.write_text(site.read_text() + bot.read_text())
            for source in (site, bot):
                binary = source.with_suffix(".debug")
                built = subprocess.run([*driver, "build", str(source), "--profile", "debug", "-o", str(binary)],
                                       capture_output=True, timeout=120)
                self.assertEqual(built.returncode, 0, built.stderr)
                symbols = subprocess.check_output(["nm", str(binary)], text=True)
                self.assertIn(" pl_users_setup", symbols)
                self.assertIn(" pl_out_reply", symbols)
                self.assertEqual(" pl_bot_start" in symbols, source == bot)
                self.assertEqual(" pl_bot_next" in symbols, source == bot)
                release = source.with_suffix(".release")
                built = subprocess.run([*driver, "build", str(source), "--profile", "release", "-o", str(release)],
                                       capture_output=True, timeout=120)
                self.assertEqual(built.returncode, 0, built.stderr)
                if source == site:
                    self.check_release_site(release)
            rejected = subprocess.run([*driver, "check", str(mixed)], capture_output=True, timeout=30)
            self.assertNotEqual(rejected.returncode, 0)

    def test_python_web_memory_selection(self):
        self.exercise([sys.executable, "-B", str(ROOT / "engc.py")])

    @unittest.skipUnless(RUST.is_file(), "requires native Rust compiler")
    def test_rust_web_memory_selection(self):
        self.exercise([str(RUST.resolve())])
