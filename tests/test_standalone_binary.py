"""The compiler alone, as a released archive has it: no command may look for files of this checkout."""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))

APP = """the app is called "Shop".
an order has a code (text) and a zone (text){more}.
the app keeps orders in the database "shop.db".
on the "Home" screen
  show a heading "Orders".
  for every order in the orders, show a card with the code of order and the zone of order.
that's all.
"""


@unittest.skipUnless(RUST.is_file(), "build the native compiler first")
class StandaloneBinary(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="plain alone ")
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        self.plain = self.home / "bin" / RUST.name
        self.plain.parent.mkdir()
        shutil.copy2(RUST, self.plain)
        self.scratch = self.home / "tmp"
        self.scratch.mkdir()
        dropped = {"PLAIN_DAP_DRIVER", "PLAIN_MIGRATE_DRIVER", "PYTHONPATH"}
        self.env = {k: v for k, v in os.environ.items() if k not in dropped}
        self.env.update(TMPDIR=str(self.scratch), TMP=str(self.scratch), TEMP=str(self.scratch),
                        PLAIN_NO_UPDATE_CHECK="1")

    def run_plain(self, *args, **options):
        return subprocess.run([self.plain, *args], cwd=self.home, env=self.env, capture_output=True, timeout=60, **options)

    def assert_nothing_left(self):
        self.assertEqual([p.name for p in self.scratch.iterdir() if p.name.startswith("plain-tools-")], [])

    def test_binary_does_not_name_the_checkout(self):
        self.assertNotIn(os.fsencode(ROOT / "plainc"), RUST.read_bytes())
        self.assertNotIn(os.fsencode(ROOT / "compiler-rs"), RUST.read_bytes())

    def test_migrations(self):
        (self.home / "shop.eng").write_text(APP.format(more=", a courier (text)"), encoding="utf-8")
        with closing(sqlite3.connect(self.home / "shop.db")) as con, con:
            con.execute('CREATE TABLE orders (_id INTEGER PRIMARY KEY, "_order" REAL NOT NULL, code, area)')
            con.execute("INSERT INTO orders VALUES (1, 1, 'A-1', 'North')")
        renamed = self.run_plain("migration-preview", "shop.eng", "--rename", "orders", "area", "zone", text=True)
        self.assertEqual(renamed.returncode, 0, renamed.stderr)
        self.assertIn("zone", renamed.stdout)
        applied = self.run_plain("migration-rename", "shop.eng", "orders", "area", "zone", text=True)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        with closing(sqlite3.connect(self.home / "shop.db")) as con:
            self.assertEqual(con.execute("SELECT zone FROM orders").fetchall(), [("North",)])
        preview = self.run_plain("migration-preview", "shop.eng", text=True)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn("courier", preview.stdout)
        self.assert_nothing_left()

    def test_edition_migration(self):
        (self.home / "old.eng").write_text("set true to 7.\nsay true.\n", encoding="utf-8")
        done = self.run_plain("migrate-edition", "old.eng", "--from", "2026", "--to", "2027", "--write", "new", text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("plaintruthflag", (self.home / "new/old.eng").read_text(encoding="utf-8"))
        self.assert_nothing_left()

    def test_debug_adapter(self):
        body = json.dumps({"seq": 1, "type": "request", "command": "initialize", "arguments": {}}).encode()
        done = self.run_plain("dap", input=b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
        self.assertIn(b'"command": "initialize"', done.stdout.replace(b'":"', b'": "'), done.stderr)
        self.assert_nothing_left()


if __name__ == "__main__":
    unittest.main()
