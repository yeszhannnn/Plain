"""Keep SQLite identifier semantics when planning reference schema changes."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from engc import compile_source
from plainc.interpreter import Interpreter


class KeptSQLiteIdentifiers(unittest.TestCase):
    def test_existing_ascii_column_and_distinct_unicode_columns(self):
        app = compile_source("say 1.\n", "case.eng")
        vm = Interpreter(app.prog, app.types)
        upper, lower = "\u00c5", "\u00e5"
        with tempfile.TemporaryDirectory() as directory:
            file = str(Path(directory) / "items.db")
            with closing(sqlite3.connect(file, isolation_level=None)) as db:
                db.execute(f'CREATE TABLE ItEmS (_ID INTEGER PRIMARY KEY, _OrDeR REAL, TIER, "{upper}")')
                db.execute("INSERT INTO items VALUES (7, 1, 'old', 'legacy')")
                db.execute(f'CREATE TABLE "{upper}" (_id INTEGER PRIMARY KEY, _order REAL)')
                self.assertEqual(vm.db_rows(file, lower), "")
                before = Path(file).read_bytes()
                raw = vm.db_rows(file, "items")
                self.assertEqual(json.loads(raw), [{"TIER": "old", upper: "legacy"}])
                vm.db_keep(file, "items", raw)
                self.assertEqual(Path(file).read_bytes(), before)
                same = {"TIER": "same", upper: "legacy", lower: "distinct", "extra": 42}
                vm.db_keep(file, "items", json.dumps([same], ensure_ascii=False))
                self.assertEqual(db.execute("SELECT TIER FROM items").fetchone(), ("same",))
                vm.db_keep(file, "items", '[{"tier":"new"}]')
                row = db.execute(f'SELECT _id,tier,"{upper}","{lower}",extra FROM items').fetchone()
                self.assertEqual(row, (7, "new", "legacy", "distinct", 42))
                names = [item[1] for item in db.execute("PRAGMA table_info(items)")]
                self.assertEqual(names, ["_ID", "_OrDeR", "TIER", upper, lower, "extra"])

    def test_failed_reload_preserves_cached_identity(self):
        app = compile_source("say 1.\n", "case.eng")
        vm = Interpreter(app.prog, app.types)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "items.db"
            backup = path.with_suffix(".bak")
            file = str(path)
            with closing(sqlite3.connect(file, isolation_level=None)) as db:
                db.execute("CREATE TABLE items (_id INTEGER PRIMARY KEY, _order REAL, name TEXT)")
                db.execute("INSERT INTO items VALUES (41, 1, 'old')")
            raw = vm.db_rows(file, "items")
            vm.db_keep(file, "items", raw)
            path.rename(backup)
            path.mkdir()
            try:
                from plainc.interpreter import EngError
                with self.assertRaises(EngError):
                    vm.db_rows(file, "items")
            finally:
                path.rmdir()
                backup.rename(path)
            vm.db_keep(file, "items", '[{"name":"new"}]')
            with closing(sqlite3.connect(file)) as db:
                self.assertEqual(db.execute("SELECT _id,name FROM items ORDER BY _id").fetchall(),
                                 [(41, "new")])

    def test_ignored_writes_are_not_reported_as_saved(self):
        from plainc.interpreter import EngError
        app = compile_source("say 1.\n", "case.eng")
        vm = Interpreter(app.prog, app.types)
        with tempfile.TemporaryDirectory() as directory:
            file = str(Path(directory) / "items.db")
            with closing(sqlite3.connect(file, isolation_level=None)) as db:
                db.execute("CREATE TABLE items (_id INTEGER PRIMARY KEY, _order REAL, name TEXT)")
                db.execute("INSERT INTO items VALUES (41, 1, 'old')")
                vm.db_keep(file, "items", vm.db_rows(file, "items"))
                cases = (
                    ("UPDATE", [(41, "old")], '[{"name":"new"}]', [(41, "new")]),
                    ("INSERT", [(41, "new")], '[{"name":"new"},{"name":"extra"}]', [(41, "new"),(42,"extra")]),
                    ("DELETE", [(41, "new"),(42,"extra")], '[{"name":"new"}]', [(41, "new")]),
                )
                for operation, before, requested, expected in cases:
                    with self.subTest(operation=operation):
                        db.execute(f"CREATE TRIGGER stopper BEFORE {operation} ON items BEGIN SELECT RAISE(IGNORE); END")
                        try:
                            with self.assertRaises(EngError):
                                vm.db_keep(file, "items", requested)
                            self.assertEqual(db.execute("SELECT _id,name FROM items ORDER BY _id").fetchall(), before)
                        finally:
                            db.execute("DROP TRIGGER stopper")
                        vm.db_keep(file, "items", requested)
                        self.assertEqual(db.execute("SELECT _id,name FROM items ORDER BY _id").fetchall(), expected)

                db.execute("CREATE TABLE journal (_id INTEGER PRIMARY KEY, _order REAL, name TEXT)")
                db.execute("INSERT INTO journal VALUES (71, 1, 'old')")
                vm.db_keep(file, "journal", vm.db_rows(file, "journal"))
                db.execute("CREATE TRIGGER stopper BEFORE UPDATE ON journal BEGIN SELECT RAISE(IGNORE); END")
                requested = '[{"name":"paired"}]'
                with self.assertRaises(EngError):
                    vm.db_keep_all([(file, "items", requested), (file, "journal", requested)])
                self.assertEqual(db.execute("SELECT _id,name FROM items").fetchall(), [(41,"new")])
                self.assertEqual(db.execute("SELECT _id,name FROM journal").fetchall(), [(71,"old")])
                db.execute("DROP TRIGGER stopper")
                vm.db_keep_all([(file, "items", requested), (file, "journal", requested)])
                self.assertEqual(db.execute("SELECT _id,name FROM items").fetchall(), [(41,"paired")])
                self.assertEqual(db.execute("SELECT _id,name FROM journal").fetchall(), [(71,"paired")])
