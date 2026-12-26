"""WebSocket rooms as raw peers see them (RFC 6455): the interpreter and the programs of both compilers."""
import http.client
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
RUST = os.environ.get("PLAIN_TRANSPORT_BIN", str(ROOT / "compiler-rs/target/release/plain"))
ENGC, RUST_ONLY = [sys.executable, str(ROOT / "engc.py")], [RUST]
KEY, ACCEPT = "dGhlIHNhbXBsZSBub25jZQ==", "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
APP = """the app is called "Live room".
the app keeps notices.
the app opens a WebSocket room at "/ws/updates".
the app opens a WebSocket room at "/ws/others".
on the "Home" screen
  show a heading "Live room".
  show a button "Mark".
that's all.
when someone taps "Mark", add "updated" to the notices.
"""
ACCOUNTS = """the app is called "Live room".
the app keeps notices.
the app has accounts with the roles "operator" and "member".
the app opens a WebSocket room at "/ws/updates".
the app opens a WebSocket room at "/ws/desk" for "operator".
on the "Home" screen
  show a heading "Live room".
  show a button "Mark".
  show a button "Make operators".
that's all.
when someone taps "Mark", add "updated" to the notices.
when someone taps "Make operators"
  for every account in the accounts, set the role of account to "operator".
that's all.
"""


class Visitor:
    def __init__(self, port, tls=None):
        self.port, self.tls, self.cookie, self.token = port, tls, "", ""

    def request(self, path="/home", form=None):
        conn = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=10, context=self.tls) if self.tls else \
            http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Cookie": self.cookie, "X-Plain-CSRF": self.token}
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            conn.request("GET" if form is None else "POST", path, None if form is None else urllib.parse.urlencode(form), headers)
            r = conn.getresponse()
            r.read()
            if r.getheader("Set-Cookie"):
                self.cookie = r.getheader("Set-Cookie").split(";", 1)[0]
            self.token = r.getheader("X-Plain-CSRF") or self.token
            return r.status
        finally:
            conn.close()

    def sign_up(self, name):
        assert self.request("/sign-up") == 200
        form = {"f-newemail": name + "@example.test", "f-newpassword": "test-only-local", "_back": "/sign-up"}
        assert self.request("/tap/create-account", form) == 303
        assert self.request() == 200


class Peer:
    """One page of a visitor in a room."""

    def __init__(self, v, path="/ws/updates", origin=None, token=None, version="13", host=None, buffer=None):
        self.s = socket.socket()
        if buffer:
            self.s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, buffer)
        self.s.settimeout(10)
        self.s.connect(("127.0.0.1", v.port))
        if v.tls:
            self.s = v.tls.wrap_socket(self.s, server_hostname="127.0.0.1")
        self.f = self.s.makefile("rb")
        host = host or f"127.0.0.1:{v.port}"
        origin = origin or ("https://" if v.tls else "http://") + host
        self.s.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nOrigin: {origin}\r\nUpgrade: websocket\r\nConnection: keep-alive, Upgrade\r\n"
                        f"Sec-WebSocket-Version: {version}\r\nSec-WebSocket-Key: {KEY}\r\nSec-WebSocket-Protocol: plain.live, "
                        f"plain.csrf.{v.token if token is None else token}\r\nCookie: {v.cookie}\r\n\r\n").encode())
        self.status = int(self.f.readline().split()[1])
        headers = {}
        while (line := self.f.readline()) not in (b"\r\n", b""):
            name, value = line.split(b":", 1)
            headers[name.lower()] = value.strip().decode()
        if self.status == 101:
            assert headers[b"sec-websocket-accept"] == ACCEPT and headers[b"sec-websocket-protocol"] == "plain.live"

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.f.close()
        self.s.close()

    def send(self, data, op=1, masked=True, last=True):
        n, flag = len(data), 128 if masked else 0
        head = bytes(((0x80 if last else 0) | op, flag | (n if n < 126 else 126))) + (struct.pack(">H", n) if n > 125 else b"")
        self.s.sendall(head + (b"salt" + bytes(b ^ b"salt"[i % 4] for i, b in enumerate(data)) if masked else data))

    def receive(self):
        head = self.f.read(2)
        assert len(head) == 2 and head[0] & 0x80 and not head[1] & 0x80, head
        n = int.from_bytes(self.f.read(2), "big") if head[1] == 126 else head[1]
        return head[0] & 15, self.f.read(n)

    def closed(self):
        op, code = self.receive()
        assert op == 8 and self.f.read(1) == b"", (op, code)
        return int.from_bytes(code, "big")


class Rooms:
    way = None

    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.folder)
        cls.built = {}

    def launch(self, source, **more):
        name = str(len(self.built))
        if source in self.built:
            command = self.built[source]
        else:
            path = self.folder / (name + ".eng")
            path.write_text(source, encoding="utf-8")
            command = [*ENGC, "run", str(path)]
            if self.way != "interpreter":
                command = [str(self.folder / name)]
                made = subprocess.run([*(ENGC if self.way == "reference" else [RUST]), "build", str(path), "-o", *command],
                                      capture_output=True, text=True, timeout=120)
                self.assertEqual(made.returncode, 0, made.stderr + made.stdout)
            self.built[source] = command
        log = self.folder / f"log{time.monotonic_ns()}"
        with open(log, "w") as out:
            running = subprocess.Popen(command, cwd=self.folder, stdout=out, stderr=out, env=dict(
                os.environ, PORT="0", PLAIN_RATE_LIMIT="0", PLAIN_NO_UPDATE_CHECK="1", PLAIN_WEB_EXIT_AFTER="5000", **more))
        self.addCleanup(lambda: (running.kill(), running.wait()) if running.poll() is None else None)
        for _ in range(400):
            if found := re.search(r"localhost:(\d+)", log.read_text()):
                self.running = running
                return int(found[1])
            self.assertIsNone(running.poll(), log.read_text())
            time.sleep(0.02)
        self.fail("the app did not start: " + log.read_text())

    def visitors(self, port, count, tls=None):
        every = [Visitor(port, tls) for _ in range(count)]
        for v in every:
            self.assertEqual(v.request(), 200)
        return every

    def test_messages_and_frames(self):
        port = self.launch(APP)
        first, second = self.visitors(port, 2)
        for what, status in (({"origin": "http://localhost:1"}, 403), ({"token": "incorrect"}, 403), ({"version": "12"}, 400),
                             ({"path": "/ws/nowhere"}, 404)):
            with self.subTest(what), Peer(first, **what) as s:
                self.assertEqual(s.status, status)
        with Peer(Visitor(port)) as stranger:
            self.assertEqual(stranger.status, 403)
        with Peer(first) as a, Peer(second) as b, Peer(second, "/ws/others") as other:
            self.assertEqual((a.status, b.status, other.status), (101, 101, 101))
            a.send("first → second".encode())
            self.assertEqual(b.receive(), (1, "first → second".encode()))
            b.send(b"x" * 16384)
            self.assertEqual(a.receive(), (1, b"x" * 16384))
            text = "по частям".encode()                       # in pieces, one letter cut in two, with a ping between them
            a.send(text[:3], last=False)
            a.send(b"ping", 9)
            self.assertEqual(a.receive(), (10, b"ping"))
            a.send(text[3:8], 0, last=False)
            a.send(text[8:], 0)
            self.assertEqual(b.receive(), (1, text))
            a.send(b"", 8)
            self.assertEqual(a.closed(), 1000)
            b.send(b"not masked", masked=False)
            self.assertEqual(b.closed(), 1002)
            other.send(b"alone", 9)
            self.assertEqual(other.receive(), (10, b"alone"))      # it heard nothing of the first room
        for data, op, last, code in ((b"x" * 16385, 1, True, 1009), (b"\xed\xa0\x80", 1, True, 1007), (b"x", 2, True, 1003),
                                     (b"x", 0, True, 1002), (b"x", 9, False, 1002), (b"x", 3, True, 1002), (b"\x03", 8, True, 1002)):
            with self.subTest(data=data[:3], op=op), Peer(first) as wrong:
                wrong.send(data, op, last=last)
                self.assertEqual(wrong.closed(), code)
        with Peer(first) as flood:
            for _ in range(65):
                flood.send(b"x")
            self.assertEqual(flood.closed(), 1008)

    def test_a_slow_page_holds_no_other_up(self):
        port = self.launch(APP)
        a, b, c = self.visitors(port, 3)
        with Peer(a) as says, Peer(b) as hears, Peer(c, buffer=4096) as slow:
            start = time.monotonic()
            for turn in range(6):                                  # 6 MB: more than any socket holds by itself
                for _ in range(12):
                    for _ in range(5):
                        says.send(b"y" * 16384)
                    for _ in range(5):
                        self.assertEqual(len(hears.receive()[1]), 16384)
                time.sleep(max(0, start + 1.1 * (turn + 1) - time.monotonic()))
            got = 0
            slow.s.settimeout(3)
            try:
                while piece := slow.s.recv(65536):
                    got += len(piece)
            except OSError:
                pass
            self.assertLess(got, 6 * 60 * 16384)                    # it was let go
            says.send(b"after")
            self.assertEqual(hears.receive(), (1, b"after"))

    def test_the_end_of_the_program(self):
        port = self.launch(APP)
        first, second = self.visitors(port, 2)
        with Peer(first) as a, Peer(second) as b:
            self.running.terminate()
            self.assertEqual((a.closed(), b.closed()), (1001, 1001))
            self.assertEqual(self.running.wait(timeout=10), 0)

    def test_accounts(self):
        port = self.launch(ACCOUNTS)
        boss, member, late = self.visitors(port, 3)
        with Peer(boss) as nobody:
            self.assertEqual(nobody.status, 403)
        boss.sign_up("boss")
        member.sign_up("member")
        with Peer(member, "/ws/desk") as refused:
            self.assertEqual(refused.status, 403)
        with Peer(boss) as a, Peer(member) as b, Peer(boss, "/ws/desk") as desk:
            self.assertEqual((a.status, b.status, desk.status), (101, 101, 101))
            self.assertEqual(boss.request("/tap/mark", {"_back": "/home"}), 303)      # a change of something else
            late.sign_up("late")                                                      # and another account
            a.send(b"still here")
            self.assertEqual(b.receive(), (1, b"still here"))
            self.assertEqual(boss.request("/tap/make-operators", {"_back": "/home"}), 303)
            self.assertEqual(b.closed(), 1008)                                        # its role is another one now
            a.send(b"boss stays", 9)
            self.assertEqual(a.receive(), (10, b"boss stays"))
            with Peer(member, "/ws/desk") as now:
                self.assertEqual(now.status, 101)
            self.assertEqual(boss.request("/tap/sign-out", {"_back": "/sign-in"}), 303)
            self.assertEqual((a.closed(), desk.closed()), (1008, 1008))

    def test_with_email_links(self):
        path = self.folder / "links.eng"
        path.write_text(APP_WITH_LINKS, encoding="utf-8")
        made = subprocess.run([*(RUST_ONLY if self.way == "rust" else ENGC), "ir", str(path)], capture_output=True, text=True, timeout=120)
        self.assertEqual(made.returncode, 0, made.stderr)

    def test_https_and_a_public_address(self):
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "key.pem", "-out", "cert.pem", "-days", "2",
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"], cwd=self.folder, check=True, capture_output=True)
        port = self.launch('the app uses HTTPS with the certificate "cert.pem" and the key "key.pem".\n' + APP)
        tls = ssl.create_default_context(cafile=str(self.folder / "cert.pem"))
        first, second = self.visitors(port, 2, tls)
        with Peer(first, origin=f"http://127.0.0.1:{port}") as s:
            self.assertEqual(s.status, 403)
        with Peer(first) as a, Peer(second) as b:
            self.assertEqual((a.status, b.status), (101, 101))
            for _ in range(20):
                a.send(b"z" * 16384)
            for _ in range(20):
                self.assertEqual(b.receive(), (1, b"z" * 16384))
            b.send(b"back")
            self.assertEqual(a.receive(), (1, b"back"))
        self.running.terminate()
        self.running.wait(timeout=10)
        port = self.launch(APP, PLAIN_PUBLIC_ORIGIN="https://room.example")
        first, = self.visitors(port, 1)
        with Peer(first) as s:
            self.assertEqual(s.status, 403)
        for host in (None, "room.example"):                        # a proxy may pass the public name on, or its own address
            with Peer(first, origin="https://room.example", host=host) as s:
                self.assertEqual(s.status, 101)


APP_WITH_LINKS = """the app is called "Live room".
the app has accounts with email links.
the app opens a WebSocket room at "/ws/updates".
on the "Home" screen
  show a heading "Live room".
that's all.
"""


class Interpreter(Rooms, unittest.TestCase):
    way = "interpreter"


class Reference(Rooms, unittest.TestCase):
    way = "reference"


class Rust(Rooms, unittest.TestCase):
    way = "rust"


if __name__ == "__main__":
    unittest.main()
