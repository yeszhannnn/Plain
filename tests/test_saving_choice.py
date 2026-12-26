"""A choice that saves at once: the rule behind it changes only what this visitor is shown, and takes back a refused change."""
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from urllib.parse import urlencode
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TRANSPORT_BIN", ROOT / "compiler-rs/target/release/plain"))
REFERENCE = [sys.executable, str(ROOT / "engc.py")]

APP = """the app is called "Work".
the app has accounts with the roles "admin" and "member".
the app keeps tasks in the database "work.db".
the app declares a unique index for "tasks" on "slot".
only someone signed in can open the "Tasks" screen.
only someone whose role is "admin" can open the "Task" screen.
a task has a code, a state, a slot and a note.

if the tasks are empty
  add a new task with code "T 1/é", state "Open", slot "1" and note "" to the tasks.
  add a new task with code "T-2", state "Odd <b>", slot "2" and note "" to the tasks.
  add a new task with code "T-3", state "Hidden", slot "3" and note "" to the tasks.
that's all.

when someone opens the app
  set their theme to "Light".
that's all.

on the "Home" screen
  say their theme.
  show a choice "Theme" of "Light" and "Dark" as their theme, saving at once.
that's all.

on the "Tasks" screen
  show a heading "Tasks".
  for every task in the tasks where the state of task is not "Hidden"
    show a choice "State" of "Open", "Done" and "Stuck" as the state of task by its code, saving at once.
    if their role is "admin", show a choice "Slot" of "1", "2" and "3" as the slot of task by its code, saving at once.
  that's all.
  say the note of item 1 of the tasks.
that's all.

when someone changes "State"
  set the note of task to "changed by" and then their email.
  if the state of task is "Stuck", fail with "Say why it is stuck first.".
that's all.

on the "Task" screen for a task in the tasks by its code
  show a heading the code of task.
  show a choice "State" of "Open" and "Done" as the state of task, saving at once.
that's all.
"""


class Visitor:
    def __init__(self, site):
        self.site = site
        self.web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def open(self, path, form=None, **headers):
        data = urlencode(form).encode() if form is not None else None
        try:
            with self.web.open(urllib.request.Request(self.site + path, data, headers), timeout=20) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as err:
            with err:
                return err.code, err.read().decode()

    def token(self, screen="/home"):
        return re.search(r'name="_csrf" value="([^"]+)"', self.open(screen)[1])[1]

    def sign_up(self, email):
        self.open("/tap/create-account", {"f-newemail": email, "f-newpassword": "long enough", "_csrf": self.token("/sign-up"),
                                          "_back": "/sign-up"})

    def save(self, path, place, key, value):
        status, body = self.open(path, {"place": place, "key": key, "value": value}, **{"X-Plain-CSRF": self.token()})
        return status, json.loads(body)


class SavingChoice(unittest.TestCase):
    def ways(self):
        yield "interpreter"
        if shutil.which("clang"):
            yield REFERENCE
            if RUST.is_file():
                yield [str(RUST)]

    def test_saves(self):
        for way in self.ways():
            with self.subTest(way=way), tempfile.TemporaryDirectory() as folder:
                self.saves(Path(folder), way)

    def saves(self, folder, way):
        (folder / "work.eng").write_text(APP, encoding="utf-8")
        env = dict(os.environ, PORT="0", PLAIN_RATE_LIMIT="0", PLAIN_NO_UPDATE_CHECK="1", NO_PROXY="*", no_proxy="*")
        command = [*REFERENCE, "run", "work.eng"]
        if way != "interpreter":
            command = [str(folder / "work")]
            subprocess.run([*way, "build", "work.eng", "-o", command[0]], cwd=folder, check=True, capture_output=True, timeout=120)
        with open(folder / "log", "w+", encoding="utf-8") as log:
            proc = subprocess.Popen(command, cwd=folder, env=env, stdout=log, stderr=log)
            try:
                for _ in range(200):
                    found = re.search(r"running at (http://localhost:\d+)", (folder / "log").read_text(encoding="utf-8"))
                    if found or proc.poll() is not None:
                        break
                    time.sleep(0.05)
                self.assertTrue(found, (folder / "log").read_text(encoding="utf-8"))
                self.visits(found[1], folder)
            finally:
                proc.terminate()
                proc.wait(timeout=20)

    def visits(self, site, folder):
        rows = lambda: sqlite3.connect(folder / "work.db").execute('select code, state, slot, note from tasks order by _order').fetchall()
        ok, no = (200, {"saved": True}), (409, {"saved": False, "why": ""})

        # a value of the visitor: only theirs
        ana, bob = Visitor(site), Visitor(site)
        self.assertIn('<div class="saving" data-save="/home" data-place="1" data-key="" data-name="theme"><label>Theme<select autocomplete="off">'
                      "<option selected>Light</option><option>Dark</option></select></label>", ana.open("/home")[1])
        self.assertEqual(ana.save("/home", "1", "", "Dark"), ok)
        self.assertIn("<p>Dark</p>", ana.open("/home")[1])
        self.assertIn("<p>Light</p>", bob.open("/home")[1])
        for wrong in (("1", "", "Pink"), ("2", "", "Light"), ("1", "x", "Light"), ("", "", "Light")):
            self.assertEqual(ana.save("/home", *wrong), no)
        self.assertEqual(ana.open("/home", {"place": "1", "key": "", "value": "Light"})[0], 403)      # without the token

        # a screen for someone signed in: the same guard
        self.assertEqual(ana.save("/tasks", "1", "T-2", "Done"), no)
        ana.sign_up("ana@example.com")
        bob.sign_up("bob@example.com")
        page = bob.open("/tasks")[1]
        self.assertIn('<option value="" selected disabled>Odd &lt;b&gt;</option><option>Open</option>', page)
        self.assertIn('data-key="T 1/é"', page)
        self.assertNotIn("Slot", page)
        self.assertEqual(bob.save("/tasks", "1", "T-2", "Done"), ok)
        self.assertEqual(rows()[1], ("T-2", "Done", "2", "changed by bob@example.com"))
        self.assertEqual(ana.save("/tasks", "1", "T 1/é", "Done"), ok)
        self.assertIn("changed by ana@example.com", ana.open("/tasks")[1])

        # what the visitor isn't shown can't be changed: another's choice, a thing that is left out
        self.assertEqual(bob.save("/tasks", "2", "T-2", "3"), no)
        self.assertEqual(ana.save("/tasks", "1", "T-3", "Open"), no)
        self.assertEqual(ana.save("/tasks", "1", "T-9", "Open"), no)

        # a refusal takes everything back, whether the program or the database says no
        before = rows()
        self.assertEqual(ana.save("/tasks", "1", "T-2", "Stuck"), (409, {"saved": False, "why": "Say why it is stuck first."}))
        status, answer = ana.save("/tasks", "2", "T-2", "1")
        self.assertEqual((status, answer["saved"]), (409, False))
        self.assertIn("already in use", answer["why"])
        self.assertEqual(rows(), before)
        self.assertNotIn("Stuck</option></select></label><output aria-live=\"polite\"></output></div><p>Stuck", ana.open("/tasks")[1])
        self.assertIn("<option selected>Done</option>", ana.open("/tasks")[1])
        self.assertEqual(ana.save("/tasks", "2", "T-2", "2"), ok)

        # the screen for one thing
        self.assertIn('data-save="/task/T%201%2F%C3%A9"', ana.open("/task/T%201%2F%C3%A9")[1])
        self.assertEqual(ana.save("/task/T%201%2F%C3%A9", "1", "T 1/é", "Open"), ok)
        self.assertEqual(rows()[0][:2], ("T 1/é", "Open"))
        self.assertEqual(bob.save("/task/T-2", "1", "T-2", "Open"), no)
        self.assertEqual(ana.save("/task/T-2", "1", "T 1/é", "Done"), no)

    def test_sentences(self):
        app = """the app keeps tasks.
a task has a code and a state.
to show a row for a task
  {part}
that's all.
on the "Home" screen
  for every task in the tasks
    {screen}
    show a row for task.
  that's all.
that's all.
{rule}
"""
        good = 'show a choice "State" of "A" and "B" as the state of task by its code, saving at once.'
        cases = [
            ("say 1.", good.replace(" by its code", ""), "", "Say which field is different for each task"),
            ("say 1.", good.replace("its code", "its size"), "", 'There is no field "size"'),
            (good, "say 1.", "", "is shown right on a screen"),
            ("say 1.", good.replace("the state of task by its code", "5"), "", "changes a field of one thing or a value of the visitor"),
            ("say 1.", good, 'when someone changes "Stat", add 1 to counted.', 'There is no choice "Stat" that saves at once. Did you mean "State"?'),
            ("say 1.", good, 'when someone changes "State", go to the "Home" screen.', "works after a tap"),
            ("say 1.", good, 'when someone changes "State", set counted to 1.\nwhen someone changes "State", set counted to 1.', "is written twice"),
        ]
        compilers = [REFERENCE] + ([[str(RUST)]] if RUST.is_file() else [])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "t.eng"
            for part, screen, rule, message in cases:
                path.write_text("set counted to 0.\n" + app.format(part=part, screen=screen, rule=rule), encoding="utf-8")
                said = [subprocess.run([*c, "check", path], capture_output=True, text=True, timeout=30) for c in compilers]
                self.assertIn(message, said[0].stderr + said[0].stdout)
                self.assertEqual((said[0].returncode, said[0].stdout, said[0].stderr), (said[-1].returncode, said[-1].stdout, said[-1].stderr))
            path.write_text(APP, encoding="utf-8")
            both = [subprocess.run([*c, "ir", path], check=True, capture_output=True, timeout=30).stdout for c in compilers]
            self.assertEqual(both[0], both[-1])


if __name__ == "__main__":
    unittest.main()
