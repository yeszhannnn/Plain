"""Queries, an app's lists and its accounts in MySQL or MariaDB: the interpreter and the programs of both compilers.

    python3 tests/mysql_native.py --rust plain                                   starts its own MySQL server (mysqld)
    python3 tests/mysql_native.py --rust plain --server mysql://root@127.0.0.1:3306/mysql      uses a throwaway one
"""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT)]
from plainc import mysql  # noqa: E402
from test_sign_in import Visitor  # noqa: E402

ENGC = [sys.executable, str(ROOT / "engc.py")]
VALUES = r'''run the query "create table every_type (id bigint primary key, small tinyint, big bigint unsigned, share float, exact double, price decimal(20,4), named varchar(200), body longtext, day date, clock time(3), late datetime(6), noon datetime, y year, flag bit(9), raw varbinary(10), doc json, kind enum('a','b'), blank varchar(5))" on the setting "DB".
run the query "insert into every_type values (?, -5, 18446744073709551615, 0.1, ?, ?, ?, ?, '2026-12-26', '-25:00:01.5', '2026-12-26 10:11:12.000340', '2026-12-26 10:11:12', 2026, b'100000001', 'ab', '{\"a\": [1, 2.5, null]}', 'b', '')" on the setting "DB" with 1, 0.1, 1234.50 dollars, "O'Reilly «ё» 😀 \"x\"\n?" and ("long " repeated 3000 times).
run the query "insert into every_type (id) values (2)" on the setting "DB".
run the query "select * from every_type order by id" on the setting "DB" and remember the rows as rows.
say rows.
run the query "select id, ? as said, ? as yes from every_type where id = 7" on the setting "DB" with "x" and 1 and remember the rows as rows.
say rows.
try to run the query "insert into every_type (id) values (?)" on the setting "DB" with 1, and if that fails, say the error kind.
try to run the query "select ?" on the setting "DB", and if that fails, say the error.
try to run the query "select 1; select 2" on the setting "DB", and if that fails, say the error kind.
run the query "start transaction" on the setting "DB".
run the query "set @mine = 5" on the setting "DB".
run the query "select @mine as mine" on the setting "DB" and remember the rows as rows.
say rows.
run the query "insert into every_type (id, named) values (3, ?)" on the setting "DB" with "ещё «ё» 😀".
run the query "select small, named from every_type where id = 3" on the setting "DB" and remember the rows as rows.
say rows.
'''
FIRST = {"id": 1, "small": -5, "big": 18446744073709551615, "share": 0.1, "exact": 0.1, "price": 1234.5,
         "named": 'O\'Reilly «ё» 😀 "x"\n?', "body": "long " * 3000, "day": "2026-12-26", "clock": "-25:00:01.500000",
         "late": "2026-12-26 10:11:12.000340", "noon": "2026-12-26 10:11:12", "y": 2026, "flag": 257, "raw": None, "kind": "b", "blank": ""}
APP = '''the app is called "Notes".
a note has a body, a place (number), a share (decimal) and a kept (yes/no).
the app has accounts in the database the setting "DB".
the app keeps notes in the database the setting "DB".
on the "Home" screen
  show a heading "Notes".
  show a text box "Body" as their body.
  show a button "Add".
  show a button "Drop the first".
  for every note in the notes, show a card with (the body of note and then the place of note and then the share of note).
that's all.
when someone taps "Add"
  set their sure to 1 is 1.
  set their place to (the number of items in the notes) plus 1.
  add a new note with body their body, place their place, share 0.1 and kept their sure to the notes.
that's all.
when someone taps "Drop the first"
  set the notes to every note in the notes where the place of note is more than 1.
that's all.
'''
WRONG = ("mysql://", "mysql://localhost", "mysql://localhost:0/x", "mysql://localhost:70000/x", "mysql://localhost:a/x",
         "mysql://[::1/x", "mysql://localhost/x?what=1", "mysql://localhost/x?ssl-mode=maybe", "mysql://localhost/x?ssl-mode")


def check(ok, *said):
    if not ok:
        raise SystemExit("FAILED: " + " ".join(map(str, said)))


def own_server(folder):
    """A MySQL server of this test, on this computer only. The program is copied: AppArmor on Ubuntu ties it to its own folder."""
    found = os.environ.get("PLAIN_TEST_MYSQLD") or shutil.which("mysqld") or "/usr/sbin/mysqld"
    program, data, sock = folder / "server", folder / "data", folder / "s.sock"
    shutil.copy(found, program)
    common = [str(program), "--no-defaults", f"--datadir={data}", *(["--user=root"] if os.geteuid() == 0 else []),
              *(["--lc-messages-dir=" + os.environ["PLAIN_TEST_MYSQL_SHARE"]] if "PLAIN_TEST_MYSQL_SHARE" in os.environ else [])]
    with open(folder / "server.log", "w") as log:
        subprocess.run([*common, "--initialize-insecure"], stdout=log, stderr=log, check=True, timeout=120)
        server = subprocess.Popen([*common, f"--socket={sock}", "--port=0", "--skip-networking", "--mysqlx=OFF", "--secure-file-priv=NULL",
                                   f"--pid-file={folder / 'pid'}"], stdout=log, stderr=log)
    root = f"mysql://root@localhost/mysql?socket={sock}"
    for _ in range(300):
        if mysql.healthy(root):
            return server, root
        check(server.poll() is None, (folder / "server.log").read_text()[-2000:])
        time.sleep(0.1)
    raise SystemExit("FAILED: the server did not start: " + (folder / "server.log").read_text()[-2000:])


def program(way, rust, source, folder):
    path = folder / (way + ".eng")
    path.write_text(source, encoding="utf-8")
    if way == "interpreter":
        return [*ENGC, "run", str(path)]
    subprocess.run([*(ENGC if way == "reference" else [rust]), "build", str(path), "-o", str(folder / way)], check=True, capture_output=True, timeout=120)
    return [str(folder / way)]


class Way:
    """One way to run programs, with a database and an account of its own."""

    def __init__(self, way, rust, root, folder):
        self.way, self.rust, self.root, self.folder = way, rust, root, folder / way
        self.folder.mkdir()
        self.name = "plain_" + secrets.token_hex(6)
        self.password = "p@ss/w:" + secrets.token_hex(6)

    def sql(self, sql):
        return json.loads(mysql.query(self.root, sql, []))

    def run(self):
        self.sql(f"create database {self.name} character set utf8mb4")
        try:
            self.sql(f"create user '{self.name}'@'%' identified by '{self.password}'")
            self.sql(f"grant all on {self.name}.* to '{self.name}'@'%'")
            where = re.sub(r"//root(?::[^@]*)?@", f"//{self.name}:{self.password.replace('@', '%40').replace('/', '%2F')}@", self.root)
            self.env = dict(os.environ, DB=where.replace("/mysql", "/" + self.name, 1) if "/mysql?" in where else re.sub("/mysql$", "/" + self.name, where),
                            PORT="0", PLAIN_RATE_LIMIT="0", PLAIN_NO_UPDATE_CHECK="1")
            self.values()
            said = self.addresses()
            self.app()
            return said
        finally:
            self.sql(f"drop user if exists '{self.name}'@'%'")
            self.sql(f"drop database if exists {self.name}")

    def values(self):
        ran = subprocess.run(program(self.way, self.rust, VALUES, self.folder), env=self.env, capture_output=True, text=True, timeout=60)
        check(ran.returncode == 0, self.way, ran.stdout[-600:], ran.stderr)
        rows, none, kind, count, two, mine, later = ran.stdout.splitlines()
        first, second = json.loads(rows)
        doc = first.pop("doc")                          # MySQL has a JSON type, MariaDB keeps it as text
        check((json.loads(doc) if isinstance(doc, str) else doc) == {"a": [1, 2.5, None]}, doc)
        check(first == FIRST, self.way, first)
        check('"price": 1234.5000' in rows and second.pop("id") == 2 and set(second.values()) == {None}, self.way, second)
        check((none, kind, two) == ("[]", "database", "database"), self.way, none, kind, two)
        check(count == "The database said: The statement has 1 question marks and 0 values.", self.way, count)
        check(json.loads(mine) == [{"mine": None}], self.way, "the session was not reset:", mine)
        check(json.loads(later) == [{"small": None, "named": "ещё «ё» 😀"}], self.way, later)

    def addresses(self):
        run = program(self.way, self.rust, 'try to run the query "select 1" on the setting "DB", and if that fails, say the error.', self.folder)
        said = []
        for address in (*WRONG, self.env["DB"].replace("p%40ss", "wrong")):
            ran = subprocess.run(run, env=dict(self.env, DB=address), capture_output=True, text=True, timeout=30)
            check(ran.stdout.startswith("The database said: "), self.way, address, ran.stdout, ran.stderr)
            check("Write the address like" in ran.stdout or address not in WRONG, self.way, address, ran.stdout)
            said.append(ran.stdout.replace(self.name, "ana"))
        run = program(self.way, self.rust, 'run the query "show session status like \'Ssl_cipher\'" on the setting "DB" and remember the rows as rows.\n'
                                           "say rows.", self.folder)
        needs = self.env["DB"] + ("&" if "?" in self.env["DB"] else "?") + "ssl-mode=required"
        ran = subprocess.run(run, env=dict(self.env, DB=needs), capture_output=True, text=True, timeout=30)
        check(json.loads(ran.stdout)[0]["Value"] if ran.returncode == 0 else "Could not connect to MySQL" in ran.stderr + ran.stdout,
              self.way, "went on without TLS:", ran.stdout, ran.stderr)
        return said

    def start(self):
        log = self.folder / "log"
        with open(log, "w") as out:
            running = subprocess.Popen(self.command, env=self.env, stdout=out, stderr=out, cwd=self.folder)
        for _ in range(200):
            found = re.search(r"http://\S+?:(\d+)", log.read_text())
            if found:
                return running, Visitor(f"http://127.0.0.1:{found[1]}")
            check(running.poll() is None, self.way, log.read_text())
            time.sleep(0.05)
        raise SystemExit("FAILED: the app did not start: " + log.read_text())

    def app(self):
        self.command = program(self.way, self.rust, APP, self.folder)
        running, ana = self.start()
        try:
            ana.tap("/sign-up", "create-account", newemail="ana@example.com", newpassword="ana long enough")
            for body in ("one «ё» 😀", "it's `two` \"x\"", "three"):
                ana.tap("/", "add", body=body)
            before = self.connections()
            for _ in range(20):
                ana.tap("/", "add", body="four")
            if self.way != "interpreter":           # a program keeps its connection
                check(self.connections() & before, self.way, "opened new connections for every tap")
            for one in self.connections():
                self.sql(f"kill {one}")             # the server drops every connection: the next tap opens another
            time.sleep(1.1)
            ana.tap("/", "drop-the-first")
            check(ana.open("/health")[1].strip() == "ok", self.way, "/health")
        finally:
            running.terminate()
            running.wait(timeout=20)
        kept = [json.loads(r["_plain_row"]) if isinstance(r["_plain_row"], str) else r["_plain_row"]
                for r in self.sql(f"select _plain_row from {self.name}.notes order by _order")]
        check(len(kept) == 22 and kept[0] == {"body": "it's `two` \"x\"", "place": 2, "share": 0.1, "kept": True}, self.way, kept[:2])
        running, ana = self.start()
        try:
            page = ana.open("/")[1]
            check("three 3 0.1" in page and "one «" not in page, self.way, page)
            check(ana.tap("/sign-in", "sign-in", login="ana@example.com", password="ana long enough")[0] == "/home", self.way, "the account is gone")
        finally:
            running.terminate()
            running.wait(timeout=20)

    def connections(self):
        return {row["one"] for row in self.sql(f"select id as one from information_schema.processlist where user = '{self.name}'")}


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--rust", required=True)
    args.add_argument("--server")
    args = args.parse_args()
    with tempfile.TemporaryDirectory(prefix="plain-my-") as folder:
        folder = Path(folder)
        server, root = (None, args.server) if args.server else own_server(folder)
        try:
            ways = [Way(w, args.rust, root, folder) for w in ("interpreter", "reference", "rust")]
            for way in ways:
                heard = way.run()
                check(way is ways[0] or heard == first, way.way, "says other words about an address:", heard)
                first = heard
        finally:
            if server:
                server.terminate()
                server.wait(timeout=60)
    print("MySQL: values, addresses, lists and accounts are the same in 3 ways")


if __name__ == "__main__":
    main()
