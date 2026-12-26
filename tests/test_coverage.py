"""plain test --coverage: one report for apps, functions and folders, the same from both compilers."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
NATIVE = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain")).resolve()

HELPER = """to find the half of a number
  give back the number divided by 2.
that's all.
to greet someone, say "Hi," and then someone.
"""
UNIT = """use "helper.eng".
to find the grade of a number
  if the number is more than 10
    give back "big".
  otherwise, if the number is less than 0, give back "negative".
  set answer to "small".
  try to say 1 divided by the number, and if that fails, say "none".
  repeat 2 times: set answer to answer and then "!".
  give back answer if the number is more than 3.
  give back "tiny".
that's all.
say "start".
test "Small": expect the grade of 5 to be "small!!".
test "Big": expect the grade of 50 to be "big".
test "Half": expect the half of 8 to be 4.
"""
APP = """the app is called "Notes".
the navigation bar has "Home" and "Add".
the app keeps notes.
a note has a name.

to find the size of a text, give back the number of letters in the text.

on the "Home" screen
  show a heading "Home".
  if the notes are empty, say "Nothing yet".
  for every note in the notes, show a card with the name of note.
that's all.

on the "Add" screen
  show a text box "Name" as their entry, required.
  show a button "Save".
that's all.

when someone taps "Save"
  if their entry is "no"
    show a popup "Not that.".
  otherwise
    add a new note with name their entry to the notes.
    go to the "Home" screen.
  that's all.
that's all.

test "It keeps a note"
  open the "Add" screen.
  fill their entry with "Milk".
  tap "Save".
  expect the screen to show "Milk".
that's all.
test "Home": expect the screen to show "Nothing yet".
"""


class Coverage(unittest.TestCase):
    compiler = [sys.executable, "-B", str(ROOT / "engc.py")]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        for name, source in (("helper.eng", HELPER), ("unit.eng", UNIT), ("app.eng", APP.replace("the size of", "the span of"))):
            (self.folder / name).write_text(source, encoding="utf-8")

    def run_tests(self, *args, code=0, workers="1"):
        ran = subprocess.run([*self.compiler, "test", *args], cwd=self.folder, capture_output=True, encoding="utf-8", timeout=60,
                             env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1", PLAIN_TEST_WORKERS=workers))
        self.assertEqual((ran.returncode, ran.stderr if not code else ""), (code, ""), ran.stdout + ran.stderr)
        return ran.stdout if not code else ran.stdout + ran.stderr

    UNIT_REPORT = ["Coverage: 9 of 11 lines, 4 of 6 branches.",
                   "  helper.eng:4 never ran.",
                   '  unit.eng:5 the "if" was never true.',
                   '  unit.eng:9 the "if" was never false.',
                   "  unit.eng:10 never ran."]
    APP_MISSED = ["  app.eng:6 never ran.", '  app.eng:20 the "if" was never true.', "  app.eng:21 never ran."]

    def test_functions(self):
        plain = self.run_tests("unit.eng").splitlines()
        self.assertEqual(plain[-1], "3 tests, 3 passed, 0 failed.")
        for workers in ("1", "3"):
            out = self.run_tests("unit.eng", "--coverage", "coverage.info", workers=workers).splitlines()
            self.assertEqual(out, plain + self.UNIT_REPORT)
            self.assertEqual((self.folder / "coverage.info").read_text(encoding="utf-8"), "\n".join([
                "TN:", "SF:helper.eng", "BRF:0", "BRH:0", "DA:2,1", "DA:4,0", "LF:2", "LH:1", "end_of_record",
                "TN:", "SF:unit.eng",
                "BRDA:3,0,0,1", "BRDA:3,0,1,1", "BRDA:5,0,0,0", "BRDA:5,0,1,1", "BRDA:9,0,0,1", "BRDA:9,0,1,0", "BRF:6", "BRH:4",
                *(f"DA:{line},{int(line != 10)}" for line in (3, 4, 5, 6, 7, 8, 9, 10, 12)), "LF:9", "LH:8", "end_of_record", ""]))

    def test_app_and_a_whole_folder(self):
        for workers in ("1", "2"):
            out = self.run_tests("app.eng", "--coverage", workers=workers).splitlines()
            self.assertEqual(out, ["PASS It keeps a note", "PASS Home", "2 tests, 2 passed, 0 failed.",
                                   "Coverage: 13 of 15 lines, 3 of 4 branches.", *self.APP_MISSED])
        for args in (["--coverage"], ["--coverage", "."], [".", "--coverage"]):
            out = self.run_tests(*args).splitlines()
            self.assertEqual(out[-9:], ["2 test files, 2 passed, 0 failed.", "Coverage: 22 of 26 lines, 7 of 10 branches.",
                                        *self.APP_MISSED, *self.UNIT_REPORT[1:]])

    def test_failed_and_stopped_tests_still_count(self):
        (self.folder / "stop.eng").write_text(
            'to find the result of a number\n  if the number is 1\n    say "before".\n    fail with "No".\n  that\'s all.\n'
            '  give back 1.\nthat\'s all.\ntest "Fails": expect the result of 1 to be 1.\n', encoding="utf-8")
        out = self.run_tests("stop.eng", "--coverage", code=1)
        self.assertIn("FAIL Fails", out)
        self.assertIn('Coverage: 3 of 4 lines, 1 of 2 branches.\n  stop.eng:2 the "if" was never false.\n  stop.eng:6 never ran.\n', out)

    def test_mocked_files_do_not_count(self):
        (self.folder / "stub.eng").write_text("to find the half of a number\n  set x to 1.\n  give back 7.\nthat's all.\n", encoding="utf-8")
        (self.folder / "mocked.eng").write_text('use "helper.eng".\nsay "on".\n\ntest "Stubbed": expect the half of 8 to be 7.\n', encoding="utf-8")
        flags = ["--mock", json.dumps([["Stubbed", "helper.eng", "stub.eng"]]), "--coverage"]
        self.assertEqual(self.run_tests("mocked.eng", *flags).splitlines()[-1], "Coverage: 1 of 1 lines, 0 of 0 branches.")

    def test_refusals(self):
        self.assertIn("Use --coverage without --property.", self.run_tests("unit.eng", "--coverage", "--property", code=1))
        self.assertIn("I couldn't write the coverage to missing/x.info.", self.run_tests("unit.eng", "--coverage", "missing/x.info", code=1))


@unittest.skipUnless(NATIVE.is_file(), "build the release compiler first")
class NativeCoverage(Coverage):
    compiler = [str(NATIVE)]


if __name__ == "__main__":
    unittest.main()
