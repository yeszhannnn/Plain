"""plain profile: the sentences and functions that take the processor time, in every kind of program."""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))
TOOLS = [[sys.executable, "-B", str(ROOT / "engc.py")]] + ([[str(RUST)]] if RUST.is_file() else [])
CHECKSUM = (ROOT / "bench/profile.eng").read_text(encoding="utf-8").partition("say the checksum")[0]
STEPS = """to find the steps of a start
  set n to start.
  set count to 0.
  while n is more than 1
    if n mod 2 is 0, set n to n divided by 2.
    otherwise set n to (3 times n) plus 1.
    add 1 to count.
  that's all.
  give back count.
that's all.
"""
ROW = re.compile(r" *([\d.]+)%  +([\d.]+)%  (.+)")


def read(report):
    """The head line, the sentences and the functions of a report: name -> (self, with calls)."""
    head, _, rest = report[report.index("Profile: "):].partition("\n")
    sentences, _, functions = rest.partition("   self  with calls  function\n")
    rows = [{m[3]: (float(m[1]), float(m[2])) for m in map(ROW.fullmatch, part.splitlines()) if m}
            for part in (sentences, functions)]
    return (head, *rows)


@unittest.skipUnless(os.name != "nt" and shutil.which("clang"), "needs native clang on Linux or macOS")
class Profile(unittest.TestCase):
    def profile(self, tool, source, *arguments, modules={}, code=0, name="case.eng"):
        with tempfile.TemporaryDirectory() as tmp:
            for file, text in {name: source, **modules}.items():
                Path(tmp, file).write_text(text, encoding="utf-8")
            done = subprocess.run([*tool, "profile", name, *arguments], cwd=tmp, capture_output=True, encoding="utf-8",
                                  env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"), timeout=90)
        self.assertEqual(done.returncode, code, done.stderr)
        return done

    def test_the_hot_sentence_its_function_and_the_calls(self):
        source = CHECKSUM + ("to find the paired checksum of a limit\n  set first to the checksum of limit.\n"
                             "  give back first plus the checksum of limit.\nthat's all.\n"
                             "say the paired checksum of 100000000.\n")
        for tool in TOOLS:
            with self.subTest(tool=tool[0]):
                head, sentences, functions = read(self.profile(tool, source).stderr)
                self.assertRegex(head, r"^Profile: [\d.]+ s of processor time, \d+ MB of memory at most\.$")
                self.assertGreater(sentences["case.eng:4"][0], 90)
                self.assertGreater(functions["find the checksum of a limit"][0], 90)
                own, everything = functions["find the paired checksum of a limit"]
                self.assertLess(own, 10)
                self.assertGreater(everything, 90)

    def test_a_function_that_calls_itself_is_counted_once(self):
        source = ("to find the fib of a number\n  if the number is less than 2, give back the number.\n"
                  "  give back the fib of (the number minus 1) plus the fib of (the number minus 2).\nthat's all.\n"
                  "say the fib of 38.\n")
        for tool in TOOLS:
            with self.subTest(tool=tool[0]):
                _, sentences, functions = read(self.profile(tool, source).stderr)
                for own, everything in [*sentences.values(), *functions.values()]:
                    self.assertLessEqual(own, everything)
                    self.assertLessEqual(everything, 100)
                self.assertGreater(functions["find the fib of a number"][1], 90)

    def test_waiting_costs_nothing(self):
        for tool in TOOLS:
            with self.subTest(tool=tool[0]):
                done = self.profile(tool, 'say "on".\nwait 1 second.\nsay "off".')
                self.assertEqual(done.stdout, "on\noff\n")
                self.assertLess(float(re.search(r"Profile: ([\d.]+) s", done.stderr)[1]), 0.5)
                self.assertIn("give the program more to do", done.stderr)

    def test_work_in_other_threads(self):
        source = STEPS + ("set starts to an empty list.\nfor every k from 1 to 500000, add (k times 7) to starts.\n"
                          "set counts to the steps of s for every s in starts, at the same time.\nsay the sum of counts.\n")
        for tool in TOOLS:
            with self.subTest(tool=tool[0]):
                done = self.profile(tool, source)
                _, sentences, functions = read(done.stderr)
                self.assertGreater(functions["find the steps of a start"][0], 50, done.stderr)
                self.assertGreater(sum(sentences.get(f"case.eng:{line}", (0, 0))[0] for line in (4, 5, 6, 7)), 50, done.stderr)

    def test_a_caught_failure_leads_back_to_the_function_that_caught_it(self):
        source = CHECKSUM + ('to refuse a limit\n  if the checksum of limit is more than 0, fail with "no".\nthat\'s all.\n'
                             "to survive a limit\n  try to refuse limit, and if that fails, say the error.\n"
                             "  say the checksum of (limit times 20).\nthat's all.\nsurvive 10000000.\n")
        for tool in TOOLS:
            with self.subTest(tool=tool[0]):
                done = self.profile(tool, source)
                self.assertTrue(done.stdout.startswith("no\n"))
                _, _, functions = read(done.stderr)
                self.assertGreater(functions["survive a limit"][1], 90, done.stderr)
                self.assertLess(functions.get("refuse a limit", (0, 0))[1], 40, done.stderr)

    def test_a_failure_keeps_its_message_and_status(self):
        for tool in TOOLS:
            with self.subTest(tool=tool[0]):
                done = self.profile(tool, 'say "before".\nfail with "unexpected case".\n', code=1)
                self.assertEqual(done.stdout, "before\n")
                self.assertTrue(done.stderr.startswith("case.eng, line 2:\nunexpected case\nProfile: "), done.stderr)

    def test_other_files_arguments_and_strange_names(self):
        name = "қазақ\u0085a\u2028b\u2029c.eng"
        source = 'use "library.eng".\nsay the arguments as json.\nsay the checksum of 100000000.\n'
        for tool in TOOLS:
            with self.subTest(tool=tool[0]):
                values = ("two words", "", "--profile", "--edition", "2027")
                done = self.profile(tool, source, *values, modules={"library.eng": CHECKSUM}, name=name)
                self.assertEqual(json.loads(done.stdout.splitlines()[0]), list(values))
                self.assertGreater(read(done.stderr)[1]["library.eng:4"][0], 90)
                done = self.profile(tool, CHECKSUM.replace("\n", " \n") + "say the checksum of 100000000.", name=name)
                self.assertGreater(read(done.stderr)[1]["қазақ?a?b?c.eng:4"][0], 90)

    def test_an_app_reports_when_it_is_stopped(self):
        source = ('the app is called "Hot".\n' + CHECKSUM + 'on the "Home" screen\n  show a heading "Hot".\n'
                  "  say the checksum of 60000000.\nthat's all.\n")
        for tool in TOOLS:
            with self.subTest(tool=tool[0]), tempfile.TemporaryDirectory() as tmp:
                Path(tmp, "case.eng").write_text(source, encoding="utf-8")
                with socket.socket() as s:
                    s.bind(("127.0.0.1", 0))
                    port = s.getsockname()[1]
                app = subprocess.Popen([*tool, "profile", "case.eng"], cwd=tmp, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.PIPE, text=True, start_new_session=True,
                                       env=dict(os.environ, PORT=str(port), PLAIN_NO_UPDATE_CHECK="1"))
                try:
                    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
                    until = time.monotonic() + 60
                    while True:
                        try:
                            self.assertIn("Hot", opener.open(f"http://127.0.0.1:{port}/", timeout=20).read().decode())
                            break
                        except OSError:
                            if time.monotonic() > until or app.poll() is not None:
                                raise
                            time.sleep(0.2)
                    os.killpg(app.pid, signal.SIGINT)       # as Ctrl+C in a terminal: to the whole group
                    report = app.communicate(timeout=20)[1]
                finally:
                    if app.poll() is None:
                        os.killpg(app.pid, signal.SIGKILL)
                        app.communicate()
                self.assertGreater(read(report)[2]["find the checksum of a limit"][0], 80, report)

    def test_a_program_stopped_in_the_middle_reports(self):
        source = "set n to 0.\nwhile n is at least 0\n  set n to (n plus 1) mod 1000.\nthat's all.\n"
        for tool in TOOLS:
            with self.subTest(tool=tool[0]), tempfile.TemporaryDirectory() as tmp:
                Path(tmp, "case.eng").write_text('say "ready".\nwait 1 millisecond.\n' + source, encoding="utf-8")
                program = subprocess.Popen([*tool, "profile", "case.eng"], cwd=tmp, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE, text=True, start_new_session=True,
                                           env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))
                try:
                    self.assertEqual(program.stdout.readline(), "ready\n")
                    time.sleep(0.5)
                    os.killpg(program.pid, signal.SIGINT)
                    report = program.communicate(timeout=20)[1]
                finally:
                    if program.poll() is None:
                        os.killpg(program.pid, signal.SIGKILL)
                        program.communicate()
                self.assertNotEqual(program.returncode, 0)
                self.assertGreater(read(report)[1]["case.eng:5"][0], 50, report)

    def test_an_ordinary_program_holds_none_of_it(self):
        for tool in TOOLS:
            with tempfile.TemporaryDirectory() as tmp:
                Path(tmp, "case.eng").write_text(CHECKSUM + "say the checksum of 5.", encoding="utf-8")
                ir = subprocess.run([*tool, "ir", "case.eng"], cwd=tmp, capture_output=True, text=True, timeout=30).stdout
                self.assertIn("@main", ir)
                self.assertNotIn("pl_frame", ir)
                self.assertNotIn("pl_sentences", ir)


if __name__ == "__main__":
    unittest.main()
