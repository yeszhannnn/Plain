"""Web visitor memory does not require the Telegram client runtime."""
import os
from pathlib import Path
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
    def exercise(self, driver):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            site, bot, mixed = (folder / name for name in ("site.eng", "bot.eng", "mixed.eng"))
            site.write_text('when someone opens "/", reply "site".\n')
            bot.write_text('when someone sends anything, reply the message.\n')
            mixed.write_text(site.read_text() + bot.read_text())
            for source in (site, bot):
                binary = source.with_suffix("")
                built = subprocess.run([*driver, "build", str(source), "-o", str(binary)],
                                       capture_output=True, timeout=120)
                self.assertEqual(built.returncode, 0, built.stderr)
                symbols = subprocess.check_output(["nm", str(binary)], text=True)
                self.assertIn(" pl_users_setup", symbols)
                self.assertIn(" pl_out_reply", symbols)
                self.assertEqual(" pl_bot_start" in symbols, source == bot)
                self.assertEqual(" pl_bot_next" in symbols, source == bot)
            rejected = subprocess.run([*driver, "check", str(mixed)], capture_output=True, timeout=30)
            self.assertNotEqual(rejected.returncode, 0)

    def test_python_web_memory_selection(self):
        self.exercise([sys.executable, "-B", str(ROOT / "engc.py")])

    @unittest.skipUnless(RUST.is_file(), "requires native Rust compiler")
    def test_rust_web_memory_selection(self):
        self.exercise([str(RUST.resolve())])
