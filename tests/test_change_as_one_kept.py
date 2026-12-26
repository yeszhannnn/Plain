"""A change made as one over two kept lists is one transaction, and the database can refuse it."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))
sys.path.insert(0, str(ROOT))
from plainc.app_tests import Visitor

SOURCE = ROOT / "tests/fixtures/change_as_one.eng"
MODES = ["interpreter", "native", *(["native, Rust"] if RUST.is_file() else [])]
ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("PLAIN_")},
       "PLAIN_NO_UPDATE_CHECK": "1", "PLAIN_WEB_EXIT_AFTER": "1000", "PLAIN_LOG_LEVEL": "off"}
SQL = """
CREATE TABLE deliveries(_id INTEGER PRIMARY KEY, _order REAL NOT NULL, courier TEXT);
INSERT INTO deliveries VALUES(1,1,'Unassigned');
CREATE TABLE journals(_id INTEGER PRIMARY KEY, _order REAL NOT NULL, entry TEXT);
CREATE TABLE audit(courier TEXT);
CREATE TRIGGER audit_delivery AFTER UPDATE ON deliveries BEGIN
  INSERT INTO audit VALUES(new.courier);
END;
CREATE TRIGGER reject_journal BEFORE INSERT ON journals WHEN new.entry='bad' BEGIN
  SELECT CASE WHEN (SELECT courier FROM deliveries WHERE _id=1) != 'Rejected Courier'
    THEN RAISE(FAIL,'assignment was not staged before the rejected journal') END;
  SELECT RAISE(FAIL,'journal rejected');
END;
CREATE TRIGGER require_assignment BEFORE INSERT ON journals WHEN new.entry='good'
 AND (SELECT courier FROM deliveries WHERE _id=1) != 'Successful Courier' BEGIN
  SELECT RAISE(FAIL,'assignment and journal were not written in order');
END;
"""


@contextmanager
def app(command, folder):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with subprocess.Popen(command, cwd=folder, env={**ENV, "PORT": str(port)}, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL) as process:
        try:
            visitor = Visitor(port)
            for _ in range(200):
                try:
                    visitor.open("/home")
                    break
                except OSError:
                    time.sleep(0.05)
            yield visitor
        finally:
            process.kill()


def command_for(mode, source, folder):
    compiler = [str(RUST)] if "Rust" in mode else [sys.executable, str(ROOT / "engc.py")]
    if mode == "interpreter":
        return [*compiler, "run", str(source)]
    subprocess.run([*compiler, "build", str(source), "-o", f"{folder}/app"], check=True, capture_output=True)
    return [f"{folder}/app"]


def rows(folder, *queries):
    with closing(sqlite3.connect(folder / "dispatch.db")) as db:
        return [[row[0] for row in db.execute(q)] for q in queries]


class ChangeAsOne(unittest.TestCase):
    def test_the_database_refuses_all_of_it_and_the_rule_can_say_so(self):
        everything = "SELECT courier FROM deliveries", "SELECT entry FROM journals", "SELECT courier FROM audit"
        for mode in MODES:
            with self.subTest(mode), tempfile.TemporaryDirectory() as name:
                folder = Path(name)
                with closing(sqlite3.connect(folder / "dispatch.db")) as db:
                    db.executescript(SQL)
                command = command_for(mode, SOURCE, folder)
                for _ in range(2):                              # a restart finds the same
                    with app(command, folder) as visitor:
                        visitor.open("/tap/reject", {"_back": "/home"})
                        self.assertIn("database: Unassigned", visitor.page)
                        self.assertIn("journal rejected", visitor.page)
                        self.assertNotIn("Rejected Courier", visitor.page)
                        # The audit table would show an early commit that a later write took back.
                        self.assertEqual(rows(folder, *everything), [["Unassigned"], [], []])
                with app(command, folder) as visitor:
                    visitor.open("/tap/assign", {"_back": "/home"})
                    self.assertIn("Successful Courier", visitor.page)
                    self.assertEqual(rows(folder, *everything), [["Successful Courier"], ["good"], ["Successful Courier"]])
                with app(command, folder) as visitor:
                    self.assertIn(">good<", visitor.page)

    def test_lists_with_unique_indexes_change_together(self):
        source = """the app is called "Shop".
a buyer has an email and paid (number).
a payment has a number (number) and an email.
the app keeps buyers in the database "dispatch.db".
the app keeps payments in the database "dispatch.db".
the app declares a unique index for "payments" on "number".
add a new buyer with email "ana@example.test", paid 0 to the buyers.
to charge a buyer for a sum
  do the following as one change.
    add the sum to the paid of the buyer.
    add a new payment with number the sum, email the email of the buyer to the payments.
  that's all.
that's all.
every 1 second, set the paid of item 1 of the buyers to the paid of item 1 of the buyers.
on the "Home" screen
  show a heading "Paid".
  for every buyer in the buyers, say the paid of buyer.
  show a button "Pay".
  show a button "Try".
that's all.
when someone taps "Pay"
  charge item 1 of the buyers for 5.
that's all.
when someone taps "Try"
  try to charge item 1 of the buyers for 5, and if that fails, show a popup (the error kind and then "!" and then the paid of item 1 of the buyers).
  add 1 to the paid of item 1 of the buyers.
that's all.
"""
        for mode in MODES:
            with self.subTest(mode), tempfile.TemporaryDirectory() as name:
                folder = Path(name)
                (folder / "shop.eng").write_text(source, encoding="utf-8")
                now = lambda: rows(folder, "SELECT paid FROM buyers", "SELECT number FROM payments")
                with app(command_for(mode, folder / "shop.eng", folder), folder) as visitor:
                    visitor.open("/tap/pay", {"_back": "/home"})
                    self.assertEqual(now(), [[5], [5]])
                    visitor.open("/tap/pay", {"_back": "/home"})
                    self.assertIn("This number is already in use.", visitor.page)
                    self.assertEqual(now(), [[5], [5]])
                    visitor.open("/tap/try", {"_back": "/home"})
                    self.assertIn("unique! 5", visitor.page.replace("unique!5", "unique! 5"))
                    self.assertEqual(now(), [[6], [5]])
                    time.sleep(1.5)                             # the job on a schedule runs meanwhile
                    self.assertEqual(now(), [[6], [5]])


if __name__ == "__main__":
    unittest.main()
