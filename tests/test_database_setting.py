"""The address of a database can come from the environment: the setting "DATABASE_URL"."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = os.environ.get("PLAIN_TRANSPORT_BIN", str(ROOT / "compiler-rs/target/release/plain"))
ENGC = [sys.executable, str(ROOT / "engc.py")]
QUERY = '''run the query "select ? as word" on the setting "PLACE" with "yes" and remember the rows as rows.
say rows.
'''
APP = '''a note has a body.
a pen has a body (text).
the app has accounts in the database the setting "PLACE".
the app keeps notes and pens in the database the setting "PLACE".
on the "Home" screen
  show a heading "Home".
  show a button "Add".
that's all.
when someone taps "Add"
  add a new note with body "x" to the notes.
that's all.
test "A note is kept"
  open the "Home" screen.
  tap "Add".
  expect (the number of items in the notes) to be 1.
that's all.
'''


class DatabaseSetting(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def both(self, command, source, **env):
        path = self.folder / "program.eng"
        path.write_text(source, encoding="utf-8")
        ran = [subprocess.run([*start, command, str(path)], cwd=self.folder, env=dict(os.environ, **env), capture_output=True,
                              text=True, timeout=120) for start in (ENGC, [RUST])]
        self.assertEqual((ran[0].returncode, ran[0].stdout), (ran[1].returncode, ran[1].stdout))
        self.assertEqual(ran[0].stderr, ran[1].stderr)
        return ran[0]

    def test_a_query(self):
        self.assertEqual(json.loads(self.both("run", QUERY, PLACE="kept.db").stdout), [{"word": "yes"}])
        self.assertTrue((self.folder / "kept.db").exists())

    def test_without_the_setting_nothing_runs(self):
        env = {k: v for k, v in os.environ.items() if k != "PLACE"}
        (self.folder / "program.eng").write_text('say "first".\n' + QUERY, encoding="utf-8")
        for start in (ENGC, [RUST]):
            ran = subprocess.run([*start, "run", "program.eng"], cwd=self.folder, env=env, capture_output=True, text=True, timeout=120)
            self.assertNotEqual(ran.returncode, 0)
            self.assertIn("Missing settings: PLACE.", ran.stdout + ran.stderr)
            self.assertNotIn("first", ran.stdout)

    def test_lists_and_accounts(self):
        self.assertIn('in the database (the setting "PLACE")', self.both("explain", APP).stdout)
        self.assertEqual(self.both("ir", APP).returncode, 0)
        self.assertEqual(self.both("test", APP, PLACE="kept.db").returncode, 0)

    def test_what_is_refused(self):
        for source, said in (
                ('set place to the setting "PLACE".\nrun the query "select 1" on place.\n', "database address"),
                ('run the query (the setting "PLACE") on "x.db".\n', "Use a setting directly"),
                ('the app keeps notes in the database the setting.\non the "Home" screen\n  show a heading "Home".\n'
                 "that's all.\n", "Write it like"),
                ('a note has a body.\nthe app keeps notes in the database the setting "PLACE".\n'
                 'the app declares an index for "notes" on "body".\non the "Home" screen\n  show a heading "Home".\n'
                 "that's all.\n", "ordinary SQLite database")):
            with self.subTest(source=source):
                ran = self.both("ir", source)
                self.assertNotEqual(ran.returncode, 0)
                self.assertIn(said, ran.stdout + ran.stderr)


if __name__ == "__main__":
    unittest.main()
