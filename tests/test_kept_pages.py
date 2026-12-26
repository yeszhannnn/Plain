"""Rows an app keeps are compared with the database after a rule that may change them, not on every page."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))
sys.path.insert(0, str(ROOT))

MODES = ["interpreter", "native", *(["native, Rust"] if RUST.is_file() else [])]
APP = """the app is called "Kept".
the navigation bar has "Home" and "Edit".
a parcel has a code and grams (number).
the app keeps parcels in the database "kept.db".
{index}
to weigh a parcel, add 1 to the grams of the parcel.
on the "Home" screen
  show a heading "Home".
  for every parcel in the parcels, show a card with the code of parcel and the grams of parcel.
that's all.
on the "Edit" screen
  show a heading "Edit".
  show a text box "Code" as their code.
  show a button "Add".
  show a button "Weigh".
  show a button "Break".
  show a button "Swap".
that's all.
when someone taps "Add"
  add a new parcel with code their code, grams 1 to the parcels.
that's all.
when someone taps "Weigh"
  for every parcel in the parcels, weigh parcel.
that's all.
when someone taps "Swap"
  set old to the code of item 1 of the parcels.
  set the code of item 1 of the parcels to the code of item 2 of the parcels.
  set the code of item 2 of the parcels to old.
that's all.
when someone taps "Break"
  add a new parcel with code "half", grams 1 to the parcels.
  say 1 divided by (the number of items in the parcels minus the number of items in the parcels).
that's all.
"""


class Visitor:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"
        self.open = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar())).open

    def get(self, path):
        with self.open(self.base + path, timeout=10) as r:
            return r.read().decode()

    def tap(self, name, page=False, **boxes):
        fields = {f"f-{box}": text for box, text in boxes.items()}
        fields["_csrf"] = re.search(r'name="_csrf" value="([^"]+)"', self.get("/edit"))[1]
        try:
            with self.open(f"{self.base}/tap/{name}", urllib.parse.urlencode(fields).encode(), timeout=10) as r:
                return r.read().decode() if page else r.status
        except urllib.error.HTTPError as e:
            return e.code


class KeptPages(unittest.TestCase):
    @contextmanager
    def site(self, mode, index=""):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "kept.eng"
            source.write_text(APP.format(index=index), encoding="utf-8")
            compiler = [str(RUST)] if "Rust" in mode else [sys.executable, str(ROOT / "engc.py")]
            command = [*compiler, "run", str(source)]
            if mode != "interpreter":
                subprocess.run([*compiler, "build", str(source), "-o", f"{folder}/kept"], check=True, capture_output=True)
                command = [f"{folder}/kept"]
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            env = {k: v for k, v in os.environ.items() if not k.startswith("PLAIN_")}
            env.update(PORT=str(port), PLAIN_WEB_EXIT_AFTER="1000", PLAIN_LOG_LEVEL="off")
            with subprocess.Popen(command, cwd=folder, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as p:
                try:
                    for _ in range(200):
                        try:
                            socket.create_connection(("127.0.0.1", port), 1).close()
                            break
                        except OSError:
                            time.sleep(0.05)
                    yield Visitor(port), lambda: self.rows(f"{folder}/kept.db")
                finally:
                    p.kill()

    @staticmethod
    def rows(file):
        with closing(sqlite3.connect(file)) as con:
            return con.execute('SELECT code, grams FROM parcels ORDER BY "_order"').fetchall()

    def test_every_change_is_written(self):
        for mode in MODES:
            with self.subTest(mode), self.site(mode) as (visitor, rows):
                self.assertEqual(visitor.tap("add", code="A"), 200)
                self.assertEqual(visitor.tap("add", code="B"), 200)
                visitor.get("/home")
                self.assertEqual(rows(), [("A", 1), ("B", 1)])
                self.assertEqual(visitor.tap("weigh"), 200)          # changed by a command of one's own
                self.assertEqual(rows(), [("A", 2), ("B", 2)])

    def test_a_tap_that_failed_halfway_is_written_by_the_next_page(self):
        for mode in MODES:
            with self.subTest(mode), self.site(mode) as (visitor, rows):
                self.assertEqual(visitor.tap("break"), 500)
                self.assertIn("half", visitor.get("/home"))
                self.assertEqual(rows(), [("half", 1)])

    def test_a_unique_index_undoes_a_refused_change(self):
        for mode in MODES:
            with self.subTest(mode), self.site(mode, 'the app declares a unique index for "parcels" on "code".') as (visitor, rows):
                self.assertEqual(visitor.tap("add", code="A"), 200)
                again = visitor.tap("add", page=True, code="A")
                self.assertIn("This code is already in use.", again)
                self.assertIn('value="A"', again)                    # what was typed is still there
                self.assertEqual(visitor.tap("break"), 500)
                page = visitor.get("/home")
                self.assertNotIn("half", page)
                self.assertEqual(rows(), [("A", 1)])
                self.assertEqual(visitor.tap("weigh"), 200)
                self.assertEqual(rows(), [("A", 2)])

    def test_two_things_can_exchange_their_unique_values(self):
        for mode in MODES:
            with self.subTest(mode), self.site(mode, 'the app declares a unique index for "parcels" on "code".') as (visitor, rows):
                for code in "AB":
                    self.assertEqual(visitor.tap("add", code=code), 200)
                self.assertEqual(visitor.tap("swap"), 200)
                self.assertEqual(rows(), [("B", 1), ("A", 1)])

    def test_pages_of_an_app_with_a_unique_index_run_at_the_same_time(self):
        from plainc.core import Handler, rule_body, rule_kinds, rule_temporaries
        from engc import compile_file
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "kept.eng"
            source.write_text(APP.format(index='the app declares a unique index for "parcels" on "code".'), encoding="utf-8")
            prog = compile_file(str(source)).prog
        kinds = rule_kinds(prog, rule_temporaries(prog))
        rules = {str(h.cond.args[1].value): (kind, h) for h, kind in zip((s for s in prog if isinstance(s, Handler)), kinds)}
        self.assertEqual({path: kind for path, (kind, _) in rules.items() if path.startswith("/tap/")},
                         {"/tap/add": 2, "/tap/weigh": 2, "/tap/break": 2, "/tap/swap": 2})
        self.assertLess(rules["/home"][0], 2)
        kind, home = rules["/home"]
        self.assertIsNot(rule_body(home, kind), home.body)


if __name__ == "__main__":
    unittest.main()
