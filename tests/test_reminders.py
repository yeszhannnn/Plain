"""examples/apps/reminders.eng: an email written down by a tap is sent once, though the mail server was away and the app was killed."""
import base64
from http.cookiejar import CookieJar
import os
from pathlib import Path
import re
import shutil
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import urlencode
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TRANSPORT_BIN", ROOT / "compiler-rs/target/release/plain"))
REFERENCE = [sys.executable, str(ROOT / "engc.py")]


class Letter(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 local\r\n")
        while line := self.rfile.readline():
            word = line.strip().upper()
            if word == b"DATA":
                self.wfile.write(b"354 go\r\n")
                body = b""
                while (line := self.rfile.readline()) not in (b".\r\n", b""):
                    body += line
                self.server.letters.append(body)
            elif word == b"QUIT":
                self.wfile.write(b"221 bye\r\n")
                return
            self.wfile.write(b"250 ok\r\n")


class Reminders(unittest.TestCase):
    def test_sent_once_after_a_restart(self):
        ways = {"interpreter": None, "reference": REFERENCE}
        if RUST.is_file():
            ways["rust"] = [str(RUST)]
        if not shutil.which("clang"):
            ways = {"interpreter": None}
        for name, compiler in ways.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                self.once(Path(folder), compiler)

    def once(self, folder, compiler):
        source = (ROOT / "examples/apps/reminders.eng").read_text(encoding="utf-8").replace("every 5 seconds", "every 1 second")
        (folder / "app.eng").write_text(source, encoding="utf-8")
        program = [*REFERENCE, "run", "app.eng"]
        if compiler:
            subprocess.run([*compiler, "build", "app.eng", "-o", "app"], cwd=folder, check=True, capture_output=True, timeout=120)
            program = [str(folder / "app")]

        def state():
            db = sqlite3.connect(folder / "reminders.db")
            try:
                return db.execute("select state, attempts from reminders").fetchall()
            except sqlite3.OperationalError:
                return []
            finally:
                db.close()

        def until(good):
            end = time.monotonic() + 25
            while not good():
                self.assertLess(time.monotonic(), end, (state(), (folder / "log").read_text(encoding="utf-8")))
                time.sleep(0.05)

        with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Letter, bind_and_activate=False) as mail:
            mail.letters, mail.daemon_threads = [], True
            mail.server_bind()                      # the port is taken, but nobody listens on it yet
            env = dict(os.environ, PORT="0", PLAIN_NO_UPDATE_CHECK="1", SMTP_FROM="app@example.test",
                       SMTP_URL="smtp://127.0.0.1:%d" % mail.server_address[1])

            def start():
                with open(folder / "log", "w", encoding="utf-8") as log:
                    app = subprocess.Popen(program, cwd=folder, env=env, stdout=log, stderr=log)
                found = lambda: re.search(r"localhost:(\d+)", (folder / "log").read_text(encoding="utf-8"))
                until(found)
                return app, "http://127.0.0.1:" + found()[1]

            app, site = start()
            try:
                visitor = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
                page = visitor.open(site + "/new", timeout=20).read().decode()
                token = re.search(r'name="_csrf" value="([^"]+)"', page)[1]
                visitor.open(site + "/tap/remind", urlencode({"_csrf": token, "_back": "/new", "f-recipient": "ana@example.test",
                                                              "f-note": "Bring the keys"}).encode(), timeout=20).read()
                until(lambda: state() and state()[0][1] >= 1)
                self.assertEqual(state()[0][0], "Waiting")
                app.kill()                          # no goodbye: only what is in the database is left
                app.wait(timeout=10)
                mail.server_activate()
                threading.Thread(target=mail.serve_forever, daemon=True).start()
                app, site = start()
                until(lambda: state()[0][0] == "Sent")
                time.sleep(1.5)                     # the next run finds nothing to do
                self.assertEqual(len(mail.letters), 1)
                self.assertIn(base64.b64encode(b"Bring the keys"), mail.letters[0])
            finally:
                app.kill()
                app.wait(timeout=10)
                if mail.letters:
                    mail.shutdown()


if __name__ == "__main__":
    unittest.main()
